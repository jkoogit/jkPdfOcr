# -*- coding: utf-8 -*-
r"""auto_toc.py — 자동 목차(PDF 북마크/아웃라인) 수집·주입 (P03-03 · 이슈 #41 5번).

CPU 100% 결정론적 3층 구조 (로모 LLM 호출 0):
  L1 extract_builtin_toc_and_links(pdf_path)
      입력 PDF의 내장 아웃라인(fitz.get_toc) 또는 내부 GOTO 링크를 수집.
      GOTO 링크는 링크 사각형 안 텍스트로 (제목, 인쇄쪽)을 읽고
      최빈 오프셋(PDF쪽 - 인쇄쪽)과 일치하는 링크만 씨앗으로 채택한다
      (오류 링크 컷 — 예: `요약 77 -> 50` 같은 오링크 제거).
  L2 detect_toc_pages / parse_toc_text / infer_page_offset  (주력)
      앞 60면에서 목차 키워드(목차/차례/CONTENTS) + 숫자로 끝나는 줄 밀도로
      목차면을 검출하고, 4유형(공백+숫자 / 점선 리더 / `|` 복수항목 /
      줄바꿈 병합·로마숫자)을 파싱한다. 제목 정규화 앞 12자로 전 면을
      스캔해 최빈 오프셋(PDF쪽 - 인쇄쪽)을 역산하고 지지율·제목 재현율을
      산출한다(오프셋은 책마다 달라 반드시 역산).
  L3 extract_clean_headings(pepper_dir, bbox_cache)
      `_pepper_cache` 마크다운 헤딩(`# `·`## `·`### `)을 L2 교차검증·보강 및
      목차 없는 책의 폴백 북마크로 사용. 환각 가드:
        - `_bbox_cache.json` 의 `lines == 0`(또는 오류/누락) 면은 통째로 제외
          (빈 면에서 Pepper 가 만드는 가짜 `# 1. Introduction` 차단)
        - 코드펜스(``` / ~~~) 내부 `#` 제외
        - `#` 뒤 공백 필수 (`#Question:` 같은 잡음 제외)
  inject_pdf_toc(input_pdf, entries, output_pdf)
      fitz 또는 pypdf 로 outline 주입. 원본 무변경 — 반드시 별도 출력 파일로만
      저장한다(input == output 이면 ValueError).

설계 근거(2027-01-02 선조사): 4권 실측 오프셋 수렴 +2/+2/-1/+22, 목차 제목
재현율 79.8~93.8%, 최종 `_byImg.pdf` 텍스트 레이어엔 `#` 이 0건이라 목차 소스는
반드시 `_pepper_cache` 를 사용한다. 기본 동작은 off — `nightly_batch.py`
`--auto-toc` 옵션으로만 켠다.
"""
import json
import os
import re
import unicodedata
from collections import Counter

# ---------------------------------------------------------------------------
# 모드 / 임계값 (결정론적)
# ---------------------------------------------------------------------------
AUTO_TOC_MODES = ('off', 'auto')
MAX_TOC_SCAN_PAGES = 60          # 앞 60면까지만 목차면 검색
MAX_TOC_CONTINUATION = 12        # 목차 시작면 뒤 연속 확장 최대 면수
MIN_TOC_ENDNUM_LINES = 2         # 목차 키워드 면의 최소 번호-끝줄 수
MIN_TOC_DENSITY = 0.25           # 목차 키워드 면의 최소 번호-끝줄 밀도
CONT_DENSITY = 0.40              # 연속 목차면 판정 밀도
CONT_MIN_ENDNUM = 3              # 연속 목차면 판정 최소 번호-끝줄 수
TITLE_KEY_LEN = 12               # 제목 정규화 매칭 키 길이(앞 12자)
MIN_TITLE_KEY_LEN = 4            # 너무 짧은 제목은 매칭에서 제외
ACCEPT_RECALL = 0.40             # 오프셋 채택 최소 제목 재현율
ACCEPT_SUPPORT = 0.60            # 오프셋 채택 최소 지지율
HEADING_MAX_LEVEL = 3            # L3 헤딩 레벨 상한

_TOC_KEYWORDS = ('목차', '차례', 'contents')
_TOC_HEADER_RE = re.compile(
    r'^(?:목차|차례|contents)(?:\s*[ivxlcdm\d]{1,4})?$', re.IGNORECASE)
_LABEL_ONLY_RE = re.compile(
    r'^(?:PART|CHAPTER)\s*\d+[.:]?$|^\d{1,2}\s*장$|^아이템\s*\d+[.)]?$'
    r'|^[①②③④⑤⑥⑦⑧⑨⑩]$|^(?:PART|CHAPTER|ITEM|아이템)$', re.IGNORECASE)
