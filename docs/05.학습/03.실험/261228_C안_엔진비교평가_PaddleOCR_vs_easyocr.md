---
status: draft
title: C안 엔진 비교평가 — PaddleOCR vs easyocr 실제 페이지 벤치
updated: 2026-12-28
---

# C안 엔진 비교평가 — PaddleOCR vs easyocr 실제 페이지 벤치

> P01-02-03 산출물. A안(텍스트레이어 스킵) ineffective 판정([선례 재사용 분석](/docs/05.학습/03.실험/261228_선례재사용분석_PDFit_텍스트레이어_3분류_매핑.md) §3.6)에 따라, 처리량 개선 레버인 **엔진 비교평가**를 착수한다. 동일 실제 샘플 페이지(면 100·300)로 PaddleOCR(로컬 CPU) vs easyocr(jkub 2GB/2CPU)를 비교한다.

## 1. 평가 목적과 배경

- **배경**: 472면 순수 스캔본 → 전량 OCR 대상. easyocr ~84초/면 → 직렬 ~11시간. 처리량 개선 수단 필요.
- **질문**: PaddleOCR이 easyocr보다 처리시간을 단축하는가? 품질은 어떤가? jkub 배포 가능한가?
- **기저 실측** (P01-02-02 §3.4): 면 100 — 84.9s/32영역/conf 0.520 · 면 300 — 83.9s/33영역/conf 0.457

## 2. 평가 방법

| 항목 | easyocr (기준) | PaddleOCR (후보) |
| --- | --- | --- |
| 실행 환경 | jkub moabogo-ocr-engine (Ubuntu, 2GB/2CPU, 세마포어 2) | 로컬 JKWS (Windows, CPU) — **하드웨어 차이 caveat** |
| 호출 방식 | `POST /ocr` multipart (HTTP) | 로컬 Python 직접 호출 |
| 입력 | 300DPI JPEG (q85) — 동일 페이지·동일 렌더 | 동일 |
| 언어 | Korean | Korean (`lang='korean'`) |
| 평가 페이지 | 면 100·300 (본문) | 동일 |
| 측정 | 시간·영역수·avg_conf | 시간·영역수·avg_conf + 초기화 시간 |

> ⚠️ **공정성 한계**: easyocr는 jkub(2GB/2CPU)에서, PaddleOCR은 로컬 JKWS에서 실행 — 하드웨어가 달라 절대 시간 비교에 한계가 있음. **상대적 신호**(PaddleOCR이 압도적으로 빠르거나 비슷함)로 판정하고, 유망 시 jkub 컨테이너 배포로 검증한다.

## 3. 결과

### 3.1 PaddleOCR 3.8.0 네이티브 — 기각

| 시도 | 결과 |
| --- | --- |
| `PaddleOCR(lang='korean', use_textline_orientation=True)` | `NotImplementedError: ConvertPirAttribute2RuntimeAttribute not support [pir::ArrayAttribute<pir::DoubleAttribute>]` (oneDNN v3.6.2 + PIR 호환성, Windows) |
| MKLDNN/PIR 비활성화 (`FLAGS_use_mkldnn=false` + `FLAGS_enable_pir_api=false`) | 오류는 소거되나 **서버모델(PP-OCRv5_server_det) CPU 추론 30분+/면** — 5.4GB 메모리, 1834s CPU → 실용 불가 |

**결론**: PaddleOCR 3.8.0 네이티브는 Windows CPU에서 oneDNN/PIR 호환성 + 서버모델 과부하로 **기각**. Linux(jkub)에서는 다른 양상일 수 있으나, 로컬 평가로 검증 불가.

### 3.2 RapidOCR (ONNX Runtime PP-OCRv4) — 대안 평가

동일 PP-OCR 계열 모델을 ONNX Runtime으로 실행 (CPU 친화, Windows 호환).

| 면 | RapidOCR | easyocr (jkub) | 속도비 | 비고 |
| --- | --- | --- | --- | --- |
| 100 | **18.4s** / 9영역 / conf 0.819 | 82.7s / 32영역 / conf 0.520 | **4.5x** | det 3.4s + rec 13.2s |
| 300 | **16.6s** / 10영역 / conf 0.837 | 81.5s / 33영역 / conf 0.457 | **4.9x** | det 1.9s + rec 13.0s |

- **초기화**: 1.1s (모델 로드) — 배치 기동 비용 미미
- **처리시간**: ~17s/면 → 472면 환산 **직렬 ~2.2시간 / 세마포어2 ~1.1시간** (easyocr 대비 **5배 단축**)
- **영역수**: 9~10 (easyocr 32~33 대비 **1/3**) — 검출 리사이즈(내부 ~960px)로 소문자 유실 가능 → **품질 검증 필요**
- **confidence**: 0.82~0.84 (easyocr 0.46~0.52) — 단, 검출 영역 수가 다르므로 직접 비교 불가
- **텍스트 프리뷰**: 면 300 `(1,024 x 4 bytes) + 8 bytes (header) = 4,104 bytes` — 이전 OCR 출력본과 일치 (정확 검출 확인). 면 100 `authenticationauthori zatn looh` — 분절/유실 존재

