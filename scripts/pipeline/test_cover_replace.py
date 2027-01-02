# -*- coding: utf-8 -*-
"""P03-03 표지·끝지 교체(cover_replace.py) 단위 테스트.

검증 항목(이슈 #41 4번 확정 결정):
  ① `cover` 비율 채우기(가로/세로 캔버스, 중앙 크롭, 왜곡 금지)
  ② `ALADIN_TTB_KEY` 미설정 시 안전 skip (네트워크 0회)
  ③ preview 후보 반환 vs auto 선택 계약 (analysis=자동 적용 / service=preview)
  ④ 끝지(뒤표지) 없음·저해상도 → 원본 유지, 고해상도 → 교체
  ⑤ ISBN 추출·체크섬 + run_cover_stage 임시 면 이미지 교체
"""
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cover_replace as cr  # noqa: E402


def _isbn13(prefix12):
    assert len(prefix12) == 12 and prefix12.isdigit()
    s = sum((1 if i % 2 == 0 else 3) * int(d) for i, d in enumerate(prefix12))
    return prefix12 + str((10 - s % 10) % 10)


ISBN = _isbn13('978893643412')
ISBN_OTHER = _isbn13('978893643413')


def _img_bytes(w, h, color=(200, 30, 30)):
    buf = io.BytesIO()
    Image.new('RGB', (w, h), color).save(buf, format='PNG')
    return buf.getvalue()


class FakeAladinProvider(cr.AladinProvider):
    """알라딘 Open API 응답·이미지 다운로드를 모킹한 제공자."""

    def __init__(self, items=None, image_bytes=None, ttb_key='dummy-key'):
        self.calls = []
        self.image_calls = []

        def _http(url):
            self.calls.append(url)
            return {'item': items or []}

        def _download(url):
            self.image_calls.append(url)
            return image_bytes

        super().__init__(ttb_key=ttb_key, http_get=_http, download=_download)


def _aladin_items(isbn=ISBN, cover_url='http://cover.example/front.jpg'):
    return [{
        'title': '테스트 도서', 'author': '저자', 'publisher': '출판사',
        'isbn13': isbn, 'cover': cover_url}]


class TestFitCoverImage(unittest.TestCase):
    """① fit=cover — 비율 유지 + 중앙 크롭 + 왜곡 없음."""

    def test_wide_source_to_square_canvas_center_crop(self):
        src = Image.new('RGB', (400, 200), (0, 200, 0))   # 가운데 초록
        src.paste(Image.new('RGB', (100, 200), (220, 0, 0)), (0, 0))    # 좌 빨강
        src.paste(Image.new('RGB', (100, 200), (0, 0, 220)), (300, 0))  # 우 파랑
        out = cr.fit_cover_image(src, (200, 200), fit='cover')
        self.assertEqual(out.size, (200, 200))
        # 중앙 200x200 크롭 → 좌우 빨강/파랑은 잘리고 초록만 남는다
        self.assertEqual(out.getpixel((10, 100)), (0, 200, 0))
        self.assertEqual(out.getpixel((190, 100)), (0, 200, 0))

    def test_tall_source_to_landscape_canvas_center_crop(self):
        src = Image.new('RGB', (200, 400), (0, 200, 0))   # 가운데 초록
        src.paste(Image.new('RGB', (200, 100), (220, 0, 0)), (0, 0))
        src.paste(Image.new('RGB', (200, 100), (0, 0, 220)), (0, 300))
        out = cr.fit_cover_image(src, (300, 150), fit='cover')
        self.assertEqual(out.size, (300, 150))
        self.assertEqual(out.getpixel((150, 75)), (0, 200, 0))

    def test_no_distortion_square_marker_kept(self):
        # 400x200 원본 가운데 40x40 빨간 정사각형 → 100x200 캔버스(scale=1)
        # 비율 유지면 정사각형 그대로여야 한다(늘리기 distortion 이면 깨짐)
        src = Image.new('RGB', (400, 200), (255, 255, 255))
        src.paste(Image.new('RGB', (40, 40), (220, 0, 0)), (180, 80))
        out = cr.fit_cover_image(src, (100, 200), fit='cover')
        self.assertEqual(out.size, (100, 200))
        red = [(x, y) for x in range(100) for y in range(200)
               if out.getpixel((x, y))[0] > 150 and out.getpixel((x, y))[1] < 80]
        xs = [p[0] for p in red]
        ys = [p[1] for p in red]
        self.assertEqual(max(xs) - min(xs) + 1, 40)
        self.assertEqual(max(ys) - min(ys) + 1, 40)

    def test_contain_pads_white_and_invalid_fit_raises(self):
        src = Image.new('RGB', (100, 50), (0, 0, 0))
        out = cr.fit_cover_image(src, (200, 200), fit='contain')
        self.assertEqual(out.size, (200, 200))
        self.assertEqual(out.getpixel((5, 5)), (255, 255, 255))
        self.assertEqual(out.getpixel((100, 100)), (0, 0, 0))
        with self.assertRaises(ValueError):
            cr.fit_cover_image(src, (200, 200), fit='stretch')


