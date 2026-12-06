"""Server酱（Turbo / Server酱³ / Server酱 Max）路由与安全回归测试。"""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock
from urllib.parse import parse_qs

import requests

from modules.notifications.adapters import (
    CHANNEL_SERVERCHAN,
    NotificationSendError,
    ServerChanNotifier,
    build_serverchan_send_url,
)
from modules.notifications.models import NotificationMessage
from modules.notifications.service import NotificationService


MAX_KEY = "scx-12345-AbCdEfGhIjKlMnOpQrStUvWx"
SC3_KEY = "sctp12345tAbCdEf"
TURBO_KEY = "SCT12345TAbCdEf"


def _sample_message() -> NotificationMessage:
    return NotificationMessage(
        title="Y2A-Auto 测试标题",
        summary="测试摘要",
        markdown="**正文内容**\n\n- 项目 1",
    )


def _ok_response(payload: dict | None = None) -> mock.Mock:
    resp = mock.Mock()
    resp.raise_for_status.return_value = None
    resp.json.return_value = payload if payload is not None else {
        "code": 0,
        "message": "success",
        "data": {},
    }
    return resp


class ServerChanUrlRoutingTests(unittest.TestCase):
    def test_max_sendkey_routes_to_max_endpoint_preserving_case(self):
        url = build_serverchan_send_url(MAX_KEY)
        self.assertEqual(
            url,
            f"https://12345.max.ft07.com/{MAX_KEY}.send",
        )

    def test_max_sendkey_trims_surrounding_whitespace(self):
        url = build_serverchan_send_url(f"  {MAX_KEY}\n\t ")
        self.assertEqual(
            url,
            f"https://12345.max.ft07.com/{MAX_KEY}.send",
        )

    def test_max_sendkey_supports_20_digit_uid_and_rejects_21_digit_uid(self):
        uid_20 = "12345678901234567890"
        key_20 = f"scx-{uid_20}-AbCdEf"
        self.assertEqual(
            build_serverchan_send_url(key_20),
            f"https://{uid_20}.max.ft07.com/{key_20}.send",
        )

        key_21 = "scx-123456789012345678901-AbCdEf"
        with self.assertRaises(NotificationSendError) as ctx:
            build_serverchan_send_url(key_21)
        self.assertNotIn(key_21, str(ctx.exception))

    def test_sc3_sendkey_routes_to_push_ft07_endpoint(self):
        url = build_serverchan_send_url(f" {SC3_KEY} ")
        self.assertEqual(
            url,
            f"https://12345.push.ft07.com/send/{SC3_KEY}.send",
        )

    def test_turbo_sendkey_routes_to_sctapi_endpoint(self):
        url = build_serverchan_send_url(f" {TURBO_KEY} ")
        self.assertEqual(
            url,
            f"https://sctapi.ftqq.com/{TURBO_KEY}.send",
        )

    def test_invalid_max_sendkeys_raise_without_fallback_or_key_leak(self):
        invalid_keys = (
            "scx-",
            "scx-0-abc",
            "scx-abc-def",
            "scx-1-",
            "scx-1",
            "scx-0123-AbC",
            "scx--AbC",
        )
        for bad_key in invalid_keys:
            with self.subTest(bad_key=bad_key):
                with self.assertRaises(NotificationSendError) as ctx:
                    build_serverchan_send_url(bad_key)
                err_msg = str(ctx.exception)
                self.assertNotIn(bad_key, err_msg)
                self.assertNotIn("sctapi.ftqq.com", err_msg)

    def test_invalid_sc3_sendkeys_raise_without_fallback_or_key_leak(self):
        invalid_keys = (
            "sctp",
            "sctpabc",
            "sctp12345",
            "sctptAbCdEf",
            "sctp-123tAbc",
        )
        for bad_key in invalid_keys:
            with self.subTest(bad_key=bad_key):
                with self.assertRaises(NotificationSendError) as ctx:
                    build_serverchan_send_url(bad_key)
                err_msg = str(ctx.exception)
                self.assertNotIn(bad_key, err_msg)
                self.assertNotIn("sctapi.ftqq.com", err_msg)

    def test_empty_sendkey_raises_error(self):
        for empty_key in ("", "   ", None):
            with self.subTest(empty_key=empty_key):
                with self.assertRaises(NotificationSendError):
                    build_serverchan_send_url(empty_key)