_SECTION_LABEL_RE = re.compile(
    r'^(?:PART|CHAPTER)\b|^\d{1,2}\s*장(?:\s*_|\s|$)|^[①②③④⑤⑥⑦⑧⑨⑩]'
    r'|^아이템\s*\d+[.)]?$', re.IGNORECASE)
_ROMAN_RE = re.compile(r'^[ivxlcdm]+$')
_ROMAN_VALUES = {'i': 1, 'v': 5, 'x': 10, 'l': 50, 'c': 100, 'd': 500, 'm': 1000}
_FENCE_RE = re.compile(r'^\s*(`{3,}|~{3,})')
_HEADING_LINE_RE = re.compile(r'^(#{1,6})\s+(.+?)\s*$')


# ---------------------------------------------------------------------------
# 제목 정규화 / 매칭 키
# ---------------------------------------------------------------------------
def normalize_title(text):
    """목차 제목에서 접두어 라벨(PART/CHAPTER/N장_/아이템 N./①②/::)을 분리한다."""
    s = unicodedata.normalize('NFKC', str(text or '')).strip()
    s = re.sub(r'^#{1,6}\s*', '', s)
    s = re.sub(r'^(?:PART|CHAPTER)\s*\d+\s*[.:]?\s*', '', s, flags=re.IGNORECASE)
    s = re.sub(r'^\d{1,2}\s*장\s*_?\s*', '', s)
    s = re.sub(r'^아이템\s*\d+\s*[.)]?\s*', '', s)
    s = re.sub(r'^[①②③④⑤⑥⑦⑧⑨⑩]\s*', '', s)
    s = re.sub(r'^::\s*', '', s)
    s = s.strip(' -_·:|')
    s = re.sub(r'\s+', ' ', s).strip()
    return s


def normalize_for_match(text):
    """매칭용 — 소문자화 후 한글·영문·숫자만 남긴다(공백·문장부호 제거)."""
    s = unicodedata.normalize('NFKC', str(text or '')).lower()
    return re.sub(r'[^0-9a-z가-힣]', '', s)


def title_key(text, n=TITLE_KEY_LEN):
    """정규화 제목의 앞 n자 매칭 키(공백·문장부호 제거)."""
    return normalize_for_match(normalize_title(text))[:n]


def prefix_kind(title):
    """접두어 계층 판별: part / chapter / item / group(①②) / sub(1.1) / num(01 ) / plain."""
    s = str(title or '').strip()
    if re.match(r'^PART\b', s, re.IGNORECASE):
        return 'part'
    if re.match(r'^CHAPTER\b', s, re.IGNORECASE):
        return 'chapter'
    if re.match(r'^\d{1,2}\s*장(?:\s*_|\s|$)', s):
        return 'chapter'
    if re.match(r'^아이템\s*\d+', s):
        return 'item'
    if re.match(r'^[①②③④⑤⑥⑦⑧⑨⑩]', s):
        return 'group'
    if re.match(r'^\d{1,2}\.\d{1,2}(?:\s|$)', s):
        return 'sub'
    if re.match(r'^\d{1,2}\s+\S', s):
        return 'num'
    return 'plain'


_BASE_LEVELS = {
    'part': 1, 'chapter': 1, 'group': 1,
    'item': 2, 'sub': 2, 'num': 2, 'plain': 2,
}


def assign_levels(entries):
    """접두어 계층으로 level(1..6)을 부여한다.

    PART 가 있으면 CHAPTER 를 2로 내리고, 최상위가 1이 되도록 정규화한다.
    """
    kinds = [prefix_kind(e.get('title')) for e in entries]
    levels = [_BASE_LEVELS[k] for k in kinds]
    if any(k == 'part' for k in kinds):
        levels = [(1 if k == 'part' else lv + 1) for k, lv in zip(kinds, levels)]
    if levels:
        shift = min(levels) - 1
    else:
        shift = 0
    for e, k, lv in zip(entries, kinds, levels):
        e['kind'] = k
        e['level'] = max(1, min(6, lv - shift))
    return entries


# ---------------------------------------------------------------------------
# 로마숫자 / 목차 줄 파싱 (4유형)
# ---------------------------------------------------------------------------
def _to_roman(n):
    if n <= 0 or n > 3999:
        return ''
    table = ((1000, 'm'), (900, 'cm'), (500, 'd'), (400, 'cd'), (100, 'c'),
             (90, 'xc'), (50, 'l'), (40, 'xl'), (10, 'x'), (9, 'ix'),
             (5, 'v'), (4, 'iv'), (1, 'i'))
    out = []
    for v, sym in table:
        while n >= v:
            out.append(sym)
            n -= v
    return ''.join(out)


def is_roman_numeral(text):
    s = str(text or '').strip().lower()
    if not s or not _ROMAN_RE.match(s):
        return False
    total = 0
    prev = 0
    for ch in reversed(s):
        v = _ROMAN_VALUES[ch]
        if v < prev:
            total -= v
        else:
            total += v
            prev = v
    return _to_roman(total) == s


