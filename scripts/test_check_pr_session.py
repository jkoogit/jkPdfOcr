#!/usr/bin/env python3
"""scripts/check_pr_session.py 단위 테스트 (P03-02 OpenCode-Session CI 하드 제약)."""

import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(SCRIPT_DIR)
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

import check_pr_session  # noqa: E402

VALID_BODY = (
    "## 변경 요약\n"
    "- 로그 시각 병기\n\n"
    "OpenCode-Session: ses_d2996febfffew22Pnqgw8hHy9n\n\n"
    "Closes #60\n"
)


class TestEvaluate(unittest.TestCase):
    def test_task_pr_with_session_passes(self):
        ok, reason = check_pr_session.evaluate(
            "task/P03-02-log-time-ci-session-guard-JKWS", "dev", "", VALID_BODY)
        self.assertTrue(ok)
        self.assertIn("OpenCode-Session", reason)

    def test_task_pr_without_session_fails(self):
        ok, reason = check_pr_session.evaluate(
            "task/P03-02-x", "dev", "enhancement", "## 변경 요약\n- 본문만 있음\n")
        self.assertFalse(ok)
        self.assertIn("OpenCode-Session", reason)

    def test_template_placeholder_does_not_pass(self):
        body = "OpenCode-Session: ses_<세션ID>\n"
        ok, _ = check_pr_session.evaluate("task/P03-02-x", "dev", "", body)
        self.assertFalse(ok)

    def test_whitespace_and_crlf_variants(self):
        for body in (
            "OpenCode-Session:ses_abc123\n",
            "OpenCode-Session:   ses_ABC09xyz  \r\n다음 줄\r\n",
            "앞줄\nOpenCode-Session: ses_a1B2c3\n뒷줄\n",
        ):
            ok, _ = check_pr_session.evaluate("task/x", "dev", "", body)
            self.assertTrue(ok, body)

    def test_bad_session_ids_fail(self):
        for body in (
            "OpenCode-Session: ses_\n",
            "OpenCode-Session: abc123\n",
            "OpenCode-Session ses_abc123\n",
            "opencode-session: ses_abc123\n",
        ):
            ok, _ = check_pr_session.evaluate("task/x", "dev", "", body)
            self.assertFalse(ok, body)

    def test_no_lomo_label_exempts_without_body(self):
        ok, reason = check_pr_session.evaluate("task/x", "dev", "no-lomo", "")
        self.assertTrue(ok)
        self.assertIn("no-lomo", reason)

    def test_no_lomo_label_in_comma_list_exempts(self):
        ok, _ = check_pr_session.evaluate("task/x", "dev", "enhancement, no-lomo", "")
        self.assertTrue(ok)

    def test_promotion_pr_dev_to_stg_auto_passes(self):
        ok, reason = check_pr_session.evaluate("dev", "stg", "", "")
        self.assertTrue(ok)
        self.assertIn("자동 통과", reason)

    def test_dev_head_to_dev_base_is_not_exempt(self):
        ok, _ = check_pr_session.evaluate("dev", "dev", "", "")
        self.assertFalse(ok)

    def test_other_base_with_dev_head_not_auto_passed(self):
        ok, _ = check_pr_session.evaluate("dev", "main", "", "")
        self.assertFalse(ok)


class TestCli(unittest.TestCase):
    def test_from_env_exit_codes(self):
        env_ok = {
            "PR_HEAD_REF": "task/P03-02-log-time-ci-session-guard-JKWS",
            "PR_BASE_REF": "dev",
            "PR_LABELS": "",
            "PR_BODY": VALID_BODY,
        }
        with mock.patch.dict(os.environ, env_ok, clear=False):
            self.assertEqual(check_pr_session.main(["--from-env"]), 0)
        env_bad = dict(env_ok, PR_BODY="세션 없음")
        with mock.patch.dict(os.environ, env_bad, clear=False):
            self.assertEqual(check_pr_session.main(["--from-env"]), 1)
        env_exempt = {
            "PR_HEAD_REF": "task/x",
            "PR_BASE_REF": "dev",
            "PR_LABELS": "no-lomo",
            "PR_BODY": "",
        }
        with mock.patch.dict(os.environ, env_exempt, clear=False):
            self.assertEqual(check_pr_session.main(["--from-env"]), 0)

    def test_body_file_cli(self):
        with tempfile.TemporaryDirectory() as td:
            body_path = os.path.join(td, "body.txt")
            with open(body_path, "w", encoding="utf-8") as handle:
                handle.write(VALID_BODY)
            r = subprocess.run(
                [sys.executable, os.path.join(SCRIPT_DIR, "check_pr_session.py"),
                 "--head-ref", "task/x", "--base-ref", "dev",
                 "--labels", "bug", "--body-file", body_path],
                capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("통과", r.stdout)


class TestRepoWiring(unittest.TestCase):
    def test_template_placeholder_not_a_valid_session(self):
        path = os.path.join(REPO_ROOT, ".github", "pull_request_template.md")
        with open(path, encoding="utf-8") as handle:
            template = handle.read()
        self.assertIn("OpenCode-Session:", template)
        self.assertIsNone(check_pr_session.SESSION_RE.search(template))

    def test_workflow_extends_pr_types_and_runs_guard(self):
        path = os.path.join(REPO_ROOT, ".github", "workflows", "harness.yml")
        with open(path, encoding="utf-8") as handle:
            yml = handle.read()
        self.assertIn("check_pr_session.py", yml)
        for ev in ("opened", "edited", "synchronize", "reopened", "labeled", "unlabeled"):
            self.assertIn(f"- {ev}", yml)


if __name__ == "__main__":
    unittest.main(verbosity=2)
