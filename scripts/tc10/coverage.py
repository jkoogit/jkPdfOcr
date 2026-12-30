# -*- coding: utf-8 -*-
"""
TC10 커버리지 측정 — E1 토큰완전일치 recall (TC8 보정 완료 메트릭)
사용법: python coverage.py <TC폴더명> [출력라벨]
예: python coverage.py TC10-S1 "Tesseract raw"
"""
import sys
import os
import json
import glob

sys.stdout.reconfigure(encoding='utf-8')

OUT_DIR = r'D:\dev\resource\pdf-ocr\res_ocr_tesseract'
BASE_DIR = r'D:\dev\resource\pdf-ocr\res_ocr_czur'


def token_exact_recall(baseline, test):
    """E1: 공백기준 토크나이즈 + 완전일치 recall (TC8 원메트릭 — 보정 검증: MAE 1.60)"""
    b_tokens = baseline.split()
    if not b_tokens:
        return 0.0
    t_set = set(test.split())
    matched = sum(1 for tok in b_tokens if tok in t_set)
    return matched / len(b_tokens) * 100.0


def load_baseline():
    with open(os.path.join(OUT_DIR, 'baseline_pages_1_30.json'), encoding='utf-8') as f:
        return json.load(f)


def measure_tc_folder(folder, label):
    """TC10-S1 스타일: 면별 .txt 파일"""
    baseline = load_baseline()
    per_page = []
    for i in range(1, 31):
        txt_path = os.path.join(OUT_DIR, folder, f'pg_{i:03d}.txt')
        if os.path.exists(txt_path):
            with open(txt_path, encoding='utf-8') as f:
                test = f.read()
        else:
            test = ''
        per_page.append(round(token_exact_recall(baseline[i - 1], test), 2))
    avg = sum(per_page) / len(per_page)
    return {'label': label, 'avg': round(avg, 2), 'per_page': per_page}


def measure_json_folder(folder, label):
    """TC10-S2 스타일: ocr_texts.json (면별 텍스트 리스트)"""
    baseline = load_baseline()
    with open(os.path.join(OUT_DIR, folder, 'ocr_texts.json'), encoding='utf-8') as f:
        texts = json.load(f)
    per_page = []
    for i in range(len(baseline)):
        test = texts[i] if i < len(texts) else ''
        per_page.append(round(token_exact_recall(baseline[i], test), 2))
    avg = sum(per_page) / len(per_page)
    return {'label': label, 'avg': round(avg, 2), 'per_page': per_page}


def main():
    folder = sys.argv[1] if len(sys.argv) > 1 else 'TC10-S1'
    label = sys.argv[2] if len(sys.argv) > 2 else folder

    if os.path.exists(os.path.join(OUT_DIR, folder, 'ocr_texts.json')):
        result = measure_json_folder(folder, label)
    else:
        result = measure_tc_folder(folder, label)

    # TC8 원본 비교 기준선
    with open(os.path.join(BASE_DIR, 'TC8.30페이지', '261229.TC8.recognition_summary.json'), encoding='utf-8') as f:
        tc8 = json.load(f)['results']

    print(f'=== {result["label"]} ({folder}) ===')
    print(f'평균 커버리지: {result["avg"]:.2f}%')
    print(f'면별: {result["per_page"]}')
    print()
    print('비교 기준 (TC8 원본, 동일 메트릭 아님 주의):')
    for k in ['TC8-01', 'TC8-02', 'TC8-03', 'TC8-04']:
        print(f'  {k}: {tc8[k]["avg_coverage"]:.2f}%')
    print(f'  (TC8-03 jkub = 57.29% — E1 메트릭 재현값 58.65%, MAE 1.60)')

    # 결과 저장
    out_path = os.path.join(OUT_DIR, f'coverage_{folder}.json')
    with open(out_path, 'w', encoding='utf-8') as f:
        json.dump(result, f, ensure_ascii=False, indent=1)
    print(f'저장: {out_path}')


if __name__ == '__main__':
    main()
