# -*- coding: utf-8 -*-
"""리포트에서 한자(CJK Unified Ideographs) 잔여물 검사 — 순수 한글 리포트 유지"""
import sys
import re

sys.stdout.reconfigure(encoding='utf-8')

path = sys.argv[1] if len(sys.argv) > 1 else r'D:\dev\repository\git.jkoogit\jkPdfOcr\docs\05.학습\03.실험\261231_TC11_PepperOCR-VL_OCRia-nano_통합검증_보고서.md'

with open(path, encoding='utf-8') as f:
    lines = f.readlines()

# CJK Unified Ideographs (한자) 범위: U+4E00-U+9FFF, Ext-A: U+3400-U+4DBF
han_pattern = re.compile(r'[\u4E00-\u9FFF\u3400-\u4DBF]')
found = False
for i, line in enumerate(lines, 1):
    matches = han_pattern.findall(line)
    if matches:
        found = True
        # 컨텍스트와 함께 출력
        print(f'L{i}: 한자 {matches} → {line.strip()[:120]}')

if not found:
    print('한자 잔여물 없음 — 순수 한글 리포트 OK')
else:
    print()
    print('!! 한자 잔여물 발견 — 수정 필요')