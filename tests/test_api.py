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
        send_client_header: bool = True,
    ) -> Tuple[int, bytes, Dict[str, str]]:
        req_headers = dict(headers or {})
        if send_client_header and method in ("POST", "PUT", "PATCH", "DELETE"):
            req_headers.setdefault("X-OrgPort-Client", "1")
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

    def test_capture_creates_new_cjk_file_and_rejects_empty_title_without_orphan(self) -> None:
        status, cap_res = self._json(
            "POST",
            "/api/capture",
            {
                "title": "新檔案第一筆收件",
                "todo": "TODO",
                "filename": "新收件測試",
                "body": "直接建立目標檔",
            },
        )
        self.assertEqual(status, 201)
        self.assertEqual(cap_res["filename"], "新收件測試.org")
        self.assertTrue(cap_res["created_file"])
        self.assertEqual(len(cap_res["nodes"]), 1)
        self.assertEqual(cap_res["nodes"][0]["title"], "新檔案第一筆收件")
        self.assertTrue((self.data_dir / "新收件測試.org").is_file())

        # Empty title must fail with 400 and leave no orphan file on disk
        status, _ = self._json(
            "POST",
            "/api/capture",
            {"title": "   ", "todo": "TODO", "filename": "不該建立"},
        )
        self.assertEqual(status, 400)
        self.assertFalse((self.data_dir / "不該建立.org").exists())

    def test_refile_targets_and_refile_actions(self) -> None:
        # Ensure archive.org exists so we verify it is excluded from refile targets
        status, proj_doc = self._json("GET", "/api/files/projects.org")
        self.assertEqual(status, 200)
        status, _ = self._json(
            "POST",
            "/api/files/projects.org/nodes/n1/action",
            {"action": "archive", "etag": proj_doc["etag"]},
        )
        self.assertEqual(status, 200)

        # Re-read projects.org (now n0 has child n1)
        status, proj_doc = self._json("GET", "/api/files/projects.org")
        self.assertEqual(status, 200)
        proj_etag = proj_doc["etag"]

        # GET /api/refile-targets excluding n0 and its subtree (n0, n1) and archive.org
        status, targets_res = self._json(
            "GET",
            "/api/refile-targets?source_file=projects.org&source_node_id=n0",
        )
        self.assertEqual(status, 200)
        targets = targets_res["targets"]
        self.assertFalse(any(t["filename"].lower() == "archive.org" for t in targets))
        self.assertFalse(
            any(t["filename"] == "projects.org" and t["node_id"] in ("n0", "n1") for t in targets)
        )
        self.assertTrue(
            any(t["filename"] == "projects.org" and t["node_id"] is None for t in targets)
        )
        self.assertTrue(
            any(t["filename"] == "inbox.org" and t["node_id"] == "n0" for t in targets)
        )

        # Cross-file refile of projects.org n0 (with child n1) under personal.org n0
        status, refile_res = self._json(
            "POST",
            "/api/files/projects.org/nodes/n0/action",
            {
                "action": "refile",
                "target_file": "personal.org",
                "target_parent_id": "n0",
                "etag": proj_etag,
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(refile_res["filename"], "projects.org")
        self.assertEqual(len(refile_res["nodes"]), 0)
        self.assertEqual(refile_res["refile"]["target_file"], "personal.org")
        self.assertFalse(refile_res["refile"]["created_file"])
        moved_id = refile_res["refile"]["target_node_id"]

        status, personal_doc = self._json("GET", "/api/files/personal.org")
        self.assertEqual(status, 200)
        moved_node = next(n for n in personal_doc["nodes"] if n["id"] == moved_id)
        self.assertEqual(moved_node["level"], 2)
        self.assertEqual(moved_node["parent_id"], "n0")
        self.assertTrue(moved_node["has_children"])

        # Same-file refile into own descendant -> 400
        old_personal_etag = personal_doc["etag"]
        status, _ = self._json(
            "POST",
            f"/api/files/personal.org/nodes/{moved_id}/action",
            {
                "action": "refile",
                "target_file": "personal.org",
                "target_parent_id": "n2",
                "etag": old_personal_etag,
            },
        )
        self.assertEqual(status, 400)

        # Valid same-file refile under sibling heading (n3) -> 200
        status, same_res = self._json(
            "POST",
            f"/api/files/personal.org/nodes/{moved_id}/action",
            {
                "action": "refile",
                "target_file": "personal.org",
                "target_parent_id": "n3",
                "etag": old_personal_etag,
            },
        )
        self.assertEqual(status, 200)
        moved_id = same_res["refile"]["target_node_id"]
        personal_doc = same_res
        self.assertEqual(
            next(n for n in personal_doc["nodes"] if n["id"] == moved_id)["parent_id"],
            "n1",
        )

        # Cross-file refile of moved_id (with child) to a brand-new CJK file
        status, newfile_res = self._json(
            "POST",
            f"/api/files/personal.org/nodes/{moved_id}/action",
            {
                "action": "refile",
                "target_file": "專題整理",
                "etag": personal_doc["etag"],
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(newfile_res["refile"]["target_file"], "專題整理.org")
        self.assertTrue(newfile_res["refile"]["created_file"])
        self.assertTrue((self.data_dir / "專題整理.org").is_file())

        encoded_new = urllib.parse.quote("專題整理.org")
        status, newfile_doc = self._json("GET", f"/api/files/{encoded_new}")
        self.assertEqual(status, 200)
        self.assertEqual([(n["level"], n["id"]) for n in newfile_doc["nodes"]], [(1, "n0"), (2, "n1")])

        # Stale ETag on personal.org must fail with 409
        status, _ = self._json(
            "POST",
            "/api/files/personal.org/nodes/n0/action",
            {
                "action": "refile",
                "target_file": "inbox.org",
                "etag": personal_doc["etag"],
            },
        )
        self.assertEqual(status, 409)

    def test_tags_and_repeaters_api_lifecycle(self) -> None:
        # Archive a tagged node so archive.org exists and verify GET /api/tags excludes it
        _, inbox_doc = self._json("GET", "/api/files/inbox.org")
        status, added_doc = self._json(
            "POST",
            "/api/files/inbox.org/nodes",
            {
                "title": "即將封存的標籤項目",
                "todo": "DONE",
                "tags": ["archived_only"],
                "etag": inbox_doc["etag"],
            },
        )
        self.assertEqual(status, 201)
        arch_id = added_doc["active_node_id"]
        status, inbox_doc = self._json(
            "POST",
            f"/api/files/inbox.org/nodes/{arch_id}/action",
            {"action": "archive", "etag": added_doc["etag"]},
        )
        self.assertEqual(status, 200)

        status, tags_res = self._json("GET", "/api/tags")
        self.assertEqual(status, 200)
        self.assertIn("work", tags_res["tags"])
        self.assertIn("project", tags_res["tags"])
        self.assertNotIn("archived_only", tags_res["tags"])

        # PATCH tags with CJK + ASCII + deduplication
        status, patched = self._json(
            "PATCH",
            "/api/files/inbox.org/nodes/n0",
            {"tags": ["工作", "urgent", "工作", "重要"], "etag": inbox_doc["etag"]},
        )
        self.assertEqual(status, 200)
        self.assertEqual(patched["nodes"][0]["tags"], ["工作", "urgent", "重要"])

        status, tags_res2 = self._json("GET", "/api/tags")
        self.assertEqual(status, 200)
        for expected_tag in ("工作", "urgent", "重要"):
            self.assertIn(expected_tag, tags_res2["tags"])

        # Invalid tags -> 400
        for bad_tags in (["bad:tag"], ["bad tag"], ["x" * 65]):
            status, _ = self._json(
                "PATCH",
                "/api/files/inbox.org/nodes/n0",
                {"tags": bad_tags, "etag": patched["etag"]},
            )
            self.assertEqual(status, 400)

        # PATCH scheduled & deadline with repeater, preserving time & -2d suffix
        status, rep_doc = self._json(
            "PATCH",
            "/api/files/inbox.org/nodes/n0",
            {
                "scheduled": {
                    "date": "2026-12-05",
                    "time": "09:30",
                    "suffix": "-2d",
                    "repeater": "+1w",
                },
                "deadline": {"date": "2026-12-10", "repeater": "++1m"},
                "etag": patched["etag"],
            },
        )
        self.assertEqual(status, 200)
        n0 = rep_doc["nodes"][0]
        self.assertEqual(n0["scheduled"]["repeater"], "+1w")
        self.assertEqual(n0["scheduled"]["time"], "09:30")
        self.assertIn("-2d", n0["scheduled"]["suffix"])
        self.assertEqual(n0["deadline"]["repeater"], "++1m")

        # Invalid repeater -> 400
        for bad_rep in ("+0d", "+1000d"):
            status, _ = self._json(
                "PATCH",
                "/api/files/inbox.org/nodes/n0",
                {
                    "scheduled": {"date": "2026-12-05", "repeater": bad_rep},
                    "etag": rep_doc["etag"],
                },
            )
            self.assertEqual(status, 400)

        # Marking repeating node DONE shifts dates and keeps active TODO state
        status, done_rep_doc = self._json(
            "PATCH",
            "/api/files/inbox.org/nodes/n0",
            {"todo": "DONE", "etag": rep_doc["etag"]},
        )
        self.assertEqual(status, 200)
        n0_after = done_rep_doc["nodes"][0]
        self.assertEqual(n0_after["todo"], "TODO")
        self.assertIsNone(n0_after["closed"])
        self.assertEqual(n0_after["scheduled"]["date"], "2026-12-12")
        self.assertEqual(n0_after["scheduled"]["time"], "09:30")
        self.assertIn("-2d", n0_after["scheduled"]["suffix"])

        # POST /api/capture with repeater & tags
        status, cap_res = self._json(
            "POST",
            "/api/capture",
            {
                "title": "快速收件週期任務",
                "todo": "TODO",
                "filename": "inbox.org",
                "tags": ["收件", "repeat_cap", "收件"],
                "scheduled": {"date": "2026-12-06", "repeater": "+1w"},
            },
        )
        self.assertEqual(status, 201)
        cap_node = next(n for n in cap_res["nodes"] if n["id"] == cap_res["active_node_id"])
        self.assertEqual(cap_node["tags"], ["收件", "repeat_cap"])
        self.assertEqual(cap_node["scheduled"]["repeater"], "+1w")


if __name__ == "__main__":
    unittest.main()
