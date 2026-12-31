# -*- coding: utf-8 -*-
"""zip 하위폴더 지원 + 임시 폴더 정리 + 원본 이동 단위테스트 (P01-02-13).

검증 항목:
  ① extract_zip_pages: 중첩 하위폴더 .jpg/.jpeg/.png 누락 없이 상대경로 정렬 추출
     (비이미지 파일·중첩 zip·__MACOSX 잔재 무시, 대소문자 확장자 허용)
  ② 임시 해제 폴더: 처리 실패 시에도 shutil.rmtree로 삭제 (finally 보장)
  ③ 원본 이동: 성공 → req_done\\{yymmdd}\\, 실패 → req_fail\\{yymmdd}\\
     (원본 .zip만 이동, 대상 존재 시 거부)

실제 req_image/req_pdf/로모/GPU는 건드리지 않는다 (임시 폴더 전용).
"""
import os
import shutil
import sys
import tempfile
import unittest
import zipfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import nightly_batch as nb  # noqa: E402


def _make_zip(zip_path, entries):
    """entries: {arcname: bytes} → zip 생성."""
    os.makedirs(os.path.dirname(zip_path), exist_ok=True)
    with zipfile.ZipFile(zip_path, 'w', zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)


def _png_bytes():
    """1x1 PNG (실제 이미지 파일로 동작해야 함)."""
    import io
    from PIL import Image
    buf = io.BytesIO()
    Image.new('RGB', (8, 8), 'white').save(buf, format='PNG')
    return buf.getvalue()


