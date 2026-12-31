#!/usr/bin/env python3
"""scripts/check_harness.py 규칙 7(`check_cjk`) 단위 테스트 (Python 표준 unittest).

임시 디렉터리(tempfile.TemporaryDirectory)에 최소 문서 트리를 만들고 검증한다:
정상 한글 통과, 코드 펜스 블록·인라인 백틱 허용, 그 외 모든 CJK(한자·히라가나·
가타카나·태국어·데바나가리) 차단, 백틱 없는 괄호 주석 CJK 차단
(P01-02-12 통일 룰셋 — 괄호 예외 폐지).

실행:
  python scripts/test_check_cjk.py
"""

import os
import sys
import tempfile
import unittest

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

import check_harness  # noqa: E402

HISTORY_TABLE = (
    "| 일자 | 세션 | 태스크 | 작업자 | 작업내용 | 생성에이전트 | 모델 | 참고문서 | 비고 |\n"
    "| --- | --- | --- | --- | --- | --- | --- | --- | --- |\n"
    "| 2026-12-31 | P01 | P01-02-12 | 보스 | 테스트 작업 | OpenCode | Qwen4-35B | - | [0028-01] |\n"
)


def make_doc(body="# 제목\n\n본문", status="draft", history=HISTORY_TABLE):
    return f"---\nstatus: {status}\ntitle: 테스트 문서\n---\n\n{body}\n\n{history}"


class CjkFixtureTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = self._tmp.name
        self.create_valid_repo()

    def write(self, rel, content):
        path = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        # newline="" — Windows 텍스트 모드 줄바꿈 변환(\n→\r\n)을 막는다.
        with open(path, "w", encoding="utf-8", newline="") as handle:
            handle.write(content)
        return path

    def create_valid_repo(self):
        self.write("docs/STATUS.md", make_doc())
        self.write("docs/00.프로젝트/README_주제.md", make_doc("# 00.프로젝트"))
        self.write("docs/00.프로젝트/01-prd.md", make_doc())

    def write_prd(self, body):
        self.write("docs/00.프로젝트/01-prd.md", make_doc(body))

    def run_checks(self):
        return check_harness.run_checks(self.root)

    def cjk_errors(self, errors):
        return [e for e in errors if "CJK 혼입" in e]

    def assert_error_contains(self, errors, fragment):
        self.assertTrue(
            any(fragment in error for error in errors),
            f"'{fragment}' not found in errors: {errors}",
        )

    def assert_no_error_contains(self, errors, fragment):
        self.assertFalse(
            any(fragment in error for error in errors),
            f"'{fragment}' unexpectedly found in errors: {errors}",
        )


