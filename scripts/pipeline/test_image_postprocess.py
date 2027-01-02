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
  ⑥ P01-02-18 v3: 3중 결정론적 자동 게이트(skip_uniform /
     skip_dark_or_photo / skip_color(vivid_ratio) → v3_clean) · 책상 마스킹
     bbox+20px 보호선·120px 상한 해제 · 중립 그레이·조명 평탄화+스트레치·
     샤픈 · 좌표 정합 · 보고서 게이트 기록

실제 req_image/로모/GPU는 건드리지 않는다 (임시 폴더 + 합성 이미지 전용).
"""
import json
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

    실제 누런 종이 특성: 채도는 낮(chroma ~22, vivid 임계 60 미만)하고
    배경 중앙값 ~171(>= skip_dark_or_photo 하한 160)에 조명 그라데이션이 큼
    → auto 게이트를 통과해 v3_clean 대상.
    """
    y, x = np.mgrid[0:h, 0:w].astype(np.float32)
    # 누런 종이 (R>G>B, 저채도) + 좌상단 밝고 우하단 어두운 조명 그라데이션
    base_r = 228 - 34 * (x / w) - 22 * (y / h)
    base_g = 220 - 32 * (x / w) - 20 * (y / h)
    base_b = 206 - 28 * (x / w) - 16 * (y / h)
    arr = np.stack([base_r, base_g, base_b], axis=2)
    # 텍스트 줄 (어두한 회색 가로 줄)
    rng = np.random.default_rng(42)
    for row in range(40, h - 40, 24):
        width = int(w * (0.55 + 0.3 * rng.random()))
        arr[row:row + 6, 30:30 + width, :] *= 0.35
    arr = np.clip(arr + rng.normal(0, 3, arr.shape), 0, 255)
    return Image.fromarray(arr.astype(np.uint8), mode='RGB')


