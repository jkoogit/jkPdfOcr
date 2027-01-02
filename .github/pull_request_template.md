## OpenCode-Session

OpenCode-Session: ses_<세션ID>

> 로모 OpenCode 정식 하네스 세션에서 만든 PR이면 세션 ID(`ses_...`)를 위 줄에 적습니다.
> `session-guard` CI 가 본문에서 `OpenCode-Session: ses_[A-Za-z0-9]+` 를 확인합니다.
> `no-lomo` 라벨이 붙은 PR과 `dev -> stg` 승급 PR은 예외로 통과합니다.

## 변경 요약

- 

## 확인 체크리스트

- [ ] `python3 -m unittest discover -s scripts/pipeline -p "test_*.py"` 통과
- [ ] `python3 -m unittest discover -s scripts -p "test_*.py"` 통과
- [ ] `python3 scripts/check_harness.py` 오류 0건 · CJK 0건
- [ ] 태스크 PR은 base `dev` (승급 PR `dev -> stg` 머지 시 `--delete-branch` 금지)
- [ ] 비밀값·원본 PDF·개인정보 미포함
