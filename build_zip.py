"""Zero-dependency packager that builds dist/orgport-portable.zip."""

from __future__ import annotations

import os
import sys
import zipfile
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent
APP_DIR = ROOT_DIR / "orgport"
DIST_DIR = ROOT_DIR / "dist"
OUTPUT_ZIP = DIST_DIR / "orgport-portable.zip"

# Ensure starter .org files exist inside orgport/data before packaging
sys.path.insert(0, str(APP_DIR))
from storage import OrgStorage  # noqa: E402

SKIP_DIR_NAMES = {"__pycache__", ".pytest_cache", ".mypy_cache"}
SKIP_FILE_SUFFIXES = {".pyc", ".pyo"}
SKIP_FILE_NAMES = {".DS_Store", "Thumbs.db"}


def build_portable_zip() -> Path:
    if not APP_DIR.is_dir():
        raise FileNotFoundError(f"找不到應用程式目錄：{APP_DIR}")

    # Seed starter files if data/ is currently empty
    OrgStorage(APP_DIR / "data", seed_if_empty=True)

    DIST_DIR.mkdir(parents=True, exist_ok=True)
    if OUTPUT_ZIP.exists():
        OUTPUT_ZIP.unlink()

    with zipfile.ZipFile(OUTPUT_ZIP, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for dirpath, dirnames, filenames in os.walk(APP_DIR):
            dirnames[:] = [d for d in sorted(dirnames) if d not in SKIP_DIR_NAMES]
            current = Path(dirpath)

            # Ensure empty directories such as data/assets/ are also created in the zip
            rel_dir = current.relative_to(ROOT_DIR)
            if not filenames and not dirnames:
                dir_info = zipfile.ZipInfo(rel_dir.as_posix().rstrip("/") + "/")
                zf.writestr(dir_info, b"")

            for fname in sorted(filenames):
                if fname in SKIP_FILE_NAMES or Path(fname).suffix.lower() in SKIP_FILE_SUFFIXES:
                    continue
                full_path = current / fname
                arcname = full_path.relative_to(ROOT_DIR).as_posix()
                data = full_path.read_bytes()

                zinfo = zipfile.ZipInfo(arcname)
                zinfo.compress_type = zipfile.ZIP_DEFLATED
                if fname == "start.sh":
                    # Preserve POSIX executable bit (0o755)
                    zinfo.external_attr = (0o100755 & 0xFFFF) << 16
                else:
                    zinfo.external_attr = (0o100644 & 0xFFFF) << 16
                zf.writestr(zinfo, data)

    return OUTPUT_ZIP


if __name__ == "__main__":
    zip_path = build_portable_zip()
    size_kb = zip_path.stat().st_size / 1024
    print(f"已產生 Portable ZIP：{zip_path} ({size_kb:.1f} KB)")