def _color_cover_page(w=400, h=560):
    """표지·진한 컬러 사진 합성: 밝은 종이 위에 채도 높은(vivid) 컬러 블록.

    vivid_ratio(chroma>=60) ~66% → skip_color. 어두운 화소가 거의 없어
    skip_dark_or_photo를 피하고 skip_color 게이트로 간다.
    """
    arr = np.full((h, w, 3), 248.0, dtype=np.float32)
    arr[40:240, 30:370, :] = (240, 210, 40)    # 노랑
    arr[260:420, 30:200, :] = (40, 200, 220)   # 청록
    arr[260:420, 210:370, :] = (245, 130, 30)  # 주황
    arr[440:520, 30:370, :] = (230, 60, 170)   # 자홍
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
        self.assertEqual(info['action'], 'v3_clean')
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
        """auto 적용 후 배경 중앙값 전→후 상승, 순백(≥248) 수렴 (흑백 레거시 경로)."""
        img = _yellowed_photo_page()
        before = np.asarray(img.convert('L'), dtype=np.float32)
        # P03-01: 순백 수렴은 v3_color=False(--v3-gray) 레거시 경로로 검증한다
        #   (v3_color 기본 ON은 누런 종이의 chroma 14~32 구간을 일부 남김).
        out, info = enhance_paper(img, mode='auto', v3_color=False)
        self.assertEqual(info['action'], 'v3_clean')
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
        self.assertEqual(info['action'], 'v3_clean')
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

    def _auto_and_v1(self, img, v3_color=True):
        """(auto 최종 휘도, v1 divide 참조 휘도, 잉크 마스크, info)."""
        gray = ip._gray_of(ip._as_rgb_array(img))
        ink_mask = gray < 128
        lum_v1 = _divide_lum(img)
        out, info = enhance_paper(img, mode='auto', v3_color=v3_color)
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
        # P03-01: 순백 수렴(≥248)은 흑백 레거시(v3_color=False) 경로로 검증
        lum_v2, lum_v1, ink_mask, info = self._auto_and_v1(img, v3_color=False)
        self.assertEqual(info['action'], 'v3_clean')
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
        # P03-01: 순백 수렴(≥248)은 흑백 레거시(v3_color=False) 경로로 검증
        lum_v2, lum_v1, ink_mask, info = self._auto_and_v1(img, v3_color=False)
        self.assertEqual(info['action'], 'v3_clean')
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
            img, (60, 120, 340, 440), enhance='auto', trim='auto',
            v3_color=False)  # P03-01: 흑백 레거시 경로로 그림자 마스킹 검증
        self.assertEqual(tinfo['action'], 'applied')
        self.assertGreaterEqual(tinfo['sides']['top'], 3)
        self.assertEqual(einfo['action'], 'v3_clean')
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
        e, t, m, ns, vc, err = nb._parse_postprocess_opts([])
        self.assertIsNone(err)
        self.assertEqual((e, t, m, ns), ('off', 'off', 'service', 'off'))
        self.assertTrue(vc)  # P03-01: v3_color 기본 ON

    def test_parse_max_allowed(self):
        e, t, m, ns, vc, err = nb._parse_postprocess_opts(
            ['--enhance-paper', 'auto', '--trim-shadow', 'auto',
             '--normalize-size', 'max', '--mode', 'analysis'])
        self.assertIsNone(err)
        self.assertEqual((e, t, m, ns),
                         ('auto', 'auto', 'analysis', 'max'))
        self.assertTrue(vc)

    def test_parse_v3_gray_flag(self):
        """P03-01: --v3-gray는 v3_color=False (순수 흑백 레거시) — 값 없음."""
        e, t, m, ns, vc, err = nb._parse_postprocess_opts(
            ['--enhance-paper', 'auto', '--trim-shadow', 'auto',
             '--v3-gray'])
        self.assertIsNone(err)
        self.assertEqual((e, t), ('auto', 'auto'))
        self.assertFalse(vc)

    def test_parse_invalid_raises_err(self):
        _e, _t, _m, _ns, _vc, err = nb._parse_postprocess_opts(
            ['--normalize-size', 'bogus'])
        self.assertIsNotNone(err)
        self.assertIn('--normalize-size', err)
        _e, _t, _m, _ns, _vc, err2 = nb._parse_postprocess_opts(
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


def _dark_inverted_box_page(w=500, h=700):
    """어두운 반전 박스 + 흰 글씨 (48·472 유형): skip_dark_or_photo 대상."""
    arr = np.full((h, w, 3), 40.0, dtype=np.float32)
    for row in range(80, h - 80, 40):
        arr[row:row + 12, 60:w - 60, :] = 235.0
    return Image.fromarray(arr.astype(np.uint8), mode='RGB')


def _pale_tinted_body_page(w=420, h=600):
    """옅은 색조 낀 본문 (607 유형): color_ratio 높지만 vivid_ratio<0.05 → v3_clean."""
    y, x = np.mgrid[0:h, 0:w].astype(np.float32)
    r = 236 - 26 * (x / w) - 18 * (y / h)
    g = 226 - 24 * (x / w) - 16 * (y / h)
    b = 196 - 20 * (x / w) - 14 * (y / h)
    arr = np.stack([r, g, b], axis=2)
    for row in range(50, h - 50, 28):
        arr[row:row + 6, 40:w - 40, :] = 70.0  # 잉크 70 (>=60 — dark60 아님)
    return Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8), mode='RGB')


def _desk_border_page(w=700, h=900):
    """책상 여백(밝은 회색 띠) + 종이 + 텍스트: 120px 넘는 마스킹 검증용.

    종이 [180:520]x[160:740], bbox=(240,220,460,680) → 좌우 여백 240px,
    상하 220px. 책상 휘도 ~180 (>=120, bg_med>=160 유지) → v3_clean 통과.
    반환: (PIL.Image, bbox).
    """
    rng = np.random.default_rng(5)
    y, x = np.mgrid[0:h, 0:w].astype(np.float32)
    arr = np.stack([178 + 6 * (x / w), 178 + 4 * (y / h),
                    174 + 3 * (x / w)], axis=2).astype(np.float32)
    x0, x1, y0, y1 = 180, 520, 160, 740
    pr = 242 - 16 * ((x - x0) / (x1 - x0)) - 10 * ((y - y0) / (y1 - y0))
    pg = 240 - 15 * ((x - x0) / (x1 - x0)) - 9 * ((y - y0) / (y1 - y0))
    pb = 234 - 14 * ((x - x0) / (x1 - x0)) - 8 * ((y - y0) / (y1 - y0))
    paper = np.stack([pr, pg, pb], axis=2)
    arr[y0:y1, x0:x1, :] = paper[y0:y1, x0:x1, :]
    arr += rng.normal(0, 2.0, arr.shape)
    for row in range(220, 680, 24):
        arr[row:row + 8, 240:460, :] = 40.0
    return Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8),
                           mode='RGB'), (240, 220, 460, 680)


