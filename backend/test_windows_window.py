"""The Windows GUI must start without a responsive HTTP server."""
import importlib.util
import os
from pathlib import Path
import tempfile
import types
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('desktop_for_test', ROOT / 'desktop_window.py')
desktop = importlib.util.module_from_spec(spec)
spec.loader.exec_module(desktop)


class Event:
    def __init__(self):
        self.callbacks = []

    def __iadd__(self, callback):
        self.callbacks.append(callback)
        return self

    def fire(self):
        for callback in self.callbacks:
            callback()


class WindowTests(unittest.TestCase):
    def test_shows_window_before_any_probe_and_loads_ready_service(self):
        events = types.SimpleNamespace(shown=Event(), closed=Event())
        loaded = []
        window = types.SimpleNamespace(events=events, load_url=loaded.append)
        calls = []

        def create_window(title, url=None, html=None, **kwargs):
            self.assertIn('正在打开', html)
            calls.append('create')
            return window

        with tempfile.TemporaryDirectory() as folder:
            marker = str(Path(folder) / 'ready.txt')

            def start(callback, **kwargs):
                calls.append('start')
                events.shown.fire()
                self.assertTrue(Path(marker).exists())
                callback()

            def ping(url):
                self.assertEqual(calls, ['create', 'start'])
                return {'ok': True, 'app': 'media-transcriber'}

            fake = types.SimpleNamespace(create_window=create_window, start=start)
            with patch.dict('sys.modules', webview=fake), patch.object(desktop.sys, 'platform', 'win32'), patch.object(desktop, '_read_ping', side_effect=ping), patch.object(desktop, 'wait_until_up', side_effect=AssertionError('blocking pre-window wait')), patch.dict(os.environ, MT_WINDOW_READY_FILE=marker):
                self.assertEqual(desktop.main(), 0)
            self.assertEqual(len(loaded), 1)

    def test_closed_window_stops_polling(self):
        events = types.SimpleNamespace(shown=Event(), closed=Event())
        window = types.SimpleNamespace(events=events, load_url=lambda _: self.fail('closed window navigated'))

        def create_window(title, url=None, html=None, **kwargs):
            return window

        def start(callback, **kwargs):
            events.closed.fire()
            callback()

        fake = types.SimpleNamespace(create_window=create_window, start=start)
        with patch.dict('sys.modules', webview=fake), patch.object(desktop.sys, 'platform', 'win32'), patch.object(desktop, '_read_ping', side_effect=AssertionError('closed window probed')):
            self.assertEqual(desktop.main(), 0)


if __name__ == '__main__':
    unittest.main()