class TestRule7CjkContamination(CjkFixtureTestCase):
    """규칙 7: CJK(한자·일본어·태국어·데바나가리 등) 혼입 검사 — 통일 룰셋."""

    def test_clean_korean_doc_has_no_cjk_errors(self):
        # 정상 한글 — CJK 혼입 오류 없고 전체 규칙도 통과해야 한다.
        self.write_prd("이 문서는 정상 한글 문서이다. 숫자 123과 기호 !@#을 포함한다.")
        checked, extra, errors = self.run_checks()
        self.assertEqual(self.cjk_errors(errors), [])
        self.assertEqual(errors, [])

    def test_inline_backtick_cjk_is_allowed(self):
        # 인라인 백틱(`...`) 구간 — 허용(통일 룰셋의 유일한 면제 수단).
        self.write_prd("용어 `自检`는 중국어 표현이고 `过程`도 같다.")
        checked, extra, errors = self.run_checks()
        self.assertEqual(self.cjk_errors(errors), [])
        self.assertEqual(errors, [])

    def test_cjk_in_code_fence_is_ignored(self):
        # 코드블록 내 한자 — 무시.
        self.write_prd("코드 예시:\n\n```text\n过程中\n```\n")
        checked, extra, errors = self.run_checks()
        self.assertEqual(self.cjk_errors(errors), [])

    def test_body_cjk_is_blocked(self):
        # 본문 한자 — 차단.
        self.write_prd("본문에 过程中가 혼입되었다.")
        checked, extra, errors = self.run_checks()
        self.assert_error_contains(errors, "CJK 혼입")
        self.assert_error_contains(errors, "过程")

    def test_hangul_cjk_paren_without_backtick_is_blocked(self):
        # P01-02-12 통일 룰셋: 백틱 없는 괄호 주석 CJK — 차단(괄호 예외 폐지).
        self.write_prd("자체 점검(自检)은 핵심 개념이다.")
        checked, extra, errors = self.run_checks()
        self.assert_error_contains(errors, "CJK 혼입")
        self.assert_error_contains(errors, "自")

    def test_hangul_cjk_paren_with_mixed_content_is_blocked(self):
        # 한글·영문과 섞인 괄호 끝 CJK 혼입 — 차단.
        self.write_prd("확인(설치済み) 같은 혼입은 차단한다.")
        checked, extra, errors = self.run_checks()
        self.assert_error_contains(errors, "CJK 혼입")
        self.assert_error_contains(errors, "済")

    def test_paren_end_mixed_cjk_agp_example_is_blocked(self):
        # 이전 작업(S12 허점)의 예시 케이스 — 통일 룰셋에서도 차단 유지.
        self.write_prd("확인(AGP 최소·로컬 설치済み) 같은 혼입은 차단한다.")
        checked, extra, errors = self.run_checks()
        self.assert_error_contains(errors, "CJK 혼입")
        self.assert_error_contains(errors, "済")

    def test_japanese_hiragana_is_blocked(self):
        # 일본어 히라가나 — 차단.
        self.write_prd("본문에ひらがなが混입되었다.")
        checked, extra, errors = self.run_checks()
        self.assert_error_contains(errors, "CJK 혼입")

    def test_japanese_katakana_is_blocked(self):
        # 일본어 가타카나 — 차단.
        self.write_prd("본문에カタカナが混입되었다.")
        checked, extra, errors = self.run_checks()
        self.assert_error_contains(errors, "CJK 혼입")

    def test_thai_is_blocked(self):
        # 태국어 — 차단.
        self.write_prd("본문에สวัสดี가混入되었다.")
        checked, extra, errors = self.run_checks()
        self.assert_error_contains(errors, "CJK 혼입")

    def test_devanagari_is_blocked(self):
        # 데바나가리 — 차단.
        self.write_prd("본문에नमस्ते가混入되었다.")
        checked, extra, errors = self.run_checks()
        self.assert_error_contains(errors, "CJK 혼입")

    def test_cjk_without_hangul_explanation_is_blocked(self):
        # 한글 설명 없이 CJK만 있는 경우 — 차단.
        self.write_prd("自检(自己確認)는 중국어 표현이다.")
        checked, extra, errors = self.run_checks()
        self.assert_error_contains(errors, "CJK 혼입")

    def test_english_latin_is_not_flagged(self):
        # 영어 라틴 문자는 범위 제외 — 미검출.
        self.write_prd("This is English text with numbers 123 and symbols !@#.")
        checked, extra, errors = self.run_checks()
        self.assertEqual(self.cjk_errors(errors), [])

    def test_multiple_cjk_in_one_line_reports_once(self):
        # 한 줄에 여러 CJK가 있어도 오류는 1건으로 보고한다.
        self.write_prd("过程과 中復이 같은 줄에 있다.")
        checked, extra, errors = self.run_checks()
        self.assertEqual(len(self.cjk_errors(errors)), 1)

    def test_error_message_format(self):
        # 오류 문구 형식:
        # "CJK 혼입: '<문자>' (주변: '<컨텍스트>') — 코드블록·인라인 백틱(`...`) 외 사용 금지"
        self.write_prd("본문에 过程이 있다.")
        checked, extra, errors = self.run_checks()
        cjk = self.cjk_errors(errors)
        self.assertEqual(len(cjk), 1)
        self.assert_error_contains(cjk, "01-prd.md:")
        self.assert_error_contains(cjk, "CJK 혼입: '过'")
        self.assert_error_contains(cjk, "코드블록·인라인 백틱(`...`) 외 사용 금지")


class TestCheckCjkUnit(CjkFixtureTestCase):
    """`check_cjk` 함수 직접 호출 단위 테스트 (strip_code 연동)."""

    def cjk_check(self, text):
        errors = []
        rel = os.path.join("docs", "00.프로젝트", "01-prd.md")
        check_harness.check_cjk(
            os.path.join(self.root, rel),
            check_harness.strip_code(text),
            self.root,
            errors,
        )
        return errors

    def test_direct_call_flags_body_cjk(self):
        errors = self.cjk_check("본문에 过程中가 있다.")
        self.assertEqual(len(errors), 1)
        self.assert_error_contains(errors, "过程")

    def test_direct_call_allows_inline_backtick_cjk(self):
        errors = self.cjk_check("용어 `自检`는 중국어 표현이다.")
        self.assertEqual(errors, [])

    def test_direct_call_blocks_hangul_cjk_paren(self):
        # 괄호 예외 폐지 — 직접 호출에서도 차단.
        errors = self.cjk_check("자체 점검(自检)은 핵심이다.")
        self.assertEqual(len(errors), 1)
        self.assert_error_contains(errors, "自")

    def test_direct_call_blocks_paren_end_mixed_cjk(self):
        # 괄호 끝 혼입 케이스 — 직접 호출에서도 차단.
        errors = self.cjk_check("확인(설치済み) 참고.")
        self.assertEqual(len(errors), 1)
        self.assert_error_contains(errors, "済")

    def test_direct_call_ignores_code_lines(self):
        errors = self.cjk_check("```\n过程中\n```\n")
        self.assertEqual(errors, [])

    def test_direct_call_ignores_blank_lines(self):
        errors = self.cjk_check("\n\n   \n")
        self.assertEqual(errors, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
