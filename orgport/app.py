"""OrgPort — Portable zero-dependency Org-mode local web server.

Compatible with Python 3.8+ standard library only.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import json
import sys
import threading
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Optional, Tuple
from urllib.parse import parse_qs, unquote, urlparse

# Ensure sibling modules resolve cleanly regardless of current working directory.
BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from org_parser import (  # noqa: E402
    OrgDocument,
    add_node,
    delete_node,
    demote_node,
    move_node_down,
    move_node_up,
    promote_node,
    toggle_checklist_item,
    update_node,
)
from storage import (  # noqa: E402
    MAX_IMAGE_BYTES,
    ConflictError,
    NotFoundError,
    OrgStorage,
    ValidationError,
)

STATIC_DIR = BASE_DIR / "static"

_STATIC_FILES: Dict[str, Tuple[str, str]] = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "application/javascript; charset=utf-8"),
}


class OrgPortHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer carrying storage and static directory references."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        server_address: Tuple[str, int],
        storage: OrgStorage,
        static_dir: Path = STATIC_DIR,
    ) -> None:
        self.storage = storage
        self.static_dir = Path(static_dir)
        super().__init__(server_address, OrgPortHandler)


class OrgPortHandler(BaseHTTPRequestHandler):
    """HTTP request handler for static UI, image assets, and REST JSON API."""

    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        # Keep console output clean and quiet unless debugging.
        return

    @property
    def storage(self) -> OrgStorage:
        return self.server.storage  # type: ignore[attr-defined]

    def _send_bytes(
        self,
        status: int,
        data: bytes,
        content_type: str,
        cache_control: str = "no-store",
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", cache_control)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _send_json(self, status: int, payload: Any) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send_bytes(status, body, "application/json; charset=utf-8")

    def _read_raw_body(self, max_bytes: int = MAX_IMAGE_BYTES + 1024 * 1024) -> bytes:
        length_str = self.headers.get("Content-Length")
        if length_str is None:
            return b""
        try:
            length = int(length_str)
        except ValueError as exc:
            raise ValidationError("無效的 Content-Length") from exc
        if length < 0:
            raise ValidationError("無效的 Content-Length")
        if length > max_bytes:
            raise ValidationError("上傳內容過大")
        if length == 0:
            return b""
        return self.rfile.read(length)

    def _read_json_body(self) -> Dict[str, Any]:
        raw = self._read_raw_body(max_bytes=4 * 1024 * 1024)
        if not raw:
            return {}
        try:
            obj = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValidationError("無效的 JSON 請求內容") from exc
        if not isinstance(obj, dict):
            raise ValidationError("JSON 內容必須為物件")
        return obj

    def _handle_exception(self, exc: Exception) -> None:
        if isinstance(exc, ValidationError):
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
        elif isinstance(exc, NotFoundError):
            self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
        elif isinstance(exc, ConflictError):
            self._send_json(HTTPStatus.CONFLICT, {"error": str(exc)})
        else:
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": f"伺服器內部錯誤：{exc}"})

    def do_HEAD(self) -> None:
        self.do_GET()

    def do_GET(self) -> None:
        try:
            parsed = urlparse(self.path)
            path = parsed.path

            if path in _STATIC_FILES:
                rel_name, mime = _STATIC_FILES[path]
                file_path = self.server.static_dir / rel_name  # type: ignore[attr-defined]
                if not file_path.is_file():
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "Static file missing"})
                    return
                self._send_bytes(HTTPStatus.OK, file_path.read_bytes(), mime)
                return

            if path.startswith("/assets/"):
                asset_name = unquote(path[len("/assets/") :])
                asset_path, mime = self.storage.get_asset_path(asset_name)
                self._send_bytes(
                    HTTPStatus.OK,
                    asset_path.read_bytes(),
                    mime,
                    cache_control="private, max-age=86400",
                )
                return

            if path == "/api/files":
                self._send_json(HTTPStatus.OK, {"files": self.storage.list_files()})
                return

            if path.startswith("/api/files/"):
                rest = path[len("/api/files/") :]
                if "/" not in rest and rest:
                    fname = unquote(rest)
                    self._send_json(HTTPStatus.OK, self.storage.read_file(fname))
                    return

            if path == "/api/agenda":
                qs = parse_qs(parsed.query)
                date_str = qs.get("date", [None])[0]
                self._send_json(HTTPStatus.OK, self.storage.get_agenda(date_str))
                return

            if path == "/api/search":
                qs = parse_qs(parsed.query)
                query = qs.get("q", [""])[0]
                self._send_json(HTTPStatus.OK, {"results": self.storage.search(query)})
                return

            if path == "/api/refile-targets":
                qs = parse_qs(parsed.query)
                source_file = qs.get("source_file", [None])[0]
                source_node_id = qs.get("source_node_id", [None])[0]
                targets = self.storage.list_refile_targets(
                    source_file=source_file,
                    source_node_id=source_node_id,
                )
                self._send_json(HTTPStatus.OK, {"targets": targets})
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": "找不到路徑"})
        except Exception as exc:
            self._handle_exception(exc)

    def do_POST(self) -> None:
        try:
            parsed = urlparse(self.path)
            path = parsed.path

            if path == "/api/files":
                data = self._read_json_body()
                name = str(data.get("name") or "")
                title = data.get("title")
                created = self.storage.create_file(name, title=title)
                self._send_json(HTTPStatus.CREATED, created)
                return

            if path == "/api/capture":
                data = self._read_json_body()
                title = str(data.get("title") or "")
                todo = str(data.get("todo") if data.get("todo") is not None else "TODO")
                filename = str(data.get("filename") or "inbox.org")
                scheduled = data.get("scheduled")
                deadline = data.get("deadline")
                body = str(data.get("body") or "")
                file_title = data.get("file_title")
                res = self.storage.capture(
                    title=title,
                    todo=todo,
                    filename=filename,
                    scheduled=scheduled,
                    deadline=deadline,
                    body=body,
                    file_title=file_title,
                )
                self._send_json(HTTPStatus.CREATED, res)
                return

            if path == "/api/assets":
                ctype = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
                if ctype == "application/json":
                    data = self._read_json_body()
                    b64 = str(data.get("data_base64") or "")
                    if "," in b64 and b64.strip().startswith("data:"):
                        b64 = b64.split(",", 1)[1]
                    try:
                        img_bytes = base64.b64decode(b64, validate=True)
                    except (binascii.Error, ValueError) as exc:
                        raise ValidationError("無效的 Base64 圖片資料") from exc
                    img_ctype = str(data.get("content_type") or "image/png")
                    orig_name = str(data.get("filename") or "")
                else:
                    img_bytes = self._read_raw_body(max_bytes=MAX_IMAGE_BYTES + 1024)
                    img_ctype = ctype
                    orig_name = unquote(self.headers.get("X-Filename") or "")

                asset_info = self.storage.save_asset(img_bytes, img_ctype, orig_name)
                self._send_json(HTTPStatus.CREATED, asset_info)
                return

            # /api/files/<name>/nodes
            if path.startswith("/api/files/"):
                segments = [unquote(s) for s in path[len("/api/files/") :].split("/")]
                if len(segments) == 2 and segments[1] == "nodes":
                    fname = segments[0]
                    data = self._read_json_body()
                    etag = data.get("etag")
                    res = self.storage.mutate_file(
                        fname,
                        lambda doc: add_node(
                            doc,
                            title=str(data.get("title") or ""),
                            todo=str(data.get("todo") or ""),
                            level=int(data.get("level") or 1),
                            parent_id=data.get("parent_id"),
                            after_id=data.get("after_id"),
                            scheduled=data.get("scheduled"),
                            deadline=data.get("deadline"),
                            body=str(data.get("body") or ""),
                            tags=data.get("tags"),
                            priority=str(data.get("priority") or ""),
                        ),
                        expected_etag=etag,
                    )
                    self._send_json(HTTPStatus.CREATED, res)
                    return

                # /api/files/<name>/nodes/<id>/action
                if len(segments) == 4 and segments[1] == "nodes" and segments[3] == "action":
                    fname, _, node_id, _ = segments
                    data = self._read_json_body()
                    action = str(data.get("action") or "").strip()
                    etag = data.get("etag")

                    if action == "archive":
                        res = self.storage.archive_node(fname, node_id, expected_etag=etag)
                        self._send_json(HTTPStatus.OK, res)
                        return

                    if action == "refile":
                        target_file = str(data.get("target_file") or "")
                        target_parent_id = data.get("target_parent_id") or None
                        res = self.storage.refile_node(
                            fname,
                            node_id,
                            target_file=target_file,
                            target_parent_id=target_parent_id,
                            expected_etag=etag,
                        )
                        self._send_json(HTTPStatus.OK, res)
                        return

                    def _run_action(doc: OrgDocument) -> Tuple[OrgDocument, Optional[str]]:
                        if action == "promote":
                            return promote_node(doc, node_id)
                        if action == "demote":
                            return demote_node(doc, node_id)
                        if action == "move_up":
                            return move_node_up(doc, node_id)
                        if action == "move_down":
                            return move_node_down(doc, node_id)
                        if action == "toggle_checklist":
                            if "line_index" not in data:
                                raise ValidationError("缺少 line_index")
                            return toggle_checklist_item(doc, node_id, int(data["line_index"]))
                        raise ValidationError(f"不支援的操作：{action}")

                    res = self.storage.mutate_file(fname, _run_action, expected_etag=etag)
                    self._send_json(HTTPStatus.OK, res)
                    return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": "找不到路徑"})
        except Exception as exc:
            self._handle_exception(exc)

    def do_PUT(self) -> None:
        try:
            path = urlparse(self.path).path
            if path.startswith("/api/files/"):
                segments = [unquote(s) for s in path[len("/api/files/") :].split("/")]
                if len(segments) == 2 and segments[1] == "raw":
                    fname = segments[0]
                    data = self._read_json_body()
                    if "raw" not in data:
                        raise ValidationError("缺少 raw 內容")
                    res = self.storage.write_raw(
                        fname,
                        str(data["raw"]),
                        expected_etag=data.get("etag"),
                    )
                    self._send_json(HTTPStatus.OK, res)
                    return
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "找不到路徑"})
        except Exception as exc:
            self._handle_exception(exc)

    def do_PATCH(self) -> None:
        try:
            path = urlparse(self.path).path
            if path.startswith("/api/files/"):
                segments = [unquote(s) for s in path[len("/api/files/") :].split("/")]
                if len(segments) == 3 and segments[1] == "nodes":
                    fname, _, node_id = segments
                    data = self._read_json_body()
                    etag = data.get("etag")
                    fields = {k: v for k, v in data.items() if k != "etag"}
                    res = self.storage.mutate_file(
                        fname,
                        lambda doc: update_node(doc, node_id, fields),
                        expected_etag=etag,
                    )
                    self._send_json(HTTPStatus.OK, res)
                    return
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "找不到路徑"})
        except Exception as exc:
            self._handle_exception(exc)

    def do_DELETE(self) -> None:
        try:
            parsed = urlparse(self.path)
            path = parsed.path
            if path.startswith("/api/files/"):
                segments = [unquote(s) for s in path[len("/api/files/") :].split("/")]
                if len(segments) == 1 and segments[0]:
                    self.storage.delete_file(segments[0])
                    self._send_json(HTTPStatus.OK, {"deleted": segments[0]})
                    return
                if len(segments) == 3 and segments[1] == "nodes":
                    fname, _, node_id = segments
                    qs = parse_qs(parsed.query)
                    etag = qs.get("etag", [None])[0]
                    res = self.storage.mutate_file(
                        fname,
                        lambda doc: delete_node(doc, node_id),
                        expected_etag=etag,
                    )
                    self._send_json(HTTPStatus.OK, res)
                    return
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "找不到路徑"})
        except Exception as exc:
            self._handle_exception(exc)


def create_server(
    host: str = "127.0.0.1",
    port: int = 8765,
    data_dir: Optional[Path] = None,
    auto_port: bool = True,
) -> OrgPortHTTPServer:
    """Create and bind an OrgPortHTTPServer, searching upward if port is occupied."""
    resolved_data = Path(data_dir) if data_dir is not None else (BASE_DIR / "data")
    storage = OrgStorage(resolved_data)

    if port == 0 or not auto_port:
        return OrgPortHTTPServer((host, port), storage)

    last_err: Optional[OSError] = None
    for offset in range(50):
        candidate_port = port + offset
        try:
            return OrgPortHTTPServer((host, candidate_port), storage)
        except OSError as exc:
            last_err = exc
    raise last_err if last_err is not None else OSError("無法綁定連接埠")


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(description="OrgPort — Portable Org-mode 任務與筆記管理伺服器")
    parser.add_argument("--host", default="127.0.0.1", help="監聽位址（預設 127.0.0.1）")
    parser.add_argument("--port", type=int, default=8765, help="連接埠（預設 8765，被佔用自動遞增）")
    parser.add_argument("--data-dir", default=None, help="指定 .org 資料目錄（預設 ./data）")
    parser.add_argument("--no-browser", action="store_true", help="啟動後不自動開啟瀏覽器")
    args = parser.parse_args(argv)

    data_path = Path(args.data_dir) if args.data_dir else (BASE_DIR / "data")
    server = create_server(host=args.host, port=args.port, data_dir=data_path)
    actual_host, actual_port = server.server_address
    url = f"http://{actual_host}:{actual_port}/"

    print(f"OrgPort 已啟動：{url}")
    print(f"資料目錄：{data_path.resolve()}")
    print("按 Ctrl+C 可停止伺服器。")

    if not args.no_browser:
        timer = threading.Timer(0.4, webbrowser.open, args=[url])
        timer.daemon = True
        timer.start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n正在關閉 OrgPort...")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