class TestV3GatesAndCleanScan(unittest.TestCase):
    """⑥ P01-02-18 v3: 3중 게이트 · v3 클린 스캔 · 책상 마스킹 · 보고서."""

    def test_gate_skip_uniform_pure_white(self):
        """순백 균일 이미지: skip_uniform — 같은 객체 반환(무변경)."""
        img = Image.new('RGB', (300, 420), (252, 252, 252))
        out, info = enhance_paper(img, mode='auto')
        self.assertEqual(info['action'], 'skip_uniform')
        self.assertIs(out, img)
        self.assertNotIn('after', info['metrics'])
        # 스킵 전/후 지표는 동일값으로 채운다 (보고서 전/후 표)
        m = info['metrics']
        self.assertEqual(m['bg_med_before'], m['bg_med_after'])
        self.assertEqual(m['ink_p1_before'], m['ink_p1_after'])
        self.assertEqual(m['crop_px'],
                         {'top': 0, 'bottom': 0, 'left': 0, 'right': 0})

    def test_gate_skip_dark_or_photo_dark_box(self):
        """어두운 박스 + 흰 글씨: skip_dark_or_photo — 무변경 스킵."""
        img = _dark_inverted_box_page()
        out, info = enhance_paper(img, mode='auto')
        self.assertEqual(info['action'], 'skip_dark_or_photo')
        self.assertIs(out, img)
        m = info['metrics']
        self.assertGreaterEqual(m['dark_ratio'], 0.25)
        self.assertNotIn('after', m)
        # 보존 확인: 흰 글씨·어두운 박스가 그대로 (skip은 톤 변형 없음)
        self.assertEqual(out, img)

    def test_gate_skip_dark_or_photo_by_bg_med(self):
        """bg_med<160 단독 조건: 중간 어두운 회색 면도 skip_dark_or_photo."""
        arr = np.full((400, 560, 3), 140.0, dtype=np.float32)
        arr[80:320:40, 60:500, :] = 225.0
        img = Image.fromarray(arr.astype(np.uint8), mode='RGB')
        out, info = enhance_paper(img, mode='auto')
        self.assertEqual(info['action'], 'skip_dark_or_photo')
        self.assertIs(out, img)
        self.assertLess(info['metrics']['bg_med'], 160.0)
        self.assertLess(info['metrics']['dark_ratio'], 0.25)

    def test_gate_skip_color_vivid(self):
        """진한 컬러(vivid_ratio>=0.05): skip_color — 무변경 스킵."""
        img = _color_cover_page()
        out, info = enhance_paper(img, mode='auto')
        self.assertEqual(info['action'], 'skip_color')
        self.assertIs(out, img)
        self.assertGreaterEqual(info['metrics']['vivid_ratio'], 0.05)

    def test_gate_pale_tint_body_passes_v3_clean(self):
        """옅은 색조 본문: color_ratio>=0.12여도 vivid_ratio<0.05 → v3_clean 통과."""
        img = _pale_tinted_body_page()
        # P03-01: 중립 그레이스케일 단언은 흑백 레거시(v3_color=False) 경로로 검증
        out, info = enhance_paper(img, mode='auto', v3_color=False)
        self.assertEqual(info['action'], 'v3_clean')
        self.assertNotEqual(out, img)
        m = info['metrics']
        self.assertGreaterEqual(m['color_ratio'], 0.12)   # 구 color_ratio 게이트였으면 스킵
        self.assertLess(m['vivid_ratio'], 0.05)
        self.assertLess(m['dark_ratio'], 0.25)
        self.assertGreaterEqual(m['bg_med'], 160.0)
        # ② 중립 그레이스케일 — RGB 채널이 같은 회색
        arr = np.asarray(out)
        self.assertTrue((arr[..., 0] == arr[..., 1]).all())
        self.assertTrue((arr[..., 1] == arr[..., 2]).all())
        # 잉크 진해짐 · 크기 불변
        self.assertLessEqual(m['ink_p1_after'], m['ink_p1_before'] + 1.0)
        self.assertEqual(out.size, img.size)
        self.assertEqual(m['crop_px'],
                         {'top': 0, 'bottom': 0, 'left': 0, 'right': 0})

    def test_gate_order_and_thresholds(self):
        """게이트 순서 고정(skip_uniform → dark → color → v3_clean) + 경계값."""
        f = ip._auto_enhance_action
        base = {'bg_med': 200.0, 'illum_spread': 30.0, 'bright_ratio': 0.1,
                'dark_ratio': 0.05, 'dark60': 0.01, 'vivid_ratio': 0.0}
        self.assertEqual(f(dict(base)), 'v3_clean')
        # ① 균일 스킵이 최우선 — 진한 컬러·어두움 지표가 있어도 균일이면 skip_uniform
        u = dict(base, bg_med=240.0, illum_spread=8.0,
                 vivid_ratio=0.2, dark_ratio=0.9)
        self.assertEqual(f(u), 'skip_uniform')
        ub = dict(base, bright_ratio=0.60, illum_spread=12.0)
        self.assertEqual(f(ub), 'skip_uniform')
        # ② dark가 color보다 먼저
        d = dict(base, dark_ratio=0.25, vivid_ratio=0.2)
        self.assertEqual(f(d), 'skip_dark_or_photo')
        self.assertEqual(f(dict(base, dark60=0.10)), 'skip_dark_or_photo')
        self.assertEqual(f(dict(base, bg_med=159.9)), 'skip_dark_or_photo')
        # ③ vivid_ratio 경계 0.05
        self.assertEqual(f(dict(base, vivid_ratio=0.05)), 'skip_color')
        self.assertEqual(f(dict(base, vivid_ratio=0.049)), 'v3_clean')

    def test_desk_mask_lifts_120px_limit(self):
        """책상 여백 240px: 120px 상한 없이 마스킹 + 전/후 지표 기록."""
        img, bbox = _desk_border_page()
        gray = ip._gray_of(ip._as_rgb_array(img))
        mi = ip.detect_desk_mask(gray, bbox)
        for side in ('top', 'bottom', 'left', 'right'):
            self.assertGreater(mi[side]['mask_px'], 120, side)
        out, info = enhance_paper(img, mode='auto', bbox=bbox, desk_mask=True)
        self.assertEqual(info['action'], 'v3_clean')
        m = info['metrics']
        crop = m['crop_px']
        for side in ('top', 'bottom', 'left', 'right'):
            self.assertEqual(crop[side], mi[side]['mask_px'])
        # 책상 마스킹 → 흰 종이 · 글자 진해짐
        self.assertGreaterEqual(m['bg_med_after'], 240.0)
        self.assertLessEqual(m['ink_p1_after'], m['ink_p1_before'] + 1.0)
        self.assertEqual(out.size, img.size)  # 크롭 없음 — 좌표계 불변

    def test_desk_mask_protects_bbox_plus_20px(self):
        """책상 마스킹은 BBox+20px 하드 보호선 안쪽을 절대 변경하지 않는다."""
        img, bbox = _desk_border_page()
        gray = ip._gray_of(ip._as_rgb_array(img))
        mi = ip.detect_desk_mask(gray, bbox)
        masked = ip.apply_desk_mask(gray, mi)
        h, w = gray.shape
        x0, y0, x1, y1 = bbox
        px0, py0 = max(0, x0 - SAFE_MARGIN_PX), max(0, y0 - SAFE_MARGIN_PX)
        px1, py1 = min(w, x1 + SAFE_MARGIN_PX), min(h, y1 + SAFE_MARGIN_PX)
        # 보호선 안쪽 화소는 원본과 완전 동일
        np.testing.assert_array_equal(masked[py0:py1, px0:px1],
                                      gray[py0:py1, px0:px1])
        # 마스킹된 바깥 띠는 255(흰색)
        self.assertTrue((masked[:mi['top']['mask_px'], :] == 255.0).all())
        # 마스킹 깊이는 보호선을 침범하지 않는다 (margin - (20+1) 이하)
        self.assertLessEqual(mi['top']['mask_px'], y0 - SAFE_MARGIN_PX - 1)
        self.assertLessEqual(mi['left']['mask_px'], x0 - SAFE_MARGIN_PX - 1)

    def test_desk_mask_noop_when_bbox_near_edge(self):
        """bbox가 가장자리 가까우면(margin<=20) 책상 마스킹 없음 — 보호선 불침범."""
        img, _bbox = _desk_border_page()
        gray = ip._gray_of(ip._as_rgb_array(img))
        near = (10, 10, 200, 300)  # 좌·상 margin 10 <= 20
        mi = ip.detect_desk_mask(gray, near)
        self.assertEqual(mi['top']['mask_px'], 0)
        self.assertEqual(mi['left']['mask_px'], 0)
        masked = ip.apply_desk_mask(gray, mi)
        np.testing.assert_array_equal(masked, gray)

    def test_desk_mask_skipped_without_bbox(self):
        """bbox=None이면 책상 마스킹 생략(안전) — crop 0, 나머지 v3는 적용."""
        img, _bbox = _desk_border_page()
        out, info = enhance_paper(img, mode='auto', bbox=None, desk_mask=True)
        self.assertEqual(info['action'], 'v3_clean')
        self.assertEqual(info['metrics']['crop_px'],
                         {'top': 0, 'bottom': 0, 'left': 0, 'right': 0})
        self.assertNotIn('desk_detail', info['metrics'])
        self.assertEqual(out.size, img.size)

    def test_postprocess_v3_crop_and_coordinate_invariance(self):
        """postprocess auto+trim: v3_clean → tinfo crop 기록 · 크기 불변(좌표 정합)."""
        img, bbox = _desk_border_page()
        out, einfo, tinfo = postprocess_page_image(
            img, bbox, enhance='auto', trim='auto')
        self.assertEqual(einfo['action'], 'v3_clean')
        self.assertEqual(tinfo['action'], 'applied')
        self.assertEqual(tinfo['sides'], einfo['metrics']['crop_px'])
        # BBox+20px 보호선 좌표 기록
        self.assertEqual(tinfo['protected'], (220, 200, 480, 700))
        self.assertEqual(out.size, img.size)
        # 캔버스 정규화 + transform_bbox 경로에서도 좌표 상대 위치 보존
        canvas, scale, pad_x, pad_y = normalize_to_canvas(out, 900, 1100)
        self.assertEqual(canvas.size, (900, 1100))
        b = {'x': 240.0, 'y': 220.0, 'width': 220.0, 'height': 460.0}
        tb = transform_bbox(b, scale, pad_x, pad_y)
        self.assertAlmostEqual(tb['x'], pad_x + 240.0 * scale, delta=1e-9)
        self.assertAlmostEqual(tb['y'], pad_y + 220.0 * scale, delta=1e-9)

    def test_postprocess_skip_page_preserved(self):
        """스킵 판정 면은 postprocess에서도 원본 보존 — trim 마스킹도 없다."""
        img = _dark_inverted_box_page()
        out, einfo, tinfo = postprocess_page_image(
            img, (60, 80, 440, 620), enhance='auto', trim='auto')
        self.assertEqual(einfo['action'], 'skip_dark_or_photo')
        self.assertIs(out, img)
        self.assertEqual(tinfo['action'], 'no_shadow')
        self.assertEqual(tinfo['sides'],
                         {'top': 0, 'bottom': 0, 'left': 0, 'right': 0})

    def test_v3_strong_mode_unchanged_legacy(self):
        """strong은 기존 강보정 유지(action='applied', 자동 판정 없음)."""
        img = _pale_tinted_body_page()
        out, info = enhance_paper(img, mode='strong')
        self.assertEqual(info['action'], 'applied')
        self.assertIsNot(out, img)
        self.assertEqual(out.size, img.size)

    def test_gate_summary_and_report_md(self):
        """_gate_pages_summary·_write_analysis_report: 4사유 수치·면별 상세 기록."""
        _, i_v3 = enhance_paper(_pale_tinted_body_page(), mode='auto')
        _, i_skip = enhance_paper(_dark_inverted_box_page(), mode='auto')
        img, bbox = _desk_border_page()
        _, i_desk = enhance_paper(img, mode='auto', bbox=bbox,
                                  desk_mask=True)
        em = {'1': i_desk, '2': i_v3, '3': i_skip}
        gate = nb._gate_pages_summary(em)
        self.assertEqual(gate['counts'],
                         {'v3_clean': 2, 'skip_dark_or_photo': 1})
        p1 = gate['pages']['1']
        self.assertEqual(p1['reason'], 'v3_clean')
        for k in ('bg_med_before', 'bg_med_after', 'ink_p1_before',
                  'ink_p1_after', 'crop_px'):
            self.assertIn(k, p1)
        self.assertGreater(p1['crop_px']['top'], 120)
        self.assertEqual(gate['pages']['3']['reason'], 'skip_dark_or_photo')
        self.assertEqual(gate['pages']['3']['bg_med_before'],
                         gate['pages']['3']['bg_med_after'])
        td = tempfile.mkdtemp(prefix='p010218_report_')
        self.addCleanup(shutil.rmtree, td, ignore_errors=True)
        report = {
            'book': 'TESTBOOK', 'mode': 'analysis',
            'build_ver': 'rebuild-v3-p010218', 'generated': '2027-01-02',
            'pages': 3, 'all_pass': True,
            'timing': {}, 'size': {},
            'enhance': {'v3_clean': 2, 'skip_uniform': 0,
                        'skip_dark_or_photo': 1, 'skip_color': 0,
                        'applied': 0},
            'gate': {**gate, 'thresholds':
                     [f'{n}: {c}' for n, c in nb.GATE_THRESHOLDS]},
            'brightness': nb._brightness_summary(em),
            'trim': {'top_avg': 1.0, 'top_max': 2},
            'size_normalize': {'mode': 'off'},
            'skew': {'median': 0, 'p95': 0, 'max_abs': 0},
            'no_bbox_fallback': [], 'white_pgs': [], 'runaway_pgs': [],
        }
        md_path, json_path = nb._write_analysis_report(td, report)
        with open(md_path, encoding='utf-8') as f:
            md = f.read()
        self.assertIn('skip_dark_or_photo', md)
        self.assertIn('v3_clean', md)
        self.assertIn('면별 게이트 상세', md)
        self.assertIn('| 1 | v3_clean |', md)
        self.assertIn('| 3 | skip_dark_or_photo |', md)
        with open(json_path, encoding='utf-8') as f:
            saved = json.load(f)
        self.assertEqual(saved['gate']['pages']['1']['crop_px']['left'],
                         gate['pages']['1']['crop_px']['left'])


