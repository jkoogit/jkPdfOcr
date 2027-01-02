# -*- coding: utf-8 -*-
r"""image_postprocess.py — 스캔 이미지 후처리 (P01-02-16 · 이슈 #41).

순수 CPU 결정론적 로직 (Pillow + NumPy + OpenCV(cv2, v3 조명 맵 전용) — GPU/LLM 없음):
  - enhance_paper()          : 흰종이 보정 — auto는 3중 결정론적 게이트(원본 휘도/채도
                               기준) 후 통과 면만 v3 클린 스캔(P01-02-18):
                               ① 책상/여백 마스킹(120px 제한 해제·BBox+20px 보호·상단
                               내용 보호) ② 중립 그레이스케일 ③ 큰 커널 조명 평탄화 +
                               Otsu 잉크 보존 스트레치 ④ 약한 샤프닝 ⑤ v3_color(기본
                               ON, P03-01): 채도 14~32 컬러 전경만 원본 RGB 복원
                               (--v3-gray는 순수 흑백). strong은 기존 강보정.
  - mask_border_shadow()     : 동적 그림자·검은 띠 마스킹 — BBox + 20px 하드 보호선,
                               #FFFFFF 흰색 마스킹 (크롭 없음 → BBox 좌표 오차 0%)
                               + 1px 조기 break 제거·밴드 완충 (P01-02-17 v2)
  - postprocess_page_image() : auto는 게이트+v3 클린 스캔(원본 지표 1회 판정),
                               off/strong은 기존 trim → enhance 순서 (P01-02-17 v2)
  - estimate_skew_deg()      : 면 기울기 측정 (분석 보고서 기록용 — 보정 미적용)
  - backup_with_old_version(): _old-YYMMDD.NO 리네임 백업 (덮어쓰기 방지)
  - compute_canvas_size()    : 크기 표준화 기준 캔버스 (P01-02-17 v2)
  - normalize_to_canvas()    : 비율 유지 확대 + 흰 캔버스 중앙 배치 (v2)
  - transform_bbox()         : BBox 좌표 동일 변환 — 텍스트 위치 오차 0% (v2)

설계 원칙:
  - auto 판정 안전장치: 표지·전면 컬러 사진 면 스킵 / 이미 균일한 최근 스캔본 생략 /
    오래된 촬영본 본문 면만 보정 적용.
  - off는 원본 무변경, strong은 자동 판정 없는 명시적 강보정.
  - OCR(GPU) 재실행 없음 — 기존 _pepper_cache / _bbox_cache.json 재사용 전제.
"""
import os
import time

import numpy as np
from PIL import Image, ImageFilter

try:  # v3 조명 맵 전용 — 없으면 Pillow/NumPy 대체 경로 사용
    import cv2
except Exception:  # noqa: BLE001 — 선택 의존성
    cv2 = None

# ---------------------------------------------------------------------------
# 모드 / 상수 (결정론적 임계값)
# ---------------------------------------------------------------------------
ENHANCE_MODES = ('off', 'auto', 'strong')
TRIM_MODES = ('off', 'auto')
NORMALIZE_SIZE_MODES = ('off', 'max')  # P01-02-17: 크기 표준화 (기본 off)

# 흰종이 보정 auto 판정 임계값
COLOR_RATIO_SKIP = 0.12     # (참고 지표 전용 — 판정에는 vivid_ratio 사용)
BRIGHT_RATIO_SKIP = 0.60    # 밝은 배경 비율 >= 60% → 균일 스캔 후보
BG_MED_SKIP = 240.0         # 배경 중앙값 >= 240 → 이미 균일한 최근 스캔본
ILLUM_SPREAD_SKIP = 8.0     # 배경 p95-p5 <= 8 → 조명 균일
ILLUM_SPREAD_SKIP2 = 12.0   # 밝은 배경 비율 경로용 조명 균일 상한
BG_FLOOR = 40.0             # 배경지도 하한 (나눗셈 폭주 방지)
CHROMA_THRESHOLD = 30       # 컬러 화소 판정 (max(R,G,B)-min(R,G,B) >= 30)
BRIGHT_LUM = 240            # 밝은 배경 화소 판정 (휘도 >= 240)

# P01-02-18: 3중 결정론적 자동 게이트 (판정은 항상 원본 휘도/채도 기준)
VIVID_CHROMA = 60           # 진한 컬러 화소 판정 (chroma = max-min >= 60)
VIVID_RATIO_SKIP = 0.05     # vivid_ratio >= 5% → skip_color (진한 컬러 면만)
DARK_LUM = 120              # 어두운 화소 판정 휘도
DARK60_LUM = 60             # 매우 어두운 화소 판정 휘도
DARK_RATIO_SKIP = 0.25      # dark_ratio(lum<120) >= 25% → skip_dark_or_photo
DARK60_RATIO_SKIP = 0.10    # dark60(lum<60) >= 10% → skip_dark_or_photo
BG_MED_DARK_SKIP = 160.0    # 배경 중앙값 < 160 → skip_dark_or_photo

# P01-02-18: v3 클린 스캔 — ① 책상/여백 마스킹 (120px 제한 해제)
DESK_SEARCH_START = 24      # 보호선 안쪽 이 거리부터 바깥쪽으로 경계 탐색
DESK_EDGE_STEP = 5.0        # 경계 후보에서 창 평균 차이 최소값
DESK_EDGE_WINDOW = 12       # 경계 전후 비교 창 폭
DESK_EDGE_SUSTAIN = 10.0    # 바깥 플래토와 안쪽 종이의 지속 차이 최소값
DESK_SMOOTH_WIN = 9         # 프로파일 이동평균 창
DESK_BUFFER_PX = 3          # 경계에서 종이 쪽으로 남기는 버퍼
# ③ 큰 커널 조명 평탄화 + Otsu 잉크 보존 스트레치
BG_SIGMA_DIV = 14.0         # sigma = min(h, w) / 14 (큰 커널)
BG_DILATE_SMALL = 9         # 1/6 축소 이미지 dilate 커널 (글자 무시)
V3_INK_MIN_RATIO = 0.002    # 잉크 클래스 최소 면적 비율
V3_INK_MAX_RATIO = 0.20     # 잉크 클래스 최대 면적 비율
V3_STRETCH_LO_PCT = 2.0     # 잉크 클래스 저백분위 → 흑점
V3_STRETCH_HI_PCT = 12.0    # 종이 클래스 저백분위 → 백점
# ④ 약한 샤프닝
UNSHARP_RADIUS = 2.0
UNSHARP_PERCENT = 70
UNSHARP_THRESHOLD = 2

# P03-01: v3_color — RGB 컬러 보존(orig) + 상단 내용 보호 마스크 (확정 기본값)
V3_COLOR_CHROMA_LO = 14.0   # 이하 채도: 무채색 → v3 그레이스케일 base
V3_COLOR_CHROMA_HI = 32.0   # 이상 채도: 컬러 전경 100% 원본 RGB 보존
TOP_INK_LUM = 90.0          # 상단 내용 판정: 진한 글자 휘도 임계
TOP_INK_CHROMA = 45.0       # 상단 내용 판정: 컬러 배지·배너 채도 임계
TOP_INK_MIN_PX = 8          # 행당 최소 강한 잉크 픽셀 수
TOP_INK_BAND_ROWS = 48      # 첫 행 이후 띠 누적 범위(행)
TOP_INK_MIN_BAND = 24       # 띠 최소 누적 픽셀 수
TOP_PROTECT_PAD = 8         # 내용 첫 행 위로 남기는 여백 px

# P01-02-17: auto 순백화 레벨 스트레치 (soft knee)
AUTO_HI_PCT = 92.0          # 백지점: 밝은 배경 백분위 (p90~p95 사이)
AUTO_MIN_RANGE = 8.0        # hi-lo < 8 → 스트레치 생략 (divide 결과 유지)
AUTO_WHITE_SKIP = 0.85      # 흰(>=250) 화소 비율 > 85% → 스트레치 생략
# P01-02-17-01: 흑점은 전체 면적 백분위가 아니라 잉크 분포(Otsu) 기준.
#   잉크가 면적 1.5% 미만이면 p1.5가 배경 근처로 튐 → 본문 획을 배경 휘도로
#   끌어올리는 결함(323면 lo=232.8). 잉크 하단(가장 어두운 잉크)을 흑점으로.
AUTO_INK_MIN_RATIO = 0.002  # 잉크 클래스 최소 면적 비율 (미만 → 스트레치 생략)
AUTO_INK_MAX_RATIO = 0.20   # 잉크 클래스 최대 면적 비율 (초과 → 안전 생략)
AUTO_SAT_MAX_RATIO = 0.95   # 스트레치 적용 화소(lum>lo)의 255 포화 비율 상한

