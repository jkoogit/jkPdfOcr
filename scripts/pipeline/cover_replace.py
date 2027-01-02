# -*- coding: utf-8 -*-
r"""cover_replace.py — 표지·끝지 온라인 조회·교체 어댑터 (P03-03 · 이슈 #41 4번).

확정 결정(2027-01-02 이슈 #41 코멘트) 그대로:
  - 검색 소스: 알라딘 Open API 1순위(TTB 키는 환경변수 `ALADIN_TTB_KEY`,
    없으면 우아하게 skip) + 교보/Yes24 보조 인터페이스.
  - 적용 방식: `analysis` 모드 = 자동 적용 우선(`apply`) /
    `service` 모드 = 후보 목록 반환(`preview`, 사용자 선택).
  - 끝지(뒤표지): 교보 미리보기 우선 조회 인터페이스 → 고해상도 있으면 교체,
    없으면 원본 스캔 유지.
  - 비율 채우기: `cover` — 비율 유지 확대 후 중앙 크롭으로 캔버스 꽉 채움
    (왜곡 금지, `fit_cover_image`).
  - 공개 서비스(`pdfrend.com`) 경계: 표지 이미지 자동 다운로드는 개인 모드
    (JKWS 로컬) 범위다. 이 모듈은 후보 목록(payload)만 반환할 수 있어
    서비스에서는 `preview` 로만 쓴다.

옵션: `nightly_batch.py --cover-mode off|auto|preview` (기본 off).
순수 모듈 — 네트워크는 주입 가능(http_get/download)해 단위테스트에서 모킹한다.
"""
import io
import json
import os
import re
import urllib.parse
import urllib.request

# ---------------------------------------------------------------------------
# 모드 / 상수
# ---------------------------------------------------------------------------
COVER_MODES = ('off', 'auto', 'preview')
POLICIES = ('off', 'preview', 'apply')
FIT_MODES = ('cover', 'contain')
SIDES = ('front', 'back')

MIN_COVER_LONG_SIDE = 500        # 이 미만(긴 변 기준)은 저해상도 → 원본 유지
HTTP_TIMEOUT = 10
UA = 'Mozilla/5.0 (compatible; PdfOcrCoverLookup/1.0)'
ALADIN_SEARCH_URL = 'http://www.aladin.co.kr/ttb/api/ItemSearch.aspx'
ALADIN_VERSION = '20131101'


# ---------------------------------------------------------------------------
# 모드 계약 — analysis=자동 적용 우선 / service=후보 목록(preview)
# ---------------------------------------------------------------------------
def effective_policy(cover_mode, run_mode='service'):
    """요청 모드 + 실행 모드 → 실제 정책(off|preview|apply)."""
    if cover_mode not in COVER_MODES:
        raise ValueError(f'cover_mode 오류: {cover_mode!r} (허용: {COVER_MODES})')
    if run_mode not in ('service', 'analysis'):
        raise ValueError(f'run_mode 오류: {run_mode!r} (허용: service|analysis)')
    if cover_mode == 'off':
        return 'off'
    if cover_mode == 'preview':
        return 'preview'
    # cover_mode == 'auto'
    return 'apply' if run_mode == 'analysis' else 'preview'


# ---------------------------------------------------------------------------
# ISBN 추출 (앞뒤 몇 면 OCR 텍스트 → ISBN-13)
# ---------------------------------------------------------------------------
def _isbn13_valid(digits):
    if len(digits) != 13 or not digits.isdigit():
        return False
    if not digits.startswith(('978', '979')):
        return False
    s = sum((1 if i % 2 == 0 else 3) * int(d) for i, d in enumerate(digits[:12]))
    return (10 - s % 10) % 10 == int(digits[12])


def _isbn10_valid(text):
    s = str(text or '').upper()
    if len(s) != 10 or not s[:9].isdigit() or not (s[9].isdigit() or s[9] == 'X'):
        return False
    total = sum((10 - i) * (10 if s[i] == 'X' else int(s[i])) for i in range(10))
    return total % 11 == 0


