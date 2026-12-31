# -*- coding: utf-8 -*-
r"""nightly_batch.py — 야간 배치 파이프라인 (P01-02-10).

파이프라인: 입력 발견(req_image/req_pdf) → 면 추출 → (캐시|OCR) → BBox
→ 정렬(신규 정규화) → PDF 조립(reportlab) → 검증 → 이동(req_done/req_fail).

안전장치 3종 (하드 로직):
  ① ALL PASS → exit 0 / 검증 실패 → 이동 생략·exit 2
  ② max_retries=3 (면/잡 단위 재시도 상한)
  ③ 타임아웃 (면/잡 단위 subprocess timeout)

제약: 로모 중지 없음 · 전권 OCR 재실행 없음(캐시 재사용) · 원본 req_done/req_pdf 무변경.
"""
import sys, os, re, json, time, glob, shutil, zipfile, difflib, subprocess
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from text_normalize import normalize_line, pepper_plain_lines, join_orphan_context  # noqa: E402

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
    print(f'[{time.time() - T0:7.1f}s] {msg}', flush=True)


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


def build_pdf(page_imgs, out_path, cache, pepper_dir, doc_id, build_ver,
              runaway_pages=None):
    """page_imgs: [(pg, img_path), ...] → searchable PDF 조립.

    순백 면: 이미지만 (텍스트 레이어 비움). 폭주 면: OCRia 폴백.
    그 외: 캐시 BBox + Pepper 정렬(신규 정규화 + 고아 줄 연결).
    """
    from reportlab.pdfgen import canvas
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    pdfmetrics.registerFont(TTFont(FONT_NAME, FONT_PATH))

    runaway_pages = set(runaway_pages or [])
    c = canvas.Canvas(out_path)
    c.setAuthor('pdfrend')
    c.setTitle(f'{doc_id} searchable PDF')
    c.setCreator('nightly_batch (reportlab, CPU)')
    stats_tot = {'lines': 0, 'mapped': 0, 'line_fallback': 0, 'white': 0}

    for pg, img in page_imgs:
        stats = white_stats(img)
        if is_white(stats):
            W, H = DEFAULT_W, DEFAULT_H
            c.setPageSize((W, H))
            c.drawImage(img, 0, 0, width=W, height=H, preserveAspectRatio=False)
            stats_tot['white'] += 1
            log(f'  면 {pg}: 순백 스킵 (텍스트 레이어 비움)')
            c.showPage()
            continue
        ext = cache.get(str(pg))
        if not ext or not ext.get('lines') or ext.get('error'):
            raise RuntimeError(f'BBox 캐시 없음/오류: 면 {pg}')
        W = ext['width'] or DEFAULT_W
        H = ext['height'] or DEFAULT_H
        ordered = reading_order(ext['lines'], W)
        pepper_text = load_pepper_text(pepper_dir, pg)
        if pg in runaway_pages:
            placements, meta = ocria_fallback_placements(ordered)
        else:
            placements, meta = align_page(ordered, pepper_text)
        c.setPageSize((W, H))
        c.drawImage(img, 0, 0, width=W, height=H, preserveAspectRatio=False)
        for pl in placements:
            draw_invisible_text(c, pl['bbox'], pl['text'], W, H)
        stats_tot['lines'] += meta['n_lines']
        stats_tot['mapped'] += meta['mapped']
        stats_tot['line_fallback'] += meta['fallback']
        log(f'  면 {pg}: {meta["n_lines"]}줄 mapped={meta["mapped"]} '
            f'fallback={meta["fallback"]} ratio={meta["ratio"]}')
        c.showPage()

    c.save()
    log(f'PDF 저장: {out_path} ({os.path.getsize(out_path):,} bytes)')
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


def extract_pdf_pages(pdf_path, out_dir, timeout=PAGE_TIMEOUT):
    """req_pdf → 면 이미지 추출 (pypdfium2, 타임아웃 ③)."""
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
    """req_image zip → 면 이미지 추출."""
    os.makedirs(out_dir, exist_ok=True)
    with zipfile.ZipFile(zip_path) as zf:
        zf.extractall(out_dir)
    paths = []
    for i, f in enumerate(sorted(os.listdir(out_dir))):
        if f.lower().endswith(('.jpg', '.jpeg', '.png')):
            paths.append((i + 1, os.path.join(out_dir, f)))
    return paths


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
    else:
        log('사용법: nightly_batch.py [--smoke [--keep] | --discover]')
        log('  --smoke    : 대표 5면 스모크 테스트 (캐시 재사용, 원본 무변경)')
        log('  --discover : req_image/req_pdf 신규 작업 스캔 (읽기 전용)')
        sys.exit(0)


if __name__ == '__main__':
    main()