# 그림자 마스킹
SAFE_MARGIN_PX = 20         # BBox 하드 보호선 (최소 안전 여백)
MAX_SCAN_PX = 120           # 그림자 스캔 최대 깊이 (여유)
TIGHT_SCAN_PX = 40          # 그림자 스캔 타이트 깊이
SHADOW_DELTA = 25.0         # 그림자 판정: 면 기준 휘도 대비 -25
BLACK_ABS = 140.0           # 검은 띠 절대 판정: 밴드 평균 휘도 < 140
SHADOW_MIN_RUN = 3          # 그림자 판정 최소 연속 밴드 수 (노이즈 방지)
BRIGHT_TOLERANCE_PX = 5     # P01-02-17: 연속 비어두움 밴드 허용 완충 (1px 조기 break 제거)
BAND_SMOOTH_WIN = 3         # P01-02-17: 밴드 판정 노이즈 완화 이동평균 창

# 기울기 측정
SKEW_MAX_SIDE = 800         # 측정 전 다운스케일 장변
SKEW_ANGLE_RANGE = 10.0     # 후보 각도 범위 ±10도
SKEW_ANGLE_STEP = 0.5       # 후보 각도 단계

# 백업
BACKUP_TAG_RE_TEMPLATE = '_old-{yymmdd}'


# ---------------------------------------------------------------------------
# 내부 유틸
# ---------------------------------------------------------------------------
def _as_rgb_array(img):
    """PIL Image → float32 RGB 배열 (H, W, 3)."""
    if not isinstance(img, Image.Image):
        raise TypeError(f'img는 PIL.Image여야 함: {type(img).__name__}')
    return np.asarray(img.convert('RGB'), dtype=np.float32)


def _gray_of(arr):
    """RGB float32 배열 → 휘도 (가중 평균)."""
    return (0.299 * arr[..., 0] + 0.587 * arr[..., 1] + 0.114 * arr[..., 2])


def _background_map(gray, radius):
    """큰 커널 Gaussian blur → 배경 조명 맵 (텍스트는 큰 반경에 희석)."""
    im = Image.fromarray(np.clip(gray, 0, 255).astype(np.uint8), mode='L')
    bg = im.filter(ImageFilter.GaussianBlur(radius=radius))
    return np.asarray(bg, dtype=np.float32)


def _paper_metrics(arr, gray, bg):
    """auto 판정용 면 지표 (결정론적 — 원본 휘도/채도 기준).

    P01-02-18: v3 3중 게이트 지표 vivid_ratio / dark_ratio / dark60 추가.
    color_ratio(chroma>=30)는 참고 지표로만 기록한다(판정에는 vivid_ratio 사용 —
    색조 낀 본문은 통과시켜 v3_clean 대상으로 둔다).
    """
    chroma = arr.max(axis=2) - arr.min(axis=2)
    color_ratio = float((chroma >= CHROMA_THRESHOLD).mean())
    vivid_ratio = float((chroma >= VIVID_CHROMA).mean())
    dark_ratio = float((gray < DARK_LUM).mean())
    dark60 = float((gray < DARK60_LUM).mean())
    bright_ratio = float((gray >= BRIGHT_LUM).mean())
    bg_med = float(np.median(bg))
    bg_p95 = float(np.percentile(bg, 95))
    bg_p5 = float(np.percentile(bg, 5))
    return {
        'color_ratio': round(color_ratio, 4),
        'vivid_ratio': round(vivid_ratio, 4),
        'dark_ratio': round(dark_ratio, 4),
        'dark60': round(dark60, 6),
        'bright_ratio': round(bright_ratio, 4),
        'bg_med': round(bg_med, 1),
        'illum_spread': round(bg_p95 - bg_p5, 1),
    }


def _auto_enhance_action(m):
    """auto 모드 3중 결정론적 게이트 판정 — 순서 고정(원본 지표 기준).

      ① skip_uniform       : 이미 순백·균일한 최신 디지털/스캔본 → 원본 보존
      ② skip_dark_or_photo : 어두운 면·반전 박스·사진 패널 → 원본 보존
      ③ skip_color         : 진한 컬러(vivid_ratio >= 5%) 표지 → 원본 보존
      ④ v3_clean           : 그 외 본문 면 → v3 클린 스캔 적용
    """
    if m['bg_med'] >= BG_MED_SKIP and m['illum_spread'] <= ILLUM_SPREAD_SKIP:
        return 'skip_uniform'
    if (m['bright_ratio'] >= BRIGHT_RATIO_SKIP
            and m['illum_spread'] <= ILLUM_SPREAD_SKIP2):
        return 'skip_uniform'
    if (m['dark_ratio'] >= DARK_RATIO_SKIP
            or m['dark60'] >= DARK60_RATIO_SKIP
            or m['bg_med'] < BG_MED_DARK_SKIP):
        return 'skip_dark_or_photo'
    if m['vivid_ratio'] >= VIVID_RATIO_SKIP:
        return 'skip_color'
    return 'v3_clean'


def _divide_by_background(arr, bg):
    """원본 ÷ 배경지도 × 255 — 채널별 곱셈 게인 (컬러 비율 보존)."""
    bg = np.maximum(bg, BG_FLOOR)
    gain = (255.0 / bg)[:, :, None]
    return arr * gain


def _strong_whiten(arr):
    """strong 모드: 순백화 레벨 스트레치 (p1~p99 → 0~255)."""
    lo = float(np.percentile(arr, 1))
    hi = float(np.percentile(arr, 99))
    if hi - lo < 1.0:
        return arr
    return (arr - lo) * (255.0 / (hi - lo))


def _lum_percentiles(lum):
    """휘도 배열 → 백분위 지표 dict (p50/p90/p95/p99, 반올림 1자리)."""
    return {
        'p50': round(float(np.percentile(lum, 50)), 1),
        'p90': round(float(np.percentile(lum, 90)), 1),
        'p95': round(float(np.percentile(lum, 95)), 1),
        'p99': round(float(np.percentile(lum, 99)), 1),
    }


def _ink_black_point(lum):
    """잉크 분포 기반 흑점 lo (P01-02-17-01).

    전체 면적 백분위(p1.5)는 잉크가 면적 1.5% 미만이면 배경 근처로 튐 →
    본문 획을 배경 휘도로 끌어올림(323면 lo=232.8 결함). Otsu 이봉분리(잉크
    vs 배경)로 잉크 클래스(임계값 이하)의 하단(가장 어두운 잉크)을 흑점으로
    삼는다 — 스트레치에서 lum<=lo 구간은 원본 보존되므로 가장 어두운 잉크가
    밝아지지 않는다.

    반환: lo (float) 또는 안전 생략 시 None:
      - 잉크 클래스 면적 < AUTO_INK_MIN_RATIO(0.2%) → 잉크 없음/불명확
      - 잉크 클래스 면적 > AUTO_INK_MAX_RATIO(20%) → 안전 생략
      - 잉크 클래스 내 휘도 범위 < 1 → 분리 불명확
    """
    thr = _otsu_threshold(np.clip(lum, 0, 255).astype(np.uint8))
    dark = lum[lum <= thr]
    n_min = max(50, int(lum.size * AUTO_INK_MIN_RATIO))
    n_max = int(lum.size * AUTO_INK_MAX_RATIO)
    if dark.size < n_min or dark.size > n_max:
        return None
    lo = float(dark.min())
    hi = float(dark.max())
    if hi - lo < 1.0:
        return None
    return lo