def normalize_isbn(text):
    """ISBN-13 정규화(체크섬 검증). ISBN-10 은 검증 후 ISBN-13 으로 변환."""
    raw = re.sub(r'[^0-9Xx]', '', str(text or '')).upper()
    if len(raw) == 13 and _isbn13_valid(raw):
        return raw
    if len(raw) == 10 and _isbn10_valid(raw):
        core = '978' + raw[:9]
        s = sum((1 if i % 2 == 0 else 3) * int(d) for i, d in enumerate(core))
        return core + str((10 - s % 10) % 10)
    return None


_ISBN13_RE = re.compile(r'(?<!\d)(97[89](?:[-\s]?\d){10})(?!\d)')
_ISBN10_RE = re.compile(r'(?<!\d)(\d[-\s]?(?:\d[-\s]?){8}[\dXx])(?!\d)')


def find_isbn(texts):
    """OCR 텍스트(문자열 목록/딕셔너리)에서 첫 유효 ISBN-13 을 찾는다."""
    if isinstance(texts, dict):
        keys = sorted(texts, key=lambda k: int(k) if str(k).isdigit() else 0)
        iterable = [texts[k] for k in keys]
    else:
        iterable = list(texts or [])
    for text in iterable:
        t = str(text or '')
        for m in _ISBN13_RE.finditer(t):
            cand = normalize_isbn(m.group(1))
            if cand:
                return cand
        for m in _ISBN10_RE.finditer(t):
            cand = normalize_isbn(m.group(1))
            if cand:
                return cand
    return None


# ---------------------------------------------------------------------------
# 후보 / 해상도 판정
# ---------------------------------------------------------------------------
def is_high_res(candidate, min_long_side=MIN_COVER_LONG_SIDE):
    """긴 변이 min_long_side 이상이면 고해상도(교체 가능). 크기 모르면 False(원본 유지)."""
    w = candidate.get('width')
    h = candidate.get('height')
    if not w or not h:
        return False
    return max(int(w), int(h)) >= int(min_long_side)


def public_candidate(candidate):
    """보고서/후보 payload 용 — 이미지 바이트·내부 키 제거."""
    if not candidate:
        return None
    out = {}
    for k, v in candidate.items():
        if str(k).startswith('_') or k == 'image_bytes':
            continue
        out[k] = v
    return out


def pick_candidate(candidates, min_long_side=MIN_COVER_LONG_SIDE):
    """해상도 기준을 만족하는 첫 후보(없으면 None → 원본 유지)."""
    for c in candidates or []:
        if is_high_res(c, min_long_side):
            return c
    return None


# ---------------------------------------------------------------------------
# HTTP 헬퍼 (주입 가능)
# ---------------------------------------------------------------------------
def http_get_json(url, timeout=HTTP_TIMEOUT):
    req = urllib.request.Request(
        url, headers={'User-Agent': UA, 'Accept': 'application/json'})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode('utf-8', 'replace')
    return json.loads(raw)


def http_get_bytes(url, timeout=HTTP_TIMEOUT):
    req = urllib.request.Request(url, headers={'User-Agent': UA})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _probe_candidate(candidate, download=None,
                     min_long_side=MIN_COVER_LONG_SIDE):
    """후보 이미지 크기 측정(가능하면 이미지 바이트도 보관) + high_res 판정."""
    if not candidate.get('width') or not candidate.get('height'):
        url = candidate.get('cover_url')
        if url and download is not None:
            try:
                data = download(url)
                from PIL import Image
                with Image.open(io.BytesIO(data)) as im:
                    w, h = im.size
                candidate['width'] = int(w)
                candidate['height'] = int(h)
                candidate['image_bytes'] = data
            except Exception:  # noqa: BLE001 — 다운로드/판독 실패는 미상 유지
                pass
    candidate['high_res'] = is_high_res(candidate, min_long_side)
    return candidate