def _v3_color_page(w=520, h=700, box=(300, 120, 470, 300)):
    """P03-01: 중성 흰 종이 + 검은 글자 + 빨간 테두리 박스(컬러 전경) 합성 면.

    vivid_ratio ~1.1%(<0.05)·dark_ratio ~0.07(<0.25)·dark60 ~0.064(<0.10)·
    bg_med ~222(>=160) — 3중 게이트를 통과해 v3_clean 대상이다.
    반환: (PIL.Image, box).
    """
    y, x = np.mgrid[0:h, 0:w].astype(np.float32)
    lum = 246 - 16 * (y / h)          # 중성 그라데이션 (조명 차이 → skip_uniform 아님)
    arr = np.stack([lum, lum, lum], axis=2)
    for row in range(60, h - 60, 46):
        arr[row:row + 5, 40:400, :] = 40.0      # 검은 글자(dark60 < 0.10)
    bx0, by0, bx1, by1 = box
    t = 6
    red = (205.0, 35.0, 35.0)                   # chroma 170 — 컬러 전경
    arr[by0:by0 + t, bx0:bx1, :] = red
    arr[by1 - t:by1, bx0:bx1, :] = red
    arr[by0:by1, bx0:bx0 + t, :] = red
    arr[by0:by1, bx1 - t:bx1, :] = red
    return Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8),
                           mode='RGB'), box


