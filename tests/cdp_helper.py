"""Minimal zero-dependency Chrome DevTools Protocol (CDP) helper for headless browser E2E tests.

Uses only Python 3.8+ standard library (socket, struct, hashlib, base64, subprocess, json).
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
import socket
import struct
import subprocess
import tempfile
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

_VIRTUAL_KEY_CODES: Dict[str, int] = {
    "Backspace": 8,
    "Tab": 9,
    "Enter": 13,
    "Escape": 27,
    "Space": 32,
    "ArrowLeft": 37,
    "ArrowUp": 38,
    "ArrowRight": 39,
    "ArrowDown": 40,
    "Delete": 46,
}


def find_chromium_binary() -> Optional[str]:
    """Locate an installed Chromium-based browser (Edge/Chrome) for headless E2E."""
    env_path = os.environ.get("ORGPORT_BROWSER", "").strip()
    if env_path and Path(env_path).is_file():
        return env_path

    candidates = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    ]
    for path_str in candidates:
        if Path(path_str).is_file():
            return path_str

    for cmd in ("msedge", "chrome", "google-chrome", "chromium", "chromium-browser"):
        found = shutil.which(cmd)
        if found:
            return found
    return None


class _CDPWebSocket:
    """Minimal RFC 6455 WebSocket client for talking to local Chromium DevTools."""

    def __init__(self, ws_url: str, on_event: Optional[Callable[[Dict[str, Any]], None]] = None) -> None:
        parsed = urllib.parse.urlparse(ws_url)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or 80
        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"

        self._sock = socket.create_connection((host, port), timeout=10.0)
        self._sock.settimeout(10.0)
        self._buf = bytearray()
        self._next_id = 1
        self._on_event = on_event

        raw_key = base64.b64encode(os.urandom(16)).decode("ascii")
        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {raw_key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        )
        self._sock.sendall(req.encode("ascii"))

        while b"\r\n\r\n" not in self._buf:
            chunk = self._sock.recv(4096)
            if not chunk:
                raise ConnectionError("WebSocket handshake closed unexpectedly")
            self._buf.extend(chunk)

        hdr_end = self._buf.index(b"\r\n\r\n")
        header_bytes = bytes(self._buf[:hdr_end])
        del self._buf[: hdr_end + 4]

        header_text = header_bytes.decode("latin1")
        if " 101 " not in header_text.splitlines()[0]:
            raise ConnectionError(f"WebSocket upgrade rejected: {header_text}")

        expected_accept = base64.b64encode(
            hashlib.sha1((raw_key + _WS_GUID).encode("ascii")).digest()
        ).decode("ascii")
        if expected_accept not in header_text:
            raise ConnectionError("Invalid Sec-WebSocket-Accept from CDP server")

    def _recv_exact(self, n: int) -> bytes:
        while len(self._buf) < n:
            chunk = self._sock.recv(65536)
            if not chunk:
                raise ConnectionError("CDP WebSocket disconnected")
            self._buf.extend(chunk)
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def _send_frame(self, opcode: int, payload: bytes) -> None:
        mask_key = os.urandom(4)
        length = len(payload)
        header = bytearray([0x80 | (opcode & 0x0F)])
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", length))
        header.extend(mask_key)
        masked = bytes(b ^ mask_key[i % 4] for i, b in enumerate(payload))
        self._sock.sendall(bytes(header) + masked)

    def _recv_message(self) -> str:
        fragments: List[bytes] = []
        while True:
            b1, b2 = self._recv_exact(2)
            fin = bool(b1 & 0x80)
            opcode = b1 & 0x0F
            masked = bool(b2 & 0x80)
            length = b2 & 0x7F
            if length == 126:
                length = struct.unpack("!H", self._recv_exact(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", self._recv_exact(8))[0]
            mask_key = self._recv_exact(4) if masked else b""
            payload = self._recv_exact(length)
            if masked:
                payload = bytes(b ^ mask_key[i % 4] for i, b in enumerate(payload))

            if opcode == 0x8:  # Close
                raise ConnectionError("CDP WebSocket closed by browser")
            if opcode == 0x9:  # Ping -> reply Pong
                self._send_frame(0xA, payload)
                continue
            if opcode == 0xA:  # Pong
                continue

            fragments.append(payload)
            if fin:
                return b"".join(fragments).decode("utf-8")

    def call(self, method: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        req_id = self._next_id
        self._next_id += 1
        msg = json.dumps({"id": req_id, "method": method, "params": params or {}})
        self._send_frame(0x1, msg.encode("utf-8"))

        while True:
            raw = self._recv_message()
            data = json.loads(raw)
            if data.get("id") == req_id:
                if "error" in data:
                    raise RuntimeError(f"CDP error for {method}: {data['error']}")
                return data.get("result", {})
            if self._on_event and "method" in data:
                self._on_event(data)

    def close(self) -> None:
        try:
            self._send_frame(0x8, b"")
        except OSError:
            pass
        try:
            self._sock.close()
        except OSError:
            pass


class HeadlessBrowser:
    """Context manager controlling a headless Chromium/Edge instance over CDP."""

    def __init__(self, binary_path: Optional[str] = None) -> None:
        self.binary_path = binary_path or find_chromium_binary()
        if not self.binary_path:
            raise RuntimeError("找不到可用的 Edge 或 Chrome 瀏覽器")
        self._profile_dir: Optional[Path] = None
        self._proc: Optional[subprocess.Popen] = None
        self._ws: Optional[_CDPWebSocket] = None
        self.console_errors: List[str] = []
        self.page_exceptions: List[str] = []

    def __enter__(self) -> "HeadlessBrowser":
        self.start()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def _handle_event(self, evt: Dict[str, Any]) -> None:
        method = evt.get("method")
        params = evt.get("params") or {}
        if method == "Runtime.consoleAPICalled" and params.get("type") == "error":
            args = [str(a.get("value") or a.get("description") or "") for a in params.get("args", [])]
            self.console_errors.append(" ".join(args))
        elif method == "Runtime.exceptionThrown":
            details = params.get("exceptionDetails") or {}
            text = details.get("text") or "Uncaught exception"
            exc_obj = details.get("exception") or {}
            desc = exc_obj.get("description") or exc_obj.get("value") or ""
            self.page_exceptions.append(f"{text}: {desc}".strip(": "))

    def start(self) -> None:
        self._profile_dir = Path(tempfile.mkdtemp(prefix="orgport_cdp_"))
        cmd = [
            self.binary_path,
            "--headless=new",
            "--remote-debugging-port=0",
            f"--user-data-dir={self._profile_dir}",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-gpu",
            "--disable-extensions",
            "--window-size=1280,900",
            "about:blank",
        ]
        self._proc = subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

        port_file = self._profile_dir / "DevToolsActivePort"
        deadline = time.monotonic() + 10.0
        cdp_port: Optional[int] = None
        while time.monotonic() < deadline:
            if self._proc.poll() is not None:
                raise RuntimeError(f"Headless 瀏覽器提早結束 (code={self._proc.returncode})")
            if port_file.is_file():
                lines = port_file.read_text(encoding="utf-8", errors="replace").splitlines()
                if lines and lines[0].strip().isdigit():
                    cdp_port = int(lines[0].strip())
                    break
            time.sleep(0.08)

        if cdp_port is None:
            raise TimeoutError("等待 DevToolsActivePort 逾時")

        page_ws_url: Optional[str] = None
        while time.monotonic() < deadline:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{cdp_port}/json/list", timeout=2) as resp:
                    targets = json.loads(resp.read().decode("utf-8"))
                page_target = next((t for t in targets if t.get("type") == "page"), None)
                if page_target and page_target.get("webSocketDebuggerUrl"):
                    page_ws_url = page_target["webSocketDebuggerUrl"]
                    break
            except Exception:
                time.sleep(0.08)

        if not page_ws_url:
            raise TimeoutError("無法取得瀏覽器頁面 DevTools WebSocket 位址")

        self._ws = _CDPWebSocket(page_ws_url, on_event=self._handle_event)
        self._ws.call("Page.enable")
        self._ws.call("Runtime.enable")

    def clear_errors(self) -> None:
        self.console_errors.clear()
        self.page_exceptions.clear()

    def navigate(self, url: str) -> None:
        assert self._ws is not None
        self._ws.call("Page.navigate", {"url": url})
        self.wait_for('document.readyState === "complete"', timeout=8.0)

    def eval(self, expression: str) -> Any:
        assert self._ws is not None
        res = self._ws.call(
            "Runtime.evaluate",
            {
                "expression": expression,
                "returnByValue": True,
                "awaitPromise": True,
            },
        )
        if "exceptionDetails" in res:
            details = res["exceptionDetails"]
            raise RuntimeError(f"JS evaluation error: {details}")
        result_obj = res.get("result", {})
        return result_obj.get("value")

    def wait_for(self, js_predicate: str, timeout: float = 6.0, interval: float = 0.05) -> Any:
        deadline = time.monotonic() + timeout
        last_val = None
        while time.monotonic() < deadline:
            last_val = self.eval(js_predicate)
            if last_val:
                return last_val
            time.sleep(interval)
        raise TimeoutError(f"等待頁面條件逾時：{js_predicate} (last={last_val!r})")

    def press_key(
        self,
        key: str,
        code: Optional[str] = None,
        ctrl: bool = False,
        shift: bool = False,
        alt: bool = False,
    ) -> None:
        assert self._ws is not None
        modifiers = (1 if alt else 0) | (2 if ctrl else 0) | (8 if shift else 0)

        if code is None:
            if len(key) == 1 and key.isalpha():
                code = f"Key{key.upper()}"
            elif len(key) == 1 and key.isdigit():
                code = f"Digit{key}"
            else:
                code = key

        vk = _VIRTUAL_KEY_CODES.get(key)
        if vk is None and len(key) == 1:
            vk = ord(key.upper())
        if vk is None:
            vk = 0

        text = ""
        if not ctrl and not alt:
            if key == "Enter":
                text = "\r"
            elif len(key) == 1:
                text = key

        down_params: Dict[str, Any] = {
            "type": "keyDown",
            "key": key,
            "code": code,
            "windowsVirtualKeyCode": vk,
            "nativeVirtualKeyCode": vk,
            "modifiers": modifiers,
        }
        if text:
            down_params["text"] = text
            down_params["unmodifiedText"] = text

        self._ws.call("Input.dispatchKeyEvent", down_params)
        self._ws.call(
            "Input.dispatchKeyEvent",
            {
                "type": "keyUp",
                "key": key,
                "code": code,
                "windowsVirtualKeyCode": vk,
                "nativeVirtualKeyCode": vk,
                "modifiers": modifiers,
            },
        )

    def type_text(self, text: str) -> None:
        assert self._ws is not None
        self._ws.call("Input.insertText", {"text": text})

    def close(self) -> None:
        if self._ws is not None:
            self._ws.close()
            self._ws = None
        if self._proc is not None:
            if self._proc.poll() is None:
                self._proc.terminate()
                try:
                    self._proc.wait(timeout=4)
                except subprocess.TimeoutExpired:
                    self._proc.kill()
                    self._proc.wait(timeout=2)
            self._proc = None
        if self._profile_dir is not None:
            time.sleep(0.1)
            shutil.rmtree(self._profile_dir, ignore_errors=True)
            self._profile_dir = None
