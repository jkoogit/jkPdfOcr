# -*- coding: utf-8 -*-
r"""로컬 전용 재조립 래퍼 2종의 정식 어댑터 (BKL-OCR-001 · P03-02).

기존 `nightly_batch.py --rebuild <book_dir>` 본선은 그대로 두고(무변경), 로컬
리소스 폴더에서만 쓰이던 두 스크립트를 저장소 안 **별도 어댑터**로 편입한다.

  - 표준 레이아웃(book_dir 안에 `verify.json` + `<book>_byImg.pdf` +
    `_pepper_cache/` + `_bbox_cache.json`): `nightly_batch.py --rebuild` 를
    책별로 순차 실행한다.
  - 레거시 레이아웃(`verify.json` 없음 · 검색 PDF 가 부모 폴더
    `<parent>\<book>_byImg.pdf` · 원본 zip 경로를 직접 지정해야 함): 원래
    `EFFECTIVE_JAVA_3E` 전용 보조 스크립트가 하던 재조립을 이 어댑터의
    `--legacy-book` 모드(함수 `rebuild_legacy_book`)로 수행한다.

기본 동작은 **계획 출력(--plan, 실행 없음)** 이며, 실제 재조립은 `--run` 을
명시해야 실행된다. 실행은 책별 하위 프로세스로 격리해 실패한 책이 있어도
나머지 책은 계속 진행하고, 마지막에 성공·실패를 요약한다(성공 전 수 0 → exit 2).

예시(13권 v3 일괄 재조립과 같은 옵션):
  python scripts/pipeline/rebuild_batch.py --book-dir <book1> --book-dir <book2> ... \
      --legacy-zip <...\EFFECTIVE_JAVA_3E.zip> --run --log <rebuild.log>
"""
import os
import sys
import json
import time
import shutil
import subprocess

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))

DEFAULT_OPTS = {
    'enhance_paper': 'auto',
    'trim_shadow': 'auto',
    'normalize_size': 'max',
    'mode': 'analysis',
    'v3_color': True,
}
ENHANCE_CHOICES = ('off', 'auto', 'strong')
TRIM_CHOICES = ('off', 'auto')
NORMALIZE_CHOICES = ('off', 'max')
MODE_CHOICES = ('service', 'analysis')
LEGACY_BUILD_VER = 'rebuild-v3-p010218'


# --------------------------------------------------------------------------- #
# 레이아웃 판별 · 명령 조립                                                    #
# --------------------------------------------------------------------------- #

def book_name(book_dir):
    return os.path.basename(os.path.normpath(book_dir))


def classify_book(book_dir):
    """책 폴더의 레이아웃을 판별한다 — dict 또는 None(어느 레이아웃도 아님)."""
    book_dir = os.path.normpath(book_dir)
    name = book_name(book_dir)
    if not os.path.isdir(book_dir):
        return None
    if os.path.isfile(os.path.join(book_dir, 'verify.json')):
        return {'dir': book_dir, 'name': name, 'layout': 'standard',
                'pdf': os.path.join(book_dir, f'{name}_byImg.pdf')}
    legacy_pdf = os.path.join(os.path.dirname(book_dir), f'{name}_byImg.pdf')
    if os.path.isfile(legacy_pdf):
        return {'dir': book_dir, 'name': name, 'layout': 'legacy',
                'pdf': legacy_pdf}
    return None


def opts_to_args(opts):
    """후처리 옵션 dict → nightly_batch/어댑터 공용 CLI 인자."""
    args = ['--enhance-paper', opts['enhance_paper'],
            '--trim-shadow', opts['trim_shadow'],
            '--normalize-size', opts['normalize_size'],
            '--mode', opts['mode']]
    if not opts.get('v3_color', True):
        args.append('--v3-gray')
    return args


def build_standard_command(book, opts, nightly_path=None):
    nb = nightly_path or os.path.join(SCRIPT_DIR, 'nightly_batch.py')
    return ([sys.executable, '-u', nb, '--rebuild', book['dir']]
            + opts_to_args(opts))


def build_legacy_command(book, opts, zip_path, script_path=None):
    sp = script_path or os.path.abspath(__file__)
    return ([sys.executable, '-u', sp, '--legacy-book', book['dir'],
             '--legacy-pdf', book['pdf'], '--legacy-zip', zip_path]
            + opts_to_args(opts))


