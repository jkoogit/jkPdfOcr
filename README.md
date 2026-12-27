# jkPdfOcr

> JKWS 리소스 폴더에 등록된 대용량 PDF(단일 파일 ~700MB 규모)를 **로모(Qwen4-35B-A3B) + 우분투 OCR 엔진(easyocr 1.7.2)** 의 상호 보완 파이프라인으로 OCR 처리하고, 구조화 결과(JSON·Markdown·searchable PDF)를 생성하는 배치 서비스입니다.

## 바로가기

- **현재 현황(SSOT)**: [docs/STATUS.md](docs/STATUS.md)
- **AI 작업 헌법**: [AGENTS.md](AGENTS.md)
- **문서 규칙**: [docs/01.정책/01.결정/01.문서관리정책.md](docs/01.정책/01.결정/01.문서관리정책.md)

## 핵심 파이프라인

```
req_pdf(업로드) → 페이지 렌더(pypdfium2) → 전처리(OpenCV) → OCR(easyOCR 엔진)
  → 로모 보정·영역분류·구조파싱 → 결과 조립(JSON+MD+searchable PDF) → res_ocr
  → 원본 이동(req_done) → DB 기록(소스·OCR·보정样本·품질예외)
```

- **처리 단위**: 페이지 체크포인트(재개 가능) + 문서 단위 조립
- **출력**: JSON(SSOT) + Markdown + searchable PDF (조립: reportlab+pypdf)
- **로모 5역할**: 영역분류(running_header/footer/folio) · 오타보정 · 구조파싱(zone/element) · 품질평가관 · 의심 페이지 시각 재검토(비전)

## 기술 스택

| 영역 | 선택 | 근거 |
| --- | --- | --- |
| 언어 | Python 3.12 | OCR 엔진 동등 생태계, 병목이 언어가 아님(OCR 큐 지배) |
| PDF 파서 | pypdfium2 (PDFium) | Chromium 동일 엔진, BSD-3, 실측 300DPI 7.2쪽/초 |
| OCR 엔진 | easyocr 1.7.2 (jkub:8000) | 기존 moabogo-ocr-engine 재사용 |
| 로컬 LLM | 로모 Qwen4-35B-A3B | OpenAI 호환, 비전 지원 확인 |
| DB | PostgreSQL (ocr_dev) | pgvector pg17 인스턴스, llok 데이터 표준 |
| 웹 UI | FastAPI | 업로드·진행률·보정큐 |

## 저장소 구조

| 경로 | 내용 | 상태 |
| --- | --- | --- |
| `docs/` | 설계·계획·구현·테스트·리뷰·회고 문서 (6대 분류) | 골격 신설 |
| `scripts/` | 문서 검사기(`check_harness.py`)·단위 테스트 | llok 이식 |
| `.ai/skills/` | 역할 스킬 4종(pm-plan·builder-code·reviewer-audit·docs-sync) | llok 이식·현행화 |
| `src/` | 오케스트레이터 소스 | 미신설(P01-04 이후) |

## 시작하기

1. 세션을 시작할 때는 [docs/STATUS.md](docs/STATUS.md)를 먼저 읽습니다.
2. 문서를 고친 뒤에는 하네스 검사를 실행합니다.

```bash
python scripts/check_harness.py
```

## 브랜치·PR

- 이슈 제목: `[NNNN-TYPE] 요약` (`PLAN`·`FEAT`·`FIX`·`INFRA`·`DOCS`)
- 작업 브랜치: `task/P{세션}-{태스크순번}-{DEVICE}` (예: `task/P01-01-JKWS`) → 태스크 PR `[NNNN-NN] 요약` → `dev`
- 승급 PR: `[NNNN-승급] dev→stg …` (**자율 처리**, 보스 승인 불필요), `stg → main`은 계획 종료 시 보스 승인 후에만
- 규칙 전문: [03.브랜치_및_배포관리정책.md](docs/01.정책/01.결정/03.브랜치_및_배포관리정책.md)
