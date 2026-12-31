# -*- coding: utf-8 -*-
r"""text_normalize 단위 테스트 (P01-02-10).

케이스 출처: 176면 실측 텍스트 (count(*) · win\_count · &rarr; · &gt;=/&lt;=)
+ 고아 줄 `니다.` + strip_html→unescape 순서 + MD_DECOR 제거.
"""
import unittest

from text_normalize import (
    normalize_line, strip_html, unescape_entities, unescape_markdown,
    is_orphan_line, join_orphan_context, pepper_plain_lines,
    pepper_align_stream,
)


class TestThreeLineNormalize(unittest.TestCase):
    """①②③ 3줄 정규화."""

    def test_count_star_preserved(self):
        # 176면: SELECT count(*) FROM pg_indexes
        self.assertEqual(
            normalize_line('SELECT count(*) FROM pg_indexes'),
            'SELECT count(*) FROM pg_indexes')

    def test_select_star_preserved(self):
        self.assertEqual(normalize_line('select * from t'), 'select * from t')

    def test_star_in_parens_sum(self):
        self.assertEqual(normalize_line('sum( * )'), 'sum( * )')

    def test_underscore_escape(self):
        # 176면: \text{win\_count} → win\_count 이스케이프 해제
        self.assertEqual(unescape_markdown(r'win\_count'), 'win_count')
        self.assertIn('win_count', normalize_line(r'$\text{win\_count}$'))

    def test_rarr_entity(self):
        # 176면: &rarr; Bitmap Heap Scan
        self.assertEqual(normalize_line('&rarr; Bitmap Heap Scan'),
                         '→ Bitmap Heap Scan')

    def test_gte_lte_entities(self):
        # 176면: &gt;= 300 / &lt;= 450
        self.assertEqual(normalize_line('&gt;= 300'), '>= 300')
        self.assertEqual(normalize_line('&lt;= 450'), '<= 450')

    def test_amp_entity(self):
        self.assertEqual(normalize_line('a &amp; b'), 'a & b')

    def test_strip_html_then_unescape_order(self):
        # strip_html 이후 unescape: 실제 태그는 제거, 엔티티는 디코딩
        self.assertEqual(
            normalize_line('<td>&rarr; Scan (a &gt;= 1)</td>'),
            '→ Scan (a >= 1)')

    def test_escaped_tag_not_removed_by_strip(self):
        # &lt;b&gt;는 실제 태그가 아니므로 strip_html 통과 → unescape로 텍스트 보존
        out = normalize_line('&lt;b&gt;test&lt;/b&gt;')
        self.assertIn('test', out)

    def test_md_decor_removed(self):
        self.assertEqual(normalize_line('**bold** # tag `code`'),
                         'bold tag code')

    def test_md_decor_with_count_star(self):
        # 강조 별표는 제거되되 count(*)의 별표는 보존
        self.assertEqual(normalize_line('**count(*)**'), 'count(*)')

    def test_whitespace_collapse(self):
        self.assertEqual(normalize_line('  a   b\n  c  '), 'a b c')

    def test_page176_query_plan_line(self):
        # 176면 실측 줄 (발췌)
        raw = ('Recheck Cond: (((win_count - loss_count) &gt;= 300) '
               'AND ((win_count - loss_count) &lt;= 450))')
        out = normalize_line(raw)
        self.assertIn('>= 300', out)
        self.assertIn('<= 450', out)
        self.assertNotIn('&gt;', out)
        self.assertNotIn('&lt;', out)


class TestOrphanLines(unittest.TestCase):
    """④ 고아 줄 판정 + 문맥 연결 (BBox 줄 분리 유지)."""

    def test_is_orphan_basic(self):
        self.assertTrue(is_orphan_line('니다.'))
        self.assertTrue(is_orphan_line('다.'))
        self.assertTrue(is_orphan_line('입니다.'))
        self.assertTrue(is_orphan_line('합니다.'))

    def test_not_orphan(self):
        self.assertFalse(is_orphan_line('성능이 개선됩니다.'))
        self.assertFalse(is_orphan_line(''))
        self.assertFalse(is_orphan_line('니다xyz'))

    def test_join_orphan_context(self):
        lines = ['성능이 개선됩', '니다.', '다음 문장']
        joined, spans = join_orphan_context(lines)
        self.assertEqual(joined, ['성능이 개선됩니다.', '다음 문장'])
        self.assertEqual(spans, [(0, 2), (2, 3)])

    def test_join_preserves_original(self):
        lines = ['앞줄', '다.']
        joined, spans = join_orphan_context(lines)
        self.assertEqual(lines, ['앞줄', '다.'])  # 원본 불변
        self.assertEqual(joined, ['앞줄다.'])

    def test_orphan_at_start_not_joined(self):
        # 첫 줄이 고아면 앞줄이 없으므로 그대로 유지
        joined, spans = join_orphan_context(['니다.', '본문'])
        self.assertEqual(joined, ['니다.', '본문'])

    def test_pepper_align_stream(self):
        text = '성능이 개선됩\n니다.\n다음 줄'
        stream, spans = pepper_align_stream(text)
        self.assertEqual(stream, '성능이 개선됩니다.\n다음 줄')
        self.assertEqual(len(spans), 2)


class TestPepperPlainLines(unittest.TestCase):
    def test_empty_lines_dropped(self):
        out = pepper_plain_lines('a\n\nb\n')
        self.assertEqual(out, ['a', 'b'])

    def test_normalize_applied_per_line(self):
        out = pepper_plain_lines('&rarr; x\n**y**')
        self.assertEqual(out, ['→ x', 'y'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
