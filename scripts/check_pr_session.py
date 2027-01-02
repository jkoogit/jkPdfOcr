#!/usr/bin/env python3
"""PR 본문 OpenCode-Session 하드 제약 검사 (P03-02, Python 3 표준 라이브러리 전용).

규칙:
  1. `dev -> stg` 승급 PR(head=dev, base=stg)은 자동 통과.
  2. 그 외 PR(`task/* -> dev` 등):
     - 라벨에 `no-lomo` 가 있으면 예외 통과.
     - 없으면 PR 본문에 `OpenCode-Session: ses_[A-Za-z0-9]+` 가 있어야 통과.
       (없으면 실패 → 머지 차단)

사용법:
  python3 scripts/check_pr_session.py --from-env
      # 환경변수 PR_HEAD_REF · PR_BASE_REF · PR_LABELS · PR_BODY 사용 (GitHub Actions)
  python3 scripts/check_pr_session.py --head-ref task/x --base-ref dev \
      --labels "enhancement" --body-file pr_body.txt
  (통과 exit code 0, 실패 exit code 1)
"""

import argparse
import os
import re
import sys

SESSION_RE = re.compile(r"OpenCode-Session:\s*ses_[A-Za-z0-9]+")
EXEMPT_LABEL = "no-lomo"
PROMOTION_HEAD = "dev"
PROMOTION_BASE = "stg"


def parse_labels(labels):
    """라벨 목록(리스트 또는 쉼표 구분 문자열)을 집합으로 정규화한다."""
    if not labels:
        return set()
    if isinstance(labels, (list, tuple, set)):
        return {str(x).strip() for x in labels if str(x).strip()}
    return {part.strip() for part in str(labels).split(",") if part.strip()}


def evaluate(head_ref, base_ref, labels, body):
    """(ok: bool, reason: str) — PR 세션 가드 판정."""
    head = (head_ref or "").strip()
    base = (base_ref or "").strip()
    if head == PROMOTION_HEAD and base == PROMOTION_BASE:
        return True, f"승급 PR({PROMOTION_HEAD} -> {PROMOTION_BASE}) — 자동 통과"
    label_set = parse_labels(labels)
    if EXEMPT_LABEL in label_set:
        return True, f"예외 라벨 `{EXEMPT_LABEL}` — 통과"
    if SESSION_RE.search(body or ""):
        return True, "PR 본문에 `OpenCode-Session: ses_...` 확인 — 통과"
    return False, (
        "PR 본문에 `OpenCode-Session: ses_<세션ID>` 가 없습니다. "
        "로모 OpenCode 정식 세션에서 만든 PR이면 세션 ID를 본문에 적고, "
        f"예외 대상이면 `{EXEMPT_LABEL}` 라벨을 붙이세요."
    )


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="PR 본문 OpenCode-Session 하드 제약 검사 (P03-02)"
    )
    parser.add_argument(
        "--from-env",
        action="store_true",
        help="PR_HEAD_REF · PR_BASE_REF · PR_LABELS · PR_BODY 환경변수 사용",
    )
    parser.add_argument("--head-ref", default=None, help="PR head 브랜치명")
    parser.add_argument("--base-ref", default=None, help="PR base 브랜치명")
    parser.add_argument("--labels", default=None, help="PR 라벨 (쉼표 구분)")
    parser.add_argument("--body-file", default=None, help="PR 본문 파일 경로")
    parser.add_argument("--body", default=None, help="PR 본문 문자열")
    return parser.parse_args(argv)


def main(argv=None):
    for _stream in (sys.stdout, sys.stderr):
        if hasattr(_stream, "reconfigure"):
            _stream.reconfigure(encoding="utf-8")
    args = parse_args(argv)
    if args.from_env:
        head = os.environ.get("PR_HEAD_REF", "")
        base = os.environ.get("PR_BASE_REF", "")
        labels = os.environ.get("PR_LABELS", "")
        body = os.environ.get("PR_BODY", "")
    else:
        head = args.head_ref if args.head_ref is not None else os.environ.get("PR_HEAD_REF", "")
        base = args.base_ref if args.base_ref is not None else os.environ.get("PR_BASE_REF", "")
        labels = args.labels if args.labels is not None else os.environ.get("PR_LABELS", "")
        if args.body_file:
            with open(args.body_file, "r", encoding="utf-8", errors="replace") as handle:
                body = handle.read()
        elif args.body is not None:
            body = args.body
        else:
            body = os.environ.get("PR_BODY", "")
    ok, reason = evaluate(head, base, labels, body)
    print(("✅ 통과: " if ok else "❌ 실패: ") + reason)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