def _is_toc_header(line):
    s = re.sub(r'\s+', ' ', str(line or '')).strip()
    s = s.lstrip('#').strip()
    s = re.sub(r'[/:：]+$', '', s).strip()
    return bool(_TOC_HEADER_RE.fullmatch(s))


def _is_label_only(line):
    s = str(line or '').strip()
    return bool(_LABEL_ONLY_RE.fullmatch(s))


def _split_title_page(seg):
    """한 조각(제목 + 페이지 번호)을 파싱한다.

    반환: {'title', 'printed_page', 'roman'} 또는 None.
    숫자만 있는 줄은 {'title': '', 'printed_page': N, 'roman': False}.
    """
    s = re.sub(r'\s+', ' ', str(seg or '')).strip()
    if not s:
        return None
    if re.fullmatch(r'\d{1,4}', s):
        return {'title': '', 'printed_page': int(s), 'roman': False}
    # ① 점선 리더: `01장_축적 ............ 29`, `축적......413`
    m = re.match(r'^(.*?\S)\s*[.·_\-]{2,}\s*(\d{1,4})$', s)
    if m:
        title = m.group(1).strip().strip('|').strip()
        return {'title': title, 'printed_page': int(m.group(2)), 'roman': False}
    # ② 로마숫자 페이지: `옮긴이의 말........viii`, `차례 v`
    m = re.match(r'^(.*?\S)\s*[.·_\-]{1,}\s*([ivxlcdm]{1,8})$', s, re.IGNORECASE)
    if m and is_roman_numeral(m.group(2)):
        return {'title': m.group(1).strip(), 'printed_page': None, 'roman': True}
    m = re.match(r'^(.*?\S)\s+([ivxlcdm]{1,8})$', s, re.IGNORECASE)
    if m and is_roman_numeral(m.group(2)):
        return {'title': m.group(1).strip(), 'printed_page': None, 'roman': True}
    # ③ 공백 + 숫자: `CHAPTER 01 RAG 이해하기 024`, `아이템 1. ... 8`
    m = re.match(r'^(.*?\S)\s+(\d{1,4})$', s)
    if m:
        return {'title': m.group(1).strip(), 'printed_page': int(m.group(2)),
                'roman': False}
    return None


def _finalize_entry(p):
    title = re.sub(r'\s+', ' ', str(p.get('title') or '')).strip().strip('|').strip()
    return {'title': title, 'printed_page': p.get('printed_page'),
            'roman': bool(p.get('roman')), 'kind': prefix_kind(title), 'level': 1}


def _parse_multi_entries(line):
    """`|` 로 한 줄에 복수 항목이 있는 유형 — 모든 조각이 항목일 때만 분리한다."""
    if '|' not in line:
        return None
    parts = [p.strip() for p in line.split('|') if p.strip()]
    if len(parts) < 2:
        return None
    out = []
    for part in parts:
        p = _split_title_page(part)
        if not p or not p.get('title'):
            return None
        if _is_label_only(p['title']) or _is_toc_header(p['title']):
            return None
        if p.get('printed_page') is None and not p.get('roman'):
            return None
        out.append(_finalize_entry(p))
    return out


def parse_toc_line(line):
    """목차 한 줄 → 항목 리스트(0개 이상). `|` 복수 항목은 여러 개를 반환한다."""
    raw = str(line or '').strip()
    if not raw:
        return []
    raw = re.sub(r'^#{1,6}\s*', '', raw).strip()
    if not raw or _is_toc_header(raw) or _is_label_only(raw):
        return []
    multi = _parse_multi_entries(raw)
    if multi is not None:
        return multi
    p = _split_title_page(raw)
    if p and p.get('title'):
        title = p['title']
        if _is_toc_header(title) or _is_label_only(title):
            return []
        return [_finalize_entry(p)]
    return []


def parse_toc_text(text):
    """목차면 텍스트(여러 줄) → 항목 리스트.

    줄바꿈으로 분리된 제목(`...접근자 메시지를` / `사용하라 102`)은 직전 줄들을
    pending 에 모아 합친다. 번호 없는 섹션 라벨(PART/CHAPTER/①)은 버린다.
    """
    entries = []
    pending = []
    for raw in str(text or '').splitlines():
        line = raw.strip()
        if not line:
            continue
        line = re.sub(r'^#{1,6}\s*', '', line).strip()
        if not line or _is_toc_header(line) or _is_label_only(line):
            continue
        multi = _parse_multi_entries(line)
        if multi is not None:
            if pending:
                multi[0]['title'] = (' '.join(pending + [multi[0]['title']])).strip()
                multi[0]['kind'] = prefix_kind(multi[0]['title'])
                pending = []
            entries.extend(multi)
            continue
        p = _split_title_page(line)
        if p is not None:
            if not p.get('title'):
                # 숫자만 있는 줄 — 직전 제목 줄과 결합
                if pending:
                    entries.append(_finalize_entry({
                        'title': ' '.join(pending), 'printed_page': p['printed_page'],
                        'roman': p['roman']}))
                    pending = []
                continue
            title = p['title']
            if _is_toc_header(title) or _is_label_only(title):
                continue
            if re.fullmatch(r'(?i)(part|chapter|item|아이템)', title):
                continue
            if pending:
                title = ' '.join(pending + [title])
                pending = []
            entries.append(_finalize_entry({
                'title': title, 'printed_page': p['printed_page'],
                'roman': p['roman']}))
            continue
        if _SECTION_LABEL_RE.match(line):
            pending = []
            continue
        pending.append(line)
        if len(pending) > 3:
            pending.pop(0)
    return entries