### 3.3 공정성 한계 (caveat)

| 항목 | easyocr | RapidOCR |
| --- | --- | --- |
| 하드웨어 | jkub Ubuntu 2GB/2CPU | JKWS Windows (미확인) |
| 호출 | HTTP multipart (네트워크 오버헤드 포함) | 로컬 Python 직접 호출 |
| 검출 리사이즈 | 엔진 내부 (미확인) | ~960px (기본값) |

> 하드웨어 차이가 절대 시간에 영향을 주나, **4.5~4.9x 격차**는 하드웨어 차이만으로는 설명 불가 — RapidOCR의 구조적 속도 우위 신호로 판정.

## 4. 결론 및 권고

### 판정

| 기준 | 결과 | 판정 |
| --- | --- | --- |
| 처리시간 (1차) | RapidOCR ~17s/면 vs easyocr ~84s/면 → **4.5~4.9x 단축** | **RapidOCR 우위** |
| 472면 환산 | 직렬 ~2.2시간 vs ~11시간 | **5배 단축** |
| 검출 영역수 (2차) | 9~10 vs 32~33 → 소문자 유실 가능 | **품질 미검증** |
| 배포 비용 | pip install (컨테이너 불필요) vs 기존 컨테이너 | **RapidOCR 우위** |
| Windows 호환 | ONNX Runtime — 호환 확인 | PaddleOCR 네이티브는 기각 |

### 권고

1. **RapidOCR 엔진 전환 검토 착수** — 처리시간 5배 단축 신호가 명확하나, **영역수 차이(9~10 vs 32~33)에 대한 품질 검증 선행 필수**.
2. **품질 검증 방법**: 검출 리사이즈 한 상향(`text_det_limit_side_len` 증가) 또는 저DPI 렌더로 영역수 회복 확인 → 10~20면 텍스트 출력 품질을 이전 OCR 출력본(`res_ocr_czur`)과 대조.
3. **jkub 배포 검증**: 로컬 신호 확인 후 jkub에 RapidOCR pip 설치 → 동일 페이지 실측으로 하드웨어 보정.
4. **엔진 어댑터 설계 (P01-04)**: easyocr ↔ RapidOCR 전환 가능하도록 엔진 어댑터 인터페이스 설계 (처리량 전략의 기반).

### 보스 결정 입력

| 선택지 | 전제 | 결과 |
| --- | --- | --- |
| **A. RapidOCR 전환 (권장)** | 품질 검증 후 jkub 배포 | 472면 ~2.2시간 (직렬) — 5배 단축 |
| B. easyocr 유지 | 품질 검증에서 영역 유실 확인 시 | 472면 ~11시간 (직렬) — 개선 수단 소진 |
| C. 하이브리드 | 페이지 유형별 엔진 선택 | 복잡도 ↑, 이득 불명확 |

## 5. 후속 및 백로그

- [x] PaddleOCR 3.8.0 네이티브 평가 → Windows oneDNN/PIR 기각 기록
- [x] RapidOCR(ONNX) 벤치마크 → 4.5~4.9x 속도 우위 확인
- [ ] **보스 결정**: RapidOCR 전환 검토 착수 vs easyocr 유지
- [ ] 품질 검증: 검출 리사이즈 한 상향 → 영역수 회복 → 10~20면 텍스트 대조
- [ ] jkub 배포 검증: RapidOCR pip 설치 → 동일 페이지 실측 (하드웨어 보정)
- [ ] P01-04-01 아키텍처: 엔진 어댑터 인터페이스 (easyocr ↔ RapidOCR 전환 가능)
- [ ] 백로그: 이전 OCR 출력본(`res_ocr_czur`) 품질 베이스라인 대조 평가

| 일자 | 세션 | 태스크 | 작업자 | 작업내용 | 생성에이전트 | 모델 | 참고문서 | 비고 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 2026-12-28 | P01 | P01-02-03 | 보스 | C안 엔진 비교평가 착수 — 평가 방법 설계 | OpenCode | Qwen4-35B | [선례 재사용 분석](/docs/05.학습/03.실험/261228_선례재사용분석_PDFit_텍스트레이어_3분류_매핑.md) | [0001-06] PR #12 |
| 2026-12-28 | P01 | P01-02-03 | 보스 | PaddleOCR 기각 + RapidOCR 벤치마크 완료 (4.5~4.9x) | OpenCode | Qwen4-35B | - | [0001-06] PR #12 |
