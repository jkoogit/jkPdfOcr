# -*- coding: utf-8 -*-
"""TC11 goldset12 엔진별 정확도 비교 + PepperOCR-VL 모델 확인"""
import sys
import os
import json
import re

sys.stdout.reconfigure(encoding='utf-8')

G = r'D:\dev\resource\pdf-ocr\res_ocr_tc11\goldset12'
TC11 = r'D:\dev\resource\pdf-ocr\tc11'

print('=== goldset12 엔진별 정확도 (12면 gold set, CER 낮을수록 좋음) ===')
print(f'{"엔진":18} {"CER macro":>10} {"CER micro":>10} {"WER macro":>10} {"정확도(macro CER 기준)":>22}')
rows = []
for eng in ['PepperOCR-VL', 'CZUR-pdf', 'TC9-jkub', 'RapidOCR', 'OCRIA-nano', 'Tesseract']:
    p = os.path.join(G, f'eval_{eng}.json')
    if os.path.exists(p):
        with open(p, encoding='utf-8') as f:
            d = json.load(f)
        ma = d.get('macro_avg', {})
        mi = d.get('micro_total', {})
        cer_m = ma.get('cer_raw')
        cer_mi = mi.get('cer_raw')
        wer_m = ma.get('wer')
        acc = f'{100 - cer_m:.1f}%' if cer_m is not None else '?'
        rows.append((eng, cer_m, cer_mi, wer_m, acc))
        print(f'{eng:18} {cer_m:>10} {cer_mi:>10} {wer_m:>10} {acc:>22}')

# PepperOCR-VL 모델 확인 (로그/스크립트에서)
print()
print('=== PepperOCR-VL 엔진 확인 ===')
# orchestrator 로그
log_dir = os.path.join(TC11, 'goldset12', 'logs')
if os.path.isdir(log_dir):
    for lf in os.listdir(log_dir):
        if 'orchestrator_stdout' in lf and lf.endswith('.log'):
            with open(os.path.join(log_dir, lf), encoding='utf-8', errors='replace') as f:
                content = f.read()
            # 모델명/model 검색
            for line in content.split('\n'):
                if re.search(r'model|gguf|llama|server|Pepper|VL|qwen|gemma|mistral', line, re.IGNORECASE):
                    print(f'  [{lf}] {line.strip()[:160]}')
            break

# run_pepperocr.ps1에서 모델 확인
ps1 = os.path.join(TC11, 'run_pepperocr.ps1')
if os.path.exists(ps1):
    with open(ps1, encoding='utf-8', errors='replace') as f:
        ps = f.read()
    print()
    print('--- run_pepperocr.ps1 핵심 (모델/server 설정) ---')
    for line in ps.split('\n'):
        if re.search(r'model|gguf|llama-server|--model|port|8080|api|url|Pepper', line, re.IGNORECASE):
            print(f'  {line.strip()[:160]}')