def _soft_white_stretch(arr, lum):
    """auto 모드 순백화 레벨 스트레치 (soft knee) — divide 결과 휘도 위에서.

    P01-02-17-01 수정: 어두운 본문 획을 밝히지 않는다.
      - lum <= lo : 원본 휘도 보존 (gain=1) — 가장 어두운 잉크가 배경으로
        끌어올려지는 결함 제거 (구현은 lo+smoothstep*… 였음 → lo=232.8에서
        획이 회색화).
      - lo < lum < hi : smoothstep(t)=3t^2-2t^3 단조 증가 → hi에서 255 수렴.
      - lum >= hi : 255 완전 포화 — 배경이 회색으로 남지 않게 함.
    흑점 lo = _ink_black_point (Otsu 잉크 하단) — 전체 면적 p1.5 아님.
    연속 톤 스트레치(이진화 아님) — 획 보존.

    생략 조건 (divide 결과 유지 — 본문 획 유실/뭉개짐 방지):
      - 잉크 분포 불명확 (_ink_black_point None)
      - 흰(>=250) 화소 비율 > AUTO_WHITE_SKIP(85%) — 이미 순백 수렴
      - hi - lo < AUTO_MIN_RANGE(8) — 스트레치할 동적 범위 부족
      - 스트레치 적용 화소(lum>lo)의 255 포화 비율 > AUTO_SAT_MAX_RATIO(95%)
        — 배경 자연 백색은 제외(적용 화소 기준)해야 이미 흰 면에서 잉크가
        보존되는데 가드가 과도하게 작동해 스트레치 자체를 생략하지 않는다.

    색조 보존: 휘도비 gain = L_out / max(L_in, 1)을 RGB 채널에 곱한다.

    반환: (out_arr, stretch_info) — stretch_info 생략 시 (None, None).
    """
    hi = float(np.percentile(lum, AUTO_HI_PCT))
    lo = _ink_black_point(lum)
    if lo is None:
        return None, None
    if hi - lo < AUTO_MIN_RANGE:
        return None, None
    white_ratio = float((lum >= 250.0).mean())
    if white_ratio > AUTO_WHITE_SKIP:
        return None, None
    t = np.clip((lum - lo) / (hi - lo), 0.0, 1.0)
    t_s = t * t * (3.0 - 2.0 * t)  # smoothstep soft knee (lo~hi)
    lum_out = np.where(lum >= hi, 255.0,
                       np.where(lum <= lo, lum, lo + t_s * (255.0 - lo)))
    # 포화 가드: 스트레치가 실제로 적용된 화소(lum>lo) 중 255 포화 비율.
    #   lum<=lo(잉크)는 보존되므로 포화 위험은 lo~hi 구간의 밝은 화에만 존재.
    #   배경 자연 백색(lum>=hi)은 카운트 제외 — 이미 흰 면에서 가드 과도작동 방지.
    applied = lum > lo
    n_applied = int(applied.sum())
    sat_applied = float((lum_out[applied] >= 255.0).mean()) if n_applied else 0.0
    if n_applied > 0 and sat_applied > AUTO_SAT_MAX_RATIO:
        return None, None
    gain = lum_out / np.maximum(lum, 1.0)
    out = np.clip(arr * gain[:, :, None], 0.0, 255.0)
    return out, {'lo': round(lo, 1), 'hi': round(hi, 1),
                 'white_ratio': round(white_ratio, 4),
                 'sat255_applied': round(sat_applied, 4),
                 'applied_ratio': round(float(applied.mean()), 4)}


# ---------------------------------------------------------------------------
# P01-02-18: v3 클린 스캔 파이프라인 (순수 CPU 결정론적)
#   게이트 통과(v3_clean) 면에만: ① 책상/여백 마스킹 → ② 중립 그레이스케일 →
#   ③ 큰 커널 조명 평탄화 + Otsu 잉크 보존 스트레치 → ④ 약한 샤프닝
# ---------------------------------------------------------------------------
def _move_avg(a, win):
    """1D 배열 → win 폭 중앙 정렬 이동평균 (양 끝 값 패딩)."""
    a = np.asarray(a, dtype=np.float32)
    if len(a) < win:
        return a.astype(np.float32)
    pad = win // 2
    ap = np.concatenate([np.full(pad, a[0], dtype=np.float32), a,
                         np.full(pad, a[-1], dtype=np.float32)])
    k = np.ones(win, dtype=np.float32) / win
    return np.convolve(ap, k, mode='valid').astype(np.float32)


def _side_profile(gray, side, bbox):
    """bbox 가장자리에서 바깥쪽(outward)으로의 표시 프로파일 (행/열 중앙값)."""
    x0, y0, x1, y1 = [int(round(v)) for v in bbox]
    h, w = gray.shape
    x0 = max(0, min(w, x0))
    x1 = max(0, min(w, x1))
    y0 = max(0, min(h, y0))
    y1 = max(0, min(h, y1))
    if side == 'top':
        return np.array([np.median(gray[y, x0:x1]) for y in range(y0 - 1, -1, -1)],
                        dtype=np.float32)
    if side == 'bottom':
        return np.array([np.median(gray[y, x0:x1]) for y in range(y1, h)],
                        dtype=np.float32)
    if side == 'left':
        return np.array([np.median(gray[y0:y1, x]) for x in range(x0 - 1, -1, -1)],
                        dtype=np.float32)
    return np.array([np.median(gray[y0:y1, x]) for x in range(x1, w)],
                    dtype=np.float32)


def find_desk_edge_index(prof):
    """outward 프로파일에서 첫 지속 휘도 계단의 인덱스(0-based) 또는 None.

    완만한 책상→종이 전이(20~40px)를 잡기 위해 후보 전후 DESK_EDGE_WINDOW 폭
    평균을 비교하고, 바깥 플래토가 안쪽 종이와 EDGE_SUSTAIN 이상 차이날 때만
    경계로 판정한다 (9px 이동평균으로 노이즈 완화).
    """
    n = len(prof)
    w = DESK_EDGE_WINDOW
    if n <= DESK_SEARCH_START + w + 8:
        return None
    p = _move_avg(prof, DESK_SMOOTH_WIN)
    for i in range(DESK_SEARCH_START, n - w):
        before = float(p[max(0, i - w):i].mean())
        after = float(p[i:i + w].mean())
        if abs(after - before) >= DESK_EDGE_STEP:
            outer = float(p[i + w:].mean()) if i + w < n else after
            if abs(outer - before) >= DESK_EDGE_SUSTAIN:
                return i
    return None


def _top_content_top(gray, chroma, bbox):
    """bbox 위 상단 영역에서 '강한 글자/컬러' 띠의 첫 행을 찾는다 (P03-01).

    강한 잉크(lum < TOP_INK_LUM) 또는 컬러(chroma >= TOP_INK_CHROMA) 화소가
    행당 TOP_INK_MIN_PX 이상이면서, 그 행부터 TOP_INK_BAND_ROWS 행 안 누적이
    TOP_INK_MIN_BAND 이상인 첫 행 y(px)를 돌려준다. 없으면 None.
    """
    h, w = gray.shape
    y0 = int(round(bbox[1]))
    lim = min(h - 1, max(0, y0))
    if lim < 4:
        return None
    x0 = max(0, int(round(bbox[0])) - 40)
    x1 = min(w, int(round(bbox[2])) + 40)
    if x1 - x0 < 10:
        return None
    sub_g = gray[:lim, x0:x1]
    sub_c = chroma[:lim, x0:x1]
    m = (sub_g < TOP_INK_LUM) | (sub_c >= TOP_INK_CHROMA)
    cnt = m.sum(axis=1)
    rows = np.where(cnt >= TOP_INK_MIN_PX)[0]
    if rows.size == 0:
        return None
    for r in rows:
        a = max(0, int(r) - 2)
        b = min(lim, int(r) + TOP_INK_BAND_ROWS)
        if int(cnt[a:b].sum()) >= TOP_INK_MIN_BAND:
            return int(r)
    return None


