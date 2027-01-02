"""jkPdfOcr control (관제탑) API 스텁.

용도:
  - jkub 우분투에서 경량 control 컨테이너가 정상 기동되는지 확인하는 샘플
  - /health (200) 와 워커 API 4종 골격(/worker/claim, /worker/heartbeat,
    /worker/pages, /worker/complete), X-API-Key 인증 검사를 보여 준다.
  - 실제 DB 조회·상태 변경은 아직 구현하지 않았으므로, 인증을 통과한 워커 요청에는
    501(Not Implemented)을 돌려준다. 실제 control 구현이 준비되면 이 파일을 대체한다.

환경 변수:
  WORKER_API_KEY   워커가 X-API-Key 헤더로 보내는 키.
                   비어 있거나 CHANGE_ME 로 시작하면 503 으로 거부한다.
  APP_ENV          표시용 환경 이름 (기본 production)
"""

from __future__ import annotations

import secrets
from datetime import datetime
from typing import Annotated, Any
from zoneinfo import ZoneInfo

from fastapi import Depends, FastAPI, Header, HTTPException, status
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

SERVICE_NAME = "jkpdfocr-control"
SERVICE_VERSION = "0.1.0-stub"
PLACEHOLDER_PREFIX = "CHANGE_ME"
SEOUL = ZoneInfo("Asia/Seoul")

STUB_RESPONSES: dict[int | str, dict[str, Any]] = {
    status.HTTP_501_NOT_IMPLEMENTED: {"description": "스텁: 아직 구현되지 않은 엔드포인트"},
}


class Settings(BaseSettings):
    """환경 변수(.env)에서 읽는 최소 설정."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_env: str = "production"
    log_level: str = "info"
    admin_username: str = "admin"
    worker_api_key: str = ""
    database_url: str = ""
    control_host: str = "0.0.0.0"
    control_port: int = 8000


settings = Settings()


# ---------------------------------------------------------------------------
# 인증: X-API-Key 헤더 (또는 Authorization: Bearer) 검사
# ---------------------------------------------------------------------------
def _supplied_api_key(x_api_key: str | None, authorization: str | None) -> str | None:
    if x_api_key and x_api_key.strip():
        return x_api_key.strip()
    if authorization and authorization.lower().startswith("bearer "):
        token = authorization[7:].strip()
        if token:
            return token
    return None


def require_worker_api_key(
    x_api_key: Annotated[str | None, Header(alias="X-API-Key")] = None,
    authorization: Annotated[str | None, Header()] = None,
) -> str:
    """워커 API Key 를 검사하고 통과한 키를 돌려준다."""
    configured = settings.worker_api_key.strip()
    if not configured or configured.startswith(PLACEHOLDER_PREFIX):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="WORKER_API_KEY is not configured (empty or placeholder)",
        )
    supplied = _supplied_api_key(x_api_key, authorization)
    if not supplied:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="missing API key (X-API-Key header)",
            headers={"WWW-Authenticate": "ApiKey"},
        )
    if not secrets.compare_digest(supplied, configured):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="invalid API key",
        )
    return supplied


# ---------------------------------------------------------------------------
# 요청 모델 (워커 API 계약 초안, #42 확정 사항 반영)
# ---------------------------------------------------------------------------
class ClaimRequest(BaseModel):
    worker_id: str = Field(min_length=1, max_length=128, description="워커 식별자 (예: JKWS-3080)")
    capabilities: list[str] = Field(
        default_factory=list,
        description="워커가 수행 가능한 엔진 목록 (예: pepperocr-vl, ocr_ia_nano, v3_clean)",
    )
    max_pages: int | None = Field(default=None, ge=1, description="한 번에 확보할 최대 면 수")


class HeartbeatRequest(BaseModel):
    worker_id: str = Field(min_length=1, max_length=128)
    batch_id: int = Field(ge=1)
    status: str = Field(default="running", max_length=32)
    progress_done: int = Field(default=0, ge=0)
    progress_total: int = Field(default=0, ge=0)
    current_page_no: int | None = Field(default=None, ge=1)


class PageResult(BaseModel):
    page_no: int = Field(ge=1)
    page_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    gate_reason: str | None = Field(default=None, max_length=128)
    bg_med_before: float | None = None
    bg_med_after: float | None = None
    ink_p1_before: float | None = None
    ink_p1_after: float | None = None
    ocr_version: str | None = Field(default=None, max_length=64)
    postprocess_version: str | None = Field(default=None, max_length=64)


class PagesRequest(BaseModel):
    worker_id: str = Field(min_length=1, max_length=128)
    batch_id: int = Field(ge=1)
    pages: list[PageResult] = Field(min_length=1)


class CompleteRequest(BaseModel):
    worker_id: str = Field(min_length=1, max_length=128)
    batch_id: int = Field(ge=1)
    status: str = Field(pattern=r"^(done|failed|canceled)$")
    result_path: str | None = Field(
        default=None,
        description="QNAP 등 영구 저장 경로 (예: /mnt/qnap/pdf-ocr/...)",
    )
    result_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    failure_reason: str | None = Field(default=None, max_length=1000)
    all_pass: bool | None = None


# ---------------------------------------------------------------------------
# 앱
# ---------------------------------------------------------------------------
app = FastAPI(
    title="jkPdfOcr control API (stub)",
    version=SERVICE_VERSION,
    description=(
        "jkub 관제탑 경량 control 스텁. /health 는 200, "
        "/worker/* 4종은 X-API-Key 인증을 통과하면 501(미구현)을 돌려준다."
    ),
)


def _now_seoul() -> str:
    return datetime.now(SEOUL).isoformat(timespec="seconds")


def _not_implemented(endpoint: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_501_NOT_IMPLEMENTED,
        detail=f"stub: {endpoint} not implemented yet",
    )


@app.get("/", summary="서비스 안내")
def root() -> dict[str, str]:
    return {"service": SERVICE_NAME, "health": "/health", "docs": "/docs"}


@app.get("/health", summary="상태 확인")
def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "service": SERVICE_NAME,
        "version": SERVICE_VERSION,
        "stub": True,
        "env": settings.app_env,
        "time": _now_seoul(),
    }


@app.post("/worker/claim", summary="작업 1건 확보 (스텁)", responses=STUB_RESPONSES)
def worker_claim(
    payload: ClaimRequest,
    _: str = Depends(require_worker_api_key),
) -> Any:
    raise _not_implemented("/worker/claim")


@app.post("/worker/heartbeat", summary="진행률·현재 면 보고 (스텁)", responses=STUB_RESPONSES)
def worker_heartbeat(
    payload: HeartbeatRequest,
    _: str = Depends(require_worker_api_key),
) -> Any:
    raise _not_implemented("/worker/heartbeat")


@app.post("/worker/pages", summary="면별 게이트·계측 결과 등록 (스텁)", responses=STUB_RESPONSES)
def worker_pages(
    payload: PagesRequest,
    _: str = Depends(require_worker_api_key),
) -> Any:
    raise _not_implemented("/worker/pages")


@app.post("/worker/complete", summary="최종 결과·실패 사유 보고 (스텁)", responses=STUB_RESPONSES)
def worker_complete(
    payload: CompleteRequest,
    _: str = Depends(require_worker_api_key),
) -> Any:
    raise _not_implemented("/worker/complete")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app_stub:app", host=settings.control_host, port=settings.control_port)