def build_plan(book_dirs, opts=None, legacy_zip=None,
               nightly_path=None, script_path=None):
    """책 폴더 목록 → (plan, errors). 실행은 하지 않는다."""
    opts = dict(DEFAULT_OPTS, **(opts or {}))
    plan, errors = [], []
    for i, bd in enumerate(book_dirs, 1):
        book = classify_book(bd)
        if book is None:
            errors.append(
                f'[{i}] 레이아웃 판별 실패(verify.json·상위 _byImg.pdf 없음): {bd}')
            continue
        if book['layout'] == 'legacy':
            if not legacy_zip:
                errors.append(
                    f"[{i}] 레거시 레이아웃({book['name']})은 --legacy-zip 이 필요합니다: {book['dir']}")
                continue
            cmd = build_legacy_command(book, opts, legacy_zip, script_path)
        else:
            cmd = build_standard_command(book, opts, nightly_path)
        plan.append({'n': i, 'name': book['name'], 'layout': book['layout'],
                     'dir': book['dir'], 'pdf': book['pdf'], 'cmd': cmd})
    return plan, errors


# --------------------------------------------------------------------------- #
# 순차 실행                                                                    #
# --------------------------------------------------------------------------- #

def _make_writer(log_path):
    def w(msg):
        line = f"[REBUILD-BATCH {time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
        if log_path:
            parent = os.path.dirname(os.path.abspath(log_path))
            if parent and not os.path.isdir(parent):
                os.makedirs(parent, exist_ok=True)
            with open(log_path, 'a', encoding='utf-8') as handle:
                handle.write(line + '\n')
        try:
            print(line, flush=True)
        except Exception:  # noqa: BLE001
            pass
    return w


def run_plan(plan, log_path=None):
    """plan 을 순서대로 실행한다. 실패해도 다음 책을 계속한다."""
    w = _make_writer(log_path)
    total = len(plan)
    w(f'=== 재조립 배치 시작: {total}권 ===')
    env = os.environ.copy()
    env['PYTHONUTF8'] = '1'
    env['PYTHONIOENCODING'] = 'utf-8'
    results = []
    t_all = time.time()
    for entry in plan:
        i = entry['n']
        w(f"===== [{i}/{total}] START {entry['name']} | layout={entry['layout']} "
          f"| dir={entry['dir']} =====")
        w(f'[{i}/{total}] CMD: ' + ' '.join(entry['cmd']))
        t0 = time.time()
        rc, err = None, None
        try:
            proc = subprocess.Popen(
                entry['cmd'], cwd=SCRIPT_DIR, env=env,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding='utf-8', errors='replace', bufsize=1)
            w(f'[{i}/{total}] child_pid={proc.pid}')
            for line in proc.stdout:
                w('    ' + line.rstrip('\r\n'))
            rc = proc.wait()
        except Exception as e:  # noqa: BLE001
            err = repr(e)
            w(f'[{i}/{total}] WRAPPER EXCEPTION: {err}')
        elapsed = time.time() - t0
        status = 'OK' if rc == 0 else 'FAIL'
        w(f"===== [{i}/{total}] END {status} {entry['name']} rc={rc} "
          f"elapsed={elapsed:.1f}s =====")
        results.append({'n': i, 'name': entry['name'], 'status': status,
                        'rc': rc, 'elapsed_s': round(elapsed, 1), 'error': err})
    ok_n = sum(1 for r in results if r['status'] == 'OK')
    w(f'=== 전체 완료: 성공 {ok_n}/{total}, 실패 {total - ok_n}, '
      f'총 소요 {time.time() - t_all:.1f}s ===')
    return results


# --------------------------------------------------------------------------- #
# 레거시 레이아웃 1권 재조립 (구 rebuild_v3_legacy_effective_java 보조 이식)   #
# --------------------------------------------------------------------------- #

