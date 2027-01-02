---
status: draft
title: P03-03 회고 — 자동 목차(auto_toc) · 표지·끝지 교체(cover_replace) 모듈 구현
updated: 2027-01-02
---

# P03-03 회고 — 자동 목차 · 표지·끝지 교체 모듈 구현

> 기간: 2027-01-02
> 범위: 이슈 #41 4·5번(`BKL-OCR-003`) — `scripts/pipeline/auto_toc.py` · `scripts/pipeline/cover_replace.py` 신규 + `scripts/pipeline/nightly_batch.py` CLI 옵션(`--auto-toc`·`--cover-mode`) + 테스트 2파일 + 문서 마감
> 작업자: 보스(지시) + OpenCode(로모 정식 하네스 세션 `[P03-03]`) + Pickle(사전 설계·로컬 검증)
> 근거: [docs/STATUS.md](/docs/STATUS.md) · [백로그 현행화](/docs/03.개발/07.백로그/270102_백로그_현행화.md) · [P03-02 회고](/docs/03.개발/06.회고/270102_회고-P03-02_CI세션가드_log절대시각_BKL-OCR-001어댑터.md)

## 1. 무엇을 했나

세션 3(`P03-03`)에서 이슈 #41 4·5번을 **순수 모듈 + CLI 옵션 + 모킹 단위테스트**로 닫았습니다.
**실제 도서 재조립·외부 유료 API 호출·원본 zip·기존 PDF·`_old-*` 백업 변경은 없습니다.** 이슈 #41은 실제 도서 실전 검증 후 종료할 수 있도록 **OPEN 유지 + 진행 코멘트**만 남겼습니다.

| 항목 | 내용 |
| --- | --- |
| **① 자동 목차 `auto_toc.py`** | CPU 100% 결정론 3층: **L1** 내장 아웃라인(`fitz.get_toc`)·GOTO 링크 수집(링크 텍스트로 인쇄쪽을 읽어 최빈 오프셋 역검증 — 오류 링크 컷) · **L2(주력)** 앞 60면 목차면 검출 + 4유형 파싱 + 제목 정규화 앞 12자 전 면 스캔 → 최빈 오프셋(`PDF쪽 - 인쇄쪽`) 역산(지지율·재현율) · **L3** `_pepper_cache` 마크다운 `#` 헤딩(환각 가드: `_bbox_cache.json` `lines==0` 면 제외·코드펜스 제외·`#` 뒤 공백 필수) · `inject_pdf_toc` outline 주입(원본 무변경, 별도 출력) |
| **② 표지·끝지 교체 `cover_replace.py`** | 알라딘 Open API 1순위(환경변수 `ALADIN_TTB_KEY`, 미설정 시 네트워크 0회 우아한 skip) + 교보/Yes24 보조 인터페이스 · 끝지(뒤표지)는 교보 미리보기 우선 조회 → 고해상도 있으면 교체·없으면 원본 유지 · `analysis` 모드 = 자동 적용(`apply`) / `service` 모드 = 후보 목록(`preview`) 계약 · `fit=cover` 비율 채우기(중앙 크롭, 왜곡 금지) |
| **③ `nightly_batch.py` CLI 연동** | `--auto-toc [off\|auto]`(값 생략 시 auto, 기본 off) · `--cover-mode off\|auto\|preview`(기본 off) → `--rebuild`·`--run` 스테이지 연결, 실패해도 조립은 계속(옵션 기능 격리). `analysis` 보고서에 `auto_toc`·`cover` 요약 기록 |
| **④ 테스트** | `test_auto_toc.py` 23건 · `test_cover_replace.py` 18건 = **신규 41건** |
| 문서 마감 | `docs/STATUS.md` · `270102_백로그_현행화.md`(6차) · 이 회고 · `#세션프롬프트` · `README_주제` 색인 2곳 |

## 2. 구현 요약

