"""System Integration Tests (SIT) for OrgPort HTTP API & multi-component workflows."""

from __future__ import annotations

import base64
import datetime as dt
import json
import socket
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

TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII="
)


class TestOrgPortSIT(unittest.TestCase):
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

    def test_static_headers_and_head_requests(self) -> None:
        expected = [
            ("/", "text/html"),
            ("/index.html", "text/html"),
            ("/style.css", "text/css"),
            ("/app.js", "application/javascript"),
        ]
        for path, ctype in expected:
            status, body, hdrs = self._request("GET", path)
            self.assertEqual(status, 200)
            self.assertGreater(len(body), 100)
            self.assertIn(ctype, hdrs.get("Content-Type", ""))
            self.assertEqual(hdrs.get("X-Content-Type-Options"), "nosniff")
            self.assertEqual(hdrs.get("Cache-Control"), "no-store")

        # HEAD requests should return 200 with empty body
        for path in ("/", "/api/files"):
            status, body, _ = self._request("HEAD", path)
            self.assertEqual(status, 200)
            self.assertEqual(body, b"")

    def test_http_error_handling_matrix(self) -> None:
        # Invalid JSON syntax -> 400
        status, raw, _ = self._request(
            "POST",
            "/api/files",
            raw_body=b"{invalid json",
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(status, 400)
        self.assertIn("error", json.loads(raw.decode("utf-8")))

        # JSON array instead of object -> 400
        status, err_obj, _ = self._json("POST", "/api/files", json_body=["not-an-object"])
        self.assertEqual(status, 400)
        self.assertIn("error", err_obj)

        # Unknown routes across HTTP verbs -> 404
        for method, path, body in (
            ("GET", "/api/unknown", None),
            ("POST", "/api/unknown", {}),
            ("PUT", "/api/files/inbox.org/unknown", {"raw": "* x\n"}),
            ("PATCH", "/api/files/inbox.org/unknown", {"title": "x"}),
            ("DELETE", "/api/files/inbox.org/unknown", None),
        ):
            st, obj, _ = self._json(method, path, json_body=body)
            self.assertEqual(st, 404)
            self.assertIn("error", obj)

        # Missing required fields / unsupported action -> 400
        st, obj, _ = self._json("PUT", "/api/files/inbox.org/raw", json_body={})
        self.assertEqual(st, 400)

        st, obj, _ = self._json(
            "POST",
            "/api/files/inbox.org/nodes/n0/action",
            json_body={"action": "toggle_checklist"},
        )
        self.assertEqual(st, 400)

        st, obj, _ = self._json(
            "POST",
            "/api/files/inbox.org/nodes/n0/action",
            json_body={"action": "nonexistent_action"},
        )
        self.assertEqual(st, 400)

        # Missing file / missing node -> 404
        st, _, _ = self._json("GET", "/api/files/missing_file.org")
        self.assertEqual(st, 404)

        st, _, _ = self._json("PATCH", "/api/files/inbox.org/nodes/n999", json_body={"title": "x"})
        self.assertEqual(st, 404)

    def test_raw_editor_roundtrip_and_etag_conflict(self) -> None:
        st, doc, _ = self._json("GET", "/api/files/projects.org")
        self.assertEqual(st, 200)
        etag = doc["etag"]

        custom_org = (
            "#+TITLE: 自訂專案\n"
            "#+TODO: NEXT | DONE\n\n"
            "* NEXT [#A] 整合測試項目 :sit:\n"
            ":PROPERTIES:\n"
            ":Effort: 1:00\n"
            ":END:\n"
            "保留內容\n"
        )
        st, updated, _ = self._json(
            "PUT",
            "/api/files/projects.org/raw",
            json_body={"raw": custom_org, "etag": etag},
        )
        self.assertEqual(st, 200)
        self.assertEqual(updated["active_keywords"], ["NEXT"])
        self.assertEqual(updated["nodes"][0]["priority"], "A")
        self.assertEqual(updated["nodes"][0]["tags"], ["sit"])

        # Stale ETag must trigger 409 Conflict
        st, conflict, _ = self._json(
            "PUT",
            "/api/files/projects.org/raw",
            json_body={"raw": "* NEXT 覆寫失敗\n", "etag": etag},
        )
        self.assertEqual(st, 409)
        self.assertIn("error", conflict)

    def test_full_node_patch_and_structural_actions(self) -> None:
        st, created, _ = self._json(
            "POST",
            "/api/files",
            json_body={"name": "sit-ops", "title": "結構操作測試"},
        )
        self.assertEqual(st, 201)

        # Add sibling root B after n0
        st, doc, _ = self._json(
            "POST",
            "/api/files/sit-ops.org/nodes",
            json_body={"title": "項目 B", "todo": "TODO", "etag": created["etag"]},
        )
        self.assertEqual(st, 201)
        self.assertEqual([n["title"] for n in doc["nodes"]], ["新增的第一個項目", "項目 B"])

        # PATCH metadata: title, priority, tags, scheduled, deadline, todo->DONE->WAITING, body
        st, doc, _ = self._json(
            "PATCH",
            "/api/files/sit-ops.org/nodes/n1",
            json_body={
                "title": "項目 B 已更新",
                "priority": "A",
                "tags": ["ops", "qa"],
                "scheduled": "2026-12-06",
                "deadline": "2026-12-10",
                "body": "詳細備忘\n- [ ] 子項目",
                "todo": "DONE",
                "etag": doc["etag"],
            },
        )
        self.assertEqual(st, 200)
        n1 = doc["nodes"][1]
        self.assertEqual(n1["title"], "項目 B 已更新")
        self.assertEqual(n1["priority"], "A")
        self.assertEqual(n1["tags"], ["ops", "qa"])
        self.assertEqual(n1["scheduled"]["date"], "2026-12-06")
        self.assertEqual(n1["deadline"]["date"], "2026-12-10")
        self.assertIsNotNone(n1["closed"])

        # Revert to WAITING and clear deadline
        st, doc, _ = self._json(
            "PATCH",
            "/api/files/sit-ops.org/nodes/n1",
            json_body={"todo": "WAITING", "deadline": None, "etag": doc["etag"]},
        )
        self.assertEqual(st, 200)
        self.assertIsNone(doc["nodes"][1]["closed"])
        self.assertIsNone(doc["nodes"][1]["deadline"])

        # Demote n1 under n0, then promote back, then move_up above n0, then move_down
        st, doc, _ = self._json(
            "POST",
            "/api/files/sit-ops.org/nodes/n1/action",
            json_body={"action": "demote", "etag": doc["etag"]},
        )
        self.assertEqual(st, 200)
        self.assertEqual(doc["nodes"][1]["level"], 2)
        self.assertEqual(doc["nodes"][1]["parent_id"], "n0")

        st, doc, _ = self._json(
            "POST",
            "/api/files/sit-ops.org/nodes/n1/action",
            json_body={"action": "promote", "etag": doc["etag"]},
        )
        self.assertEqual(st, 200)
        self.assertEqual(doc["nodes"][1]["level"], 1)

        st, doc, _ = self._json(
            "POST",
            "/api/files/sit-ops.org/nodes/n1/action",
            json_body={"action": "move_up", "etag": doc["etag"]},
        )
        self.assertEqual(st, 200)
        self.assertEqual([n["title"] for n in doc["nodes"]], ["項目 B 已更新", "新增的第一個項目"])

        st, doc, _ = self._json(
            "POST",
            "/api/files/sit-ops.org/nodes/n0/action",
            json_body={"action": "move_down", "etag": doc["etag"]},
        )
        self.assertEqual(st, 200)
        self.assertEqual([n["title"] for n in doc["nodes"]], ["新增的第一個項目", "項目 B 已更新"])

    def test_cross_file_workflow_capture_agenda_search_refile_archive(self) -> None:
        today_str = dt.date.today().isoformat()
        st, cap_doc, _ = self._json(
            "POST",
            "/api/capture",
            json_body={
                "title": "SIT 跨流程任務",
                "todo": "TODO",
                "filename": "流程收件",
                "scheduled": today_str,
                "body": "搜尋關鍵碼 sit_token_777",
            },
        )
        self.assertEqual(st, 201)
        self.assertTrue(cap_doc["created_file"])
        src_file = cap_doc["filename"]
        self.assertEqual(src_file, "流程收件.org")

        # Appears in Agenda today & Search
        st, agenda, _ = self._json("GET", f"/api/agenda?date={today_str}")
        self.assertEqual(st, 200)
        hit = next((x for x in agenda["today"] if x["title"] == "SIT 跨流程任務"), None)
        self.assertIsNotNone(hit)
        self.assertEqual(hit["filename"], "流程收件.org")

        st, search_res, _ = self._json("GET", "/api/search?q=sit_token_777")
        self.assertEqual(st, 200)
        self.assertEqual(len(search_res["results"]), 1)

        # Refile to projects.org under n0
        st, ref_res, _ = self._json(
            "POST",
            f"/api/files/{urllib.parse.quote(src_file)}/nodes/n0/action",
            json_body={
                "action": "refile",
                "target_file": "projects.org",
                "target_parent_id": "n0",
                "etag": cap_doc["etag"],
            },
        )
        self.assertEqual(st, 200)
        moved_id = ref_res["refile"]["target_node_id"]

        # Agenda reflects new filename & outline_path
        st, agenda2, _ = self._json("GET", f"/api/agenda?date={today_str}")
        hit2 = next((x for x in agenda2["today"] if x["title"] == "SIT 跨流程任務"), None)
        self.assertIsNotNone(hit2)
        self.assertEqual(hit2["filename"], "projects.org")
        self.assertTrue(len(hit2["outline_path"]) >= 1)

        # Mark DONE -> excluded from Agenda, then archive -> preserved in archive.org
        st, proj_doc, _ = self._json("GET", "/api/files/projects.org")
        st, proj_doc, _ = self._json(
            "PATCH",
            f"/api/files/projects.org/nodes/{moved_id}",
            json_body={"todo": "DONE", "etag": proj_doc["etag"]},
        )
        self.assertEqual(st, 200)

        st, agenda3, _ = self._json("GET", f"/api/agenda?date={today_str}")
        self.assertFalse(any(x["title"] == "SIT 跨流程任務" for x in agenda3["today"]))

        st, _, _ = self._json(
            "POST",
            f"/api/files/projects.org/nodes/{moved_id}/action",
            json_body={"action": "archive", "etag": proj_doc["etag"]},
        )
        self.assertEqual(st, 200)
        st, arch_doc, _ = self._json("GET", "/api/files/archive.org")
        self.assertEqual(st, 200)
        self.assertTrue(any(n["title"] == "SIT 跨流程任務" for n in arch_doc["nodes"]))

    def test_asset_data_url_headers_and_errors(self) -> None:
        data_url = "data:image/png;base64," + base64.b64encode(TINY_PNG).decode("ascii")
        st, meta, _ = self._json(
            "POST",
            "/api/assets",
            json_body={"data_base64": data_url, "content_type": "image/png", "filename": "p.png"},
        )
        self.assertEqual(st, 201)

        st, raw, hdrs = self._request("GET", meta["url"])
        self.assertEqual(st, 200)
        self.assertEqual(raw, TINY_PNG)
        self.assertIn("max-age=86400", hdrs.get("Cache-Control", ""))

        # Invalid base64 -> 400
        st, _, _ = self._json(
            "POST",
            "/api/assets",
            json_body={"data_base64": "!!!not-base64!!!", "content_type": "image/png"},
        )
        self.assertEqual(st, 400)

        # Missing valid asset filename -> 404
        st, _, _ = self._request("GET", "/assets/missing_file_999.png")
        self.assertEqual(st, 404)

    def test_auto_port_increment_when_port_occupied(self) -> None:
        blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            blocker.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        blocker.bind(("127.0.0.1", 0))
        blocker.listen(1)
        occupied_port = blocker.getsockname()[1]

        alt_dir = self.data_dir / "autoport"
        srv = None
        try:
            srv = create_server(
                host="127.0.0.1",
                port=occupied_port,
                data_dir=alt_dir,
                auto_port=True,
            )
            _, actual_port = srv.server_address
            self.assertGreater(actual_port, occupied_port)
        finally:
            if srv is not None:
                srv.server_close()
            blocker.close()


if __name__ == "__main__":
    unittest.main()
