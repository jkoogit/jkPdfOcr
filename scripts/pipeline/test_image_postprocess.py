# -*- coding: utf-8 -*-
r"""image_postprocess 단위 테스트 (P01-02-16 · 이슈 #41 1차 프로토타입).

검증 항목:
  ① enhance_paper: 오래된 누런 촬영본 평탄화 / 표지·컬러 사진 스킵 /
     이미 흰 면 생략 / off 무변경
  ② mask_border_shadow: 텍스트 BBox+20px 절대 보호 / 그림자 마스킹 /
     이미지 크기 불변
  ③ backup_with_old_version: .01 → .02 자동 증가 / 덮어쓰기 방지
  ④ estimate_skew_deg: 기울어진 합성 이미지에서 각도 근사

실제 req_image/로모/GPU는 건드리지 않는다 (임시 폴더 + 합성 이미지 전용).
"""
import os
import shutil
import sys
import tempfile
import time
import unittest

import numpy as np
from PIL import Image, ImageDraw

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from image_postprocess import (  # noqa: E402
    enhance_paper, mask_border_shadow, estimate_skew_deg,
    backup_with_old_version, bbox_bounds_from_cache, scale_bounds,
    SAFE_MARGIN_PX,
)


def _yellowed_photo_page(w=400, h=560):
    """오래된 누런 촬영본 합성: 누런 배경 + 조명 그라데이션 + 어두운 텍스트 줄.

    실제 누런 종이 특성: 채도는 낮(chroma ~22, skip_color 임계 30 미만)하되
    배경 휘도가 낮고(중앙값 ~200) 조명 그라데이션이 큼 → auto 보정 대상.
    """
    y, x = np.mgrid[0:h, 0:w].astype(np.float32)
    # 누런 종이 (R>G>B, 저채도) + 좌상단 밝고 우하단 어두운 조명 그라데이션
    base_r = 214 - 34 * (x / w) - 22 * (y / h)
    base_g = 206 - 32 * (x / w) - 20 * (y / h)
    base_b = 192 - 28 * (x / w) - 16 * (y / h)
    arr = np.stack([base_r, base_g, base_b], axis=2)
    # 텍스트 줄 (어두한 회색 가로 줄)
    rng = np.random.default_rng(42)
    for row in range(40, h - 40, 24):
        width = int(w * (0.55 + 0.3 * rng.random()))
        arr[row:row + 6, 30:30 + width, :] *= 0.35
    arr = np.clip(arr + rng.normal(0, 3, arr.shape), 0, 255)
    return Image.fromarray(arr.astype(np.uint8), mode='RGB')


def _color_cover_page(w=400, h=560):
    """표지·전면 컬러 사진 합성: 채도 높은 컬러 블록 다수."""
    arr = np.zeros((h, w, 3), dtype=np.float32)
    arr[:, :, 0] = np.linspace(200, 40, w)[None, :]   # 적계: 가로 그라데이션
    arr[:, :, 1] = np.linspace(30, 180, h)[:, None]   # 청계: 세로 그라데이션
    arr[:, :, 2] = 160
    # 흰 여백은 최소한으로 (컬러 비율 높임)
    arr[:20, :, :] = 250
    return Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8), mode='RGB')


def _uniform_white_scan(w=400, h=560):
    """이미 균일한 최근 스캔본: 밝은 흰 배경(252) + 균일 조명 + 옅은 텍스트.

    실제 균일 스캔 특성: 배경 휘도 높음(중앙값 ~250), 조명 균일, 텍스트는
    옅어 배경지도 spread가 작음 → auto 보정 생략(skip_uniform) 대상.
    """
    arr = np.full((h, w, 3), 252.0, dtype=np.float32)
    rng = np.random.default_rng(7)
    arr += rng.normal(0, 1.5, arr.shape)
    # 옅은 텍스트 (배경과 명도 차이 작음 — spread 키우지 않음)
    for row in range(60, h - 60, 48):
        arr[row:row + 4, 40:280, :] = 200
    return Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8), mode='RGB')


