"""End-to-end HTTP API integration tests for OrgPort."""

from __future__ import annotations

import base64
import json
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "orgport"))

from app import create_server  # noqa: E402

# Minimal valid 1x1 transparent PNG bytes
TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII="
)


class TestOrgPortAPI(unittest.TestCase):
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
        json_body: Optional[Dict[str, Any]] = None,
        raw_body: Optional[bytes] = None,
        headers: Optional[Dict[str, str]] = None,
    ) -> Tuple[int, bytes, Dict[str, str]]:
        req_headers = dict(headers or {})
        body: Optional[bytes] = raw_body
        if json_body is not None:
            body = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
            req_headers["Content-Type"] = "application/json; charset=utf-8"

        req = urllib.request.Request(
            f"{self.base_url}{path}",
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
        json_body: Optional[Dict[str, Any]] = None,
    ) -> Tuple[int, Dict[str, Any]]:
        status, raw, _ = self._request(method, path, json_body=json_body)
        return status, json.loads(raw.decode("utf-8"))

    def test_static_and_file_crud_with_cjk_name(self) -> None:
        status, html_bytes, _ = self._request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("OrgPort", html_bytes.decode("utf-8"))

        status, files_res = self._json("GET", "/api/files")
        self.assertEqual(status, 200)
        names = [f["name"] for f in files_res["files"]]
        self.assertIn("inbox.org", names)

        # Create Traditional Chinese filename
        status, created = self._json("POST", "/api/files", {"name": "工作筆記"})
        self.assertEqual(status, 201)
        self.assertEqual(created["filename"], "工作筆記.org")

        encoded = urllib.parse.quote("工作筆記.org")
        status, read_res = self._json("GET", f"/api/files/{encoded}")
        self.assertEqual(status, 200)
        self.assertEqual(read_res["filename"], "工作筆記.org")

        status, del_res = self._json("DELETE", f"/api/files/{encoded}")
        self.assertEqual(status, 200)
        self.assertEqual(del_res["deleted"], "工作筆記.org")

    def test_node_lifecycle_checklist_archive_and_etag_conflict(self) -> None:
        status, doc = self._json("GET", "/api/files/inbox.org")
        self.assertEqual(status, 200)
        etag = doc["etag"]

        # Add node with checklist
        status, doc = self._json(
            "POST",
            "/api/files/inbox.org/nodes",
            {
                "title": "API 測試項目 [0/1]",
                "todo": "TODO",
                "body": "- [ ] 驗證 API 勾選",
                "etag": etag,
            },
        )
        self.assertEqual(status, 201)
        new_id = doc["active_node_id"]

        # Toggle checklist
        status, doc = self._json(
            "POST",
            f"/api/files/inbox.org/nodes/{new_id}/action",
            {"action": "toggle_checklist", "line_index": 0, "etag": doc["etag"]},
        )
        self.assertEqual(status, 200)
        node = next(n for n in doc["nodes"] if n["id"] == new_id)
        self.assertIn("[1/1]", node["title"])

        # Stale ETag should return 409 Conflict
        status, conflict_res = self._json(
            "PATCH",
            f"/api/files/inbox.org/nodes/{new_id}",
            {"title": "不該成功", "etag": etag},
        )
        self.assertEqual(status, 409)
        self.assertIn("error", conflict_res)

        # Archive node -> creates archive.org
        status, doc = self._json(
            "POST",
            f"/api/files/inbox.org/nodes/{new_id}/action",
            {"action": "archive", "etag": doc["etag"]},
        )
        self.assertEqual(status, 200)
        self.assertTrue((self.data_dir / "archive.org").is_file())
        archive_text = (self.data_dir / "archive.org").read_text(encoding="utf-8")
        self.assertIn("API 測試項目 [1/1]", archive_text)

    def test_capture_agenda_search_and_security(self) -> None:
        status, cap_res = self._json(
            "POST",
            "/api/capture",
            {
                "title": "Quick Capture 測試待辦",
                "todo": "TODO",
                "filename": "inbox.org",
                "scheduled": "2026-12-05",
                "body": "附帶說明關鍵字 xyz987",
            },
        )
        self.assertEqual(status, 201)
        self.assertEqual(cap_res["filename"], "inbox.org")

        status, search_res = self._json("GET", "/api/search?q=xyz987")
        self.assertEqual(status, 200)
        self.assertEqual(len(search_res["results"]), 1)

        status, agenda_res = self._json("GET", "/api/agenda?date=2026-12-05")
        self.assertEqual(status, 200)
        today_titles = [x["title"] for x in agenda_res["today"]]
        self.assertIn("Quick Capture 測試待辦", today_titles)

        # Path traversal must be rejected with 400
        status, _ = self._json("GET", "/api/files/..%2Fsecret.org")
        self.assertEqual(status, 400)

    def test_image_asset_upload_and_fetch_binary_and_base64(self) -> None:
        # 1) Raw binary PNG upload (used by clipboard paste / drag-and-drop)
        status, raw_resp, _ = self._request(
            "POST",
            "/api/assets",
            raw_body=TINY_PNG,
            headers={"Content-Type": "image/png", "X-Filename": "clipboard.png"},
        )
        self.assertEqual(status, 201)
        asset_meta = json.loads(raw_resp.decode("utf-8"))
        self.assertTrue(asset_meta["org_link"].startswith("[[file:assets/"))
        self.assertTrue(asset_meta["url"].startswith("/assets/"))

        # Fetch uploaded asset back
        status, fetched_bytes, hdrs = self._request("GET", asset_meta["url"])
        self.assertEqual(status, 200)
        self.assertEqual(fetched_bytes, TINY_PNG)
        self.assertEqual(hdrs.get("Content-Type"), "image/png")

        # 2) JSON Base64 upload
        b64_str = base64.b64encode(TINY_PNG).decode("ascii")
        status, b64_meta = self._json(
            "POST",
            "/api/assets",
            {"data_base64": b64_str, "content_type": "image/png", "filename": "shot.png"},
        )
        self.assertEqual(status, 201)
        status, fetched2, _ = self._request("GET", b64_meta["url"])
        self.assertEqual(status, 200)
        self.assertEqual(fetched2, TINY_PNG)

        # 3) Unsupported MIME rejected with 400
        status, _, _ = self._request(
            "POST",
            "/api/assets",
            raw_body=b"not an image",
            headers={"Content-Type": "text/plain"},
        )
        self.assertEqual(status, 400)

        # 4) Asset path traversal rejected with 400
        status, _, _ = self._request("GET", "/assets/..%2Finbox.org")
        self.assertEqual(status, 400)


if __name__ == "__main__":
    unittest.main()
