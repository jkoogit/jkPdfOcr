# -*- coding: utf-8 -*-
"""P03-03 자동 목차(auto_toc.py) 단위 테스트.

검증 항목(이슈 #41 5번 · 선조사 근거):
  ① 목차 4유형 파싱(공백+숫자 / 점선 리더 / `|` 복수항목 / 줄바꿈·로마숫자) + 계층
  ② 오프셋 최빈 역산(+2 / -1 / +22) 과 지지율·재현율
  ③ L3 `#` 헤딩 — bbox lines==0 환각 제외 + 코드펜스·`#`뒤 공백 없음 제외
  ④ L1 GOTO 링크 오프셋 역검증 — 오류 링크 컷
  ⑤ inject_pdf_toc outline 라운드트립 + 원본 무변경(같은 경로 금지)
  ⑥ build_toc 오케스트레이터(TOC 우선 / 헤딩 폴백 / 아웃라인 우선) + CLI 파싱
"""
import hashlib
import io
import os
import sys
import tempfile
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import auto_toc as at  # noqa: E402
import nightly_batch as nb  # noqa: E402


def _sha256(path):
    with open(path, 'rb') as f:
        return hashlib.sha256(f.read()).hexdigest()


def _blank_pdf(path, n_pages=6):
    from pypdf import PdfWriter
    w = PdfWriter()
    for _ in range(n_pages):
        w.add_blank_page(width=200, height=300)
    with open(path, 'wb') as f:
        w.write(f)


def _write_pepper(pepper_dir, mapping):
    os.makedirs(pepper_dir, exist_ok=True)
    for pg, text in mapping.items():
        with open(os.path.join(pepper_dir, f'pg_{int(pg):03d}.txt'), 'w',
                  encoding='utf-8') as f:
            f.write(text)


def _clean_cache(pages):
    return {str(p): {'lines': [{'text': 'x'}], 'width': 100, 'height': 100,
                     'error': None} for p in pages}


class TestTocParsing4Types(unittest.TestCase):
    """① 목차 4유형 파싱 + 접두어 계층."""

    def test_type1_space_zero_padded_and_prefix_levels(self):
        text = (
            '# 목차\n'
            'PART 05 벡터 스토어와 리트리버\n'
            'CHAPTER 01 RAG 이해하기 024\n'
            '01 RAG를 사용해야 하는 이유 024\n'
            'CHAPTER 10 텍스트 분할 305\n'
        )
        entries = at.parse_toc_text(text)
        titles = [e['title'] for e in entries]
        self.assertEqual(titles, [
            'CHAPTER 01 RAG 이해하기',
            '01 RAG를 사용해야 하는 이유',
            'CHAPTER 10 텍스트 분할'])
        self.assertEqual([e['printed_page'] for e in entries], [24, 24, 305])
        self.assertEqual([e['kind'] for e in entries],
                         ['chapter', 'num', 'chapter'])
        levels = [e['level'] for e in at.assign_levels(entries)]
        # PART 라벨(번호 없음)은 항목으로 만들지 않고, chapter=1 / num=2
        self.assertEqual(levels, [1, 2, 1])

    def test_type1_with_part_entries_shifts_chapter_level(self):
        entries = at.assign_levels([
            at._finalize_entry({'title': 'PART 01 기초', 'printed_page': 1}),
            at._finalize_entry({'title': 'CHAPTER 01 시작', 'printed_page': 3}),
            at._finalize_entry({'title': '01 첫 절', 'printed_page': 3}),
        ])
        self.assertEqual([e['level'] for e in entries], [1, 2, 3])

    def test_type2_dot_leader_and_pipe_single(self):
        text = (
            '차례\n'
            ':: 역자 서문 | 5\n'
            '01장_이 책을 쓴 이유 ............................ 29\n'
            '10장_축적............................................................413\n'
        )
        entries = at.parse_toc_text(text)
        self.assertEqual(len(entries), 3)
        self.assertEqual(entries[0]['printed_page'], 5)
        self.assertEqual(at.title_key(entries[0]['title']), '역자서문')
        self.assertEqual(entries[1]['title'], '01장_이 책을 쓴 이유')
        self.assertEqual(entries[1]['printed_page'], 29)
        self.assertEqual(entries[1]['kind'], 'chapter')
        self.assertEqual(entries[2]['title'], '10장_축적')
        self.assertEqual(entries[2]['printed_page'], 413)

    def test_type3_pipe_multi_entries(self):
        text = (
            '① 삶, 죽음, 그리고 종교\n'
            "믿음을 '믿다' 22 | 종교가 모든 것을 이긴다 36\n"
            '찾아보기 604\n'
        )
        entries = at.parse_toc_text(text)
        self.assertEqual([e['title'] for e in entries],
                         ["믿음을 '믿다'", '종교가 모든 것을 이긴다', '찾아보기'])
        self.assertEqual([e['printed_page'] for e in entries], [22, 36, 604])
        # 한 줄 → 2개 항목
        multi = at.parse_toc_line("믿음을 '믿다' 22 | 종교가 모든 것을 이긴다 36")
        self.assertEqual(len(multi), 2)

    def test_type4_linebreak_merge_and_roman(self):
        text = (
            '아이템 7. 다 쓴 객체 참조를 해제하라 36\n'
            '아이템 8. finalizer와 cleaner\n'
            '접근자 메시지를 사용하라 102\n'
            '옮긴이의 말........viii\n'
            '1장 들어가기 1\n'
        )
        entries = at.parse_toc_text(text)
        self.assertEqual(len(entries), 4)
        self.assertEqual(entries[0]['printed_page'], 36)
        self.assertEqual(
            entries[1]['title'],
            '아이템 8. finalizer와 cleaner 접근자 메시지를 사용하라')
        self.assertEqual(entries[1]['printed_page'], 102)
        self.assertEqual(entries[1]['kind'], 'item')
        self.assertTrue(entries[2]['roman'])
        self.assertIsNone(entries[2]['printed_page'])
        self.assertEqual(entries[3]['title'], '1장 들어가기')
        self.assertEqual(entries[3]['printed_page'], 1)
        self.assertEqual(entries[3]['kind'], 'chapter')

    def test_title_key_normalizes_prefixes(self):
        self.assertEqual(at.title_key('CHAPTER 01 RAG 이해하기'), 'rag이해하기')
        self.assertEqual(at.title_key('아이템 1. 생성자 대신 정적 팩터리'),
                         '생성자대신정적팩터리')
        self.assertTrue(at.is_roman_numeral('viii'))
        self.assertTrue(at.is_roman_numeral('iv'))
        self.assertFalse(at.is_roman_numeral('civil'))