def _shadow_page(w=400, h=560, shadow_top=0, shadow_bottom=0,
                 shadow_left=0, shadow_right=0):
    """그림자 띠 포함 페이지: 흰 본문 + 상하좌우 어두운 띠 + 중앙 텍스트."""
    arr = np.full((h, w, 3), 245.0, dtype=np.float32)
    # 텍스트 (본문 중앙)
    for row in range(120, h - 120, 24):
        arr[row:row + 6, 60:340, :] = 50
    # 그림자 띠 (어두운 그라데이션)
    if shadow_top > 0:
        for d in range(shadow_top):
            v = 60 + 120 * (d / shadow_top)
            arr[d, :, :] = v
    if shadow_bottom > 0:
        for d in range(shadow_bottom):
            v = 60 + 120 * (d / shadow_bottom)
            arr[h - 1 - d, :, :] = v
    if shadow_left > 0:
        for d in range(shadow_left):
            v = 60 + 120 * (d / shadow_left)
            arr[:, d, :] = v
    if shadow_right > 0:
        for d in range(shadow_right):
            v = 60 + 120 * (d / shadow_right)
            arr[:, w - 1 - d, :] = v
    return Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8), mode='RGB')


def _skewed_text_page(angle_deg=3.0, w=600, h=800):
    """기울어진 텍스트 합성: 수평 텍스트 줄을 angle_deg 만큼 회전."""
    im = Image.new('L', (w, h), 255)
    d = ImageDraw.Draw(im)
    for row in range(80, h - 80, 40):
        d.rectangle([60, row, w - 60, row + 10], fill=30)
    rotated = im.rotate(angle_deg, fillcolor=255, resample=Image.BILINEAR,
                        expand=False)
    return rotated.convert('RGB')


class TestEnhancePaper(unittest.TestCase):
    """① enhance_paper: 누런 촬영본 평탄화 / 표지 스킵 / 흰 면 생략 / off 무변경."""

    def test_off_returns_same_object(self):
        img = _yellowed_photo_page()
        out, info = enhance_paper(img, mode='off')
        self.assertIs(out, img)
        self.assertEqual(info['action'], 'off')

    def test_yellowed_photo_flattened(self):
        """오래된 누런 촬영본: auto → 적용, 배경 평탄화(배경 중앙값 상승)."""
        img = _yellowed_photo_page()
        before = np.asarray(img.convert('L'), dtype=np.float32)
        out, info = enhance_paper(img, mode='auto')
        self.assertEqual(info['action'], 'applied')
        after = np.asarray(out.convert('L'), dtype=np.float32)
        # 배경(상단 15%) 중앙값이 보정 후 상승 (누런 배경 → 흰 배경 수렴)
        bg_before = float(np.median(before[:int(before.shape[0] * 0.15), :]))
        bg_after = float(np.median(after[:int(after.shape[0] * 0.15), :]))
        self.assertGreater(bg_after, bg_before + 10)
        # 이미지 크기 불변
        self.assertEqual(out.size, img.size)

    def test_color_cover_skipped(self):
        """표지·컬러 사진 면: auto → skip_color (무변경)."""
        img = _color_cover_page()
        out, info = enhance_paper(img, mode='auto')
        self.assertEqual(info['action'], 'skip_color')
        self.assertIs(out, img)
        self.assertGreaterEqual(info['metrics']['color_ratio'], 0.12)

    def test_uniform_white_scan_skipped(self):
        """이미 균일한 최근 스캔본: auto → skip_uniform (무변경)."""
        img = _uniform_white_scan()
        out, info = enhance_paper(img, mode='auto')
        self.assertEqual(info['action'], 'skip_uniform')
        self.assertIs(out, img)

    def test_strong_always_applies(self):
        """strong: 자동 판정 없이 명시적 강보정 (흰 면에도 적용)."""
        img = _uniform_white_scan()
        out, info = enhance_paper(img, mode='strong')
        self.assertEqual(info['action'], 'applied')
        self.assertIsNot(out, img)
        self.assertEqual(out.size, img.size)

    def test_invalid_mode_raises(self):
        with self.assertRaises(ValueError):
            enhance_paper(_uniform_white_scan(), mode='bogus')