class TestAladinSkipAndParsing(unittest.TestCase):
    """② ALADIN_TTB_KEY 미설정 안전 skip + Open API 응답 파싱."""

    def test_missing_key_skips_without_network(self):
        calls = []

        def _fail(url):
            calls.append(url)
            raise AssertionError('네트워크 호출 금지')

        with mock.patch.dict(os.environ, {}, clear=True):
            prov = cr.AladinProvider(http_get=_fail, download=_fail)
            self.assertFalse(prov.available())
            self.assertEqual(prov.skipped_reason(), 'no_api_key')
            self.assertEqual(prov.search_cover(ISBN), [])
            self.assertEqual(calls, [])
            res = cr.resolve_cover('auto', 'analysis', isbn=ISBN, title='책',
                                   providers=[prov, cr.KyoboProvider(),
                                              cr.Yes24Provider()])
        self.assertEqual(res['policy'], 'apply')
        self.assertEqual(res['skipped_reason'], 'no_provider_available')
        self.assertEqual(res['front']['candidates'], [])
        self.assertFalse(res['front']['applied'])
        self.assertFalse(res['back']['applied'])

    def test_aladin_api_parsing_and_url(self):
        prov = FakeAladinProvider(items=_aladin_items(),
                                  image_bytes=_img_bytes(600, 900))
        got = prov.search_cover(ISBN, 'isbn')
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]['isbn13'], ISBN)
        self.assertEqual(got[0]['cover_url'], 'http://cover.example/front.jpg')
        self.assertEqual(got[0]['provider'], 'aladin')
        self.assertIn('QueryType=ISBN13', prov.calls[0])
        self.assertIn('ttbkey=dummy-key', prov.calls[0])
        # 다른 ISBN 후보는 resolve 단계에서 제외된다
        prov2 = FakeAladinProvider(items=_aladin_items(isbn=ISBN_OTHER),
                                   image_bytes=_img_bytes(600, 900))
        res = cr.resolve_cover('preview', 'service', isbn=ISBN, title='책',
                               providers=[prov2])
        self.assertEqual(res['front']['candidates'], [])


