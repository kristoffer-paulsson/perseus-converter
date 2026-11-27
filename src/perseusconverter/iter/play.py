#
# Copyright (c) 2022 by Kristoffer Paulsson <kristoffer.paulsson@talenten.se>.
#
# Permission to use, copy, modify, and/or distribute this software for any purpose with
# or without fee is hereby granted, provided that the above copyright notice and this
# permission notice appear in all copies.
#
# THE SOFTWARE IS PROVIDED "AS IS" AND THE AUTHOR DISCLAIMS ALL WARRANTIES WITH REGARD TO
# THIS SOFTWARE INCLUDING ALL IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS. IN NO
# EVENT SHALL THE AUTHOR BE LIABLE FOR ANY SPECIAL, DIRECT, INDIRECT, OR CONSEQUENTIAL
# DAMAGES OR ANY DAMAGES WHATSOEVER RESULTING FROM LOSS OF USE, DATA OR PROFITS, WHETHER
# IN AN ACTION OF CONTRACT, NEGLIGENCE OR OTHER TORTIOUS ACTION, ARISING OUT OF OR IN
# CONNECTION WITH THE USE OR PERFORMANCE OF THIS SOFTWARE.
#
#     https://opensource.org/licenses/ISC
#
# SPDX-License-Identifier: ISC
#
# Contributors:
#     Kristoffer Paulsson - initial implementation
#
import csv
import itertools
import pprint
from itertools import permutations
from pathlib import PosixPath
from typing import List, Tuple, Any, Iterable, Callable, Dict, NamedTuple, Set

from collatex import Collation, collate

from greektextify.text.alphabet import GreekAlphabet
from greektextify.text.dbg_standard import DbgUtfStandard
from greektextify.text.glyph import GreekGlyph
from greektextify.text.midway import GreekMidway
from greektextify.text.modify import WordModifier
from greektextify.text.word import GreekWord
from perseusconverter import Logger
from perseusconverter.iter.bgmiter import IterBGM
from perseusconverter.iter.bgtiter import IterBGT
from perseusconverter.iter.catssiter import IterCatSS, CatSSFileIter
from perseusconverter.iter.fileiter import IterNocr, NocrFileIter
from perseusconverter.iter.fixiter import IterFix, FixFileIter
from perseusconverter.iter.openiter import IterOpenGNT
from perseusconverter.iter.rockiter import IterRSGNT
from perseusconverter.util.books import BOOK_ABBR, NEW_ABBR, OLD_ABBR
from perseusconverter.util.emitter import Emitter
from perseusconverter.util.utils import BRef


