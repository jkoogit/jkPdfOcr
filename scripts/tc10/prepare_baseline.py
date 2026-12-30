# -*- coding: utf-8 -*-
"""
TC10 준비 스크립트 — 베이스라인 추출 + 커버리지 메트릭 보정
================================================================
1) CZUR OCR 출력물(베이스라인) 1~30면 텍스트 추출
2) TC8-03(jkub) 출력물 1~30면 텍스트 추출
3) 커버리지 메트릭 변형 시도 → TC8 평균 57.29% 재현 여부 확인
"""
import sys
import json
import re
import difflib
import os

sys.stdout.reconfigure(encoding='utf-8')

from pypdf import PdfReader

BASE_DIR = r'D:\dev\resource\pdf-ocr\res_ocr_czur'
BASELINE_PDF = os.path.join(BASE_DIR, '그냥Postgres_vnxㅁOcr.pdf')
TC8_03_PDF = os.path.join(BASE_DIR, 'TC8.30페이지', '261229.TC8-03.ocr_jkub.그냥Postgres_vnxㅁ.pdf')
OUT_DIR = r'D:\dev\resource\pdf-ocr\res_ocr_tesseract'
PAGES = list(range(1, 31))  # 1~30면 (0-based: 0~29)

TARGET_AVG = 57.29  # TC8-03 평균 커버리지 (재현 목표)


def normalize_ws(text):
    """모든 공백 제거"""
    return re.sub(r'\s+', '', text)


def normalize_ws_punct(text):
    """공백 + 구두점 제거"""
    t = re.sub(r'\s+', '', text)
    return re.sub(r'[^\w가-힣]', '', t)


def coverage_seqmatch_recall(baseline, test):
    """변형 A: 공백제거 + SequenceMatcher 매칭블록 recall (M/len(b))"""
    b = normalize_ws(baseline)
    t = normalize_ws(test)
    if not b:
        return 0.0
    sm = difflib.SequenceMatcher(None, b, t, autojunk=False)
    matched = sum(block.size for block in sm.get_matching_blocks())
    return matched / len(b) * 100.0


def coverage_seqmatch_ratio(baseline, test):
    """변형 B: 공백제거 + SequenceMatcher ratio (2M/(len(b)+len(t)))"""
    b = normalize_ws(baseline)
    t = normalize_ws(test)
    if not b:
        return 0.0
    return difflib.SequenceMatcher(None, b, t, autojunk=False).ratio() * 100.0


def coverage_punct_recall(baseline, test):
    """변형 C: 공백+구두점 제거 + recall"""
    b = normalize_ws_punct(baseline)
    t = normalize_ws_punct(test)
    if not b:
        return 0.0
    sm = difflib.SequenceMatcher(None, b, t, autojunk=False)
    matched = sum(block.size for block in sm.get_matching_blocks())
    return matched / len(b) * 100.0


def coverage_bigram_recall(baseline, test):
    """변형 D: 공백제거 + 문자 bigram recall"""
    b = normalize_ws(baseline)
    t = normalize_ws(test)
    if len(b) < 2:
        return 0.0 if not b else 100.0
    b_grams = set(b[i:i+2] for i in range(len(b) - 1))
    t_grams = set(t[i:i+2] for i in range(len(t) - 1))
    if not b_grams:
        return 0.0
    return len(b_grams & t_grams) / len(b_grams) * 100.0


def main():
    os.makedirs(OUT_DIR, exist_ok=True)

    print('=== 1) 베이스라인(CZUR) 1~30면 텍스트 추출 ===')
    base_reader = PdfReader(BASELINE_PDF)
    baseline_texts = []
    for i in PAGES:
        page = base_reader.pages[i - 1]
        txt = page.extract_text() or ''
        baseline_texts.append(txt)
        if i <= 3 or i == 30:
            print(f'  p{i:02d}: {len(txt)}자')
    total_b = sum(len(t) for t in baseline_texts)
    print(f'  합계: {total_b}자 (30면)')

    # 베이스라인 저장 (재사용)
    with open(os.path.join(OUT_DIR, 'baseline_pages_1_30.json'), 'w', encoding='utf-8') as f:
        json.dump(baseline_texts, f, ensure_ascii=False, indent=1)
    print(f'  저장: baseline_pages_1_30.json')

    print()
    print('=== 2) TC8-03(jkub) 출력물 1~30면 텍스트 추출 ===')
    tc8_reader = PdfReader(TC8_03_PDF)
    tc8_texts = []
    for i in PAGES:
        page = tc8_reader.pages[i - 1]
        txt = page.extract_text() or ''
        tc8_texts.append(txt)
    total_t = sum(len(t) for t in tc8_texts)
    print(f'  합계: {total_t}자 (30면)')

    print()
    print('=== 3) 메트릭 보정 — TC8-03 평균 커버리지 재현 (목표 57.29%) ===')
    metrics = {
        'A: ws제거+recall': coverage_seqmatch_recall,
        'B: ws제거+ratio': coverage_seqmatch_ratio,
        'C: ws+구두점제거+recall': coverage_punct_recall,
        'D: bigram recall': coverage_bigram_recall,
    }
    results = {}
    for name, fn in metrics.items():
        per_page = [fn(b, t) for b, t in zip(baseline_texts, tc8_texts)]
        avg = sum(per_page) / len(per_page)
        results[name] = {'avg': round(avg, 2), 'per_page': [round(x, 2) for x in per_page]}
        print(f'  {name}: 평균 {avg:.2f}%  (목표 {TARGET_AVG}%, 오차 {avg - TARGET_AVG:+.2f})')

    # TC8 원본 page_coverages와 비교 (변형 A 기준)
    with open(os.path.join(BASE_DIR, 'TC8.30페이지', '261229.TC8.recognition_summary.json'), encoding='utf-8') as f:
        tc8_summary = json.load(f)
    tc8_orig = tc8_summary['results']['TC8-03']['page_coverages']
    print()
    print('=== 4) 면별 대조 (원본 TC8 vs 변형 A) ===')
    print('  면  원본TC8   변형A    차이')
    for idx, (orig, mine) in enumerate(zip(tc8_orig, results['A: ws제거+recall']['per_page']), 1):
        diff = mine - orig
        mark = ' <<' if abs(diff) > 10 else ''
        print(f'  {idx:02d}  {orig:6.2f}  {mine:6.2f}  {diff:+6.2f}{mark}')

    with open(os.path.join(OUT_DIR, 'metric_calibration.json'), 'w', encoding='utf-8') as f:
        json.dump({'target_avg': TARGET_AVG, 'variants': results,
                   'tc8_original_per_page': tc8_orig}, f, ensure_ascii=False, indent=1)
    print()
    print(f'보정 결과 저장: {OUT_DIR}\\metric_calibration.json')


if __name__ == '__main__':
    main()