# ---------------------------------------------------------------------------
# 제공자 — 알라딘 Open API 1순위 + 교보/Yes24 보조 인터페이스
# ---------------------------------------------------------------------------
class CoverProvider:
    name = 'base'
    supports_front = True
    supports_back = False

    def __init__(self, http_get=None, download=None):
        self.http_get = http_get or http_get_json
        self.download = download or http_get_bytes

    def available(self):
        return True

    def skipped_reason(self):
        return None if self.available() else 'unavailable'

    def search_cover(self, query, query_type='isbn'):
        return []

    def lookup_back_cover(self, isbn13):
        return None


class AladinProvider(CoverProvider):
    """알라딘 Open API — 무료 TTB 키(환경변수 ALADIN_TTB_KEY).

    키가 없으면 어떤 네트워크 요청도 하지 않고 빈 결과를 반환한다(우아한 skip).
    앞표지 후보만 제공한다(알라딘 Open API 에 뒤표지 필드는 없다).
    """
    name = 'aladin'
    supports_front = True
    supports_back = False

    def __init__(self, ttb_key=None, http_get=None, download=None):
        super().__init__(http_get=http_get, download=download)
        if ttb_key is None:
            ttb_key = os.environ.get('ALADIN_TTB_KEY', '')
        self.ttb_key = str(ttb_key or '').strip()

    def available(self):
        return bool(self.ttb_key)

    def skipped_reason(self):
        return None if self.available() else 'no_api_key'

    def search_cover(self, query, query_type='isbn'):
        q = str(query or '').strip()
        if not self.available() or not q:
            return []
        if query_type == 'isbn':
            q = re.sub(r'[^0-9]', '', q)
            if not q:
                return []
            qt = 'ISBN13'
        else:
            qt = 'Keyword'
        url = (f'{ALADIN_SEARCH_URL}?ttbkey={urllib.parse.quote(self.ttb_key)}'
               f'&Query={urllib.parse.quote(q)}&QueryType={qt}'
               f'&MaxResults=10&start=1&SearchTarget=Book&output=js'
               f'&Version={ALADIN_VERSION}')
        try:
            data = self.http_get(url)
        except Exception:  # noqa: BLE001 — 조회 실패는 우아하게 빈 결과
            return []
        items = data.get('item') if isinstance(data, dict) else None
        if not isinstance(items, list):
            return []
        out = []
        for it in items:
            if not isinstance(it, dict):
                continue
            isbn = normalize_isbn(it.get('isbn13') or it.get('isbn') or '')
            if not isbn:
                continue
            cover = str(it.get('cover') or '').strip()
            out.append({
                'provider': 'aladin', 'side': 'front',
                'title': str(it.get('title') or '').strip(),
                'author': str(it.get('author') or '').strip(),
                'publisher': str(it.get('publisher') or '').strip(),
                'isbn13': isbn, 'cover_url': cover,
                'width': None, 'height': None, 'high_res': False,
                'source': 'aladin-open-api'})
        return out


class SecondaryProvider(CoverProvider):
    """교보·Yes24 보조 조회 인터페이스(스텁).

    실제 HTML 조회는 서비스 약관 확인 후 구현한다. 여기서는 계약만 고정한다 —
    `search_fn(query, query_type)` / `back_fn(isbn13)` 을 주입하면 동작하고,
    주입이 없으면 `available() == False`(인터페이스 스텁)로 우아하게 skip.
    """

    def __init__(self, name, search_fn=None, back_fn=None, **kw):
        super().__init__(**kw)
        self.name = name
        self._search_fn = search_fn
        self._back_fn = back_fn
        self.supports_front = search_fn is not None
        self.supports_back = back_fn is not None

    def available(self):
        return self._search_fn is not None or self._back_fn is not None

    def skipped_reason(self):
        return None if self.available() else 'interface_stub'

    def search_cover(self, query, query_type='isbn'):
        if not self._search_fn:
            return []
        try:
            return list(self._search_fn(query, query_type) or [])
        except Exception:  # noqa: BLE001
            return []

    def lookup_back_cover(self, isbn13):
        if not self._back_fn:
            return None
        try:
            return self._back_fn(isbn13)
        except Exception:  # noqa: BLE001
            return None