def _top_content_page(w=700, h=900, kind='title', content_row=120):
    """P03-01 상단 내용 보호 마스크용 면: 책상(0..100) + 종이(100..) + bbox(240,240,460,680).

    kind='title' : bbox 위 content_row 에 검은 제목 띠(lum 30 < 90)
    kind='badge' : bbox 위 content_row 에 빨간 배지(chroma 160 >= 45)
    kind='none'  : 상단 내용 없음(보호 미발동 대조군)
    """
    rng = np.random.default_rng(5)
    y, x = np.mgrid[0:h, 0:w].astype(np.float32)
    arr = np.stack([178 + 6 * (x / w), 178 + 4 * (y / h),
                    174 + 3 * (x / w)], axis=2).astype(np.float32)
    x0, x1, y0, y1 = 180, 520, 100, 740
    pr = 242 - 16 * ((x - x0) / (x1 - x0)) - 10 * ((y - y0) / (y1 - y0))
    pg = 240 - 15 * ((x - x0) / (x1 - x0)) - 9 * ((y - y0) / (y1 - y0))
    pb = 234 - 14 * ((x - x0) / (x1 - x0)) - 8 * ((y - y0) / (y1 - y0))
    paper = np.stack([pr, pg, pb], axis=2)
    arr[y0:y1, x0:x1, :] = paper[y0:y1, x0:x1, :]
    arr += rng.normal(0, 2.0, arr.shape)
    for row in range(250, 680, 24):
        arr[row:row + 8, 240:460, :] = 40.0     # 본문(BBox 안)
    if kind == 'title':
        arr[content_row:content_row + 9, 220:440, :] = 30.0
    elif kind == 'badge':
        arr[content_row:content_row + 20, 390:440, :] = (200.0, 40.0, 40.0)
    elif kind != 'none':
        raise ValueError(kind)
    return Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8),
                           mode='RGB'), (240, 240, 460, 680)