class Recorder:
    def __init__(self, logger: Logger, filename: PosixPath, nouns: Set[str] = set(), subs: Dict[str, str] = dict(), nums: Dict[Tuple[str, int], str] = dict()):
        self._log = logger
        self._file = filename
        self._nouns = nouns
        self._subs = subs
        self._nums = nums
        self._tail = dict()
        self._last = BRef('n/a', -1, -1, -1)

    def _tailing(self, columns) -> Dict[str, List[BRef | Tuple[int, int, str]]]:
        tail = dict()
        for column in columns:
            grouping = dict(column.tokens_per_witness.items())
            for key, tokens in grouping.items():
                if key not in tail:
                    tail[key] = list()
                l = tail[key]
                for token in tokens:
                    l.append(token.token_data['data'])
        return tail

    def _tail_idx(self, columns):
        """Scans large column bottom up for 10 straight agreements one row at a time"""
        for idx in range(len(columns) - 1, -1, -1):
            for idc in range(idx, idx - 10, -1):
                fcol = self._flat_col(columns, idc)
                if not (all('_' in f for f in fcol) or all(x for x in fcol)):
                    break
            else:
                return idx + 1
        return -1

    def _cmp(self, token1, token2) -> bool:
        return token1 == token2

    def rec(self, e: Tuple[List[BRef | Tuple[int, int, str]], ...], last_chapter: bool = False):
        threshold = len(e) / 2.0

        c = Collation()
        for idx, e_ in enumerate(e):
            s = str(idx)
            if s != '0':  # Removing references from all except [0] (BGT)
                e_ = list(filter(lambda x: not isinstance(x, BRef), e_))
            if s == '0':  # Fixing with numeral modifier prime for [0] (BGT)
                lb = None
                pe = list()
                for x in e_:
                    if isinstance(x, BRef):
                        lb = x
                        pe.append(x)
                    elif (lb.book, x[1]) in self._nums:
                        ts: str = x[2]
                        ts = ts[:-1] + chr(GreekMidway.MODIFIER_PRIME)
                        pe.append((x[0], x[1], ts))
                    else:
                        pe.append(x)
                e_ = pe
            if s in self._tail:  # Adding tail to all
                e_ = self._tail[s] + e_

            tokens = list()
            for x in e_:
                if isinstance(x, BRef):
                    tokens.append({"t": str(x).replace(' ', '_'), "data": x})
                else:
                    w = WordModifier.stringify(x[2], False, op=WordModifier.search_token)
                    if w in self._subs:
                        w = self._subs[w]
                    tokens.append({"t": w, "data": x})

            c.add_witness({"id": str(idx), "tokens": tokens})
        table = collate(c, segmentation=False, properties_filter=lambda t1, t2: self._cmp(t1['t'], t2['t']))
        self._tail = dict()

        if not last_chapter:
            tail_idx = self._tail_idx(table.columns)
            if tail_idx < len(table.columns):
                tail = self._tailing(table.columns[tail_idx:])
                e2 = dict(enumerate(e))
                for k, v in tail.items():
                    self._tail[str(k)] = e2[int(k)][:len(v)]
        else:
            tail_idx = len(table.columns)

        new_file = not self._file.exists()

        with self._file.open('a') as out:
            last_bref = None
            tkn_cnt = 0
            for col_idx, column in enumerate(table.columns[:tail_idx]):
                grouping = dict(column.tokens_per_witness.items())
                fcol = self._flat_col(table.columns, col_idx)

                if '_' in fcol[0] and '0' in grouping:  # If the first token is a bible reference
                    last_bref = fcol[0]
                    tkn_cnt = 0
                    token = grouping['0'][0].token_data['data']

                    if new_file:
                        new_file = False
                        out.write(Recorder._bref_str(token))
                    else:
                        out.write("\n{}".format(Recorder._bref_str(token)))

                    if len(fcol) > 1:  # If the grouping contains both reference and a word, then remove reference
                        del grouping['0']
                        fcol.pop(0)
                    else:  # No reason to continue if only a single reference
                        continue

                tkn_cnt += 1
                if len(grouping) >= threshold and all('_' not in f for f in fcol):  # That is not a bible reference
                    selected = self._flat_maj(fcol)

                    token = None
                    if selected == 'n/a':  # If there is no clear majority
                        m = (last_bref, tkn_cnt)
                        if m in self.MINORITY:
                            ct = self.MINORITY[m]
                            token = grouping[ct][0].token_data['data'] if ct in grouping.keys() else None
                            self._log.info("Minority (e): {}".format(str(grouping[ct])))
                            del grouping[ct]
                        else:
                            self._log.info("Unhandled (c): {} in {}-{}".format(str(grouping), last_bref, str(tkn_cnt)))
                            continue

                    if self._flat_cmp(fcol):  # If 100% majority
                        token = grouping['0'][0].token_data['data'] if '0' in grouping.keys() else grouping[list(grouping.keys())[0]][0].token_data['data']
                    else:
                        for gk in grouping.keys():  # Finding and extracting majority token
                            if selected == grouping[gk][0].token_data['t']:
                                token = grouping[gk][0].token_data['data']
                                break

                        g2 = {k: grouping[k] for k in grouping.keys() if grouping[k][0].token_data['t'] != selected}
                        if len(g2) >= 1:  # Whatever being omitted
                            self._log.info("Skipped (d): {}".format(str(g2)))
                            if token is None:  # If token failed, then continue
                                continue

                    noun = WordModifier.stringify(token[2], op=WordModifier.deaccent)
                    if noun in self._nouns:
                        out.write(" {}".format(WordModifier.stringify(token[2], op=WordModifier.capitalize).translate(self.MAP)))
                    else:
                        out.write(" {}".format(WordModifier.stringify(token[2], op=WordModifier.lower).translate(self.MAP)))
                else:
                    self._log.info("Unhandled (a): {}".format(str(grouping)))

    MINORITY = {
        ('Luk_10:20', 17): '0',
        ('Luk_15:9', 3): '0',
        ('Luk_18:1', 14): '0',
        ('Joh_8:7', 15): '0',
        ('Joh_10:14', 12): '0',
        ('Act_1:10', 17): '0',
        ('Act_2:31', 10): '0',
        ('Act_5:19', 7): '2', # OpenGNT and RSGNT in agreement
        # INFO koine: Skipping (c): {'1': [ο], '2': [φωνη]} in Act_16:28-3 // Unsure what to do
        ('Act_21:31', 13): '0',
        ('Act_23:7', 4): '2', # OpenGNT and RSGNT in agreement
        ('1Co_9:12', 24): '0',
        ('Gal_3:23', 10): '0',
        ('Gal_6:9', 6): '0',
        ('Eph_3:13', 4): '0',
        ('2Th_1:4', 7): '0',
        ('2Ti_2:3', 2): '0',
        ('1Pe_3:7', 16): '0',
        ('Rev_1:9', 7): '0',
        ('Rev_19:7', 5): '0',
    }

    def _flat_cnt(self, q) -> str:
        for p in q:
            if p[-1] == chr(GreekMidway.MODIFIER_PRIME):
                return p
        return 'n/a'

    def _flat_cmp(self, q) -> bool:
        return all(p == q[-1] and p != '' for p in q)

    def _flat_maj(self, q) -> str:
        maj = dict()

        for p in q:
            if p not in maj.keys():
                maj[p] = 0
            maj[p] += 1

        if len(list(maj.values())) > len(set(maj.values())):
            return 'n/a'

        return max(maj, key=maj.get)

    def _flat_col(self, columns, col_idx) -> List[str]:
        col = columns[col_idx]
        row = list(str(x) for x in itertools.chain.from_iterable(col.tokens_per_witness.values()))
        return row

    @staticmethod
    def _bref_str(bref: BRef) -> str:
        return "{} {}:{}{}".format(bref.book, bref.chapter, bref.verse, '' if bref.sub == -1 else chr(bref.sub + 96))

    MAP = {GreekMidway.APOSTROPHE: DbgUtfStandard.MODIFIER_LETTER_APOSTROPHE}


