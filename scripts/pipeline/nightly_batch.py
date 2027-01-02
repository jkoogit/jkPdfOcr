# -*- coding: utf-8 -*-
r"""nightly_batch.py — 야간 배치 파이프라인 (P01-02-10 · P01-02-13).

모드:
  --smoke    : 대표 5면 스모크 테스트 (캐시 재사용, 원본 무변경)
  --discover : req_image/req_pdf 신규 작업 스캔 (읽기 전용)
  --run      : 실전 러너 (P01-02-13) — 2단계 시분할 배치 처리
  --dry-run  : --run과 동일하되 로모/GPU/원본 이동 없이 계획만 출력

--run 파이프라인 (2단계 시분할 — 로모 1회 중지/복귀, 65권 대량 대응):
  입력 발견(req_image 폴더·zip + req_pdf) → 면 추출(zip 하위폴더 재귀)
  → Phase 1(GPU): 로모 중지 → PepperOCR-VL 면 텍스트(_pepper_cache, 이어하기)
     → try/finally 로모 자동 재기동(200/401 확인)
  → Phase 2(CPU): OCRia-nano BBox + text_normalize + v2 역매핑 PDF 조립
  → 검증(verify_pdf) → 임시 리소스 삭제 → 원본 이동(req_done/req_fail).

안전장치 3종 (하드 로직):
  ① ALL PASS → exit 0 / 검증 실패 → req_fail 이동·exit 2
  ② max_retries=3 (면/잡 단위 재시도 상한)
  ③ 타임아웃 (면/잡 단위 subprocess timeout)

제약: 기존 CZUR OCR 텍스트 미사용(이미지만 꺼내 새로 처리) ·
  --smoke/--discover는 로모 중지 없음·원본 무변경 · --run은 로모 시분할 후 자동 복귀.
"""
import sys, os, re, json, time, glob, shutil, zipfile, difflib, subprocess
from collections import Counter
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from text_normalize import normalize_line, pepper_plain_lines, join_orphan_context  # noqa: E402
from image_postprocess import (  # noqa: E402
    enhance_paper, mask_border_shadow, estimate_skew_deg,
    backup_with_old_version, bbox_bounds_from_cache, scale_bounds,
    postprocess_page_image, compute_canvas_size, normalize_to_canvas,
    transform_bbox, ENHANCE_MODES, TRIM_MODES, NORMALIZE_SIZE_MODES,
)
from auto_toc import (  # noqa: E402
    AUTO_TOC_MODES, build_toc as build_auto_toc, inject_pdf_toc,
    load_pepper_texts,
)
from cover_replace import COVER_MODES, run_cover_stage  # noqa: E402

sys.stdout.reconfigure(encoding='utf-8')

# ---------------------------------------------------------------------------
# 경로 / 상수
# ---------------------------------------------------------------------------
BASE = r'D:\dev\resource\pdf-ocr'
REQ_IMAGE = os.path.join(BASE, 'req_image')
REQ_PDF = os.path.join(BASE, 'req_pdf')
REQ_DONE = os.path.join(BASE, 'req_done')
REQ_FAIL = os.path.join(BASE, 'req_fail')
RES_OCR = os.path.join(BASE, 'res_ocr')

# 캐시 (어제 산출물 재사용 — 읽기 전용)
BBOX_CACHE = os.path.join(BASE, r'res_ocr\261231\_bbox_cache_472.json')
PEPPER_DIR = os.path.join(BASE, r'res_ocr_tc11\full472\PepperOCR-VL')
SMOKE_SRC = os.path.join(REQ_DONE, '261231', '그냥Postgres_vnxㅁOcr')
SMOKE_PAGES = [25, 30, 89, 176, 466]

# 안전장치 3종
MAX_RETRIES = 3
PAGE_TIMEOUT = 120       # 면 단위 subprocess timeout (초)
JOB_TIMEOUT = 3600       # 잡 단위 timeout (초)

# 이미지 확장자 (zip 하위폴더 재귀 추출 대상)
IMG_EXTS = ('.jpg', '.jpeg', '.png')

# ---------------------------------------------------------------------------
# P01-02-13: --run 실전 러너 — 로모 시분할 + PepperOCR-VL(GPU) + OCRia-nano(CPU)
# ---------------------------------------------------------------------------
LOMO_PORT = 8008
PEPPER_PORT = 8090
LLAMA_SERVER = r'D:\dev\workspace\ai\llama.cpp\b13810\llama-server.exe'
PEPPER_GGUF = r'D:\dev\workspace\ai\models\pepperocr\PepperOCR-VL.Q4_K_M.gguf'
PEPPER_MMPROJ = r'D:\dev\workspace\ai\models\pepperocr\PepperOCR-VL.mmproj-Q8_0.gguf'
LOMO_START_BAT = r'D:\dev\workspace\ai\qwen4-local\Amperite\start.bat'
PEPPER_PROMPT_PATH = os.path.join(BASE, r'tc11\prompt.txt')
PEPPER_API = f'http://127.0.0.1:{PEPPER_PORT}/v1/chat/completions'
PEPPER_MAX_SIDE = 2339       # 200 DPI 상당 (TC11 확정값)
PEPPER_JPEG_Q = 90
PEPPER_PAGE_TIMEOUT = 900    # 면 단위 API timeout (초)
PEPPER_HEALTH_TIMEOUT = 180  # llama-server /health 대기 (초)
LOMO_RESTART_TIMEOUT = 300   # 로모 재기동 /v1/models 대기 (초)
GPU_FREE_MIB = 2048          # 로모 종료 후 GPU 메모리 해제 기준 (MiB)
# 로모 조상 체인 허용 프로세스 (이 외 조상은 시스템/스케줄러라 워킹 정지)
LOMO_ANCESTOR_NAMES = frozenset((
    'cmd.exe', 'conhost.exe', 'basalt.exe', 'python.exe',
    'powershell.exe', 'pwsh.exe',
))
# 실전 검증 최소 용량 (면당 20KB 하한 — 스모크 MIN_PDF_BYTES와 별도)
RUN_MIN_BYTES_PER_PAGE = 20 * 1024

# PDF / 검증
FONT_PATH = r'C:\Windows\Fonts\malgun.ttf'
FONT_NAME = 'MalgunKor'
DEFAULT_W, DEFAULT_H = 595.3, 842.0
BASELINE_K = 0.28
FALLBACK_MIN_RATIO = 0.30
MIN_PDF_BYTES = 1024     # 스모크: 최소 용량 (실전: 50MB)
KEYWORDS_025 = ['이 책은 3부', '집중합니다', '1장은', '2장은', '3장은', '데이터 접근 보안']

T0 = time.time()


def log(msg):
    # #60: 절대 시각(로컬, 밀리초 3자리) + 누적 경과 초 병기
    now = datetime.now().strftime('%Y-%m-%d %H:%M:%S.%f')[:-3]
    print(f'[{now} | {time.time() - T0:7.1f}s] {msg}', flush=True)


# ---------------------------------------------------------------------------
# 안전장치 ② max_retries / ③ 타임아웃
# ---------------------------------------------------------------------------
def with_retries(fn, what, max_retries=MAX_RETRIES):
    """② 면/잡 단위 재시도 상한. 마지막 시도까지 실패하면 예외 전파."""
    last = None
    for attempt in range(1, max_retries + 1):
        try:
            return fn()
        except Exception as e:  # noqa: BLE001
            last = e
            log(f'  (재시도 {attempt}/{max_retries}) {what}: {e}')
    raise RuntimeError(f'{what}: {max_retries}회 재시도 후 실패 — {last}')


def run_with_timeout(fn, timeout, what):
    """③ 면/잡 단위 타임아웃 (인프로세스 작업용, 스레드 기반)."""
    import threading
    result = {}
    error = {}

    def _target():
        try:
            result['v'] = fn()
        except Exception as e:  # noqa: BLE001
            error['e'] = e

    t = threading.Thread(target=_target, daemon=True)
    t.start()
    t.join(timeout)
    if t.is_alive():
        raise TimeoutError(f'{what}: 타임아웃 {timeout}s 초과')
    if 'e' in error:
        raise error['e']
    if 'v' not in result:
        raise RuntimeError(f'{what}: 실패 (결과 없음)')
    return result['v']


def run_subprocess_with_timeout(cmd, timeout, what):
    """③ 외부 프로세스(subprocess) 타임아웃."""
    try:
        p = subprocess.run(cmd, timeout=timeout, capture_output=True, text=True,
                           encoding='utf-8', errors='replace')
    except subprocess.TimeoutExpired:
        raise TimeoutError(f'{what}: subprocess 타임아웃 {timeout}s 초과')
    if p.returncode != 0:
        raise RuntimeError(f'{what}: exit {p.returncode} — {p.stderr[:200]}')
    return p.stdout


# ---------------------------------------------------------------------------
# 순백 감지 (numpy) — 환각 가드
# ---------------------------------------------------------------------------
WHITE_MEAN_LUM = 245.0
WHITE_STD = 10.0
WHITE_FRAC = 0.01


def white_stats(img_path):
    import numpy as np
    from PIL import Image
    with Image.open(img_path) as im:
        g = np.asarray(im.convert('L'), dtype=np.float32)
    return (float(g.mean()), float(g.std()), float((g < 200).mean()))


def is_white(stats):
    mean_lum, std, frac = stats
    return mean_lum >= WHITE_MEAN_LUM and std <= WHITE_STD and frac <= WHITE_FRAC


# ---------------------------------------------------------------------------
# 역매핑 정렬 (신규 정규화 + 고아 줄 문맥 연결, BBox 줄 분리 유지)
# ---------------------------------------------------------------------------
def align_page(ordered_lines, pepper_text):
    """OCRia BBox 뼈대(줄 분리 유지) + Pepper 정렬 스트림(고아 줄 연결).

    고아 줄(`니다.` 등) 문맥 연결은 Pepper 정렬 스트림에만 적용 —
    BBox 구조는 원본 줄 그대로 (Foxit/Xodo 형광펜 위치 보존).
    """
    ocria_texts = [normalize_line(b['text']) for b in ordered_lines]
    ocria_stream = '\n'.join(ocria_texts)
    intervals = []
    pos = 0
    for t in ocria_texts:
        intervals.append((pos, pos + len(t)))
        pos += len(t) + 1

    # Pepper: 정규화 + 고아 줄 문맥 연결 (정렬 스트림 전용)
    p_lines = pepper_plain_lines(pepper_text)
    p_joined, _spans = join_orphan_context(p_lines)
    pepper_stream = '\n'.join(p_joined)

    sm = difflib.SequenceMatcher(None, ocria_stream, pepper_stream, autojunk=False)
    ops = sm.get_opcodes()

    def mapped_slice(s, e):
        parts = []
        for tag, i1, i2, j1, j2 in ops:
            if tag == 'delete':
                continue
            os_, oe_ = max(i1, s), min(i2, e)
            if os_ >= oe_:
                continue
            if tag == 'equal':
                parts.append(pepper_stream[j1 + (os_ - i1): j1 + (oe_ - i1)])
            else:
                il = i2 - i1
                if il <= 0:
                    parts.append(pepper_stream[j1:j2])
                    continue
                a = j1 + round((os_ - i1) * (j2 - j1) / il)
                b = j1 + round((oe_ - i1) * (j2 - j1) / il)
                parts.append(pepper_stream[a:b])
        return ''.join(parts)

    placements = []
    n_fallback = n_mapped = 0
    for idx, (s, e) in enumerate(intervals):
        ocr = ocria_texts[idx]
        m = mapped_slice(s, e)
        if len(m) < FALLBACK_MIN_RATIO * len(ocr):
            text = ocr
            n_fallback += 1
            is_fb = True
        else:
            text = m
            n_mapped += 1
            is_fb = False
        placements.append({'bbox': ordered_lines[idx], 'text': text,
                           'ocr': ocr, 'mapped': m, 'is_fallback': is_fb})
    return placements, {'ratio': round(sm.ratio(), 3), 'n_opcodes': len(ops),
                        'mapped': n_mapped, 'fallback': n_fallback,
                        'n_lines': len(ordered_lines)}


def ocria_fallback_placements(ordered_lines):
    """폭주 가드 폴백: OCRia 줄 텍스트를 그대로 배정."""
    placements = []
    for b in ordered_lines:
        t = normalize_line(b['text'])
        placements.append({'bbox': b, 'text': t, 'ocr': t, 'mapped': t,
                           'is_fallback': True})
    return placements, {'ratio': None, 'n_opcodes': 0, 'mapped': 0,
                        'fallback': len(ordered_lines),
                        'n_lines': len(ordered_lines)}


