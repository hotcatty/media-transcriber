"""Xiaohongshu parse misses stay off the login wall.

These tests stub HTTP. They do not call Xiaohongshu.
"""
from __future__ import annotations

import unittest

import video_processor
from text_utils import (
    LOGIN_PARSE_HINT,
    TEMPORARY_PARSE_HINT,
    friendly_error,
    is_login_required,
)
from video_processor import VideoProcessor


NOTE_URL = "https://www.xiaohongshu.com/explore/000000000000000000000000"


class _Resp:
    def __init__(self, body: str, url: str):
        self._body = body.encode("utf-8")
        self._url = url

    def read(self):
        return self._body

    def geturl(self):
        return self._url

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class XiaohongshuParseTests(unittest.TestCase):
    def setUp(self):
        self._urlopen = video_processor.urllib.request.urlopen
        video_processor.urllib.request.urlopen = self._forbid

    def tearDown(self):
        video_processor.urllib.request.urlopen = self._urlopen

    def _forbid(self, *args, **kwargs):
        raise AssertionError("this test must not call the network")

    def _fetch(self, opener):
        video_processor.urllib.request.urlopen = opener
        vp = VideoProcessor()
        vp.runtime_cookiefile = "/tmp/mt-xhs-parse-no-such-cookie"
        return vp._xiaohongshu_fetch_note(NOTE_URL)

    def test_missing_note_is_not_a_login_wall(self):
        html = (
            "<title>小红书 - 你访问的页面不见了</title>"
            "<script>window.__INITIAL_STATE__={note:{noteDetailMap:{}}}</script>"
        )
        final = NOTE_URL + "?error_code=300031"

        def opener(*_a, **_k):
            return _Resp(html, final)

        with self.assertRaises(Exception) as caught:
            self._fetch(opener)
        self.assertEqual(str(caught.exception), TEMPORARY_PARSE_HINT)
        self.assertNotEqual(str(caught.exception), LOGIN_PARSE_HINT)
        self.assertFalse(is_login_required("error_code=300031"))
        self.assertFalse(is_login_required("this page isn't available"))
        self.assertEqual(friendly_error("error_code=300031"), TEMPORARY_PARSE_HINT)

    def test_login_redirect_still_asks_for_login(self):
        def opener(*_a, **_k):
            return _Resp("<html>login</html>", "https://www.xiaohongshu.com/login")

        with self.assertRaises(Exception) as caught:
            self._fetch(opener)
        self.assertEqual(str(caught.exception), LOGIN_PARSE_HINT)

    def test_fetch_failure_is_temporary(self):
        def opener(*_a, **_k):
            raise TimeoutError("timed out")

        with self.assertRaises(Exception) as caught:
            self._fetch(opener)
        self.assertEqual(str(caught.exception), TEMPORARY_PARSE_HINT)

    def test_douyin_cookie_prompt_is_still_login(self):
        self.assertTrue(is_login_required(
            "Fresh cookies (not necessarily logged in) are needed"
        ))


if __name__ == "__main__":
    unittest.main()
