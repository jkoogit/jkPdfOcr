# -*- coding: utf-8 -*-
"""TC10 결과 통합 — 리포트용 비교표 데이터 생성"""
import sys
import os
import json

sys.stdout.reconfigure(encoding='utf-8')

OUT = r'D:\dev\resource\pdf-ocr\res_ocr_tesseract'
BASE = r'D:\dev\resource\pdf-ocr\res_ocr_czur'

# TC8 원본
with open(os.path.join(BASE, 'TC8.30페이지', '261229.TC8.recognition_summary.json'), encoding='utf-8') as f:
    tc8 = json.load(f)['results']

# 메트릭 보정
with open(os.path.join(OUT, 'metric_calibration.json'), encoding='utf-8') as f:
    cal = json.load(f)

# TC10 커버리지
tc10 = {}
for folder in ['TC10-S1', 'TC10-S2', 'TC10-S2c', 'TC10-S3a', 'TC10-S3b']:
    p = os.path.join(OUT, f'coverage_{folder}.json')
    if os.path.exists(p):
        with open(p, encoding='utf-8') as f:
            tc10[folder] = json.load(f)

# 타이밍
timing = {}
for fname in ['TC10-S1/timing.json', 'TC10-S3_timing.json']:
    p = os.path.join(OUT, fname)
    if os.path.exists(p):
        with open(p, encoding='utf-8') as fh:
            timing[fname] = json.load(fh)
for folder in ['TC10-S2', 'TC10-S2c']:
    p = os.path.join(OUT, folder, 'timing.json')
    if os.path.exists(p):
        with open(p, encoding='utf-8') as f:
            timing[folder] = json.load(f)

print('=== TC8 원본 (구 메트릭) ===')
for k in ['TC8-01', 'TC8-02', 'TC8-03', 'TC8-04']:
    print(f'  {k}: {tc8[k]["avg_coverage"]}%')

print()
print('=== 메트릭 보정 (E1 재현) ===')
print(f'  TC8-03 목표: {cal["target_avg"]}%')
for name, v in cal['variants'].items():
    print(f'  {name}: {v["avg"]}%')

print()
print('=== TC10 커버리지 (E1 메트릭) ===')
for folder, d in tc10.items():
    print(f'  {folder} ({d.get("label","")}): {d["avg"]}%')

print()
print('=== TC10 타이밍 ===')
for k, v in timing.items():
    if 'avg_seconds_per_page' in v:
        print(f'  {k}: {v["avg_seconds_per_page"]}s/면, 총 {v.get("total_seconds","?")}s')
    elif 'variants' in v:
        for vk, vv in v['variants'].items():
            print(f'  {k}/{vk}: {vv["avg_seconds_per_page"]}s/면')

# 통합 JSON 저장
summary = {
    'tc8_original': {k: tc8[k]['avg_coverage'] for k in ['TC8-01', 'TC8-02', 'TC8-03', 'TC8-04']},
    'metric_calibration': {name: v['avg'] for name, v in cal['variants'].items()},
    'tc10_coverage': {f: d['avg'] for f, d in tc10.items()},
    'tc10_timing': {k: v.get('avg_seconds_per_page') for k, v in timing.items() if 'avg_seconds_per_page' in v},
}
with open(os.path.join(OUT, 'TC10_summary.json'), 'w', encoding='utf-8') as f:
    json.dump(summary, f, ensure_ascii=False, indent=1)
print()
print('저장: TC10_summary.json')