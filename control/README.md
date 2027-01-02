# jkPdfOcr control (관제탑) — 경량 FastAPI 스텁

`jkPdfOcr`의 **관제탑(`control/`)** 은 우분투 상시 서버 `jkub`에서 24/7로 도는 API·관리화면 서버입니다.
이 폴더는 그 뼈대(`P02-01`, 이슈 `#42`)로, **경량 FastAPI 스텁**으로 기동·인증·계약을 먼저 고정합니다.

| 장비 | 역할 | 이 코드와의 관계 |
| --- | --- | --- |
| `jkub` (우분투, 24/7 상시) | **관제탑** — PostgreSQL(`ocr_ops`), control API, 경량 관리화면 | **이 폴더가 배포되는 곳** |
| `JKWS` (윈도우, RTX 3080) | **OCR 워커** — `PepperOCR-VL`, `OCRia-nano`, PDF 조립 | control HTTP API(`X-API-Key`)만 호출. **DB 직접 접속 금지** |
| `QNAP TS-251A` | **영구 창고** — 원본·최종 PDF | DB에는 경로만 저장 |

## 1. 폴더 구성

| 파일 | 설명 |
| --- | --- |
| `Dockerfile` | `python:3.12-slim` 기반, non-root(uid/gid 10001), `HEALTHCHECK`, `uvicorn app_stub:app` 기동 |
| `.dockerignore` | 이미지 빌드에서 `.env`, `*.md`, `__pycache__` 등 제외 |
| `requirements.txt` | `fastapi`, `uvicorn[standard]`, `pydantic-settings` 최소 의존성 |
| `app_stub.py` | `/health`(200), `/`(안내), 워커 API 4종 골격(`X-API-Key`/`Bearer` 검사 후 501) |
| `init-ocr-ops.sql` | `ocr_ops` 스키마 스타터(`books`, `sources`, `pages`, `ocr_batches`, `audit_logs`, `updated_at` 트리거) |
| `test_control_stub.py` | 단위 테스트(stdlib 계약 검사 + fastapi 있으면 `TestClient` HTTP 검증, 미설치 시 스킵 안전) |
| `README.md` | 이 문서 |

## 2. 환경별 `docker-compose.yml`과 `.env` (저장소 밖)