- **`auto_toc.py` L1** — `extract_builtin_toc_and_links(pdf_path)`: `fitz.get_toc()` 아웃라인이 있으면 최우선 채택. 없으면 각 면의 `LINK_GOTO` 링크 사각형 안 텍스트(`page.get_text('text', clip=rect)`)를 `parse_toc_text`로 읽어 `(제목, 인쇄쪽)`을 얻고 `target_page - printed_page` 최빈 오프셋과 일치하는 링크만 채택(불일치 링크는 `cut_links`). 선조사 `요약 77 → 50` 오류 링크가 이 규칙으로 잘리는 것을 테스트로 고정. `fitz` 가 없으면 `pypdf` 아웃라인 폴백.
- **`auto_toc.py` L2** — `detect_toc_pages`: 앞 60면에서 `목차/차례/CONTENTS` 헤더(앞 8줄) + 숫자-끝줄 밀도로 목차 시작면을 찾고, 뒤이어 번호-끝줄 밀도가 높은 면을 최대 12면까지 연속 확장. `parse_toc_text`: 4유형(공백+숫자 / 점선 리더 / `\|` 복수 항목 / 줄바꿈 병합·로마숫자) 파싱 + `PART`/`CHAPTER`/`N장_`/`아이템 N.`/`①②`/`1.1`/`01 ` 접두어 계층(`assign_levels`). `infer_page_offset`: 목차면을 뺀 전 면을 정규화 제목 앞 12자로 스캔해 표를 던지고 최빈 오프셋 채택(`recall >= 0.40`, `support >= 0.60`). `map_toc_entries`: 인쇄쪽 + 오프셋 → PDF쪽, 범위 밖 제외·제목 존재 `verified` 표시.
- **`auto_toc.py` L3** — `extract_clean_headings`: `_pepper_cache/pg_NNN.txt` 마크다운 헤딩 파싱. `page_cache_clean` 이 `_bbox_cache.json` 의 `lines == 0`·오류·누락 면을 통째로 제외(빈 면 환각 `# 1. Introduction` 차단), 코드펜스 내부 `#` 제외, `#` 뒤 공백 필수(`#Question:` 제외). L2 결과 교차검증(`verify_toc_with_headings`) 및 목차 없는 책 폴백 북마크(`headings_as_fallback`).
- **`auto_toc.py` 주입** — `inject_pdf_toc(input_pdf, entries, output_pdf=None)`: `fitz.set_toc` 우선, 없으면 `pypdf` `add_outline_item` 계층 조립. `output_pdf == input_pdf` 이면 `ValueError`(원본 무변경 원칙), 생략 시 `<input>_toc.pdf`. `normalize_outline` 이 첫 레벨 1·레벨 점프 `+1` 이내 보정.
- **`cover_replace.py`** — `effective_policy`: `off → off`, `preview → preview`, `auto → analysis 면 apply / service 면 preview`. `find_isbn`: ISBN-13/10 체크섬 검증 후 13자리 정규화. `AladinProvider`: TTB 키 없으면 `available() == False`, `search_cover()` 즉시 `[]`(네트워크 0회) — `ItemSearch.aspx` `output=js` 응답 `item[]` 에서 `isbn13`·`cover` 후보 추출. `KyoboProvider`·`Yes24Provider`: 주입 함수(`search_fn`/`back_fn`)로 계약만 고정한 보조 인터페이스 스텁(약관 확인 후 구현). `resolve_cover`: 앞표지 알라딘 1순위(ISBN 매칭 후보만) → 보조, 끝지 교보 미리보기 우선 → 예스24. 후보 크기는 이미지 다운로드로 측정(`high_res = 긴 변 >= 500px`), 미달·미상이면 원본 유지(`low_res`·`not_found`). `fit_cover_image`: `fit='cover'` 비율 유지 확대 후 중앙 크롭(왜곡 0), `contain` 은 흰 여백. `apply_cover_replacement` 는 임시 `_pages` 면 이미지에만 적용. `run_cover_stage`: 앞 5면 + 뒤 3면 pepper 텍스트에서 ISBN 추출 → 조회·정책 판단 → `apply` 면 임시 면 이미지 교체.
- **`nightly_batch.py`** — `_parse_toc_cover_opts(args)` 신설(기존 `_parse_postprocess_opts` 6-튜플 시그니처 유지 — 기존 테스트 호환), `process_job`·`rebuild_book`·`run_batch` 에 `auto_toc='off'`, `cover_mode='off'` 인자 추가(기본 OFF — 기존 동작 완전 보존). `_run_cover_stage_safe`·`_run_toc_stage_safe` 헬퍼로 실패 격리, `analysis` 보고서에 `auto_toc`·`cover` 기록.
- **테스트** — `test_auto_toc.py` 23건: 4유형 파싱·계층, 오프셋 +2/-1/+22 역산, bbox `lines==0` 환각 제외·코드펜스·`#`뒤 공백 제외, GOTO 링크 오류 컷(46 정상 + 2 컷)·fitz 모킹 아웃라인/링크, `inject_pdf_toc` 라운드트립·원본 무변경·같은 경로 거부, `build_toc` 오케스트레이터·nightly 스테이지 주입, CLI 파싱·기본 OFF. `test_cover_replace.py` 18건: `cover` 중앙 크롭·왜곡 없음(가로/세로 캔버스), `ALADIN_TTB_KEY` 미설정 무네트워크 skip, preview 후보 vs analysis 자동 선택 계약, 저해상도·끝지 없음 → 원본 유지, 교보 우선순위, ISBN 체크섬·`run_cover_stage` 임시 면 교체.

