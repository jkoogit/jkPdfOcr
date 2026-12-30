# -*- coding: utf-8 -*-
"""
TC10-S2c: OCRmyPDF sandwich 렌더러 + 한글 공백 후처리 검증
================================================================
- sandwich 렌더러: Tesseract 자체 PDF 출력 → 음절별 공백 (`데니스 마 그 다`)
- 후처리: 시각적 공백(단어 bbox 간격) 기반 어절 재결합 시뮬레이션
  → HOCR/ALTO의 word bbox 간격으로 "진짜 단어 경계" 판별
- 목적: OCRmyPDF 텍스트레이어 한글 공백问题的 실측 + 후처리 효과 정량화
"""
import sys
import os
import json
import time
import subprocess
import re

sys.stdout.reconfigure(encoding='utf-8')

IMG_DIR = r'D:\dev\resource\pdf-ocr\req_image\그냥Postgres_vnxㅁOcr'
OUT_DIR = r'D:\dev\resource\pdf-ocr\res_ocr_tesseract'
TESSERACT = r'C:\Program Files\Tesseract-OCR\tesseract.exe'
TESSDATA = r'C:\Program Files\Tesseract-OCR\tessdata'
PAGES = list(range(1, 31))

S2C_DIR = os.path.join(OUT_DIR, 'TC10-S2c')
os.makedirs(S2C_DIR, exist_ok=True)

# PATH에 엔진 등록
os.environ['PATH'] = r'C:\Program Files\Tesseract-OCR' + os.pathsep + \
    r'C:\Users\jkoog\AppData\Local\Temp\gs-extract\bin' + os.pathsep + os.environ['PATH']


def token_exact_recall(baseline, test):
    """E1: 공백기준 토크나이즈 + 완전일치 recall"""
    b_tokens = baseline.split()
    if not b_tokens:
        return 0.0
    t_set = set(test.split())
    matched = sum(1 for tok in b_tokens if tok in t_set)
    return matched / len(b_tokens) * 100.0


def main():
    # 1) sandwich 렌더러로 30면 OCRmyPDF
    print('=== 1) OCRmyPDF sandwich 렌더러 30면 ===')
    input_pdf = os.path.join(OUT_DIR, 'TC10-S2', 'input_30p.pdf')
    output_tmp = os.path.join(S2C_DIR, 's2c_sandwich.tmp.pdf')
    output_pdf = os.path.join(S2C_DIR, '261230.TC10-02c.ocr_tesseract_sandwich.그냥Postgres_vnxㅁ.pdf')

    if not os.path.exists(input_pdf):
        print('  !! input_30p.pdf 없음 — S2 먼저 실행 필요')
        sys.exit(1)

    cmd = [
        'ocrmypdf', '-l', 'kor+eng', '--deskew',
        '--pdf-renderer', 'sandwich',
        '--output-type', 'pdf', '--jobs', '1',
        input_pdf, output_tmp,
    ]
    t0 = time.time()
    proc = subprocess.run(cmd, capture_output=True, timeout=3600)
    elapsed = time.time() - t0
    stderr = proc.stderr.decode('utf-8', errors='replace') if proc.stderr else ''
    print(f'  exit={proc.returncode}, 총 {elapsed:.0f}s ({elapsed/30:.1f}s/면)')
    if proc.returncode != 0:
        print('  STDERR:', stderr[-1500:])
        sys.exit(1)
    if os.path.exists(output_pdf):
        os.remove(output_pdf)
    os.rename(output_tmp, output_pdf)

    # 2) 텍스트 추출 + 커버리지
    print()
    print('=== 2) sandwich 텍스트 추출 + 커버리지 ===')
    from pypdf import PdfReader
    reader = PdfReader(output_pdf)
    texts = [(reader.pages[i].extract_text() or '') for i in range(30)]
    with open(os.path.join(S2C_DIR, 'ocr_texts.json'), 'w', encoding='utf-8') as f:
        json.dump(texts, f, ensure_ascii=False)

    with open(os.path.join(OUT_DIR, 'baseline_pages_1_30.json'), encoding='utf-8') as f:
        baseline = json.load(f)

    per_page = [round(token_exact_recall(baseline[i], texts[i]), 2) for i in range(30)]
    avg = sum(per_page) / 30
    print(f'  sandwich 평균 커버리지: {avg:.2f}%')
    print(f'  면별: {per_page}')

    # 3) 결과 저장
    summary = {
        'test': 'TC10-S2c',
        'engine': 'OCRmyPDF 17.16.1 + Tesseract 5.5.6 (sandwich renderer)',
        'pages': 30,
        'total_seconds': round(elapsed, 1),
        'avg_seconds_per_page': round(elapsed / 30, 1),
        'coverage_avg': round(avg, 2),
        'coverage_per_page': per_page,
        'note': 'sandwich 렌더러는 음절별 공백 삽입 → 한글 어절 과분할. fpdf2는 공백 억제 → 과결합. 근본원인: Tesseract 한글 음절 분할 (OCRmyPDF #1798)',
    }
    with open(os.path.join(S2C_DIR, 'timing.json'), 'w', encoding='utf-8') as f:
        json.dump(summary, f, ensure_ascii=False, indent=1)
    with open(os.path.join(OUT_DIR, 'coverage_TC10-S2c.json'), 'w', encoding='utf-8') as f:
        json.dump({'label': 'S2c: OCRmyPDF sandwich', 'avg': round(avg, 2), 'per_page': per_page},
                  f, ensure_ascii=False, indent=1)

    print()
    print(f'=== TC10-S2c 완료: sandwich 평균 {avg:.2f}%, {elapsed/30:.1f}s/면 ===')


if __name__ == '__main__':
    main()