# ---------------------------------------------------------------------------
# L2 — 목차면 검출 / 오프셋 역산 / 면 매핑
# ---------------------------------------------------------------------------
def _line_has_page_number(line):
    s = str(line or '').strip()
    if not s:
        return False
    if '|' in s:
        if _parse_multi_entries(s):
            return True
        s = s.replace('|', ' ')
    p = _split_title_page(s)
    if not p or not p.get('title'):
        return False
    if _is_label_only(p['title']) or _is_toc_header(p['title']):
        return False
    if re.fullmatch(r'(?i)(part|chapter|item|아이템)', p['title']):
        return False
    return p.get('printed_page') is not None


def detect_toc_pages(page_texts, max_pages=MAX_TOC_SCAN_PAGES):
    """앞 max_pages 면에서 목차면을 검출한다(키워드 + 숫자-끝줄 밀도 + 연속 확장)."""
    pages = sorted(int(p) for p in (page_texts or {}) if 1 <= int(p) <= max_pages)
    stats = {}
    for p in pages:
        lines = [l.strip() for l in str(page_texts[p]).splitlines() if l.strip()]
        if not lines:
            stats[p] = (False, 0, 0.0, 0, False)
            continue
        has_kw = any(_is_toc_header(l) for l in lines[:8])
        endnum = sum(1 for l in lines if _line_has_page_number(l))
        ratio = endnum / len(lines)
        stats[p] = (has_kw, endnum, ratio, len(lines), True)
    toc = set()
    for p in pages:
        has_kw, endnum, ratio, _n, ok = stats[p]
        if ok and has_kw and endnum >= MIN_TOC_ENDNUM_LINES \
                and ratio >= MIN_TOC_DENSITY:
            toc.add(p)
    for seed in sorted(toc):
        p = seed + 1
        steps = 0
        while p <= max_pages and p in stats and steps < MAX_TOC_CONTINUATION:
            has_kw, endnum, ratio, _n, ok = stats[p]
            if ok and endnum >= CONT_MIN_ENDNUM and ratio >= CONT_DENSITY:
                toc.add(p)
                p += 1
                steps += 1
            else:
                break
    return sorted(toc)


def infer_page_offset(entries, page_texts, exclude_pages=None):
    """목차 항목 제목(정규화 앞 12자)으로 전 면을 스캔해 최빈 오프셋을 역산한다.

    오프셋 = PDF쪽 - 인쇄쪽. 목차면 자신은 스캔에서 제외한다.
    반환: {'offset', 'matched', 'total', 'recall', 'support', 'accepted', 'votes'}
      - recall  = 최빈 오프셋 지지 항목 수 / 번호 있는 목차 항목 수
      - support = 최빈 오프셋 지지 항목 수 / 한 번이라도 매칭된 항목 수
    """
    exclude = set(int(p) for p in (exclude_pages or []))
    texts = {int(p): t for p, t in (page_texts or {}).items()}
    pages = sorted(p for p in texts if p not in exclude)
    norm_pages = {p: normalize_for_match(texts[p]) for p in pages}
    votes = Counter()
    total = 0
    hit_entries = 0
    for e in entries or []:
        if e.get('printed_page') is None or e.get('roman'):
            continue
        total += 1
        key = title_key(e.get('title'))
        if len(key) < MIN_TITLE_KEY_LEN:
            continue
        hit = False
        printed = int(e['printed_page'])
        for p in pages:
            if key in norm_pages[p]:
                votes[p - printed] += 1
                hit = True
        if hit:
            hit_entries += 1
    if not votes:
        return {'offset': None, 'matched': 0, 'total': total, 'recall': 0.0,
                'support': 0.0, 'accepted': False, 'votes': {}}
    best_off, best_votes = sorted(
        votes.items(), key=lambda kv: (-kv[1], abs(kv[0]), kv[0]))[0]
    recall = best_votes / total if total else 0.0
    support = best_votes / hit_entries if hit_entries else 0.0
    accepted = recall >= ACCEPT_RECALL and support >= ACCEPT_SUPPORT
    top = dict(sorted(votes.items(), key=lambda kv: (-kv[1], abs(kv[0]), kv[0]))[:5])
    return {'offset': best_off, 'matched': best_votes, 'total': total,
            'recall': round(recall, 4), 'support': round(support, 4),
            'accepted': accepted, 'votes': top}