# ---------------------------------------------------------------------------
# PDF 오버레이 (reportlab, render_mode=3)
# ---------------------------------------------------------------------------
def draw_invisible_text(c, bbox, text, W, H):
    from reportlab.pdfbase import pdfmetrics
    if not text:
        return
    x = bbox['x']
    h = bbox['height'] or 10
    w = bbox['width'] or 50
    fs = max(1.0, h * 0.85)
    try:
        w_text = pdfmetrics.stringWidth(text, FONT_NAME, fs)
    except Exception:  # noqa: BLE001
        w_text = max(len(text) * fs * 0.6, 0.1)
    Tz = max(50.0, min(200.0, 100.0 * w / max(w_text, 0.1)))
    box_y1 = bbox['y'] + h
    y_baseline = H - box_y1 + fs * BASELINE_K
    t = c.beginText()
    t.setTextOrigin(x, y_baseline)
    t.setFont(FONT_NAME, fs)
    t.setTextRenderMode(3)
    t.setHorizScale(Tz)
    t.textOut(text)
    c.drawText(t)


# ---------------------------------------------------------------------------
# Gutter 기반 2단 감지 + 읽기순서 (build_byimg_472.py v2 재사용)
# ---------------------------------------------------------------------------
GUTTER_MIN_WFRAC = 0.08
GUTTER_CENTER_LO = 0.30
GUTTER_CENTER_HI = 0.70
GUTTER_SIDE_MINFRAC = 0.20


def widest_internal_gap(lines):
    ivs = sorted((b['x'], b['x'] + b['width']) for b in lines)
    merged = []
    for a, b in ivs:
        if merged and a <= merged[-1][1] + 0.5:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    if len(merged) < 2:
        return None
    gaps = [(merged[i][1], merged[i + 1][0]) for i in range(len(merged) - 1)]
    g = max(gaps, key=lambda t: t[1] - t[0])
    return g if g[1] - g[0] > 0 else None


def detect_two_column(lines, W):
    N = len(lines)
    if N < 4:
        return False, None
    g = widest_internal_gap(lines)
    if g is None:
        return False, None
    gw = g[1] - g[0]
    gc = (g[0] + g[1]) / 2
    left_n = sum(1 for b in lines if b['x'] + b['width'] <= g[0] + 0.5)
    right_n = sum(1 for b in lines if b['x'] >= g[1] - 0.5)
    ok = (gw >= GUTTER_MIN_WFRAC * W
          and GUTTER_CENTER_LO * W <= gc <= GUTTER_CENTER_HI * W
          and left_n >= GUTTER_SIDE_MINFRAC * N
          and right_n >= GUTTER_SIDE_MINFRAC * N)
    return ok, g


def reading_order(lines, W):
    if not lines:
        return []
    two, g = detect_two_column(lines, W)
    if not two:
        return sorted(lines, key=lambda b: b['y'])
    headers = [b for b in lines
               if b['width'] >= 0.55 * W
               or (b['x'] <= 0.12 * W and b['x'] + b['width'] >= 0.88 * W)]
    hset = set(id(b) for b in headers)
    cols = [b for b in lines if id(b) not in hset]
    left = [b for b in cols if b['x'] + b['width'] <= g[0] + 0.5]
    right = [b for b in cols if b['x'] >= g[1] - 0.5]
    gcen = (g[0] + g[1]) / 2
    for b in cols:
        if b not in left and b not in right:
            (left if (b['x'] + b['width'] / 2) < gcen else right).append(b)
    return (sorted(headers, key=lambda b: b['y'])
            + sorted(left, key=lambda b: b['y'])
            + sorted(right, key=lambda b: b['y']))


# ---------------------------------------------------------------------------
# PDF 조립 (캐시 BBox + Pepper + 신규 정규화)
# ---------------------------------------------------------------------------
def load_pepper_text(pepper_dir, pg):
    p = os.path.join(pepper_dir, f'pg_{pg:03d}.txt')
    return open(p, encoding='utf-8').read() if os.path.isfile(p) else ''


def _postprocess_page(img_path, pg, cache, enhance_mode, trim_mode,
                      post_stats=None, canvas_wh=None, size_page=None,
                      v3_color=True):
    """면 이미지 후처리 — auto는 3중 게이트+v3 클린 스캔, 그 외 trim → enhance.

    반환: reportlab drawImage 용 드로어블.
      - 후처리/정규화 모두 off: 원본 경로 str (기존 동작 보존 — P01-02-16 호환)
      - 그 외: PIL.Image (canvas_wh 주어지면 캔버스 크기 — P01-02-17 v2)
        → build_pdf에서 JPEG(q85) 재인코딩 후 ImageReader 래핑.

    P01-02-17 v2 순서 수정: enhance='off'|'strong'에서는 trim → enhance
    (원본 휘도에서 mask_border_shadow 먼저 검출·마스킹 후 enhance_paper).
    공용 파이프라인은 image_postprocess.postprocess_page_image()가 담당.

    P01-02-18 v3: enhance='auto'에서는 postprocess_page_image가 원본 지표로
    게이트(skip_uniform → skip_dark_or_photo → skip_color → v3_clean)를 1회
    판정하고, v3_clean 면만 책상 마스킹(trim='auto'일 때) + 조명 평탄화·
    스트레치·샤프닝을 적용한다. 스킵 면은 원본 보존(마스킹 없음).
    trim 은 _bbox_cache.json 텍스트 외곽을 이미지 픽스 좌표로 스케일해
    BBox+20px 하드 보호선을 보장한다 (auto에서는 잉크 지표 범위로도 쓰임).
    post_stats 키 형식(enhance/enhance_metrics/trim/shadow_sides/trim_detail)은
    P01-02-16과 동일하게 유지.

    P01-02-17 v2 크기 표준화: canvas_wh (max_w, max_h)가 주어지면 후처리
    결과에 normalize_to_canvas(비율 유지 확대 + 흰 캔버스 중앙 배치)를
    적용해 캔버스 크기 JPEG(ImageReader) 드로어블을 반환하고
    (scale, pad_x, pad_y)를 size_page[str(pg)]에 기록한다.
    """
    if enhance_mode == 'off' and trim_mode == 'off' and canvas_wh is None:
        return img_path
    import io
    from PIL import Image as _PILImage
    pil = _PILImage.open(img_path)
    bounds = None
    if trim_mode != 'off' or enhance_mode == 'auto':
        ext = cache.get(str(pg))
        if (ext and ext.get('lines') and ext.get('width')
                and ext.get('height')):
            cb = bbox_bounds_from_cache(ext)
            if cb:
                iw, ih = pil.size
                bounds = scale_bounds(cb, ext['width'], ext['height'], iw, ih)
    pil, einfo, tinfo = postprocess_page_image(pil, bounds,
                                               enhance=enhance_mode,
                                               trim=trim_mode,
                                               v3_color=v3_color)
    if post_stats is not None:
        if enhance_mode != 'off':
            enh = post_stats.setdefault('enhance', {})
            enh[einfo['action']] = enh.get(einfo['action'], 0) + 1
            post_stats.setdefault('enhance_metrics', {})[str(pg)] = einfo
        if trim_mode != 'off':
            tr = post_stats.setdefault('trim', {})
            tr[tinfo['action']] = tr.get(tinfo['action'], 0) + 1
            sides = post_stats.setdefault(
                'shadow_sides', {'top': [], 'bottom': [], 'left': [], 'right': []})
            for side, px in tinfo['sides'].items():
                sides[side].append(px)
            post_stats.setdefault('trim_detail', {})[str(pg)] = tinfo
    # P01-02-17 v2: 캔버스 정규화 (비율 유지 확대 + 흰 배경 중앙 배치)
    if canvas_wh is not None:
        pil, nscale, pad_x, pad_y = normalize_to_canvas(pil, canvas_wh[0],
                                                        canvas_wh[1])
        if size_page is not None:
            size_page[str(pg)] = {'scale': nscale, 'pad_x': pad_x,
                                  'pad_y': pad_y}
    # reportlab 5.x drawImage는 PIL.Image 직접 미허용 — ImageReader 래핑 필수.
    # 무손실(Flate) 임베드 시 면당 ~3.7MB로 폭증(원본 JPEG DCT 대비 ~6배) —
    # 후처리 이미지를 JPEG(q85) BytesIO로 재인코딩해 원본과 동급 용량 유지.
    if pil.mode != 'RGB':
        pil = pil.convert('RGB')
    buf = io.BytesIO()
    pil.save(buf, format='JPEG', quality=85)
    buf.seek(0)
    from reportlab.lib.utils import ImageReader
    return ImageReader(buf)


