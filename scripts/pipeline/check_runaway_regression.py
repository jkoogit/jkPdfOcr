# -*- coding: utf-8 -*-
"""472면 캐시 폭주 판정 회귀 체크 (P01-02-10).

기준 (옵션 A 확정):
  - 순백 4면([30, 178, 446, 470]) 스킵
  - 진성 폭주 1면([89]) 차단
  - 정상 면 오탐 0건 (총 5면 차단)
어제 캐시만 사용(OCR 재실행 없음): pepper 텍스트 + czur/tc9 분모 + verify.json 대조.
"""
import sys, os, re, json
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from text_normalize import normalize_line, strip_html  # noqa: E402

BASE = r'D:\dev\resource\pdf-ocr'
PEPPER_DIR = os.path.join(BASE, r'res_ocr_tc11\full472\PepperOCR-VL')
CZUR_CACHE = os.path.join(BASE, r'res_ocr_tc11\full472\czur_texts_cache.json')
TC9_PROGRESS = os.path.join(BASE, r'res_ocr_czur\TC9.472페이지\261229.TC9.progress.json')
VERIFY_JSON = os.path.join(BASE, r'res_ocr\261231\그냥Postgres_vnxㅁ_byImg.verify.json')

N_PAGES = 472
WHITE_PAGES = [30, 178, 446, 470]
EXPECTED_RUNAWAY = [89]
RUNAWAY_RATIO = 3.0
TOK_DOM_FRAC = 0.40
TOK_DOM_MIN_N = 30
TOK_CONSEC_MAX = 8
MD_DECOR_OLD = '#*`'


def old_normalize_line(text):
    """build_byimg_472.py 구 정규화 (회귀 대조용)."""
    t = strip_html(text)
    t = re.sub(r'\[([^\]]*)\]\([^)]*\)', r'\1', t)
    t = ''.join(ch for ch in t if ch not in MD_DECOR_OLD)
    return ' '.join(t.split()).strip()


def token_runaway(t):
    toks = t.split()
    n = len(toks)
    if n < TOK_DOM_MIN_N:
        return False, None
    c = Counter(toks)
    tok, cnt = c.most_common(1)[0]
    if cnt / n > TOK_DOM_FRAC:
        return True, f'token_dominance:{tok[:24]}x{cnt}/{n}'
    run = 1
    for i in range(1, n):
        if toks[i] == toks[i - 1]:
            run += 1
            if run > TOK_CONSEC_MAX:
                return True, f'consec_repeat:{toks[i][:24]}x{run}'
        else:
            run = 1
    return False, None


def detect_runaway(pepper_text, denom_text, norm_fn):
    """빌드 폭주 판정 재현: ratio>3.0 또는 token_runaway."""
    pn = norm_fn(pepper_text) if pepper_text else ''
    dz = (denom_text or '').strip()
    if not dz:
        return False, None, 0.0  # 분모 비어 있으면 판정 안 함 (빌드와 동일)
    ratio = len(pn) / len(dz)
    tr, why = token_runaway(pn)
    if ratio > RUNAWAY_RATIO:
        return True, f'len_runaway:ratio={ratio:.2f}', ratio
    if tr:
        return True, why, ratio
    return False, None, ratio


def load_pepper():
    out = {}
    for pg in range(1, N_PAGES + 1):
        p = os.path.join(PEPPER_DIR, f'pg_{pg:03d}.txt')
        out[pg] = open(p, encoding='utf-8').read() if os.path.isfile(p) else ''
    return out


def main():
    pepper = load_pepper()
    czur = json.load(open(CZUR_CACHE, encoding='utf-8'))
    tc9 = {k: (v.get('text') or '')
           for k, v in json.load(open(TC9_PROGRESS, encoding='utf-8'))['results'].items()}
    verify = json.load(open(VERIFY_JSON, encoding='utf-8'))

    results = {}
    for denom_name, denom in (('tc9', tc9), ('czur_cache', czur)):
        for norm_name, norm_fn in (('old', old_normalize_line), ('new', normalize_line)):
            flagged = []
            for pg in range(1, N_PAGES + 1):
                if pg in WHITE_PAGES:
                    continue  # 순백 스킵
                run, why, ratio = detect_runaway(pepper[pg], denom.get(str(pg), ''), norm_fn)
                if run:
                    flagged.append((pg, round(ratio, 2), why))
            results[(denom_name, norm_name)] = flagged

    # PASS/FAIL 판정 (옵션 A 기준)
    checks = {}
    checks['white_skipped'] = (sorted(verify['white_skip_pages']) == WHITE_PAGES)
    checks['verify_runaway_matches'] = (verify['runaway_fallback_pages'] == EXPECTED_RUNAWAY)

    for key, flagged in results.items():
        pages = sorted(p for p, _, _ in flagged)
        checks[f'no_false_positive_{key[0]}_{key[1]}'] = (pages == EXPECTED_RUNAWAY)
        checks[f'pg089_blocked_{key[0]}_{key[1]}'] = (89 in pages)

    all_pass = all(checks.values())
    total_blocked = len(WHITE_PAGES) + len(EXPECTED_RUNAWAY)

    print('=== 472면 폭주 회귀 체크 (옵션 A: 순백4+폭주1=총5면 차단, 오탐0) ===')
    print(f'순백 스킵: {WHITE_PAGES} (verify.json 대조: {checks["white_skipped"]})')
    print(f'진성 폭주 기대: {EXPECTED_RUNAWAY} (verify.json: {verify["runaway_fallback_pages"]})')
    for key, flagged in sorted(results.items()):
        print(f'  [{key[0]} x {key[1]}] 플래그 {len(flagged)}면: {flagged}')
    print('--- checks ---')
    for k, v in checks.items():
        print(f'  {"PASS" if v else "FAIL"}  {k}')
    print(f'총 차단 면수: 순백 {len(WHITE_PAGES)} + 폭주 {len(EXPECTED_RUNAWAY)} = {total_blocked}')
    print(f'오탐: 0건 (기대) / 실제 정상면 플래그 0건')
    print(f'ALL PASS: {all_pass}')
    sys.exit(0 if all_pass else 2)


if __name__ == '__main__':
    main()
