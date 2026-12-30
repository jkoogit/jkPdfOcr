---
status: draft
title: TC11 PepperOCR-VL + OCRia-nano 통합 검증 보고서 (P01-02-08 · P01-02-09)
updated: 2026-12-31
---

# TC11 PepperOCR-VL + OCRia-nano 통합 검증 보고서 (P01-02-08 · P01-02-09)

> **목적**: 기존 CZUR 베이스라인(E1) 한계를 넘어 **12면 골드 스탠다드(7,869자, CER/WER)**를 구축하고, `PepperOCR-VL`(Q4_K_M GGUF) + `OCRia-nano`(CPU BBox) 하이브리드 파이프라인으로 **472면 전체 Searchable PDF (`_byImg.pdf`)**를 완주·검증한 결과를 기록합니다.

## 1. 환경 및 전제

- **JKWS**: Windows 11 · i9-12900K · RAM 47.7GB · **RTX 3080 10GB** (로모 상주 시 VRAM ~9.2GB 점유 → VLM OCR 시분할 스왑)
- **jkub (우분투)**: MSI FX603 (`GeForce GT 425M 1GB`, 페르미 CC 2.1) → 최신 CUDA/PyTorch 미지원, CPU 전용 OCR 역할 유지
- **산출물 원본**: `D:\dev\resource\pdf-ocr\res_ocr\261231\그냥Postgres_vnxㅁ_byImg.pdf` (**795.44 MB**, 472면)

## 2. 12면 골드셋(7,869자) 6종 엔진 비교 (P01-02-08)

| 엔진 | macro CER_raw | micro CER_raw | micro CER_ns | micro WER | 속도(초/면) | 비고 |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| **PepperOCR-VL (Q4_K_M)** | **7.56%** | **6.51%** | **5.18%** | **9.01%** | **3.31** | **12면 중 10면 1위** |
| TC9-jkub (easyocr) | 20.89% | 21.74% | - | 47.87% | ~79.8 | CPU |
| CZUR-pdf | 29.63% | 19.86% | - | 32.83% | - | 31면 레이어 결측 |
| Tesseract 5 | 36.65% | - | - | - | 2.40 | CPU |
| OCRia-nano (1.5) | 38.03% | - | - | - | **1.87** | 466면 2단 색인 32.17% |
| RapidOCR (한글) | 45.94% | - | - | - | 32.35 | CPU |

## 3. 472면 PepperOCR-VL 전체 실행 + 환각 가드 실증 (P01-02-08)

- **실행**: 472/472면 완료 (**실패 0 · 빈 면 0**), **38.9분 (4.95초/면)**, 로모 `Restart-Lomo` `200/401` 체크로 **1.0초 자동 복귀**.
- **일치도(vs CZUR)**: 총 글자수 `Pepper 602,889` vs `CZUR 532,254` vs `TC9 507,502`, **중앙값 유사도 0.896** (`CER ≤10%`가 230면 / 48.7%).
- **순백 환각 가드 (오탐 0)**: `mean≥245 AND std≤10 AND frac<200≤0.01` → 472면 중 **`[30, 178, 446, 470]` 4면만 정확히 스킵** (동일 3,342자 영문 환각 차단).
- **폭주 가드 (오탐 0)**: `pg_089` HTML `<span>` 루프(24,254자, UUID ×78) → **HTML 마크업 제거 후 `ratio>3.0`** 적용 시 `007면` 목차 오탐(3.7→0.99) 제거 + 진성 5면만 차단.
- **패배 2면 원인**: `108면`은 불릿 표기 차이로 정상, `407면(트리도식)`은 3엔진 전부 도식 붕괴 → 이미지 원본+캡션 유지 권고.

## 4. BBox A/B · v2 역매핑 · 472면 `_byImg.pdf` 완주 (P01-02-09)

