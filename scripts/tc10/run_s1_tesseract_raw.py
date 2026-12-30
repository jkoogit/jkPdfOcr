# -*- coding: utf-8 -*-
"""
TC10-S1: Tesseract 5.5.6 raw (kor+eng, 전처리 없음) 30면 OCR
================================================================
- 입력: D:\dev\resource\pdf-ocr\req_image\그냥Postgres_vnxㅁOcr\그냥pg_001~030.jpg
- 출력: res_ocr_tesseract\TC10-S1\ (면별 txt + timing.json)
- 메트릭: E1 토큰완전일치 recall (TC8 보정 완료 — 57.29% 재현 검증됨)
"""
import sys
import os
import json
import time
import subprocess

sys.stdout.reconfigure(encoding='utf-8')

IMG_DIR = r'D:\dev\resource\pdf-ocr\req_image\그냥Postgres_vnxㅁOcr'
OUT_DIR = r'D:\dev\resource\pdf-ocr\res_ocr_tesseract\TC10-S1'
TESSERACT = r'C:\Program Files\Tesseract-OCR\tesseract.exe'
TESSDATA = r'C:\Program Files\Tesseract-OCR\tessdata'
PAGES = list(range(1, 31))

os.makedirs(OUT_DIR, exist_ok=True)

results = []
total_start = time.time()

for i in PAGES:
    img = os.path.join(IMG_DIR, f'그냥pg_{i:03d}.jpg')
    if not os.path.exists(img):
        print(f'p{i:02d}: SKIP (이미지 없음)')
        continue
    out_base = os.path.join(OUT_DIR, f'pg_{i:03d}')
    t0 = time.time()
    proc = subprocess.run(
        [TESSERACT, img, out_base, '-l', 'kor+eng', '--tessdata-dir', TESSDATA],
        capture_output=True, text=True, timeout=300
    )
    elapsed = time.time() - t0
    txt_path = out_base + '.txt'
    txt_len = os.path.getsize(txt_path) if os.path.exists(txt_path) else 0
    results.append({'page': i, 'seconds': round(elapsed, 1), 'text_chars': txt_len,
                    'exit': proc.returncode})
    print(f'p{i:02d}: {elapsed:.1f}s, {txt_len}자, exit={proc.returncode}', flush=True)

total_elapsed = time.time() - total_start
summary = {
    'test': 'TC10-S1',
    'engine': 'Tesseract 5.5.6 (kor+eng, raw)',
    'pages': len(results),
    'total_seconds': round(total_elapsed, 1),
    'avg_seconds_per_page': round(total_elapsed / max(len(results), 1), 1),
    'per_page': results,
}
with open(os.path.join(OUT_DIR, 'timing.json'), 'w', encoding='utf-8') as f:
    json.dump(summary, f, ensure_ascii=False, indent=1)

print()
print(f'=== TC10-S1 완료: {len(results)}면, 총 {total_elapsed:.0f}s, 평균 {summary["avg_seconds_per_page"]}s/면 ===')