## 3. 검증 결과 (JKWS 실측)

| 검증 | 결과 |
| --- | --- |
| `python -m unittest discover -s scripts/pipeline -p "test_*.py"` | **Ran 166 tests — OK** (125 → 166, 신규 41건: `test_auto_toc.py` 23 + `test_cover_replace.py` 18) |
| `python -m unittest discover -s scripts -p "test_*.py"` | **Ran 89 tests — OK** (변경 없음) |
| `python scripts/check_harness.py` | **오류 0건** · CJK 0건 |
| PR · 승급 | 태스크 PR #__TASK_PR__ (`base: dev`, 본문 `Refs #41` + `OpenCode-Session: ses_...`) → 승급 PR(`base: stg ← dev`, `--delete-branch` 금지) → `compare/stg...dev ahead_by: 0` |
| 이슈 #41 | **OPEN 유지** + P03-03 진행 코멘트 등록(실제 도서 실전 검증 후 종료) |
| 안전 | 실제 도서 재조립 **미실행** · 외부 유료 API 호출 0(`ALADIN_TTB_KEY` 미설정 skip) · 원본 zip·기존 PDF·`_old-*` 백업 무변경 |

## 4. Keep

- 선조사 실측(2027-01-02 `P03-03` 선조사)의 4가지 함정을 그대로 설계 제약으로 옮겨 **모킹 단위테스트로 고정**했습니다 — `lines==0` 환각, 코드펜스 `#`, `#`뒤 공백, 오류 GOTO 링크(`요약 77 → 50`).
- `nightly_batch.py` 기존 파서 시그니처를 건드리지 않고 `_parse_toc_cover_opts` 를 **별도 함수로 분리**해 기존 125건 회귀를 0으로 유지했습니다.
- 표지·목차를 모두 **기본 OFF 옵션**으로 두고, 옵션 기능 실패가 조립·검증을 막지 않도록 `_run_*_stage_safe` 로 격리했습니다.
- `inject_pdf_toc` 은 같은 경로 저장을 `ValueError` 로 거부하고 재조립 시 임시 파일→`os.replace` 로 원본 무변경 원칙을 지켰습니다.

## 5. Problem

- 실제 도서(TOC 4권·CZUR 링크 포함) 대상 실전 검증은 이번 세션에서 하지 않았습니다 — 설계 근거는 선조사 실측이지만, 실물 PDF 에서의 `fitz` 링크 텍스트 클립 추출·`_pepper_cache` 오프셋 재현은 다음 실전 검증에서 확인해야 합니다.
- 알라딘 Open API 는 TTB 키가 있어야 동작하고, 교보/Yes24 보조·끝지(뒤표지) 조회는 약관 확인 전까지 **주입 가능한 인터페이스 스텁**입니다.
- Linux 컨테이너 로컬 테스트에서는 기존 Windows 전용 테스트 8건(폰트 경로·경로 구분자)이 baseline 과 동일하게 실패하므로 최종 PASS 판정은 JKWS(Windows) 실측으로 합니다.

## 6. Try

- 다음 세션 우선순위(`BKL-OCR-005` 2단계) 이후, 실제 도서 1권(`테디노트` 등)으로 `nightly_batch.py --rebuild <book_dir> --auto-toc auto --mode analysis` 를 실행해 `auto_toc` 요약(오프셋·지지율·재현율)을 실측한 뒤 이슈 #41 을 종료합니다.
- 표지 교체는 `analysis` 모드에서 `ALADIN_TTB_KEY` 를 설정한 개인 모드로만 실측하고, 공개 서비스(`pdfrend.com`)에서는 `preview` 후보 목록 + 사용자 선택 구조로 유지합니다.

| 일자 | 세션 | 태스크 | 작업자 | 작업내용 | 생성에이전트 | 모델 | 참고문서 | 비고 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 2027-01-02 | P03 | P03-03 | OpenCode | 이슈 #41 4·5번 — `auto_toc.py`(3층 목차·오류 링크 컷·환각 가드·outline 주입) · `cover_replace.py`(알라딘 1순위·끝지 교보 우선·analysis/preview 계약·cover 크롭) · `nightly_batch.py` CLI `--auto-toc`/`--cover-mode` + 테스트 41건 + 문서 마감 | OpenCode | Qwen4-35B | [백로그 현행화](/docs/03.개발/07.백로그/270102_백로그_현행화.md) | PR #__TASK_PR__ |