def build_pdf(page_imgs, out_path, cache, pepper_dir, doc_id, build_ver,
              runaway_pages=None, enhance_mode='off', trim_mode='off',
              post_stats=None, normalize_size='off', v3_color=True):
    """page_imgs: [(pg, img_path), ...] → searchable PDF 조립.

    순백 면: 이미지만 (텍스트 레이어 비움). 폭주 면: OCRia 폴백.
    그 외: 캐시 BBox + Pepper 정렬(신규 정규화 + 고아 줄 연결).

    #36: 비순백 면의 BBox 캐시 이상(없음/오류/0줄)은 책 전체를 중단시키지 않고
    이미지 전용 삽입(텍스트 레이어 비움) 폴백 + `no_bbox_fallback` 카운트.
    단, 폴백 면 비율이 50% 초과(전체 2면 이상)면 실제 OCR 장애로 판단해 중단.

    P01-02-16 후처리 (기본 off — 옵션 미지정 시 기존 동작 그대로):
      enhance_mode: 흰종이 보정 off|auto|strong (면별 _postprocess_page 적용).
      trim_mode   : 그림자 마스킹 off|auto (_bbox_cache 외곽 + 20px 보호선).
      post_stats  : dict면 후처리 통계 수집 (분석 보고서용).

    P01-02-17 v2 크기 표준화 (기본 off — 기존 동작 완전 보존):
      normalize_size: off|max. max면 책 전체 면 크기 스캔(cheap — Pillow
        Image.open().size만 읽기) → 넓이 최대 면 기준 캔버스 (max_w, max_h)
        산출 → 면별 비율 유지 확대(scale = min(max_w/w, max_h/h)) + 흰 배경
        캔버스 중앙 배치. 모든 면(순백·폴백 포함) 페이지 크기 = 캔버스.
        BBox 좌표는 캐시→픽스→캔버스 2단계 동일 변환(텍스트 위치 오차 0%):
        x_pix = x_cache * (w/ext_w), x' = pad_x + x_pix * scale.
        off면 면별 ext['width']/['height'] (순백은 DEFAULT_W/H) 유지.
    """
    from reportlab.pdfgen import canvas
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    pdfmetrics.registerFont(TTFont(FONT_NAME, FONT_PATH))

    if normalize_size not in NORMALIZE_SIZE_MODES:
        raise ValueError(
            f'normalize_size 오류: {normalize_size!r} (허용: {NORMALIZE_SIZE_MODES})')

    runaway_pages = set(runaway_pages or [])
    # #36: 사전 스캔 — 순백/폴백 면 분류 (white_stats 1회 계산 재사용)
    prescan = []
    fallback_pgs = []
    for pg, img in page_imgs:
        st = white_stats(img)
        prescan.append(st)
        if is_white(st):
            continue
        ext = cache.get(str(pg))
        if not ext or not ext.get('lines') or ext.get('error'):
            fallback_pgs.append(pg)
    total = len(page_imgs)
    if total >= 2 and len(fallback_pgs) / total > 0.5:
        raise RuntimeError(
            f'BBox 캐시 이상 면 {len(fallback_pgs)}/{total}면(>50%) — '
            f'OCR 장애로 판단, 조립 중단: {fallback_pgs[:20]}')
    if fallback_pgs:
        log(f'  WARNING: BBox 캐시 이상(없음/오류/0줄) {len(fallback_pgs)}면 — '
            f'이미지만 삽입 폴백: {fallback_pgs[:20]}')

    # P01-02-17 v2: 크기 표준화 기준 캔버스 (cheap scan — size만 읽기)
    canvas_wh = None
    img_sizes = {}
    size_norm_stats = {'mode': normalize_size}
    if normalize_size == 'max':
        from PIL import Image as _PILImage
        sizes = []
        for pg, img in page_imgs:
            with _PILImage.open(img) as _im:
                sz = _im.size
            sizes.append((pg, sz))
            img_sizes[pg] = sz
        cw, ch, cpg = compute_canvas_size(sizes)
        canvas_wh = (cw, ch)
        size_norm_stats.update({
            'canvas_w': cw, 'canvas_h': ch, 'canvas_page': cpg,
            'upscaled': 0, 'same': 0, 'downscaled': 0,
            'scale_min': None, 'scale_max': None, 'scale_mean': None,
        })
        log(f'  크기 표준화: 캔버스 ({cw}, {ch}) — 결정 면 {cpg}')

    c = canvas.Canvas(out_path)
    c.setAuthor('pdfrend')
    c.setTitle(f'{doc_id} searchable PDF')
    c.setCreator('nightly_batch (reportlab, CPU)')
    stats_tot = {'lines': 0, 'mapped': 0, 'line_fallback': 0, 'white': 0,
                 'no_bbox_fallback': 0}
    fallback_set = set(fallback_pgs)
    size_page = {}  # 면별 정규화 메타 (scale/pad) — BBox 변환에 사용
    scale_vals = []

    for (pg, img), stats in zip(page_imgs, prescan):
        # P01-02-16 후처리 + P01-02-17 v2 순서: trim → enhance (+캔버스 정규화).
        # all off면 원본 경로 그대로.
        drawable = _postprocess_page(img, pg, cache, enhance_mode, trim_mode,
                                     post_stats, canvas_wh=canvas_wh,
                                     size_page=size_page, v3_color=v3_color)
        if canvas_wh is not None:
            W, H = canvas_wh
            nmeta = size_page.get(str(pg), {})
            nscale = nmeta.get('scale', 1.0)
            pad_x = nmeta.get('pad_x', 0.0)
            pad_y = nmeta.get('pad_y', 0.0)
            scale_vals.append(nscale)
            if nscale > 1.0001:
                size_norm_stats['upscaled'] += 1
            elif nscale < 0.9999:
                size_norm_stats['downscaled'] += 1
            else:
                size_norm_stats['same'] += 1
        elif is_white(stats):
            W, H = DEFAULT_W, DEFAULT_H
        elif pg in fallback_set:
            W, H = DEFAULT_W, DEFAULT_H
        else:
            ext = cache.get(str(pg))
            W = ext['width'] or DEFAULT_W
            H = ext['height'] or DEFAULT_H
        c.setPageSize((W, H))
        c.drawImage(drawable, 0, 0, width=W, height=H,
                    preserveAspectRatio=False)
        if is_white(stats):
            stats_tot['white'] += 1
            log(f'  면 {pg}: 순백 스킵 (텍스트 레이어 비움)')
            c.showPage()
            continue
        if pg in fallback_set:
            # #36: 이미지 전용 삽입 (텍스트 레이어 비움) — 책 전체 중단 없음
            stats_tot['no_bbox_fallback'] += 1
            log(f'  면 {pg}: BBox 캐시 이상 — 이미지 전용 삽입 '
                f'(텍스트 레이어 비움)')
            c.showPage()
            continue
        ext = cache.get(str(pg))
        # reading_order는 캐시 좌표계 기준 (gutter 감지 비율 — 면별 ext 너비)
        ordered = reading_order(ext['lines'], ext['width'] or DEFAULT_W)
        pepper_text = load_pepper_text(pepper_dir, pg)
        if pg in runaway_pages:
            placements, meta = ocria_fallback_placements(ordered)
        else:
            placements, meta = align_page(ordered, pepper_text)
        for pl in placements:
            bbox = pl['bbox']
            if canvas_wh is not None:
                # 캐시 좌표계 → 이미지 픽스 좌표계 (면별 원본 픽스/캐시 비율)
                # — 면별 원본 픽스 크기 기준이어야 함 (캔버스 아님):
                #   x_pix = x_cache * (w_px / ext_w)
                w_px, h_px = img_sizes[pg]
                ext_w = ext['width'] or DEFAULT_W
                ext_h = ext['height'] or DEFAULT_H
                kx = w_px / ext_w
                ky = h_px / ext_h
                bbox = {
                    'x': bbox['x'] * kx, 'y': bbox['y'] * ky,
                    'width': bbox['width'] * kx, 'height': bbox['height'] * ky,
                    'text': bbox.get('text'),
                }
                # 픽스 → 캔버스 (이미지 배치와 동일 scale·pad)
                bbox = transform_bbox(bbox, nscale, pad_x, pad_y)
            draw_invisible_text(c, bbox, pl['text'], W, H)
        stats_tot['lines'] += meta['n_lines']
        stats_tot['mapped'] += meta['mapped']
        stats_tot['line_fallback'] += meta['fallback']
        log(f'  면 {pg}: {meta["n_lines"]}줄 mapped={meta["mapped"]} '
            f'fallback={meta["fallback"]} ratio={meta["ratio"]}')
        c.showPage()

    c.save()
    log(f'PDF 저장: {out_path} ({os.path.getsize(out_path):,} bytes)')
    if scale_vals:
        size_norm_stats['scale_min'] = round(min(scale_vals), 4)
        size_norm_stats['scale_max'] = round(max(scale_vals), 4)
        size_norm_stats['scale_mean'] = round(
            sum(scale_vals) / len(scale_vals), 4)
    if post_stats is not None:
        post_stats['size_normalize'] = size_norm_stats
        if canvas_wh is not None:
            post_stats['size_page'] = size_page
    return stats_tot


# ---------------------------------------------------------------------------
# 검증 (안전장치 ①: ALL PASS 판정)
# ---------------------------------------------------------------------------
def verify_pdf(out_path, page_imgs, white_pgs, doc_id, build_ver, min_bytes):
    from pypdf import PdfReader
    checks = {}
    checks['pdf_exists'] = os.path.isfile(out_path)
    size = os.path.getsize(out_path) if checks['pdf_exists'] else 0
    checks['pdf_size_bytes'] = size
    checks['pdf_size_gt_min'] = size > min_bytes

    reader = PdfReader(out_path)
    npages = len(reader.pages)
    checks['pdf_pages'] = npages
    checks['pages_eq_expected'] = (npages == len(page_imgs))

    # 025면 키워드 (스모크: 025면이 포함된 경우)
    pg_list = [pg for pg, _ in page_imgs]
    if 25 in pg_list:
        idx = pg_list.index(25)
        t25 = reader.pages[idx].extract_text() or ''
        kw = {k: (k in t25) for k in KEYWORDS_025}
        checks['kw_025'] = kw
        checks['kw_025_count'] = sum(kw.values())

    # 순백 면 환각 0자
    white_chars = {}
    for pg in white_pgs:
        if pg in pg_list:
            idx = pg_list.index(pg)
            t = reader.pages[idx].extract_text() or ''
            white_chars[str(pg)] = len(t.strip())
    checks['white_chars'] = white_chars
    checks['white_zero_chars'] = all(v == 0 for v in white_chars.values())

    hard = [checks['pdf_exists'], checks['pdf_size_gt_min'],
            checks['pages_eq_expected'], checks['white_zero_chars']]
    all_pass = all(hard)
    checks['all_pass'] = all_pass
    return checks, all_pass


# ---------------------------------------------------------------------------
# 입력 발견 (req_image 폴더/zip + req_pdf PDF)
# ---------------------------------------------------------------------------
def discover_jobs():
    """req_image(서브폴더/zip) + req_pdf(*.pdf) 신규 작업 스캔 (읽기 전용)."""
    jobs = []
    if os.path.isdir(REQ_IMAGE):
        for entry in sorted(os.listdir(REQ_IMAGE)):
            p = os.path.join(REQ_IMAGE, entry)
            if os.path.isdir(p):
                jobs.append(('image_dir', p))
            elif entry.lower().endswith('.zip'):
                jobs.append(('image_zip', p))
    if os.path.isdir(REQ_PDF):
        for entry in sorted(os.listdir(REQ_PDF)):
            if entry.lower().endswith('.pdf'):
                jobs.append(('pdf', os.path.join(REQ_PDF, entry)))
    return jobs


def extract_pdf_pages(pdf_path, out_dir, timeout=JOB_TIMEOUT):
    """req_pdf → 면 이미지 추출 (pypdfium2, 타임아웃 ③ — 잡 단위).

    472면급 PDF 렌더는 면 단위 120초가 아닌 잡 단위 JOB_TIMEOUT(1시간) 기준
    (P01-02-13: --run 실전 PDF 잡에서 면 수 비례 소요 대응).
    """
    def _do():
        import pypdfium2 as pdfium
        os.makedirs(out_dir, exist_ok=True)
        pdf = pdfium.PdfDocument(pdf_path)
        n = len(pdf)
        paths = []
        for i in range(n):
            page = pdf[i]
            bmp = page.render(scale=2.0)
            img = bmp.to_pil()
            p = os.path.join(out_dir, f'page_{i + 1:04d}.png')
            img.save(p)
            paths.append((i + 1, p))
        pdf.close()
        return paths
    return run_with_timeout(_do, timeout, f'PDF 면 추출 {os.path.basename(pdf_path)}')


def extract_zip_pages(zip_path, out_dir):
    """req_image zip → 면 이미지 추출 (zip 하위폴더 재귀 지원, P01-02-13).

    os.walk로 전 폴더 재귀 스캔: zip 내부 하위폴더의 .jpg/.jpeg/.png도
    누락 없이 상대경로 정렬 추출. 비이미지 파일(CZUR 텍스트·중첩 zip 등)과
    macOS 잔재(__MACOSX 폴더·._ 리소스 포크)는 무시.
    반환: [(면번호 1-based, 절대경로), ...]
    """
    os.makedirs(out_dir, exist_ok=True)
    with zipfile.ZipFile(zip_path) as zf:
        zf.extractall(out_dir)
    rel_paths = []
    for root, dirs, files in os.walk(out_dir):
        # __MACOSX 잔재 폴더는 스캔 제외
        dirs[:] = [d for d in dirs if d != '__MACOSX']
        if os.path.basename(root) == '__MACOSX':
            continue
        for f in files:
            if f.startswith('._'):
                continue  # AppleDouble 리소스 포크
            if f.lower().endswith(IMG_EXTS):
                rel = os.path.relpath(os.path.join(root, f), out_dir)
                rel_paths.append(rel.replace(os.sep, '/'))
    rel_paths.sort(key=lambda s: s.lower())
    return [(i + 1, os.path.join(out_dir, p.replace('/', os.sep)))
            for i, p in enumerate(rel_paths)]


# ---------------------------------------------------------------------------
# 로모 시분할 제어 (P01-02-13) — 중지 → PepperOCR-VL → try/finally 재기동
# ---------------------------------------------------------------------------
def lomo_healthy(timeout=5):
    """로모 헬스체크: GET /v1/models → 200 또는 401이면 정상.

    401 = API 키 인증 필요(서버는 응답 중)이므로 정상 복구로 간주
    (TC11 Restart-Lomo 동일 기준).
    """
    import urllib.error
    import urllib.request
    req = urllib.request.Request(f'http://127.0.0.1:{LOMO_PORT}/v1/models')
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status in (200, 401)
    except urllib.error.HTTPError as e:
        return e.code in (200, 401)
    except OSError:
        return False


def _lomo_listen_pids():
    """포트 8008 LISTEN 상태 PID 집합 (psutil)."""
    import psutil
    pids = set()
    for conn in psutil.net_connections(kind='inet'):
        if (conn.laddr and conn.laddr.port == LOMO_PORT
                and conn.status == psutil.CONN_LISTEN and conn.pid):
            pids.add(conn.pid)
    return pids


def _kill_pids(pids):
    """PID 목록 terminate(5초 grace) → 잔존 kill."""
    import psutil
    procs = []
    for pid in pids:
        try:
            procs.append(psutil.Process(pid))
        except psutil.Error:
            pass
    if not procs:
        return
    _gone, alive = psutil.wait_procs(procs, timeout=5)
    for p in alive:
        try:
            p.terminate()
        except psutil.Error:
            pass
    _gone2, alive2 = psutil.wait_procs(alive, timeout=5)
    for p in alive2:
        try:
            p.kill()
        except psutil.Error:
            pass
    psutil.wait_procs(alive2, timeout=5)


def _wait_gpu_free(max_wait=60):
    """nvidia-smi GPU 메모리 해제 대기(< GPU_FREE_MIB MiB). 초과 시 경고 후 진행."""
    t0 = time.time()
    while time.time() - t0 < max_wait:
        try:
            p = subprocess.run(
                ['nvidia-smi', '--query-gpu=memory.used',
                 '--format=csv,noheader,nounits'],
                capture_output=True, text=True, timeout=10)
            line = (p.stdout or '').strip().splitlines()
            if line:
                mib = int(line[0].strip())
                if mib < GPU_FREE_MIB:
                    log(f'  GPU 메모리 해제 확인: {mib} MiB')
                    return True
        except (OSError, ValueError, subprocess.TimeoutExpired):
            pass
        time.sleep(2)
    log(f'  WARNING: {max_wait}초 후에도 GPU 메모리 {GPU_FREE_MIB} MiB 이상 — 진행')
    return False