class TestMaskBorderShadow(unittest.TestCase):
    """② mask_border_shadow: BBox+20px 절대 보호 / 그림자 마스킹 / 크기 불변."""

    def test_off_returns_same_object(self):
        img = _shadow_page()
        out, info = mask_border_shadow(img, (60, 120, 340, 440), mode='off')
        self.assertIs(out, img)
        self.assertEqual(info['action'], 'off')

    def test_shadow_masked_and_size_unchanged(self):
        """상단 50px 그림자: 검출·마스킹, 이미지 크기 불변."""
        img = _shadow_page(shadow_top=50)
        bounds = (60, 120, 340, 440)
        out, info = mask_border_shadow(img, bounds, mode='auto')
        self.assertEqual(info['action'], 'applied')
        self.assertGreaterEqual(info['sides']['top'], 3)
        self.assertEqual(out.size, img.size)  # 크기 불변
        arr = np.asarray(out.convert('L'), dtype=np.float32)
        # 상단 그림자 밴드는 흰색(255)으로 마스킹
        self.assertGreater(float(arr[0, :].mean()), 250)
        # 보호선(텍스트 영역) 불변 — y=120-20=100 지점은 원본과 동일
        orig = np.asarray(img.convert('L'), dtype=np.float32)
        self.assertLess(float(arr[120, 60:340].mean()), 100)  # 텍스트 유지

    def test_protect_line_absolute(self):
        """BBox+20px 하드 보호선: 보호선 안쪽 화소는 절대 변경 없음."""
        img = _shadow_page(shadow_top=80, shadow_bottom=60)
        bounds = (60, 120, 340, 440)
        out, info = mask_border_shadow(img, bounds, mode='auto')
        orig = np.asarray(img, dtype=np.float32)
        after = np.asarray(out, dtype=np.float32)
        # 보호선: (60-20, 120-20, 340+20, 440+20) = (40, 100, 360, 460)
        px0 = 60 - SAFE_MARGIN_PX
        py0 = 120 - SAFE_MARGIN_PX
        px1 = 340 + SAFE_MARGIN_PX
        py1 = 440 + SAFE_MARGIN_PX
        # 보호선 안쪽은 완전 동일 (그림자 80px가 보호선 y=100까지 침범 시도해도)
        np.testing.assert_array_equal(
            after[py0:py1, px0:px1, :], orig[py0:py1, px0:px1, :])

    def test_no_shadow_no_change(self):
        """그림자 없는 페이지: no_shadow (무변경)."""
        img = _shadow_page()  # 그림자 띠 없음
        out, info = mask_border_shadow(img, (60, 120, 340, 440), mode='auto')
        self.assertEqual(info['action'], 'no_shadow')
        self.assertEqual(info['sides'], {'top': 0, 'bottom': 0,
                                         'left': 0, 'right': 0})
        self.assertIs(out, img)

    def test_bbox_bounds_from_cache_and_scale(self):
        """캐시 항목 → 외곽 → 픽스 스케일 변환 검증."""
        entry = {'lines': [
            {'text': 'a', 'x': 10.0, 'y': 20.0, 'width': 100.0, 'height': 12.0},
            {'text': 'b', 'x': 30.0, 'y': 200.0, 'width': 80.0, 'height': 14.0},
        ], 'width': 400.0, 'height': 600.0}
        bounds = bbox_bounds_from_cache(entry)
        self.assertEqual(bounds, (10.0, 20.0, 110.0, 214.0))
        scaled = scale_bounds(bounds, 400.0, 600.0, 800, 1200)
        self.assertEqual(scaled, (20.0, 40.0, 220.0, 428.0))
        self.assertIsNone(bbox_bounds_from_cache({'lines': []}))


