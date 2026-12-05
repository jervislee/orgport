"""Consolidated Security & Privacy test suite for OrgPort (Stage 2 & 4)."""

from __future__ import annotations

import base64
import datetime as dt
import http.client
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import Any, Dict, Optional, Tuple
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "orgport"))

import build_zip as build_zip_mod  # noqa: E402
from build_zip import build_portable_zip  # noqa: E402
from app import OrgPortHTTPServer, create_server  # noqa: E402
from org_parser import add_node, advance_timestamp_repeater, parse_org, update_node  # noqa: E402
import storage as storage_mod  # noqa: E402
from storage import (  # noqa: E402
    NotFoundError,
    OrgStorage,
    ValidationError,
    validate_org_filename,
)

TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII="
)
TINY_JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"
TINY_GIF = b"GIF89a\x01\x00\x01\x00\x80\x00\x00\x00\x00\x00\xff\xff\xff!\xf9\x04\x01\x00\x00\x00\x00,\x00\x00\x00\x00\x01\x00\x01\x00\x00\x02\x02D\x01\x00;"
TINY_WEBP = b"RIFF\x00\x00\x00\x00WEBP"


class TestOrgParserSecurity(unittest.TestCase):
    """Parser-level security & injection validation tests."""

    def test_security_input_validation_on_node_fields(self) -> None:
        doc = parse_org("* TODO 基準項目\n")

        # Level bounds (must be 1..20)
        with self.assertRaises(ValueError):
            add_node(doc, title="過深層級", level=25)
        with self.assertRaises(ValueError):
            add_node(doc, title="零層級", level=0)

        # Newline / invalid character injection in todo, priority, tags
        for bad_todo in ("TODO\n* Hacked", "BAD KEYWORD", "TODO:EXTRA"):
            with self.assertRaises(ValueError):
                add_node(doc, title="注入測試", todo=bad_todo)
            with self.assertRaises(ValueError):
                update_node(doc, "n0", {"todo": bad_todo})

        for bad_prio in ("A\n* Hacked", "AB", "!", "1\r"):
            with self.assertRaises(ValueError):
                add_node(doc, title="優先權測試", priority=bad_prio)
            with self.assertRaises(ValueError):
                update_node(doc, "n0", {"priority": bad_prio})

        for bad_tags in (["bad:tag"], ["tag\n* Hacked"], ["bad tag"], ["ok", "bad\rtag"]):
            with self.assertRaises(ValueError):
                add_node(doc, title="標籤測試", tags=bad_tags)
            with self.assertRaises(ValueError):
                update_node(doc, "n0", {"tags": bad_tags})

        # Invalid timestamp time or suffix
        for bad_ts in (
            {"date": "2026-12-05", "time": "99:99"},
            {"date": "2026-12-05", "time": "10:00\n* Hack"},
            {"date": "2026-12-05", "suffix": "+1w]\n* Hack"},
            {"date": "2026-12-05", "suffix": "bad\nsuffix"},
        ):
            with self.assertRaises(ValueError):
                add_node(doc, title="時間戳測試", scheduled=bad_ts)
            with self.assertRaises(ValueError):
                update_node(doc, "n0", {"deadline": bad_ts})

    def test_tag_and_repeater_dos_and_year_overflow_bounds(self) -> None:
        doc = parse_org("* TODO 邊界測試\n")

        # Tag DoS & injection bounds (51 tags, 65-char tag, forbidden chars)
        for bad_tags in (
            [f"t{i}" for i in range(51)],
            ["a" * 65],
            ["a:b"],
            ["a b"],
            ["a\nb"],
            ["a<b"],
            ["a>b"],
            ["a*b"],
            ["a/b"],
        ):
            with self.assertRaises(ValueError):
                add_node(doc, title="標籤邊界", tags=bad_tags)
            with self.assertRaises(ValueError):
                update_node(doc, "n0", {"tags": bad_tags})

        # Invalid repeaters & malformed suffix tokens
        for bad_ts in (
            {"date": "2026-12-05", "repeater": "+0d"},
            {"date": "2026-12-05", "repeater": "+1000d"},
            {"date": "2026-12-05", "repeater": "+1x"},
            {"date": "2026-12-05", "repeater": "++1d]"},
            {"date": "2026-12-05", "repeater": "+1d\n* Hack"},
            {"date": "2026-12-05", "suffix": "++0d"},
        ):
            with self.assertRaises(ValueError):
                add_node(doc, title="週期邊界", scheduled=bad_ts)
            with self.assertRaises(ValueError):
                update_node(doc, "n0", {"scheduled": bad_ts})

        # O(1) ++ catch-up from 0001-01-01 completes rapidly
        t0 = time.monotonic()
        shifted = advance_timestamp_repeater(
            {"date": "0001-01-01", "repeater": "++1d"},
            today=dt.date(2026, 12, 6),
        )
        elapsed = time.monotonic() - t0
        self.assertEqual(shifted["date"], "2026-12-07")
        self.assertLess(elapsed, 0.5)

        # Year overflow (> 9999) raises ValueError cleanly across h/d/w/m/y
        for rep in ("+24h", "+1d", "+1w", "+1m", "+1y"):
            with self.assertRaises(ValueError):
                advance_timestamp_repeater(
                    {"date": "9999-12-31", "repeater": rep},
                    today=dt.date(2026, 12, 6),
                )


