"""Zero-dependency packager that builds dist/orgport-portable.zip."""

from __future__ import annotations

import argparse
import os
import sys
import zipfile
from pathlib import Path
from typing import Optional

ROOT_DIR = Path(__file__).resolve().parent
APP_DIR = ROOT_DIR / "orgport"
DIST_DIR = ROOT_DIR / "dist"
OUTPUT_ZIP = DIST_DIR / "orgport-portable.zip"

sys.path.insert(0, str(APP_DIR))
from storage import OrgStorage, _build_starter_files  # noqa: E402

SKIP_DIR_NAMES = {"__pycache__", ".pytest_cache", ".mypy_cache"}
SKIP_FILE_SUFFIXES = {".pyc", ".pyo"}
SKIP_FILE_NAMES = {".DS_Store", "Thumbs.db"}


def _write_zip_file(zf: zipfile.ZipFile, arcname: str, data: bytes, mode: int = 0o100644) -> None:
    zinfo = zipfile.ZipInfo(arcname)
    zinfo.compress_type = zipfile.ZIP_DEFLATED
    zinfo.external_attr = (mode & 0xFFFF) << 16
    zf.writestr(zinfo, data)


def build_portable_zip(
    output_zip: Optional[Path] = None,
    include_personal_data: bool = False,
) -> Path:
    if not APP_DIR.is_dir():
        raise FileNotFoundError(f"找不到應用程式目錄：{APP_DIR}")

    target_zip = Path(output_zip) if output_zip is not None else OUTPUT_ZIP

    if include_personal_data:
        # Ensure starter .org files exist inside orgport/data before packaging
        OrgStorage(APP_DIR / "data", seed_if_empty=True)

    target_zip.parent.mkdir(parents=True, exist_ok=True)
    if target_zip.exists():
        target_zip.unlink()

    with zipfile.ZipFile(target_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for dirpath, dirnames, filenames in os.walk(APP_DIR, followlinks=False):
            current = Path(dirpath)
            dirnames[:] = [
                d
                for d in sorted(dirnames)
                if d not in SKIP_DIR_NAMES
                and not (current / d).is_symlink()
                and (include_personal_data or not (current == APP_DIR and d == "data"))
            ]

            # Ensure empty directories such as data/assets/ are also created in the zip
            rel_dir = current.relative_to(ROOT_DIR)
            if not filenames and not dirnames:
                dir_info = zipfile.ZipInfo(rel_dir.as_posix().rstrip("/") + "/")
                zf.writestr(dir_info, b"")

            for fname in sorted(filenames):
                if fname in SKIP_FILE_NAMES or Path(fname).suffix.lower() in SKIP_FILE_SUFFIXES:
                    continue
                full_path = current / fname
                if full_path.is_symlink():
                    continue
                arcname = full_path.relative_to(ROOT_DIR).as_posix()
                data = full_path.read_bytes()
                mode = 0o100755 if fname == "start.sh" else 0o100644
                _write_zip_file(zf, arcname, data, mode=mode)

        if not include_personal_data:
            data_prefix = (APP_DIR.relative_to(ROOT_DIR) / "data").as_posix().rstrip("/")
            zf.writestr(zipfile.ZipInfo(f"{data_prefix}/assets/"), b"")
            for fname, content in sorted(_build_starter_files().items()):
                normalized = content.replace("\r\n", "\n").replace("\r", "\n").encode("utf-8")
                _write_zip_file(zf, f"{data_prefix}/{fname}", normalized)

    return target_zip


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(description="建立 OrgPort Portable ZIP 安裝包")
    parser.add_argument(
        "--include-data",
        action="store_true",
        help="連同 orgport/data/ 中的現有個人筆記與圖片一起打包（預設僅打包乾淨範本）",
    )
    args = parser.parse_args(argv)
    zip_path = build_portable_zip(include_personal_data=args.include_data)
    size_kb = zip_path.stat().st_size / 1024
    print(f"已產生 Portable ZIP：{zip_path} ({size_kb:.1f} KB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