class TestPolicyContract(unittest.TestCase):
    """③ analysis=자동 적용 / service=후보 목록(preview) 계약."""

    def test_effective_policy_matrix(self):
        self.assertEqual(cr.effective_policy('off', 'analysis'), 'off')
        self.assertEqual(cr.effective_policy('off', 'service'), 'off')
        self.assertEqual(cr.effective_policy('preview', 'analysis'), 'preview')
        self.assertEqual(cr.effective_policy('preview', 'service'), 'preview')
        self.assertEqual(cr.effective_policy('auto', 'analysis'), 'apply')
        self.assertEqual(cr.effective_policy('auto', 'service'), 'preview')
        with self.assertRaises(ValueError):
            cr.effective_policy('bad', 'service')
        with self.assertRaises(ValueError):
            cr.effective_policy('auto', 'bad')

    def test_preview_lists_candidates_without_selecting(self):
        prov = FakeAladinProvider(items=_aladin_items(),
                                  image_bytes=_img_bytes(600, 900))
        res = cr.resolve_cover('auto', 'service', isbn=ISBN, title='책',
                               providers=[prov])
        self.assertEqual(res['policy'], 'preview')
        self.assertEqual(len(res['front']['candidates']), 1)
        cand = res['front']['candidates'][0]
        self.assertTrue(cand['high_res'])
        self.assertEqual(cand['width'], 600)
        self.assertNotIn('image_bytes', cand)
        self.assertIsNone(res['front']['selected'])
        self.assertFalse(res['front']['applied'])
        self.assertEqual(res['front']['reason'], 'preview_only')
        self.assertEqual(res['front']['recommendation'], 'replace')

    def test_analysis_auto_selects_high_res(self):
        prov = FakeAladinProvider(items=_aladin_items(),
                                  image_bytes=_img_bytes(600, 900))
        res = cr.resolve_cover('auto', 'analysis', isbn=ISBN, title='책',
                               providers=[prov])
        self.assertEqual(res['policy'], 'apply')
        self.assertIsNotNone(res['front']['selected'])
        self.assertTrue(res['front']['applied'])
        self.assertEqual(res['front']['reason'], 'selected_high_res')
        self.assertEqual(res['front']['selected']['width'], 600)

    def test_low_res_keeps_original(self):
        prov = FakeAladinProvider(items=_aladin_items(),
                                  image_bytes=_img_bytes(120, 180))
        res = cr.resolve_cover('auto', 'analysis', isbn=ISBN, title='책',
                               providers=[prov])
        self.assertIsNone(res['front']['selected'])
        self.assertFalse(res['front']['applied'])
        self.assertEqual(res['front']['reason'], 'low_res')
        self.assertEqual(res['front']['recommendation'], 'keep_original')
        self.assertEqual(len(res['front']['candidates']), 1)


class TestBackCover(unittest.TestCase):
    """④ 끝지 — 교보 미리보기 우선, 없으면/저해상도면 원본 유지."""

    def _kyobo(self, back):
        return cr.KyoboProvider(back_fn=lambda isbn: back)

    def test_high_res_back_cover_selected(self):
        back = {'provider': 'kyobo', 'side': 'back', 'title': '뒤표지',
                'isbn13': ISBN, 'cover_url': 'http://cover.example/back.jpg',
                'width': 800, 'height': 1200, 'image_bytes': _img_bytes(800, 1200)}
        res = cr.resolve_cover('auto', 'analysis', isbn=ISBN, title='책',
                               providers=[self._kyobo(back)])
        self.assertTrue(res['back']['applied'])
        self.assertIsNotNone(res['back']['selected'])
        self.assertEqual(res['back']['reason'], 'selected_high_res')
        self.assertEqual(res['back']['selected']['provider'], 'kyobo')
        # 끝지 없음 → 원본 유지
        res2 = cr.resolve_cover('auto', 'analysis', isbn=ISBN, title='책',
                                providers=[self._kyobo(None)])
        self.assertIsNone(res2['back']['selected'])
        self.assertFalse(res2['back']['applied'])
        self.assertEqual(res2['back']['reason'], 'not_found')

    def test_low_res_back_cover_keeps_original(self):
        back = {'provider': 'kyobo', 'side': 'back', 'title': '뒤표지',
                'isbn13': ISBN, 'width': 100, 'height': 150}
        res = cr.resolve_cover('auto', 'analysis', isbn=ISBN, title='책',
                               providers=[self._kyobo(back)])
        self.assertIsNone(res['back']['selected'])
        self.assertFalse(res['back']['applied'])
        self.assertEqual(res['back']['reason'], 'low_res')
        self.assertEqual(res['back']['recommendation'], 'keep_original')

    def test_kyobo_preview_priority_over_yes24(self):
        calls = []
        ky_back = {'provider': 'kyobo', 'side': 'back', 'title': '교보 뒤표지',
                   'isbn13': ISBN, 'width': 700, 'height': 1000}
        yes_back = {'provider': 'yes24', 'side': 'back', 'title': '예스 뒤표지',
                    'isbn13': ISBN, 'width': 700, 'height': 1000}
        ky = cr.KyoboProvider(
            back_fn=lambda isbn: calls.append('kyobo') or ky_back)
        yes = cr.Yes24Provider(
            back_fn=lambda isbn: calls.append('yes24') or yes_back)
        res = cr.resolve_cover('auto', 'analysis', isbn=ISBN, title='책',
                               providers=[yes, ky])
        self.assertEqual(calls, ['kyobo'])
        self.assertEqual(res['back']['selected']['provider'], 'kyobo')