def stop_lomo():
    """로모(Basalt) 중지: 리스너 + 자식 트리 + 조상 체인.

    종료 순서: 자식 트리 → 조상(위) → 리스너 마지막 (TC11 오케스트레이터 동일).
    이후 포트 8008 닫힘 + GPU 메모리 해제 대기(각 최대 60초, 경고 후 진행).

    #38: 조상 체인은 배치 자기 자신(os.getpid())에서 반드시 정지하고,
    kill_order에서도 자기 PID를 제거 — 배치 스스로 종료되는 사고 방지.
    """
    listen_pids = _lomo_listen_pids()
    if not listen_pids:
        log('  로모: 포트 8008 LISTEN 프로세스 없음 — 이미 중지 상태')
        return
    # 조상 체인 (허용 프로세스만 추적, 시스템/스케줄러에서 워킹 정지)
    import psutil
    ancestors = set()
    for pid in listen_pids:
        try:
            parent = psutil.Process(pid).parent()
            depth = 0
            while parent and depth < 10:
                if parent.pid == os.getpid():
                    break  # #38: 배치 자기 자신 도달 — 조상 추적 정지
                if parent.name().lower() not in LOMO_ANCESTOR_NAMES:
                    break
                ancestors.add(parent.pid)
                parent = parent.parent()
                depth += 1
        except psutil.Error:
            pass
    # 자식 트리 (GPU 워커 포함)
    descendants = set()
    for pid in listen_pids:
        try:
            for child in psutil.Process(pid).children(recursive=True):
                descendants.add(child.pid)
        except psutil.Error:
            pass
    kill_order = (sorted(descendants)
                  + sorted(ancestors - descendants, reverse=True)
                  + sorted(listen_pids))
    # #38: 자기 PID 방어 (조상 체인 오추적 시에도 배치 자기 자신 보호)
    kill_order = [p for p in kill_order if p != os.getpid()]
    log(f'  로모 중지: 리스너={sorted(listen_pids)} '
        f'조상={sorted(ancestors)} 자식트리={len(descendants)}개')
    _kill_pids(kill_order)
    # 포트 닫힘 대기 (최대 60초)
    t0 = time.time()
    port_closed = False
    while time.time() - t0 < 60:
        if not _lomo_listen_pids():
            port_closed = True
            break
        time.sleep(0.5)
    if port_closed:
        log(f'  포트 8008 닫힘 확인 ({time.time() - t0:.1f}s)')
    else:
        log('  WARNING: 60초 후에도 포트 8008 열려 있음')
    _wait_gpu_free()