class TestExtractZipPagesRecursive(unittest.TestCase):
    """① zip 하위폴더 재귀 추출 (os.walk)."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='p010213_zip_')
        self.zip_path = os.path.join(self.tmp, 'book.zip')
        self.out_dir = os.path.join(self.tmp, 'out')

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_nested_subfolders_extracted_sorted(self):
        """중첩 하위폴더 이미지가 상대경로 정렬 순서로 누락 없이 추출."""
        _make_zip(self.zip_path, {
            'page_001.jpg': b'x',
            'sub1/page_002.jpg': b'x',
            'sub1/deep/page_003.png': _png_bytes(),
            'sub2/page_004.jpeg': b'x',
        })
        pages = nb.extract_zip_pages(self.zip_path, self.out_dir)
        # 4면 모두 추출 (누락 0)
        self.assertEqual(len(pages), 4)
        # 면번호 1-based 연속
        self.assertEqual([pg for pg, _ in pages], [1, 2, 3, 4])
        # 상대경로 정렬: page_001 < sub1/deep/page_003 < sub1/page_002 < sub2/page_004
        rels = [os.path.relpath(p, self.out_dir).replace(os.sep, '/')
                for _, p in pages]
        self.assertEqual(rels, ['page_001.jpg', 'sub1/deep/page_003.png',
                                'sub1/page_002.jpg', 'sub2/page_004.jpeg'])
        # 모든 파일 실존
        for _pg, p in pages:
            self.assertTrue(os.path.isfile(p), p)

    def test_non_images_ignored(self):
        """비이미지 파일(CZUR 텍스트·중첩 zip·__MACOSX 잔재)은 추출 제외."""
        _make_zip(self.zip_path, {
            'page_001.jpg': b'x',
            'ocr_text.txt': b'CZUR text layer',
            'inner.zip': b'PK\x03\x04fake',
            '__MACOSX/._page_001.jpg': b'junk',
            'sub1/page_002.png': _png_bytes(),
            'readme.md': b'# notes',
        })
        pages = nb.extract_zip_pages(self.zip_path, self.out_dir)
        self.assertEqual(len(pages), 2)
        rels = sorted(os.path.relpath(p, self.out_dir).replace(os.sep, '/')
                      for _, p in pages)
        self.assertEqual(rels, ['page_001.jpg', 'sub1/page_002.png'])

    def test_flat_zip_backward_compatible(self):
        """플랫 zip(기존 형식)도 동일하게 동작 — 회귀 방지."""
        _make_zip(self.zip_path, {
            'image00001.jpg': b'x',
            'image00003.jpg': b'x',
            'image00004.jpg': b'x',
        })
        pages = nb.extract_zip_pages(self.zip_path, self.out_dir)
        self.assertEqual([pg for pg, _ in pages], [1, 2, 3])
        names = [os.path.basename(p) for _, p in pages]
        self.assertEqual(names, ['image00001.jpg', 'image00003.jpg',
                                 'image00004.jpg'])

    def test_case_insensitive_extensions(self):
        """.JPG/.JPEG/.PNG 대문자 확장자도 추출."""
        _make_zip(self.zip_path, {
            'a.JPG': b'x',
            'b.JPEG': b'x',
            'c.PNG': _png_bytes(),
            'd.gif': b'x',
        })
        pages = nb.extract_zip_pages(self.zip_path, self.out_dir)
        self.assertEqual(len(pages), 3)

    def test_korean_filenames(self):
        """한글 파일명 zip 엔트리도 정상 추출 (실전 req_image zip 형식)."""
        _make_zip(self.zip_path, {
            '도메인 주도 설계.pdf_page_001.jpg': b'x',
            '하위/도메인 주도 설계.pdf_page_002.jpg': b'x',
        })
        pages = nb.extract_zip_pages(self.zip_path, self.out_dir)
        self.assertEqual(len(pages), 2)
        for _pg, p in pages:
            self.assertTrue(os.path.isfile(p))


class TestTempCleanupAndMove(unittest.TestCase):
    """② 임시 해제 폴더 삭제 + ③ 원본 이동 (req_done/req_fail)."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='p010213_move_')
        # 모듈 상수를 임시 폴더로 패치 (실제 req_* 폴더 무접촉)
        self._orig = {k: getattr(nb, k) for k in
                      ('REQ_IMAGE', 'REQ_DONE', 'REQ_FAIL', 'RES_OCR')}
        nb.REQ_IMAGE = os.path.join(self.tmp, 'req_image')
        nb.REQ_DONE = os.path.join(self.tmp, 'req_done')
        nb.REQ_FAIL = os.path.join(self.tmp, 'req_fail')
        nb.RES_OCR = os.path.join(self.tmp, 'res_ocr')
        for d in (nb.REQ_IMAGE, nb.REQ_DONE, nb.REQ_FAIL, nb.RES_OCR):
            os.makedirs(d, exist_ok=True)

    def tearDown(self):
        for k, v in self._orig.items():
            setattr(nb, k, v)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_extract_dir_removed_on_failure(self):
        """이미지 없는 zip → process_job 실패해도 임시 해제 폴더는 삭제."""
        zip_path = os.path.join(nb.REQ_IMAGE, 'empty.zip')
        _make_zip(zip_path, {'readme.txt': b'no images here'})
        with self.assertRaises(RuntimeError):
            nb.process_job('image_zip', zip_path, '261231')
        # 임시 해제 폴더(_pages)가 남아 있으면 안 됨
        work_root = os.path.join(nb.RES_OCR, '261231', 'empty')
        extract_dir = os.path.join(work_root, '_pages')
        self.assertFalse(os.path.isdir(extract_dir),
                         f'임시 폴더 잔존: {extract_dir}')

    def test_move_original_success_to_req_done(self):
        """성공 시 원본 zip만 req_done\\{yymmdd}\\로 이동."""
        zip_path = os.path.join(nb.REQ_IMAGE, 'book.zip')
        _make_zip(zip_path, {'a.jpg': b'x'})
        dest = nb.move_original('image_zip', zip_path, '261231', success=True)
        self.assertEqual(dest, os.path.join(nb.REQ_DONE, '261231', 'book.zip'))
        self.assertTrue(os.path.isfile(dest))
        self.assertFalse(os.path.exists(zip_path))  # 원본 위치에서 사라짐

    def test_move_original_failure_to_req_fail(self):
        """실패 시 원본 zip만 req_fail\\{yymmdd}\\로 이동 (보존)."""
        zip_path = os.path.join(nb.REQ_IMAGE, 'bad.zip')
        _make_zip(zip_path, {'a.jpg': b'x'})
        dest = nb.move_original('image_zip', zip_path, '261231', success=False)
        self.assertEqual(dest, os.path.join(nb.REQ_FAIL, '261231', 'bad.zip'))
        self.assertTrue(os.path.isfile(dest))
        self.assertFalse(os.path.exists(zip_path))

    def test_move_original_refuses_existing_dest(self):
        """이동 대상이 이미 존재하면 거부 (덮어쓰기 방지)."""
        zip_path = os.path.join(nb.REQ_IMAGE, 'dup.zip')
        _make_zip(zip_path, {'a.jpg': b'x'})
        dest_dir = os.path.join(nb.REQ_DONE, '261231')
        os.makedirs(dest_dir, exist_ok=True)
        existing = os.path.join(dest_dir, 'dup.zip')
        _make_zip(existing, {'old.jpg': b'y'})
        with self.assertRaises(RuntimeError):
            nb.move_original('image_zip', zip_path, '261231', success=True)
        # 원본은 제자리 보존
        self.assertTrue(os.path.isfile(zip_path))

    def test_move_original_folder_job(self):
        """폴더 잡도 동일 규칙 (req_image 폴더 → req_done\\{yymmdd}\\)."""
        src = os.path.join(nb.REQ_IMAGE, 'folderbook')
        os.makedirs(src)
        with open(os.path.join(src, 'p1.jpg'), 'wb') as f:
            f.write(b'x')
        dest = nb.move_original('image_dir', src, '261231', success=True)
        self.assertEqual(dest, os.path.join(nb.REQ_DONE, '261231', 'folderbook'))
        self.assertTrue(os.path.isdir(dest))
        self.assertFalse(os.path.exists(src))


class TestBookName(unittest.TestCase):
    """잡 종류별 책 이름 추출."""

    def test_names(self):
        self.assertEqual(nb.book_name('image_zip', r'C:\x\도메인 주도 설계.zip'),
                         '도메인 주도 설계')
        self.assertEqual(nb.book_name('pdf', r'C:\x\그냥Postgres_vnxㅁ.pdf'),
                         '그냥Postgres_vnxㅁ')
        self.assertEqual(nb.book_name('image_dir', r'C:\x\사피엔스Ocr'),
                         '사피엔스Ocr')


if __name__ == '__main__':
    unittest.main(verbosity=2)