def map_toc_entries(entries, offset, page_texts=None):
    """목차 항목 + 오프셋 → PDF쪽 매핑 항목(범위 밖 제외, 제목 존재 여부 verified)."""
    texts = {int(p): t for p, t in (page_texts or {}).items()} if page_texts else {}
    norm_pages = {p: normalize_for_match(t) for p, t in texts.items()}
    mapped = []
    seen = set()
    for e in entries or []:
        if e.get('roman') or e.get('printed_page') is None:
            continue
        pdf_page = int(e['printed_page']) + int(offset)
        if pdf_page < 1:
            continue
        if norm_pages and pdf_page not in norm_pages:
            continue
        key = title_key(e.get('title'))
        verified = (key in norm_pages.get(pdf_page, '')) if norm_pages else None
        dk = (pdf_page, key)
        if dk in seen:
            continue
        seen.add(dk)
        mapped.append({
            'title': e['title'], 'pdf_page': pdf_page,
            'printed_page': int(e['printed_page']),
            'level': int(e.get('level', 1)),
            'kind': e.get('kind', prefix_kind(e.get('title'))),
            'source': 'toc', 'verified': verified})
    return mapped


# ---------------------------------------------------------------------------
# L1 — 입력 PDF 내장 아웃라인 / GOTO 링크 (검증 통과 링크만 채택)
# ---------------------------------------------------------------------------
def validate_link_records(records, offset=None):
    """GOTO 링크 기록(링크 사각형 텍스트 + 대상 쪽)을 오프셋 역검증한다.

    records 항목: {'src_page', 'target_page', 'text'}
    최빈 오프셋(target - 인쇄쪽)과 어긋나는 링크는 cut(오류 링크 컷).
    """
    parsed = []
    for rec in records or []:
        text = rec.get('text') or ''
        entries = parse_toc_text(text) if text else []
        ent = next((e for e in entries if e.get('printed_page') is not None), None)
        item = dict(rec)
        if ent is not None:
            item['title'] = ent['title']
            item['printed_page'] = int(ent['printed_page'])
        parsed.append(item)
    offsets = [int(r['target_page']) - int(r['printed_page'])
               for r in parsed if r.get('printed_page') is not None]
    if offset is None and offsets:
        cnt = Counter(offsets)
        offset = sorted(cnt.items(), key=lambda kv: (-kv[1], abs(kv[0]), kv[0]))[0][0]
    kept, cut = [], []
    for r in parsed:
        if r.get('printed_page') is None or offset is None:
            cut.append(r)
        elif int(r['target_page']) - int(r['printed_page']) == int(offset):
            kept.append(r)
        else:
            cut.append(r)
    kept_entries = []
    for r in kept:
        kept_entries.append({
            'title': r['title'], 'pdf_page': int(r['target_page']),
            'printed_page': int(r['printed_page']), 'level': 1,
            'kind': prefix_kind(r['title']), 'source': 'link', 'verified': True})
    assign_levels(kept_entries)
    return {'offset': offset, 'kept': kept, 'cut': cut,
            'kept_entries': kept_entries}