class TestOffsetInference(unittest.TestCase):
    """② 오프셋 최빈 역산 — +2 / -1 / +22."""

    def _book(self, offset, n_pages, toc_page=2):
        titles = [
            '01 RAG를 사용해야 하는 이유', '02 벡터 스토어의 원리',
            '03 리트리버 설계 기초', '04 임베딩 모델 선택 기준',
            '05 청킹 전략과 한계', '06 프롬프트 구성 요소',
            '07 평가 데이터셋 만들기', '08 하이브리드 검색 적용',
            '09 리랭커 도입 효과', '10 운영 배포와 모니터링',
        ]
        printed = [5 + i * 4 for i in range(len(titles))]
        page_texts = {p: '' for p in range(1, n_pages + 1)}
        page_texts[toc_page] = '목차\n' + '\n'.join(
            f'{t} {pr}' for t, pr in zip(titles, printed))
        for t, pr in zip(titles, printed):
            pg = pr + offset
            if 1 <= pg <= n_pages:
                page_texts[pg] = f'# {t}\n본문 문단입니다.'
        return page_texts

    def _check(self, offset):
        n_pages = 120 if offset > 0 else 60
        page_texts = self._book(offset, n_pages)
        toc_pages = at.detect_toc_pages(page_texts, max_pages=60)
        self.assertIn(2, toc_pages)
        parsed = at.assign_levels(at.parse_toc_text(page_texts[2]))
        off = at.infer_page_offset(parsed, page_texts, exclude_pages=toc_pages)
        self.assertEqual(off['offset'], offset)
        self.assertTrue(off['accepted'])
        self.assertGreaterEqual(off['recall'], 0.9)
        self.assertEqual(off['total'], 10)
        mapped = at.map_toc_entries(parsed, off['offset'], page_texts)
        self.assertEqual(len(mapped), 10)
        self.assertTrue(all(e['verified'] for e in mapped))
        self.assertEqual(mapped[0]['pdf_page'], 5 + offset)

    def test_offset_plus2(self):
        self._check(2)

    def test_offset_minus1(self):
        self._check(-1)

    def test_offset_plus22(self):
        self._check(22)

    def test_no_votes_rejected(self):
        page_texts = {1: '목차\n아무 제목 10\n다른 제목 20\n', 2: '', 3: ''}
        parsed = at.assign_levels(at.parse_toc_text(page_texts[1]))
        off = at.infer_page_offset(parsed, page_texts, exclude_pages=[1])
        self.assertIsNone(off['offset'])
        self.assertFalse(off['accepted'])


