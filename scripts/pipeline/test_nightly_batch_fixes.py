# -*- coding: utf-8 -*-
"""3대 버그 수정 검증 (P01-02-15) — #35 #36 #38.

#35: restart_lomo() Popen 인자 — start.bat 경로 양끝 큰따옴표 없음
#36: build_pdf() BBox 캐시 이상 면 — 이미지 전용 폴백 + 50% 초과 시 RuntimeError
#38: stop_lomo() kill_order — 배치 자기 PID(os.getpid()) 절대 제외
"""
import sys, os, re, io, time, contextlib, datetime, tempfile, unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import nightly_batch as nb  # noqa: E402


def _make_img(path, gray):
    """단색 이미지 생성 (gray=255 순백 / 그 외 비순백)."""
    from PIL import Image
    Image.new('L', (120, 160), gray).save(path)


def _valid_cache_entry(text='hello world'):
    return {'seconds': 1.0,
            'lines': [{'text': text, 'x': 10.0, 'y': 20.0,
                       'width': 80.0, 'height': 12.0}],
            'width': 595.3, 'height': 842.0, 'error': None}


class Test35RestartLomoNoQuotes(unittest.TestCase):
    """#35: restart_lomo() Popen 인자에 양끝 큰따옴표 없음."""

    def test_popen_args_have_no_wrapping_quotes(self):
        with tempfile.TemporaryDirectory() as td:
            bat = os.path.join(td, 'start.bat')
            with open(bat, 'w', encoding='utf-8') as f:
                f.write('@echo off\r\n')
            with mock.patch.object(nb, 'LOMO_START_BAT', bat), \
                    mock.patch.object(nb, 'lomo_healthy',
                                      side_effect=[False, True]), \
                    mock.patch.object(nb.subprocess, 'Popen') as popen:
                result = nb.restart_lomo()
            self.assertTrue(result)
            args = popen.call_args[0][0]
            self.assertEqual(args[0], 'cmd.exe')
            self.assertEqual(args[1], '/c')
            self.assertEqual(args[2], bat)
            # 양끝 큰따옴표 래핑 금지 (구 결함: f'"{LOMO_START_BAT}"')
            for a in args:
                self.assertNotIn('"', a)
            self.assertNotEqual(args[2], f'"{bat}"')

    def test_source_has_no_quoted_bat_fstring(self):
        """소스 회귀 가드: f'"{LOMO_START_BAT}"' 패턴 재도입 금지."""
        src_path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                'nightly_batch.py')
        with open(src_path, encoding='utf-8') as f:
            src = f.read()
        self.assertNotIn('f\'"{LOMO_START_BAT}"\'', src)