class ServerChanNotifierSendTests(unittest.TestCase):
    def setUp(self):
        self.notifier = ServerChanNotifier()
        self.message = _sample_message()

    @mock.patch("modules.notifications.adapters.requests.post")
    def test_send_routes_max_sc3_and_turbo_payloads(self, mock_post):
        cases = (
            (MAX_KEY, f"https://12345.max.ft07.com/{MAX_KEY}.send"),
            (SC3_KEY, f"https://12345.push.ft07.com/send/{SC3_KEY}.send"),
            (TURBO_KEY, f"https://sctapi.ftqq.com/{TURBO_KEY}.send"),
        )
        for sendkey, expected_url in cases:
            with self.subTest(sendkey=sendkey):
                mock_post.reset_mock()
                mock_post.return_value = _ok_response()

                self.notifier.send(
                    self.message,
                    {"NOTIFY_SERVERCHAN_SENDKEY": f"  {sendkey}  "},
                )

                mock_post.assert_called_once_with(
                    expected_url,
                    data={
                        "title": self.message.title,
                        "desp": self.message.markdown,
                    },
                    timeout=10,
                )

    @mock.patch("modules.notifications.adapters.requests.post")
    def test_send_invalid_max_keys_never_call_http_or_leak_key(self, mock_post):
        for bad_key in ("scx-0-abc", "scx-abc-def", "scx-1-", "scx-1"):
            with self.subTest(bad_key=bad_key):
                mock_post.reset_mock()
                with self.assertRaises(NotificationSendError) as ctx:
                    self.notifier.send(
                        self.message,
                        {"NOTIFY_SERVERCHAN_SENDKEY": bad_key},
                    )
                mock_post.assert_not_called()
                self.assertNotIn(bad_key, str(ctx.exception))

    @mock.patch("modules.notifications.adapters.requests.post")
    def test_http_error_does_not_leak_sendkey_or_url(self, mock_post):
        leaked_url = f"https://12345.max.ft07.com/{MAX_KEY}.send"
        resp = mock.Mock()
        resp.status_code = 403
        http_err = requests.HTTPError(f"403 Client Error: Forbidden for url: {leaked_url}", response=resp)
        resp.raise_for_status.side_effect = http_err
        mock_post.return_value = resp

        with self.assertRaises(NotificationSendError) as ctx:
            self.notifier.send(self.message, {"NOTIFY_SERVERCHAN_SENDKEY": MAX_KEY})

        err_msg = str(ctx.exception)
        self.assertNotIn(MAX_KEY, err_msg)
        self.assertNotIn("max.ft07.com", err_msg)
        self.assertIn("403", err_msg)

    @mock.patch("modules.notifications.adapters.requests.post")
    def test_connection_error_does_not_leak_sendkey_or_url(self, mock_post):
        leaked_url = f"https://12345.max.ft07.com/{MAX_KEY}.send"
        mock_post.side_effect = requests.ConnectionError(f"Failed to connect to {leaked_url}")

        with self.assertRaises(NotificationSendError) as ctx:
            self.notifier.send(self.message, {"NOTIFY_SERVERCHAN_SENDKEY": MAX_KEY})

        err_msg = str(ctx.exception)
        self.assertNotIn(MAX_KEY, err_msg)
        self.assertNotIn("max.ft07.com", err_msg)

    @mock.patch("modules.notifications.adapters.requests.post")
    def test_nonzero_api_code_raises_notification_send_error(self, mock_post):
        mock_post.return_value = _ok_response({"code": 40001, "message": "invalid token"})

        with self.assertRaises(NotificationSendError) as ctx:
            self.notifier.send(self.message, {"NOTIFY_SERVERCHAN_SENDKEY": MAX_KEY})

        self.assertIn("invalid token", str(ctx.exception))

    def test_local_mock_http_server_verifies_wire_request(self):
        captured: dict = {}

        class _Handler(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length).decode("utf-8")
                captured["path"] = self.path
                captured["content_type"] = self.headers.get("Content-Type", "")
                captured["form"] = parse_qs(body)
                resp_bytes = json.dumps({"code": 0, "message": "ok", "data": {}}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(resp_bytes)))
                self.end_headers()
                self.wfile.write(resp_bytes)

            def log_message(self, format, *args):  # noqa: A002
                return

        server = HTTPServer(("127.0.0.1", 0), _Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.shutdown)
        self.addCleanup(server.server_close)

        host, port = server.server_address
        real_url = build_serverchan_send_url(MAX_KEY)
        self.assertEqual(real_url, f"https://12345.max.ft07.com/{MAX_KEY}.send")
        local_url = f"http://{host}:{port}/{MAX_KEY}.send"

        with mock.patch("modules.notifications.adapters.build_serverchan_send_url", return_value=local_url):
            self.notifier.send(self.message, {"NOTIFY_SERVERCHAN_SENDKEY": MAX_KEY})

        self.assertEqual(captured["path"], f"/{MAX_KEY}.send")
        self.assertIn("application/x-www-form-urlencoded", captured["content_type"])
        self.assertEqual(captured["form"]["title"], [self.message.title])
        self.assertEqual(captured["form"]["desp"], [self.message.markdown])

    @mock.patch("modules.notifications.adapters.requests.post")
    def test_notification_service_send_test_message_uses_max_endpoint(self, mock_post):
        mock_post.return_value = _ok_response()
        with tempfile.TemporaryDirectory() as tmpdir:
            service = NotificationService(
                config={
                    "NOTIFY_SERVERCHAN_ENABLED": True,
                    "NOTIFY_SERVERCHAN_SENDKEY": MAX_KEY,
                },
                db_path=os.path.join(tmpdir, "tasks.db"),
                start_worker=False,
            )
            service.send_test_message(CHANNEL_SERVERCHAN)

        mock_post.assert_called_once()
        called_url = mock_post.call_args.args[0]
        self.assertEqual(called_url, f"https://12345.max.ft07.com/{MAX_KEY}.send")


class NotificationServiceConnectionTests(unittest.TestCase):
    def test_outbox_connection_closes_on_commit_and_rollback(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            service = NotificationService(
                db_path=os.path.join(tmpdir, "tasks.db"), start_worker=False
            )
            with service._get_connection() as conn:
                conn.execute("CREATE TABLE connection_test (value INTEGER)")
                conn.execute("INSERT INTO connection_test VALUES (1)")
            with self.assertRaises(sqlite3.ProgrammingError):
                conn.execute("SELECT 1")

            with self.assertRaisesRegex(ValueError, "abort transaction"):
                with service._get_connection() as conn:
                    conn.execute("INSERT INTO connection_test VALUES (2)")
                    raise ValueError("abort transaction")
            with self.assertRaises(sqlite3.ProgrammingError):
                conn.execute("SELECT 1")

            with service._get_connection() as conn:
                rows = conn.execute("SELECT value FROM connection_test").fetchall()
            self.assertEqual([row["value"] for row in rows], [1])


if __name__ == "__main__":
    unittest.main()