class TestL3CleanHeadings(unittest.TestCase):
    """③ bbox lines==0 환각 제외 + 코드펜스·`#`뒤 공백 없음 제외."""

    def test_hallucination_and_fence_guards(self):
        with tempfile.TemporaryDirectory() as td:
            pepper = os.path.join(td, '_pepper_cache')
            _write_pepper(pepper, {
                1: ('# CHAPTER 03 LLM 기본 용어\n'
                    '## 학습목표\n'
                    '#Question: no space\n'
                    '```python\n'
                    '# comment in fence\n'
                    '```\n'
                    '#상황: 잡음\n'),
                2: ('# 1. Introduction\n'
                    'This chapter introduces hallucinated text.\n'),
                3: '## 핵심 정리\n',
                4: '# 삭제된 면\n',
            })
            cache = {
                '1': {'lines': [{'text': 'a'}], 'error': None},
                '2': {'lines': [], 'error': None},          # 빈 면 환각
                '3': {'lines': [{'text': 'b'}], 'error': None},
                '4': {'lines': [], 'error': 'boom'},        # 오류 면
            }
            heads = at.extract_clean_headings(pepper, cache)
            titles = [h['title'] for h in heads]
            self.assertEqual(titles, ['CHAPTER 03 LLM 기본 용어', '학습목표', '핵심 정리'])
            pages = [h['pdf_page'] for h in heads]
            self.assertEqual(pages, [1, 1, 3])
            self.assertEqual([h['level'] for h in heads], [1, 2, 2])
            # 누락(cache 에 없는 면)도 제외
            self.assertFalse(at.page_cache_clean(cache, 5))

    def test_fallback_bookmarks_dedup(self):
        heads = [
            {'title': '제목 하나', 'pdf_page': 5, 'level': 1},
            {'title': '제목 하나', 'pdf_page': 5, 'level': 1},
            {'title': '제목 둘', 'pdf_page': 9, 'level': 2},
        ]
        fb = at.headings_as_fallback(heads)
        self.assertEqual(len(fb), 2)
        self.assertEqual([e['pdf_page'] for e in fb], [5, 9])
        self.assertTrue(all(e['source'] == 'heading' for e in fb))


class TestL1GotoLinks(unittest.TestCase):
    """④ GOTO 링크 오프셋 역검증 — 오류 링크 컷 (`요약 77 -> 50`)."""

    def test_cut_error_link(self):
        records = []
        # 46개 정상 링크(+30 오프셋), 목차면 pp.8~12
        for i in range(46):
            printed = 10 + i * 3
            records.append({'src_page': 8 + (i % 5),
                            'target_page': printed + 30,
                            'text': f'3.{i} 절 제목 {i}항목 {printed}'})
        # 오류 링크: 요약 77 -> 50 (실제로는 107 이어야 함, -27)
        records.append({'src_page': 8, 'target_page': 50, 'text': '요약 77'})
        # 잡음 링크: +3 오프셋
        records.append({'src_page': 9, 'target_page': 80, 'text': '요약 77 77'})
        val = at.validate_link_records(records)
        self.assertEqual(val['offset'], 30)
        self.assertEqual(len(val['kept']), 46)
        self.assertEqual(len(val['cut']), 2)
        cut_reasons = [(c.get('text'), c.get('target_page')) for c in val['cut']]
        self.assertIn(('요약 77', 50), cut_reasons)
        self.assertTrue(all(e['pdf_page'] >= 31 for e in val['kept_entries']))
        self.assertTrue(all(e['source'] == 'link' for e in val['kept_entries']))

    def test_extract_outline_from_mocked_fitz(self):
        fake = types.ModuleType('fitz')
        fake.LINK_GOTO = 1

        class _Page:
            def get_links(self):
                return []

        class _Doc:
            page_count = 3

            def get_toc(self, simple=True):
                return [[1, '1장 시작', 2], [2, '1.1 첫 절', 3]]

            def __getitem__(self, i):
                return _Page()

            def close(self):
                return None

        fake.open = lambda path: _Doc()
        with tempfile.TemporaryDirectory() as td:
            pdf = os.path.join(td, 'book.pdf')
            with open(pdf, 'wb') as f:
                f.write(b'%PDF-1.4')
            with mock.patch.dict(sys.modules, {'fitz': fake}):
                res = at.extract_builtin_toc_and_links(pdf)
        self.assertEqual(len(res['outline']), 2)
        self.assertEqual(res['outline'][0]['title'], '1장 시작')
        self.assertEqual(res['outline'][0]['pdf_page'], 2)
        self.assertEqual(res['outline'][1]['level'], 2)

    def test_extract_links_from_mocked_fitz(self):
        fake = types.ModuleType('fitz')
        fake.LINK_GOTO = 1
        link_pages = {
            0: [{'kind': 1, 'page': 5, 'from': 'R0'},
                {'kind': 1, 'page': 3, 'from': 'R1'}],   # 오류 링크(target 3)
        }
        clip_text = {'R0': '2.1 정렬 알고리즘 4', 'R1': '요약 10'}

        class _Page:
            def __init__(self, pno):
                self.pno = pno

            def get_links(self):
                return link_pages.get(self.pno, [])

            def get_text(self, kind, clip=None):
                return clip_text.get(clip, '')

        class _Doc:
            page_count = 2

            def get_toc(self, simple=True):
                return []

            def __getitem__(self, i):
                return _Page(i)

            def close(self):
                return None

        fake.open = lambda path: _Doc()
        with tempfile.TemporaryDirectory() as td:
            pdf = os.path.join(td, 'book.pdf')
            with open(pdf, 'wb') as f:
                f.write(b'%PDF-1.4')
            with mock.patch.dict(sys.modules, {'fitz': fake}):
                res = at.extract_builtin_toc_and_links(pdf)
        # 2.1 정렬 알고리즘 4 -> 6쪽(오프셋 +2), 요약 10 -> 3쪽(오프셋 -7) → 컷
        self.assertEqual(len(res['links']), 1)
        self.assertEqual(res['links'][0]['title'], '2.1 정렬 알고리즘')
        self.assertEqual(res['links'][0]['pdf_page'], 6)
        self.assertEqual(len(res['cut_links']), 1)