def extract_builtin_toc_and_links(pdf_path):
    """입력 PDF 의 내장 아웃라인(fitz.get_toc) + GOTO 링크(검증 통과분) 수집."""
    res = {'outline': [], 'links': [], 'link_offset': None,
           'cut_links': [], 'link_records': [], 'error': None}
    if not pdf_path or not os.path.isfile(pdf_path):
        return res
    try:
        import fitz
    except Exception:  # noqa: BLE001 — 선택 의존성
        fitz = None
    if fitz is not None:
        doc = None
        try:
            doc = fitz.open(pdf_path)
            toc = doc.get_toc(simple=True) or []
            for lvl, title, page in toc:
                try:
                    page_i = int(page)
                except (TypeError, ValueError):
                    continue
                title_s = str(title or '').strip()
                if title_s and page_i >= 1:
                    res['outline'].append({
                        'title': title_s, 'pdf_page': page_i,
                        'level': max(1, min(6, int(lvl))),
                        'kind': 'chapter' if int(lvl) == 1 else 'plain',
                        'source': 'outline', 'verified': True,
                        'printed_page': None})
            records = []
            link_goto = getattr(fitz, 'LINK_GOTO', 1)
            for pno in range(doc.page_count):
                try:
                    page = doc[pno]
                    links = page.get_links() or []
                except Exception:  # noqa: BLE001 — 면별 실패는 건너뜀
                    continue
                for lk in links:
                    if lk.get('kind') != link_goto:
                        continue
                    target = lk.get('page')
                    try:
                        target_i = int(target)
                    except (TypeError, ValueError):
                        continue
                    if target_i < 0:
                        continue
                    text = ''
                    rect = lk.get('from')
                    if rect is not None:
                        try:
                            text = page.get_text('text', clip=rect) or ''
                        except Exception:  # noqa: BLE001
                            text = ''
                    records.append({'src_page': pno + 1,
                                    'target_page': target_i + 1,
                                    'text': text.strip()})
            if records:
                val = validate_link_records(records)
                res['link_records'] = records
                res['link_offset'] = val['offset']
                res['links'] = val['kept_entries']
                res['cut_links'] = val['cut']
            return res
        except Exception as e:  # noqa: BLE001 — 손상 PDF 등은 우아하게 빈 결과
            res['error'] = f'fitz: {e}'
        finally:
            if doc is not None:
                try:
                    doc.close()
                except Exception:  # noqa: BLE001
                    pass
    # pypdf 폴백 — 아웃라인만 읽는다
    try:
        from pypdf import PdfReader
        reader = PdfReader(pdf_path)
        try:
            ol = reader.outline or []
        except Exception:  # noqa: BLE001
            ol = []

        def _walk(items, depth=1):
            for it in items:
                if isinstance(it, list):
                    _walk(it, depth + 1)
                    continue
                try:
                    title = str(it.title or '').strip()
                    page_i = reader.get_destination_page_number(it) + 1
                except Exception:  # noqa: BLE001
                    continue
                if title and page_i >= 1:
                    res['outline'].append({
                        'title': title, 'pdf_page': page_i,
                        'level': max(1, min(6, depth)),
                        'kind': 'chapter' if depth == 1 else 'plain',
                        'source': 'outline', 'verified': True,
                        'printed_page': None})
        _walk(ol)
    except Exception as e:  # noqa: BLE001
        if not res.get('error'):
            res['error'] = f'pypdf: {e}'
    return res


# ---------------------------------------------------------------------------
# L3 — _pepper_cache 클린 헤딩 (환각 가드)
# ---------------------------------------------------------------------------
def load_pepper_texts(pepper_dir):
    """`_pepper_cache/pg_NNN.txt` → {pdf_page(int): text}."""
    out = {}
    if not pepper_dir or not os.path.isdir(pepper_dir):
        return out
    try:
        names = os.listdir(pepper_dir)
    except OSError:
        return out
    for name in names:
        m = re.fullmatch(r'pg_(\d+)\.txt', name, re.IGNORECASE)
        if not m:
            continue
        pg = int(m.group(1))
        try:
            with open(os.path.join(pepper_dir, name), encoding='utf-8',
                      errors='replace') as f:
                out[pg] = f.read()
        except OSError:
            continue
    return dict(sorted(out.items()))


def page_cache_clean(bbox_cache, pg):
    """환각 가드: `_bbox_cache.json` 해당 면의 lines 가 0/오류/누락이면 제외."""
    if bbox_cache is None:
        return True
    if not isinstance(bbox_cache, dict):
        return False
    ext = bbox_cache.get(str(int(pg)))
    if not isinstance(ext, dict):
        return False
    if ext.get('error'):
        return False
    return len(ext.get('lines') or []) > 0


def parse_heading_lines(text, max_level=HEADING_MAX_LEVEL):
    """마크다운 헤딩 줄 파싱 — 코드펜스 제외, `#` 뒤 공백 필수."""
    out = []
    in_fence = False
    fence_char = ''
    for raw in str(text or '').splitlines():
        line = raw.rstrip()
        fm = _FENCE_RE.match(line)
        if fm:
            ch = fm.group(1)[0]
            if not in_fence:
                in_fence = True
                fence_char = ch
            elif ch == fence_char:
                in_fence = False
                fence_char = ''
            continue
        if in_fence:
            continue
        hm = _HEADING_LINE_RE.match(line)
        if not hm:
            continue
        lvl = len(hm.group(1))
        title = hm.group(2).strip().rstrip('#').strip()
        if not title:
            continue
        out.append({'level': max(1, min(int(max_level), lvl)), 'title': title})
    return out


def extract_clean_headings(pepper_dir, bbox_cache=None,
                           max_level=HEADING_MAX_LEVEL):
    """`_pepper_cache` + `_bbox_cache` → 환각 가드를 통과한 헤딩 목록."""
    texts = load_pepper_texts(pepper_dir)
    out = []
    for pg, text in texts.items():
        if not page_cache_clean(bbox_cache, pg):
            continue
        for h in parse_heading_lines(text, max_level=max_level):
            out.append({'title': h['title'], 'pdf_page': int(pg),
                        'level': h['level'], 'kind': 'heading',
                        'source': 'heading', 'verified': True,
                        'printed_page': None})
    return out