- **`docker-compose.yml`은 저장소에 두지 않습니다.** 환경별(`dev` / `stg` / `prd`) 파일은 JKWS의
  `_docker\jkpdfocr.dev\`, `_docker\jkpdfocr.stg\`, `_docker\jkpdfocr.prd\` 폴더에서 각 1개씩 관리합니다.
- 코드는 `dev` / `stg` / `prd`가 모두 **같은 1벌**이고, 환경 차이는 compose·`.env` 설정(포트·DB·API Key·이미지 태그)으로만 냅니다.
- **`.env`는 Git에 올리지 않습니다.** 저장소 루트 `.gitignore`에 이미 반영돼 있고, 실제 `.env`는 저장소 루트(`jkPdfOcr/.env`)에만 둡니다.
  이 폴더에는 `.env`를 만들지 말고 `.env.example` 같은 예시 파일도 커밋하지 않습니다. `.dockerignore`가 이미지 빌드에서 `.env`를 제외합니다.

## 3. 환경 변수 (`.env`, 저장소 루트)

| 변수 | 설명 |
| --- | --- |
| `CONTROL_HOST` / `CONTROL_PORT` | 컨테이너 내부 바인딩(기본 `0.0.0.0:8000`). host 노출 IP는 compose의 `ports`에서 `127.0.0.1` 또는 Tailscale IP로 제한 |
| `APP_ENV` | 표시용 환경 이름(`dev` / `stg` / `prd` 등) |
| `LOG_LEVEL` | 로그 레벨(기본 `info`) |
| `ADMIN_USERNAME` | 초기 Admin 1명의 아이디(기본 `admin`) |
| `WORKER_API_KEY` | 워커가 `X-API-Key`(또는 `Authorization: Bearer`)로 보내는 키. 비었거나 `CHANGE_ME`로 시작하면 스텁이 `503`으로 거부 |
| `DATABASE_URL` | `jkub` PostgreSQL `ocr_ops` 스키마 접속 문자열(스텁은 아직 DB에 연결하지 않음) |

- 비밀값은 `.env`(권한 `600`)에만 두고 저장소·이슈·PR·문서·로그에 남기지 않습니다.

## 4. API 동작 (스텁)

| 요청 | 결과 |
| --- | --- |
| `GET /` | `200` — 서비스 안내(`health`, `docs` 경로) |
| `GET /health` | `200` — 상태 확인(API Key 불필요) |
| `POST /worker/claim` · `/worker/heartbeat` · `/worker/pages` · `/worker/complete` — 키 미입력 | `401` |
| 위 4종 — 키 불일치 | `403` |
| 위 4종 — `WORKER_API_KEY` 미설정/`CHANGE_ME` | `503` |
| 위 4종 — 올바른 키 + 올바른 본문 | `501` (스텁: 아직 미구현) |

- 워커 API 4종은 `docs/02.설계/02.아키텍처/270102_공통_OCR_엔진_호스트_아키텍처_설계_결정.md`의 D-14(엔진↔관리서비스 통신 원칙) 초안을 따른 계약입니다.
- 요청/응답 스키마 초안은 기동 후 `/docs`(Swagger UI)에서 확인합니다.

## 5. 빌드·실행

```bash
# 이미지 빌드 (저장소 루트에서)
docker build -t jkpdfocr-control:local control/

# 로컬 확인 (저장소 루트의 .env 사용)
docker run --rm -p 127.0.0.1:8000:8000 --env-file .env jkpdfocr-control:local

# 상태 확인
curl -s http://127.0.0.1:8000/health
```

- 호스트 배포는 `_docker\jkpdfocr.{dev,stg,prd}\`의 `docker-compose.yml`이 이 폴더를 빌드해 `jkub`에서 기동합니다.
- `0.0.0.0`을 host에 직접 노출하지 말고 `127.0.0.1`(SSH 터널) 또는 Tailscale IP에만 바인딩합니다.

## 6. `ocr_ops` 스키마 적용 (`jkub` PostgreSQL)

```bash
# host의 psql로 직접
psql "postgresql://<pg_admin>@127.0.0.1:5432/<db명>" -f control/init-ocr-ops.sql

# PostgreSQL이 Docker 컨테이너일 때
docker exec -i <pg_컨테이너명> psql -U <pg_사용자> -d <db명> < control/init-ocr-ops.sql
```

- 재실행해도 안전합니다(`IF NOT EXISTS` / `OR REPLACE` / `DROP TRIGGER IF EXISTS`).
- `ocr_batches.mode`는 `service` / `analysis` / `test` 3트랙만 허용합니다.

## 7. 테스트

```bash
python -m py_compile control/app_stub.py control/test_control_stub.py
python -m unittest discover -s control -p "test_*.py" -v
```

- `fastapi`(와 `httpx`)가 없는 환경에서는 `TestClient` HTTP 검증 테스트만 스킵되고, 파일·계약 검사는 항상 실행됩니다.
- `fastapi`가 있으면 `200 / 401 / 403 / 503 / 501`과 `Bearer` 허용까지 실제로 검증합니다.

## 8. 다음 단계 (P02-01 이후)

1. `app_stub.py`를 실제 control 앱(Admin 로그인, 접수·조회·배치·audit_logs, 워커 4종의 실제 DB 처리)으로 교체합니다.
2. `requirements.txt`에 DB 드라이버(`psycopg[binary]` 등)를 추가합니다.
3. 3트랙 모니터링(`service` / `analysis` / `test`)과 Tailscale 내부 대시보드를 붙입니다.