class KyoboProvider(SecondaryProvider):
    """교보 보조 — 끝지(뒤표지) 미리보기 우선 조회 인터페이스."""
    name = 'kyobo'

    def __init__(self, search_fn=None, back_fn=None, **kw):
        super().__init__('kyobo', search_fn=search_fn, back_fn=back_fn, **kw)


class Yes24Provider(SecondaryProvider):
    """Yes24 보조 인터페이스."""
    name = 'yes24'

    def __init__(self, search_fn=None, back_fn=None, **kw):
        super().__init__('yes24', search_fn=search_fn, back_fn=back_fn, **kw)


def default_providers():
    """기본 제공자 — 알라딘 1순위 + 교보/Yes24 보조(스텁, 주입 시 동작)."""
    return [AladinProvider(), KyoboProvider(), Yes24Provider()]


# ---------------------------------------------------------------------------
# 고수준 계약 — resolve_cover
# ---------------------------------------------------------------------------
def resolve_cover(cover_mode, run_mode='service', isbn=None, title=None,
                  providers=None, min_long_side=MIN_COVER_LONG_SIDE):
    """표지·끝지 후보 조회 + 정책(preview/apply) 결정.

    반환 dict 의 `front`/`back`:
      candidates — 후보 목록(공개 payload, 이미지 바이트 제외, high_res 포함)
      selected   — apply 정책에서 고해상도로 선택된 후보(아니면 None)
      applied    — apply 정책에서 교체 대상으로 선택됐는지(실제 이미지 교체는 호출자)
      reason     — preview_only / selected_high_res / low_res / not_found
    내부적으로 선택된 원본 후보는 `_raw` 에 보관(보고서에는 공개 필드만 사용).
    """
    policy = effective_policy(cover_mode, run_mode)
    result = {
        'mode': cover_mode, 'run_mode': run_mode, 'policy': policy,
        'query': {'isbn': isbn, 'title': title},
        'front': {'candidates': [], 'selected': None, 'applied': False,
                  'reason': None, 'recommendation': None},
        'back': {'candidates': [], 'selected': None, 'applied': False,
                 'reason': None, 'recommendation': None},
        'providers': [], 'skipped_reason': None}
    if policy == 'off':
        result['skipped_reason'] = 'off'
        return result
    if not isbn and not title:
        result['skipped_reason'] = 'no_query'
        return result
    provs = list(providers) if providers is not None else default_providers()
    result['providers'] = [{
        'name': getattr(p, 'name', type(p).__name__),
        'available': bool(getattr(p, 'available', lambda: True)()),
        'skipped_reason': getattr(p, 'skipped_reason', lambda: None)(),
    } for p in provs]
    if not any(pi['available'] for pi in result['providers']):
        result['skipped_reason'] = 'no_provider_available'
        return result

    def _provider_download(p):
        return getattr(p, 'download', None)

    # 앞표지: 알라딘 1순위 → 교보/Yes24 보조
    ordered_front = sorted(
        provs, key=lambda p: 0 if getattr(p, 'name', '') == 'aladin' else 1)
    front_raw = []
    for p in ordered_front:
        if not getattr(p, 'available', lambda: True)():
            continue
        if not getattr(p, 'supports_front', True):
            continue
        queries = []
        if isbn:
            queries.append((isbn, 'isbn'))
        if title:
            queries.append((title, 'keyword'))
        got = []
        for q, qt in queries:
            try:
                got = p.search_cover(q, qt) or []
            except Exception:  # noqa: BLE001
                got = []
            if got:
                break
        if not got:
            continue
        for c in got:
            if not isinstance(c, dict):
                continue
            c = dict(c)
            c.setdefault('provider', getattr(p, 'name', 'base'))
            c.setdefault('side', 'front')
            if isbn and c.get('isbn13') and c.get('isbn13') != isbn:
                continue
            _probe_candidate(c, _provider_download(p), min_long_side)
            front_raw.append(c)
        if front_raw:
            break   # 1순위 제공자에서 찾으면 보조는 생략

    # 끝지(뒤표지): 교보 미리보기 우선 → 예스24 → 알라딘(없음)
    back_raw = []
    if isbn:
        for name in ('kyobo', 'yes24', 'aladin'):
            for p in provs:
                if getattr(p, 'name', '') != name:
                    continue
                if not getattr(p, 'available', lambda: True)():
                    continue
                try:
                    c = p.lookup_back_cover(isbn)
                except Exception:  # noqa: BLE001
                    c = None
                if not c:
                    continue
                c = dict(c)
                c.setdefault('provider', name)
                c['side'] = 'back'
                c.setdefault('isbn13', isbn)
                _probe_candidate(c, _provider_download(p), min_long_side)
                back_raw.append(c)
                break
            if back_raw:
                break

    def _decide(side, raw_list):
        block = result[side]
        block['candidates'] = [public_candidate(c) for c in raw_list]
        picked = pick_candidate(raw_list, min_long_side)
        if policy == 'preview':
            block['reason'] = 'preview_only'
            block['recommendation'] = (
                'replace' if picked else
                ('keep_original' if raw_list else 'no_candidate'))
            return
        # apply — 고해상도 있으면 교체, 없으면 원본 유지
        if picked:
            block['selected'] = public_candidate(picked)
            block['_raw'] = picked
            block['applied'] = True
            block['reason'] = 'selected_high_res'
            block['recommendation'] = 'replace'
        else:
            block['reason'] = 'low_res' if raw_list else 'not_found'
            block['applied'] = False
            block['recommendation'] = 'keep_original'

    _decide('front', front_raw)
    _decide('back', back_raw)
    return result