class TestIsbnAndStage(unittest.TestCase):
    """⑤ ISBN 추출 + run_cover_stage 임시 면 이미지 교체."""

    def test_find_isbn_checksum(self):
        self.assertTrue(cr._isbn13_valid(ISBN))
        self.assertEqual(cr.normalize_isbn('8-93-643-412-0') is None, True)
        text = f'ISBN 978-89-3643-412-X 잘못 / ISBN {ISBN[:3]}-{ISBN[3:6]}-{ISBN[6:9]}-{ISBN[9:12]}-{ISBN[12]}'
        self.assertEqual(cr.find_isbn([text]), ISBN)
        self.assertEqual(cr.find_isbn({1: '표지', 3: f'ISBN {ISBN_OTHER}'}),
                         ISBN_OTHER)
        self.assertIsNone(cr.find_isbn(['ISBN 9788936434129']))  # 체크섬 오류
        # ISBN-10 → ISBN-13 변환 (체크섬 통과분만)
        self.assertEqual(cr.normalize_isbn('89-364-3412-8'), ISBN)

    def test_run_cover_stage_applies_to_temp_pages_in_analysis(self):
        with tempfile.TemporaryDirectory() as td:
            p1 = os.path.join(td, 'pg_001.jpg')
            p2 = os.path.join(td, 'pg_002.jpg')
            Image.new('RGB', (200, 300), (240, 240, 240)).save(p1)
            Image.new('RGB', (200, 300), (10, 10, 10)).save(p2)
            page_imgs = [(1, p1), (2, p2)]
            prov = FakeAladinProvider(items=_aladin_items(),
                                      image_bytes=_img_bytes(600, 900, (180, 20, 20)))
            texts = {1: f'ISBN {ISBN}', 2: '본문'}
            summary = cr.run_cover_stage(page_imgs, texts, '테스트 도서',
                                         'auto', 'analysis', providers=[prov])
            self.assertEqual(summary['policy'], 'apply')
            self.assertTrue(summary['applied'])
            self.assertTrue(summary['front']['applied'])
            self.assertEqual(summary['front']['apply_info']['canvas'], [200, 300])
            with Image.open(p1) as im:
                self.assertEqual(im.size, (200, 300))
                r, g, b = im.convert('RGB').getpixel((100, 150))
                self.assertGreater(r, 150)
                self.assertLess(g, 80)
            # 2면은 그대로
            with Image.open(p2) as im:
                self.assertEqual(im.convert('RGB').getpixel((100, 150)), (10, 10, 10))

    def test_run_cover_stage_service_lists_only(self):
        with tempfile.TemporaryDirectory() as td:
            p1 = os.path.join(td, 'pg_001.jpg')
            Image.new('RGB', (200, 300), (240, 240, 240)).save(p1)
            with open(p1, 'rb') as f:
                before = f.read()
            prov = FakeAladinProvider(items=_aladin_items(),
                                      image_bytes=_img_bytes(600, 900))
            summary = cr.run_cover_stage([(1, p1)], {1: f'ISBN {ISBN}'},
                                         '테스트 도서', 'auto', 'service',
                                         providers=[prov])
            self.assertEqual(summary['policy'], 'preview')
            self.assertFalse(summary['applied'])
            self.assertEqual(len(summary['front']['candidates']), 1)
            with open(p1, 'rb') as f:
                self.assertEqual(f.read(), before)  # 원본 유지

    def test_run_cover_stage_off_is_noop(self):
        summary = cr.run_cover_stage([(1, 'x')], {}, '책', 'off', 'analysis')
        self.assertEqual(summary['policy'], 'off')
        self.assertFalse(summary['applied'])

    def test_apply_cover_replacement_direct(self):
        with tempfile.TemporaryDirectory() as td:
            page = os.path.join(td, 'pg_001.jpg')
            Image.new('RGB', (300, 400), (255, 255, 255)).save(page)
            cover = Image.new('RGB', (100, 50), (0, 120, 240))  # 가로 표지
            info = cr.apply_cover_replacement(page, cover, fit='cover')
            self.assertEqual(info['canvas'], [300, 400])
            with Image.open(page) as im:
                self.assertEqual(im.size, (300, 400))
                r, g, b = im.convert('RGB').getpixel((150, 200))
                self.assertGreater(b, 150)


if __name__ == '__main__':
    unittest.main()