def detect_desk_mask(gray, bbox, chroma=None):
    """책상/어두운 여백 띠 검출 — 기존 120px 상한을 해제하고 bbox+20px 보호선까지.

    반환: {side: {'mask_px', 'edge_idx', 'margin_px'}} — side=top/bottom/left/right.
    mask_px는 이미지 가장자리부터 흰색(#FFFFFF)으로 마스킹할 깊이.
    경계에서 DESK_BUFFER_PX(3px) 종이 쪽 버퍼를 남기고, 어떤 경우에도
    BBox + SAFE_MARGIN_PX(20px) 보호선을 침범하지 않는다.

    P03-01 상단 내용 보호 마스크: chroma(RGB 원본 채도 맵)가 주어지면 top 마스크가
    bbox 위 OCR 누락 제목·배지·쪽번호를 자르지 않도록
    mask_px = min(v3_mask, content_top - TOP_PROTECT_PAD) 로 제한한다.
    보호가 걸리면 top 항목에 'content_top'·'mask_px_v3' 를 함께 남긴다.
    하/좌/우 마스킹 로직은 그대로다.
    """
    h, w = gray.shape
    x0, y0, x1, y1 = [int(round(v)) for v in bbox]
    margins = {'top': max(0, y0), 'bottom': max(0, h - y1),
               'left': max(0, x0), 'right': max(0, w - x1)}
    out = {}
    for side in ('top', 'bottom', 'left', 'right'):
        margin = margins[side]
        prof = _side_profile(gray, side, bbox)
        idx = find_desk_edge_index(prof)
        if idx is None or margin <= SAFE_MARGIN_PX:
            out[side] = {'mask_px': 0,
                         'edge_idx': (int(idx) if idx is not None else None),
                         'margin_px': int(margin)}
            continue
        # bbox 가장자리에서 경계까지 거리 + 종이 쪽 버퍼, 보호선 + 1px 하한
        d_boundary = max(idx + 1 + DESK_BUFFER_PX, SAFE_MARGIN_PX + 1)
        mask_px = int(max(0, margin - d_boundary))
        entry = {'mask_px': mask_px, 'edge_idx': int(idx),
                 'margin_px': int(margin)}
        if side == 'top' and chroma is not None and mask_px > 0:
            ct = _top_content_top(gray, chroma, bbox)
            if ct is not None:
                allowed = max(0, int(ct) - TOP_PROTECT_PAD)
                if allowed < mask_px:
                    entry['mask_px_v3'] = mask_px
                    entry['content_top'] = int(ct)
                    entry['mask_px'] = allowed
        out[side] = entry
    return out


def apply_desk_mask(gray, mask_info):
    """detect_desk_mask 결과대로 바깥 띠를 255(#FFFFFF)로 마스킹 (크기 불변)."""
    out = gray.copy()
    h, w = gray.shape
    m = mask_info
    if m['top']['mask_px'] > 0:
        out[:m['top']['mask_px'], :] = 255.0
    if m['bottom']['mask_px'] > 0:
        out[h - m['bottom']['mask_px']:, :] = 255.0
    if m['left']['mask_px'] > 0:
        out[:, :m['left']['mask_px']] = 255.0
    if m['right']['mask_px'] > 0:
        out[:, w - m['right']['mask_px']:] = 255.0
    return out


def _protected_bounds(bounds, size, margin=SAFE_MARGIN_PX):
    """bbox 외곽 + margin → 이미지 안으로 클리프한 보호선 (x0,y0,x1,y1)."""
    if not bounds:
        return None
    w, h = size
    x0, y0, x1, y1 = bounds
    px0 = max(0, int(np.floor(x0)) - margin)
    py0 = max(0, int(np.floor(y0)) - margin)
    px1 = min(w, int(np.ceil(x1)) + margin)
    py1 = min(h, int(np.ceil(y1)) + margin)
    return (px0, py0, px1, py1)


def _v3_estimate_bg(gray):
    """큰 커널 상한 포락선 조명 맵: 1/6 축소 → dilate(9) → GaussianBlur → 업스케일.

    cv2가 있으면 프로토타입과 동일 연산(INTER_AREA·타원 커널 9·BORDER_REFLECT·
    INTER_CUBIC). 없으면 Pillow/NumPy 동등 대체(Box 축소·원형 최대 필터·
    PIL GaussianBlur·BICUBIC). 반환: float32 (H, W), 40~255 클리프.
    """
    h, w = gray.shape
    s = 1.0 / 6.0
    sw, sh = max(8, int(round(w * s))), max(8, int(round(h * s)))
    sigma_small = max(2.0, (min(h, w) / BG_SIGMA_DIV) * s)
    if cv2 is not None:
        small = cv2.resize(gray, (sw, sh), interpolation=cv2.INTER_AREA)
        k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE,
                                      (BG_DILATE_SMALL, BG_DILATE_SMALL))
        dil = cv2.dilate(small, k)
        blurred = cv2.GaussianBlur(dil, (0, 0), sigma_small,
                                   borderType=cv2.BORDER_REFLECT)
        bg = cv2.resize(blurred, (w, h), interpolation=cv2.INTER_CUBIC)
    else:
        im = Image.fromarray(np.clip(gray, 0, 255).astype(np.uint8), mode='L')
        small = np.asarray(im.resize((sw, sh), Image.BOX), dtype=np.float32)
        r = BG_DILATE_SMALL // 2
        pad = np.pad(small, r, mode='edge')
        dil = small.copy()
        for dy in range(-r, r + 1):
            for dx in range(-r, r + 1):
                if dx * dx + dy * dy <= r * r:
                    dil = np.maximum(
                        dil, pad[r + dy:r + dy + sh, r + dx:r + dx + sw])
        bimg = Image.fromarray(np.clip(dil, 0, 255).astype(np.uint8), mode='L')
        bimg = bimg.filter(ImageFilter.GaussianBlur(radius=sigma_small))
        blurred = np.asarray(bimg, dtype=np.float32)
        im2 = Image.fromarray(np.clip(blurred, 0, 255).astype(np.uint8), mode='L')
        bg = np.asarray(im2.resize((w, h), Image.BICUBIC), dtype=np.float32)
    return np.clip(bg, BG_FLOOR, 255.0)


def _v3_flatten_and_stretch(gray, bg=None):
    """③ 조명 평탄화(L/bg×255) + Otsu 잉크 분할 기반 smoothstep 스트레치.

    Otsu로 잉크/종이를 이봉분리해 lo=p2(ink), hi=p12(paper) →
    t=(flat-lo)/(hi-lo) 클리프 후 smoothstep 3t²-2t³ × 255.
    잉크 면적이 0.2% 미만·20% 초과 또는 hi-lo<8이면 스트레치 생략.
    bg 가 주어지면 조명 맵을 다시 계산하지 않고 재사용한다(P03-01 v3_color).
    반환: (float32 그레이스케일 0~255, info dict).
    """
    if bg is None:
        bg = _v3_estimate_bg(gray)
    flat = np.clip(gray / np.maximum(bg, BG_FLOOR) * 255.0, 0.0, 255.0)
    info = {}
    u8 = np.clip(flat, 0, 255).astype(np.uint8)
    thr = _otsu_threshold(u8)
    ink = flat <= thr
    ink_ratio = float(ink.mean())
    info['otsu'] = int(thr)
    info['ink_ratio'] = round(ink_ratio, 4)
    if ink_ratio < V3_INK_MIN_RATIO or ink_ratio > V3_INK_MAX_RATIO:
        info['stretch'] = 'skipped_ink_ratio'
        return flat, info
    lo = float(np.percentile(flat[ink], V3_STRETCH_LO_PCT))
    paper = flat[~ink]
    hi = float(np.percentile(paper, V3_STRETCH_HI_PCT))
    if hi - lo < AUTO_MIN_RANGE:
        info['stretch'] = 'skipped_range'
        return flat, info
    t = np.clip((flat - lo) / (hi - lo), 0.0, 1.0)
    out = t * t * (3.0 - 2.0 * t) * 255.0
    info.update({'stretch': 'applied', 'lo': round(lo, 1),
                 'hi': round(hi, 1)})
    return out.astype(np.float32), info


def _v3_unsharp(gray_u8):
    """④ 약한 샤프닝 — UnsharpMask(r=2.0, percent=70, threshold=2)."""
    im = Image.fromarray(gray_u8, mode='L')
    return np.asarray(im.filter(ImageFilter.UnsharpMask(
        radius=UNSHARP_RADIUS, percent=UNSHARP_PERCENT,
        threshold=UNSHARP_THRESHOLD)), dtype=np.uint8)


def _v3_ink_stats(gray, bbox):
    """텍스트 bbox(없으면 전체) 영역의 잉크/종이 휘도 통계.

    Otsu 이봉분리로 잉크(<=thr)·종이(>thr)를 나눠
    (ink p1, ink p50, paper p50) 반환. 클래스가 너무 작으면 영역 백분위로 대체.
    """
    if bbox is not None:
        h, w = gray.shape
        x0, y0, x1, y1 = [int(round(v)) for v in bbox]
        x0 = max(0, min(w, x0))
        x1 = max(0, min(w, x1))
        y0 = max(0, min(h, y0))
        y1 = max(0, min(h, y1))
        region = gray[y0:y1, x0:x1]
    else:
        region = gray
    if region.size < 100:
        region = gray.ravel()
    u8 = np.clip(region, 0, 255).astype(np.uint8)
    thr = _otsu_threshold(u8)
    ink = region[region <= thr]
    paper = region[region > thr]
    if ink.size < 50 or paper.size < 50:
        return {'p1': round(float(np.percentile(region, 1)), 1),
                'p50': round(float(np.percentile(region, 50)), 1),
                'paper_p50': round(float(np.percentile(region, 99)), 1)}
    return {'p1': round(float(np.percentile(ink, 1)), 1),
            'p50': round(float(np.percentile(ink, 50)), 1),
            'paper_p50': round(float(np.percentile(paper, 50)), 1)}