class TestInjectPdfToc(unittest.TestCase):
    """⑤ inject_pdf_toc outline 라운드트립 + 원본 무변경."""

    def test_roundtrip_and_original_untouched(self):
        with tempfile.TemporaryDirectory() as td:
            src = os.path.join(td, 'book.pdf')
            out = os.path.join(td, 'book_toc_out.pdf')
            _blank_pdf(src, 6)
            before = _sha256(src)
            entries = [
                {'title': '1장 시작', 'pdf_page': 2, 'level': 1},
                {'title': '1.1 첫 절', 'pdf_page': 3, 'level': 3},  # 점프 → 2 보정
                {'title': '2장 끝', 'pdf_page': 5, 'level': 1},
            ]
            info = at.inject_pdf_toc(src, entries, out)
            self.assertEqual(info['entries'], 3)
            self.assertTrue(os.path.isfile(out))
            self.assertEqual(_sha256(src), before)  # 원본 무변경
            import fitz
            doc = fitz.open(out)
            try:
                toc = doc.get_toc(simple=True)
                npages = doc.page_count
            finally:
                doc.close()
            self.assertEqual(npages, 6)
            self.assertEqual(toc, [[1, '1장 시작', 2], [2, '1.1 첫 절', 3],
                                   [1, '2장 끝', 5]])

    def test_default_output_and_same_path_rejected(self):
        self.assertEqual(
            at.normalize_outline([{'title': '단독', 'pdf_page': 1, 'level': 3}]),
            [{'level': 1, 'title': '단독', 'pdf_page': 1}])
        with tempfile.TemporaryDirectory() as td:
            src = os.path.join(td, 'book.pdf')
            _blank_pdf(src, 3)
            entries = [{'title': '1장', 'pdf_page': 2, 'level': 1}]
            with self.assertRaises(ValueError):
                at.inject_pdf_toc(src, entries, src)
            info = at.inject_pdf_toc(src, entries)
            self.assertTrue(info['output'].endswith('book_toc.pdf'))
            self.assertTrue(os.path.isfile(info['output']))
            with self.assertRaises(ValueError):
                at.inject_pdf_toc(src, [])


