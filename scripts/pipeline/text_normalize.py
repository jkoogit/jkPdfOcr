# -*- coding: utf-8 -*-
"""텍스트 정규화 모듈 (P01-02-10) — 정렬(SequenceMatcher) 이전에 적용.

3줄 정규화:
  ① strip_html 이후 html.unescape()  ② `\\_`→`_`  ③ `count(*)`/`select *`의 `*` 보존
고아 줄 보정:
  ④ 짧은 고아 줄(`니다.` 등)은 정렬 스트림에서만 앞줄 문맥과 연결.
     BBox 줄 분리는 유지 (Foxit/Xodo 형광펜 위치 보존).
"""
import html as _html
import re

MD_DECOR = '#*`'

# ③ `*` 보존: SQL 패턴의 별표를 플레이스홀더로 보호
_STAR_PATTERNS = (
    re.compile(r'\(\s*\*\s*\)'),        # count(*), sum(*) …
    re.compile(r'\bselect\s+\*', re.I),  # select * …
)
_PH = '\x00S{}\x00'


def strip_html(t):
    """HTML 마크업 제거 (태그 → 공백)."""
    return re.sub(r'<[^>]+>', ' ', t)


def unescape_entities(t):
    """① HTML 엔티티 디코딩 (strip_html 이후에 호출)."""
    return _html.unescape(t)


def unescape_markdown(t):
    """② Markdown 이스케이프 해제: `\\_` → `_`."""
    return t.replace('\\_', '_')


def _protect_stars(t):
    """③ SQL 패턴 `*`를 플레이스홀더로 보호."""
    prot = []

    def keep(m):
        prot.append(m.group(0))
        return _PH.format(len(prot) - 1)

    for pat in _STAR_PATTERNS:
        t = pat.sub(keep, t)
    return t, prot


def _restore_stars(t, prot):
    for i, p in enumerate(prot):
        t = t.replace(_PH.format(i), p)
    return t


def normalize_line(text):
    """전체 정규화: strip_html → unescape → `\\_`→`_` → `*`보존 → MD_DECOR 제거 → 공백 압축."""
    t = strip_html(text)
    t = unescape_entities(t)
    t = unescape_markdown(t)
    t, prot = _protect_stars(t)
    t = ''.join(ch for ch in t if ch not in MD_DECOR)
    t = _restore_stars(t, prot)
    return ' '.join(t.split()).strip()


# ---------------------------------------------------------------------------
# ④ 고아 줄 (짧은 문미 조각) — 정렬 스트림 전용 문맥 연결
# ---------------------------------------------------------------------------
# 문미 어미 조각: `니다.` `다.` `입니다.` `합니다.` `임.` `됨.` 등
# (1) 정확 일치: 줄 전체가 어미 조각인 경우
_ORPHAN_EXACT = frozenset((
    '니다.', '다.', '입니다.', '합니다.', '입니다', '합니다',
    '됩니다.', '임.', '됨.', '됨', '임', '이다.', '한다.', '된다.',
    '있음.', 'ます。', 'です。', '了。',
))
# (2) 초단 문미: 위 어미로 끝나되 줄 전체가 4자 이하 (예: `됩니다.` `exists.`)
_ORPHAN_SUFFIX = ('니다.', '다.', '임.', '됨.')
_ORPHAN_SUFFIX_MAX = 4


def is_orphan_line(line):
    """④ 짧은 고아 줄 판정: 문미 어미 조각 (예: `니다.`, `다.`).

    완전한 문장(`성능이 개선됩니다.`)은 고아 아님 — 정확 일치 또는
    4자 이하 초단 문미 endswith만 인정.
    """
    s = line.strip()
    if not s:
        return False
    if s in _ORPHAN_EXACT:
        return True
    return len(s) <= _ORPHAN_SUFFIX_MAX and any(s.endswith(e) for e in _ORPHAN_SUFFIX)


def join_orphan_context(lines):
    """④ 고아 줄을 앞줄에 연결 (정렬 스트림 전용, 원본 lines 불변).

    Returns:
        joined: 고아 줄이 앞줄에 연결된 문장 목록 (정렬 입력)
        spans:  joined[i] = (start, end) — 원본 lines 인덱스 [start, end)
                (정렬 후 원본 줄로 역매핑할 때 사용)
    """
    joined = []
    spans = []
    for i, ln in enumerate(lines):
        if joined and is_orphan_line(ln):
            joined[-1] = joined[-1] + ln
            spans[-1] = (spans[-1][0], i + 1)
        else:
            joined.append(ln)
            spans.append((i, i + 1))
    return joined, spans


def pepper_plain_lines(text):
    """Pepper 텍스트 → 정규화 줄 목록 (빈 줄 제거). 고아 연결은 별도."""
    out = []
    for ln in text.split('\n'):
        n = normalize_line(ln)
        if n:
            out.append(n)
    return out


def pepper_align_stream(text):
    """Pepper 텍스트 → 정렬 스트림 (정규화 + 고아 줄 문맥 연결).

    Returns:
        stream: SequenceMatcher 입력 문자열 (줄바꿈 조인)
        spans:  정렬 후 원본 pepper 줄로 역매핑용 span 목록
    """
    lines = pepper_plain_lines(text)
    joined, spans = join_orphan_context(lines)
    return '\n'.join(joined), spans
