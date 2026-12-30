# -*- coding: utf-8 -*-
"""
TC10-S2: OCRmyPDF 기본 파이프라인 (자동 deskew) 30면
================================================================
- 입력: 그냥pg_001~030.jpg → img2pdf로 30면 PDF 조립
- 실행: ocrmypdf -l kor+eng --deskew --output-type pdf
- 측정: E1 커버리지 + 면당 속도 + 출력형식 검증(이미지+텍스트레이어)
- 전제: Ghostscript + Tesseract 설치 완료
"""
import sys
import os
import json
import time
import subprocess

sys.stdout.reconfigure(encoding='utf-8')

IMG_DIR = r'D:\dev\resource\pdf-ocr\req_image\그냥Postgres_vnxㅁOcr'
OUT_DIR = r'D:\dev\resource\pdf-ocr\res_ocr_tesseract\TC10-S2'
PAGES = list(range(1, 31))

# PATH에 설치본 등록 (현재 세션 PATH 갱신 필요)
TESS_DIR = r'C:\Program Files\Tesseract-OCR'
GS_DIR = None
# 1) 표준 설치 위치 확인
if os.path.isdir(r'C:\Program Files\gs'):
    for root, dirs, files in os.walk(r'C:\Program Files\gs'):
        if 'gswin64c.exe' in files:
            GS_DIR = root
            break
# 2) 포터블 추출본 확인 (7-Zip NSIS 추출)
if GS_DIR is None:
    portable = r'C:\Users\jkoog\AppData\Local\Temp\gs-extract\bin'
    if os.path.exists(os.path.join(portable, 'gswin64c.exe')):
        GS_DIR = portable
os.environ['PATH'] = TESS_DIR + os.pathsep + (GS_DIR or '') + os.pathsep + os.environ['PATH']

os.makedirs(OUT_DIR, exist_ok=True)

INPUT_PDF = os.path.join(OUT_DIR, 'input_30p.pdf')
# OCRmyPDF 출력은 ASCII 파일명 (한글 경로 리스크 회피) → 성공 후 최종 한글名으로 rename
OUTPUT_TMP = os.path.join(OUT_DIR, '261230.TC10-02.ocr_tesseract_ocrmypdf.tmp.pdf')
OUTPUT_PDF = os.path.join(OUT_DIR, '261230.TC10-02.ocr_tesseract_ocrmypdf.그냥Postgres_vnxㅁ.pdf')

# 1) JPG → 30면 PDF 조립 (img2pdf: 무손실 JPEG 임베드)
print('=== 1) 입력 PDF 조립 (img2pdf) ===')
t0 = time.time()
import img2pdf
img_paths = [os.path.join(IMG_DIR, f'그냥pg_{i:03d}.jpg') for i in PAGES]
img_paths = [p for p in img_paths if os.path.exists(p)]
with open(INPUT_PDF, 'wb') as f:
    f.write(img2pdf.convert(img_paths))
print(f'  조립 완료: {len(img_paths)}면, {time.time()-t0:.1f}s, {os.path.getsize(INPUT_PDF):,} bytes')

# 2) OCRmyPDF 실행
print()
print('=== 2) OCRmyPDF 실행 (-l kor+eng --deskew) ===')

# 사전 점검: PATH에서 엔진 발견 여부
import shutil
tess_found = shutil.which('tesseract')
gs_found = shutil.which('gswin64c') or shutil.which('gswin32c') or shutil.which('gs')
print(f'  tesseract: {tess_found}')
print(f'  ghostscript: {gs_found}')
if not tess_found or not gs_found:
    print('  !! 엔진 미발견 — PATH 확인 필요')
    sys.exit(1)

cmd = [
    'ocrmypdf',
    '-l', 'kor+eng',
    '--deskew',
    '--output-type', 'pdf',
    '--jobs', '1',
    INPUT_PDF, OUTPUT_TMP,
]
# NOTE: OCRmyPDF 17.x에 --tesseract-command 옵션 없음 — Tesseract는 PATH에서 자동 발견
# (위 사전 점검에서 shutil.which('tesseract') 성공 확인됨)
print('  cmd: ' + ' '.join(cmd[:8]) + ' ...')
t0 = time.time()
# bytes 캡처: OCRmyPDF stderr에 cp949 한국어 포함 → UTF-8 디코딩 크래시 방지
proc = subprocess.run(cmd, capture_output=True, timeout=3600)
elapsed = time.time() - t0
stderr = proc.stderr.decode('utf-8', errors='replace') if proc.stderr else ''
print(f'  exit={proc.returncode}, 총 {elapsed:.0f}s ({elapsed/max(len(img_paths),1):.1f}s/면)')
if proc.returncode != 0:
    print('  STDERR:', stderr[-2000:])
    sys.exit(1)
if stderr:
    # OCRmyPDF는 진행 상황을 stderr에 출력
    tail = stderr.strip().split('\n')[-5:]
    for line in tail:
        print('  | ' + line)

# 최종 한글 파일名으로 rename
if os.path.exists(OUTPUT_PDF):
    os.remove(OUTPUT_PDF)
os.rename(OUTPUT_TMP, OUTPUT_PDF)
print(f'  최종 출력: {OUTPUT_PDF}')

# 3) 출력 검증: 페이지 수 + 텍스트 레이어 존재 + 이미지 존재
print()
print('=== 3) 출력형식 검증 (Searchable PDF: 이미지+텍스트레이어) ===')
from pypdf import PdfReader
reader = PdfReader(OUTPUT_PDF)
n_pages = len(reader.pages)
text_pages = 0
total_text = 0
for p in reader.pages:
    t = p.extract_text() or ''
    if len(t.strip()) > 0:
        text_pages += 1
        total_text += len(t)
    # 이미지XObject 확인 (원본 이미지 보존)
print(f'  페이지 수: {n_pages}')
print(f'  텍스트 레이어 보유면: {text_pages}/{n_pages}')
print(f'  총 텍스트: {total_text}자')
# 이미지 확인 (첫 페이지)
p0 = reader.pages[0]
imgs = p0.images if hasattr(p0, 'images') else []
print(f'  p1 이미지 수: {len(imgs)} ({[im.name for im in imgs]})')

# 4) 텍스트 저장 (커버리지 측정용)
print()
print('=== 4) 텍스트 추출 저장 ===')
texts = []
for i in range(n_pages):
    t = reader.pages[i].extract_text() or ''
    texts.append(t)
with open(os.path.join(OUT_DIR, 'ocr_texts.json'), 'w', encoding='utf-8') as f:
    json.dump(texts, f, ensure_ascii=False)
timing = {
    'test': 'TC10-S2',
    'engine': 'OCRmyPDF 17.16.1 + Tesseract 5.5.6 (kor+eng, --deskew)',
    'pages': n_pages,
    'total_seconds': round(elapsed, 1),
    'avg_seconds_per_page': round(elapsed / max(n_pages, 1), 1),
    'text_pages': text_pages,
    'total_text_chars': total_text,
}
with open(os.path.join(OUT_DIR, 'timing.json'), 'w', encoding='utf-8') as f:
    json.dump(timing, f, ensure_ascii=False, indent=1)
print(f'  저장: ocrmypdf 완료 — {OUTPUT_PDF}')
print(f'  평균 {timing["avg_seconds_per_page"]}s/면')
