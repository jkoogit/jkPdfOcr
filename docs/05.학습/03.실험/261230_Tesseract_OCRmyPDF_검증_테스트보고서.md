---
status: draft
title: Tesseract 5 + OCRmyPDF 검증 테스트 보고서 (TC10) — 중간 엔진 인식률·속도·Searchable PDF 출력 검증
updated: 2026-12-30
---

# Tesseract 5 + OCRmyPDF 검증 테스트 보고서 (TC10)

> P01-02-07 산출물. CZUR 내장 ABBYY FREngine 운영 실패(P01-02-06) 후속으로,
> **Tesseract 5.5.6 + OCRmyPDF 17.16.1**를 중간(interim) 엔진으로 검증한 테스트 보고서이다.
> 보스 결정: Q1=Tesseract 5.5.6(winget) · Q2="CZUR OCR을 기준으로 비교" · Q3=설치 승인.
> **핵심 결론: Tesseract 인식률은 기존 엔진 대비 대폭 향상(76.85% vs jkub 57.29%)이나,
> OCRmyPDF 텍스트 레이어에 한글 공백 소실 결함(업스트림 이슈 #1798)이 있어
> 최종 Searchable PDF 파이프라인에는 OCRmyPDF 대신 자체 조립(reportlab+pypdf)을 권고한다.**

## 0. 한눈에 보는 요약 (TL;DR)

| 질문 | 답 |
| --- | --- |
| Tesseract 인식률은? | **S1 raw 76.85%** (E1 메트릭, CZUR 베이스라인 대비) — jkub easyocr 57.29% 대비 **+19.6%p**, 목표 90%+에는 미달 |
| 전처리 효과는? | S3a(CLAHE) 77.42% / S3b(+이진화) 75.64% — **전처리는 효과 미미**(raw와 유사), 원근보정 적용면 0/30 |
| 속도는? | S1 **2.1초/면** · S3 **1.7초/면** · S2(OCRmyPDF) 6.0초/면 — easyocr(~80초/면) 대비 **약 40배 빠름**, 472면 ≈ 17~30분 |
| Searchable PDF 출력은? | OCRmyPDF 출력은 **이미지+텍스트레이어 정상**(29/30면 레이어, 원본 이미지 보존) — 단, **한글 텍스트 공백 소실** |
| 발견된 결함 | OCRmyPDF 텍스트 레이어가 **한글 어절 공백을 소실/과분할**(업스트림 [#1798](https://github.com/ocrmypdf/OCRmyPDF/issues/1798), 수정 PR [#1874](https://github.com/ocrmypdf/OCRmyPDF/pull/1874) 미머지) |
| 최종 파이프라인 권고 | **Tesseract raw 출력 + 자체 reportlab/pypdf 조립**(C안) — OCRmyPDF 텍스트레이어 결함 회피. OCRmyPDF는 중간 검증용으로만 |
| 보스 개입 필요 사항 | 없음 — 검증 완료, 후속 파이프라인 태스크(P01-02-08~) 진행 결정만 필요 |

---

## 1. 배경 — 왜 TC10을 했나

### 1.1 문제 상황

- jkPdfOcr 최종 목표: 핸드폰 촬영 이미지 472면 → **Searchable PDF**(원본 이미지 + 선택/검색 가능 텍스트 레이어), 인식률 **90%+**.
- 기존 인식률 베이스라인(TC8, 30면): jkub easyocr **57.29%**, RapidOCR+한글모델 55.6% — 보스 목표 90%+ 대비 큰 격차.
- P01-02-06에서 CZUR 내장 **ABBYY FREngine 12.5** 재사용 시도를 검증했으나 **운영 실패 판정**(초기화 성공, COM 인터페이스 차단) → 경로 종료.
- 후속 중간 엔진으로 **Tesseract 5 + OCRmyPDF**가 검토되었고, 보스가 TC10 검증을 승인했다.

### 1.2 보스 결정 (TC10 설계 입력)

| 질문 | 보스 답 |
| --- | --- |
| Q1 엔진 | **B — tesseract-ocr.tesseract 5.5.6 (winget)** |
| Q2 비교 기준 | **"czur ocr을 기준으로 비교해보자"** — CZUR OCR 출력물을 베이스라인으로 |
| Q3 설치 | **y — 설치 승인** |

### 1.3 검증 대상

| 항목 | 내용 |
| --- | --- |
| OCR 엔진 | Tesseract 5.5.6 (UB Mannheim Windows build, winget) |
| 언어 데이터 | kor (1.6MB) + eng (3.9MB) + osd (10.1MB) |
| PDF 조립/OCR | OCRmyPDF 17.16.1 (pip) + Ghostscript 10.08.1 (포터블) |
| 전처리 | OpenCV (그레이스케일+CLAHE, 적응 이진화, 원근보정 시도) |
| 테스트 이미지 | `D:\dev\resource\pdf-ocr\req_image\그냥Postgres_vnxㅁOcr\` 그냥pg_001~030.jpg (2894×4093 RGB) |
| 베이스라인 | `res_ocr_czur\그냥Postgres_vnxㅁOcr.pdf` (CZUR OCR 출력, 472면 중 1~30면 텍스트) |

---

## 2. 검증 방법론

### 2.1 베이스라인 — CZUR OCR

- TC8과 동일하게 **CZUR Scanner의 OCR 출력물**(`그냥Postgres_vnxㅁOcr.pdf`)을 기준으로 삼았다.
- 1~30면 텍스트를 pypdf로 추출하여 저장(`baseline_pages_1_30.json`, 총 21,705자).
- 면 30은 CZUR 출력 자체가 0자(빈 면) — 전 엔진 공통 0.0%.

### 2.2 커버리지 메트릭 — E1 (TC8 보정)

- TC8의 원본 커버리지 스크립트는 유실되어(디스크에 없음) **E1 메트릭**을 재구현하고 TC8-03 출력물로 보정했다.
- **E1 = 공백 기준 토크나이즈 + 완전일치 recall**: `베이스라인 토큰 중 테스트 출력에 정확히 등장하는 토큰 비율`.
- 보정 결과: TC8-03(jkub) 목표 57.29% → E1 재현값 **58.65%** (오차 +1.36, 면별 MAE 1.60) → **원 메트릭을 충실히 재현**.
- 다른 변형(SequenceMatcher recall/ratio, bigram, 라인 커버리지 등)은 오차가 커(E1 대비 +14~+34) 기각.
- **TC10 전 시나리오에 E1을 일관 적용** — TC8-03과 동일 메트릭으로 비교 가능.

### 2.3 테스트 시나리오

| 시나리오 | 구성 | 목적 |
| --- | --- | --- |
| **S1** | Tesseract CLI raw (`-l kor+eng`, 전처리 없음) | 엔진 순수 인식률 + 속도 하한 |
| **S2** | OCRmyPDF 기본 파이프라인 (`--deskew`, fpdf2 렌더러) | Searchable PDF 출력 + 자동 보정 효과 |
| **S2c** | OCRmyPDF `--pdf-renderer sandwich` | 한글 공백 결함의 렌더러 간 비교 |
| **S3a** | OpenCV 그레이스케일+CLAHE → Tesseract | 전처리(조명 정규화) 효과 |
| **S3b** | S3a + 적응 이진화 → Tesseract | 전처리(이진화) 추가 효과 |

- 측정 항목: ① E1 커버리지(베이스라인 대비) ② 면당 속도 ③ Searchable PDF 출력형식(이미지+텍스트레이어).
- 로모(Lomo) 보정은 **적용하지 않았다**(TC8에서 역효과 확인: 57.29%→51.31%, 보스 지시 대기).

---

## 3. 환경 구축

### 3.1 Tesseract 5.5.6 설치

```powershell
winget install --id tesseract-ocr.tesseract --accept-package-agreements --accept-source-agreements
# → C:\Program Files\Tesseract-OCR\tesseract.exe
# → tessdata: eng(3.9MB), kor(1.6MB), osd(10.1MB)
```

- sanity OCR(그냥pg_001.jpg): exit 0, 한글 부분 인식 확인("관계형 데이터베이스를 넘어", "AI, 검색, JSON, 시계열, 지리 공간까지").

### 3.2 Ghostscript 확보 (포터블)

- OCRmyPDF의 하드 의존이나 **winget에 패키지 없음** → 공식 인스톨러(gs10081w64.exe)는 `/S`에도 GUI 모드로 떠서 멈춤(2회 시도).
- **해결: 7-Zip으로 NSIS 아카이브 직접 추출** → 포터블 Ghostscript 10.08.1.

```powershell
winget install --id 7zip.7zip
& "C:\Program Files\7-Zip\7z.exe" x gs10081w64.exe "-o<extract>" -y
# → <extract>\bin\gswin64c.exe (10.08.1 확인)
```

### 3.3 OCRmyPDF 설치

```powershell
python -m pip install ocrmypdf   # → 17.16.1
```

- **함정 1**: OCRmyPDF 17.x에 `--ghostscript` 옵션 없음(ambiguous) → PATH 검색 사용.
- **함정 2**: OCRmyPDF 17.x에 `--tesseract-command` 옵션 없음 → Tesseract는 PATH에서 자동 발견.
- **함정 3**: OCRmyPDF stderr에 cp949 한국어 포함 → `text=True` 시 UTF-8 디코딩 크래시 → bytes 캡처 + `errors='replace'`.
- **함정 4**: OpenCV `imread`가 Windows ANSI 코드페이지로 한글 경로 처리 실패 → `np.fromfile` + `cv2.imdecode` 우회.

---

## 4. 테스트 결과

### 4.1 S1 — Tesseract raw (전처리 없음)

| 항목 | 값 |
| --- | --- |
| 평균 커버리지 (E1) | **76.85%** |
| 속도 | **2.1초/면** (총 63초/30면) |
| 텍스트 분량 | 21,746자 (베이스라인의 100%) |
| 면별 | 61.5, 75.5, 66.7, 77.8, 50.0, 67.9, 79.7, 87.6, 75.0, 76.3, 80.3, 88.9, 78.9, 73.3, 88.0, 88.6, 84.9, 79.9, 86.6, 78.7, 91.0, 81.6, 82.6, 84.7, 72.4, 82.3, 89.4, 87.9, 87.3, 0.0 |

- 한글 본문 인식 양호: "포스트그레스 전문가이자 소프트웨어 엔지니어", "신한은행, 하나은행, HD현대중공업, 포스코" 등.
- 장식/도장 영역(표지)에서 잡텍스트 다수 — 페이지 1 커버리지 61.5%로 상대적으로 낮음.

### 4.2 S2 — OCRmyPDF 기본 (fpdf2 렌더러)

| 항목 | 값 |
| --- | --- |
| 평균 커버리지 (E1) | **25.72%** ⚠️ |
| 속도 | **6.0초/면** (총 181초/30면) |
| 출력형식 | 30면, 텍스트레이어 29/30면, 원본 이미지 보존(Im0.jpg), PDF/A-2b |
| OCRmyPDF 자체 추정 정확도 | 66~78% of words correct |

**⚠️ 핵심 발견 — 한글 공백 소실:**
- S1(76.85%) 대비 S2(25.72%)가 극단적으로 낮음 → 원인은 OCR 품질이 아니라 **텍스트 레이어의 한글 공백 소실**.
- 예시(면 2):
  - 베이스라인: `데니스 마그다 Denis Magda`
  - S1 (Tesseract .txt): `데니스 마그다 06015 Magda` ✅ 공백 정상
  - S2 (OCRmyPDF 텍스트레이어): `데니스마그다 Denis Magda` ❌ 한글 공백 소실
- pdfminer.six 교차 검증으로 **추출 아티팩트가 아님** 확인(실제 PDF 텍스트 오퍼레이터에 공백 부재).

### 4.3 S2c — OCRmyPDF sandwich 렌더러

| 항목 | 값 |
| --- | --- |
| 평균 커버리지 (E1) | **52.58%** |
| 속도 | **6.2초/면** (총 187초/30면) |

- sandwich 렌더러는 **반대 방향 결함**: 음절마다 공백 삽입(`데니스 마 그 다`) → 한글 어절 **과분할**.
- 즉 fpdf2는 과결합(공백 억제), sandwich는 과분할(음절별 공백) — **어느 쪽도 한글 어절 경계를 정확히 재현하지 못함**.
- 커버리지: sandwich 52.58% > fpdf2 25.72% (과분할이 과결합보다 베이스라인 토큰과 일부 일치) — 그러나 **S1 raw 76.85%에는 미달**.

### 4.4 S3a/S3b — OpenCV 전처리

| 시나리오 | 평균 커버리지 (E1) | 속도 |
| --- | --- | --- |
| S3a (그레이스케일+CLAHE) | **77.42%** | 1.7초/면 |
| S3b (+적응 이진화) | **75.64%** | 1.7초/면 |
| (참고) S1 raw | 76.85% | 2.1초/면 |

- **전처리는 효과 미미**: S3a가 S1 대비 +0.57%p, S3b는 -1.21%p(이진화가 오히려 소폭 감소).
- 원근보정 적용면 **0/30** — 입력이 이미 정스캔(핸드폰 촬영 왜곡 아님)이라 컨투어 검출 실패 → 원본 유지(원본 보존 원칙).
- 결론: 이 데이터셋(고해상도 정스캔)에서는 **전처리 없이 raw가 충분**.

---

## 5. 근본원인 분석 — 한글 공백 소실

### 5.1 현상

| 렌더러 | 출력 (면 2 예시) | 결함 |
| --- | --- | --- |
| Tesseract .txt (S1) | `데니스 마그다` | ✅ 정상 (어절 경계 정확) |
| OCRmyPDF fpdf2 (S2) | `데니스마그다` | ❌ 공백 억제(과결합) |
| OCRmyPDF sandwich (S2c) | `데니스 마 그 다` | ❌ 음절별 공백(과분할) |

### 5.2 근본원인

1. **Tesseract 한글 HOCR/PDF 출력이 음절 수준 분할**: `데니스`/`마`/`그`/`다` (일관하지 않음 — 일부 단어는 통째).
   - 반면 Tesseract `.txt` 출력은 언어모델 기반 어절 분할로 **올바른 어절 경계** 재현.
2. **OCRmyPDF 렌더러의 CJK 공백 처리**:
   - fpdf2 렌더러(기본): 인접 CJK 단어 간 공백을 **의도적으로 억제**(`both_cjk → separated=False`) → 한글 공백 소실.
   - sandwich 렌더러: Tesseract 자체 PDF 출력 사용 → 음절 span마다 공백 삽입 → 과분할.
3. **업스트림 확인**: OCRmyPDF 공식 이슈 [#1798](https://github.com/ocrmypdf/OCRmyPDF/issues/1798) "Preserve authoritative word separators (Korean and Chinese)" — 동일 현상 보고. 수정 PR [#1874](https://github.com/ocrmypdf/OCRmyPDF/pull/1874)(`space_after` 필드)는 **2026-12-28 생성, 미머지**.

### 5.3 영향

- **텍스트 선택/복사**: 한글 단어가 붙거나(과결합) 쪼개짐(과분할) → 사용성 저하.
- **텍스트 검색**: `마그다` 검색이 `데니스마그다`(fpdf2)·`마 그 다`(sandwich) 레이어에서 미매칭.
- **최종 파이프라인**: OCRmyPDF 텍스트레이어는 한글 Searchable PDF에 **부적합**(v17.16.1 기준).

---

## 6. 베이스라인 대비 비교

### 6.1 인식률 비교 (E1 메트릭, CZUR 베이스라인 대비)

| 엔진/시나리오 | 커버리지 | 속도(면당) | 비고 |
| --- | --- | --- | --- |
| TC8-01 JKWS CPU OCR | 5.63% (구메트릭) | ~84초 | TC8 원측정 |
| TC8-02 +로모 | 43.34% (구메트릭) | - | TC8 원측정 |
| **TC8-03 jkub easyocr** | **57.29%** (구) / 58.65% (E1) | ~80초 | TC9 전체 79.8초/면 |
| TC8-04 jkub+로모 | 51.31% (구메트릭) | - | 로모 보정 역효과 |
| RapidOCR+한글모델 | 55.6% (P01-02-04) | ~17초 | TC8 별도 메트릭 |
| **TC10-S1 Tesseract raw** | **76.85%** | **2.1초** | **최고 인식률+최고 속도** |
| TC10-S3a Tesseract+CLAHE | 77.42% | 1.7초 | 전처리 효과 미미 |
| TC10-S3b Tesseract+CLAHE+이진화 | 75.64% | 1.7초 | 이진화 오히려 소폭 감소 |
| TC10-S2 OCRmyPDF fpdf2 | 25.72% | 6.0초 | **한글 공백 결함** |
| TC10-S2c OCRmyPDF sandwich | 52.58% | 6.2초 | 한글 과분할 결함 |

### 6.2 속도 비교

- Tesseract raw **2.1초/면** → 472면 ≈ **17분** (easyocr ~80초/면 → ~10.5시간 대비 **약 37배 단축**).
- 전처리 포함(S3) 1.7초/면 → 472면 ≈ **13분**.
- OCRmyPDF 파이프라인(S2) 6.0초/면 → 472면 ≈ **47분** (텍스트레이어 조립 오버헤드).

### 6.3 Searchable PDF 출력형식 검증 (S2)

| 검증 항목 | 결과 |
| --- | --- |
| 페이지 수 | 30/30 ✅ |
| 텍스트 레이어 보유면 | 29/30 (면 30은 빈 면 — 베이스라인과 동일) ✅ |
| 원본 이미지 보존 | p1 이미지 1개(Im0.jpg) — 무손실 JPEG 임베드 ✅ |
| 출력 형식 | PDF/A-2b (auto 모드) ✅ |
| 텍스트 레이어 품질 | ❌ **한글 공백 소실**(§5) — 선택/검색 사용성 저하 |

---

## 7. 결론 및 권고

### 7.1 판정

| 질문 | 판정 |
| --- | --- |
| Tesseract 5가 중간 엔진으로 쓸 만한가? | **예.** 인식률 76.85%(jkub 57.29% 대비 +19.6%p) + 속도 2.1초/면(40배 빠름). 단, **목표 90%+ 미달**. |
| OCRmyPDF를 최종 파이프라인에 쓸 수 있나? | **아니요(한글).** 텍스트레이어 한글 공백 결함(#1798). 중간 검증용으로는 유효. |
| 전처리(OpenCV)가 필요한가? | **이 데이터셋에서는 불필요.** raw가 충분(전처리 효과 미미, 원근보정 적용면 0). |
| 보스 목표(90%+) 달성했나? | **아니요.** 76.85%로 대폭 향상했으나 90%+에는 미달. |

### 7.2 권고 — 최종 파이프라인 경로

1. **OCR 엔진: Tesseract 5.5.6 raw (`-l kor+eng`)** — 전처리 없이. 472면 ≈ 17분.
2. **텍스트레이어 조립: 자체 reportlab+pypdf (C안)** — OCRmyPDF 텍스트레이어 결함 회피.
   - Tesseract `.txt`/ALTO 출력의 **올바른 어절 경계**를 활용해 텍스트 레이어를 직접 생성.
   - 단어 bbox 기반 위치 지정 + 어절 공백 보존.
3. **OCRmyPDF는 중간 검증/레퍼런스로만** 유지. 업스트림 PR [#1874](https://github.com/ocrmypdf/OCRmyPDF/pull/1874) 머지·릴리스 시 재평가.
4. **90%+ 달성을 위한 보강**(별도 검토):
   - 고품질 한글 모델(예: Traineddata `kor` 최신화) 또는 Tesseract LSTM 커스텀 학습.
   - 로모(Lomo) 보정 프롬프트 최적화 후 재시도(TC8 역효과 원인은 프롬프트).
   - 페이지 유형별 전처리(표지/도장 영역 잡텍스트 필터링).

### 7.3 후속 태스크 (P01-02-08~)

- **Searchable PDF 파이프라인 구축**: 핸드폰 촬영 이미지(472쪽) → Tesseract OCR → 자체 reportlab/pypdf 조립 → Searchable PDF.
- 인식률 90%+ 보강 실험(모델/보정/전처리).

---

## 8. 부록 — 스크립트 및 재현

| 스크립트 | 용도 |
| --- | --- |
| `scripts/tc10/prepare_baseline.py` | CZUR 베이스라인 1~30면 추출 + 메트릭 보정 1차 |
| `scripts/tc10/calibrate2.py` | 메트릭 보정 2차(E1 확정) |
| `scripts/tc10/run_s1_tesseract_raw.py` | S1 Tesseract raw 30면 |
| `scripts/tc10/run_s2_ocrmypdf.py` | S2 OCRmyPDF fpdf2 30면 |
| `scripts/tc10/run_s2c_sandwich.py` | S2c OCRmyPDF sandwich 30면 |
| `scripts/tc10/run_s3_preprocess.py` | S3a/S3b OpenCV 전처리 30면 |
| `scripts/tc10/coverage.py` | E1 커버리지 측정 |
| `scripts/tc10/diag_hocr.py` | 한글 공백 근본원인 진단(HOCR) |
| `scripts/tc10/summarize.py` | 결과 통합 |

- 결과 폴더: `D:\dev\resource\pdf-ocr\res_ocr_tesseract\` (TC10-S1/S2/S2c/S3a/S3b, baseline, coverage_*.json, TC10_summary.json).
- 재현: Tesseract 5.5.6 + OCRmyPDF 17.16.1 + Ghostscript 10.08.1(포터블) + Python 3.12.10.

| 일자 | 세션 | 태스크 | 작업자 | 작업내용 | 생성에이전트 | 모델 | 참고문서 | 비고 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 2026-12-30 | P01 | P01-02-07 | 보스 | TC10 Tesseract 5+OCRmyPDF 검증: 인식률 76.85% + 한글 공백 결함 발견 + 권고 | OpenCode | Qwen4-35B | [TC10 검증 보고서](/docs/05.학습/03.실험/261230_Tesseract_OCRmyPDF_검증_테스트보고서.md) | [0001-10] |