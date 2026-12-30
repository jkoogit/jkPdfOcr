# -*- coding: utf-8 -*-
"""TC10 한글 공백 소실 근본원인 진단 — Tesseract HOCR vs OCRmyPDF 텍스트레이어"""
import sys
import re

sys.stdout.reconfigure(encoding='utf-8')

with open(r'C:\Users\jkoog\AppData\Local\Temp\tc10_hocr_p2.hocr', 'rb') as f:
    raw = f.read()
hocr = raw.decode('utf-8', errors='replace')

# ocrx_word span 단위 추출
words = re.findall(r"ocrx_word'[^>]*>([^<]+)<", hocr)
print('ocrx_word 수:', len(words))
print('처음 30단어:', words[:30])
print()

joined = ' '.join(words)
print('데니스 마그다 (공백) 포함:', '데니스 마그다' in joined)
print('데니스마그다 (붙임) 포함:', '데니스마그다' in joined)
print('단어에 데니스 존재:', any('데니스' in w for w in words))
print('단어에 마그다 존재:', any('마그다' in w for w in words))
print()

# ocrx_line 단위 확인 (라인 수준 공백)
lines = re.findall(r"ocrx_line'[^>]*>(.*?)</span>", hocr, re.DOTALL)
print('ocrx_line 수:', len(lines))
if lines:
    # 첫 라인의 단어 구조
    first_line_words = re.findall(r"ocrx_word'[^>]*>([^<]+)<", lines[0])
    print('첫 라인 단어:', first_line_words[:15])