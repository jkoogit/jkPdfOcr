"""jkPdfOcr control (관제탑) 스텁 단위 테스트.

- fastapi TestClient(httpx 포함)가 사용 가능한 환경에서는 실제 HTTP 동작
  (200 / 401 / 403 / 503 / 501)을 검증한다.
- fastapi 가 설치되지 않은 환경에서도 표준 라이브러리만으로 파일 구성과
  핵심 계약(문자열)을 검사하는 테스트는 항상 실행된다(스킵 안전).
"""

from __future__ import annotations

import importlib
import pathlib
import sys
import unittest

CONTROL_DIR = pathlib.Path(__file__).resolve().parent
if str(CONTROL_DIR) not in sys.path:
    sys.path.insert(0, str(CONTROL_DIR))

REQUIRED_FILES = (
    "Dockerfile",
    ".dockerignore",
    "requirements.txt",
    "app_stub.py",
    "init-ocr-ops.sql",
    "README.md",
)


def _load_stub():
    try:
        return importlib.import_module("app_stub")
    except Exception:
        return None


STUB = _load_stub()
HAS_FASTAPI = STUB is not None

try:
    from fastapi.testclient import TestClient
except Exception:  # pragma: no cover - fastapi/httpx 미설치 환경
    TestClient = None

HAS_TESTCLIENT = HAS_FASTAPI and TestClient is not None


def _read(name: str) -> str:
    return (CONTROL_DIR / name).read_text(encoding="utf-8")


class TestControlFilesStdlib(unittest.TestCase):
    """fastapi 미설치 환경에서도 항상 실행되는 계약 검사."""

    def test_required_files_exist(self):
        for name in REQUIRED_FILES:
            self.assertTrue((CONTROL_DIR / name).is_file(), f"missing control/{name}")
        self.assertTrue((CONTROL_DIR / "test_control_stub.py").is_file())

    def test_dockerfile_contract(self):
        text = _read("Dockerfile")
        self.assertIn("FROM python:3.12-slim", text)
        self.assertIn("USER 10001:10001", text)
        self.assertIn("HEALTHCHECK", text)
        self.assertIn("/health", text)
        self.assertIn("uvicorn", text)
        self.assertIn("app_stub:app", text)

    def test_dockerignore_excludes(self):
        lines = [line.strip() for line in _read(".dockerignore").splitlines()]
        self.assertIn(".env", lines)
        self.assertIn("*.md", lines)
        self.assertTrue(any(line.startswith("__pycache__") for line in lines))

    def test_requirements_pinned_services(self):
        text = _read("requirements.txt")
        for pkg in ("fastapi", "uvicorn[standard]", "pydantic-settings"):
            self.assertIn(pkg, text)

    def test_app_stub_auth_contract(self):
        text = _read("app_stub.py")
        self.assertIn("secrets.compare_digest", text)
        self.assertIn("CHANGE_ME", text)
        for code in ("401", "403", "503", "501"):
            self.assertIn(code, text)
        for route in ("/health", "/worker/claim", "/worker/heartbeat", "/worker/pages", "/worker/complete"):
            self.assertIn(route, text)

    def test_init_sql_contract(self):
        text = _read("init-ocr-ops.sql")
        self.assertIn("CREATE SCHEMA IF NOT EXISTS ocr_ops", text)
        for table in ("books", "sources", "pages", "ocr_batches", "audit_logs"):
            self.assertIn(f"ocr_ops.{table}", text)
        self.assertIn("'service'", text)
        self.assertIn("'analysis'", text)
        self.assertIn("'test'", text)
        self.assertIn("set_updated_at", text)
        self.assertIn("CREATE TRIGGER", text)

    def test_readme_notes(self):
        text = _read("README.md")
        self.assertIn("_docker", text)
        self.assertIn("docker-compose.yml", text)
        self.assertIn(".env", text)


@unittest.skipUnless(HAS_TESTCLIENT, "fastapi/httpx TestClient 미설치 — 실제 HTTP 검증 스킵")
class TestStubHttp(unittest.TestCase):
    """fastapi 가 있는 환경에서 실제 HTTP 상태 코드를 검증한다."""

    def setUp(self):
        self._orig_key = STUB.settings.worker_api_key
        self.client = TestClient(STUB.app)

    def tearDown(self):
        STUB.settings.worker_api_key = self._orig_key

    def _set_key(self, key: str) -> None:
        STUB.settings.worker_api_key = key

    def test_root_and_health(self):
        r = self.client.get("/")
        self.assertEqual(r.status_code, 200)
        self.assertIn("health", r.json())
        r = self.client.get("/health")
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertEqual(body["status"], "ok")
        self.assertTrue(body["stub"])

    def test_missing_key_401(self):
        self._set_key("a" * 32)
        r = self.client.post("/worker/claim", json={"worker_id": "JKWS-3080"})
        self.assertEqual(r.status_code, 401)

    def test_wrong_key_403(self):
        self._set_key("a" * 32)
        r = self.client.post(
            "/worker/claim",
            json={"worker_id": "JKWS-3080"},
            headers={"X-API-Key": "b" * 32},
        )
        self.assertEqual(r.status_code, 403)

    def test_unset_or_placeholder_503(self):
        for bad in ("", "   ", "CHANGE_ME_worker_api_key"):
            self._set_key(bad)
            r = self.client.post(
                "/worker/claim",
                json={"worker_id": "JKWS-3080"},
                headers={"X-API-Key": "x"},
            )
            self.assertEqual(r.status_code, 503, repr(bad))

    def test_valid_key_501_all_four_endpoints(self):
        key = "k" * 32
        self._set_key(key)
        headers = {"X-API-Key": key}
        bodies = {
            "/worker/claim": {"worker_id": "JKWS-3080", "capabilities": ["pepperocr-vl"]},
            "/worker/heartbeat": {
                "worker_id": "JKWS-3080",
                "batch_id": 1,
                "status": "running",
                "progress_done": 1,
                "progress_total": 10,
            },
            "/worker/pages": {
                "worker_id": "JKWS-3080",
                "batch_id": 1,
                "pages": [{"page_no": 1, "page_sha256": "a" * 64}],
            },
            "/worker/complete": {
                "worker_id": "JKWS-3080",
                "batch_id": 1,
                "status": "done",
                "all_pass": True,
            },
        }
        for path, body in bodies.items():
            r = self.client.post(path, json=body, headers=headers)
            self.assertEqual(r.status_code, 501, path)

    def test_bearer_token_accepted_501(self):
        key = "k" * 32
        self._set_key(key)
        r = self.client.post(
            "/worker/complete",
            json={"worker_id": "JKWS-3080", "batch_id": 1, "status": "done"},
            headers={"Authorization": f"Bearer {key}"},
        )
        self.assertEqual(r.status_code, 501)


if __name__ == "__main__":
    unittest.main()