class Test36BuildPdfFallback(unittest.TestCase):
    """#36: BBox 캐시 이상 면 이미지 전용 폴백 + 50% 초과 RuntimeError."""

    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.addCleanup(self.td.cleanup)
        self.img_dir = os.path.join(self.td.name, 'imgs')
        os.makedirs(self.img_dir)
        self.pepper_dir = os.path.join(self.td.name, 'pepper')
        os.makedirs(self.pepper_dir)

    def _img(self, name, gray):
        p = os.path.join(self.img_dir, name)
        _make_img(p, gray)
        return p

    def test_fallback_pages_image_only_and_stats(self):
        # 6면: 정상2 + 폴백3(누락/오류/0줄) + 순백1 → 폴백 50%(초과 아님) → 성공
        page_imgs = [
            (1, self._img('p1.jpg', 128)),   # 정상 캐시
            (2, self._img('p2.jpg', 128)),   # 캐시 누락 → 폴백
            (3, self._img('p3.jpg', 128)),   # 캐시 오류 → 폴백
            (4, self._img('p4.jpg', 128)),   # 캐시 0줄 → 폴백
            (5, self._img('p5.jpg', 255)),   # 순백
            (6, self._img('p6.jpg', 128)),   # 정상 캐시
        ]
        cache = {
            '1': _valid_cache_entry('alpha page'),
            '3': {'seconds': 0, 'lines': [], 'width': 0, 'height': 0,
                  'error': 'ocr failed'},
            '4': {'seconds': 0, 'lines': [], 'width': 0, 'height': 0,
                  'error': None},
            '6': _valid_cache_entry('beta page'),
        }
        out = os.path.join(self.td.name, 'out.pdf')
        stats = nb.build_pdf(page_imgs, out, cache, self.pepper_dir,
                             'DOC-TEST', 'test-v1')
        self.assertTrue(os.path.isfile(out))
        self.assertEqual(stats['no_bbox_fallback'], 3)
        self.assertEqual(stats['white'], 1)
        # PDF 면 수 = 전체 면 수 (폴백 면도 이미지 페이지로 포함)
        from pypdf import PdfReader
        reader = PdfReader(out)
        self.assertEqual(len(reader.pages), 6)
        # 폴백 면: 텍스트 레이어 비음 / 정상 면: 텍스트 존재
        self.assertEqual((reader.pages[1].extract_text() or '').strip(), '')
        self.assertEqual((reader.pages[2].extract_text() or '').strip(), '')
        self.assertEqual((reader.pages[3].extract_text() or '').strip(), '')
        self.assertIn('alpha', reader.pages[0].extract_text() or '')
        self.assertIn('beta', reader.pages[5].extract_text() or '')

    def test_over_50_percent_fallback_raises(self):
        # 3면 중 2면 폴백 (66.7% > 50%, 전체 2면 이상) → RuntimeError
        page_imgs = [
            (1, self._img('p1.jpg', 128)),
            (2, self._img('p2.jpg', 128)),
            (3, self._img('p3.jpg', 128)),
        ]
        cache = {'1': _valid_cache_entry('alpha')}
        out = os.path.join(self.td.name, 'out2.pdf')
        with self.assertRaises(RuntimeError) as ctx:
            nb.build_pdf(page_imgs, out, cache, self.pepper_dir,
                         'DOC-TEST', 'test-v1')
        self.assertIn('50%', str(ctx.exception))
        # 사전 스캔에서 중단 — 산출 PDF 없음
        self.assertFalse(os.path.isfile(out))

    def test_single_page_fallback_ok(self):
        # 전체 1면 폴백 (전체 2면 미만 → 50% 규칙 미적용) → 성공
        page_imgs = [(1, self._img('p1.jpg', 128))]
        out = os.path.join(self.td.name, 'out3.pdf')
        stats = nb.build_pdf(page_imgs, out, {}, self.pepper_dir,
                             'DOC-TEST', 'test-v1')
        self.assertTrue(os.path.isfile(out))
        self.assertEqual(stats['no_bbox_fallback'], 1)


class _FakeProc:
    """psutil.Process 대체 (테스트용 프로세스 더미)."""

    def __init__(self, pid, name, parent=None, children=None):
        self.pid = pid
        self._name = name
        self._parent = parent
        self._children = children or []

    def name(self):
        return self._name

    def parent(self):
        return self._parent

    def children(self, recursive=False):
        return list(self._children)

    def add_child(self, child):
        self._children.append(child)