class TestBackupWithOldVersion(unittest.TestCase):
    """③ backup_with_old_version: .01 → .02 자동 증가 / 덮어쓰기 방지."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='p010216_backup_')
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def test_missing_file_returns_none(self):
        p = os.path.join(self.tmp, 'nope.pdf')
        self.assertIsNone(backup_with_old_version(p))

    def test_first_backup_uses_01(self):
        p = os.path.join(self.tmp, 'book_byImg.pdf')
        with open(p, 'wb') as f:
            f.write(b'v1')
        yymmdd = time.strftime('%y%m%d')
        backup = backup_with_old_version(p)
        expected = os.path.join(self.tmp, f'book_byImg_old-{yymmdd}.01.pdf')
        self.assertEqual(backup, expected)
        self.assertTrue(os.path.isfile(expected))
        self.assertFalse(os.path.exists(p))  # 원본은 리네임됨

    def test_same_day_increments_02_03(self):
        p = os.path.join(self.tmp, 'book_byImg.pdf')
        yymmdd = time.strftime('%y%m%d')
        # 이미 .01 존재 → .02 생성
        with open(os.path.join(self.tmp, f'book_byImg_old-{yymmdd}.01.pdf'),
                  'wb') as f:
            f.write(b'old')
        with open(p, 'wb') as f:
            f.write(b'v2')
        backup = backup_with_old_version(p)
        self.assertTrue(backup.endswith(f'book_byImg_old-{yymmdd}.02.pdf'))
        # .01 내용 보존 (덮어쓰기 방지)
        with open(os.path.join(self.tmp, f'book_byImg_old-{yymmdd}.01.pdf'),
                  'rb') as f:
            self.assertEqual(f.read(), b'old')
        # 다시 생성 → .03
        with open(p, 'wb') as f:
            f.write(b'v3')
        backup2 = backup_with_old_version(p)
        self.assertTrue(backup2.endswith(f'book_byImg_old-{yymmdd}.03.pdf'))

    def test_extension_preserved(self):
        p = os.path.join(self.tmp, 'page.001.jpg')
        with open(p, 'wb') as f:
            f.write(b'jpg')
        backup = backup_with_old_version(p)
        self.assertTrue(backup.endswith('.jpg'))
        self.assertIn('_old-', os.path.basename(backup))


class TestEstimateSkewDeg(unittest.TestCase):
    """④ estimate_skew_deg: 기울어진 합성 이미지에서 각도 근사."""

    def test_straight_page_near_zero(self):
        img = _skewed_text_page(angle_deg=0.0)
        skew = estimate_skew_deg(img)
        self.assertLessEqual(abs(skew), 1.0)

    def test_skewed_page_approximation(self):
        """3도 기울어진 페이지: ±1.5도 내 근사."""
        img = _skewed_text_page(angle_deg=3.0)
        skew = estimate_skew_deg(img)
        self.assertLessEqual(abs(skew - 3.0), 1.5)

    def test_negative_skew(self):
        """-4도 기울어진 페이지: 부호 포함 근사."""
        img = _skewed_text_page(angle_deg=-4.0)
        skew = estimate_skew_deg(img)
        self.assertLessEqual(abs(skew - (-4.0)), 1.5)

    def test_blank_page_returns_zero(self):
        img = Image.new('RGB', (200, 300), 'white')
        self.assertEqual(estimate_skew_deg(img), 0.0)

    def test_invalid_type_raises(self):
        with self.assertRaises(TypeError):
            estimate_skew_deg('not an image')


if __name__ == '__main__':
    unittest.main(verbosity=2)
