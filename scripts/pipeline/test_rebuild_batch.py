# -*- coding: utf-8 -*-
"""BKL-OCR-001 재조립 어댑터(rebuild_batch.py) 단위 테스트 (P03-02)."""
import contextlib
import io
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import rebuild_batch as rb  # noqa: E402


class TestRebuildBatchAdapter(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = td.name
        self.std = os.path.join(self.root, '270101', 'BookA')
        os.makedirs(self.std)
        with open(os.path.join(self.std, 'verify.json'), 'w', encoding='utf-8') as f:
            f.write('{}')
        self.legacy = os.path.join(self.root, '261231', 'EFFECTIVE_JAVA_3E')
        os.makedirs(self.legacy)
        with open(os.path.join(self.root, '261231', 'EFFECTIVE_JAVA_3E_byImg.pdf'),
                  'wb') as f:
            f.write(b'%PDF-1.4')
        self.empty = os.path.join(self.root, '270101', 'NoLayout')
        os.makedirs(self.empty)

    def test_classify_standard_legacy_none(self):
        std = rb.classify_book(self.std)
        self.assertEqual(std['layout'], 'standard')
        self.assertEqual(std['pdf'], os.path.join(self.std, 'BookA_byImg.pdf'))
        leg = rb.classify_book(self.legacy)
        self.assertEqual(leg['layout'], 'legacy')
        self.assertEqual(
            leg['pdf'],
            os.path.join(self.root, '261231', 'EFFECTIVE_JAVA_3E_byImg.pdf'))
        self.assertIsNone(rb.classify_book(self.empty))
        self.assertIsNone(rb.classify_book(os.path.join(self.root, 'missing')))

    def test_plan_standard_and_legacy_commands(self):
        zip_path = os.path.join(self.root, 'req_done', 'EFFECTIVE_JAVA_3E.zip')
        plan, errors = rb.build_plan(
            [self.std, self.legacy], legacy_zip=zip_path,
            nightly_path='NB', script_path='RB')
        self.assertEqual(errors, [])
        self.assertEqual(len(plan), 2)
        self.assertEqual(plan[0]['layout'], 'standard')
        self.assertEqual(plan[0]['cmd'][:4],
                         [sys.executable, '-u', 'NB', '--rebuild'])
        self.assertIn(self.std, plan[0]['cmd'])
        for token in ('--enhance-paper', 'auto', '--trim-shadow', 'auto',
                      '--normalize-size', 'max', '--mode', 'analysis'):
            self.assertIn(token, plan[0]['cmd'])
        self.assertNotIn('--v3-gray', plan[0]['cmd'])
        self.assertEqual(plan[1]['layout'], 'legacy')
        self.assertEqual(plan[1]['cmd'][:5],
                         [sys.executable, '-u', 'RB', '--legacy-book',
                          self.legacy])
        self.assertIn(zip_path, plan[1]['cmd'])
        self.assertIn(plan[1]['pdf'], plan[1]['cmd'])

    def test_plan_v3_gray_flag_and_legacy_zip_required(self):
        opts = dict(rb.DEFAULT_OPTS, v3_color=False)
        plan, errors = rb.build_plan([self.std], opts=opts)
        self.assertEqual(errors, [])
        self.assertIn('--v3-gray', plan[0]['cmd'])
        plan2, errors2 = rb.build_plan([self.legacy], legacy_zip=None)
        self.assertEqual(plan2, [])
        self.assertTrue(any('--legacy-zip' in e for e in errors2))

    def test_main_plan_outputs_without_running(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = rb.main(['--book-dir', self.std, '--book-dir', self.legacy])
        self.assertEqual(rc, 2)  # 레거시 책에 --legacy-zip 없음
        self.assertIn('--legacy-zip', buf.getvalue())
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = rb.main(['--book-dir', self.std])
        self.assertEqual(rc, 0)
        out = buf.getvalue()
        self.assertIn('(standard) BookA', out)
        self.assertIn('--run', out)

    def test_legacy_rebuild_requires_existing_zip(self):
        with self.assertRaises(RuntimeError) as ctx:
            rb.rebuild_legacy_book(
                self.legacy, rb.classify_book(self.legacy)['pdf'],
                os.path.join(self.root, 'no.zip'))
        self.assertIn('원본 zip 없음', str(ctx.exception))


if __name__ == '__main__':
    unittest.main(verbosity=2)