class Test38StopLomoSelfProtect(unittest.TestCase):
    """#38: kill_order에 배치 자기 PID(os.getpid()) 절대 미포함."""

    def _run_stop_lomo(self, procs_by_pid, listen_pids):
        """stop_lomo()를 모의 프로세스 트리에서 실행하고 kill_order 반환."""
        killed = []

        fake_psutil = mock.MagicMock()
        fake_psutil.Error = type('FakePsutilError', (Exception,), {})
        fake_psutil.CONN_LISTEN = 1

        def _proc(pid):
            if pid not in procs_by_pid:
                raise fake_psutil.Error('no such process')
            return procs_by_pid[pid]

        fake_psutil.Process.side_effect = _proc
        fake_psutil.net_connections.return_value = [
            mock.MagicMock(laddr=mock.MagicMock(port=nb.LOMO_PORT),
                           status=fake_psutil.CONN_LISTEN, pid=p)
            for p in listen_pids
        ]
        fake_psutil.wait_procs.side_effect = lambda procs, timeout=0: (
            list(procs), [])

        def _record_kill(pids):
            killed.extend(pids)

        # 1차 호출: 리스너 존재 / 2차 호출(종료 후): 포트 닫힘 → 60초 대기 회피
        listen_seq = [set(listen_pids), set()]
        with mock.patch.dict(sys.modules, {'psutil': fake_psutil}), \
                mock.patch.object(nb, '_lomo_listen_pids',
                                  side_effect=listen_seq), \
                mock.patch.object(nb, '_kill_pids', side_effect=_record_kill), \
                mock.patch.object(nb, '_wait_gpu_free', return_value=True):
            nb.stop_lomo()
        return killed

    def test_self_pid_never_in_kill_order(self):
        # 조상 체인: 리스너(900) ← 800(cmd) ← 700(python)
        #            ← ME(배치 자기 자신, python) ← 400(explorer: 워킹 정지)
        me = os.getpid()
        p400 = _FakeProc(400, 'explorer.exe')
        pme = _FakeProc(me, 'python.exe', parent=p400)
        p700 = _FakeProc(700, 'python.exe', parent=pme)
        p800 = _FakeProc(800, 'cmd.exe', parent=p700)
        p900 = _FakeProc(900, 'basalt.exe', parent=p800)
        p900.add_child(_FakeProc(950, 'basalt.exe', parent=p900))
        procs = {900: p900, 800: p800, 700: p700, me: pme, 400: p400}
        killed = self._run_stop_lomo(procs, [900])
        # 조상 추적은 ME(자기 자신)에서 정지 — ME·400 미포함 기대
        self.assertNotIn(me, killed)
        self.assertNotIn(400, killed)
        # 리스너·자식·추적 조상은 종료 대상
        self.assertIn(900, killed)
        self.assertIn(950, killed)
        self.assertIn(800, killed)
        self.assertIn(700, killed)

    def test_self_pid_filtered_even_if_tracked(self):
        # 자기 PID가 자식 트리에 포함된 경우에도 kill_order 필터로 제외
        p350 = _FakeProc(350, 'basalt.exe')
        p100 = _FakeProc(100, 'python.exe')  # "자기 자신" 더미 (자식으로 오추적)
        p300 = _FakeProc(300, 'basalt.exe', children=[p100, p350])
        procs = {300: p300}
        with mock.patch.object(nb, 'os', mock.MagicMock(
                getpid=mock.MagicMock(return_value=100),
                path=nb.os.path)):
            killed = self._run_stop_lomo(procs, [300])
        self.assertNotIn(100, killed)
        self.assertIn(300, killed)
        self.assertIn(350, killed)


class Test60LogAbsoluteTime(unittest.TestCase):
    """#60: log() 출력에 절대 시각(YYYY-MM-DD HH:MM:SS.sss) + 경과 초 병기."""

    _LOG_RE = re.compile(
        r'^\[\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d{3} \| *\d+\.\ds\] (.*)\n$')

    def test_format_absolute_time_and_elapsed(self):
        before = datetime.datetime.now() - datetime.timedelta(seconds=2)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            nb.log('면 602: 28줄 mapped=28 fallback=0 ratio=0.968')
        out = buf.getvalue()
        m = self._LOG_RE.match(out)
        self.assertIsNotNone(m, out)
        self.assertEqual(m.group(1), '면 602: 28줄 mapped=28 fallback=0 ratio=0.968')
        stamp = out[1:24]  # 'YYYY-MM-DD HH:MM:SS.sss'
        got = datetime.datetime.strptime(stamp, '%Y-%m-%d %H:%M:%S.%f')
        after = datetime.datetime.now() + datetime.timedelta(seconds=2)
        self.assertGreaterEqual(got, before.replace(microsecond=0))
        self.assertLessEqual(got, after)

    def test_elapsed_field_keeps_7_1f_and_flush(self):
        orig = nb.T0
        try:
            nb.T0 = time.time() - 12.345
            with mock.patch('builtins.print') as mp:
                nb.log('hello')
            args, kwargs = mp.call_args
            self.assertEqual(len(args), 1)
            self.assertTrue(kwargs.get('flush'))
            line = args[0]
            self.assertIsNotNone(self._LOG_RE.match(line + '\n'), line)
            self.assertRegex(line, r'\| +12\.\ds\] hello$')
        finally:
            nb.T0 = orig


if __name__ == '__main__':
    unittest.main(verbosity=2)