class TestOrgStorageSecurity(unittest.TestCase):
    """Storage-level security, Windows safety, magic bytes, quota, and symlink tests."""

    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.tmp_dir.name)

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def test_windows_reserved_org_filenames_rejected(self) -> None:
        for reserved in ("CON", "con.org", "NUL.org", "AUX.org", "COM1.org", "LPT1.org"):
            with self.assertRaises(ValidationError):
                validate_org_filename(reserved)

    def test_image_magic_bytes_and_total_asset_quota(self) -> None:
        store = OrgStorage(self.data_dir, seed_if_empty=False)

        # Reject fake image bytes disguised with image Content-Type
        fake_html = b"<html><script>alert(1)</script></html>"
        for mime in ("image/png", "image/jpeg", "image/gif", "image/webp"):
            with self.assertRaises(ValidationError):
                store.save_asset(fake_html, mime, "evil.png")

        # Accept valid PNG, JPEG, GIF, WebP magic bytes
        for data, mime, expected_ext in (
            (TINY_PNG, "image/png", ".png"),
            (TINY_JPEG, "image/jpeg", ".jpg"),
            (TINY_GIF, "image/gif", ".gif"),
            (TINY_WEBP, "image/webp", ".webp"),
        ):
            res = store.save_asset(data, mime, f"ok{expected_ext}")
            self.assertTrue(res["filename"].endswith(expected_ext))

        # Enforce total asset directory quota
        quota_store = OrgStorage(self.data_dir / "quota", seed_if_empty=False)
        with mock.patch.object(storage_mod, "MAX_TOTAL_ASSETS_BYTES", len(TINY_PNG) + 10):
            quota_store.save_asset(TINY_PNG, "image/png", "first.png")
            with self.assertRaises(ValidationError):
                quota_store.save_asset(TINY_PNG, "image/png", "second.png")

    def test_case_insensitive_same_file_refile_preserves_nodes(self) -> None:
        store = OrgStorage(self.data_dir, seed_if_empty=True)
        before = store.read_file("inbox.org")
        self.assertEqual(len(before["nodes"]), 2)
        first_title = before["nodes"][0]["title"]
        second_title = before["nodes"][1]["title"]

        res = store.refile_node("inbox.org", "n0", "Inbox.org")
        self.assertFalse(res["refile"]["created_file"])
        after = store.read_file("inbox.org")
        self.assertEqual(len(after["nodes"]), 2)
        self.assertEqual({n["title"] for n in after["nodes"]}, {first_title, second_title})

        # Also test refiling under sibling heading via mismatched casing
        res2 = store.refile_node("inbox.org", "n0", "Inbox.org", target_parent_id="n1")
        self.assertFalse(res2["refile"]["created_file"])
        after2 = store.read_file("inbox.org")
        self.assertEqual(len(after2["nodes"]), 2)
        self.assertEqual(after2["nodes"][1]["level"], 2)

    def test_create_and_capture_strip_newlines_from_file_title(self) -> None:
        store = OrgStorage(self.data_dir, seed_if_empty=False)
        created = store.create_file("inject1", title="Title\n* TODO Injected")
        self.assertEqual(len(created["nodes"]), 1)
        self.assertNotIn("Injected", [n["title"] for n in created["nodes"]])
        self.assertNotIn("\n* TODO Injected", created["raw"])
        self.assertTrue(created["raw"].startswith("#+TITLE: Title * TODO Injected\n"))

        captured = store.capture(
            title="正常任務",
            filename="inject2",
            file_title="Title\n* TODO Injected",
        )
        self.assertEqual(len(captured["nodes"]), 1)
        self.assertEqual(captured["nodes"][0]["title"], "正常任務")
        self.assertNotIn("\n* TODO Injected", captured["raw"])
        self.assertTrue(captured["raw"].startswith("#+TITLE: Title * TODO Injected\n"))

    def test_symlink_boundaries_ignored_and_rejected(self) -> None:
        data_root = self.data_dir / "sym_data"
        outside_dir = self.data_dir / "outside"
        outside_dir.mkdir(parents=True, exist_ok=True)
        store = OrgStorage(data_root, seed_if_empty=True)

        outside_org = outside_dir / "secret.org"
        outside_org.write_text(
            "#+TITLE: Secret\n* TODO secret_marker_sym :sym_secret_tag:\nSCHEDULED: <2026-12-05 Sat>\n",
            encoding="utf-8",
        )
        outside_png = outside_dir / "secret.png"
        outside_png.write_bytes(TINY_PNG)

        evil_org_link = data_root / "evil_link.org"
        evil_img_link = data_root / "assets" / "evil_img.png"
        try:
            os.symlink(outside_org, evil_org_link)
            os.symlink(outside_png, evil_img_link)
        except OSError as exc:
            self.skipTest(f"目前環境不允許建立 symlink：{exc}")

        # Listing, refile targets, agenda, and search must exclude symlinked .org files
        listed_names = [f["name"] for f in store.list_files()]
        self.assertNotIn("evil_link.org", listed_names)

        refile_files = {t["filename"] for t in store.list_refile_targets()}
        self.assertNotIn("evil_link.org", refile_files)

        agenda = store.get_agenda("2026-12-05")
        agenda_files = {
            item["filename"]
            for bucket in ("overdue", "today", "upcoming", "waiting", "unscheduled")
            for item in agenda[bucket]
        }
        self.assertNotIn("evil_link.org", agenda_files)
        self.assertEqual(store.search("secret_marker_sym"), [])
        self.assertNotIn("sym_secret_tag", store.list_tags())

        # Direct operations on symlinked .org files must raise ValidationError
        with self.assertRaises(ValidationError):
            store.read_file("evil_link.org")
        with self.assertRaises(ValidationError):
            store.write_raw("evil_link.org", "* TODO overwrite\n")
        with self.assertRaises(ValidationError):
            store.delete_file("evil_link.org")
        self.assertIn("secret_marker_sym", outside_org.read_text(encoding="utf-8"))

        # Symlink inside data/assets/ must be rejected
        with self.assertRaises((ValidationError, NotFoundError)):
            store.get_asset_path("evil_img.png")

        # Symlinked archive.org must be rejected by archive_node without modifying target
        archive_link = data_root / "archive.org"
        outside_arch = outside_dir / "outside_archive.org"
        outside_arch.write_text("#+TITLE: Outside\n", encoding="utf-8")
        try:
            os.symlink(outside_arch, archive_link)
        except OSError as exc:
            self.skipTest(f"目前環境不允許建立 symlink：{exc}")

        inbox_doc = store.read_file("inbox.org")
        with self.assertRaises(ValidationError):
            store.archive_node("inbox.org", "n0", expected_etag=inbox_doc["etag"])
        self.assertEqual(outside_arch.read_text(encoding="utf-8"), "#+TITLE: Outside\n")


