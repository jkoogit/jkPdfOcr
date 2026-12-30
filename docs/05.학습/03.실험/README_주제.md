---
status: draft
title: 실험 기록 허브
updated: 2026-12-31
---

# 03.실험 — 주제 허브

PoC·실험 기록 문서입니다.

## 문서 목록

| 문서 | 내용 | 상태 |
| --- | --- | --- |
| [261227_실측_OCR엔진_API_계약_및_처리량_벤치.md](/docs/05.학습/03.실험/261227_실측_OCR엔진_API_계약_및_처리량_벤치.md) | moabogo-ocr-engine 실측: multipart API 계약·한글 품질·처리량(81s/A4 300DPI)·설계 함의 | draft |
| [261228_선례재사용분석_PDFit_텍스트레이어_3분류_매핑.md](/docs/05.학습/03.실험/261228_선례재사용분석_PDFit_텍스트레이어_3분류_매핑.md) | PDFit 3분류 매핑 + 샘플 레이어 실사(보유율 0% → A안 ineffective) + 실제 페이지 실측(~84s/면) | draft |
| [261228_C안_엔진비교평가_PaddleOCR_vs_easyocr.md](/docs/05.학습/03.실험/261228_C안_엔진비교평가_PaddleOCR_vs_easyocr.md) | C안 엔진 비교평가: PaddleOCR 기각 + RapidOCR 4.5~4.9x 속도 우위 | draft |
| [261228_RapidOCR_품질검증_테스트.md](/docs/05.학습/03.실험/261228_RapidOCR_품질검증_테스트.md) | RapidOCR 품질 검증: 기본모델 한글불가 확인 + 한글모델 검증(1.9x·커버리지 55.6%) + 결론 | draft |
| [261230_FREngine_검증_테스트보고서.md](/docs/05.학습/03.실험/261230_FREngine_검증_테스트보고서.md) | FREngine(ABBYY 12.5) 재사용 검증: 8단계 시도 + 운영 실패 판정 + 잔재 정리 + Tesseract 5/OCRmyPDF 기대치 | draft |
| [261230_Tesseract_OCRmyPDF_검증_테스트보고서.md](/docs/05.학습/03.실험/261230_Tesseract_OCRmyPDF_검증_테스트보고서.md) | TC10 Tesseract 5+OCRmyPDF 검증: 인식률 76.85%(+19.6%p) + 속도 2.1초/면 + **한글 공백 결함 발견**(#1798) + 자체 조립 권고 | draft |
| [261231_TC11_PepperOCR-VL_OCRia-nano_통합검증_보고서.md](/docs/05.학습/03.실험/261231_TC11_PepperOCR-VL_OCRia-nano_통합검증_보고서.md) | TC11 통합 검증: PepperOCR-VL CER_raw 7.56%(정확도 92.4%) + 472면 완주 + BBox OCRia-nano + v2 `_byImg.pdf` `ALL PASS` | draft |

| 일자 | 세션 | 태스크 | 작업자 | 작업내용 | 생성에이전트 | 모델 | 참고문서 | 비고 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 2026-12-27 | P01 | P01-01 | 보스 | 03.실험 주제 허브 신설 (llok 이식) | OpenCode | Qwen4-35B | - | [0001-01] |
| 2026-12-28 | P01 | P01-02-02 | 보스 | 선례 재사용 분석 문서 등록 | OpenCode | Qwen4-35B | [선례 재사용 분석](/docs/05.학습/03.실험/261228_선례재사용분석_PDFit_텍스트레이어_3분류_매핑.md) | [0001-05] PR #10 |
| 2026-12-28 | P01 | P01-02-03 | 보스 | C안 엔진 비교평가 문서 등록 | OpenCode | Qwen4-35B | [엔진 비교평가](/docs/05.학습/03.실험/261228_C안_엔진비교평가_PaddleOCR_vs_easyocr.md) | [0001-06] PR #12 |
| 2026-12-29 | P01 | P01-02-04 | 보스 | RapidOCR 품질 검증 테스트 문서 등록 | OpenCode | Qwen4-35B | [품질 검증 테스트](/docs/05.학습/03.실험/261228_RapidOCR_품질검증_테스트.md) | [0001-07] PR #14 |
| 2026-12-30 | P01 | P01-02-06 | 보스 | FREngine 검증 테스트 보고서 등록 (운영 실패 판정 + 잔재 정리) | OpenCode | Qwen4-35B | [FREngine 검증 보고서](/docs/05.학습/03.실험/261230_FREngine_검증_테스트보고서.md) | [0001-08] |
| 2026-12-30 | P01 | P01-02-07 | 보스 | TC10 Tesseract+OCRmyPDF 검증 보고서 등록 (인식률 76.85% + 한글 공백 결함 + 권고) | OpenCode | Qwen4-35B | [TC10 검증 보고서](/docs/05.학습/03.실험/261230_Tesseract_OCRmyPDF_검증_테스트보고서.md) | [0001-10] |
| 2026-12-31 | P01 | P01-02-08~09 | 보스 | TC11 통합 검증 보고서 등록 (PepperOCR-VL + OCRia-nano + 472면 `_byImg.pdf`) | Pickle | Qwen4-35B | [TC11 통합 보고서](/docs/05.학습/03.실험/261231_TC11_PepperOCR-VL_OCRia-nano_통합검증_보고서.md) | PR #20 |