class Histogram:

    def __init__(self, tokens: List[Tuple[Any, ...] | BRef]):
        self._gram = dict()
        for token in tokens:
            if not isinstance(token, BRef):
                word = WordModifier.stringify(token[2], False, WordModifier.search_token)
                if word not in self._gram:
                    self._gram[word] = 0
                self._gram[word] += 1

    def distance(self, other: "Histogram") -> float:
        s_keys = frozenset(self._gram.keys())
        o_keys = frozenset(other._gram.keys())
        d = len(o_keys - s_keys)

        for key in frozenset(o_keys.intersection(s_keys)):
            d += abs(self._gram[key] - other._gram[key])

        return d / sum(self._gram.values())


class Player:

    def __init__(self, logger: Logger, target: PosixPath):
        self._log = logger
        self.target = target
        self._bgmorph_filename = self.target.joinpath("bible-analyzer-corpora/corpora/bgm.txt")
        self._bgtext_filename = self.target.joinpath("bible-analyzer-corpora/corpora/bgt.txt")
        self._fix_filename = self.target.joinpath("bible-analyzer-corpora/corpora/rhlxx")
        self._nocr_filename = self.target.joinpath("bible-analyzer-corpora/corpora/nocr")

    def _bgmorph(self, fd, test, t_filter):
        bgmorph_e = Emitter(IterBGM(fd), test, t_filter)
        bgmorph_e.fast_forward()
        return bgmorph_e

    def _bgtext(self, fd, test, t_filter):
        bgtext_e = Emitter(IterBGT(fd, test), test, t_filter)
        bgtext_e.fast_forward()
        return bgtext_e

    def _nocr(self, filename, test, t_filter):
        nocr_e = Emitter(IterNocr(NocrFileIter(filename)), test, t_filter)
        nocr_e.fast_forward()
        return nocr_e

    def _catss(self, filename, test, t_filter):
        catss_e = Emitter(IterCatSS(CatSSFileIter(filename)), test, t_filter)
        catss_e.fast_forward()
        return catss_e

    def _lxxrh(self, test, t_filter):
        fix_e = Emitter(IterFix(FixFileIter(self._fix_filename)), test, t_filter)
        fix_e.fast_forward()
        return fix_e

    def _until(self, b: BRef, e: Tuple[Emitter, Emitter, Emitter]) -> bool:
        return  not ((b.book == e[0].book and b.chapter == e[0].chapter and e[0].valid
                ) or (b.book == e[1].book and b.chapter == e[1].chapter and e[1].valid
                      ) or (b.book == e[2].book and b.chapter == e[2].chapter and e[2].valid))

    def _sync(self, e: Tuple[Emitter, ...]) -> bool:
        book = e[0].book
        chapter = e[0].chapter
        return all([b.valid for b in e]) and all([b.book == book for b in e]) and all([b.chapter == chapter for b in e])

    def _break(self, b: BRef, e: Tuple[Emitter, ...]) -> bool:
        return b.book == e[0].book and b.chapter == e[0].chapter

    def nouns_proper(self):
        x = set()
        with self._bgmorph_filename.open('r') as morph, self._bgtext_filename.open('r') as bgt:
            token_filter = lambda x: x == 0
            m = self._bgmorph(morph, BOOK_ABBR, token_filter)
            t = self._bgtext(bgt, BOOK_ABBR, token_filter)

            while m.valid and t.valid:
                for r in zip(m.get_chapter(), t.get_chapter()):
                    if isinstance(r[0], BRef) or isinstance(r[1], BRef):
                        if str(r[0]) != str(r[1]):
                            # print(r)
                            pass
                        continue
                    if r[0][1] != r[1][1]:
                        #raise ValueError("Morph and text not in order")
                        continue

                    s = r[0][3]
                    if len(s) == 5 and s.startswith('n') and s.endswith('p'):
                        if GreekWord.glyphen(r[1][2])[0].ch in GreekAlphabet.CASE_UPPER:
                            x.add(WordModifier.stringify(r[1][2], False, WordModifier.deaccent))

            filename = self.target.joinpath("bible-analyzer-corpora/corpora/OpenGNT_version3_3.csv")
            with filename.open('r') as f1:
                ognt_e = Emitter(IterOpenGNT(csv.reader(f1, delimiter='\t')), NEW_ABBR, token_filter)
                ognt_e.fast_forward()
                while ognt_e.valid:
                    for r in ognt_e.get_chapter():
                        if isinstance(r, BRef):
                            continue
                        s = r[3]
                        if len(s) == 7 and s.startswith('N-') and s[-2] == '-' and s[-1] in 'PTL':
                            if GreekWord.glyphen(r[2])[0].ch in GreekAlphabet.CASE_UPPER:
                                x.add(WordModifier.stringify(r[2], False, WordModifier.deaccent))

        for q in sorted(x):
            print(q, end=' ')

        return frozenset(x)

    def elision(self):
        e = dict()
        with self._bgmorph_filename.open('r') as morph, self._bgtext_filename.open('r') as bgt:
            token_filter = lambda x: x == 0
            m = self._bgmorph(morph, BOOK_ABBR, token_filter)
            t = self._bgtext(bgt, BOOK_ABBR, token_filter)

            while m.valid and t.valid:
                for r in zip(m.get_chapter(), t.get_chapter()):
                    if isinstance(r[0], BRef) or isinstance(r[1], BRef):
                        if str(r[0]) != str(r[1]):
                            # print(r)
                            pass
                        continue
                    if r[0][1] != r[1][1]:
                        #raise ValueError("Morph and text not in order")
                        continue
                    if r[1][2][-1] == "'" and '---' not in r[0][2]:
                        k = WordModifier.stringify(r[1][2], False, op=WordModifier.search_token)
                        if k not in e:
                            e[k] = set()
                        v = WordModifier.stringify(r[0][2], False, op=WordModifier.search_token)

                        e[k].add(v)

        for k, v in e.items():
            e[k] = v.pop()
        print(e.items())
        return e

    def numerals(self):
        e = dict()
        with self._bgmorph_filename.open('r') as morph, self._bgtext_filename.open('r') as bgt:
            token_filter = lambda x: x == 0
            m = self._bgmorph(morph, BOOK_ABBR, token_filter)
            t = self._bgtext(bgt, BOOK_ABBR, token_filter)

            while m.valid and t.valid:
                for r in zip(m.get_chapter(), t.get_chapter()):
                    if isinstance(r[0], BRef) or isinstance(r[1], BRef):
                        if str(r[0]) != str(r[1]):
                            # print(r)
                            pass
                        continue
                    if r[0][1] != r[1][1]:
                        #raise ValueError("Morph and text not in order")
                        continue
                    if r[1][2][-1] == "'" and '---' in r[0][2]:
                        k = WordModifier.stringify(r[1][2], False, op=WordModifier.search_token)
                        e[(m.book, r[1][1])] = k

        print(e.items())
        return e

    def one_chapter(self, bref: BRef, e: Tuple[List[BRef | Tuple[int, int, str]], ...]):
        def _print(num: int, c: List[BRef | Tuple[int, int, str]]):
            with open("out/{}_test.{}.txt".format(bref, num), 'w') as f:
                for token in c:
                    if isinstance(token, BRef):
                        f.write("\n{}".format(token))
                    else:
                        f.write(" {}".format(WordModifier.stringify(token[2], False, WordModifier.search_token)))
        for idx, _e in enumerate(e):
            _print(idx, _e)

    def normal(self, bgt: Iterable, refs: BRef | Tuple[str, ...], token_filter: Callable[[int], bool] = lambda x: True) ->  Tuple[Emitter, ...]:
        nocr_filename = self.target.joinpath("bible-analyzer-corpora/corpora/nocr")
        catss_filename = self.target.joinpath("bible-analyzer-corpora/corpora/catss")
        return (
            self._bgtext(bgt, refs, token_filter),
            self._nocr(nocr_filename, refs, token_filter),
            self._catss(catss_filename, refs, token_filter)
        )

    def _emitter_status(self, e: Tuple[Emitter, ...]):
        for e_ in e:
            print(e_.valid, e_.book, e_.chapter)

    def print_book(self, rec: Recorder):
        with self._bgtext_filename.open('r') as bgt:
            token_filter = lambda x: x == 0
            e = self.normal(bgt, BOOK_ABBR, token_filter)
            self.book_loop(e, rec, BRef('1Ki', 2, -1, -1))

            fix_e = self._lxxrh(BRef('1Ki', 2, -1, -1), token_filter)
            f = (e[0], fix_e, e[2])
            self.book_loop(f, rec, BRef('1Ki', 3, -1, -1))

            self.book_loop(e, rec, BRef('Est', 1, -1, -1))
            self.chapter_loop(e, rec, (False, False, True))
            self.book_loop(e, rec, BRef('2Ma', 13, -1, -1))

            fix_e = self._lxxrh(BRef('2Ma', 13, -1, -1), token_filter)
            f = (e[0], fix_e, e[2])
            self.chapter_loop(f, rec, (False, False, False))

            self.book_loop(e, rec,None)

            fix_e = self._lxxrh(BRef('Pro', 24, -1, -1), token_filter)
            f = (e[0], e[1], fix_e)
            self.book_loop(f, rec, BRef('Ecc', 1, -1, -1))

            self.book_loop(e, rec, BRef('Sip', 1, -1, -1))
            fix_e = self._lxxrh(BRef('Sir', 1, -1, -1), token_filter)
            f = (fix_e, e[0], e[1], e[2])
            self.chapter_loop(f, rec, (False, True, True, True))

            self.book_loop(e, rec, BRef('Mic', 1, -1, -1))

            fix_e = self._lxxrh(BRef('Mic', 1, -1, -1), token_filter)
            f = (e[0], fix_e, e[2])
            self.book_loop(f, rec, BRef('Joe', 1, -1, -1))

            self.book_loop(e, rec, BRef('Sut', 1, -1, -1))

            fix_e = self._lxxrh(BRef('Sut', 1, -1, -1), token_filter)
            f = (e[0], fix_e, e[2])
            self.chapter_loop(f, rec, (False, False, False))

            self.book_loop(e, rec,None)

            filename = self.target.joinpath("bible-analyzer-corpora/corpora/OpenGNT_version3_3.csv")
            with filename.open('r') as f1:
                ognt_e = Emitter(IterOpenGNT(csv.reader(f1, delimiter='\t')), NEW_ABBR, token_filter)
                ognt_e.fast_forward()

                filename = self.target.joinpath("bible-analyzer-corpora/corpora/rock-solid-gnt.txt")
                with filename.open('r') as f2:
                    rsgnt_e = Emitter(IterRSGNT(f2), NEW_ABBR, token_filter)
                    rsgnt_e.fast_forward()

                    g = (e[0], ognt_e, rsgnt_e)
                    self.book_loop(g, rec, None)

    def book_loop(self, e: Tuple[Emitter, ...], rec: Recorder,  b_at: BRef | None = None):
        while self._sync(e):
            if b_at is not None and self._break(b_at, e):
                break
            c_book = e[0].book
            first = tuple([e_.get_chapter() for e_ in e])
            self._log.info("Process: {} {}".format(e[0].book, e[0].chapter))
            rec.rec(first, c_book != e[0].book)

            histo = [Histogram(h) for h in first]
            all_distances = [h1.distance(h2) for h1, h2 in permutations(histo, 2)]
            print(str(first[0][0]), all_distances)
            if max(all_distances) > 0.01:
                self.one_chapter(first[0][0], first)

    def chapter_loop(self, e: Tuple[Emitter, ...], rec: Recorder, extra: Tuple[bool, ...]):
        c_book = e[0].book
        first = tuple([e_.get_chapter() + e_.get_chapter() if extra[i] else e_.get_chapter() for i, e_ in enumerate(e)])
        self._log.info("Process: {} {}".format(e[0].book, e[0].chapter))
        rec.rec(first, c_book != e[0].book)

        histo = [Histogram(h) for h in first]
        all_distances = [h1.distance(h2) for h1, h2 in permutations(histo, 2)]
        print(str(first[0][0]), all_distances)
        if max(all_distances) > 0.01:
            self.one_chapter(first[0][0], first)

    def sample_sirach(self, rec: Recorder):
        with self._bgtext_filename.open('r') as bgt:
            token_filter = lambda x: x == 0
            e = self.normal(bgt, BOOK_ABBR[BOOK_ABBR.index('Sip'):], token_filter)

            self.book_loop(e, rec, BRef('Sip', 1, -1, -1))
            self._emitter_status(e)
            fix_e = self._lxxrh(BRef('Sir', 1, -1, -1), token_filter)
            f = (fix_e, e[0], e[1], e[2])
            self._emitter_status(f)
            self.chapter_loop(f, rec, (False, True, True, True))
            self._emitter_status(e)

            self.book_loop(e, rec,None)

    def sample_psamls(self, rec: Recorder):
        with self._bgtext_filename.open('r') as bgt:
            token_filter = lambda x: x == 0
            e = self.normal(bgt, BOOK_ABBR[BOOK_ABBR.index('Psa'):], token_filter)

            self.book_loop(e, rec,None)

    def sample_odes(self, rec: Recorder):
        with self._bgtext_filename.open('r') as bgt:
            token_filter = lambda x: x == 0
            e = self.normal(bgt, BOOK_ABBR[BOOK_ABBR.index('Ode'):], token_filter)

            self.book_loop(e, rec,None)

    def sample_mark(self, rec: Recorder):
        with self._bgtext_filename.open('r') as bgt:
            token_filter = lambda x: x == 0
            idx = NEW_ABBR.index('Jos')
            refs = NEW_ABBR[idx:idx+1]
            bgt_e = self._bgtext(bgt, refs, token_filter)

            filename = self.target.joinpath("bible-analyzer-corpora/corpora/OpenGNT_version3_3.csv")
            with filename.open('r') as f1:
                ognt_e = Emitter(IterOpenGNT(csv.reader(f1, delimiter='\t')), refs, token_filter)
                ognt_e.fast_forward()

                filename = self.target.joinpath("bible-analyzer-corpora/corpora/rock-solid-gnt.txt")
                with filename.open('r') as f2:
                    rsgnt_e = Emitter(IterRSGNT(f2), refs, token_filter)
                    rsgnt_e.fast_forward()

                    g = (bgt_e, ognt_e, rsgnt_e)
                    self.book_loop(g, rec, None)


