# -*- coding: utf-8 -*-
r"""image_postprocess 단위 테스트 (P01-02-16 · 이슈 #41 + P01-02-17 v2).

검증 항목:
  ① enhance_paper: 오래된 누런 촬영본 평탄화 / 표지·컬러 사진 스킵 /
     이미 흰 면 생략 / off 무변경
     + v2: auto 순백화 스트레치(배경 255 수렴) / 텍스트 대비 유지 /
       획 유실 방지 / strong ≥ auto / before-after 메트릭
  ② mask_border_shadow: 텍스트 BBox+20px 절대 보호 / 그림자 마스킹 /
     이미지 크기 불변
     + v2: 1px 조기 break 제거(흰 테두리 브리지) / 보호선 불변 회귀
  ②b v2: postprocess_page_image trim → enhance 순서 + post_stats 형식
  ③ backup_with_old_version: .01 → .02 자동 증가 / 덮어쓰기 방지
  ④ estimate_skew_deg: 기울어진 합성 이미지에서 각도 근사
  ⑤ v2: 크기 표준화 — compute_canvas_size / normalize_to_canvas /
     transform_bbox (BBox 좌표 오차 0) / --normalize-size 파싱 /
     build_pdf(normalize_size='max') 통합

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
    postprocess_page_image, compute_canvas_size, normalize_to_canvas,
    transform_bbox, SAFE_MARGIN_PX,
)
import image_postprocess as ip  # noqa: E402  (P01-02-17-01: 내부 참조 비교용)
import nightly_batch as nb  # noqa: E402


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


def _edge_noise_shadow_page(w=400, h=560, white_edge=3, dark_band=10):
    """P01-02-17 v2: 가장자리 흰 테두리 + 어두운 그림자 띠 합성.

    구조 (상단): 흰(255) edge 0~white_edge-1 → 어두운(80) 밴드
    white_edge~white_edge+dark_band-1 → 종이(245). 1px 조기 break 제거
    검증용: depth ≈ white_edge + dark_band (브리지 합산).
    """
    arr = np.full((h, w, 3), 245.0, dtype=np.float32)
    for row in range(120, h - 120, 24):
        arr[row:row + 6, 60:340, :] = 50
    arr[0:white_edge, :, :] = 255.0
    arr[white_edge:white_edge + dark_band, :, :] = 80.0
    return Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8), mode='RGB')


def _shadow_on_yellowed(w=400, h=560, shadow_top=50):
    """P01-02-17 v2: 누런 배경 + 상단 그림자 띠 (trim → enhance 순서 검증)."""
    img = _yellowed_photo_page(w, h)
    arr = np.asarray(img.convert('RGB'), dtype=np.float32).copy()
    for d in range(shadow_top):
        v = 60 + 120 * (d / shadow_top)
        arr[d, :, :] = v
    return Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8), mode='RGB')


def _text_page(w=600, h=900, row_h=6, gap=100, ink_val=30, bg_base=200,
               width_frac=(0.6, 0.9), seed=123, noise=4, yellowed=True):
    """P01-02-17-01: 잉크 면적 제어 합성 텍스트 면 (누런 배경 + 조명 그라데이션).

    잉크 면적 비율 ≈ (row_h/(row_h+gap)) × width_frac 평균 × (사용가능_h/h).
    row_h=6, gap=100 → 약 4% (3~5% 목표). row_h=4, gap=440 → 약 0.7%
    (323면 유사 희소 잉크 — 구버전 lo=p1.5 배경 점프 결함 재현).
    누런 배경 + 좌상단 밝고 우하단 어두운 조명 그라데이션 → auto 보정 대상
    (bright_ratio < 0.6, illum_spread > 12 — skip_uniform 회피).
    """
    rng = np.random.default_rng(seed)
    y, x = np.mgrid[0:h, 0:w].astype(np.float32)
    if yellowed:
        arr = np.stack([
            bg_base + 14 - 34 * (x / w) - 22 * (y / h),
            bg_base + 6 - 32 * (x / w) - 20 * (y / h),
            bg_base - 8 - 28 * (x / w) - 16 * (y / h),
        ], axis=2)
    else:
        arr = np.full((h, w, 3), float(bg_base), dtype=np.float32)
        arr = arr - 20 * (y / h)  # 세로 조명 그라데이션 (spread 확보)
    arr = arr + rng.normal(0, noise, arr.shape)
    yy = 30
    while yy < h - 30:
        width = int(w * (width_frac[0]
                         + (width_frac[1] - width_frac[0]) * rng.random()))
        arr[yy:yy + row_h, 30:30 + width, :] = ink_val
        yy += row_h + gap
    arr = np.clip(arr, 0, 255)
    return Image.fromarray(arr.astype(np.uint8), mode='RGB')


def _divide_lum(img):
    """v1 참조 휘도: enhance_paper divide-only (스트레치 없음) 결과 휘도.

    P01-02-17-01 회귀 비교 기준 — enhance_paper(auto)의 divide 단계와
    동일한 배경지도·게인 공식을 직접 적용한다.
    """
    arr = ip._as_rgb_array(img)
    gray = ip._gray_of(arr)
    h, w = gray.shape
    radius = max(15, min(h, w) // 12)
    bg = ip._background_map(gray, radius)
    out = np.clip(ip._divide_by_background(arr, bg), 0.0, 255.0)
    return ip._gray_of(out)


def _ink_stats(lum, ink_mask):
    """잉크 픽셀 (ink_mask) 휘도 통계 (p1, mean)."""
    if ink_mask.sum() == 0:
        return None, None
    return (float(np.percentile(lum[ink_mask], 1)),
            float(lum[ink_mask].mean()))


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


class TestEnhancePaperV2(unittest.TestCase):
    """P01-02-17 v2 ①: auto 순백화 스트레치 + before/after 메트릭."""

    def test_auto_background_converges_to_white(self):
        """auto 적용 후 배경 중앙값 전→후 상승, 순백(≥248) 수렴."""
        img = _yellowed_photo_page()
        before = np.asarray(img.convert('L'), dtype=np.float32)
        out, info = enhance_paper(img, mode='auto')
        self.assertEqual(info['action'], 'applied')
        after = np.asarray(out.convert('L'), dtype=np.float32)
        h = before.shape[0]
        bg_before = float(np.median(before[:int(h * 0.15), :]))
        bg_after = float(np.median(after[:int(h * 0.15), :]))
        self.assertGreater(bg_after, bg_before + 10)  # 기존 기준 유지
        self.assertGreaterEqual(bg_after, 248)        # v2: 순백 수렴
        self.assertEqual(out.size, img.size)
        # metrics before/after 키 존재
        m = info['metrics']
        for k in ('p50', 'p90', 'p95', 'p99', 'bg_med'):
            self.assertIn(k, m['before'])
            self.assertIn(k, m['after'])

    def test_auto_text_contrast_preserved(self):
        """텍스트 대비 유지: 본문 행이 후에도 어둡게 (배경-텍스트 격차)."""
        img = _yellowed_photo_page()
        out, info = enhance_paper(img, mode='auto')
        self.assertEqual(info['action'], 'applied')
        after = np.asarray(out.convert('L'), dtype=np.float32)
        # 텍스트 행 (row 40~46, col 30~200): 배경 255 vs 텍스트 < 160
        text_med = float(np.median(after[40:46, 30:200]))
        bg_med = float(np.median(after[:40, :]))
        self.assertLess(text_med, 160)
        self.assertGreater(bg_med - text_med, 90)

    def test_auto_no_over_saturation(self):
        """획 유실 방지: 흰 포화 비율 과도하지 않고 어두운 본문 화소 보존."""
        img = _yellowed_photo_page()
        before = np.asarray(img.convert('L'), dtype=np.float32)
        out, info = enhance_paper(img, mode='auto')
        after = np.asarray(out.convert('L'), dtype=np.float32)
        dark_before = float((before < 128).mean())
        dark_after = float((after < 128).mean())
        # 어두운 본문 화소 비율이 크게 줄지 않음 (이진화 아님 — 연속 톤)
        self.assertGreater(dark_after, dark_before * 0.8)
        # 흰 포화가 100%로 수렴하지 않음 (텍스트 영역 존재)
        self.assertLess(float((after >= 250).mean()), 0.95)

    def test_strong_not_weaker_than_auto(self):
        """strong 백화 강도 ≥ auto (균일 스캔 기준 — auto는 skip이나 strong은 적용)."""
        img = _uniform_white_scan()
        out_a, info_a = enhance_paper(img, mode='auto')
        out_s, info_s = enhance_paper(img, mode='strong')
        self.assertEqual(info_a['action'], 'skip_uniform')
        self.assertEqual(info_s['action'], 'applied')
        bg_a = float(np.median(np.asarray(out_a.convert('L'),
                                          dtype=np.float32)[:80, :]))
        bg_s = float(np.median(np.asarray(out_s.convert('L'),
                                          dtype=np.float32)[:80, :]))
        self.assertGreaterEqual(bg_s, bg_a)

    def test_skip_color_unchanged(self):
        """skip_color 판정 유지: 표지 무변경 + after 메트릭 없음."""
        img = _color_cover_page()
        out, info = enhance_paper(img, mode='auto')
        self.assertEqual(info['action'], 'skip_color')
        self.assertIs(out, img)
        self.assertNotIn('after', info['metrics'])

    def test_off_no_metrics(self):
        """off: 동일 객체 + metrics 빈 dict (기존 동작 보존)."""
        img = _yellowed_photo_page()
        out, info = enhance_paper(img, mode='off')
        self.assertIs(out, img)
        self.assertEqual(info['metrics'], {})


class TestStretchInkPreservation01(unittest.TestCase):
    """P01-02-17-01: auto 스트레치 본문 획 보존 회귀.

    결함: lo=p1.5(전체 면적) → 잉크가 면적 1.5% 미만이면 lo가 배경 근처로
    튐 → lum<lo 획이 lo(배경 휘도)로 끌어올려짐(323면 lo=232.8, 잉크
    p1 2.4→127.7). 수정: lo=Otsu 잉크 하단 + lum<=lo 원본 보존.
    검증: (a) 잉크 p1/mean이 v1(divide)보다 밝아지지 않음 (b) 배경 중앙값
    상승 (c) frac>=250 과도하지 않음(획 유실 가드).
    """

    def _auto_and_v1(self, img):
        """(auto 최종 휘도, v1 divide 참조 휘도, 잉크 마스크, info)."""
        gray = ip._gray_of(ip._as_rgb_array(img))
        ink_mask = gray < 128
        lum_v1 = _divide_lum(img)
        out, info = enhance_paper(img, mode='auto')
        lum_v2 = np.asarray(out.convert('L'), dtype=np.float32)
        return lum_v2, lum_v1, ink_mask, info

    def test_sparse_ink_stretch_preserves_ink_direct(self):
        """_soft_white_stretch 직접: 희소 잉크 + 중간톤 배경 (323면 유사 분포).

        구버전 결함 결정론적 재현: 잉크 1% < 1.5% → lo=p1.5(전체)가 배경
        (~190)으로 점프 → lum<lo 잉크가 190으로 끌어올려짐(밝아짐). 수정 후
        lo=Otsu 잉크 하단(~0) + lum<=lo 보존 → 잉크 어둡거나 같음.
        (합성 파이프라인 면은 divide 후 배경 균일 백화로 white_ratio>0.85
        스킵될 수 있어 스트레치 함수를 직접 검증한다.)

        분포: 잉크 1%(0~25) + 중간톤 30%(190~230) + 흰 69%(245~255) —
        이봉분양으로 Otsu가 잉크를 정확히 분리, white_ratio<0.85(스트레치 적용).
        """
        rng = np.random.default_rng(99)
        n = 200000
        n_ink = int(n * 0.01)
        n_mid = int(n * 0.30)
        n_white = n - n_ink - n_mid
        lum = np.concatenate([
            rng.uniform(0, 25, n_ink),       # 잉크 1% (타이트, 어두움)
            rng.uniform(190, 230, n_mid),    # 중간톤 30%
            rng.uniform(245, 255, n_white),  # 흰 69%
        ]).astype(np.float32)
        rng.shuffle(lum)
        lum = lum.reshape(400, 500)  # 2D (H, W) — _soft_white_stretch 입력 형식
        arr = np.stack([lum, lum, lum], axis=2)  # (H, W, 3) 회색 RGB
        lum_v1 = lum.copy()  # v1 참조 = divide 결과 (스트레치 전)
        ink_mask = lum_v1 < 128
        self.assertLess(float(ink_mask.mean()), 0.015)  # 희소 잉크 확인
        # 스트레치 적용 확인 (스킵 조건 아님)
        stretched, sinfo = ip._soft_white_stretch(arr, lum_v1)
        self.assertIsNotNone(stretched)
        lum_v2 = ip._gray_of(np.clip(stretched, 0.0, 255.0))
        v1_p1 = float(np.percentile(lum_v1[ink_mask], 1))
        v2_p1 = float(np.percentile(lum_v2[ink_mask], 1))
        v1_mean = float(lum_v1[ink_mask].mean())
        v2_mean = float(lum_v2[ink_mask].mean())
        # (a) 잉크 p1/mean이 v1보다 밝아지지 않음 (같거나 더 어둡게)
        self.assertLessEqual(v2_p1, v1_p1 + 1.0)
        self.assertLessEqual(v2_mean, v1_mean + 1.0)
        # 구버전 결함 직접 검증: 잉크가 배경(~190)으로 끌어올려지지 않음.
        #   구버전 lo=p1.5(~190) → 잉크 190화 → v2_p1≈190 (실패).
        #   수정 lo=Otsu 잉크 하단(~0) → 잉크 보존 → v2_p1 < 100 (성공).
        self.assertLess(v2_p1, 100.0)
        # 결함 조건 확인: p1.5(배경 점프 값)가 lo(잉크 하단)보다 훨씬 큼
        p15 = float(np.percentile(lum_v1, 1.5))
        self.assertGreater(p15, sinfo['lo'] + 50.0)
        # 배경은 255 쪽으로 (배경 중앙값 상승)
        bg_mask = ~ink_mask
        self.assertGreater(float(np.median(lum_v2[bg_mask])),
                           float(np.median(lum_v1[bg_mask])))

    def test_text_page_3to5pct_ink_preserved(self):
        """글자 면적 3~5% 합성 면: 잉크 보존 + 배경 상승 + frac>=250 가드."""
        # row_h=6, gap=100 → 잉크 ~4% (3~5% 목표)
        img = _text_page(w=600, h=900, row_h=6, gap=100, ink_val=30,
                         bg_base=200, seed=123)
        lum_v2, lum_v1, ink_mask, info = self._auto_and_v1(img)
        self.assertEqual(info['action'], 'applied')
        ink_frac = float(ink_mask.mean())
        self.assertGreaterEqual(ink_frac, 0.02)   # ~4% (허용 범위 2~6%)
        self.assertLessEqual(ink_frac, 0.06)
        v1_p1, v1_mean = _ink_stats(lum_v1, ink_mask)
        v2_p1, v2_mean = _ink_stats(lum_v2, ink_mask)
        # (a) 잉크 보존
        self.assertLessEqual(v2_p1, v1_p1 + 1.0)
        self.assertLessEqual(v2_mean, v1_mean + 1.0)
        # (b) 배경 중앙값: 스트레치가 배경을 어둡게 하지 않고 흰(>=248) 수렴
        h = lum_v2.shape[0]
        bg_v1 = float(np.median(lum_v1[:int(h * 0.15), :]))
        bg_v2 = float(np.median(lum_v2[:int(h * 0.15), :]))
        self.assertGreaterEqual(bg_v2, bg_v1 - 1.0)  # 배경 감소 없음
        self.assertGreaterEqual(bg_v2, 248)          # 흰 수렴
        # (c) frac>=250 과도하지 않음 (획 유실 가드)
        self.assertLess(float((lum_v2 >= 250).mean()), 0.99)

    def test_low_sat_photo_ink_preserved(self):
        """저채도 촬영본 유사(누런 배경 + 조명 그라데이션): 잉크 보존 + 배경 흰 수렴."""
        # row_h=7, gap=120 → 잉크 ~4%, 누런 배경 (chroma < skip_color 임계)
        img = _text_page(w=600, h=900, row_h=7, gap=120, ink_val=30,
                         bg_base=200, seed=7, yellowed=True)
        lum_v2, lum_v1, ink_mask, info = self._auto_and_v1(img)
        self.assertEqual(info['action'], 'applied')
        v1_p1, v1_mean = _ink_stats(lum_v1, ink_mask)
        v2_p1, v2_mean = _ink_stats(lum_v2, ink_mask)
        # (a) 잉크 보존
        self.assertLessEqual(v2_p1, v1_p1 + 1.0)
        self.assertLessEqual(v2_mean, v1_mean + 1.0)
        # (b) 배경 중앙값: 감소 없음 + 흰 수렴
        h = lum_v2.shape[0]
        bg_v1 = float(np.median(lum_v1[:int(h * 0.15), :]))
        bg_v2 = float(np.median(lum_v2[:int(h * 0.15), :]))
        self.assertGreaterEqual(bg_v2, bg_v1 - 1.0)
        self.assertGreaterEqual(bg_v2, 248)

    def test_before_after_metrics_use_original_and_final(self):
        """before=원본(divide 전) 휘도, after=최종 결과 + 최종 배경 중앙값.

        P01-02-17-01 메트릭 정정: 구현은 before=divide후, bg_med=전후 동일값
        이라 '전/후' 표가 아님. 수정 후 before=원본, after=최종+최종배경.
        """
        img = _text_page(w=600, h=900, row_h=6, gap=100, seed=123)
        out, info = enhance_paper(img, mode='auto')
        m = info['metrics']
        gray = ip._gray_of(ip._as_rgb_array(img))
        # before p50 ≈ 원본 휘도 p50 (divide 전)
        self.assertAlmostEqual(m['before']['p50'],
                               float(np.percentile(gray, 50)), delta=1.0)
        # after p50 ≈ 최종 결과 p50
        lum_final = np.asarray(out.convert('L'), dtype=np.float32)
        self.assertAlmostEqual(m['after']['p50'],
                               float(np.percentile(lum_final, 50)), delta=1.0)
        # bg_med: before=원본 배경 조명맵 중앙값, after=최종 배경 중앙값(재계산)
        #   누런 면 → 배경 백화로 before < after
        self.assertLess(m['before']['bg_med'], m['after']['bg_med'])


class TestPostprocessOrderV2(unittest.TestCase):
    """P01-02-17 v2 ②: trim → enhance 순서 + post_stats 형식."""

    def test_trim_then_enhance_masks_shadow_to_white(self):
        """그림자 띠 면: trim='auto' + enhance='auto' → 그림자 밴드 255 마스킹."""
        img = _shadow_on_yellowed(shadow_top=50)
        out, einfo, tinfo = postprocess_page_image(
            img, (60, 120, 340, 440), enhance='auto', trim='auto')
        self.assertEqual(tinfo['action'], 'applied')
        self.assertGreaterEqual(tinfo['sides']['top'], 3)
        self.assertEqual(einfo['action'], 'applied')
        arr = np.asarray(out.convert('L'), dtype=np.float32)
        # 검출된 그림자 밴드는 enhance 후에도 흰색(≥250) 유지
        top = tinfo['sides']['top']
        self.assertGreater(float(arr[:top, :].mean()), 250)
        # 보호선(텍스트) 불변 — 누런 페이지 텍스트 행(112~117)은 보정 후에도
        # 어둡게 유지되고 배경 행(125)과 대비 유지
        text_row = float(np.median(arr[113, 40:200]))
        bg_row = float(np.median(arr[125, 40:200]))
        self.assertLess(text_row, 160)
        self.assertGreater(bg_row - text_row, 90)

    def test_postprocess_both_off_passthrough(self):
        """두 모드 모두 off: 입력 동일 객체 + off info."""
        img = _yellowed_photo_page()
        out, einfo, tinfo = postprocess_page_image(img, None)
        self.assertIs(out, img)
        self.assertEqual(einfo['action'], 'off')
        self.assertEqual(tinfo['action'], 'off')

    def test_postprocess_invalid_mode_raises(self):
        img = _yellowed_photo_page()
        with self.assertRaises(ValueError):
            postprocess_page_image(img, None, enhance='bogus')
        with self.assertRaises(ValueError):
            postprocess_page_image(img, None, trim='bogus')

    def test_post_stats_format_via_postprocess_page(self):
        """_postprocess_page → post_stats 키 형식 (P01-02-16 호환) 유지."""
        td = tempfile.mkdtemp(prefix='p010217_stats_')
        self.addCleanup(shutil.rmtree, td, ignore_errors=True)
        img = _shadow_on_yellowed(shadow_top=50)
        p = os.path.join(td, 'pg_001.jpg')
        img.save(p, format='JPEG', quality=90)
        cache = {'1': {'lines': [
            {'text': 'a', 'x': 60.0, 'y': 120.0, 'width': 280.0,
             'height': 320.0}],
            'width': 400.0, 'height': 560.0, 'error': None}}
        post_stats = {}
        drawable = nb._postprocess_page(p, 1, cache, 'auto', 'auto',
                                        post_stats)
        # 반환 드로어블: reportlab ImageReader (후처리 적용 면)
        from reportlab.lib.utils import ImageReader
        self.assertIsInstance(drawable, ImageReader)
        self.assertEqual(drawable.getSize(), img.size)
        # enhance 통계
        self.assertIn('enhance', post_stats)
        self.assertEqual(sum(post_stats['enhance'].values()), 1)
        self.assertIn('1', post_stats['enhance_metrics'])
        em = post_stats['enhance_metrics']['1']
        self.assertIn('metrics', em)
        # trim 통계
        self.assertIn('trim', post_stats)
        self.assertEqual(sum(post_stats['trim'].values()), 1)
        self.assertIn('1', post_stats['trim_detail'])
        sides = post_stats['shadow_sides']
        self.assertEqual(set(sides), {'top', 'bottom', 'left', 'right'})
        self.assertEqual(len(sides['top']), 1)


class TestShadowDepthV2(unittest.TestCase):
    """P01-02-17 v2 ③: 1px 조기 break 제거 + 보호선 회귀 방지."""

    def test_white_edge_bridged_to_shadow(self):
        """흰 3px 테두리 + 어두운 10px 띠 → depth ≈ 13 (브리지 합산)."""
        img = _edge_noise_shadow_page(white_edge=3, dark_band=10)
        out, info = mask_border_shadow(img, (60, 120, 340, 440), mode='auto')
        self.assertEqual(info['action'], 'applied')
        depth = info['sides']['top']
        self.assertGreater(depth, 0)              # 1px 조기 break 회귀 방지
        self.assertAlmostEqual(depth, 13, delta=2)  # 흰 3 + 어두운 10
        arr = np.asarray(out.convert('L'), dtype=np.float32)
        # 검출 깊이만큼 상단이 흰색 마스킹
        self.assertGreater(float(arr[:depth, :].mean()), 250)

    def test_protect_line_absolute_with_bridging(self):
        """브리지 검출에서도 BBox+20px 보호선 안쪽 화소 절대 불변."""
        img = _edge_noise_shadow_page(white_edge=3, dark_band=10)
        bounds = (60, 120, 340, 440)
        out, info = mask_border_shadow(img, bounds, mode='auto')
        orig = np.asarray(img, dtype=np.float32)
        after = np.asarray(out, dtype=np.float32)
        px0 = 60 - SAFE_MARGIN_PX
        py0 = 120 - SAFE_MARGIN_PX
        px1 = 340 + SAFE_MARGIN_PX
        py1 = 440 + SAFE_MARGIN_PX
        np.testing.assert_array_equal(
            after[py0:py1, px0:px1, :], orig[py0:py1, px0:px1, :])
        # 보호선 바깥(상단 scan 한도=py0) 이내 깊이만 마스킹
        self.assertLessEqual(info['sides']['top'], py0)

    def test_isolated_dark_noise_not_detected(self):
        """고립 어두운 노이즈 1~2px: SHADOW_MIN_RUN 미만 → no_shadow."""
        arr = np.full((560, 400, 3), 245.0, dtype=np.float32)
        arr[0, :, :] = 80.0   # 1px 노이즈
        arr[1, :, :] = 80.0   # 2px — MIN_RUN(3) 미만
        img = Image.fromarray(arr.astype(np.uint8), mode='RGB')
        out, info = mask_border_shadow(img, (60, 120, 340, 440), mode='auto')
        self.assertEqual(info['action'], 'no_shadow')
        self.assertEqual(info['sides']['top'], 0)
        self.assertIs(out, img)


class TestSizeNormalizeV2(unittest.TestCase):
    """P01-02-17 v2 ⑤: 크기 표준화 — 캔버스/정규화/BBox 변환."""

    def test_compute_canvas_size_max_area(self):
        sizes = [(1, (100, 100)), (2, (200, 300)), (3, (150, 150)),
                 (4, (300, 200))]
        self.assertEqual(compute_canvas_size(sizes), (300, 200, 4))

    def test_compute_canvas_size_tie_break(self):
        """동률: 넓이 → w → h → 면번호 오름차순 결정론적 tie-break."""
        # (100,200)과 (200,100) 모두 넓이 20000 — w 큰 (200,100) 우선
        self.assertEqual(compute_canvas_size([(1, (100, 200)),
                                              (2, (200, 100))]),
                         (200, 100, 2))
        # 넓이·w·h 모두 다르면 면번호 최솟값
        self.assertEqual(compute_canvas_size([(5, (100, 100)),
                                              (3, (100, 100))]),
                         (100, 100, 3))

    def test_compute_canvas_size_empty(self):
        self.assertEqual(compute_canvas_size([]), (0, 0, None))

    def test_normalize_to_canvas_upscale_center(self):
        """비율 유지 확대 + 흰 배경 중앙 배치 + 출력 크기 == 캔버스."""
        im = Image.new('RGB', (100, 50), (10, 20, 30))
        out, scale, pad_x, pad_y = normalize_to_canvas(im, 300, 200)
        self.assertEqual(out.size, (300, 200))
        self.assertAlmostEqual(scale, 3.0)  # min(300/100, 200/50)
        self.assertAlmostEqual(pad_x, 0.0)
        self.assertAlmostEqual(pad_y, (200 - 150) / 2)  # 25
        # 상하 패딩 흰색, 중앙은 원본 색
        self.assertEqual(out.getpixel((150, 5)), (255, 255, 255))
        self.assertEqual(out.getpixel((150, 100)), (10, 20, 30))

    def test_normalize_to_canvas_scale_one(self):
        """캔버스와 동일 크기: scale=1, 패딩 0."""
        im = Image.new('RGB', (200, 100), (7, 8, 9))
        out, scale, pad_x, pad_y = normalize_to_canvas(im, 200, 100)
        self.assertEqual(out.size, (200, 100))
        self.assertAlmostEqual(scale, 1.0)
        self.assertAlmostEqual(pad_x, 0.0)
        self.assertAlmostEqual(pad_y, 0.0)
        self.assertEqual(out.getpixel((100, 50)), (7, 8, 9))

    def test_transform_bbox_baseline_error_zero(self):
        """BBox 좌표 변환 오차 0: 베이스라인 H-(y+h)+fs*K → pad_y+s*(값)."""
        from nightly_batch import BASELINE_K
        bbox = {'x': 37.5, 'y': 120.25, 'width': 210.75, 'height': 14.5}
        s, pad_x, pad_y = 1.2613, 13.7, 42.9
        tb = transform_bbox(bbox, s, pad_x, pad_y)
        # 공식 직접 검증
        self.assertAlmostEqual(tb['x'], pad_x + bbox['x'] * s, delta=1e-9)
        self.assertAlmostEqual(tb['y'], pad_y + bbox['y'] * s, delta=1e-9)
        self.assertAlmostEqual(tb['width'], bbox['width'] * s, delta=1e-9)
        self.assertAlmostEqual(tb['height'], bbox['height'] * s, delta=1e-9)
        # 베이스라인 불변식: 원본 H-(y+h)+fs*K == pad_y + s*(같은 값)
        H_orig, H_canvas = 842.0, 1000.0
        fs = bbox['height'] * 0.85
        baseline_orig = H_orig - (bbox['y'] + bbox['height']) + fs * BASELINE_K
        # 변환 후 draw_invisible_text 동일 공식 (fs' = h'*0.85 = fs*s)
        fs_t = tb['height'] * 0.85
        baseline_t = H_canvas - (tb['y'] + tb['height']) + fs_t * BASELINE_K
        # H_canvas = pad_y*2 + H_orig*s 라면 오차 0 (캔버스-페이지 관계)
        H_canvas_rel = 2 * pad_y + H_orig * s
        baseline_t2 = H_canvas_rel - (tb['y'] + tb['height']) + fs_t * BASELINE_K
        self.assertAlmostEqual(baseline_t2,
                               pad_y + s * baseline_orig, delta=1e-9)

    def test_transform_bbox_does_not_mutate(self):
        bbox = {'x': 1.0, 'y': 2.0, 'width': 3.0, 'height': 4.0}
        tb = transform_bbox(bbox, 2.0, 5.0, 7.0)
        self.assertEqual(bbox, {'x': 1.0, 'y': 2.0, 'width': 3.0,
                                'height': 4.0})
        self.assertEqual(tb['x'], 7.0)


class TestNormalizeSizeCliV2(unittest.TestCase):
    """P01-02-17 v2 ⑤: --normalize-size 파싱 + build_pdf 통합."""

    def test_parse_default_off(self):
        e, t, m, ns, err = nb._parse_postprocess_opts([])
        self.assertIsNone(err)
        self.assertEqual((e, t, m, ns), ('off', 'off', 'service', 'off'))

    def test_parse_max_allowed(self):
        e, t, m, ns, err = nb._parse_postprocess_opts(
            ['--enhance-paper', 'auto', '--trim-shadow', 'auto',
             '--normalize-size', 'max', '--mode', 'analysis'])
        self.assertIsNone(err)
        self.assertEqual((e, t, m, ns),
                         ('auto', 'auto', 'analysis', 'max'))

    def test_parse_invalid_raises_err(self):
        _e, _t, _m, _ns, err = nb._parse_postprocess_opts(
            ['--normalize-size', 'bogus'])
        self.assertIsNotNone(err)
        self.assertIn('--normalize-size', err)
        _e, _t, _m, _ns, err2 = nb._parse_postprocess_opts(
            ['--normalize-size'])
        self.assertIsNotNone(err2)

    def test_build_pdf_normalize_max_integration(self):
        """합성 4면 build_pdf(normalize_size='max'): 페이지==캔버스 + 조립 성공."""
        td = tempfile.mkdtemp(prefix='p010217_build_')
        self.addCleanup(shutil.rmtree, td, ignore_errors=True)
        img_dir = os.path.join(td, 'imgs')
        os.makedirs(img_dir)
        pepper_dir = os.path.join(td, 'pepper')
        os.makedirs(pepper_dir)
        # 면 크기: (100,150) (120,180) (200,300) (110,160) → 캔버스 (200,300)
        sizes = [(100, 150), (120, 180), (200, 300), (110, 160)]
        page_imgs = []
        cache = {}
        for i, (w, h) in enumerate(sizes, 1):
            p = os.path.join(img_dir, f'p{i}.jpg')
            arr = np.full((h, w, 3), 240, dtype=np.uint8)
            arr[h // 4: h // 4 + 8, w // 8: w * 3 // 4, :] = 60  # 텍스트 줄
            Image.fromarray(arr, mode='RGB').save(p, format='JPEG',
                                                  quality=90)
            page_imgs.append((i, p))
            cache[str(i)] = {
                'seconds': 1.0,
                'lines': [{'text': f'line {i}', 'x': w * 0.1, 'y': h * 0.2,
                           'width': w * 0.6, 'height': h * 0.03}],
                'width': float(w), 'height': float(h), 'error': None,
            }
        out = os.path.join(td, 'out.pdf')
        post_stats = {}
        stats = nb.build_pdf(page_imgs, out, cache, pepper_dir, 'DOC-TEST',
                             'test-v2', post_stats=post_stats,
                             normalize_size='max')
        self.assertTrue(os.path.isfile(out))
        self.assertEqual(stats['white'] + stats['no_bbox_fallback'], 0)
        from pypdf import PdfReader
        reader = PdfReader(out)
        self.assertEqual(len(reader.pages), 4)
        # 모든 페이지 크기 == 캔버스 (200, 300)
        for i, page in enumerate(reader.pages, 1):
            mb = page.mediabox
            self.assertAlmostEqual(float(mb.width), 200.0, delta=0.5)
            self.assertAlmostEqual(float(mb.height), 300.0, delta=0.5)
        # 텍스트 레이어 존재 (조립 성공)
        for i, page in enumerate(reader.pages, 1):
            self.assertIn(f'line {i}', page.extract_text() or '')
        # size_normalize 통계
        sn = post_stats['size_normalize']
        self.assertEqual(sn['mode'], 'max')
        self.assertEqual((sn['canvas_w'], sn['canvas_h']), (200, 300))
        self.assertEqual(sn['canvas_page'], 3)
        self.assertEqual(sn['upscaled'], 3)   # 면 1,2,4 확대
        self.assertEqual(sn['same'], 1)       # 면 3 동일
        self.assertEqual(sn['downscaled'], 0)
        self.assertAlmostEqual(sn['scale_min'], 1.0, delta=0.01)
        self.assertGreater(sn['scale_max'], 1.0)

    def test_build_pdf_normalize_off_default(self):
        """기본 off: 면별 캐시 크기 페이지 유지 (기존 동작 보존)."""
        td = tempfile.mkdtemp(prefix='p010217_off_')
        self.addCleanup(shutil.rmtree, td, ignore_errors=True)
        img_dir = os.path.join(td, 'imgs')
        os.makedirs(img_dir)
        pepper_dir = os.path.join(td, 'pepper')
        os.makedirs(pepper_dir)
        page_imgs = []
        cache = {}
        for i, (w, h) in enumerate([(100, 150), (200, 300)], 1):
            p = os.path.join(img_dir, f'p{i}.jpg')
            Image.new('RGB', (w, h), 240).save(p, format='JPEG', quality=90)
            page_imgs.append((i, p))
            cache[str(i)] = {
                'seconds': 1.0,
                'lines': [{'text': f'x{i}', 'x': 5.0, 'y': 10.0,
                           'width': 40.0, 'height': 8.0}],
                'width': float(w), 'height': float(h), 'error': None,
            }
        out = os.path.join(td, 'out.pdf')
        post_stats = {}
        nb.build_pdf(page_imgs, out, cache, pepper_dir, 'DOC-TEST',
                     'test-v2', post_stats=post_stats)
        from pypdf import PdfReader
        reader = PdfReader(out)
        self.assertAlmostEqual(float(reader.pages[0].mediabox.width), 100.0,
                               delta=0.5)
        self.assertAlmostEqual(float(reader.pages[1].mediabox.width), 200.0,
                               delta=0.5)
        self.assertEqual(post_stats['size_normalize']['mode'], 'off')

    def test_build_pdf_bbox_transform_chain(self):
        """max 모드 BBox 변환 체인: 캐시→픽스(면별 비율)→캔버스(scale·pad).

        캐시 좌표계 ≠ 픽스 좌표계 (실제 책: 비율 ~3.8) 재현 — 면별 원본
        픽스/캐시 비율(kx, ky)로 1차 변환 후 캔버스 scale·pad로 2차 변환.
        동일 상대 위치 bbox는 서로 다른 면 크기에서도 동일 캔버스 좌표로
        수렴해야 함 (원본 면 기준 상대 위치 보존 — 텍스트 오차 0%).
        """
        from unittest import mock
        td = tempfile.mkdtemp(prefix='p010217_chain_')
        self.addCleanup(shutil.rmtree, td, ignore_errors=True)
        img_dir = os.path.join(td, 'imgs')
        os.makedirs(img_dir)
        pepper_dir = os.path.join(td, 'pepper')
        os.makedirs(pepper_dir)
        # 면 1: 픽스 (100,150) / 면 2: 픽스 (200,300) — 캔버스 (200,300)
        # 캐시 = 픽스/4 (실제 책과 동일한 별도 좌표계)
        specs = [(1, (100, 150)), (2, (200, 300))]
        page_imgs = []
        cache = {}
        for pg, (w, h) in specs:
            p = os.path.join(img_dir, f'p{pg}.jpg')
            Image.new('RGB', (w, h), 240).save(p, format='JPEG', quality=90)
            page_imgs.append((pg, p))
            # 상대 위치 (0.1, 0.2) — 면별 캐시 크기 대비 동일 비율
            cache[str(pg)] = {
                'seconds': 1.0,
                'lines': [{'text': f't{pg}',
                           'x': w / 4 * 0.1, 'y': h / 4 * 0.2,
                           'width': w / 4 * 0.3, 'height': h / 4 * 0.02}],
                'width': w / 4.0, 'height': h / 4.0, 'error': None,
            }
        out = os.path.join(td, 'out.pdf')
        captured = []
        orig_draw = nb.draw_invisible_text

        def _spy(c, bbox, text, W, H):
            captured.append({'pg_text': text, 'W': W, 'H': H,
                             'bbox': dict(bbox)})
            return orig_draw(c, bbox, text, W, H)

        with mock.patch.object(nb, 'draw_invisible_text', side_effect=_spy):
            nb.build_pdf(page_imgs, out, cache, pepper_dir, 'DOC-TEST',
                         'test-v2', normalize_size='max')
        self.assertEqual(len(captured), 2)
        # 면 1: s=2.0 (100→200, 150→300), pad=(0,0)
        #   캐시 (2.5, 7.5, 7.5, 0.75) → 픽스 ×4 = (10, 30, 30, 3)
        #   → 캔버스 ×2 = (20, 60, 60, 6)
        b1 = captured[0]['bbox']
        self.assertAlmostEqual(b1['x'], 20.0, delta=1e-6)
        self.assertAlmostEqual(b1['y'], 60.0, delta=1e-6)
        self.assertAlmostEqual(b1['width'], 60.0, delta=1e-6)
        self.assertAlmostEqual(b1['height'], 6.0, delta=1e-6)
        # 면 2: s=1.0, pad=(0,0) — 캐시 (5, 15, 15, 1.5) → 픽스 ×4
        #   = (20, 60, 60, 6) → 캔버스 ×1 = 동일 (상대 위치 보존)
        b2 = captured[1]['bbox']
        self.assertAlmostEqual(b2['x'], 20.0, delta=1e-6)
        self.assertAlmostEqual(b2['y'], 60.0, delta=1e-6)
        self.assertAlmostEqual(b2['width'], 60.0, delta=1e-6)
        self.assertAlmostEqual(b2['height'], 6.0, delta=1e-6)
        # 페이지 크기 == 캔버스
        self.assertEqual(captured[0]['W'], 200)
        self.assertEqual(captured[0]['H'], 300)


if __name__ == '__main__':
    unittest.main(verbosity=2)
