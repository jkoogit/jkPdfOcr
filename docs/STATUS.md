---
status: draft
title: jkPdfOcr 프로젝트 현황 (SSOT)
updated: 2027-01-02
---

# jkPdfOcr 프로젝트 현황 — SSOT

> 이 문서는 **지금 어디쯤인지**를 한눈에 보여 주는 단일 진실 원천(SSOT)입니다.
> 세션을 시작할 때 여기부터 읽고, 작업이 끝날 때마다 최신화합니다.

## 1. 현재 단계

- **P01-02-07 Tesseract 5 + OCRmyPDF 검증(TC10) 완료 + 승급 (2026-12-30)** — 인식률 **76.85%**(jkub 57.29% 대비 +19.6%p, 목표 90%+ 미달) + 속도 **2.1초/면**(easyocr 대비 ~40배). **OCRmyPDF 텍스트레이어 한글 공백 결함 발견**(업스트림 #1798) → 최종 파이프라인은 **Tesseract raw + 자체 reportlab/pypdf 조립** 권고. 보고서(PR #17) + **dev→stg 승급(PR #18, stg=6762e99)**.
- **P01-02-08 · P01-02-09 TC11 통합 검증 및 472면 `_byImg.pdf` 완주 (2026-12-31)** — 12면 골드셋(7,869자)에서 **`PepperOCR-VL`(Q4_K_M) CER_raw 7.56%(micro 6.51% · 3.31초/면 · 10/12면 1위)** 확정, 472면 전권 완주(38.9분, 중앙값 유사도 0.896), 환각 가드(순백 4면·폭주 `pg_089` 오탐 0) 검증 완료. **`OCRia-nano` CPU BBox(≥0.7 매칭 91.0%) + Gutter 2단 감지 + v2 역매핑 + Tz 스케일 + baseline 0.28**로 **`그냥Postgres_vnxㅁ_byImg.pdf`(795.44 MB, 472면) `ALL PASS` 및 `req_done\261231\` 이동 완료**.
- **P01-02-10 배치 자동화·정규화·3건 보고서 완료 (2026-12-31)** — 3줄 정규화(`html.unescape`·`\_`→`_`·`*` 보존) + 고아 줄 문맥 연결(BBox 줄 분리 유지) + `nightly_batch.py`(req_image/req_pdf 양쪽 지원) + 안전장치 3종(ALL PASS exit 0/2·max_retries=3·타임아웃) + 단위 21/21·안전장치 8/8·5면 스모크 5.0초 `ALL PASS` + 보고서 3건(상세·결과·세미나).
- **P01-02-11 check_cjk 자동 검사 이식 완료 (2026-12-31)** — 이슈 #27: `llok` S12(`BKL-INFRA-011`)의 `check_cjk`를 `scripts/check_harness.py` **규칙 7**로 이식 — CJK(한자·일본어·태국어·데바나가리 등) 혼입 스캔 + `한글(한자)` 설명 패턴 허용(영어 라틴·코드블록·인라인 코드 제외). **허용 패턴 엄격화(S12 허점 보완)**: 괄호 안에 CJK 문자·공백·가운뎃점만 있는 경우만 허용 — 한글·영문과 섞인 괄호 끝 혼입도 차단. 단위테스트 `scripts/test_check_cjk.py` **20건** + 기존 `test_check_harness.py` **54건** 통과. 기존 문서 혼입 **1건(2자)** 발견·정정(엔진 비교평가 표 `(미확인)`). check_harness 오류 **0건**(44문서). `scripts/tc10/check_hanja.py`는 보존.
- **P01-02-12 CJK 방지 통일 룰셋 반영 (2026-12-31)** — 괄호 예외 폐지(`ALLOWED_CJK_PAREN_RE` 삭제): 코드블록·인라인 백틱만 허용, 잔여 CJK 하드 오류. 단위테스트 21건 갱신. check_harness 오류 **0건**.
- **P01-02-13 `--run` 실전 러너 + zip 하위폴더 지원 완료 (2026-12-31)** — `nightly_batch.py --run [--limit N] [--dry-run]` 완성: **2단계 시분할**(Phase 1 GPU: 로모 중지 → `PepperOCR-VL` 면 텍스트 `res_ocr\{yymmdd}\<book>\_pepper_cache\` 이어하기 → `try/finally` 로모 자동 재기동 `200/401` 확인 / Phase 2 CPU: `OCRia-nano` BBox + `text_normalize` + v2 역매핑 조립 → `verify_pdf` → 임시 리소스 삭제 → 원본 이동) · **zip 하위폴더 재귀 추출**(`os.walk` — 하위폴더 `.jpg/.jpeg/.png` 누락 0, CZUR 텍스트 미사용, `__MACOSX` 잔재 제외) · **임시 해제 폴더 `rmtree` + 원본만 이동**(성공 `req_done\{yymmdd}\` / 실패 `req_fail\{yymmdd}\`) · 안전장치 3종 유지(ALL PASS 시에만 이동·max_retries=3·타임아웃) · 단위테스트 **11건** + 기존 **29건** 통과 · `--dry-run` 3건 검증(도메인 주도 설계 604면 · 사피엔스 639면 · 그냥Postgres 472면).
- **P01-02-15 3대 버그 수정 완료 (2027-01-01)** — #35 `restart_lomo()` cmd.exe 이중 이스케이프(경로 양끝 큰따옴표 제거) + #36 `build_pdf()` BBox 캐시 이상 면(없음/오류/0줄) **이미지 전용 폴백**(`no_bbox_fallback` 카운트·비율 50% 초과 시에만 중단) + #38 `stop_lomo()` **자기 PID 방어**(조상 체인 정지 + `kill_order` 제외) — 신규 단위테스트 **7건** + 기존 포함 **47건** 통과 · 폭주 회귀 ALL PASS · 하네스 오류 0건. **실사고 근거**(261231 b2): EFFECTIVE_JAVA_3E 28면 0줄로 잡 실패(캐시 525면 중 0줄 4면=0.76%) + TDD 잡 `stop_lomo` 조상에 배치 PID 포함 → 배치 자기 종료. PR #39.
- **P01-02-16 1차 프로토타입: 이미지 후처리 + 분석 보고서 완료 (2027-01-01)** — 이슈 #41: `image_postprocess.py` 신규(`enhance_paper` 흰종이 보정·`mask_border_shadow` 동적 그림자 마스킹·`estimate_skew_deg` 기울기 측정·`backup_with_old_version` `_old` 백업) + `nightly_batch.py` 통합(`--enhance-paper`·`--trim-shadow`·`--mode`·`--rebuild`, 기본 off 후방 호환) + 단위테스트 **20건**(기존 포함 **67건** 통과) + **607면 CPU 프로토타입 완주**(enhance=auto·trim=auto·analysis): `all_pass=True`·**607/607면**·용량 **200.53MB→249.78MB(1.25배)**·조립 **0.846초/면**·기울기 측정 0.489초/면·enhance **576적용/31스킵(skip_color)**·그림자 하·좌·우 max **120px**·기울기 중앙값 **0°**·p95 **0.5°**·max **10°**·no_bbox_fallback **7면**·분석 보고서(`_analysis_report.md`/`.json`) 저장. **용량 폭증(6.35배) 발견 → JPEG(q85) 재인코딩 수정**으로 1.25배 수렴 + 조립 2.5배 빨라짐(2.084→0.846초/면). PR #43.
- **P01-02-17 후처리 v2 완료 (2027-01-01)** — 이슈 #41 후속: ① `enhance_paper` auto **순백화 레벨 스트레치**(soft knee, hi=p92 이상 255 수렴·lo=p1.5 보수적·divide 사전 클리프·흰 포화 85%/hi-lo<8 생략·휘도비 gain 색조 보존) + `metrics` before/after(p50/p90/p95/p99/bg_med) ② **trim→enhance 순서 버그 수정**(`postprocess_page_image` 공용 함수·원본 휘도에서 그림자 먼저 검출) + **1px 조기 break 제거**(BRIGHT_TOLERANCE_PX 5px 밴드 완충·브리지 합산·3px 이동평균+희석 가드·보호선 `depth=min(검출,limit)` 강제) ③ **크기 표준화 `--normalize-size off|max`**(기본 off·`compute_canvas_size` 넓이 최대 면+결정론 tie-break·`normalize_to_canvas` 비율 유지 확대+흰 캔버스 중앙·`transform_bbox` 캐시→픽스→캔버스 2차 변환 텍스트 오차 0·전 면 페이지==캔버스) ④ **`만들어진신_리차드도킨스` 607면 CPU 재조립 완주**: `all_pass=True`·**607/607**·용량 **249.78MB→340.25MB(1.36배)**·총 **1203초(1.982초/면)**·조립 936.7초(1.543초/면)·기울기 209.8초(0.346초/면)·enhance **576적용/31스킵(skip_color)**·그림자 마스킹 평균 **top 0.15/bottom 113.9/left 45.0/right 42.0 px**(v1 대비 bottom 5.6→113.9·left 3.6→45.0·right 1.6→42.0 **20배+ 개선**)·최대 26/120/120/120·size_normalize 캔버스 **(1724,2604)** 면1·**확대 606면**·스케일 1.0~1.261(mean 1.237)·기울기 중앙값 0°·p95 0.5°·max 10°·no_bbox_fallback **7면**·순백 0·폭주 0 ⑤ 단위테스트 **20→46건**(기존 포함 **93건** 통과)·하네스 오류 0건·CJK 0건·백업 `_old-270101.02.pdf`·미리보기 `_preview_v2\` 6건(pg_323 그림자/pg_472 enhance × original/v1/v2). PR #45. **→ 외부 검증에서 auto 스트레치 본문 획 결함 발견 → P01-02-17-01 수정·재조립(최종 329.29MB).**
- **P01-02-17-01 auto 스트레치 본문 획 보존 수정 완료 (2027-01-01)** — 이슈 #41 검증 피드백(PR #45 결함): `enhance_paper(auto)` 순백화 스트레치가 **본문 글자를 연한 회색으로 날리는 결함** 수정. **원인**: `lo=p1.5(전체 면적)` — 잉크가 면적 1.5% 미만이면(323면 0.83%) p1.5가 배경 근처(232.8)로 점프 → `lum<lo` 본문 획이 lo(232.8)로 끌어올려짐(대비 붕괴). **수정**: ① `_soft_white_stretch` 재작성 — `lum<=lo` 원본 보존(gain=1) + `lo~hi` smoothstep 단조 증가 + `hi↑` 255, 흑점 `lo=_ink_black_point`(**Otsu 이봉분리 잉크 하단**·전체 면적 p1.5 아님) + 포화 가드(스트레치 적용 화소의 255 포화 ≤95%·배경 자연 백색 제외 — 이미 흰 면 가드 과도작동 방지) ② `enhance_paper` before/after 메트릭 정정 — **before=원본(divide 전) 휘도+원본 배경 조명맵 중앙값**, **after=최종 결과 휘도+최종 배경 중앙값(재계산)** (구현은 before=divide후·bg_med 전후 동일값 → '전/후' 표 아님) ③ 회귀 테스트 4건(`TestStretchInkPreservation01`: 희소 잉크 직접·글자 3~5% 합성·저채도 촬영본·메트릭). **323면 실측**: 본문 p1 **2.4→0.0**(어두움)·mean 78.5→70.0·배경 251.6→252.0·frac<128 0.0065 보존·before bg_med **202.0→after bg_med 251.0**. **607면 재조립 재실행**: `all_pass=True`·**607/607**·용량 **결함 v2 340.25MB→수정 후 329.29MB**·총 **1170초(1.928초/면)**·조립 932.6초(1.536초/면)·기울기 207.4초(0.342초/면)·enhance **576적용/31스킵(skip_color)**·brightness **before(원본) p50=212.9/bg_med=208.0 → after(최종) p50=254.3/bg_med=243.0**·그림자 top 0.15/bottom 113.9/left 45.0/right 42.0 px(변경 없음)·size_normalize 캔버스 **(1724,2604)**·확대 606면·스케일 1.0~1.261(mean 1.237)·기울기 중앙값 0°·p95 0.5°·max 10°·no_bbox_fallback **7면**·순백 0·폭주 0. 단위테스트 **46→50건**(기존 포함 **97건** 통과)·하네스 0건·CJK 0건·백업 `_old-270101.03.pdf`(결함 v2 356,778,422 bytes 보존)·미리보기 `_preview_v2\` 갱신(pg_323/472 × original/v1/v2·**v2 텍스트 진하게 확인** — pg323 잉크 p1=1.0/mean=74.1). PR #46.
- **P01-02-18 v3 클린 스캔 정식 병합·607면 재조립 완료 (2027-01-02)** — 이슈 #41: 검증된 v3 프로토타입을 정식 병합. **3중 결정론적 자동 게이트**(원본 휘도/채도 기준·순서 고정 `skip_uniform` → `skip_dark_or_photo` → `skip_color(vivid_ratio>=0.05)`)로 스킵 면은 원본 보존, 통과 면만 **v3 클린 스캔**(① 책상/여백 마스킹 120px 제한 해제·`bbox+20px` 보호 → ② 중립 그레이스케일 → ③ 큰 커널 조명 평탄화+L=Otsu 잉크 보존 스트레치(`lo=p2(ink)`·`hi=p12(paper)`) → ④ 약한 샤프닝). `_analysis_report.json/.md`에 판정 사유별 면 수·게이트 임계값·면별 `bg_med`/`ink_p1` 전/후·`crop_px` 기록. 단위테스트 **50→64건**(기존 포함 파이프라인 **111건** + scripts **75건** 통과)·하네스 **0건**·CJK 0건·원본 zip 10면 사전 대조 **10/10 일치**. **`만들어진신_리차드도킨스` 607면 CPU 재조립**(`--enhance-paper auto --trim-shadow auto --normalize-size max --mode analysis`, GPU/로모 무접촉): `all_pass=True`·**607/607**·용량 **329.29→313.41MB**·총 **1178.8초(1.942초/면)**(조립 891.1초·기울기 256.6초·검증 0.6초)·게이트 **v3_clean 596·skip_dark_or_photo 10·skip_color 1·skip_uniform 0**·밝기 중앙값 p50 **205.8→255.0**·`bg_med` **199.0→245.0**·대조면 48·472(어두운 반전 박스) 보존 / 606 `bg_med` 193→248·607 197→252·323 202→255·그림자·책상 마스킹 최대 489px·`no_bbox_fallback` 7면·순백 0·폭주 0·자동 백업 `_old-270102.01.pdf`·`_old-270101.01~03.pdf`·원본 zip 무변경. PR #48.
- **P01-02-19 하네스 마감 1차 완료 (2027-01-02)** — 구현 집중 단계(P01-02-14~18-01)의 관리 마감. ① **#42 추가 코멘트 2건**: 엔진↔관리서비스 통신 원칙("DB 직접 접속 금지 · API 전용" — control API 4종 초안·장애 시 로컬 JSON 보존 후 idempotent 재전송) + `main` 배포 정책 조정(`stg` 검증 통과 시 `main` 자동 반영 허용·수동 `main` 정책 예외·`default_branch=dev`는 추후 확정). ② **잔여 `task/*` 6개 안전 대조**: `ahead_by: 0` 5개 삭제(`18-v3-clean`·`18-01-typo`·`06-frengine-verify`·`11-check-cjk`·`12-cjk-unified-rule`) · `ahead_by: 2` 1개(`08-accuracy-boost`, 닫힌 PR #19 중복 보고서) 보존. ③ **문서 세트**: 사안별 회고(P01-02-14~18-01, 이슈·오류케이스·논의 주제·협의과정·확정결과 + Keep/Problem/Try) · 아키텍처 설계 결정 15건 · 백로그 현행화(#1·#37·#41·#42 + `BKL-OCR-001`~`006` + 로컬 스크립트 별도 어댑터 원칙) · `#세션프롬프트` 인수인계. ④ **PR #52 → `dev` 머지 → PR #53 `dev→stg` 승급** · `check_harness` 오류 0건·CJK 0건·CI pass·`compare/stg...dev ahead_by: 0`. **13권 배치(`PID 14096`)·JKWS 로컬 저장소 무접촉.**
- **P02-01 control/ 골격 완료 (2027-01-02)** — 이슈 #42: jkub 관제탑 경량 FastAPI 스텁 신설. control/ 7파일(Dockerfile python:3.12-slim·non-root uid 10001·HEALTHCHECK·uvicorn app_stub:app, .dockerignore .env·*.md·__pycache__ 제외, requirements.txt fastapi·uvicorn[standard]·pydantic-settings, app_stub.py — GET /health 200·GET / 안내·/worker/claim·/heartbeat·/pages·/complete 4종 X-API-Key/Bearer secrets.compare_digest 검사: 미입력 401·불일치 403·미설정/CHANGE_ME 503·통과 501, init-ocr-ops.sql — ocr_ops 스키마 books·sources·pages·ocr_batches(mode service/analysis/test)·audit_logs·updated_at 트리거, test_control_stub.py, README.md). 환경별 docker-compose.yml은 _docker\jkpdfocr.{dev,stg,prd}\에서 관리하고 .env는 Git 제외. py_compile OK·control 단위테스트 OK·scripts 75/75·check_harness 오류 0건·CJK 0건·CI pass·PR #54 → dev 머지 → PR 승급(dev→stg, compare/stg...dev ahead_by: 0).
- **P02-03 공통 OCR 비동기 연동·장애복구 설계 문서 (2027-01-02)** — 이슈 #42: 2027-01-02 확정·실측 완료한 ① QNAP 실물 개통 현황(`DataVol1` 스토리지 풀 1 스냅샷 12개 활성, `svc_ocr`·`svc_files`·`worker_ocr`·`worker_file`, `jkub` `/mnt/nas/svc_ocr` ↔ `JKWS` `Z:\svc_ocr` 왕복 `ok`) ② NAS 단절 지연 처리 4원칙 ③ 공통 5단계 상태·UX 계약 ④ 예약 우선 6단계·5구간 자동 복구·Outbox·Reconciler ⑤ `_docker` 환경 파일·`BKL-OCR-005` 2단계·`007`·`008` 연계를 [비동기 연동·장애복구 설계](/docs/02.설계/02.아키텍처/270102_공통_OCR_비동기_연동_및_장애복구_설계.md)로 신설. 문서 4파일만 변경(코드 0건)·`check_harness` 오류 0건·CJK 0건·scripts 75/75 PASS·CI pass·PR #58 → dev 머지 → PR 승급(dev→stg, `compare/stg...dev ahead_by: 0`).
- **다음 태스크**: 13권 v3 CPU 재조립(`PID 14096`) 완료 확인 → `BKL-OCR-001` 로컬 전용 스크립트 별도 어댑터 취합 → `BKL-OCR-005` #42 공통 OCR 엔진 호스트 2단계(control 실제 앱·`ocr_ops` 연동) → `BKL-OCR-003` #41 잔여(표지·끝지·자동 목차) / `BKL-OCR-004` #37 로모 GPU 양보 → `BKL-OCR-002` `default_branch=dev` 검토.

## 2. 활성 태스크

| 태스크 | 이슈 | 브랜치 | 상태 | 관계 (선행/보류/전환 사유) | 완료조건(DoD) 요약 | 담당 |
| --- | --- | --- | --- | --- | --- | --- |
| P01-02-02 선례 재사용 분석 | #1 | `task/P01-02-02-layer-audit-JKWS` | **완료** (PR #10) | 선행: P01-02-01 실측 / 후속: 보스 C안 결정 | 3분류 매핑 + 레이어 실사 + 레버 검토 | 보스 |
| P01-02-03 C안 엔진 비교평가 | #1 | `task/P01-02-03-engine-eval-JKWS` | **완료** (PR #12) | 선행: P01-02-02 (A안 ineffective) / 후속: 보스 엔진 전환 결정 | 양 엔진 벤치 + 비교표 + 권고 | 보스 |
| P01-02-04 RapidOCR 품질 검증 | #1 | `task/P01-02-04-quality-verify-JKWS` | **완료** (PR #14) | 선행: P01-02-03 (엔진 비교) / 후속: 보스 전환 결정 | 검출 스윕 + 텍스트 대조 + 한글 모델 검증 + 결론 | 보스 |
| P01-02-05 최종 인식률 테스트 | - | (로컬) | **완료** (2026-12-30) | 선행: P01-02-04 / 후속: 다음 세션 Searchable PDF | TC8(30p) + TC9(472p) 인식률·속도 측정 | 보스 |
| P01-02-06 FREngine 재사용 검증 | - | `task/P01-02-04-quality-verify-JKWS` | **완료** (2026-12-30) | 선행: P01-02-05 (CZUR 발견) / 후속: 보스 TC10 결정 | CZUR 내장 FREngine 호출 검증 + 판정 + 잔재 정리 | 보스 |
| P01-02-07 Tesseract 5 검증 (TC10) | - | `task/P01-02-07-tesseract-verify-JKWS` | **완료** (2026-12-30) | 선행: P01-02-06 (FREngine 종료) / 후속: Searchable PDF 파이프라인 | Tesseract 5 + OCRmyPDF 30면 인식률·속도·출력형식 검증 | 보스 |
| P01-02-08 TC11 엔진 비교·472면 완주 | #1 | `task/P01-02-08-09-tc11-summary` | **완료** (2026-12-31) | 선행: P01-02-07 / 후속: P01-02-09 | 12면 골드셋 6종 비교 + PepperOCR-VL 472면 + 환각 가드 실증 | 보스 |
| P01-02-09 BBox A/B·v2 `_byImg.pdf` 완주 | #1 | `task/P01-02-08-09-tc11-summary` | **완료** (2026-12-31) | 선행: P01-02-08 / 후속: P01-02-10 | OCRia-nano BBox + v2 역매핑 + 472면 PDF `ALL PASS` + Foxit 시각 검증 | 보스 |
| P01-02-10 배치 자동화·정규화·3건 보고서 | #1 | `task/P01-02-10-nightly-batch-JKWS` | **완료** (2026-12-31) | 선행: P01-02-09 | 3줄 정규화·고아 줄·`nightly_batch.py`·안전장치 3종·보고서 3건 | 보스 |
| P01-02-11 check_cjk 자동 검사 이식 | #27 | `task/P01-02-11-check-cjk-JKWS` | **완료** (2026-12-31) | 선행: P01-02-10 / 후속: 없음 | check_harness 규칙 7 `check_cjk` + 단위테스트 20건 + 기존 문서 혼입 0건 | 보스 |
| P01-02-12 CJK 방지 통일 룰셋 반영 | - | `task/P01-02-12-cjk-unified-rule-JKWS` | **완료** (2026-12-31) | 선행: P01-02-11 / 후속: 없음 | 괄호 예외 폐지 + 잔여 CJK 하드 오류 + 단위테스트 21건 | 보스 |
| P01-02-13 `--run` 실전 러너·zip 하위폴더 | - | `task/P01-02-13-nightly-runner-JKWS` | **완료** (2026-12-31) | 선행: P01-02-10 / 후속: 보스 실전 배치 실행 | `--run` 2단계 시분할 + zip 재귀 추출 + 단위테스트 11건 + dry-run 3건 | 보스 |
| P01-02-15 3대 버그 수정 (#35 #36 #38) | #35 #36 #38 | `task/P01-02-15-batch-bugfixes-JKWS` | **완료** (PR #39) | 선행: P01-02-13 / 후속: 배치 재기동(보스 지시) | 3대 버그 수정 + 단위테스트 7건 + 기존 47건·회귀·하네스 통과 | 보스 |
| P01-02-16 1차 프로토타입: 이미지 후처리 | #41 | `task/P01-02-16-postprocess-proto-JKWS` | **완료** (PR #43) | 선행: P01-02-15 / 후속: 기울기 보정·품질 튜닝 | 후처리 모듈 4종 + nightly_batch 통합 + 단위테스트 20건 + 607면 프로토타입 all_pass | 보스 |
| P01-02-17 후처리 v2: 백화 스트레치·trim→enhance·크기 표준화 | #41 | `task/P01-02-17-postprocess-v2-JKWS` | **완료** (PR #45) | 선행: P01-02-16 / 후속: 표지·끝지 교체·자동 목차 | auto 순백화 스트레치 + 그림자 검출 버그 수정 + 크기 표준화 + 607면 재조립 all_pass + 단위테스트 46건 | 보스 |
| P01-02-17-01 auto 스트레치 본문 획 보존 수정 | #41 | `task/P01-02-17-01-stretch-fix-JKWS` | **완료** (PR #46) | 선행: P01-02-17 (검증 피드백) / 후속: 표지·끝지 교체·자동 목차 | lo=Otsu 잉크 하단 + lum<=lo 보존 + before/after 메트릭 정정 + 607면 재조립(329.29MB) + 단위테스트 50건 | 보스 |
| P01-02-18 v3 클린 스캔 정식 병합·607면 재조립 | #41 | `task/P01-02-18-v3-clean-JKWS` | **완료** (PR #48) | 선행: 10장 v3 비교 실험·P01-02-17-01 / 후속: 표지·끝지 교체·자동 목차·배치 적용 | 3중 게이트+v3 클린 스캔 정식 병합 + 단위테스트 64건 + 607면 재조립 all_pass + 게이트 보고서 | 보스 |
| P01-02-19 하네스 마감 1차(문서·이슈·브랜치 정리) | #42 | `task/P01-02-19-harness-close-JKWS` | **완료** (PR #52) | 선행: P01-02-18-01 / 후속: 13권 완료 확인·`BKL-OCR-001` | #42 코멘트 보강 + `task/*` 6개 대조(5 삭제·1 보존) + 사안별 회고·아키텍처 결정·백로그·`#세션프롬프트` + `dev→stg` 승급 | 보스 |
| P02-01 control/ 골격 (경량 FastAPI 스텁) | #42 | task/P02-01-control-skeleton-JKWS | **완료** (PR #54) | 선행: P01-02-19 / 후속: BKL-OCR-005 control 실제 구현 | control/ 7파일 + 인증 4상태(401/403/503/501) + 단위테스트 + 하네스 0건 + dev→stg 승급 | OpenCode |
| P02-03 공통 OCR 비동기 연동·장애복구 설계 문서 | #42 | task/P02-03-async-ocr-recovery-doc | **완료** (PR #58) | 선행: P02-01·P02-02 / 후속: BKL-OCR-005 2단계 | QNAP 실물 개통·NAS 단절 4원칙·5단계 상태·원자적 6단계·Outbox·Reconciler 문서 + README·STATUS 갱신 + 하네스 0건·CJK 0건 | Pickle |

## 3. 완료된 태스크

| 태스크 | 내용 | 결과 | 참고 |
| --- | --- | --- | --- |
| P01-01 저장소 부트스트랩 | llok 하네스 자산 이식·docs 골격·검사기 | PR #2 `dev` 머지 완료 | [#2](https://github.com/jkoogit/jkPdfOcr/pull/2) |
| P01-01 하네스 정의 수정 | 태스크정리·승급 자율화, 태스크검토 에스컬레이션 재정의 | PR #3 `dev` 머지 완료 | [#3](https://github.com/jkoogit/jkPdfOcr/pull/3) |
| P01-02-01 환경 실측 점검 | OCR 엔진 API 계약·처리량 실측 | 실측 문서 기록 | [실측 벤치](/docs/05.학습/03.실험/261227_실측_OCR엔진_API_계약_및_처리량_벤치.md) |
| P01-02-02 선례 재사용 분석 | PDFit 3분류 매핑 + 샘플 레이어 실사 | PR #10 `dev` 머지 + PR #11 `dev→stg` 승급(stg=b499286) | [선례 재사용 분석](/docs/05.학습/03.실험/261228_선례재사용분석_PDFit_텍스트레이어_3분류_매핑.md) |
| P01-02-03 C안 엔진 비교평가 | PaddleOCR 기각 + RapidOCR 벤치 | PR #12 `dev` 머지 + PR #13 `dev→stg` 승급(stg=cc3c93b) | [엔진 비교평가](/docs/05.학습/03.실험/261228_C안_엔진비교평가_PaddleOCR_vs_easyocr.md) |
| P01-02-04 RapidOCR 품질 검증 | 검출 스윕 + 한글 모델 검증 | PR #14 `dev` 머지 (draft) | [품질 검증 테스트](/docs/05.학습/03.실험/261228_RapidOCR_품질검증_테스트.md) |
| P01-02-05 최종 인식률 테스트 | TC8(30p) + TC9(472p) + 동시성 분석 + CZUR 발견 | 로컬 완료 (2026-12-30) | 결과 폴더: `D:\dev\resource\pdf-ocr\res_ocr_czur\` |
| P01-02-06 FREngine 재사용 검증 | CZUR 내장 ABBYY FREngine 12.5 호출 검증 8단계 | **운영 실패 판정** — 초기화 성공, COM 인터페이스 차단 | [검증 보고서](/docs/05.학습/03.실험/261230_FREngine_검증_테스트보고서.md) |
| P01-02-07 Tesseract 5 검증 (TC10) | Tesseract 5.5.6+OCRmyPDF 30면 검증 | **인식률 76.85%**(+19.6%p) + 2.1초/면 + **한글 공백 결함 발견** → 자체 조립 권고 | [TC10 검증 보고서](/docs/05.학습/03.실험/261230_Tesseract_OCRmyPDF_검증_테스트보고서.md) |
| P01-02-08 TC11 엔진 비교·472면 완주 | 12면 골드셋(7,869자) 6종 + PepperOCR-VL 472면 + 환각 가드 | **CER_raw 7.56%**(micro 6.51%) · 472면 38.9분(유사도 0.896) · 오탐 0 가드 | [TC11 통합 보고서](/docs/05.학습/03.실험/261231_TC11_PepperOCR-VL_OCRia-nano_통합검증_보고서.md) |
| P01-02-09 BBox A/B·v2 `_byImg.pdf` 완주 | OCRia-nano BBox + Gutter 2단 + v2 역매핑 + Tz + baseline 0.28 | **795.44 MB · 472면 `ALL PASS`** · Foxit 검증 · `req_done\261231\` 이동 | [TC11 통합 보고서](/docs/05.학습/03.실험/261231_TC11_PepperOCR-VL_OCRia-nano_통합검증_보고서.md) |
| P01-02-10 배치 자동화·정규화·3건 보고서 | 3줄 정규화 + 고아 줄 문맥 연결 + `nightly_batch.py` + 안전장치 3종 | **단위 21/21·안전장치 8/8·5면 스모크 5.0초 `ALL PASS`** · 보고서 3건 | [상세 기술 보고서](/docs/05.학습/03.실험/261231_P01-02-10_OCR파이프라인_상세_기술보고서.md) |
| P01-02-11 check_cjk 자동 검사 이식 | `llok` S12(`BKL-INFRA-011`) 규칙 7 이식 + 허용 패턴 엄격화(S12 허점 보완) + 단위테스트 20건 + 기존 혼입 1건(2자) 정정 | **check_harness 오류 0건(44문서)·단위테스트 20/20+54/54** | [#27](https://github.com/jkoogit/jkPdfOcr/issues/27) |
| P01-02-12 CJK 방지 통일 룰셋 반영 | 괄호 예외 폐지(`ALLOWED_CJK_PAREN_RE` 삭제) — 코드블록·인라인 백틱만 허용 + 잔여 CJK 하드 오류 + 단위테스트 21건 갱신 | **check_harness 오류 0건·단위테스트 21/21** | PR #31 |
| P01-02-13 `--run` 실전 러너·zip 하위폴더 | 2단계 시분할 러너(로모 시분할 + PepperOCR-VL + OCRia-nano) + zip `os.walk` 재귀 추출 + 임시정리·원본이동 + 단위테스트 11건 | **단위 11/11·기존 29/29·dry-run 3건(604+639+472면)** | - |
| P01-02-15 3대 버그 수정 | #35 `restart_lomo` 따옴표 이스케이프 + #36 `build_pdf` 캐시 이상 면 이미지 전용 폴백(50% 초과 시 중단) + #38 `stop_lomo` 자기 PID 방어 | **신규 단위 7/7·기존 포함 47/47·폭주 회귀 ALL PASS·하네스 오류 0건** | [PR #39](https://github.com/jkoogit/jkPdfOcr/pull/39) |
| P01-02-16 1차 프로토타입: 이미지 후처리 | `image_postprocess.py` 4종(흰종이 보정·그림자 마스킹·기울기 측정·`_old` 백업) + `nightly_batch.py` 통합(`--enhance-paper`·`--trim-shadow`·`--mode`·`--rebuild`) + JPEG(q85) 재인코딩 | **단위 20/20·기존 포함 67/67·하네스 0건·607면 all_pass·200.53→249.78MB(1.25배)·0.846초/면** | [PR #43](https://github.com/jkoogit/jkPdfOcr/pull/43) |
| P01-02-17 후처리 v2 | auto 순백화 스트레치(soft knee) + trim→enhance 순서 수정 + 1px 조기 break 제거(밴드 완충) + 크기 표준화(`--normalize-size max`·BBox 2차 변환 오차 0) + 607면 재조립 | **단위 46/46·기존 포함 93/93·하네스 0건·607면 all_pass·249.78→340.25MB(1.36배)·1.982초/면·그림자 bottom 5.6→113.9px·캔버스 (1724,2604)·확대 606면** | [PR #45](https://github.com/jkoogit/jkPdfOcr/pull/45) |
| P01-02-17-01 auto 스트레치 본문 획 보존 수정 | `_soft_white_stretch` 재작성(lo=Otsu 잉크 하단·lum<=lo 보존·적용 화소 포화 가드) + `enhance_paper` before/after 메트릭 정정(before=원본·after=최종+최종배경) + 회귀 테스트 4건 + 607면 재조립 재실행 | **단위 50/50·기존 포함 97/97·하네스 0건·607면 all_pass·결함 v2 340.25→329.29MB·1.928초/면·본문 p1 2.4→0.0·bg_med 208→243·백업 .03 보존** | [PR #46](https://github.com/jkoogit/jkPdfOcr/pull/46) |
| P01-02-18 v3 클린 스캔 정식 병합 | 3중 자동 게이트(`skip_uniform`/`skip_dark_or_photo`/`skip_color(vivid_ratio)`/`v3_clean`) + 책상 마스킹(120px 해제·`bbox+20px` 보호) + 중립 그레이·큰 커널 평탄화·Otsu 잉크 스트레치·샤프닝 + 게이트 보고서(`gate`) + 회귀 테스트 14건 + 607면 CPU 재조립 | **단위 64/64·기존 포함 111/111(scripts 75/75)·하네스 0건·10면 사전 대조 10/10·607면 all_pass·329.29→313.41MB·1.942초/면·v3_clean 596/dark 10/color 1/uniform 0·bg_med 199→245** | [PR #48](https://github.com/jkoogit/jkPdfOcr/pull/48) |
| P01-02-19 하네스 마감 1차 | #42 코멘트 2건(엔진↔관리 API 통신 원칙·`main` 배포 정책) + 잔여 `task/*` 6개 안전 대조(5 삭제·1 보존) + 사안별 회고(P01-02-14~18-01)·아키텍처 설계 결정·백로그 현행화·`#세션프롬프트` + `docs/STATUS.md` 갱신 | **check_harness 오류 0건·CJK 0건·CI pass·`compare/stg...dev ahead_by: 0`** | [PR #52](https://github.com/jkoogit/jkPdfOcr/pull/52) |
| P02-01 control/ 골격 | jkub 관제탑 경량 FastAPI 스텁 control/ 7파일 + ocr_ops 스키마 SQL + 단위테스트 | **py_compile OK·단위 OK·scripts 75/75·하네스 0건·CJK 0건·CI pass** | [PR #54](https://github.com/jkoogit/jkPdfOcr/pull/54) |

## 4. 확정된 다음 작업 대상 (세분화 계획 — 보스 지시: 대형 작업 분할)

- ~~**P01-02-02** 선례 재사용 분석~~ — **완료** (PR #10): A안 ineffective 판정 → 보스 C안 결정 대기
- ~~**P01-02-03** C안 엔진 비교평가~~ — **완료** (PR #12): RapidOCR 4.5~4.9x 속도 우위
- ~~**P01-02-04** RapidOCR 품질 검증~~ — **완료** (PR #14): 한글 모델 교체가 해법
- ~~**P01-02-05** 최종 인식률 테스트~~ — **완료** (2026-12-30): TC8+TC9 + 동시성 분석 + CZUR 발견
- ~~**P01-02-06** FREngine 재사용 검증~~ — **완료** (2026-12-30): 운영 실패 판정 + 잔재 정리 + 보고서 ([검증 보고서](/docs/05.학습/03.실험/261230_FREngine_검증_테스트보고서.md))
- ~~**P01-02-07** Tesseract 5 검증 (TC10)~~ — **완료** (2026-12-30): 인식률 76.85% + 한글 공백 결함 발견 + 자체 조립 권고 ([TC10 검증 보고서](/docs/05.학습/03.실험/261230_Tesseract_OCRmyPDF_검증_테스트보고서.md))
- **다음 결정 (보스)**: **Searchable PDF 파이프라인 구축(P01-02-08~)** 진행 — Tesseract raw + 자체 reportlab/pypdf 조립, 인식률 90%+ 보강 실험 여부
- **다음 세션 (P01-02-08~)**: 핸드폰 촬영 이미지(472쪽) → Tesseract OCR → 자체 조립 → **Searchable PDF** 생성 파이프라인 구축
- **P01-03-01** PRD: 9대 기능 → 요건 매핑 / **P01-03-02** 출판 용어 → 코드 마스터
- **P01-04-01** 아키텍처 (파이프라인·폴더 라이프사이클·**처리량 전략**) / **P01-04-02** 데이터 모델 DDL(8테이블) / **P01-04-03** API 계약 (엔진 어댑터·로모·내부)

## 5. 기준 이슈

- [#1 [0001-PLAN] jkPdfOcr 킥오프 — PDF OCR 파이프라인 기획·설계·분석](https://github.com/jkoogit/jkPdfOcr/issues/1) (OPEN)
- [#37 [기획] 로모 우선 GPU 자동 양보](https://github.com/jkoogit/jkPdfOcr/issues/37) (OPEN)
- [#41 [기획] 후처리 보정 옵션 5종](https://github.com/jkoogit/jkPdfOcr/issues/41) (OPEN)
- [#42 [기획] 공통 OCR 엔진 호스트 — 비동기 공정 큐·캐시·장애 폴백·분석 관리 DB/API](https://github.com/jkoogit/jkPdfOcr/issues/42) (OPEN)

## 6. 확정 결정 요약

- 언어: **Python + pypdfium2** (실측 벤치: 300DPI 7.2쪽/초)
- DB: **ocr_dev** @ 192.168.219.125:35432 (신규 생성)
- 출력: **C안** — JSON(SSOT)+Markdown+searchable PDF (조립: reportlab+pypdf)
- 로모: **비전 지원 확인** — 5역할(영역분류·보정·구조파싱·품질평가·시각재검토)
- 규모: **단일 파일 700MB** (≈1,500쪽)
- 처리: **페이지 체크포인트 + 문서 조립**
- **하네스 모델(보스 지시 2026-12-27)**: 태스크정리(PR·`dev` 머지)·태스크승급(`dev→stg`)은 **승인 없이 자율 처리**. `태스크검토`는 처리 중 **이슈 발생 시 발행하는 에스컬레이션 단계**(중단→보스 개입). `stg→main`은 보스 승인 유지.
- ⚠️ **OCR 처리량 실측 정정 (P01-02-01)**: A4 300DPI당 **81초** (기존 50~125분 추정 붕괴) → 1500쪽 직렬 34시간/세마포어2 17시간. 대응: 텍스트레이어 우선 스킵·DPI 전략·엔진 비교 평가(보스 결정) — [실측 문서](/docs/05.학습/03.실험/261227_실측_OCR엔진_API_계약_및_처리량_벤치.md)
- ⚠️ **샘플 레이어 실사 (P01-02-02)**: 700MB 샘플(실제 **472면**) 텍스트레이어 보유율 **0%** — 순수 스캔본 확정 → **A안(텍스트레이어 스킵) 본 샘플 ineffective**. 실제 페이지 실측 ~84초/면(합성 일치) → 472면 직렬 ~11시간/세마포어2 ~5.5시간. 이전 OCR 출력본(`res_ocr_czur`) 발견(465/472면 레이어, 품질 중간) — [선례 재사용 분석](/docs/05.학습/03.실험/261228_선례재사용분석_PDFit_텍스트레이어_3분류_매핑.md)
- ⚡ **C안 엔진 비교평가 (P01-02-03)**: PaddleOCR 3.8.0 네이티브 Windows 기각(oneDNN/PIR) → **RapidOCR(ONNX) 대안 평가**: 면 100·300 실측 **~17s/면 (easyocr ~84s 대비 4.5~4.9x)** → 472면 직렬 ~2.2시간(5배 단축). 단, 검출 영역수 9~10 vs 32~33 → **품질 검증 선행 필요**. 보스 결정 대기 — [엔진 비교평가](/docs/05.학습/03.실험/261228_C안_엔진비교평가_PaddleOCR_vs_easyocr.md)
- 🔍 **RapidOCR 품질 검증 (P01-02-04)**: ① 검출 해상도 가설 **기각**(해상도 2.5x↑ → 영역수 9→12 소폭) ② 기본(ch)모델 **한글 인식 불가**(커버리지 12.9%) ③ **한글 모델 교체가 해법**(면100 6%→70%, 11면 평균 **커버리지 55.6%·easyocr 대비 1.9x·472면 ~5.7시간**) ④ 커버리지 55.6%는 기준(80%) 미달이나 베이스라인 오류로 과소평가 가능성. **보스 결정 대기**(전환 vs 유지 vs 격차 규명) — [품질 검증 테스트](/docs/05.학습/03.실험/261228_RapidOCR_품질검증_테스트.md)
- 📊 **최종 인식률 테스트 (P01-02-05, 2026-12-30)**: ① **TC8(30p)**: JKWS CPU OCR 5.63% / +로모 43.34% / jkub OCR **57.29%** / +로모 51.31% ② **TC9(472p)**: jkub OCR 전체 완료, 평균 79.8초/페이지, 총 ~10.5시간 ③ **동시성 분석**: 로모(basalt)가 GPU 90%+VRAM 점유 → OCR은 CPU 모드만 현실적 ④ **로모 보정 역효과**: jkub OCR 보정 시 인식률 감소(57.29%→51.31%) — 프롬프트 최적화 필요 ⑤ **CZUR 스캐너 발견**: "Searchable PDF" 내보내기 옵션 → 원본 이미지 + 텍스트 레이어가 최종 목표 — 결과 폴더: `D:\dev\resource\pdf-ocr\res_ocr_czur\`
- 🔬 **FREngine 재사용 검증 (P01-02-06, 2026-12-30)**: CZUR 내장 **ABBYY FREngine 12.5** 호출 검증 — ① 32비트 P/Invoke `InitializeEngine` **성공(S_OK, 빈 문자열 라이선스)** ② 그러나 COM 인터페이스(IEngine) 호출 경로 전부 차단: interop 어셈블리 .NET Standard facade 미스매치 / IID 추출 4종 실패 / IDispatch는 지원하나 TypeLib 미등록(0x8002801D) ③ ABBYY Licensing Service 미실행 실사 ④ **운영 실패 판정·종료** — 잔재 정리 완료(tools/ 33개 삭제, 코드·결과 보고서에 보존) ⑤ 후속: **Tesseract 5 + OCRmyPDF(TC10)** 기대치 60~80%(90%+ 미달 전망), 472면 ~30~60분 — [검증 보고서](/docs/05.학습/03.실험/261230_FREngine_검증_테스트보고서.md)
- 🤖 **Tesseract 5 검증 (P01-02-07, TC10, 2026-12-30)**: Tesseract 5.5.6+OCRmyPDF 17.16.1 30면 검증 — ① **인식률 76.85%**(E1 메트릭, jkub 57.29% 대비 **+19.6%p**, 목표 90%+ 미달) ② **속도 2.1초/면**(easyocr ~80초 대비 **~40배**, 472면 ~17분) ③ 전처리(OpenCV CLAHE/이진화) 효과 미미(77.42%/75.64%) ④ **OCRmyPDF 텍스트레이어 한글 공백 결함 발견**(fpdf2 공백 억제 25.72% / sandwich 과분할 52.58%, 업스트림 [#1798](https://github.com/ocrmypdf/OCRmyPDF/issues/1798)) ⑤ **권고: Tesseract raw + 자체 reportlab/pypdf 조립**(OCRmyPDF 한글 결함 회피) — [TC10 검증 보고서](/docs/05.학습/03.실험/261230_Tesseract_OCRmyPDF_검증_테스트보고서.md)

| 일자 | 세션 | 태스크 | 작업자 | 작업내용 | 생성에이전트 | 모델 | 참고문서 | 비고 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 2026-12-27 | P01 | P01-01 | 보스 | STATUS.md 신설 (P01 세션 현황 초기화) | OpenCode | Qwen4-35B | - | [0001-01] |
| 2026-12-27 | P01 | P01-02-01 | 보스 | OCR 엔진 실측 결과 반영·태스크 세분화 계획 | OpenCode | Qwen4-35B | [실측 벤치](/docs/05.학습/03.실험/261227_실측_OCR엔진_API_계약_및_처리량_벤치.md) | 보스 지시: 대형 작업 분할 |
| 2026-12-27 | P01 | P01-01 | 보스 | 하네스 정의 수정: 정리·승급 자율화, 검토는 에스컬레이션 | OpenCode | Qwen4-35B | - | 보스 지시 2026-12-27 |
| 2026-12-27 | P01 | P01-02-01 | 보스 | dev→stg 승급(PR #5) + 세션 1단계 회고 | OpenCode | Qwen4-35B | [회고](/docs/03.개발/06.회고/261227_회고-P01_세션1단계_부트스트랩-하네스-실측.md) | 세션정리 |
| 2026-12-28 | P01 | P01-02-02 | 보스 | 선례 재사용 분석: PDFit 3분류 매핑 + 샘플 레이어 실사(0% → A안 ineffective) + 실제 페이지 실측 | OpenCode | Qwen4-35B | [선례 재사용 분석](/docs/05.학습/03.실험/261228_선례재사용분석_PDFit_텍스트레이어_3분류_매핑.md) | [0001-05] PR #10 |
| 2026-12-28 | P01 | P01-02-03 | 보스 | C안 엔진 비교평가: PaddleOCR 기각 + RapidOCR 4.5~4.9x 속도 우위 | OpenCode | Qwen4-35B | [엔진 비교평가](/docs/05.학습/03.실험/261228_C안_엔진비교평가_PaddleOCR_vs_easyocr.md) | [0001-06] PR #12 |
| 2026-12-28 | P01 | P01-02-03 | 보스 | dev→stg 승급(PR #13, stg=cc3c93b) + 하네스 일과처리 규칙 현행화 | OpenCode | Qwen4-35B | - | 태스크승급 |
| 2026-12-29 | P01 | P01-02-04 | 보스 | RapidOCR 품질 검증: 기본모델 한글불가 + 한글모델 해법(1.9x·커버리지 55.6%) | OpenCode | Qwen4-35B | [품질 검증 테스트](/docs/05.학습/03.실험/261228_RapidOCR_품질검증_테스트.md) | [0001-07] PR #14 |
| 2026-12-30 | P01 | P01-02-05 | 보스 | 최종 인식률 테스트: TC8(30p)+TC9(472p) + 동시성 분석 + CZUR 발견 | OpenCode | Qwen4-35B | 결과 폴더: `D:\dev\resource\pdf-ocr\res_ocr_czur\` | 세션정리 |
| 2026-12-30 | P01 | P01-02-06 | 보스 | FREngine 재사용 검증: 운영 실패 판정 + 잔재 정리 + 보고서 + Tesseract 기대치 분석 | OpenCode | Qwen4-35B | [검증 보고서](/docs/05.학습/03.실험/261230_FREngine_검증_테스트보고서.md) | [0001-08] PR #15 |
| 2026-12-30 | P01 | P01-02-06 | 보스 | dev→stg 승급(PR #16, stg=a78fc4b) — P01-02-04~06 반영 | OpenCode | Qwen4-35B | - | 태스크승급 |
| 2026-12-30 | P01 | P01-02-07 | 보스 | TC10 Tesseract 5+OCRmyPDF 검증: 인식률 76.85% + 한글 공백 결함 발견 + 자체 조립 권고 | OpenCode | Qwen4-35B | [TC10 검증 보고서](/docs/05.학습/03.실험/261230_Tesseract_OCRmyPDF_검증_테스트보고서.md) | [0001-10] |
| 2026-12-30 | P01 | P01-02-07 | 보스 | dev→stg 승급(PR #18, stg=6762e99) — P01-02-07 반영 | OpenCode | Qwen4-35B | - | 태스크승급 |
| 2026-12-31 | P01 | P01-02-08 | 보스 | TC11 12면 골드셋 6종 비교 + PepperOCR-VL 472면 완주 + 환각 가드 실증(오탐 0) | OpenCode/Pickle | Qwen4-35B | [TC11 통합 보고서](/docs/05.학습/03.실험/261231_TC11_PepperOCR-VL_OCRia-nano_통합검증_보고서.md) | 세션정리 |
| 2026-12-31 | P01 | P01-02-09 | 보스 | BBox A/B + Gutter 2단 + v2 역매핑 + 472면 `_byImg.pdf`(795MB) `ALL PASS` + `req_done\261231\` 이동 | OpenCode/Pickle | Qwen4-35B | [TC11 통합 보고서](/docs/05.학습/03.실험/261231_TC11_PepperOCR-VL_OCRia-nano_통합검증_보고서.md) | 세션정리 |
| 2026-12-31 | P01 | P01-02-08~09 | 보스 | dev→stg 승급(PR #22, stg=0675e6b7) — TC11 P01-02-08·09 반영 | Pickle | Qwen4-35B | - | 태스크승급 |
| 2026-12-31 | P01 | P01-02-08~09 | 보스 | P01 세션 3단계 회고: TC11 VLM OCR·Searchable PDF·피클 6세션 통합 (Keep/Problem/Try) | OpenCode | Qwen4-35B | [세션3단계 회고](/docs/03.개발/06.회고/261231_회고-P01_세션3단계_TC11-VLM-OCR-SearchablePDF-피클통합.md) | 세션정리 |
| 2026-12-31 | P01 | P01-02-08~09 | 보스 | dev→stg 승급 (PR #25, stg=f29f8a6) — P01 세션 3단계 회고·세션정리 반영 | OpenCode | Qwen4-35B | - | 태스크승급 |
| 2026-12-31 | P01 | P01-02-10 | 보스 | 배치 자동화·정규화·3건 보고서: 3줄 정규화 + 고아 줄 문맥 연결 + `nightly_batch.py` + 안전장치 3종 + 보고서 3건 + TC11 L52 정정 | OpenCode | Qwen4-35B | [상세 기술 보고서](/docs/05.학습/03.실험/261231_P01-02-10_OCR파이프라인_상세_기술보고서.md) | 태스크정리 |
| 2026-12-31 | P01 | P01-02-11 | 보스 | check_cjk 자동 검사 이식: check_harness 규칙 7 `check_cjk` 추가(허용 패턴 엄격화·S12 허점 보완) + 단위테스트 20건 + 기존 문서 혼입 1건(2자) 정정 | OpenCode | Qwen4-35B | [#27](https://github.com/jkoogit/jkPdfOcr/issues/27) | 태스크정리 |
| 2026-12-31 | P01 | P01-02-12 | 보스 | CJK 방지 통일 룰셋 반영: 괄호 예외 폐지(`ALLOWED_CJK_PAREN_RE` 삭제) — 코드블록·인라인 백틱만 허용, 잔여 CJK 하드 오류 + 단위테스트 21건 갱신 | OpenCode | Qwen4-35B | - | 태스크정리 |
| 2026-12-31 | P01 | P01-02-13 | 보스 | `--run` 실전 러너(2단계 시분할: 로모 시분할 + PepperOCR-VL + OCRia-nano) + zip 하위폴더 재귀 추출(`os.walk`) + 임시정리·원본이동 + 단위테스트 11건 + dry-run 3건 검증 | OpenCode | Qwen4-35B | - | 태스크정리 |
| 2027-01-01 | P01 | P01-02-15 | 보스 | 3대 버그 수정: `restart_lomo` 따옴표 이스케이프(#35) + `build_pdf` 캐시 이상 면 이미지 전용 폴백(#36) + `stop_lomo` 자기 PID 방어(#38) + 단위테스트 7건 | OpenCode | Qwen4-35B | [PR #39](https://github.com/jkoogit/jkPdfOcr/pull/39) | 태스크정리 |
| 2027-01-01 | P01 | P01-02-16 | 보스 | 1차 프로토타입: 이미지 후처리 모듈 4종 + nightly_batch 통합 + 607면 CPU 프로토타입(all_pass·1.25배) + JPEG(q85) 재인코딩 수정 | OpenCode | Qwen4-35B | [PR #43](https://github.com/jkoogit/jkPdfOcr/pull/43) | 태스크정리 |
| 2027-01-01 | P01 | P01-02-17 | 보스 | 후처리 v2: auto 순백화 스트레치 + trim→enhance 순서 수정 + 1px 조기 break 제거 + 크기 표준화(`--normalize-size max`) + 607면 재조립(all_pass·그림자 검출 20배+) + 단위테스트 46건 | OpenCode | Qwen4-35B | [PR #45](https://github.com/jkoogit/jkPdfOcr/pull/45) | 태스크정리 |
| 2027-01-01 | P01 | P01-02-17-01 | 보스 | auto 스트레치 본문 획 보존 수정: lo=Otsu 잉크 하단 + lum<=lo 보존 + before/after 메트릭 정정 + 607면 재조립(329.29MB·본문 p1 2.4→0.0) + 단위테스트 50건 | OpenCode | Qwen4-35B | [PR #46](https://github.com/jkoogit/jkPdfOcr/pull/46) | 태스크정리 |
| 2027-01-02 | P01 | P01-02-18 | 보스 | v3 클린 스캔 정식 병합: 3중 자동 게이트 + 책상 마스킹(120px 해제·bbox+20px 보호) + 조명 평탄화·Otsu 잉크 스트레치·샤프닝 + 게이트 보고서 + 607면 재조립(313.41MB·v3_clean 596/dark 10/color 1) + 단위테스트 64건 | Pickle | Qwen4-35B | [PR #48](https://github.com/jkoogit/jkPdfOcr/pull/48) | 태스크정리 |
| 2027-01-02 | P01 | P01-02-19 | Pickle | 하네스 마감 1차: #42 코멘트 보강(통신 원칙·main 배포 정책) + task/* 6개 대조(5 삭제·1 보존) + 사안별 회고·아키텍처 결정·백로그 현행화·#세션프롬프트 + dev→stg 승급 | Pickle | - | [회고](/docs/03.개발/06.회고/270102_회고-P01_세션4단계_사안별_오류케이스와_확정결과.md) | [PR #52](https://github.com/jkoogit/jkPdfOcr/pull/52) |
| 2027-01-02 | P02 | P02-01 | OpenCode | control/ 골격(관제탑 경량 FastAPI 스텁): Dockerfile·.dockerignore·requirements·app_stub(health 200·worker 4종 401/403/503/501)·init-ocr-ops.sql(ocr_ops 5테이블·mode 3트랙·updated_at 트리거)·test_control_stub.py·README + docs/STATUS.md 갱신 | OpenCode | Qwen4-35B | [PR #54](https://github.com/jkoogit/jkPdfOcr/pull/54) | 태스크정리 |
| 2027-01-02 | P02 | P02-03 | Pickle | 공통 OCR 비동기 연동·장애복구 설계 문서 신설 — QNAP 실물 개통 현황·NAS 단절 4원칙·공통 5단계 상태/UX 계약·예약 우선 6단계·5구간 자동 복구·Outbox·Reconciler·환경 파일/다음 단계 연계 | Pickle | - | [비동기 연동·장애복구 설계](/docs/02.설계/02.아키텍처/270102_공통_OCR_비동기_연동_및_장애복구_설계.md) | [PR #58](https://github.com/jkoogit/jkPdfOcr/pull/58) |