def summarize_cover_result(res):
    """JSON 보고용 — 내부 `_raw`/이미지 바이트 제거."""
    keys = ('mode', 'run_mode', 'policy', 'query', 'providers', 'skipped_reason')
    summary = {k: res.get(k) for k in keys}
    for side in SIDES:
        block = dict(res.get(side) or {})
        block.pop('_raw', None)
        if block.get('selected'):
            block['selected'] = public_candidate(block['selected'])
        summary[side] = block
    return summary


# ---------------------------------------------------------------------------
# 순수 이미지 헬퍼 — cover 비율 채우기(중앙 크롭, 왜곡 금지)
# ---------------------------------------------------------------------------
def fit_cover_image(source, canvas_size, fit='cover', background=(255, 255, 255)):
    """이미지를 캔버스(W,H)에 맞춘다.

    fit='cover'   : 비율 유지 확대/축소 후 중앙 크롭 — 캔버스 꽉 채움, 왜곡 0.
    fit='contain' : 비율 유지, 남는 영역은 background 로 채움(중앙 배치).
    source: PIL.Image | 경로 | bytes.
    """
    from PIL import Image
    if fit not in FIT_MODES:
        raise ValueError(f'fit 오류: {fit!r} (허용: {FIT_MODES})')
    if isinstance(source, Image.Image):
        img = source
    elif isinstance(source, (bytes, bytearray)):
        img = Image.open(io.BytesIO(source))
    else:
        img = Image.open(source)
    img = img.convert('RGB')
    cw, ch = int(canvas_size[0]), int(canvas_size[1])
    if cw <= 0 or ch <= 0:
        raise ValueError(f'canvas_size 오류: {canvas_size!r}')
    sw, sh = img.size
    if sw <= 0 or sh <= 0:
        raise ValueError('source 이미지 크기 오류')
    if fit == 'cover':
        scale = max(cw / sw, ch / sh)
        nw = max(cw, int(round(sw * scale)))
        nh = max(ch, int(round(sh * scale)))
        resized = img.resize((nw, nh), Image.LANCZOS)
        left = (nw - cw) // 2
        top = (nh - ch) // 2
        return resized.crop((left, top, left + cw, top + ch))
    scale = min(cw / sw, ch / sh)
    nw = max(1, int(round(sw * scale)))
    nh = max(1, int(round(sh * scale)))
    resized = img.resize((nw, nh), Image.LANCZOS)
    canvas = Image.new('RGB', (cw, ch), background)
    canvas.paste(resized, ((cw - nw) // 2, (ch - nh) // 2))
    return canvas


def apply_cover_replacement(page_img_path, cover_source, fit='cover'):
    """임시 추출된 면 이미지 파일을 표지 이미지로 교체(원본 캔버스 크기 유지).

    반드시 `_pages` 임시 폴더의 이미지에만 사용한다(원본 zip 무변경).
    """
    from PIL import Image
    with Image.open(page_img_path) as im:
        cw, ch = im.size
    fitted = fit_cover_image(cover_source, (cw, ch), fit=fit)
    ext = os.path.splitext(page_img_path)[1].lower()
    if ext in ('.jpg', '.jpeg'):
        fitted.save(page_img_path, quality=92)
    else:
        fitted.save(page_img_path)
    return {'page_img': os.path.basename(page_img_path), 'canvas': [cw, ch],
            'fit': fit}


# ---------------------------------------------------------------------------
# 파이프라인 스테이지 — nightly_batch 에서 호출
# ---------------------------------------------------------------------------
def run_cover_stage(page_imgs, page_texts, title, cover_mode, run_mode,
                    providers=None, min_long_side=MIN_COVER_LONG_SIDE):
    """재조립/배치의 표지·끝지 단계.

    - `page_imgs`: [(pg, img_path)] (임시 추출 이미지)
    - `page_texts`: {pg: pepper_text} — 앞 5면 + 뒤 3면에서 ISBN 을 찾는다
    - cover_mode off → 즉시 스킵
    - analysis + auto → 고해상도 후보를 임시 면 이미지에 실제 교체(cover 크롭)
    - service + auto 또는 preview → 후보 목록만 반환(원본 유지)
    반환: 보고용 요약 dict (JSON 직렬화 가능).
    """
    if cover_mode == 'off':
        return {'mode': 'off', 'policy': 'off', 'applied': False}
    policy = effective_policy(cover_mode, run_mode)
    if not page_imgs:
        return {'mode': cover_mode, 'run_mode': run_mode, 'policy': policy,
                'applied': False, 'skipped_reason': 'no_pages'}
    texts = {int(k): v for k, v in (page_texts or {}).items()}
    keys = sorted(texts)
    head = {k: texts[k] for k in keys[:5]}
    tail = {k: texts[k] for k in keys[-3:]} if keys else {}
    isbn = find_isbn(head) or find_isbn(tail)
    res = resolve_cover(cover_mode, run_mode, isbn=isbn, title=title,
                        providers=providers, min_long_side=min_long_side)
    summary = summarize_cover_result(res)
    summary['applied'] = False
    summary['applied_items'] = []
    if policy != 'apply':
        return summary
    for side, idx in (('front', 0), ('back', -1)):
        block = res.get(side) or {}
        raw = block.get('_raw')
        if not raw or not block.get('applied'):
            continue
        src = raw.get('image_bytes') or raw.get('image_path')
        if not src:
            block['applied'] = False
            block['reason'] = 'no_image_data'
            summary[side]['applied'] = False
            summary[side]['reason'] = 'no_image_data'
            continue
        pg, img_path = page_imgs[idx]
        try:
            info = apply_cover_replacement(img_path, src, fit='cover')
        except Exception as e:  # noqa: BLE001 — 교체 실패는 원본 유지로 격리
            summary[side]['applied'] = False
            summary[side]['reason'] = f'apply_failed: {e}'
            continue
        info['side'] = side
        info['page'] = int(pg)
        summary[side]['apply_info'] = info
        summary['applied_items'].append(info)
        summary['applied'] = True
    return summary