# ---------------------------------------------------------------------------
# 1. 흰종이 보정
# ---------------------------------------------------------------------------
def _skip_metrics(metrics, gray, bbox):
    """스킵(원본 보존) 면의 지표 — 전/후 동일값으로 기록 (보고서 전/후 표용)."""
    ink = _v3_ink_stats(gray, bbox)
    metrics['bg_med_before'] = metrics['bg_med']
    metrics['bg_med_after'] = metrics['bg_med']
    metrics['ink_p1_before'] = ink['p1']
    metrics['ink_p1_after'] = ink['p1']
    metrics['ink_p50_before'] = ink['p50']
    metrics['ink_p50_after'] = ink['p50']
    metrics['white_frac_before'] = round(float((gray >= 250).mean()), 4)
    metrics['white_frac_after'] = metrics['white_frac_before']
    metrics['crop_px'] = {'top': 0, 'bottom': 0, 'left': 0, 'right': 0}
    return metrics


def _apply_desk_mask_rgb(arr, mask_info):
    """detect_desk_mask 결과대로 RGB 배열 바깥 띠를 255(흰색)로 마스킹 (크기 불변)."""
    out = arr.copy()
    h, w = out.shape[:2]
    m = mask_info
    if m['top']['mask_px'] > 0:
        out[:m['top']['mask_px'], :, :] = 255.0
    if m['bottom']['mask_px'] > 0:
        out[h - m['bottom']['mask_px']:, :, :] = 255.0
    if m['left']['mask_px'] > 0:
        out[:, :m['left']['mask_px'], :] = 255.0
    if m['right']['mask_px'] > 0:
        out[:, w - m['right']['mask_px']:, :] = 255.0
    return out