def restart_lomo():
    """로모 재기동: start.bat 실행 → /v1/models 200/401 대기 (최대 300초).

    이미 정상이면 재기동 생략. 실패 시 False 반환(경고 로그).
    """
    if lomo_healthy():
        log(f'  로모 이미 정상 ({LOMO_PORT} /v1/models 200/401) — 재기동 생략')
        return True
    if not os.path.isfile(LOMO_START_BAT):
        log(f'  ERROR: start.bat 없음 — 수동 확인 필요: {LOMO_START_BAT}')
        return False
    log(f'  start.bat 실행 (작업폴더: {os.path.dirname(LOMO_START_BAT)})')
    subprocess.Popen(
        ['cmd.exe', '/c', LOMO_START_BAT],
        cwd=os.path.dirname(LOMO_START_BAT),
        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
    t0 = time.time()
    while time.time() - t0 < LOMO_RESTART_TIMEOUT:
        if lomo_healthy():
            log(f'  로모 재기동 확인: /v1/models 200/401 ({time.time() - t0:.1f}s)')
            return True
        time.sleep(3)
    log(f'  WARNING: {LOMO_RESTART_TIMEOUT}초 후에도 로모 200/401 확인 실패 — 수동 확인 필요')
    return False


# ---------------------------------------------------------------------------
# PepperOCR-VL (GPU, llama-server 포트 8090) — Phase 1 면 텍스트 생성
# ---------------------------------------------------------------------------
def _pepper_data_url(img_path):
    """긴 변 2339px 이하 축소 → JPEG q=90 → data URL (TC11 전처리 동일)."""
    import base64
    import io
    from PIL import Image
    with Image.open(img_path) as im:
        im = im.convert('RGB')
        w, h = im.size
        if max(w, h) > PEPPER_MAX_SIDE:
            scale = PEPPER_MAX_SIDE / float(max(w, h))
            im = im.resize(
                (max(1, int(round(w * scale))), max(1, int(round(h * scale)))),
                Image.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, format='JPEG', quality=PEPPER_JPEG_Q)
    return 'data:image/jpeg;base64,' + base64.b64encode(buf.getvalue()).decode('ascii')


def _pepper_call_api(data_url, prompt, temperature):
    """(text, finish_reason) 반환 — TC11 추론 파라미터 동일."""
    import requests
    payload = {
        'model': 'pepperocr',
        'messages': [{
            'role': 'user',
            'content': [
                {'type': 'image_url', 'image_url': {'url': data_url}},
                {'type': 'text', 'text': prompt},
            ],
        }],
        'temperature': temperature,
        'top_p': 1.0,
        'max_tokens': 8192,
        'seed': 42,
        'repetition_penalty': 1.05,
        'no_repeat_ngram_size': 30,
        'chat_template_kwargs': {'enable_thinking': False},
    }
    resp = requests.post(PEPPER_API, json=payload, timeout=PEPPER_PAGE_TIMEOUT)
    resp.raise_for_status()
    choice = resp.json()['choices'][0]
    text = (choice.get('message') or {}).get('content') or ''
    return text, choice.get('finish_reason')


def pepper_ocr_page(img_path, prompt):
    """면 1개 OCR: temp 0 우선. 비었거나 finish_reason=='length'면 temp 0.1로 1회 재시도."""
    data_url = _pepper_data_url(img_path)
    text, finish = _pepper_call_api(data_url, prompt, 0)
    if text.strip() and finish != 'length':
        return text, finish
    text2, finish2 = _pepper_call_api(data_url, prompt, 0.1)
    if len(text2) < len(text):
        return text2, finish2
    return text, finish


def pepper_cache_pending(page_imgs, pepper_dir):
    """이어하기 지원: pg_XXX.txt가 비어 있지 않게 저장된 면은 건너뜀."""
    pending = []
    for pg, _img in page_imgs:
        p = os.path.join(pepper_dir, f'pg_{pg:03d}.txt')
        if os.path.isfile(p) and os.path.getsize(p) > 0:
            continue
        pending.append((pg, _img))
    return pending


def start_pepper_server(log_dir):
    """llama-server(PepperOCR-VL, 포트 8090) 시작 → /health 200 대기 (최대 180초)."""
    import urllib.request
    for p in (LLAMA_SERVER, PEPPER_GGUF, PEPPER_MMPROJ):
        if not os.path.isfile(p):
            raise RuntimeError(f'PepperOCR-VL 파일 없음: {p}')
    os.makedirs(log_dir, exist_ok=True)
    ts = time.strftime('%Y%m%d_%H%M%S')
    err_path = os.path.join(log_dir, f'llama-server_{ts}.err')
    err_f = open(err_path, 'w', encoding='utf-8')
    proc = subprocess.Popen(
        [LLAMA_SERVER, '-m', PEPPER_GGUF, '--mmproj', PEPPER_MMPROJ,
         '-ngl', '99', '-c', '16384', '--host', '127.0.0.1',
         '--port', str(PEPPER_PORT), '--jinja', '--alias', 'pepperocr'],
        stdout=err_f, stderr=subprocess.STDOUT,
        creationflags=subprocess.CREATE_NO_WINDOW)
    log(f'  llama-server PID={proc.pid} (포트 {PEPPER_PORT})')
    t0 = time.time()
    while time.time() - t0 < PEPPER_HEALTH_TIMEOUT:
        if proc.poll() is not None:
            raise RuntimeError(
                f'llama-server 종료됨 (exit={proc.returncode}) — {err_path} 확인')
        try:
            with urllib.request.urlopen(
                    f'http://127.0.0.1:{PEPPER_PORT}/health', timeout=5) as r:
                if r.status == 200:
                    log(f'  /health 200 확인 ({time.time() - t0:.1f}s)')
                    return proc
        except OSError:
            pass
        time.sleep(2)
    raise RuntimeError(f'llama-server /health 200 실패 ({PEPPER_HEALTH_TIMEOUT}초) — {err_path}')


def stop_pepper_server(proc):
    """llama-server 종료 (잔존 시 force)."""
    if proc is None:
        return
    import psutil
    try:
        p = psutil.Process(proc.pid)
        p.terminate()
        _gone, alive = psutil.wait_procs([p], timeout=10)
        for a in alive:
            a.kill()
        psutil.wait_procs(alive, timeout=5)
        log(f'  llama-server PID={proc.pid} 종료')
    except (psutil.Error, OSError):
        try:
            proc.kill()
        except OSError:
            pass


def run_pepper_phase(page_imgs, pepper_dir, log_dir, dry_run=False):
    """Phase 1 (GPU): 로모 중지 → PepperOCR-VL 면 텍스트 → finally 로모 재기동.

    - 로모는 1회 중지/복귀 (전 권 처리 기간 내내 GPU는 PepperOCR-VL 전용).
    - 이어하기: 이미 저장된 면 스킵 → 재실행해도 중복 OCR 없음.
    - dry_run: 로모/GPU 건드리지 않고 대상 면 수만 반환.
    """
    os.makedirs(pepper_dir, exist_ok=True)
    pending = pepper_cache_pending(page_imgs, pepper_dir)
    log(f'Phase 1 (PepperOCR-VL): 전체 {len(page_imgs)}면 '
        f'· 처리 대상 {len(pending)}면 (이어하기 스킵 {len(page_imgs) - len(pending)}면)')
    if dry_run:
        return {'total': len(page_imgs), 'pending': len(pending), 'dry_run': True}
    if not pending:
        log('  처리 대상 없음 — 로모/GPU 생략')
        return {'total': len(page_imgs), 'pending': 0, 'dry_run': False}

    with open(PEPPER_PROMPT_PATH, encoding='utf-8') as f:
        prompt = f.read().strip()

    proc = None
    try:
        stop_lomo()
        proc = start_pepper_server(log_dir)
        done = 0
        for i, (pg, img) in enumerate(pending, 1):
            txt_path = os.path.join(pepper_dir, f'pg_{pg:03d}.txt')
            try:
                text, finish = with_retries(
                    lambda: run_with_timeout(
                        lambda: pepper_ocr_page(img, prompt),
                        PEPPER_PAGE_TIMEOUT, f'Pepper 면 {pg}'),
                    f'Pepper 면 {pg}')
                tmp = txt_path + '.tmp'
                with open(tmp, 'w', encoding='utf-8') as f:
                    f.write(text)
                os.replace(tmp, txt_path)
                done += 1
                log(f'  [{i:03d}/{len(pending)}] 면 {pg}: {len(text)}자 finish={finish}')
            except Exception as e:  # noqa: BLE001 — 면별 에러 격리, 다음 면 계속
                log(f'  [{i:03d}/{len(pending)}] 면 {pg}: ERROR {e}')
        log(f'Phase 1 완료: {done}/{len(pending)}면 OCR')
        return {'total': len(page_imgs), 'pending': len(pending),
                'done': done, 'dry_run': False}
    finally:
        # 로모 재기동은 예외와 무관하게 반드시 실행 (200/401 확인)
        stop_pepper_server(proc)
        restart_lomo()


# ---------------------------------------------------------------------------
# OCRia-nano BBox (CPU, LiteParse) — Phase 2 줄 좌표 + 폭주 가드
# ---------------------------------------------------------------------------
def ocria_extract_bbox(parser, img_path):
    """면 1개 BBox 추출 (LiteParse get_page(1) 1-based 주의)."""
    t0 = time.time()
    result = parser.parse(img_path)
    page = result.get_page(1)
    dt = time.time() - t0
    if page is None:
        return {'seconds': round(dt, 2), 'lines': [], 'width': 0, 'height': 0,
                'error': 'get_page(1) None'}
    lines = [{'text': it.text, 'x': round(it.x, 1), 'y': round(it.y, 1),
              'width': round(it.width, 1), 'height': round(it.height, 1)}
             for it in page.text_items]
    return {'seconds': round(dt, 2), 'lines': lines,
            'width': round(page.width, 1), 'height': round(page.height, 1),
            'error': None}


def token_runaway(t):
    """동일 토큰 비정상 반복 판정 (결정론적, CZUR 미사용 — P01-02-13)."""
    toks = t.split()
    n = len(toks)
    if n < 30:
        return False, None
    c = Counter(toks)
    tok, cnt = c.most_common(1)[0]
    if cnt / n > 0.40:
        return True, f'token_dominance:{tok[:24]}x{cnt}/{n}'
    run = 1
    for i in range(1, n):
        if toks[i] == toks[i - 1]:
            run += 1
            if run > 8:
                return True, f'consec_repeat:{toks[i][:24]}x{run}'
        else:
            run = 1
    return False, None


def run_bbox_phase(page_imgs, white_pgs, pepper_dir, bbox_cache_path, dry_run=False):
    """Phase 2-a (CPU): OCRia-nano BBox 캐시 (이어하기) + 폭주 가드 판정.

    반환: (cache, runaway_pages)
    """
    cache = {}
    if os.path.isfile(bbox_cache_path):
        try:
            with open(bbox_cache_path, encoding='utf-8') as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                cache = loaded
        except (json.JSONDecodeError, OSError) as e:
            log(f'  (경고) BBox 캐시 로드 실패 — 새로 생성: {e}')

    need = []
    for pg, img in page_imgs:
        if pg in white_pgs:
            continue
        cur = cache.get(str(pg))
        if (not cur) or (not cur.get('lines')) or cur.get('error'):
            need.append((pg, img))
    log(f'Phase 2 BBox: 전체 {len(page_imgs)}면 · 순백 {len(white_pgs)}면 '
        f'· OCRia 대상 {len(need)}면 (캐시 재사용 {len(page_imgs) - len(white_pgs) - len(need)}면)')
    if dry_run:
        return cache, []

    if need:
        from liteparse import LiteParse
        parser = LiteParse(ocr_backend='ocria-nano', output_format='markdown',
                           quiet=True)
        try:
            for i, (pg, img) in enumerate(need, 1):
                try:
                    cache[str(pg)] = with_retries(
                        lambda: run_with_timeout(
                            lambda: ocria_extract_bbox(parser, img),
                            PAGE_TIMEOUT * 5, f'OCRia 면 {pg}'),
                        f'OCRia 면 {pg}')
                except Exception as e:  # noqa: BLE001
                    cache[str(pg)] = {'seconds': 0, 'lines': [], 'width': 0,
                                      'height': 0, 'error': str(e)}
                    log(f'  [{i:03d}/{len(need)}] 면 {pg}: ERROR {e}')
                    continue
                if i % 20 == 0 or i == len(need):
                    _save_json_atomic(bbox_cache_path, cache)
                    log(f'  BBox 캐시 저장 {i}/{len(need)}')
        finally:
            try:
                parser.close()
            except Exception:  # noqa: BLE001
                pass
        _save_json_atomic(bbox_cache_path, cache)

    # 폭주 가드 (토큰 기반 — CZUR 텍스트 미사용)
    runaway = []
    for pg, _img in page_imgs:
        if pg in white_pgs:
            continue
        ptxt = load_pepper_text(pepper_dir, pg)
        pn = normalize_line(ptxt) if ptxt else ''
        tr, _why = token_runaway(pn)
        if tr:
            runaway.append(pg)
    if runaway:
        log(f'  폭주 폴백 면: {len(runaway)}면 {runaway}')
    return cache, runaway


def _save_json_atomic(path, obj):
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(obj, f, ensure_ascii=False)
    os.replace(tmp, path)


# ---------------------------------------------------------------------------
# --run 잡 러너 (P01-02-13)
# ---------------------------------------------------------------------------
def book_name(kind, path):
    """잡 → 책 이름 (res_ocr\\{yymmdd}\\<book> 폴더명)."""
    if kind == 'image_zip':
        return os.path.splitext(os.path.basename(path))[0]
    if kind == 'pdf':
        return os.path.splitext(os.path.basename(path))[0]
    return os.path.basename(os.path.normpath(path))


def list_dir_images(dir_path):
    """폴더 잡: 1단계 이미지 파일 정렬 나열 (하위폴더 재귀는 zip 전용)."""
    files = sorted(f for f in os.listdir(dir_path)
                   if f.lower().endswith(IMG_EXTS))
    return [(i + 1, os.path.join(dir_path, f)) for i, f in enumerate(files)]


def prepare_job_images(kind, path, extract_dir):
    """잡 → 면 이미지 목록 [(면번호, 경로), ...].

    image_dir: 원본 폴더 직접 열람 (읽기 전용, 복사 없음).
    image_zip: 임시 폴더에 재귀 해제 (하위폴더 포함, 처리 후 rmtree).
    pdf:       면별 PNG 렌더 (임시 폴더, 처리 후 rmtree).
    """
    if kind == 'image_dir':
        return list_dir_images(path), None
    if kind == 'image_zip':
        return extract_zip_pages(path, extract_dir), extract_dir
    return extract_pdf_pages(path, extract_dir), extract_dir


def move_original(kind, path, yymmdd, success):
    """원본(.zip/.pdf/폴더)만 이동: 성공 → req_done\\{yymmdd}\\, 실패 → req_fail\\{yymmdd}\\."""
    dest_parent = os.path.join(REQ_DONE if success else REQ_FAIL, yymmdd)
    os.makedirs(dest_parent, exist_ok=True)
    dest = os.path.join(dest_parent, os.path.basename(os.path.normpath(path)))
    if os.path.exists(dest):
        raise RuntimeError(f'이동 대상 이미 존재: {dest}')
    shutil.move(path, dest)
    log(f'  원본 이동: {path} → {dest}')
    return dest


def _run_cover_stage_safe(page_imgs, pepper_dir, book, cover_mode, mode):
    """P03-03 표지·끝지 단계 — 실패해도 조립을 막지 않는다(옵션 기능)."""
    if cover_mode == 'off':
        return None
    t0 = time.time()
    try:
        summary = run_cover_stage(page_imgs, load_pepper_texts(pepper_dir),
                                  book, cover_mode, mode)
    except Exception as e:  # noqa: BLE001 — 옵션 기능 실패는 격리
        summary = {'mode': cover_mode, 'policy': None, 'applied': False,
                   'error': str(e)}
    log(f'  표지·끝지({cover_mode}): policy={summary.get("policy")} '
        f'applied={summary.get("applied")} '
        f'skipped={summary.get("skipped_reason")} ({time.time() - t0:.1f}초)')
    return summary


def _run_toc_stage_safe(out_pdf, pepper_dir, bbox_cache, auto_toc):
    """P03-03 자동 목차 단계 — 조립된 PDF 에 outline 주입(임시→replace)."""
    if auto_toc == 'off':
        return None
    t0 = time.time()
    summary = {'source': 'none', 'entries': 0, 'injected': False}
    try:
        toc_res = build_auto_toc(page_texts=load_pepper_texts(pepper_dir),
                                 bbox_cache=bbox_cache, pepper_dir=pepper_dir)
        summary = {k: toc_res.get(k) for k in
                   ('source', 'toc_pages', 'offset', 'support', 'recall',
                    'stats', 'warnings')}
        entries = toc_res.get('entries') or []
        summary['entries'] = len(entries)
        summary['injected'] = False
        if entries:
            tmp_pdf = out_pdf + '.toc.tmp'
            inject_pdf_toc(out_pdf, entries, tmp_pdf)
            os.replace(tmp_pdf, out_pdf)
            summary['injected'] = True
    except Exception as e:  # noqa: BLE001 — 목차 실패는 조립을 막지 않는다
        summary['error'] = str(e)
    log(f'  자동 목차({auto_toc}): source={summary.get("source")} '
        f'entries={summary.get("entries")} offset={summary.get("offset")} '
        f'recall={summary.get("recall")} injected={summary.get("injected")} '
        f'({time.time() - t0:.1f}초)')
    return summary


def process_job(kind, path, yymmdd, dry_run=False,
                enhance_mode='off', trim_mode='off', mode='service',
                normalize_size='off', v3_color=True,
                auto_toc='off', cover_mode='off'):
    """단일 잡 처리: 면 추출 → Phase 1(GPU) → Phase 2(CPU) → 검증 → 이동.

    안전장치: ALL PASS 시에만 req_done 이동 / 실패 시 req_fail 이동(원본 보존).
    임시 해제 폴더(_pages)는 성공·실패 무관 rmtree (finally).

    P01-02-16 후처리 옵션 (기본 off — 기존 동작 보존):
      enhance_mode: 흰종이 보정 off|auto|strong.
      trim_mode   : 그림자 마스킹 off|auto.
      mode        : service|analysis (analysis는 후처리 통계 수집).
    P01-02-17 v2: normalize_size — 크기 표준화 off|max (기본 off).
    재생성 경로: out_pdf 기존 존재 시 _old-YYMMDD.NO 백업 후 덮어쓰기.
    반환: 결과 dict.
    """
    if auto_toc not in AUTO_TOC_MODES:
        raise ValueError(f'auto_toc 오류: {auto_toc!r} (허용: {AUTO_TOC_MODES})')
    if cover_mode not in COVER_MODES:
        raise ValueError(f'cover_mode 오류: {cover_mode!r} (허용: {COVER_MODES})')
    book = book_name(kind, path)
    work_root = os.path.join(RES_OCR, yymmdd, book)
    pepper_dir = os.path.join(work_root, '_pepper_cache')
    bbox_cache_path = os.path.join(work_root, '_bbox_cache.json')
    extract_dir = os.path.join(work_root, '_pages')
    log_dir = os.path.join(work_root, '_logs')
    out_pdf = os.path.join(work_root, f'{book}_byImg.pdf')
    doc_id = f'DOC-{book}-{yymmdd}'
    build_ver = 'run-v1-p010213'

    log(f'=== 잡 시작 [{kind}] {book} ===')
    if dry_run:
        if kind == 'image_zip':
            with zipfile.ZipFile(path) as zf:
                n_img = sum(1 for n in zf.namelist()
                            if n.lower().endswith(IMG_EXTS))
            log(f'  [dry-run] zip 내부 이미지 {n_img}개 (재귀 추출 대상)')
        elif kind == 'pdf':
            import pypdfium2 as pdfium
            pdf = pdfium.PdfDocument(path)
            n = len(pdf)
            pdf.close()
            log(f'  [dry-run] PDF 면 렌더 대상 {n}면')
        else:
            log(f'  [dry-run] 폴더 이미지 {len(list_dir_images(path))}개')
        log(f'  [dry-run] 산출: {work_root}')
        log(f'  [dry-run] 이동 예정: req_done\\{yymmdd}\\ (ALL PASS 시) '
            f'/ req_fail\\{yymmdd}\\ (실패 시)')
        return {'book': book, 'kind': kind, 'dry_run': True, 'all_pass': None}

    os.makedirs(work_root, exist_ok=True)
    page_imgs = None
    try:
        # 0) 면 이미지 추출 (zip 하위폴더 재귀 / PDF 렌더)
        page_imgs, _used_extract = prepare_job_images(kind, path, extract_dir)
        if not page_imgs:
            raise RuntimeError(f'면 이미지 없음: {path}')
        log(f'면 추출 완료: {len(page_imgs)}면')

        # 1) 순백 감지 (빌드 전 — 환각 가드)
        white_pgs = [pg for pg, img in page_imgs if is_white(white_stats(img))]
        log(f'순백 면: {len(white_pgs)}면 {white_pgs}')

        # 2) Phase 1 (GPU): PepperOCR-VL 면 텍스트 (로모 1회 중지/복귀)
        run_pepper_phase(page_imgs, pepper_dir, log_dir, dry_run=False)

        # 3) Phase 2-a (CPU): OCRia-nano BBox + 폭주 가드
        cache, runaway = run_bbox_phase(page_imgs, white_pgs, pepper_dir,
                                        bbox_cache_path)

        # P03-03: 표지·끝지 교체(옵션, 기본 off) — 임시 면 이미지에만 교체
        cover_summary = _run_cover_stage_safe(page_imgs, pepper_dir, book,
                                              cover_mode, mode)

        # 4) Phase 2-b (CPU): PDF 조립 (v2 역매핑 + 신규 정규화)
        # P01-02-16: 재생성 경로 — 기존 out_pdf가 있으면 _old-YYMMDD.NO 백업
        if os.path.isfile(out_pdf):
            backup = backup_with_old_version(out_pdf)
            log(f'  기존 PDF 백업: {backup}')
        min_bytes = max(MIN_PDF_BYTES,
                        RUN_MIN_BYTES_PER_PAGE * len(page_imgs))
        post_stats = {} if mode == 'analysis' else None
        stats = with_retries(
            lambda: run_with_timeout(
                lambda: build_pdf(page_imgs, out_pdf, cache, pepper_dir,
                                  doc_id, build_ver, runaway_pages=set(runaway),
                                  enhance_mode=enhance_mode,
                                  trim_mode=trim_mode,
                                  post_stats=post_stats,
                                  normalize_size=normalize_size,
                                  v3_color=v3_color),
                JOB_TIMEOUT, 'PDF 조립'),
            'PDF 조립')
        log(f'조립 통계: {stats}')

        # P03-03: 자동 목차(옵션, 기본 off) — outline 주입 후 검증
        toc_summary = _run_toc_stage_safe(out_pdf, pepper_dir, cache, auto_toc)

        # 5) 검증 (안전장치 ①: ALL PASS 판정)
        checks, all_pass = verify_pdf(out_pdf, page_imgs, white_pgs,
                                      doc_id, build_ver, min_bytes)
        log(f'검증: all_pass={all_pass} pages={checks["pdf_pages"]} '
            f'size={checks["pdf_size_bytes"]:,} white_zero={checks["white_zero_chars"]}')

        # 6) 이동 (ALL PASS 시에만 req_done — 안전장치 ①)
        dest = move_original(kind, path, yymmdd, success=all_pass)
        _save_json_atomic(os.path.join(work_root, 'verify.json'),
                          {'book': book, 'kind': kind, 'doc_id': doc_id,
                           'pages': len(page_imgs), 'checks': checks,
                           'all_pass': all_pass, 'moved_to': dest,
                           'stats': stats, 'auto_toc': toc_summary,
                           'cover': cover_summary,
                           'white_pgs': white_pgs, 'runaway_pgs': runaway})
        return {'book': book, 'kind': kind, 'all_pass': all_pass,
                'checks': checks, 'moved_to': dest, 'pages': len(page_imgs)}
    finally:
        # 임시 해제 폴더는 성공·실패 무관 반드시 삭제
        if os.path.isdir(extract_dir):
            shutil.rmtree(extract_dir, ignore_errors=True)
            log(f'  임시 해제 폴더 삭제: {extract_dir}')


# ---------------------------------------------------------------------------
# P01-02-16: --rebuild — 기존 책 폴더 CPU 전용 재조립 (OCR 재실행 없음)
# ---------------------------------------------------------------------------
def _percentile(values, q):
    """간단 백분위 (정렬 인덱스, 결정론적). values: list[float]."""
    if not values:
        return 0.0
    s = sorted(values)
    idx = min(len(s) - 1, max(0, int(round(q * (len(s) - 1)))))
    return s[idx]


def _brightness_summary(enhance_metrics):
    """enhance_metrics → 적용 면 before/after 밝기 지표 중앙값 요약 (P01-02-17 v2).

    반환: {'pages', 'before': {p50,p90,p95,p99,bg_med}, 'after': {...}}
    적용 면이 없으면 None.
    """
    keys = ('p50', 'p90', 'p95', 'p99', 'bg_med')
    before_vals = {k: [] for k in keys}
    after_vals = {k: [] for k in keys}
    for info in (enhance_metrics or {}).values():
        m = (info or {}).get('metrics') or {}
        b = m.get('before')
        a = m.get('after')
        if not b or not a:
            continue
        for k in keys:
            if k in b:
                before_vals[k].append(float(b[k]))
            if k in a:
                after_vals[k].append(float(a[k]))
    if not before_vals['p50']:
        return None
    return {
        'pages': len(before_vals['p50']),
        'before': {k: round(_percentile(v, 0.50), 1)
                   for k, v in before_vals.items()},
        'after': {k: round(_percentile(v, 0.50), 1)
                  for k, v in after_vals.items()},
    }


# P01-02-18: v3 3중 게이트 임계값 (보고서 기록용 — 실제 값은 image_postprocess)
GATE_THRESHOLDS = (
    ('① skip_uniform',
     'bg_med >= 240 그리고 illum_spread <= 8, 또는 bright_ratio >= 0.60 그리고 illum_spread <= 12'),
    ('② skip_dark_or_photo',
     'dark_ratio(lum<120) >= 0.25 또는 dark60(lum<60) >= 0.10 또는 bg_med < 160'),
    ('③ skip_color',
     'vivid_ratio(chroma>=60) >= 0.05 — 색조 낀 본문은 통과(v3_clean)'),
    ('④ v3_clean',
     '위 스킵 아님 — 책상 마스킹 · 중립 그레이 · 조명 평탄화+Otsu 스트레치 · 약한 샤프닝'
     ' · P03-01 v3_color(기본 ON): 상단 내용 보호 마스크 + 채도 14~32 컬러 전경만'
     ' 원본 RGB 복원 — --v3-gray는 순수 흑백 레거시'),
)


def _gate_pages_summary(enhance_metrics):
    """enhance_metrics → 면별 판정 사유와 전/후 지표 (P01-02-18).

    반환: {'counts': {reason: n}, 'pages': {pg: {'reason', 'bg_med_before',
    'bg_med_after', 'ink_p1_before', 'ink_p1_after', 'crop_px'}}}
    """
    pages = {}
    counts = {}
    for pg, info in (enhance_metrics or {}).items():
        info = info or {}
        action = info.get('action')
        if not action:
            continue
        m = info.get('metrics') or {}
        counts[action] = counts.get(action, 0) + 1
        crop = m.get('crop_px') or {}
        pages[str(pg)] = {
            'reason': action,
            'bg_med_before': m.get('bg_med_before', m.get('bg_med')),
            'bg_med_after': m.get('bg_med_after', m.get('bg_med')),
            'ink_p1_before': m.get('ink_p1_before'),
            'ink_p1_after': m.get('ink_p1_after'),
            'crop_px': {k: int(crop.get(k, 0))
                        for k in ('top', 'bottom', 'left', 'right')},
        }
    return {'counts': counts, 'pages': pages}


def _write_analysis_report(book_dir, report):
    """_analysis_report.md + _analysis_report.json 생성 (도서 폴더 안)."""
    md_path = os.path.join(book_dir, '_analysis_report.md')
    json_path = os.path.join(book_dir, '_analysis_report.json')
    _save_json_atomic(json_path, report)

    t = report.get('timing', {})
    sz = report.get('size', {})
    enh = report.get('enhance', {})
    trim = report.get('trim', {})
    skew = report.get('skew', {})
    lines = []
    lines.append(f"# {report.get('book', '?')} 후처리 분석 보고서")
    lines.append('')
    lines.append(f"> 생성: {report.get('generated', '?')} · "
                 f"모드: {report.get('mode', '?')} · "
                 f"빌드: {report.get('build_ver', '?')}")
    lines.append('')
    lines.append('## 1. 소요 시간 (실측)')
    lines.append('')
    lines.append('| 단계 | 합계(초) | 초/면 |')
    lines.append('| --- | --- | --- |')
    for stage in ('extract', 'build', 'skew', 'verify', 'total'):
        tot = t.get(stage, 0.0)
        per = t.get(f'{stage}_per_page', 0.0)
        lines.append(f'| {stage} | {tot:.1f} | {per:.3f} |')
    lines.append('')
    lines.append('## 2. 용량 전/후')
    lines.append('')
    lines.append(f"- 조립 전: {sz.get('before_mb', 0):.2f} MB "
                 f"({sz.get('before_bytes', 0):,} bytes)")
    lines.append(f"- 조립 후: {sz.get('after_mb', 0):.2f} MB "
                 f"({sz.get('after_bytes', 0):,} bytes)")
    lines.append(f"- 백업: `{os.path.basename(sz.get('backup', '') or '-')}`")
    lines.append('')
    lines.append('## 3. 자동 게이트·v3 클린 스캔 (enhance_paper auto)')
    lines.append('')
    lines.append(f"- 적용·v3_clean: {enh.get('v3_clean', 0)}면")
    lines.append(f"- 스킵·균일 스캔(skip_uniform): {enh.get('skip_uniform', 0)}면")
    lines.append(f"- 스킵·어두운/사진(skip_dark_or_photo): {enh.get('skip_dark_or_photo', 0)}면")
    lines.append(f"- 스킵·진한 컬러(skip_color): {enh.get('skip_color', 0)}면")
    if enh.get('applied', 0):
        lines.append(f"- 강보정·레거시 strong(applied): {enh.get('applied', 0)}면")
    lines.append('')
    lines.append('### 게이트 임계값 (원본 휘도/채도 기준 · 판정 순서 고정)')
    lines.append('')
    lines.append('| 순서·판정 | 조건 |')
    lines.append('| --- | --- |')
    for name, cond in GATE_THRESHOLDS:
        lines.append(f'| {name} | {cond} |')
    lines.append('')
    br = report.get('brightness')
    if br:
        lines.append(f"### 밝기 전/후 (적용 {br.get('pages', 0)}면 중앙값)")
        lines.append('')
        lines.append('| 지표 | 전(before) | 후(after) |')
        lines.append('| --- | --- | --- |')
        for k in ('p50', 'p90', 'p95', 'p99', 'bg_med'):
            lines.append(f"| {k} | {br.get('before', {}).get(k, 0)} "
                         f"| {br.get('after', {}).get(k, 0)} |")
        lines.append('')
    gate = report.get('gate') or {}
    gpages = gate.get('pages') or {}
    if gpages:
        lines.append('### 면별 게이트 상세 (전/후 bg_med·ink_p1·crop_px)')
        lines.append('')
        lines.append('| 면 | 판정 | bg_med 전 | bg_med 후 | ink_p1 전 | ink_p1 후 '
                     '| crop 상/하/좌/우 |')
        lines.append('| --- | --- | --- | --- | --- | --- | --- |')
        for pg in sorted(gpages, key=lambda x: int(x)):
            r = gpages[pg]
            c = r.get('crop_px') or {}
            crop = (f"{c.get('top', 0)}/{c.get('bottom', 0)}"
                    f"/{c.get('left', 0)}/{c.get('right', 0)}")
            lines.append(f"| {pg} | {r.get('reason', '')} "
                         f"| {r.get('bg_med_before', '-')} "
                         f"| {r.get('bg_med_after', '-')} "
                         f"| {r.get('ink_p1_before', '-')} "
                         f"| {r.get('ink_p1_after', '-')} | {crop} |")
        lines.append('')
    lines.append('## 4. 테두리 마스킹 (그림자·책상 여백 px)')
    lines.append('')
    lines.append('> auto에서는 v3_clean ① 책상/여백 마스킹(120px 상한 해제·BBox+20px 보호), '
                 'strong·trim 단독은 mask_border_shadow.')
    lines.append('')
    lines.append('| 면 | 평균(px) | 최대(px) |')
    lines.append('| --- | --- | --- |')
    for side in ('top', 'bottom', 'left', 'right'):
        lines.append(f"| {side} | {trim.get(f'{side}_avg', 0):.1f} "
                     f"| {trim.get(f'{side}_max', 0)} |")
    lines.append('')
    sn = report.get('size_normalize', {'mode': 'off'})
    lines.append('## 5. 크기 표준화 (normalize_size)')
    lines.append('')
    if sn.get('mode') == 'off':
        lines.append('- 모드: off (면별 원본 크기 유지)')
    else:
        lines.append(f"- 모드: {sn.get('mode')} · 기준 캔버스: "
                     f"({sn.get('canvas_w', 0)}, {sn.get('canvas_h', 0)}) "
                     f"· 결정 면: {sn.get('canvas_page', '-')}")
        lines.append(f"- 확대(scale>1): {sn.get('upscaled', 0)}면 · "
                     f"동일(scale≈1): {sn.get('same', 0)}면 · "
                     f"축소(scale<1): {sn.get('downscaled', 0)}면")
        lines.append(f"- 스케일 min/max/mean: {sn.get('scale_min', '-')} / "
                     f"{sn.get('scale_max', '-')} / {sn.get('scale_mean', '-')}")
    lines.append('')
    lines.append('## 6. 기울기 각도 (skew_deg, 측정 전용)')
    lines.append('')
    lines.append(f"- 중앙값: {skew.get('median', 0):.2f}도")
    lines.append(f"- 95%: {skew.get('p95', 0):.2f}도")
    lines.append(f"- 최대(절대값): {skew.get('max_abs', 0):.2f}도")
    lines.append('')
    lines.append('## 7. 예외 면 목록')
    lines.append('')
    lines.append(f"- no_bbox_fallback: {report.get('no_bbox_fallback', [])}")
    lines.append(f"- 순백(white): {report.get('white_pgs', [])}")
    lines.append(f"- 폭주(runaway): {report.get('runaway_pgs', [])}")
    lines.append('')
    lines.append('## 8. 검증')
    lines.append('')
    lines.append(f"- all_pass: {report.get('all_pass')}")
    lines.append(f"- 페이지 수: {report.get('pages')}")
    lines.append('')
    with open(md_path, 'w', encoding='utf-8') as f:
        f.write('\n'.join(lines))
    log(f'분석 보고서 저장: {md_path}')
    log(f'분석 보고서 JSON: {json_path}')
    return md_path, json_path


def rebuild_book(book_dir, enhance_mode='off', trim_mode='off',
                 mode='service', normalize_size='off', v3_color=True,
                 auto_toc='off', cover_mode='off'):
    """기존 책 폴더 CPU 전용 재조립 (P01-02-16 프로토타입 · P01-02-17 v2).

    전제: book_dir 안에 _pepper_cache/ + _bbox_cache.json + verify.json +
    {book}_byImg.pdf 존재. OCR(GPU) 재실행 없음 — 캐시만 재사용.

    순서:
      0) verify.json → 원본 zip 경로(moved_to) 확인 (zip 무변경, 읽기 전용)
      1) zip → 면 이미지 임시 추출 (_pages, 처리 후 rmtree)
      2) 기존 _byImg.pdf → _old-YYMMDD.NO 백업 (backup_with_old_version)
      3) build_pdf(enhance/trim/normalize 옵션) → 정식명 _byImg.pdf 재저장
      4) verify_pdf 검증
      5) mode=analysis면 _analysis_report.md/.json 생성
    반환: 결과 dict.
    """
    if enhance_mode not in ENHANCE_MODES:
        raise ValueError(f'enhance_mode 오류: {enhance_mode!r}')
    if trim_mode not in TRIM_MODES:
        raise ValueError(f'trim_mode 오류: {trim_mode!r}')
    if normalize_size not in NORMALIZE_SIZE_MODES:
        raise ValueError(f'normalize_size 오류: {normalize_size!r}')
    if mode not in ('service', 'analysis'):
        raise ValueError(f'mode 오류: {mode!r}')
    if auto_toc not in AUTO_TOC_MODES:
        raise ValueError(f'auto_toc 오류: {auto_toc!r} (허용: {AUTO_TOC_MODES})')
    if cover_mode not in COVER_MODES:
        raise ValueError(f'cover_mode 오류: {cover_mode!r} (허용: {COVER_MODES})')

    book = os.path.basename(os.path.normpath(book_dir))
    verify_path = os.path.join(book_dir, 'verify.json')
    if not os.path.isfile(verify_path):
        raise RuntimeError(f'verify.json 없음 — 재조립 불가: {verify_path}')
    with open(verify_path, encoding='utf-8') as f:
        vjson = json.load(f)
    zip_path = vjson.get('moved_to')
    if not zip_path or not os.path.isfile(zip_path):
        raise RuntimeError(f'원본 zip 경로 확인 불가(moved_to): {zip_path}')
    log(f'=== 재조립 시작 {book} (enhance={enhance_mode} trim={trim_mode} '
        f'normalize={normalize_size} mode={mode}) ===')
    log(f'  원본 zip(읽기 전용): {zip_path}')

    pepper_dir = os.path.join(book_dir, '_pepper_cache')
    bbox_cache_path = os.path.join(book_dir, '_bbox_cache.json')
    extract_dir = os.path.join(book_dir, '_pages')
    out_pdf = os.path.join(book_dir, f'{book}_byImg.pdf')
    doc_id = vjson.get('doc_id', f'DOC-{book}-rebuild')
    build_ver = 'rebuild-v3-p010218'

    t_total0 = time.time()
    page_imgs = None
    try:
        # 0) BBox 캐시 로드 (읽기 전용)
        with open(bbox_cache_path, encoding='utf-8') as f:
            cache = json.load(f)
        log(f'  BBox 캐시 로드: {len(cache)}면')

        # 1) zip → 면 이미지 임시 추출 (zip 무변경)
        t0 = time.time()
        page_imgs, _used = prepare_job_images('image_zip', zip_path, extract_dir)
        t_extract = time.time() - t0
        if not page_imgs:
            raise RuntimeError(f'면 이미지 없음: {zip_path}')
        n_pages = len(page_imgs)
        log(f'  면 추출 완료: {n_pages}면 ({t_extract:.1f}초)')

        # 순백/폭주 면 (기존 검증 로직 재사용)
        white_pgs = [pg for pg, img in page_imgs if is_white(white_stats(img))]
        runaway = []
        for pg, _img in page_imgs:
            if pg in white_pgs:
                continue
            ptxt = load_pepper_text(pepper_dir, pg)
            pn = normalize_line(ptxt) if ptxt else ''
            tr, _why = token_runaway(pn)
            if tr:
                runaway.append(pg)

        # P03-03: 표지·끝지 교체(옵션, 기본 off) — 임시 면 이미지에만 교체
        cover_summary = _run_cover_stage_safe(page_imgs, pepper_dir, book,
                                              cover_mode, mode)

        # 2) 기존 PDF 백업 (_old-YYMMDD.NO)
        size_before = os.path.getsize(out_pdf) if os.path.isfile(out_pdf) else 0
        backup = backup_with_old_version(out_pdf)
        if backup:
            log(f'  기존 PDF 백업: {os.path.basename(backup)}')

        # 3) PDF 재조립 (후처리 옵션)
        post_stats = {} if mode == 'analysis' else None
        t0 = time.time()
        stats = build_pdf(page_imgs, out_pdf, cache, pepper_dir, doc_id,
                          build_ver, runaway_pages=set(runaway),
                          enhance_mode=enhance_mode, trim_mode=trim_mode,
                          post_stats=post_stats,
                          normalize_size=normalize_size,
                          v3_color=v3_color)
        t_build = time.time() - t0
        log(f'  재조립 완료: {t_build:.1f}초 ({t_build / n_pages:.3f}초/면)')

        # P03-03: 자동 목차(옵션, 기본 off) — outline 주입 후 검증
        toc_summary = _run_toc_stage_safe(out_pdf, pepper_dir, cache, auto_toc)

        # 4) 검증
        min_bytes = max(MIN_PDF_BYTES, RUN_MIN_BYTES_PER_PAGE * n_pages)
        t0 = time.time()
        checks, all_pass = verify_pdf(out_pdf, page_imgs, white_pgs, doc_id,
                                      build_ver, min_bytes)
        t_verify = time.time() - t0
        size_after = os.path.getsize(out_pdf)
        log(f'  검증: all_pass={all_pass} pages={checks["pdf_pages"]} '
            f'size={size_after:,} ({t_verify:.1f}초)')

        # 5) 분석 보고서 (mode=analysis)
        report = None
        if mode == 'analysis':
            t0 = time.time()
            skew_vals = []
            for pg, img in page_imgs:
                try:
                    from PIL import Image as _PILImage
                    with _PILImage.open(img) as im:
                        skew_vals.append(estimate_skew_deg(im))
                except Exception:  # noqa: BLE001 — 면별 측정 실패는 0으로 격리
                    skew_vals.append(0.0)
            t_skew = time.time() - t0
            log(f'  기울기 측정: {t_skew:.1f}초 ({t_skew / n_pages:.3f}초/면)')

            shadow_sides = (post_stats or {}).get('shadow_sides', {})
            trim_summary = {}
            for side in ('top', 'bottom', 'left', 'right'):
                vals = shadow_sides.get(side, [])
                trim_summary[f'{side}_avg'] = (sum(vals) / len(vals)) if vals else 0.0
                trim_summary[f'{side}_max'] = max(vals) if vals else 0
            enh_counts = (post_stats or {}).get('enhance', {})
            if mode == 'analysis' and post_stats is not None:
                post_stats['gate'] = _gate_pages_summary(
                    post_stats.get('enhance_metrics'))
            t_total = time.time() - t_total0
            report = {
                'book': book, 'mode': mode, 'build_ver': build_ver,
                'generated': time.strftime('%Y-%m-%d %H:%M:%S'),
                'pages': n_pages, 'all_pass': all_pass,
                'timing': {
                    'extract': round(t_extract, 1),
                    'extract_per_page': round(t_extract / n_pages, 3),
                    'build': round(t_build, 1),
                    'build_per_page': round(t_build / n_pages, 3),
                    'skew': round(t_skew, 1),
                    'skew_per_page': round(t_skew / n_pages, 3),
                    'verify': round(t_verify, 1),
                    'verify_per_page': round(t_verify / n_pages, 3),
                    'total': round(t_total, 1),
                    'total_per_page': round(t_total / n_pages, 3),
                },
                'size': {
                    'before_bytes': size_before,
                    'before_mb': round(size_before / 1048576, 2),
                    'after_bytes': size_after,
                    'after_mb': round(size_after / 1048576, 2),
                    'backup': backup,
                },
                'enhance': {
                    'v3_clean': enh_counts.get('v3_clean', 0),
                    'applied': enh_counts.get('applied', 0),
                    'skip_uniform': enh_counts.get('skip_uniform', 0),
                    'skip_dark_or_photo': enh_counts.get('skip_dark_or_photo', 0),
                    'skip_color': enh_counts.get('skip_color', 0),
                },
                'gate': {**(post_stats or {}).get('gate', {}),
                         'thresholds': [f'{n}: {c}'
                                        for n, c in GATE_THRESHOLDS]},
                'brightness': _brightness_summary(
                    (post_stats or {}).get('enhance_metrics')),
                'trim': trim_summary,
                'size_normalize': (post_stats or {}).get(
                    'size_normalize', {'mode': normalize_size}),
                'skew': {
                    'median': round(_percentile(skew_vals, 0.50), 2),
                    'p95': round(_percentile(skew_vals, 0.95), 2),
                    'max_abs': round(max((abs(v) for v in skew_vals),
                                         default=0.0), 2),
                },
                'no_bbox_fallback': [pg for pg in
                                     (post_stats or {}).get('fallback_pgs', [])],
                'auto_toc': toc_summary,
                'cover': cover_summary,
                'white_pgs': white_pgs,
                'runaway_pgs': runaway,
                'stats': stats,
                'checks': checks,
            }
            # no_bbox_fallback 면 목록은 캐시 이상 면을 재계산해 기록
            fb_pgs = []
            for pg, img in page_imgs:
                if pg in white_pgs:
                    continue
                ext = cache.get(str(pg))
                if not ext or not ext.get('lines') or ext.get('error'):
                    fb_pgs.append(pg)
            report['no_bbox_fallback'] = fb_pgs
            _write_analysis_report(book_dir, report)

        return {'book': book, 'all_pass': all_pass, 'pages': n_pages,
                'size_before': size_before, 'size_after': size_after,
                'backup': backup, 'report': report, 'checks': checks,
                'auto_toc': toc_summary, 'cover': cover_summary}
    finally:
        # 임시 추출 폴더는 성공·실패 무관 반드시 삭제 (zip 무변경)
        if os.path.isdir(extract_dir):
            shutil.rmtree(extract_dir, ignore_errors=True)
            log(f'  임시 추출 폴더 삭제: {extract_dir}')


def run_batch(limit=None, dry_run=False, enhance_mode='off', trim_mode='off',
              mode='service', normalize_size='off', v3_color=True,
              auto_toc='off', cover_mode='off'):
    """--run 엔트리: discover_jobs → 잡별 process_job → 요약.

    P01-02-16 후처리 옵션은 잡별 process_job으로 전달 (기본 off — 기존 동작).
    P01-02-17 v2: normalize_size도 동일하게 전달 (기본 off).
    exit code: 전 잡 ALL PASS → 0 / 실패·예외 잡 1개 이상 → 2.
    """
    yymmdd = time.strftime('%y%m%d')
    jobs = discover_jobs()
    if limit is not None:
        jobs = jobs[:limit]
    log(f'--run{" (dry-run)" if dry_run else ""}: 발견된 작업 {len(jobs)}건 '
        f'(limit={limit})')
    if not jobs:
        log('처리할 작업 없음 — 종료')
        return 0
    results = []
    n_fail = 0
    for i, (kind, path) in enumerate(jobs, 1):
        log(f'--- 잡 {i}/{len(jobs)} ---')
        try:
            res = process_job(kind, path, yymmdd, dry_run=dry_run,
                              enhance_mode=enhance_mode, trim_mode=trim_mode,
                              mode=mode, normalize_size=normalize_size,
                              v3_color=v3_color, auto_toc=auto_toc,
                              cover_mode=cover_mode)
            results.append(res)
            if not dry_run and not res.get('all_pass'):
                n_fail += 1
        except Exception as e:  # noqa: BLE001 — 잡별 에러 격리, 다음 잡 계속
            n_fail += 1
            log(f'  잡 실패: {kind} {path}: {e}')
            results.append({'book': book_name(kind, path), 'kind': kind,
                            'all_pass': False, 'error': str(e)})
            # 실패 시에도 원본을 req_fail로 보존 이동 (예외 후 잔재 방지)
            if not dry_run and os.path.exists(path):
                try:
                    move_original(kind, path, yymmdd, success=False)
                except Exception as e2:  # noqa: BLE001
                    log(f'  req_fail 이동도 실패(원본 잔존): {e2}')
    log('=== 요약 ===')
    for r in results:
        log(f'  [{r.get("kind")}] {r.get("book")}: '
            f'all_pass={r.get("all_pass")}'
            + (f' error={r.get("error")}' if r.get('error') else ''))
    if dry_run:
        log(f'dry-run 완료: {len(jobs)}건 (로모/GPU/원본 이동 없음)')
        return 0
    log(f'완료: ALL PASS {len(jobs) - n_fail}건 / 실패 {n_fail}건')
    return 0 if n_fail == 0 else 2


# ---------------------------------------------------------------------------
# 스모크 테스트 (옵션: req_done 5면 복사 + 캐시 재사용, 원본 무변경)
# ---------------------------------------------------------------------------
def run_smoke(work_dir):
    """대표 5면(025·030·089·176·466) 복사 → 캐시 조립 → 검증 → 임시 이동.

    원본(req_done/req_pdf/res_ocr)은 읽기 전용. 모든 산출은 work_dir(임시) 내부.
    """
    doc_id = 'DOC-SMOKE-P010210'
    build_ver = 'smoke-v1'
    img_src_dir = os.path.join(work_dir, 'req_image', 'smokeOcr')
    out_dir = os.path.join(work_dir, 'res_ocr', 'smoke')
    done_dir = os.path.join(work_dir, 'req_done', 'smoke')
    os.makedirs(img_src_dir, exist_ok=True)
    os.makedirs(out_dir, exist_ok=True)

    # 1) 대표 5면 복사 (원본 req_done 읽기 전용)
    page_imgs = []
    for pg in SMOKE_PAGES:
        src = os.path.join(SMOKE_SRC, f'그냥pg_{pg:03d}.jpg')
        if not os.path.isfile(src):
            raise RuntimeError(f'스모크 원본 이미지 없음: {src}')
        dst = os.path.join(img_src_dir, f'그냥pg_{pg:03d}.jpg')
        shutil.copy2(src, dst)
        page_imgs.append((pg, dst))
    log(f'스모크 입력: {len(page_imgs)}면 복사 완료 → {img_src_dir}')

    # 2) 캐시 로드 (읽기 전용)
    cache = json.load(open(BBOX_CACHE, encoding='utf-8'))
    log(f'BBox 캐시 로드: {len(cache)}면 (읽기 전용)')

    # 3) 순백 면 감지 (빌드 전)
    white_pgs = [pg for pg, img in page_imgs if is_white(white_stats(img))]
    log(f'순백 면: {white_pgs}')

    # 4) PDF 조립 (안전장치 ② 재시도 + ③ 타임아웃 래핑)
    out_pdf = os.path.join(out_dir, 'smoke_byImg.pdf')
    stats = with_retries(
        lambda: run_with_timeout(
            lambda: build_pdf(page_imgs, out_pdf, cache, PEPPER_DIR,
                              doc_id, build_ver, runaway_pages={89}),
            JOB_TIMEOUT, 'PDF 조립'),
        'PDF 조립')
    log(f'조립 통계: {stats}')

    # 5) 검증 (안전장치 ①: ALL PASS 판정)
    checks, all_pass = verify_pdf(out_pdf, page_imgs, white_pgs,
                                  doc_id, build_ver, MIN_PDF_BYTES)
    log(f'검증: all_pass={all_pass} pages={checks["pdf_pages"]} '
        f'size={checks["pdf_size_bytes"]:,} white_zero={checks["white_zero_chars"]}')
    if 'kw_025' in checks:
        log(f'025면 키워드: {checks["kw_025_count"]}/{len(KEYWORDS_025)}')

    # 6) 이동 (ALL PASS 시에만 — 안전장치 ①)
    if all_pass:
        os.makedirs(done_dir, exist_ok=True)
        shutil.move(out_pdf, os.path.join(done_dir, 'smoke_byImg.pdf'))
        log(f'ALL PASS → req_done 이동: {done_dir}')
    else:
        log(f'검증 실패 → 이동 생략 (안전장치 ①)')

    return {'all_pass': all_pass, 'checks': checks, 'stats': stats,
            'work_dir': work_dir, 'done_dir': done_dir if all_pass else None}


# ---------------------------------------------------------------------------
# main — 안전장치 ① exit code
# ---------------------------------------------------------------------------
def _parse_postprocess_opts(args):
    """P01-02-16 후처리 CLI 옵션 파싱 (수동 argv — 기존 파싱 스타일 유지).

    --enhance-paper  off|auto|strong (기본 off)
    --trim-shadow    off|auto        (기본 off)
    --mode           service|analysis (기본 service)
    --normalize-size off|max         (기본 off — P01-02-17 v2 크기 표준화)
    --v3-gray                        (P03-01: v3_clean을 순수 흑백 레거시로 — 기본은 v3_color)

    반환: (enhance_mode, trim_mode, mode, normalize_size, v3_color, err)
    — err가 None이면 성공.
    """
    enhance_mode = 'off'
    trim_mode = 'off'
    mode = 'service'
    normalize_size = 'off'
    v3_color = '--v3-gray' not in args
    if '--enhance-paper' in args:
        i = args.index('--enhance-paper')
        try:
            enhance_mode = args[i + 1]
        except IndexError:
            return None, None, None, None, None, '--enhance-paper 뒤 값 필요 (off|auto|strong)'
        if enhance_mode not in ENHANCE_MODES:
            return None, None, None, None, None, (
                f'--enhance-paper 값 오류: {enhance_mode!r} '
                f'(허용: {ENHANCE_MODES})')
    if '--trim-shadow' in args:
        i = args.index('--trim-shadow')
        try:
            trim_mode = args[i + 1]
        except IndexError:
            return None, None, None, None, None, '--trim-shadow 뒤 값 필요 (off|auto)'
        if trim_mode not in TRIM_MODES:
            return None, None, None, None, None, (
                f'--trim-shadow 값 오류: {trim_mode!r} (허용: {TRIM_MODES})')
    if '--mode' in args:
        i = args.index('--mode')
        try:
            mode = args[i + 1]
        except IndexError:
            return None, None, None, None, None, '--mode 뒤 값 필요 (service|analysis)'
        if mode not in ('service', 'analysis'):
            return None, None, None, None, None, (
                f'--mode 값 오류: {mode!r} (허용: service|analysis)')
    if '--normalize-size' in args:
        i = args.index('--normalize-size')
        try:
            normalize_size = args[i + 1]
        except IndexError:
            return None, None, None, None, None, '--normalize-size 뒤 값 필요 (off|max)'
        if normalize_size not in NORMALIZE_SIZE_MODES:
            return None, None, None, None, None, (
                f'--normalize-size 값 오류: {normalize_size!r} '
                f'(허용: {NORMALIZE_SIZE_MODES})')
    return enhance_mode, trim_mode, mode, normalize_size, v3_color, None


def _parse_toc_cover_opts(args):
    """P03-03 자동 목차·표지 교체 CLI 옵션 파싱 (수동 argv).

    --auto-toc [off|auto]          (기본 off — 값 생략 시 auto)
    --cover-mode off|auto|preview  (기본 off — 비율 채우기 fit=cover 고정)

    반환: (auto_toc, cover_mode, err) — err가 None이면 성공.
    """
    auto_toc = 'off'
    cover_mode = 'off'
    if '--auto-toc' in args:
        i = args.index('--auto-toc')
        nxt = args[i + 1] if i + 1 < len(args) else None
        if nxt is None or nxt.startswith('-'):
            auto_toc = 'auto'
        elif nxt in AUTO_TOC_MODES:
            auto_toc = nxt
        else:
            return None, None, (
                f'--auto-toc 값 오류: {nxt!r} (허용: {AUTO_TOC_MODES})')
    if '--cover-mode' in args:
        i = args.index('--cover-mode')
        try:
            cover_mode = args[i + 1]
        except IndexError:
            return None, None, '--cover-mode 뒤 값 필요 (off|auto|preview)'
        if cover_mode not in COVER_MODES:
            return None, None, (
                f'--cover-mode 값 오류: {cover_mode!r} (허용: {COVER_MODES})')
    return auto_toc, cover_mode, None


def main():
    args = sys.argv[1:]
    if '--smoke' in args:
        # 임시 작업 폴더 (시스템 temp 아래, 정리 대상)
        work_dir = os.path.join(
            os.environ.get('TEMP', r'C:\Windows\Temp'), 'p010210_smoke')
        if os.path.isdir(work_dir):
            shutil.rmtree(work_dir)
        os.makedirs(work_dir, exist_ok=True)
        try:
            res = run_smoke(work_dir)
        except Exception as e:  # noqa: BLE001
            log(f'스모크 실패: {e}')
            shutil.rmtree(work_dir, ignore_errors=True)
            log(f'임시 폴더 정리 (실패 경로): {work_dir}')
            sys.exit(2)
        log(f'스모크 완료: all_pass={res["all_pass"]}')
        # 임시 폴더 정리
        if '--keep' not in args:
            shutil.rmtree(work_dir, ignore_errors=True)
            log(f'임시 폴더 정리: {work_dir}')
        sys.exit(0 if res['all_pass'] else 2)
    elif '--discover' in args:
        jobs = discover_jobs()
        log(f'발견된 작업: {len(jobs)}건')
        for kind, path in jobs:
            log(f'  [{kind}] {path}')
        sys.exit(0)
    elif '--run' in args:
        dry_run = '--dry-run' in args
        limit = None
        if '--limit' in args:
            li = args.index('--limit')
            try:
                limit = int(args[li + 1])
            except (IndexError, ValueError):
                log(f'ERROR: --limit 뒤 정수 필요: {args}')
                sys.exit(1)
        enhance_mode, trim_mode, mode, normalize_size, v3_color, err = \
            _parse_postprocess_opts(args)
        if err:
            log(f'ERROR: {err}')
            sys.exit(1)
        auto_toc, cover_mode, err = _parse_toc_cover_opts(args)
        if err:
            log(f'ERROR: {err}')
            sys.exit(1)
        sys.exit(run_batch(limit=limit, dry_run=dry_run,
                           enhance_mode=enhance_mode, trim_mode=trim_mode,
                           mode=mode, normalize_size=normalize_size,
                           v3_color=v3_color, auto_toc=auto_toc,
                           cover_mode=cover_mode))
    elif '--rebuild' in args:
        ri = args.index('--rebuild')
        try:
            book_dir = args[ri + 1]
        except IndexError:
            log(f'ERROR: --rebuild 뒤 책 폴더 경로 필요: {args}')
            sys.exit(1)
        enhance_mode, trim_mode, mode, normalize_size, v3_color, err = \
            _parse_postprocess_opts(args)
        if err:
            log(f'ERROR: {err}')
            sys.exit(1)
        auto_toc, cover_mode, err = _parse_toc_cover_opts(args)
        if err:
            log(f'ERROR: {err}')
            sys.exit(1)
        try:
            res = rebuild_book(book_dir, enhance_mode=enhance_mode,
                               trim_mode=trim_mode, mode=mode,
                               normalize_size=normalize_size,
                               v3_color=v3_color, auto_toc=auto_toc,
                               cover_mode=cover_mode)
        except Exception as e:  # noqa: BLE001
            log(f'재조립 실패: {e}')
            sys.exit(2)
        log(f'재조립 완료: all_pass={res["all_pass"]} pages={res["pages"]} '
            f'size {res["size_before"] / 1048576:.2f}MB → '
            f'{res["size_after"] / 1048576:.2f}MB')
        sys.exit(0 if res['all_pass'] else 2)
    else:
        log('사용법: nightly_batch.py [--smoke [--keep] | --discover'
            ' | --run [--limit N] [--dry-run] | --rebuild <book_dir>]')
        log('  --smoke    : 대표 5면 스모크 테스트 (캐시 재사용, 원본 무변경)')
        log('  --discover : req_image/req_pdf 신규 작업 스캔 (읽기 전용)')
        log('  --run      : 실전 러너 — 2단계 시분할 (로모 시분할 + GPU/CPU)')
        log('               [--limit N] 잡 수 제한 · [--dry-run] 계획만 출력')
        log('  --rebuild  : 기존 책 폴더 CPU 전용 재조립 (OCR 재실행 없음)')
        log('               후처리 옵션(기본 off — 기존 동작 보존):')
        log('               --enhance-paper off|auto|strong  (흰종이 보정)')
        log('               --trim-shadow off|auto           (그림자 마스킹)')
        log('               --normalize-size off|max         (크기 표준화)')
        log('               --v3-gray                        (v3_clean 순수 흑백 레거시 — 기본 v3_color)')
        log('               --mode service|analysis          (analysis: 보고서)')
        log('               --auto-toc [off|auto]            (P03-03 자동 목차 북마크 — 기본 off)')
        log('               --cover-mode off|auto|preview    (P03-03 표지·끝지 교체 — 기본 off)')
        sys.exit(0)


if __name__ == '__main__':
    main()