class TestOrgPortHTTPSecurity(unittest.TestCase):
    """HTTP-layer security tests (Host allowlist, CSRF, Content-Type, Auth, CSP, 500 masking)."""

    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.tmp_dir.name)
        self.server = create_server(host="127.0.0.1", port=0, data_dir=self.data_dir, auto_port=False)
        host, port = self.server.server_address
        self.base_url = f"http://{host}:{port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.tmp_dir.cleanup()

    def _request(
        self,
        method: str,
        path: str,
        json_body: Optional[Any] = None,
        raw_body: Optional[bytes] = None,
        headers: Optional[Dict[str, str]] = None,
        send_client_header: bool = True,
        base_url: Optional[str] = None,
    ) -> Tuple[int, bytes, Dict[str, str]]:
        req_headers = dict(headers or {})
        if send_client_header and method in ("POST", "PUT", "PATCH", "DELETE"):
            req_headers.setdefault("X-OrgPort-Client", "1")
        body: Optional[bytes] = raw_body
        if json_body is not None:
            body = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
            req_headers.setdefault("Content-Type", "application/json; charset=utf-8")

        target_base = base_url or self.base_url
        req = urllib.request.Request(
            f"{target_base}{path}",
            data=body,
            headers=req_headers,
            method=method,
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, resp.read(), dict(resp.headers)
        except urllib.error.HTTPError as err:
            try:
                return err.code, err.read(), dict(err.headers)
            finally:
                err.close()

    def _json(
        self,
        method: str,
        path: str,
        json_body: Optional[Any] = None,
    ) -> Tuple[int, Dict[str, Any], Dict[str, str]]:
        status, raw, hdrs = self._request(method, path, json_body=json_body)
        return status, json.loads(raw.decode("utf-8")), hdrs

    def _raw_http_with_host(
        self,
        method: str,
        path: str,
        host_header: str,
        body: Optional[bytes] = None,
        headers: Optional[Dict[str, str]] = None,
    ) -> Tuple[int, bytes]:
        srv_host, srv_port = self.server.server_address
        conn = http.client.HTTPConnection(srv_host, srv_port, timeout=5)
        try:
            conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
            conn.putheader("Host", host_header)
            conn.putheader("Connection", "close")
            for k, v in (headers or {}).items():
                conn.putheader(k, v)
            if body is not None:
                conn.putheader("Content-Length", str(len(body)))
            conn.endheaders(body)
            resp = conn.getresponse()
            return resp.status, resp.read()
        finally:
            conn.close()

    def test_security_host_csrf_content_type_and_input_validation(self) -> None:
        _, srv_port = self.server.server_address

        # 1. Host allowlist (DNS rebinding protection)
        for bad_host in ("evil.com:8765", "127.0.0.1.evil.com:8765"):
            st, _ = self._raw_http_with_host("GET", "/api/files", bad_host)
            self.assertEqual(st, 403, f"Expected 403 for Host {bad_host}")

            st_post, _ = self._raw_http_with_host(
                "POST",
                "/api/files",
                bad_host,
                body=b'{"name":"evil"}',
                headers={
                    "Content-Type": "application/json",
                    "X-OrgPort-Client": "1",
                },
            )
            self.assertEqual(st_post, 403, f"Expected 403 for POST Host {bad_host}")

        for good_host in (f"127.0.0.1:{srv_port}", f"localhost:{srv_port}"):
            st, _ = self._raw_http_with_host("GET", "/api/files", good_host)
            self.assertEqual(st, 200, f"Expected 200 for Host {good_host}")

        st_local_post, _ = self._raw_http_with_host(
            "POST",
            "/api/files",
            f"localhost:{srv_port}",
            body=b'{"name":"localhost-ok"}',
            headers={
                "Content-Type": "application/json",
                "X-OrgPort-Client": "1",
            },
        )
        self.assertEqual(st_local_post, 201)

        # 2. CSRF: mutating requests without X-OrgPort-Client: 1 -> 403
        for method, path, json_body in (
            ("POST", "/api/files", {"name": "no-hdr"}),
            ("PUT", "/api/files/inbox.org/raw", {"raw": "* TODO x\n"}),
            ("PATCH", "/api/files/inbox.org/nodes/n0", {"title": "x"}),
            ("DELETE", "/api/files/inbox.org/nodes/n0", None),
        ):
            st, _, _ = self._request(
                method,
                path,
                json_body=json_body,
                send_client_header=False,
            )
            self.assertEqual(st, 403, f"Expected 403 without X-OrgPort-Client on {method} {path}")

        # CSRF: evil Origin / Referer -> 403 even with X-OrgPort-Client
        for bad_hdrs in (
            {"Origin": "https://evil.com"},
            {"Origin": "null"},
            {"Referer": "https://evil.com/"},
        ):
            st, _, _ = self._request(
                "POST",
                "/api/files",
                json_body={"name": "evil-origin"},
                headers=bad_hdrs,
            )
            self.assertEqual(st, 403, f"Expected 403 for headers {bad_hdrs}")

        # 3. Content-Type enforcement: JSON endpoints reject text/plain with 415
        for method, path in (
            ("POST", "/api/files"),
            ("POST", "/api/capture"),
            ("POST", "/api/files/inbox.org/nodes"),
            ("POST", "/api/files/inbox.org/nodes/n0/action"),
            ("PUT", "/api/files/inbox.org/raw"),
            ("PATCH", "/api/files/inbox.org/nodes/n0"),
        ):
            st, _, _ = self._request(
                method,
                path,
                raw_body=b'{"title": "x"}',
                headers={"Content-Type": "text/plain"},
            )
            self.assertEqual(st, 415, f"Expected 415 for {method} {path} with text/plain")

        # 4. Fake image payload rejected by POST /api/assets -> 400
        st, _, _ = self._request(
            "POST",
            "/api/assets",
            raw_body=b"<html><script>alert(1)</script></html>",
            headers={"Content-Type": "image/png", "X-Filename": "xss.png"},
        )
        self.assertEqual(st, 400)

        # 5. Input validation: bad level / non-int level or line_index -> 400 (never 500)
        _, inbox_doc, _ = self._json("GET", "/api/files/inbox.org")
        for bad_level in (999, 0, "abc"):
            st, _, _ = self._json(
                "POST",
                "/api/files/inbox.org/nodes",
                {"title": "無效層級", "level": bad_level, "etag": inbox_doc["etag"]},
            )
            self.assertEqual(st, 400, f"Expected 400 for level={bad_level!r}")

        st, _, _ = self._json(
            "POST",
            "/api/files/inbox.org/nodes/n0/action",
            {
                "action": "toggle_checklist",
                "line_index": "abc",
                "etag": inbox_doc["etag"],
            },
        )
        self.assertEqual(st, 400)

        # 6. Tag & repeater DoS/injection bounds and year-overflow -> 400 (never 500)
        for bad_tags in (
            [f"t{i}" for i in range(51)],
            ["a" * 65],
            ["a:b"],
            ["a b"],
            ["a\nb"],
            ["a<b"],
            ["a>b"],
            ["a*b"],
            ["a/b"],
        ):
            st, _, _ = self._json(
                "PATCH",
                "/api/files/inbox.org/nodes/n0",
                {"tags": bad_tags, "etag": inbox_doc["etag"]},
            )
            self.assertEqual(st, 400, f"Expected 400 for tags={bad_tags!r}")

        for bad_sched in (
            {"date": "2026-12-05", "repeater": "+0d"},
            {"date": "2026-12-05", "repeater": "+1000d"},
            {"date": "2026-12-05", "repeater": "+1x"},
            {"date": "2026-12-05", "repeater": "++1d]"},
            {"date": "2026-12-05", "repeater": "+1d\n* Hack"},
            {"date": "2026-12-05", "suffix": "++0d"},
        ):
            st, _, _ = self._json(
                "PATCH",
                "/api/files/inbox.org/nodes/n0",
                {"scheduled": bad_sched, "etag": inbox_doc["etag"]},
            )
            self.assertEqual(st, 400, f"Expected 400 for scheduled={bad_sched!r}")

        for overflow_rep in ("+1d", "+1w", "+1m", "+1y"):
            st, _, _ = self._json(
                "PATCH",
                "/api/files/inbox.org/nodes/n0",
                {
                    "scheduled": {"date": "9999-12-31", "repeater": overflow_rep},
                    "todo": "DONE",
                    "etag": inbox_doc["etag"],
                },
            )
            self.assertEqual(st, 400, f"Expected 400 on year overflow for {overflow_rep}")

        # 7. GET /api/tags Host allowlist & archive.org exclusion
        st, _ = self._raw_http_with_host("GET", "/api/tags", "evil.com:8765")
        self.assertEqual(st, 403)
        st, _ = self._raw_http_with_host("GET", "/api/tags", f"127.0.0.1:{srv_port}")
        self.assertEqual(st, 200)

        st, add_arch_doc, _ = self._json(
            "POST",
            "/api/files/inbox.org/nodes",
            {
                "title": "封存標籤隔離",
                "todo": "DONE",
                "tags": ["arch_sec_only"],
                "etag": inbox_doc["etag"],
            },
        )
        self.assertEqual(st, 201)
        st, _, _ = self._json(
            "POST",
            f"/api/files/inbox.org/nodes/{add_arch_doc['active_node_id']}/action",
            {"action": "archive", "etag": add_arch_doc["etag"]},
        )
        self.assertEqual(st, 200)
        st, tags_payload, _ = self._json("GET", "/api/tags")
        self.assertEqual(st, 200)
        self.assertNotIn("arch_sec_only", tags_payload["tags"])

    def test_security_headers_and_server_header(self) -> None:
        expected_csp = (
            "default-src 'self'; img-src 'self' data:; style-src 'self'; "
            "script-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'"
        )
        st, asset_meta, _ = self._json(
            "POST",
            "/api/assets",
            json_body={
                "data_base64": base64.b64encode(TINY_PNG).decode("ascii"),
                "content_type": "image/png",
                "filename": "hdr.png",
            },
        )
        self.assertEqual(st, 201)

        for path in ("/", "/api/files", "/api/unknown", asset_meta["url"]):
            _, _, hdrs = self._request("GET", path)
            lower_hdrs = {k.lower(): v for k, v in hdrs.items()}
            self.assertEqual(lower_hdrs.get("content-security-policy"), expected_csp)
            self.assertEqual(lower_hdrs.get("x-frame-options"), "DENY")
            self.assertEqual(lower_hdrs.get("referrer-policy"), "no-referrer")
            self.assertEqual(lower_hdrs.get("x-content-type-options"), "nosniff")
            server_hdr = lower_hdrs.get("server", "")
            self.assertEqual(server_hdr, "OrgPort")
            self.assertNotIn("Python", server_hdr)
            self.assertNotIn("BaseHTTP", server_hdr)

    def test_auth_token_enforcement_and_non_loopback_autogeneration(self) -> None:
        self.assertIsNone(getattr(self.server, "auth_token", None))

        # Non-loopback OrgPortHTTPServer auto-generates a non-empty auth_token when omitted
        non_loop_dir = self.data_dir / "nonloop"
        non_loop_srv = OrgPortHTTPServer(("0.0.0.0", 0), OrgStorage(non_loop_dir))
        try:
            self.assertIsInstance(non_loop_srv.auth_token, str)
            self.assertGreaterEqual(len(non_loop_srv.auth_token), 16)
        finally:
            non_loop_srv.server_close()

        # Token-protected server enforces auth on /api/* and /assets/*
        auth_dir = self.data_dir / "auth_data"
        auth_srv = create_server(
            host="127.0.0.1",
            port=0,
            data_dir=auth_dir,
            auto_port=False,
            auth_token="secret123",
        )
        ahost, aport = auth_srv.server_address
        auth_url = f"http://{ahost}:{aport}"
        auth_thread = threading.Thread(target=auth_srv.serve_forever, daemon=True)
        auth_thread.start()
        try:
            st, raw_asset, _ = self._request(
                "POST",
                "/api/assets",
                raw_body=TINY_PNG,
                headers={
                    "Content-Type": "image/png",
                    "X-Filename": "tok.png",
                    "Authorization": "Bearer secret123",
                },
                base_url=auth_url,
            )
            self.assertEqual(st, 201)
            asset_url = json.loads(raw_asset.decode("utf-8"))["url"]

            # Unauthenticated GET /api/files, /api/tags, and /assets/<name> -> 401
            st, _, _ = self._request("GET", "/api/files", base_url=auth_url)
            self.assertEqual(st, 401)
            st, _, _ = self._request("GET", "/api/tags", base_url=auth_url)
            self.assertEqual(st, 401)
            st, _, _ = self._request("GET", asset_url, base_url=auth_url)
            self.assertEqual(st, 401)

            # Wrong token -> 401
            st, _, _ = self._request(
                "GET",
                "/api/files",
                headers={"Authorization": "Bearer wrong"},
                base_url=auth_url,
            )
            self.assertEqual(st, 401)
            st, _, _ = self._request(
                "GET",
                "/api/tags",
                headers={"Authorization": "Bearer wrong"},
                base_url=auth_url,
            )
            self.assertEqual(st, 401)
            st, _, _ = self._request(
                "GET",
                "/api/files",
                headers={"X-OrgPort-Token": "wrong"},
                base_url=auth_url,
            )
            self.assertEqual(st, 401)

            # Valid Authorization: Bearer or X-OrgPort-Token succeeds
            st, _, _ = self._request(
                "GET",
                "/api/files",
                headers={"Authorization": "Bearer secret123"},
                base_url=auth_url,
            )
            self.assertEqual(st, 200)
            st, _, _ = self._request(
                "GET",
                "/api/tags",
                headers={"Authorization": "Bearer secret123"},
                base_url=auth_url,
            )
            self.assertEqual(st, 200)
            st, _, _ = self._request(
                "GET",
                "/api/tags",
                headers={"X-OrgPort-Token": "secret123"},
                base_url=auth_url,
            )
            self.assertEqual(st, 200)
            st, _, _ = self._request(
                "GET",
                "/api/files",
                headers={"X-OrgPort-Token": "secret123"},
                base_url=auth_url,
            )
            self.assertEqual(st, 200)
            st, _, _ = self._request(
                "GET",
                asset_url,
                headers={"X-OrgPort-Token": "secret123"},
                base_url=auth_url,
            )
            self.assertEqual(st, 200)
            st, _, _ = self._request(
                "GET",
                "/assets/missing_tok_file.png",
                headers={"Authorization": "Bearer secret123"},
                base_url=auth_url,
            )
            self.assertEqual(st, 404)
        finally:
            auth_srv.shutdown()
            auth_srv.server_close()
            auth_thread.join(timeout=2)

    def test_internal_error_masks_exception_details(self) -> None:
        with mock.patch.object(
            self.server.storage,
            "list_files",
            side_effect=RuntimeError(r"secret detail at C:\Users\alice\private.org"),
        ):
            st, raw, _ = self._request("GET", "/api/files")
        self.assertEqual(st, 500)
        body_text = raw.decode("utf-8")
        self.assertEqual(json.loads(body_text), {"error": "伺服器內部錯誤"})
        self.assertNotIn("secret detail", body_text)
        self.assertNotIn("alice", body_text)
        self.assertNotIn("private.org", body_text)
        self.assertNotIn("RuntimeError", body_text)


class TestOrgPortPackagingSecurity(unittest.TestCase):
    """Portable ZIP privacy & symlink exclusion tests."""

    def test_portable_zip_excludes_personal_data_and_symlinks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            stage_app = tmp_path / "orgport"
            shutil.copytree(
                ROOT / "orgport",
                stage_app,
                ignore=shutil.ignore_patterns("data", "__pycache__", "*.pyc"),
            )
            data_dir = stage_app / "data"
            assets_dir = data_dir / "assets"
            assets_dir.mkdir(parents=True, exist_ok=True)
            (data_dir / "extra_personal.org").write_text("* TODO 私人待辦\n", encoding="utf-8")
            (assets_dir / "personal_pic.png").write_bytes(TINY_PNG)

            outside_secret = tmp_path / "outside_secret.org"
            outside_secret.write_text("* TODO 外部機密\n", encoding="utf-8")
            symlink_created = False
            try:
                os.symlink(outside_secret, data_dir / "symlink_note.org")
                symlink_created = True
            except OSError:
                symlink_created = False

            clean_zip = tmp_path / "clean.zip"
            full_zip = tmp_path / "full.zip"
            with mock.patch.object(build_zip_mod, "ROOT_DIR", tmp_path), mock.patch.object(
                build_zip_mod, "APP_DIR", stage_app
            ):
                build_portable_zip(output_zip=clean_zip)
                build_portable_zip(output_zip=full_zip, include_personal_data=True)

            with zipfile.ZipFile(clean_zip, "r") as zf:
                clean_names = set(zf.namelist())
                for starter in (
                    "orgport/data/inbox.org",
                    "orgport/data/projects.org",
                    "orgport/data/personal.org",
                    "orgport/data/assets/",
                ):
                    self.assertIn(starter, clean_names, f"缺少 starter 項目：{starter}")
                self.assertNotIn("orgport/data/extra_personal.org", clean_names)
                self.assertNotIn("orgport/data/assets/personal_pic.png", clean_names)
                if symlink_created:
                    self.assertNotIn("orgport/data/symlink_note.org", clean_names)

            with zipfile.ZipFile(full_zip, "r") as zf:
                full_names = set(zf.namelist())
                self.assertIn("orgport/data/extra_personal.org", full_names)
                self.assertIn("orgport/data/assets/personal_pic.png", full_names)
                if symlink_created:
                    self.assertNotIn("orgport/data/symlink_note.org", full_names)


if __name__ == "__main__":
    unittest.main()