class TestBuildTocOrchestrator(unittest.TestCase):
    """⑥ build_toc — TOC 우선 / 헤딩 폴백 / 아웃라인 우선 + nightly 스테이지."""

    def _setup_book(self, td, with_toc=True):
        pepper = os.path.join(td, '_pepper_cache')
        pages = {p: '' for p in range(1, 12)}
        if with_toc:
            pages[2] = ('목차\n'
                        'CHAPTER 01 기초 다지기 4\n'
                        'CHAPTER 02 고급 활용 8\n')
        pages[6] = '# CHAPTER 01 기초 다지기\n본문'
        pages[10] = '# CHAPTER 02 고급 활용\n본문'
        _write_pepper(pepper, pages)
        cache = _clean_cache(range(1, 12))
        return pepper, pages, cache

    def test_toc_primary_with_heading_verify(self):
        with tempfile.TemporaryDirectory() as td:
            pepper, pages, cache = self._setup_book(td)
            res = at.build_toc(page_texts=pages, bbox_cache=cache,
                               pepper_dir=pepper)
            self.assertEqual(res['source'], 'toc')
            self.assertEqual(res['offset'], 2)
            self.assertEqual(len(res['entries']), 2)
            self.assertEqual([e['pdf_page'] for e in res['entries']], [6, 10])
            self.assertEqual(res['stats']['heading_verify']['matched'], 2)

    def test_headings_fallback_when_no_toc(self):
        with tempfile.TemporaryDirectory() as td:
            pepper, pages, cache = self._setup_book(td, with_toc=False)
            res = at.build_toc(page_texts=pages, bbox_cache=cache,
                               pepper_dir=pepper)
            # 목차면 없음 → L3 클린 헤딩 폴백 (빈 면은 헤딩 없음)
            self.assertEqual(res['source'], 'headings')
            self.assertEqual(len(res['entries']), 2)
            self.assertEqual([e['pdf_page'] for e in res['entries']], [6, 10])
            self.assertTrue(all(e['source'] == 'heading'
                                for e in res['entries']))

    def test_builtin_outline_priority(self):
        with tempfile.TemporaryDirectory() as td:
            pdf = os.path.join(td, 'book.pdf')
            _blank_pdf(pdf, 5)
            out = os.path.join(td, 'with_toc.pdf')
            at.inject_pdf_toc(pdf, [{'title': '1장', 'pdf_page': 2, 'level': 1}],
                              out)
            res = at.build_toc(pdf_path=out)
            self.assertEqual(res['source'], 'outline')
            self.assertEqual(res['entries'][0]['title'], '1장')
            self.assertEqual(res['entries'][0]['pdf_page'], 2)

    def test_nightly_toc_stage_injects_outline(self):
        with tempfile.TemporaryDirectory() as td:
            pepper, pages, cache = self._setup_book(td)
            out_pdf = os.path.join(td, 'book_byImg.pdf')
            _blank_pdf(out_pdf, 11)
            summary = nb._run_toc_stage_safe(out_pdf, pepper, cache, 'auto')
            self.assertTrue(summary['injected'])
            self.assertEqual(summary['source'], 'toc')
            self.assertEqual(summary['entries'], 2)
            import fitz
            doc = fitz.open(out_pdf)
            try:
                toc = doc.get_toc(simple=True)
            finally:
                doc.close()
            self.assertEqual(toc, [[1, 'CHAPTER 01 기초 다지기', 6],
                                   [1, 'CHAPTER 02 고급 활용', 10]])
            # off 면 즉시 None (기본 OFF)
            self.assertIsNone(nb._run_toc_stage_safe(out_pdf, pepper, cache, 'off'))


class TestNightlyCliOptions(unittest.TestCase):
    """⑥ nightly_batch CLI 옵션 파싱 + 기본 OFF."""

    def test_parse_toc_cover_opts(self):
        self.assertEqual(nb._parse_toc_cover_opts([]), ('off', 'off', None))
        self.assertEqual(nb._parse_toc_cover_opts(['--auto-toc']),
                         ('auto', 'off', None))
        self.assertEqual(nb._parse_toc_cover_opts(['--auto-toc', 'off']),
                         ('off', 'off', None))
        self.assertEqual(
            nb._parse_toc_cover_opts(['--auto-toc', 'auto',
                                      '--cover-mode', 'preview']),
            ('auto', 'preview', None))
        err = nb._parse_toc_cover_opts(['--auto-toc', 'bad'])[2]
        self.assertIn('--auto-toc', err)
        err = nb._parse_toc_cover_opts(['--cover-mode', 'nope'])[2]
        self.assertIn('--cover-mode', err)
        err = nb._parse_toc_cover_opts(['--cover-mode'])[2]
        self.assertIn('--cover-mode', err)

    def test_rebuild_book_defaults_off(self):
        import inspect
        sig = inspect.signature(nb.rebuild_book)
        self.assertEqual(sig.parameters['auto_toc'].default, 'off')
        self.assertEqual(sig.parameters['cover_mode'].default, 'off')
        with self.assertRaises(ValueError):
            nb.rebuild_book('/nonexistent', auto_toc='bad')
        with self.assertRaises(ValueError):
            nb.rebuild_book('/nonexistent', cover_mode='bad')


if __name__ == '__main__':
    unittest.main()