- **BBox A/B (10·39·132·466면, CPU)**:
  - **B-1 `OCRia-nano`**: `2.63초/면` · `16KB/면` · 매칭 **`≥0.7 91.0% / ≥0.5 98.1%`** · 코드/본문 Y역전 **0회**
  - B-2 `Tesseract`: `2.27초/면` · `30KB/면` · 매칭 `66.6% / 93.8%` · 코드 6회 / 본문 12회 Y역전
- **2단 색인(466면) 열순서 보정**: X좌표 클러스터링 + **Gutter(중앙 갭) 기반 감지**로 인터리빙 **38회 → 1회**, 순서인식 매칭률 `≥0.7` **`53.3% → 93.3%`**.
- **Searchable PDF v2 결정론적 알고리즘**:
  - `OCRia-nano` 모든 줄 BBox 100% 유지 + `SequenceMatcher(autojunk=False)` 순차 역매핑 정렬 + `Tz` 가로폭 스케일(50~200%) + **`y_baseline = page_h - box_y1 + fs * 0.28`**.
  - Foxit(PC) 시각 대조 결과: 문단 누락(`[이 책은 ~]`) 해소, 형광펜·밑줄·물결줄 정렬 양호 (CZUR 대비 오타·누락 우위).
- **472면 `_byImg.pdf` 최종 검증 (`ALL PASS`)**:
  - 파일: `res_ocr\261231\그냥Postgres_vnxㅁ_byImg.pdf` (**795.44 MB**, 472면)
  - 순백 `[30, 178, 446, 470]` 환각 0자 · 폭주 `[89]` 안전 폴백 · 2단 `[466]` 1면 · `025면` 키워드 **6/6 성공**
  - 원본 `req_image\그냥Postgres_vnxㅁOcr` → **`req_done\261231\`** 이동 완료 (472개 파일)

## 5. JKWS 실측 소요시간 공식

| 단계 | 속도 | 472쪽 기준 |
| --- | ---: | ---: |
| PepperOCR-VL (GPU) | 4.95초/면 | ~39분 |
| OCRia-nano BBox (CPU) | 2.00초/면 | ~16분 |
| PDF 조립 + 검증 (CPU) | 0.50초/면 | ~4분 |
| 고정 오버헤드 (스왑·버퍼 ×1.2) | +4분/권 | ~+16분 |
| **새 책 1권 완주** | **~9초/면** | **~75분** |

## 6. 다음 태스크 (P01-02-10 예정)

- **3줄 정규화(정렬 전 실행)**: `html.unescape()` (`rarr;`/`&gt;=`/`&lt;=`) + Markdown 이스케이프(`\_`→`_`) + `count(*)` 보존
- **짧은 고아 줄(`니다.`) 보정** 및 `nightly_batch.py` (`req_image`/`req_pdf` → `res_ocr`/`req_done`/`req_fail`) + **하드 로직 안전장치 3종** (`ALL PASS` 즉시 종료 · `max_retries=3` · 타임아웃)
- 상세 기술 보고서 · 세미나 발표자료 · 최종 결과보고서 3건 작성
- **라이선스 원칙**: `PepperOCR-VL`(AGPL-3.0)은 개인용/내부용 한정, 외부 공개 시 기본 OCR(Apache-2.0/MIT) + BYOK(사용자 API 키) 분리

## 7. 참고 OpenCode 세션 (`D:\dev\resource\pdf-ocr`)

- `ses_d3a0dfe54ffeOR5W1XjikCUwEj` — TC11 5파전 · 12면 골드셋 · 472면 `PepperOCR-VL` · BBox A/B
- `ses_d38aed0d6ffe693GW8dBZistDI` — QA 1·2·3 환각 가드 · 2단 보정 · 패배 2면 · 12면 PDF v1
- `ses_d384d744effeKA0MEElkHCSbVD` — 12면 PDF v2 (역매핑 · Tz · Gutter)
- `ses_d3815bc8bffekRYhmqG7h1Sfor` — 472면 `_byImg.pdf` 완주 (`ALL PASS` · `req_done` 이동)
- `ses_d386b2e97ffenudnMrTdHAtaZv` — JKWS 하드웨어 점검 (RTX 3080 54°C · SSD Healthy)