class TestV3ColorAndTopProtect(unittest.TestCase):
    """P03-01: v3_color RGB 컬러 보존(기본 ON) · --v3-gray 호환 · 상단 내용 보호 마스크."""

    def test_v3_color_preserves_color_and_white_paper(self):
        """① v3_color 기본: 빨간 테두리 컬러 전경 유지 + 종이 배경 순백·무채색."""
        img, box = _v3_color_page()
        out, info = enhance_paper(img, mode='auto')
        self.assertEqual(info['action'], 'v3_clean')
        self.assertTrue(info['v3_color'])
        self.assertTrue(info['metrics']['v3_color'])
        self.assertIsNot(out, img)
        self.assertEqual(out.mode, 'RGB')
        self.assertEqual(out.size, img.size)
        arr = np.asarray(out.convert('RGB'), dtype=np.float32)
        bx0, by0, bx1, by1 = box
        # 빨간 테두리(alpha=1)는 원본 RGB 그대로 보존
        px = arr[by0 + 2, (bx0 + bx1) // 2]
        self.assertGreaterEqual(float(px[0] - px[1]), 120.0)
        self.assertGreaterEqual(float(px[0] - px[2]), 120.0)
        # 종이 배경(chroma<14)은 v3 그레이스케일 base → 순백·무채색
        paper = arr[5:40, 40:480]
        self.assertGreaterEqual(float(np.median(paper[..., 0])), 245.0)
        self.assertLessEqual(float(np.abs(paper[..., 0] - paper[..., 2]).max()), 2.0)
        # 컬러 vivid_ratio after > 0 (원본 컬러 보존), 텍스트는 검게 유지
        self.assertGreater(info['metrics']['vivid_ratio_after'], 0.0)
        self.assertLess(float(np.median(arr[62:65, 100:300])), 90.0)

    def test_v3_gray_flag_keeps_pure_grayscale(self):
        """② --v3-gray(v3_color=False): 출력은 순수 흑백(채널 동일) — 컬러 미보존."""
        img, box = _v3_color_page()
        out, info = enhance_paper(img, mode='auto', v3_color=False)
        self.assertEqual(info['action'], 'v3_clean')
        self.assertFalse(info['v3_color'])
        self.assertFalse(info['metrics']['v3_color'])
        arr = np.asarray(out.convert('RGB'), dtype=np.float32)
        self.assertTrue((arr[..., 0] == arr[..., 1]).all())
        self.assertTrue((arr[..., 1] == arr[..., 2]).all())
        bx0, by0, bx1, by1 = box
        px = arr[by0 + 2, (bx0 + bx1) // 2]
        self.assertEqual(float(px[0] - px[1]), 0.0)   # 빨간 테두리가 회색으로
        # postprocess_page_image 경유 전달 확인 (기본 True · False 전달)
        _o, e_def, _t = postprocess_page_image(img, None, enhance='auto',
                                               trim='off')
        self.assertTrue(e_def['v3_color'])
        _o, e_gray, _t = postprocess_page_image(img, None, enhance='auto',
                                                trim='off', v3_color=False)
        self.assertFalse(e_gray['v3_color'])

    def test_top_protect_keeps_dark_title(self):
        """③-a 상단 보호 마스크: lum<90 제목 띠 첫 행 위 8px 까지만 마스킹 (미절단)."""
        img, bbox = _top_content_page(kind='title', content_row=120)
        arr = ip._as_rgb_array(img)
        gray = ip._gray_of(arr)
        chroma = arr.max(axis=2) - arr.min(axis=2)
        plain = ip.detect_desk_mask(gray, bbox)
        prot = ip.detect_desk_mask(gray, bbox, chroma=chroma)
        self.assertGreater(plain['top']['mask_px'], 120)   # 보호 없으면 제목을 먹는다
        self.assertEqual(prot['top']['content_top'], 120)
        self.assertEqual(prot['top']['mask_px'], 120 - 8)
        self.assertEqual(prot['top']['mask_px_v3'], plain['top']['mask_px'])
        # 하/좌/우 마스킹은 그대로
        for side in ('bottom', 'left', 'right'):
            self.assertEqual(prot[side]['mask_px'], plain[side]['mask_px'])
        out, info = enhance_paper(img, mode='auto', bbox=bbox, desk_mask=True)
        m = info['metrics']
        self.assertEqual(m['crop_px']['top'], 112)
        self.assertEqual(m['top_protect'],
                         {'content_top': 120,
                          'top_before': plain['top']['mask_px'],
                          'top_after': 112})
        o = np.asarray(out.convert('L'), dtype=np.float32)
        self.assertLess(float(np.median(o[121:127, 240:420])), 120.0)  # 제목 잉크 보존
        self.assertGreaterEqual(float(o[100:110, :].min()), 250.0)     # 위 띠는 흰색

    def test_top_protect_keeps_red_badge(self):
        """③-b 상단 보호 마스크: chroma>=45 빨간 배지 미절단 (컬러도 보존)."""
        img, bbox = _top_content_page(kind='badge', content_row=110)
        arr = ip._as_rgb_array(img)
        gray = ip._gray_of(arr)
        chroma = arr.max(axis=2) - arr.min(axis=2)
        plain = ip.detect_desk_mask(gray, bbox)
        prot = ip.detect_desk_mask(gray, bbox, chroma=chroma)
        self.assertEqual(prot['top']['content_top'], 110)
        self.assertEqual(prot['top']['mask_px'], 110 - 8)
        self.assertLess(prot['top']['mask_px'], plain['top']['mask_px'])
        out, info = enhance_paper(img, mode='auto', bbox=bbox, desk_mask=True)
        self.assertEqual(info['metrics']['crop_px']['top'], 102)
        rgb = np.asarray(out.convert('RGB'), dtype=np.float32)
        px = rgb[120, 415]
        self.assertGreaterEqual(float(px[0] - px[1]), 120.0)  # 배지 컬러 보존
        self.assertGreaterEqual(float(px[0]), 150.0)

    def test_top_protect_noop_without_content(self):
        """③-c 상단 내용이 없으면 마스킹 깊이 불변 (보호 미발동)."""
        img, bbox = _top_content_page(kind='none')
        arr = ip._as_rgb_array(img)
        gray = ip._gray_of(arr)
        chroma = arr.max(axis=2) - arr.min(axis=2)
        plain = ip.detect_desk_mask(gray, bbox)
        prot = ip.detect_desk_mask(gray, bbox, chroma=chroma)
        self.assertEqual(prot['top']['mask_px'], plain['top']['mask_px'])
        self.assertNotIn('content_top', prot['top'])
        out, info = enhance_paper(img, mode='auto', bbox=bbox, desk_mask=True)
        self.assertEqual(info['metrics']['top_protect'],
                         {'content_top': None,
                          'top_before': plain['top']['mask_px'],
                          'top_after': plain['top']['mask_px']})
        # --v3-gray(레거시)는 상단 보호 없음 — 같은 마스킹 깊이
        out_g, info_g = enhance_paper(img, mode='auto', bbox=bbox,
                                      desk_mask=True, v3_color=False)
        self.assertEqual(info_g['metrics']['crop_px']['top'],
                         plain['top']['mask_px'])
        self.assertEqual(info_g['metrics']['top_protect']['content_top'], None)

    def test_skip_gates_preserve_original_with_v3_color_default(self):
        """④ v3_color 기본 ON에서도 skip_* 3중 게이트는 원본 바이트 보존."""
        cases = (
            (_uniform_white_scan(), 'skip_uniform'),
            (_dark_inverted_box_page(), 'skip_dark_or_photo'),
            (_color_cover_page(), 'skip_color'),
        )
        for img, expect in cases:
            out, info = enhance_paper(img, mode='auto', bbox=(60, 80, 440, 620),
                                      desk_mask=True)
            self.assertEqual(info['action'], expect)
            self.assertIs(out, img)
            np.testing.assert_array_equal(np.asarray(out), np.asarray(img))
            self.assertEqual(info['metrics']['crop_px'],
                             {'top': 0, 'bottom': 0, 'left': 0, 'right': 0})
            self.assertNotIn('v3_color', info['metrics'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
