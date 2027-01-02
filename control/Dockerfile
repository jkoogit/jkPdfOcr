# syntax=docker/dockerfile:1
# jkPdfOcr control (관제탑) 경량 이미지 - python:3.12-slim 기반
# non-root(uid/gid 10001) 실행, uvicorn 기동, HEALTHCHECK 포함

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    TZ=Asia/Seoul \
    CONTROL_HOST=0.0.0.0 \
    CONTROL_PORT=8000

WORKDIR /app

# 로그 시각을 Asia/Seoul 로 맞추기 위한 최소 패키지
RUN apt-get update \
    && apt-get install -y --no-install-recommends tzdata \
    && rm -rf /var/lib/apt/lists/*

# 의존성 먼저 설치해 레이어 캐시를 활용한다.
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY app_stub.py ./

# non-root 실행 사용자 (uid/gid 10001 고정) + 앱 폴더 쓰기 금지
RUN groupadd --gid 10001 appuser \
    && useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin appuser \
    && chown -R root:root /app \
    && chmod -R a-w /app

USER 10001:10001

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3).read()"]

CMD ["uvicorn", "app_stub:app", "--host", "0.0.0.0", "--port", "8000"]