def rebuild_legacy_book(book_dir, pdf_path, zip_path, doc_id=None,
                        enhance_mode='auto', trim_mode='auto',
                        mode='analysis', normalize_size='max',
                        v3_color=True):
    """verify.json 없이 부모 폴더에 PDF 가 있는 책의 CPU 전용 재조립.

    `nightly_batch.rebuild_book()` 과 같은 순서(build_pdf → verify_pdf →
    backup_with_old_version → 분석 보고서)를 명시적 레거시 경로로 수행한다.
    GPU·로모·OCR 은 건드리지 않고 기존 캐시만 읽는다(원본 zip 무변경).
    """
    import nightly_batch as nb  # noqa: E402 — 무거운 의존성은 호출 시에만 로드

    book_dir = os.path.normpath(book_dir)
    pdf_path = os.path.normpath(pdf_path)
    zip_path = os.path.normpath(zip_path)
    book = book_name(book_dir)
    if not os.path.isfile(zip_path):
        raise RuntimeError(f'원본 zip 없음: {zip_path}')
    doc_id = doc_id or f'DOC-{book}-legacy'

    nb.log(f'=== 재조립 시작 {book} (legacy layout, enhance={enhance_mode} '
           f'trim={trim_mode} normalize={normalize_size} mode={mode}) ===')
    nb.log(f'  원본 zip(읽기 전용): {zip_path}')
    nb.log(f'  기존 PDF: {pdf_path}')

    pepper_dir = os.path.join(book_dir, '_pepper_cache')
    bbox_cache_path = os.path.join(book_dir, '_bbox_cache.json')
    extract_dir = os.path.join(book_dir, '_pages')

    t_total0 = time.time()
    try:
        with open(bbox_cache_path, encoding='utf-8') as handle:
            cache = json.load(handle)
        nb.log(f'  BBox 캐시 로드: {len(cache)}면')

        t0 = time.time()
        page_imgs, _used = nb.prepare_job_images('image_zip', zip_path, extract_dir)
        t_extract = time.time() - t0
        if not page_imgs:
            raise RuntimeError(f'면 이미지 없음: {zip_path}')
        n_pages = len(page_imgs)
        nb.log(f'  면 추출 완료: {n_pages}면 ({t_extract:.1f}초)')

        white_pgs = [pg for pg, img in page_imgs
                     if nb.is_white(nb.white_stats(img))]
        runaway = []
        for pg, _img in page_imgs:
            if pg in white_pgs:
                continue
            ptxt = nb.load_pepper_text(pepper_dir, pg)
            pn = nb.normalize_line(ptxt) if ptxt else ''
            tr, _why = nb.token_runaway(pn)
            if tr:
                runaway.append(pg)

        size_before = os.path.getsize(pdf_path) if os.path.isfile(pdf_path) else 0
        backup = nb.backup_with_old_version(pdf_path)
        if backup:
            nb.log(f'  기존 PDF 백업: {os.path.basename(backup)}')

        post_stats = {} if mode == 'analysis' else None
        t0 = time.time()
        stats = nb.build_pdf(page_imgs, pdf_path, cache, pepper_dir, doc_id,
                             LEGACY_BUILD_VER, runaway_pages=set(runaway),
                             enhance_mode=enhance_mode, trim_mode=trim_mode,
                             post_stats=post_stats,
                             normalize_size=normalize_size,
                             v3_color=v3_color)
        t_build = time.time() - t0
        nb.log(f'  재조립 완료: {t_build:.1f}초 ({t_build / n_pages:.3f}초/면)')

        min_bytes = max(nb.MIN_PDF_BYTES, nb.RUN_MIN_BYTES_PER_PAGE * n_pages)
        t0 = time.time()
        checks, all_pass = nb.verify_pdf(pdf_path, page_imgs, white_pgs, doc_id,
                                         LEGACY_BUILD_VER, min_bytes)
        t_verify = time.time() - t0
        size_after = os.path.getsize(pdf_path)
        nb.log(f'  검증: all_pass={all_pass} pages={checks["pdf_pages"]} '
               f'size={size_after:,} ({t_verify:.1f}초)')

        report = None
        if mode == 'analysis':
            t0 = time.time()
            skew_vals = []
            for pg, img in page_imgs:
                try:
                    from PIL import Image as _PILImage
                    with _PILImage.open(img) as im:
                        skew_vals.append(nb.estimate_skew_deg(im))
                except Exception:  # noqa: BLE001
                    skew_vals.append(0.0)
            t_skew = time.time() - t0
            nb.log(f'  기울기 측정: {t_skew:.1f}초 ({t_skew / n_pages:.3f}초/면)')

            shadow_sides = (post_stats or {}).get('shadow_sides', {})
            trim_summary = {}
            for side in ('top', 'bottom', 'left', 'right'):
                vals = shadow_sides.get(side, [])
                trim_summary[f'{side}_avg'] = (sum(vals) / len(vals)) if vals else 0.0
                trim_summary[f'{side}_max'] = max(vals) if vals else 0
            enh_counts = (post_stats or {}).get('enhance', {})
            if post_stats is not None:
                post_stats['gate'] = nb._gate_pages_summary(
                    post_stats.get('enhance_metrics'))
            t_total = time.time() - t_total0
            report = {
                'book': book, 'mode': mode, 'build_ver': LEGACY_BUILD_VER,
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
                                        for n, c in nb.GATE_THRESHOLDS]},
                'brightness': nb._brightness_summary(
                    (post_stats or {}).get('enhance_metrics')),
                'trim': trim_summary,
                'size_normalize': (post_stats or {}).get(
                    'size_normalize', {'mode': normalize_size}),
                'skew': {
                    'median': round(nb._percentile(skew_vals, 0.50), 2),
                    'p95': round(nb._percentile(skew_vals, 0.95), 2),
                    'max_abs': round(max((abs(v) for v in skew_vals),
                                         default=0.0), 2),
                },
                'no_bbox_fallback': [pg for pg in
                                     (post_stats or {}).get('fallback_pgs', [])],
                'white_pgs': white_pgs,
                'runaway_pgs': runaway,
                'stats': stats,
                'checks': checks,
            }
            fb_pgs = []
            for pg, img in page_imgs:
                if pg in white_pgs:
                    continue
                ext = cache.get(str(pg))
                if not ext or not ext.get('lines') or ext.get('error'):
                    fb_pgs.append(pg)
            report['no_bbox_fallback'] = fb_pgs
            nb._write_analysis_report(book_dir, report)

        nb.log(f'재조립 완료: all_pass={all_pass} pages={n_pages} '
               f'size {size_before / 1048576:.2f}MB → '
               f'{size_after / 1048576:.2f}MB')
        return {'book': book, 'all_pass': all_pass, 'pages': n_pages,
                'size_before': size_before, 'size_after': size_after,
                'backup': backup, 'report': report, 'checks': checks}
    finally:
        if os.path.isdir(extract_dir):
            shutil.rmtree(extract_dir, ignore_errors=True)
            nb.log(f'  임시 추출 폴더 삭제: {extract_dir}')


