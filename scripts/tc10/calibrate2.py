# -*- coding: utf-8 -*-
"""
TC10 메트릭 보정 2차 — 토큰/라인 수준 메트릭 시도
TC8 원본 57.29%에 가까운 메트릭 탐색
"""
import sys
import json
import re
import difflib
import os

sys.stdout.reconfigure(encoding='utf-8')

OUT_DIR = r'D:\dev\resource\pdf-ocr\res_ocr_tesseract'
BASE_DIR = r'D:\dev\resource\pdf-ocr\res_ocr_czur'
TARGET_AVG = 57.29


def load_texts():
    with open(os.path.join(OUT_DIR, 'baseline_pages_1_30.json'), encoding='utf-8') as f:
        baseline = json.load(f)
    from pypdf import PdfReader
    tc8 = PdfReader(os.path.join(BASE_DIR, 'TC8.30페이지', '261229.TC8-03.ocr_jkub.그냥Postgres_vnxㅁ.pdf'))
    tc8_texts = [(tc8.pages[i].extract_text() or '') for i in range(30)]
    return baseline, tc8_texts


def token_exact_recall(baseline, test):
    """E1: 공백기준 토크나이즈 + 완전일치 recall"""
    b_tokens = baseline.split()
    if not b_tokens:
        return 0.0
    t_set = set(test.split())
    matched = sum(1 for tok in b_tokens if tok in t_set)
    return matched / len(b_tokens) * 100.0


def token_fuzzy_recall(baseline, test, threshold=0.6):
    """E2: 토크나이즈 + 퍼지일치(ratio>=threshold) recall"""
    b_tokens = baseline.split()
    if not b_tokens:
        return 0.0
    t_tokens = test.split()
    matched = 0
    for bt in b_tokens:
        best = 0.0
        for tt in t_tokens:
            r = difflib.SequenceMatcher(None, bt, tt).ratio()
            if r > best:
                best = r
                if best >= 1.0:
                    break
        if best >= threshold:
            matched += 1
    return matched / len(b_tokens) * 100.0


def line_coverage(baseline, test, threshold=0.5):
    """F: 라인 수준 — 베이스라인 라인 중 test에 유사라인(>=threshold) 존재 비율"""
    b_lines = [l.strip() for l in baseline.split('\n') if l.strip()]
    if not b_lines:
        return 0.0
    t_lines = [l.strip() for l in test.split('\n') if l.strip()]
    matched = 0
    for bl in b_lines:
        best = 0.0
        for tl in t_lines:
            r = difflib.SequenceMatcher(None, bl, tl).ratio()
            if r > best:
                best = r
                if best >= 1.0:
                    break
        if best >= threshold:
            matched += 1
    return matched / len(b_lines) * 100.0


def char_ngram_recall(baseline, test, n=4):
    """G: 공백제거 + n-gram recall (정확 부분문자열)"""
    b = re.sub(r'\s+', '', baseline)
    t = re.sub(r'\s+', '', test)
    if len(b) < n:
        return 0.0
    b_grams = set(b[i:i+n] for i in range(len(b) - n + 1))
    t_grams = set(t[i:i+n] for i in range(len(t) - n + 1))
    return len(b_grams & t_grams) / len(b_grams) * 100.0


def main():
    baseline, tc8_texts = load_texts()

    with open(os.path.join(BASE_DIR, 'TC8.30페이지', '261229.TC8.recognition_summary.json'), encoding='utf-8') as f:
        tc8_orig = json.load(f)['results']['TC8-03']['page_coverages']

    metrics = {
        'E1: 토큰완전일치 recall': token_exact_recall,
        'E2: 토큰퍼지(0.6) recall': token_fuzzy_recall,
        'F: 라인(0.5) 커버리지': line_coverage,
        'G: 4-gram recall': lambda b, t: char_ngram_recall(b, t, 4),
        'G2: 3-gram recall': lambda b, t: char_ngram_recall(b, t, 3),
        'G3: 6-gram recall': lambda b, t: char_ngram_recall(b, t, 6),
    }

    print(f'{"메트릭":<28} {"평균":>7} {"오차":>8} {"면별상관계산"}')
    for name, fn in metrics.items():
        per_page = [fn(b, t) for b, t in zip(baseline, tc8_texts)]
        avg = sum(per_page) / len(per_page)
        # 원본과의 상관계수 + 평균절대오차
        diffs = [abs(m - o) for m, o in zip(per_page, tc8_orig)]
        mae = sum(diffs) / len(diffs)
        print(f'{name:<28} {avg:7.2f} {avg-TARGET_AVG:+8.2f} MAE={mae:6.2f}')
        # 면별 대조 출력 (상위 3개 메트릭만)
        if name in ('E1: 토큰완전일치 recall', 'F: 라인(0.5) 커버리지', 'G: 4-gram recall'):
            print('   면별: ' + ' '.join(f'{m:.0f}' for m in per_page[:15]))
    print()
    print('원본 TC8: ' + ' '.join(f'{o:.0f}' for o in tc8_orig[:15]))


if __name__ == '__main__':
    main()