def headings_as_fallback(headings):
    """목차 없는 책의 폴백 북마크 — 클린 헤딩을 중복 제거해 항목으로 변환."""
    out = []
    seen = set()
    for h in headings or []:
        key = title_key(h.get('title'))
        if len(key) < 2:
            continue
        dk = (int(h['pdf_page']), key)
        if dk in seen:
            continue
        seen.add(dk)
        out.append({'title': h['title'], 'pdf_page': int(h['pdf_page']),
                    'printed_page': None, 'level': max(1, min(3, int(h.get('level', 1)))),
                    'kind': 'heading', 'source': 'heading', 'verified': True})
    return out


def verify_toc_with_headings(mapped, headings):
    """L2/L1 매핑 항목을 L3 클린 헤딩과 교차검증(같은 면 + 같은 제목 키)."""
    idx = set()
    for h in headings or []:
        idx.add((int(h['pdf_page']), title_key(h.get('title'))))
    checked = 0
    matched = 0
    for e in mapped or []:
        key = title_key(e.get('title'))
        if not key:
            continue
        checked += 1
        if (int(e['pdf_page']), key) in idx:
            matched += 1
    return {'checked': checked, 'matched': matched,
            'ratio': round(matched / checked, 4) if checked else 0.0}


# ---------------------------------------------------------------------------
# 오케스트레이터
# ---------------------------------------------------------------------------
def _sort_entries(entries):
    return sorted(entries, key=lambda e: int(e.get('pdf_page', 0)))


def build_toc(page_texts=None, bbox_cache=None, pepper_dir=None, pdf_path=None,
              max_pages=None):
    """3층 목차 수집 오케스트레이터 (LLM 0회, CPU 결정론).

    우선순위: L1 내장 아웃라인 → L1 검증 링크 + L2 목차면·오프셋 역산 →
    L3 클린 헤딩 폴백.
    반환: {'source', 'toc_pages', 'offset', 'support', 'recall', 'entries',
           'stats', 'warnings'}
    """
    texts = {}
    if page_texts:
        texts = {int(k): str(v) for k, v in page_texts.items()}
    elif pepper_dir:
        texts = load_pepper_texts(pepper_dir)
    limit = int(max_pages) if max_pages else MAX_TOC_SCAN_PAGES
    result = {'source': 'none', 'toc_pages': [], 'offset': None,
              'support': 0.0, 'recall': 0.0, 'entries': [],
              'stats': {}, 'warnings': []}

    # L1 — 내장 아웃라인 / GOTO 링크
    l1 = {'outline': [], 'links': [], 'link_offset': None,
          'cut_links': [], 'error': None}
    if pdf_path:
        l1 = extract_builtin_toc_and_links(pdf_path)
        result['stats']['builtin'] = {
            'outline': len(l1.get('outline') or []),
            'links_kept': len(l1.get('links') or []),
            'links_cut': len(l1.get('cut_links') or []),
            'link_offset': l1.get('link_offset'),
        }
        if l1.get('error'):
            result['warnings'].append(l1['error'])
        if l1.get('outline'):
            entries = _sort_entries(l1['outline'])
            result['source'] = 'outline'
            result['entries'] = entries
            result['stats']['entries'] = len(entries)
            return result

    # L2 — 목차면 파싱 + 오프셋 역산
    toc_pages = detect_toc_pages(texts, max_pages=limit) if texts else []
    result['toc_pages'] = toc_pages
    l2_entries = []
    if toc_pages:
        parsed = []
        for p in toc_pages:
            parsed.extend(parse_toc_text(texts.get(p, '')))
        parsed = assign_levels(parsed)
        result['stats']['toc_entries'] = len(parsed)
        off = infer_page_offset(parsed, texts, exclude_pages=toc_pages)
        result['offset'] = off['offset']
        result['recall'] = off['recall']
        result['support'] = off['support']
        result['stats']['offset_votes'] = off['votes']
        if off['accepted']:
            l2_entries = map_toc_entries(parsed, off['offset'], texts)
        elif off['offset'] is not None:
            result['warnings'].append(
                f"오프셋 채택 보류: offset={off['offset']} "
                f"recall={off['recall']} support={off['support']}")

    # L1 검증 링크와 L2 항목 병합(중복 제거)
    merged = []
    seen = set()
    for e in list(l1.get('links') or []) + l2_entries:
        dk = (int(e['pdf_page']), title_key(e.get('title')))
        if dk in seen:
            continue
        seen.add(dk)
        merged.append(e)

    # L3 — 클린 헤딩 (교차검증 / 폴백)
    headings = []
    if pepper_dir:
        headings = extract_clean_headings(pepper_dir, bbox_cache=bbox_cache)
        result['stats']['headings'] = len(headings)

    if merged:
        merged = _sort_entries(merged)
        if l1.get('links') and l2_entries:
            result['source'] = 'toc+links'
        elif l1.get('links'):
            result['source'] = 'links'
        else:
            result['source'] = 'toc'
        if headings:
            result['stats']['heading_verify'] = verify_toc_with_headings(merged, headings)
        result['entries'] = merged
        result['stats']['entries'] = len(merged)
        return result
    if headings:
        fb = _sort_entries(headings_as_fallback(headings))
        result['source'] = 'headings'
        result['entries'] = fb
        result['stats']['entries'] = len(fb)
        return result
    return result