# --------------------------------------------------------------------------- #
# CLI                                                                          #
# --------------------------------------------------------------------------- #

def _flag_value(args, flag):
    if flag not in args:
        return None
    i = args.index(flag)
    if i + 1 >= len(args):
        raise ValueError(f'{flag} 뒤 값이 필요합니다')
    return args[i + 1]


def parse_opts_from_args(args):
    opts = dict(DEFAULT_OPTS)
    for flag, key, choices in (
        ('--enhance-paper', 'enhance_paper', ENHANCE_CHOICES),
        ('--trim-shadow', 'trim_shadow', TRIM_CHOICES),
        ('--normalize-size', 'normalize_size', NORMALIZE_CHOICES),
        ('--mode', 'mode', MODE_CHOICES),
    ):
        value = _flag_value(args, flag)
        if value is not None:
            if value not in choices:
                raise ValueError(f'{flag} 값 오류: {value!r} (허용: {choices})')
            opts[key] = value
    if '--v3-gray' in args:
        opts['v3_color'] = False
    return opts


def _usage():
    print('사용법:')
    print('  rebuild_batch.py --book-dir <dir> [--book-dir <dir> ...] '
          '[--legacy-zip <zip>] [--run] [--log <path>] [후처리 옵션]')
    print('      기본은 계획 출력(실행 없음). 실행하려면 --run.')
    print('  rebuild_batch.py --legacy-book <dir> --legacy-pdf <pdf> --legacy-zip <zip> '
          '[--legacy-doc-id <id>] [후처리 옵션]')
    print('  후처리 옵션: --enhance-paper off|auto|strong · --trim-shadow off|auto · '
          '--normalize-size off|max · --mode service|analysis · --v3-gray')


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        _usage()
        return 0
    try:
        opts = parse_opts_from_args(args)
        if '--legacy-book' in args:
            book_dir = _flag_value(args, '--legacy-book')
            pdf_path = _flag_value(args, '--legacy-pdf')
            zip_path = _flag_value(args, '--legacy-zip')
            if not (book_dir and pdf_path and zip_path):
                raise ValueError(
                    '--legacy-book 모드는 --legacy-pdf 와 --legacy-zip 이 필요합니다')
            doc_id = _flag_value(args, '--legacy-doc-id')
            try:
                res = rebuild_legacy_book(
                    book_dir, pdf_path, zip_path, doc_id=doc_id,
                    enhance_mode=opts['enhance_paper'],
                    trim_mode=opts['trim_shadow'], mode=opts['mode'],
                    normalize_size=opts['normalize_size'],
                    v3_color=opts['v3_color'])
            except Exception as e:  # noqa: BLE001
                print(f'재조립 실패: {e}', flush=True)
                return 2
            return 0 if res['all_pass'] else 2

        book_dirs = [args[i + 1] for i in range(len(args) - 1)
                     if args[i] == '--book-dir']
        legacy_zip = _flag_value(args, '--legacy-zip')
        log_path = _flag_value(args, '--log')
    except (ValueError, IndexError) as e:
        print(f'ERROR: {e}', flush=True)
        return 1
    if not book_dirs:
        _usage()
        return 1

    plan, errors = build_plan(book_dirs, opts=opts, legacy_zip=legacy_zip)
    total = len(plan)
    for entry in plan:
        print(f"[{entry['n']}] ({entry['layout']}) {entry['name']} :: "
              f"{' '.join(entry['cmd'])}", flush=True)
    if errors:
        for err in errors:
            print(f'ERROR: {err}', flush=True)
        return 2
    if '--run' not in args:
        print(f'계획 출력만 완료({total}권) — 실제 실행은 --run 을 붙이세요.', flush=True)
        return 0
    results = run_plan(plan, log_path=log_path)
    return 0 if all(r['status'] == 'OK' for r in results) else 2


if __name__ == '__main__':
    sys.exit(main())
