"""End-to-End (E2E) tests for the portable ZIP distribution and subprocess launcher."""

from __future__ import annotations

import base64
import json
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from build_zip import build_portable_zip  # noqa: E402

TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII="
)


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class TestPortableE2E(unittest.TestCase):
    def test_portable_zip_structure_line_endings_and_permissions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            zip_path = Path(tmp) / "test-portable.zip"
            built = build_portable_zip(output_zip=zip_path)
            self.assertEqual(built, zip_path)
            self.assertTrue(zip_path.is_file())

            with zipfile.ZipFile(zip_path, "r") as zf:
                names = set(zf.namelist())
                required = {
                    "orgport/app.py",
                    "orgport/org_parser.py",
                    "orgport/storage.py",
                    "orgport/start.bat",
                    "orgport/start.sh",
                    "orgport/README.md",
                    "orgport/static/index.html",
                    "orgport/static/style.css",
                    "orgport/static/app.js",
                }
                for req in required:
                    self.assertIn(req, names, f"ZIP 缺少必要檔案：{req}")

                # Ensure compiled Python caches are excluded
                self.assertFalse(any("__pycache__" in n or n.endswith(".pyc") for n in names))

                # Verify start.bat is pure ASCII with CRLF only
                bat_bytes = zf.read("orgport/start.bat")
                bat_bytes.decode("ascii")
                self.assertIn(b"\r\n", bat_bytes)
                self.assertNotIn(b"\n", bat_bytes.replace(b"\r\n", b""))

                # Verify start.sh is LF only and executable bit 0o755 is set
                sh_bytes = zf.read("orgport/start.sh")
                self.assertNotIn(b"\r", sh_bytes)
                sh_info = zf.getinfo("orgport/start.sh")
                unix_mode = (sh_info.external_attr >> 16) & 0o777
                self.assertEqual(unix_mode, 0o755)

    def test_extracted_zip_subprocess_full_lifecycle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            zip_path = tmp_path / "portable.zip"
            extract_dir = tmp_path / "extracted"
            data_dir = tmp_path / "clean_data"

            build_portable_zip(output_zip=zip_path)
            with zipfile.ZipFile(zip_path, "r") as zf:
                zf.extractall(extract_dir)

            port = _pick_free_port()
            app_script = extract_dir / "orgport" / "app.py"
            proc = subprocess.Popen(
                [
                    sys.executable,
                    str(app_script),
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(port),
                    "--data-dir",
                    str(data_dir),
                    "--no-browser",
                ],
                cwd=str(extract_dir / "orgport"),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )

            base_url = f"http://127.0.0.1:{port}"
            try:
                # Poll until HTTP server accepts connections
                deadline = time.monotonic() + 8.0
                ready = False
                while time.monotonic() < deadline:
                    if proc.poll() is not None:
                        out, err = proc.communicate(timeout=2)
                        self.fail(
                            f"子行程提早結束 (code={proc.returncode}): {out!r} / {err!r}"
                        )
                    try:
                        with urllib.request.urlopen(f"{base_url}/api/files", timeout=1) as resp:
                            if resp.status == 200:
                                ready = True
                                break
                    except Exception:
                        time.sleep(0.1)

                self.assertTrue(ready, "解壓後的 OrgPort 伺服器在 8 秒內未就緒")

                # Verify clean data_dir seeded starter files
                with urllib.request.urlopen(f"{base_url}/api/files", timeout=3) as resp:
                    files_payload = json.loads(resp.read().decode("utf-8"))
                names = {f["name"] for f in files_payload["files"]}
                self.assertEqual(names, {"inbox.org", "projects.org", "personal.org"})

                # Quick capture into a new file
                cap_req = urllib.request.Request(
                    f"{base_url}/api/capture",
                    data=json.dumps(
                        {
                            "title": "解壓版 E2E 任務",
                            "todo": "TODO",
                            "filename": "e2e_target",
                            "body": "e2e_marker_abc",
                        }
                    ).encode("utf-8"),
                    headers={"Content-Type": "application/json", "X-OrgPort-Client": "1"},
                    method="POST",
                )
                with urllib.request.urlopen(cap_req, timeout=3) as resp:
                    self.assertEqual(resp.status, 201)
                    cap_res = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(cap_res["created_file"])
                self.assertEqual(cap_res["filename"], "e2e_target.org")

                # Upload image & verify byte-identical download
                img_req = urllib.request.Request(
                    f"{base_url}/api/assets",
                    data=TINY_PNG,
                    headers={
                        "Content-Type": "image/png",
                        "X-Filename": "e2e.png",
                        "X-OrgPort-Client": "1",
                    },
                    method="POST",
                )
                with urllib.request.urlopen(img_req, timeout=3) as resp:
                    self.assertEqual(resp.status, 201)
                    asset = json.loads(resp.read().decode("utf-8"))
                with urllib.request.urlopen(f"{base_url}{asset['url']}", timeout=3) as resp:
                    self.assertEqual(resp.read(), TINY_PNG)

                # Refile captured node to projects.org and verify search finds it there
                refile_req = urllib.request.Request(
                    f"{base_url}/api/files/e2e_target.org/nodes/n0/action",
                    data=json.dumps(
                        {
                            "action": "refile",
                            "target_file": "projects.org",
                            "etag": cap_res["etag"],
                        }
                    ).encode("utf-8"),
                    headers={"Content-Type": "application/json", "X-OrgPort-Client": "1"},
                    method="POST",
                )
                with urllib.request.urlopen(refile_req, timeout=3) as resp:
                    self.assertEqual(resp.status, 200)

                with urllib.request.urlopen(
                    f"{base_url}/api/search?q=e2e_marker_abc", timeout=3
                ) as resp:
                    hits = json.loads(resp.read().decode("utf-8"))["results"]
                self.assertEqual(len(hits), 1)
                self.assertEqual(hits[0]["filename"], "projects.org")
            finally:
                proc.terminate()
                try:
                    proc.wait(timeout=4)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=2)
                if proc.stdout:
                    proc.stdout.close()
                if proc.stderr:
                    proc.stderr.close()

    @unittest.skipUnless(sys.platform == "win32", "Windows launcher test only")
    def test_windows_start_bat_help_launcher(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            zip_path = tmp_path / "win.zip"
            extract_dir = tmp_path / "win_ext"
            build_portable_zip(output_zip=zip_path)
            with zipfile.ZipFile(zip_path, "r") as zf:
                zf.extractall(extract_dir)

            bat_path = extract_dir / "orgport" / "start.bat"
            completed = subprocess.run(
                ["cmd", "/c", str(bat_path), "--help"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=10,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertIn("--data-dir", completed.stdout)


if __name__ == "__main__":
    unittest.main()