def _color_alpha(chroma):
    """채도 → 컬러 보존 가중치 alpha (0=무채색 v3 그레이, 1=컬러 100% 보존).

    V3_COLOR_CHROMA_LO 이하 0, V3_COLOR_CHROMA_HI 이상 1, 사이는 smoothstep.
    """
    t = np.clip((chroma - V3_COLOR_CHROMA_LO)
                / float(V3_COLOR_CHROMA_HI - V3_COLOR_CHROMA_LO), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def _zero_chroma_in_masks(chroma, mask_info):
    """마스킹(흰색 255) 영역의 채도를 0 으로 — 마스킹 띠는 무채색 처리."""
    out = chroma.copy()
    h, w = out.shape
    m = mask_info
    if m['top']['mask_px'] > 0:
        out[:m['top']['mask_px'], :] = 0
    if m['bottom']['mask_px'] > 0:
        out[h - m['bottom']['mask_px']:, :] = 0
    if m['left']['mask_px'] > 0:
        out[:, :m['left']['mask_px']] = 0
    if m['right']['mask_px'] > 0:
        out[:, w - m['right']['mask_px']:] = 0
    return out


def _v3_clean_scan(img, arr, gray0, radius, bbox, desk_mask, mode, metrics,
                   v3_color=True):
    """v3_clean 통과 면 처리: ① 책상 마스킹 → ② 중립 그레이 → ③ 평탄화·스트레치 → ④ 샤프닝.

    P03-01 v3_color(기본 ON): ① 책상 마스킹의 top 은 상단 내용 보호 마스크
    (bbox 위 OCR 누락 제목·배지·쪽번호 첫 행 위 8px 까지만 마스킹)를 적용하고,
    ②~④ 그레이스케일 결과를 base 로 하되 원본 채도 chroma 14~32 구간의 컬러
    전경 화소만 원본 RGB(orig)로 smoothstep 블렌딩해 컬러를 보존한다.
    v3_color=False(--v3-gray)는 P01-02-18 v3 와 같은 순수 흑백 레거시 경로다
    (컬러 보존·상단 내용 보호 없음).

    게이트 지표는 호출자가 원본(arr/gray0) 기준으로 이미 계산해 metrics에 넣었다.
    반환: (out_img RGB, info dict).
    """
    h, w = gray0.shape
    metrics['bg_med_before'] = metrics['bg_med']
    metrics['before'] = _lum_percentiles(gray0)
    metrics['before']['bg_med'] = metrics['bg_med']
    ink_b = _v3_ink_stats(gray0, bbox)
    metrics['ink_p1_before'] = ink_b['p1']
    metrics['ink_p50_before'] = ink_b['p50']
    metrics['white_frac_before'] = round(float((gray0 >= 250).mean()), 4)

    chroma = None
    if v3_color:
        chroma = arr.max(axis=2) - arr.min(axis=2)

    # ① 책상/여백 마스킹 — bbox+20px 하드 보호선 밖에서만, 120px 상한 해제.
    #    상단은 내용 보호 마스크로 OCR 누락 제목·배지 절단을 막는다(P03-01).
    crop = {'top': 0, 'bottom': 0, 'left': 0, 'right': 0}
    desk_detail = None
    top_protect = {'content_top': None, 'top_before': 0, 'top_after': 0}
    g1 = gray0
    rgb1 = arr
    mi = None
    if desk_mask and bbox is not None:
        mi = detect_desk_mask(gray0, bbox, chroma=chroma)
        g1 = apply_desk_mask(gray0, mi)
        if v3_color:
            rgb1 = _apply_desk_mask_rgb(arr, mi)
        crop = {side: int(mi[side]['mask_px'])
                for side in ('top', 'bottom', 'left', 'right')}
        desk_detail = mi
        tp = mi['top']
        top_protect = {
            'content_top': tp.get('content_top'),
            'top_before': int(tp.get('mask_px_v3', tp['mask_px'])),
            'top_after': int(tp['mask_px']),
        }
    metrics['top_protect'] = top_protect

    # ② 중립 그레이스케일 (g1이 이미 휘도 단일 채널) +
    # ③ 큰 커널 조명 평탄화 + Otsu 잉크 보존 스트레치 (조명 맵 1회 계산 재사용)
    bg2 = _v3_estimate_bg(g1)
    g2, sinfo = _v3_flatten_and_stretch(g1, bg=bg2)
    # ④ 약한 샤프닝
    u8 = np.clip(g2, 0, 255).astype(np.uint8)
    u8 = _v3_unsharp(u8)
    base = u8.astype(np.float32)

    if v3_color:
        # ⑤ RGB 컬러 보존(orig): 채도 14~32 smoothstep alpha 로 원본 RGB 전경 복원
        ch1 = _zero_chroma_in_masks(chroma, mi) if mi is not None else chroma
        alpha = _color_alpha(ch1)
        out = (base[:, :, None] * (1.0 - alpha[:, :, None])
               + rgb1 * alpha[:, :, None])
        out_u8 = np.clip(out, 0.0, 255.0).astype(np.uint8)
        out_img = Image.fromarray(out_u8, mode='RGB')
        gray_out = _gray_of(out_u8.astype(np.float32))
        ch_out = (out_u8.max(axis=2).astype(np.float32)
                  - out_u8.min(axis=2).astype(np.float32))
        metrics['vivid_ratio_after'] = round(
            float((ch_out >= VIVID_CHROMA).mean()), 4)
    else:
        gray_out = base
        out_img = Image.fromarray(u8, mode='L').convert('RGB')

    metrics['v3_color'] = bool(v3_color)
    ink_a = _v3_ink_stats(gray_out, bbox)
    metrics['ink_p1_after'] = ink_a['p1']
    metrics['ink_p50_after'] = ink_a['p50']
    metrics['white_frac_after'] = round(float((gray_out >= 250).mean()), 4)
    metrics['after'] = _lum_percentiles(gray_out)
    bg_after = _background_map(gray_out, radius)
    metrics['after']['bg_med'] = round(float(np.median(bg_after)), 1)
    metrics['bg_med_after'] = metrics['after']['bg_med']
    metrics['crop_px'] = crop
    if desk_detail is not None:
        metrics['desk_detail'] = desk_detail
    metrics['stretch'] = sinfo
    return out_img, {'mode': mode, 'action': 'v3_clean',
                     'v3_color': bool(v3_color), 'metrics': metrics}


def enhance_paper(img, mode='auto', bbox=None, desk_mask=True, v3_color=True):
    """흰종이 보정 — auto는 3중 게이트 후 v3 클린 스캔, strong은 강보정.

    인자:
      img       : PIL.Image (RGB/L 어느 쪽이든 무관)
      mode      : 'off'   — 원본 무변경 (동일 객체 반환)
                  'auto'  — 3중 결정론적 게이트(원본 지표) 후
                              skip_uniform / skip_dark_or_photo / skip_color → 원본 보존,
                              v3_clean → v3 클린 스캔 적용
                  'strong' — 자동 판정 없는 명시적 강보정 (divide + p1~p99 정규화)
      bbox      : (x0, y0, x1, y1) 이미지 픽스 좌표 텍스트 외곽 — v3 책상 마스킹의
                  BBox+20px 하드 보호선·잉크 지표 측정 범위. None이면 책상 마스킹 생략.
      desk_mask : v3_clean ① 책상/여백 마스킹 적용 여부 (postprocess_page_image가
                  --trim-shadow auto일 때 True로 전달).
      v3_color  : P03-01 — v3_clean 통과 면의 RGB 컬러 보존(orig, chroma 14~32
                  smoothstep alpha) 기본 ON. False면 --v3-gray(순수 흑백) 레거시 경로.

    반환: (out_img, info)
      out_img : PIL.Image (off·스킵이면 입력과 동일 객체)
      info    : {'mode', 'action', 'metrics'}
                action: 'off' | 'skip_uniform' | 'skip_dark_or_photo' | 'skip_color'
                        | 'v3_clean' | 'applied'(strong 레거시)
                metrics: 게이트 지표(color_ratio·vivid_ratio·dark_ratio·dark60·
                  bright_ratio·bg_med·illum_spread) + bg_med_before/after·
                  ink_p1_before/after·ink_p50_before/after·white_frac_before/after·
                  crop_px + (v3_clean) v3_color·top_protect·vivid_ratio_after
                  + (v3_clean·strong) 'before'/'after' 밝기 백분위.
                  스킵이면 'before'/'after' 없음 (기존 호환).
    """
    if mode not in ENHANCE_MODES:
        raise ValueError(f'enhance_paper mode 오류: {mode!r} (허용: {ENHANCE_MODES})')
    if mode == 'off':
        return img, {'mode': mode, 'action': 'off', 'metrics': {}}

    arr = _as_rgb_array(img)
    gray = _gray_of(arr)
    h, w = gray.shape
    radius = max(15, min(h, w) // 12)
    bg = _background_map(gray, radius)
    metrics = _paper_metrics(arr, gray, bg)
    metrics['bg_med'] = round(float(np.median(bg)), 1)  # 배경 조명맵 중앙값

    if mode == 'auto':
        action = _auto_enhance_action(metrics)
        if action != 'v3_clean':
            _skip_metrics(metrics, gray, bbox)
            return img, {'mode': mode, 'action': action, 'metrics': metrics}
        return _v3_clean_scan(img, arr, gray, radius, bbox, desk_mask,
                              mode, metrics, v3_color=v3_color)
    action = 'applied'  # strong

    # strong: before = 원본(divide 전) 휘도 + 원본 배경 조명맵 중앙값
    metrics['before'] = _lum_percentiles(gray)
    metrics['before']['bg_med'] = metrics['bg_med']
    metrics['bg_med_before'] = metrics['bg_med']
    ink_b = _v3_ink_stats(gray, bbox)
    metrics['ink_p1_before'] = ink_b['p1']
    metrics['ink_p50_before'] = ink_b['p50']
    metrics['white_frac_before'] = round(float((gray >= 250).mean()), 4)

    out = _divide_by_background(arr, bg)
    # divide 결과 클리프 — 255 초과 채널은 최종 출력에서도 clip되므로
    # 정보 손실 없음. 스트레치 휘도 지표를 실제 출력 휘도와 일치시켜
    # 채널 clip로 인한 배경 휘도 손실(p92 기준 미달)을 방지한다.
    out = np.clip(out, 0.0, 255.0)
    lum = _gray_of(out)
    out = _strong_whiten(out)
    lum2 = _gray_of(out)
    # after = 최종 결과 휘도 + 최종 결과 배경 중앙값(재계산)
    metrics['after'] = _lum_percentiles(lum2)
    bg_after = _background_map(lum2, radius)
    metrics['after']['bg_med'] = round(float(np.median(bg_after)), 1)
    metrics['bg_med_after'] = metrics['after']['bg_med']
    metrics['ink_p1_after'] = metrics['ink_p1_before']
    metrics['ink_p50_after'] = metrics['ink_p50_before']
    metrics['white_frac_after'] = round(float((lum2 >= 250).mean()), 4)
    metrics['crop_px'] = {'top': 0, 'bottom': 0, 'left': 0, 'right': 0}
    out_img = Image.fromarray(np.clip(out, 0, 255).astype(np.uint8), mode='RGB')
    return out_img, {'mode': mode, 'action': action, 'metrics': metrics}


# ---------------------------------------------------------------------------
# 2. 동적 그림자 마스킹
# ---------------------------------------------------------------------------
def bbox_bounds_from_cache(cache_entry):
    """_bbox_cache.json 면 항목 → 텍스트 외곽 (min_x, min_y, max_x, max_y).

    캐시 좌표계 (면별 width/height 공간) 기준. 줄이 없으면 None.
    """
    lines = (cache_entry or {}).get('lines') or []
    if not lines:
        return None
    xs0 = [l['x'] for l in lines]
    ys0 = [l['y'] for l in lines]
    xs1 = [l['x'] + l['width'] for l in lines]
    ys1 = [l['y'] + l['height'] for l in lines]
    return (min(xs0), min(ys0), max(xs1), max(ys1))


def scale_bounds(bounds, src_w, src_h, dst_w, dst_h):
    """캐시 좌표계 외곽 → 이미지 픽스 좌표계 등방 스케일.

    src_w/src_h: 캐시 면 크기, dst_w/dst_h: 이미지 픽스 크기.
    """
    if not bounds:
        return None
    sx = dst_w / src_w
    sy = dst_h / src_h
    x0, y0, x1, y1 = bounds
    return (x0 * sx, y0 * sy, x1 * sx, y1 * sy)


def _band_stats(gray, side, depth):
    """한쪽 면 depth 밴드의 (평균, 표준편차). side: top/bottom/left/right."""
    if side == 'top':
        band = gray[depth, :]
    elif side == 'bottom':
        band = gray[gray.shape[0] - 1 - depth, :]
    elif side == 'left':
        band = gray[:, depth]
    else:  # right
        band = gray[:, gray.shape[1] - 1 - depth]
    if band.size == 0:
        return 255.0, 0.0
    return float(band.mean()), float(band.std())


def _band_smooth_arr(raw):
    """밴드 평균 휘도 배열 → 3px 중앙 정렬 이동평균 (양 끝 반사 패딩)."""
    limit = len(raw)
    if limit <= 1:
        return raw
    pad = np.concatenate([raw[:1], raw, raw[-1:]])
    return (pad[0:limit] + pad[1:limit + 1] + pad[2:limit + 2]) / 3.0


def _shadow_depth(gray, side, protect_limit, ref_lum):
    """한쪽 면 그림자 깊이 (px): 가장자리부터의 어두운 밴드 합산 깊이.

    protect_limit: 스캔 상한 (보호선까지 — 그 이상은 스캔 금지).
    ref_lum: 면 기준 휘도 (중앙부 중앙값). 밴드 평균이 ref - SHADOW_DELTA
    미만이거나 BLACK_ABS 미만이면 어두운 밴드로 판정.

    P01-02-17 v2: 1px 조기 break 제거 — 가장자리의 얇은 흰 테두리/노이즈
    (연속 비어두움 밴드)를 BRIGHT_TOLERANCE_PX(5px)까지 완충 허용하고 계속
    스캔한다. 곧바로 어두운 밴드가 다시 이어지면 합산(브리지된 밝은 px도
    depth에 포함). 밴드 판정은 3px 이동평균으로 노이즈를 완화하되, 원시
    밴드가 명확히 어두우면 희석에 상관없이 어두움 판정(시작 1px 과소검출
    방지), 원시 밴드가 면 기준보다 밝으면 이동평균의 어두움 희석에도
    카운트하지 않는다(끝 1px 과대검출 방지 — 흰 테두리/종이 보호).
    depth = min(검출, limit) — BBox+SAFE_MARGIN_PX 보호선 절대 침범 금지.
    """
    limit = min(MAX_SCAN_PX, protect_limit)
    if limit <= 0:
        return 0
    raw = np.empty(limit, dtype=np.float32)
    for d in range(limit):
        raw[d] = _band_stats(gray, side, d)[0]
    smooth = _band_smooth_arr(raw)
    dark = ((smooth < ref_lum - SHADOW_DELTA) | (smooth < BLACK_ABS)
            | (raw < ref_lum - SHADOW_DELTA) | (raw < BLACK_ABS))
    # 이동평균 희석 가드: 원시 밴드가 면 기준보다 밝으면(흰 테두리/종이)
    # 평활값이 어둡게 판정되어도 그림자로 카운트하지 않는다.
    dark &= ~(raw >= ref_lum - 5.0)
    depth = 0
    gap = 0
    for d in range(limit):
        if dark[d]:
            depth = d + 1  # 브리지된 밝은 px 포함 — 마지막 어두운 밴드 끝
            gap = 0
        else:
            gap += 1
            if gap > BRIGHT_TOLERANCE_PX:
                break  # 완충(5px) 초과 — 그림자 끝
    if depth < SHADOW_MIN_RUN:
        return 0
    return depth


def mask_border_shadow(img, bbox_bounds, mode='auto'):
    """동적 그림자·검은 띠 흰색 마스킹 (크롭 없음 — 이미지 크기 불변).

    인자:
      img         : PIL.Image
      bbox_bounds : (min_x, min_y, max_x, max_y) — 이미지 픽스 좌표계 텍스트 외곽.
                    (캐시 좌표계면 scale_bounds()로 변환 후 전달)
      mode        : 'off' — 원본 무변경 / 'auto' — 동적 검출 마스킹

    동작:
      - bbox 외곽 + SAFE_MARGIN_PX(20px) 하드 보호선: 보호선 안쪽은 절대 건드리지 않음.
      - 상하좌우 바깥쪽에서 안쪽으로 0~MAX_SCAN_PX(120px) 범위 밝기/표준편차 기반
        그림자·검은 띠 검출 (타이트 0~40px, 여유 최대 120px).
      - 검출된 띠를 #FFFFFF 흰색으로 마스킹 → BBox 좌표 오차 0% 유지.

    반환: (out_img, info)
      info: {'mode', 'action', 'sides': {'top','bottom','left','right'},
             'protected': (x0,y0,x1,y1), 'ref_lum'}
    """
    if mode not in TRIM_MODES:
        raise ValueError(f'mask_border_shadow mode 오류: {mode!r} (허용: {TRIM_MODES})')
    if mode == 'off':
        return img, {'mode': mode, 'action': 'off',
                     'sides': {'top': 0, 'bottom': 0, 'left': 0, 'right': 0},
                     'protected': None, 'ref_lum': None}

    arr = _as_rgb_array(img)
    gray = _gray_of(arr)
    h, w = gray.shape

    # 보호선: bbox 외곽 + 20px 확장, 이미지 클리프
    if bbox_bounds:
        x0, y0, x1, y1 = bbox_bounds
        px0 = max(0, int(np.floor(x0)) - SAFE_MARGIN_PX)
        py0 = max(0, int(np.floor(y0)) - SAFE_MARGIN_PX)
        px1 = min(w, int(np.ceil(x1)) + SAFE_MARGIN_PX)
        py1 = min(h, int(np.ceil(y1)) + SAFE_MARGIN_PX)
    else:
        px0, py0, px1, py1 = 0, 0, w, h

    # 면 기준 휘도: 중앙 50% 영역 중앙값 (robust)
    cy0, cy1 = h // 4, max(h // 4 + 1, 3 * h // 4)
    cx0, cx1 = w // 4, max(w // 4 + 1, 3 * w // 4)
    ref_lum = float(np.median(gray[cy0:cy1, cx0:cx1]))

    # 각 면 스캔 상한 = 보호선까지 거리 (보호선 침범 금지)
    limits = {
        'top': py0,
        'bottom': h - py1,
        'left': px0,
        'right': w - px1,
    }
    sides = {}
    for side in ('top', 'bottom', 'left', 'right'):
        sides[side] = _shadow_depth(gray, side, limits[side], ref_lum)

    if not any(sides.values()):
        return img, {'mode': mode, 'action': 'no_shadow', 'sides': sides,
                     'protected': (px0, py0, px1, py1), 'ref_lum': round(ref_lum, 1)}

    # 흰색 마스킹 (크롭 없음 — 이미지 크기 불변).
    # 밴드는 보호선 바깥으로만 제한되므로 보호선 안쪽은 구조적으로 불변.
    out = arr.copy()
    if sides['top'] > 0:
        out[:sides['top'], :, :] = 255.0
    if sides['bottom'] > 0:
        out[h - sides['bottom']:, :, :] = 255.0
    if sides['left'] > 0:
        out[:, :sides['left'], :] = 255.0
    if sides['right'] > 0:
        out[:, w - sides['right']:, :] = 255.0
    out_img = Image.fromarray(np.clip(out, 0, 255).astype(np.uint8), mode='RGB')
    return out_img, {'mode': mode, 'action': 'applied', 'sides': sides,
                     'protected': (px0, py0, px1, py1),
                     'ref_lum': round(ref_lum, 1)}


def _skip_trim_info(trim_mode, bounds, size):
    return {'mode': trim_mode, 'action': 'no_shadow',
            'sides': {'top': 0, 'bottom': 0, 'left': 0, 'right': 0},
            'protected': _protected_bounds(bounds, size),
            'ref_lum': None}


def postprocess_page_image(pil, bounds, enhance='off', trim='off', v3_color=True):
    """면 이미지 후처리 공용 파이프라인.

    enhance='auto' (P01-02-18 v3 · P03-01 v3_color):
      게이트 판정은 항상 원본 휘도/채도에서 1회 수행한다 (마스킹 전 원본 지표).
        · skip_uniform / skip_dark_or_photo / skip_color → 원본 보존(마스킹 없음)
        · v3_clean → ① 책상/여백 마스킹(trim='auto'일 때; bbox+20px 보호선,
          120px 상한 해제, 상단 내용 보호 마스크) → ② 중립 그레이 →
          ③ 조명 평탄화·Otsu 잉크 보존 스트레치 → ④ 약한 샤프닝 →
          ⑤ v3_color면 채도 14~32 컬러 전경만 원본 RGB 복원·상단 내용 보호 마스크
          (v3_color=False는 P01-02-18 흑백 레거시)
      tinfo는 v3 ① 책상 마스킹 결과(crop px)를 그대로 담아 보고서 통계와 호환된다.

    enhance='off'|'strong' (P01-02-17 v2 레거시):
      mask_border_shadow(trim) → enhance_paper(strong) 순서 유지.

    인자:
      pil     : PIL.Image (원본 면)
      bounds  : (min_x, min_y, max_x, max_y) 이미지 픽스 좌표계 텍스트 외곽
                (BBox+20px 하드 보호선·잉크 지표 범위). None이면 책상 마스킹 없음.
      enhance : 'off'|'auto'|'strong' — enhance_paper 모드
      trim    : 'off'|'auto' — auto에서는 v3 책상 마스킹 스위치, 그 외는
                mask_border_shadow 모드
      v3_color: P03-01 — True(기본)면 v3_clean 면의 RGB 컬러 보존(orig),
                False면 --v3-gray(순수 흑백) 경로.

    반환: (out_img, einfo, tinfo)
      einfo/tinfo: 각 함수의 info dict (off면 해당 모드 off info).
      두 모드 모두 off면 입력과 동일 객체 반환 (기존 동작 보존).
    """
    if enhance not in ENHANCE_MODES:
        raise ValueError(f'postprocess enhance 모드 오류: {enhance!r}')
    if trim not in TRIM_MODES:
        raise ValueError(f'postprocess trim 모드 오류: {trim!r}')
    if enhance == 'off' and trim == 'off':
        return pil, {'mode': 'off', 'action': 'off', 'metrics': {}}, \
            {'mode': 'off', 'action': 'off',
             'sides': {'top': 0, 'bottom': 0, 'left': 0, 'right': 0},
             'protected': None, 'ref_lum': None}
    if enhance == 'auto':
        pil, einfo = enhance_paper(pil, 'auto', bbox=bounds,
                                   desk_mask=(trim == 'auto'),
                                   v3_color=v3_color)
        if einfo['action'] == 'v3_clean':
            crop = einfo['metrics'].get('crop_px',
                                        {'top': 0, 'bottom': 0, 'left': 0,
                                         'right': 0})
            tinfo = {'mode': trim,
                     'action': ('applied' if any(crop.values())
                                else 'no_shadow'),
                     'sides': dict(crop),
                     'protected': _protected_bounds(bounds, pil.size),
                     'ref_lum': None}
        else:
            # 스킵 판정 면은 원본 보존 — 그림자 마스킹도 적용하지 않는다.
            tinfo = _skip_trim_info(trim, bounds, pil.size)
        return pil, einfo, tinfo
    # 1) trim 먼저 — 원본 휘도에서 그림자 검출 (enhance='off'이면 무변경 통과)
    pil, tinfo = mask_border_shadow(pil, bounds, trim)
    # 2) enhance 나중 — strong 강보정
    pil, einfo = enhance_paper(pil, enhance)
    return pil, einfo, tinfo


# ---------------------------------------------------------------------------
# 3. 기울기 측정 (분석 보고서 기록용 — 보정 미적용)
# ---------------------------------------------------------------------------
def _otsu_threshold(gray_u8):
    """Otsu 이진화 임계값 (결정론적, 256-bin 히스토그램)."""
    hist = np.bincount(gray_u8.ravel(), minlength=256).astype(np.float64)
    total = gray_u8.size
    if total == 0:
        return 128
    prob = hist / total
    omega = np.cumsum(prob)
    mu = np.cumsum(prob * np.arange(256))
    mu_t = mu[-1]
    denom = omega * (1.0 - omega)
    valid = denom > 1e-12
    if not valid.any():
        return 128
    sigma_b = np.where(valid, (mu_t * omega - mu) ** 2 / np.where(valid, denom, 1.0), 0.0)
    return int(np.argmax(sigma_b))


def estimate_skew_deg(img):
    """면 기울기 각도 측정 (도, 반시계 방향 양수) — 측정 전용, 보정 미적용.

    방법: 장변 800px 다운스케일 → Otsu 이진화 → 후보 각도(-10~+10도, 0.5도
    단계)별 회전 후 행 투영 프로파일 분산 최대화 (projection profile deskew).
    텍스트 줄이 수평이 되는 회전각 θ*를 찾고 skew_deg = -θ* 로 반환.

    반환: float (각도). 텍스트가 없으면 0.0.
    """
    if not isinstance(img, Image.Image):
        raise TypeError(f'img는 PIL.Image여야 함: {type(img).__name__}')
    im = img.convert('L')
    w, h = im.size
    scale = SKEW_MAX_SIDE / max(w, h)
    if scale < 1.0:
        im = im.resize((max(1, int(w * scale)), max(1, int(h * scale))),
                       Image.LANCZOS)
    g = np.asarray(im, dtype=np.uint8)
    thr = _otsu_threshold(g)
    binary = (g < thr).astype(np.float32)  # 텍스트(어두움)=1
    if binary.sum() < 50:
        return 0.0  # 텍스트 없음 — 기울기 정의 불가

    best_theta = 0.0
    best_score = -1.0
    angles = np.arange(-SKEW_ANGLE_RANGE, SKEW_ANGLE_RANGE + 1e-9,
                       SKEW_ANGLE_STEP)
    for theta in angles:
        rot = im.rotate(float(theta), fillcolor=255, resample=Image.BILINEAR)
        r = np.asarray(rot, dtype=np.uint8)
        b = (r < thr).astype(np.float32)
        profile = b.sum(axis=1)  # 행 투영 프로파일
        score = float(profile.var())
        if score > best_score:
            best_score = score
            best_theta = float(theta)
    return round(-best_theta, 2)


# ---------------------------------------------------------------------------
# 4. _old-YYMMDD.NO 리네임 백업
# ---------------------------------------------------------------------------
def backup_with_old_version(path):
    """기존 파일을 <stem>_old-YYMMDD.NO<ext>로 리네임 백업 (덮어쓰기 방지).

    예: foo_byImg.pdf → foo_byImg_old-270101.01.pdf
        같은 날 중복 시 .02, .03 … 자동 증가 (존재하는 이름 건너뜀).

    반환: 백업 경로 (str). path가 없으면 None (백업할 파일 없음).
    """
    if not os.path.isfile(path):
        return None
    directory = os.path.dirname(path) or '.'
    stem, ext = os.path.splitext(os.path.basename(path))
    yymmdd = time.strftime('%y%m%d')
    tag = f'{stem}_old-{yymmdd}'
    no = 1
    while True:
        candidate = os.path.join(directory, f'{tag}.{no:02d}{ext}')
        if not os.path.exists(candidate):
            break
        no += 1
        if no > 999:
            raise RuntimeError(f'백업 번호 고갈: {path}')
    os.rename(path, candidate)
    return candidate


# ---------------------------------------------------------------------------
# 5. 크기 표준화 (P01-02-17 v2) — 면 크기 통일 + BBox 좌표 동일 변환
# ---------------------------------------------------------------------------
def compute_canvas_size(sizes):
    """면 크기 목록 → 기준 캔버스 (max_w, max_h, 결정 면 번호).

    기준: 넓이(w*h)가 가장 큰 면. 동률이면 결정론적 tie-break —
    (넓이 내림차순, w 내림차순, h 내림차순, 면 번호 오름차순).

    인자: sizes — [(면번호, (w, h)), ...] (면번호는 1-based 정수).
    반환: (max_w, max_h, pg) — sizes가 비면 (0, 0, None).
    """
    if not sizes:
        return 0, 0, None
    best = None  # (-area, -w, -h, pg, w, h)
    for pg, (w, h) in sizes:
        key = (-int(w) * int(h), -int(w), -int(h), int(pg))
        if best is None or key < best[0]:
            best = (key, w, h, pg)
    return int(best[1]), int(best[2]), best[3]


def normalize_to_canvas(img, canvas_w, canvas_h):
    """면 이미지 → 비율 유지 확대 + 흰 배경(#FFFFFF) 캔버스 중앙 배치.

    scale = min(canvas_w/w, canvas_h/h) — 비율 유지 (확대/축소 모두 허용).
    pad_x = (canvas_w - w*scale)/2, pad_y = (canvas_h - h*scale)/2 —
    텍스트 레이어 좌표 변환(transform_bbox)과 동일한 패딩 공식.

    반환: (out_img, scale, pad_x, pad_y)
    """
    if not isinstance(img, Image.Image):
        raise TypeError(f'img는 PIL.Image여야 함: {type(img).__name__}')
    w, h = img.size
    if w <= 0 or h <= 0 or canvas_w <= 0 or canvas_h <= 0:
        raise ValueError(f'크기 오류: img=({w},{h}) canvas=({canvas_w},{canvas_h})')
    scale = min(canvas_w / float(w), canvas_h / float(h))
    nw = max(1, int(round(w * scale)))
    nh = max(1, int(round(h * scale)))
    if abs(scale - 1.0) > 1e-9:
        im = img.convert('RGB').resize((nw, nh), Image.LANCZOS)
    else:
        im = img.convert('RGB')
    canvas = Image.new('RGB', (canvas_w, canvas_h), (255, 255, 255))
    pad_x = (canvas_w - nw) / 2.0
    pad_y = (canvas_h - nh) / 2.0
    canvas.paste(im, (int(round(pad_x)), int(round(pad_y))))
    return canvas, scale, pad_x, pad_y


def transform_bbox(bbox, scale, pad_x, pad_y):
    """BBox 좌표 dict → 캔버스 좌표계 동일 변환 (텍스트 위치 오차 0%).

    x' = pad_x + x*scale, y' = pad_y + y*scale,
    w' = w*scale, h' = h*scale — normalize_to_canvas의 이미지 배치와
    동일한 scale·패딩을 써서 원본 면 기준 상대 위치가 정확히 보존된다.

    반환: 새 dict (원본 불변).
    """
    out = dict(bbox)
    out['x'] = pad_x + bbox['x'] * scale
    out['y'] = pad_y + bbox['y'] * scale
    out['width'] = bbox['width'] * scale
    out['height'] = bbox['height'] * scale
    return out