# ---------------------------------------------------------------------------
# 주입 — 원본 무변경, 별도 출력 파일
# ---------------------------------------------------------------------------
def normalize_outline(entries):
    """outline 항목 정규화 — 레벨 점프(1→3) 보정, 정렬 없음(입력 순서 유지)."""
    out = []
    prev = 0
    for e in entries or []:
        title = str(e.get('title') or '').strip()
        try:
            page = int(e.get('pdf_page'))
        except (TypeError, ValueError):
            continue
        if not title or page < 1:
            continue
        try:
            lvl = int(e.get('level', 1))
        except (TypeError, ValueError):
            lvl = 1
        lvl = max(1, min(6, lvl))
        if not out:
            lvl = 1
        elif lvl > prev + 1:
            lvl = prev + 1
        prev = lvl
        out.append({'level': lvl, 'title': title, 'pdf_page': page})
    return out


def inject_pdf_toc(input_pdf, entries, output_pdf=None):
    """PDF 에 outline(북마크) 주입. 원본은 절대 변경하지 않는다.

    output_pdf 생략 시 `<input>_toc.pdf`. output_pdf == input_pdf 이면 ValueError.
    반환: {'output', 'entries', 'backend'}
    """
    if not input_pdf or not os.path.isfile(input_pdf):
        raise FileNotFoundError(f'입력 PDF 없음: {input_pdf}')
    outline = normalize_outline(entries)
    if not outline:
        raise ValueError('주입할 목차 항목이 없습니다')
    if output_pdf is None:
        root, ext = os.path.splitext(input_pdf)
        output_pdf = root + '_toc' + (ext or '.pdf')
    if os.path.abspath(output_pdf) == os.path.abspath(input_pdf):
        raise ValueError('원본 무변경 원칙: output_pdf 는 input_pdf 와 달라야 합니다')
    out_dir = os.path.dirname(os.path.abspath(output_pdf))
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
    try:
        import fitz
    except Exception:  # noqa: BLE001 — pypdf 폴백
        fitz = None
    if fitz is not None:
        doc = fitz.open(input_pdf)
        try:
            n_pages = doc.page_count
            toc = [[e['level'], e['title'], min(e['pdf_page'], n_pages)]
                   for e in outline]
            doc.set_toc(toc)
            doc.save(output_pdf)
        finally:
            doc.close()
        return {'output': output_pdf, 'entries': len(outline), 'backend': 'fitz'}
    from pypdf import PdfWriter
    writer = PdfWriter(clone_from=input_pdf)
    parents = {}
    n_pages = len(writer.pages)
    for e in outline:
        lvl = e['level']
        parent = parents.get(lvl - 1) if lvl > 1 else None
        page_idx = max(0, min(int(e['pdf_page']) - 1, n_pages - 1))
        item = writer.add_outline_item(e['title'], page_idx, parent=parent)
        parents[lvl] = item
        for k in [k for k in parents if k > lvl]:
            del parents[k]
    with open(output_pdf, 'wb') as f:
        writer.write(f)
    return {'output': output_pdf, 'entries': len(outline), 'backend': 'pypdf'}


# ---------------------------------------------------------------------------
# 단독 실행(디버그/점검용) — `python auto_toc.py --book-dir <dir> [--json]`
# ---------------------------------------------------------------------------
def _main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(description='auto_toc 점검 (읽기 전용)')
    parser.add_argument('--book-dir', required=True,
                        help='_pepper_cache 와 _bbox_cache.json 이 있는 책 폴더')
    parser.add_argument('--json', action='store_true', help='결과 JSON 출력')
    args = parser.parse_args(argv)
    pepper_dir = os.path.join(args.book_dir, '_pepper_cache')
    bbox_path = os.path.join(args.book_dir, '_bbox_cache.json')
    bbox_cache = None
    if os.path.isfile(bbox_path):
        with open(bbox_path, encoding='utf-8') as f:
            bbox_cache = json.load(f)
    res = build_toc(pepper_dir=pepper_dir, bbox_cache=bbox_cache)
    summary = {k: res[k] for k in ('source', 'toc_pages', 'offset', 'support',
                                   'recall', 'stats', 'warnings')}
    summary['entries'] = len(res['entries'])
    summary['sample'] = res['entries'][:10]
    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=1))
    else:
        print(f"source={summary['source']} entries={summary['entries']} "
              f"toc_pages={summary['toc_pages']} offset={summary['offset']} "
              f"recall={summary['recall']} support={summary['support']}")
    return 0


if __name__ == '__main__':
    raise SystemExit(_main())
