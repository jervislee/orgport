"""Multi-file UTF-8 atomic storage and image asset manager for OrgPort.

Zero external dependencies; Python 3.8+ standard library only.
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import os
import re
import tempfile
import threading
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from org_parser import (
    OrgDocument,
    add_node,
    build_agenda,
    document_to_dict,
    extract_for_archive,
    extract_subtree,
    format_timestamp,
    get_outline_path,
    get_subtree_range,
    insert_subtree,
    parse_org,
    refile_node_within_doc,
    search_documents,
    serialize_org,
)


class ValidationError(Exception):
    """Raised when user input or filenames fail validation."""


class NotFoundError(Exception):
    """Raised when a requested file, node, or asset does not exist."""


class ConflictError(Exception):
    """Raised when an ETag mismatch indicates concurrent or external modification."""


_ORG_FILENAME_RE = re.compile(r"^[\w\u4e00-\u9fff\u3400-\u4dbf\- ]+\.org$")
_ASSET_FILENAME_RE = re.compile(r"^[A-Za-z0-9_.\-]+$")
_WINDOWS_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}

ALLOWED_IMAGE_MIMES: Dict[str, str] = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/gif": ".gif",
    "image/webp": ".webp",
}

EXT_TO_MIME: Dict[str, str] = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
}

MAX_IMAGE_BYTES = 15 * 1024 * 1024
MAX_TOTAL_ASSETS_BYTES = 200 * 1024 * 1024


def compute_etag(text: str) -> str:
    """Return a short deterministic SHA-256 ETag for file contents."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _sanitize_header_title(raw_title: str) -> str:
    """Strip CR/LF from #+TITLE: values to prevent Org directive/node injection."""
    return re.sub(r"[\r\n]+", " ", raw_title).strip()


def _detect_image_format(data: bytes) -> Optional[str]:
    """Verify image magic bytes and return canonical extension (.png/.jpg/.gif/.webp)."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return ".gif"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    return None


def validate_org_filename(name: str) -> str:
    """Validate and return a safe .org filename (single path segment)."""
    if "\n" in name or "\r" in name:
        raise ValidationError("檔案名稱不可包含換行字元")
    cleaned = name.strip()
    if not cleaned:
        raise ValidationError("檔案名稱不可為空")
    if "/" in cleaned or "\\" in cleaned or ".." in cleaned:
        raise ValidationError("檔案名稱包含不允許的路徑字元")
    if not cleaned.lower().endswith(".org"):
        cleaned = f"{cleaned}.org"
    if not _ORG_FILENAME_RE.match(cleaned):
        raise ValidationError("檔名僅允許英數字、中文、空格、連字號與底線，並以 .org 結尾")
    stem = cleaned.split(".", 1)[0].strip().upper()
    if stem in _WINDOWS_RESERVED_NAMES:
        raise ValidationError("檔案名稱不可使用系統保留名稱")
    return cleaned


def validate_asset_filename(name: str) -> str:
    """Validate and return a safe image asset filename inside data/assets/."""
    cleaned = name.strip()
    if not cleaned or "/" in cleaned or "\\" in cleaned or ".." in cleaned:
        raise ValidationError("圖片檔名不合法")
    if not _ASSET_FILENAME_RE.match(cleaned):
        raise ValidationError("圖片檔名包含不允許的字元")
    ext = Path(cleaned).suffix.lower()
    if ext not in EXT_TO_MIME:
        raise ValidationError("不支援的圖片格式")
    return cleaned


def _atomic_write_bytes(target_path: Path, data: bytes) -> None:
    """Write bytes atomically in the target directory using os.replace()."""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(
        dir=str(target_path.parent),
        prefix=f".{target_path.name}.",
        suffix=".tmp",
    )
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, str(target_path))
    except Exception:
        try:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
        except OSError:
            pass
        raise


def _atomic_write_text(target_path: Path, text: str) -> None:
    """Write UTF-8 LF text atomically to disk."""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    _atomic_write_bytes(target_path, normalized.encode("utf-8"))


def _build_starter_files(today: Optional[_dt.date] = None) -> Dict[str, str]:
    """Generate starter .org files with dates anchored around today."""
    ref = today or _dt.date.today()
    yesterday_ts = format_timestamp((ref - _dt.timedelta(days=1)).isoformat())
    today_ts = format_timestamp(ref.isoformat())
    tomorrow_ts = format_timestamp((ref + _dt.timedelta(days=1)).isoformat())
    plus3_ts = format_timestamp((ref + _dt.timedelta(days=3)).isoformat())

    inbox = (
        "#+TITLE: Inbox 快速收件匣\n"
        "#+TODO: TODO WAITING | DONE\n\n"
        "* TODO 試試看用 OrgPort 管理日常大小事\n"
        f"SCHEDULED: {today_ts}\n"
        "這裡是你的快速收件匣（按 Ctrl+Shift+C 可隨時快速新增事項）。\n"
        "- [X] 解壓並啟動 OrgPort\n"
        "- [ ] 點擊左側的 TODO 狀態標籤切換成 WAITING 或 DONE\n"
        "- [ ] 編輯筆記時試著用 Ctrl+V 直接貼上截圖或拖曳圖片進來\n"
        "* WAITING 等待夥伴回覆下週會議時間 :work:\n"
        f"SCHEDULED: {tomorrow_ts}\n"
        "已寄出會議議程，等待對方確認時段。\n"
    )

    projects = (
        "#+TITLE: 進行中專案\n"
        "#+TODO: TODO WAITING | DONE\n\n"
        "* TODO [#A] 本週重點專案規劃 [1/3] :project:\n"
        f"DEADLINE: {plus3_ts}\n"
        "把複雜的大任務拆成多層樹狀結構，按 Tab 可以折疊或展開子項目。\n"
        "- [X] 建立專案目標與範圍\n"
        "- [ ] 整理參考資料 [[https://orgmode.org][Org-mode 官方文件]]\n"
        "- [ ] 完成第一版進度檢視\n"
        "** DONE 準備工作環境與資料夾\n"
        f"CLOSED: [{yesterday_ts[1:-1]} 09:30]\n"
        "所有資料都以純文字 .org 儲存，圖片存於 data/assets/，隨時可打包帶走。\n"
        "** TODO 檢查逾期提醒功能是否正常\n"
        f"DEADLINE: {yesterday_ts}\n"
        "這筆故意設為昨天到期，方便你在 Agenda 總覽看到「已逾期」提醒。\n"
    )

    personal = (
        "#+TITLE: 個人生活與學習\n"
        "#+TODO: TODO WAITING | DONE\n\n"
        "* TODO 整理每週閱讀與筆記清單 :life:\n"
        f"SCHEDULED: {today_ts}\n"
        "- [ ] 寫下本週 3 件小收穫\n"
        "- [ ] 運動 30 分鐘\n"
        "* 常用快捷鍵備忘（按 Ctrl+E 可切換原始 .org 文字）\n"
        "  - Tab：折疊/展開目前節點\n"
        "  - Alt+方向鍵：升級 / 降級 / 上下移動子樹\n"
        "  - Ctrl+K：跨檔快速搜尋\n"
        "  - Ctrl+Shift+C：Quick Capture 快速收件\n"
    )

    return {
        "inbox.org": inbox,
        "projects.org": projects,
        "personal.org": personal,
    }


class OrgStorage:
    """Thread-safe manager for .org files and image assets inside data_dir."""

    def __init__(self, data_dir: Path, seed_if_empty: bool = True) -> None:
        self.data_dir = Path(data_dir).resolve()
        self.assets_dir = self.data_dir / "assets"
        self._lock = threading.RLock()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.assets_dir.mkdir(parents=True, exist_ok=True)
        if seed_if_empty:
            self._seed_starter_files()

    def _seed_starter_files(self) -> None:
        with self._lock:
            existing = [p for p in self.data_dir.glob("*.org") if not p.is_symlink()]
            if not existing:
                for fname, content in _build_starter_files().items():
                    _atomic_write_text(self.data_dir / fname, content)

    def _is_safe_data_file(self, path: Path) -> bool:
        if path.is_symlink() or not path.is_file():
            return False
        try:
            return path.resolve().parent == self.data_dir
        except OSError:
            return False

    def _resolve_org_path(self, name: str) -> Tuple[str, Path]:
        safe_name = validate_org_filename(name)
        raw_target = self.data_dir / safe_name
        if raw_target.is_symlink():
            raise ValidationError("不允許存取符號連結檔案")
        target = raw_target.resolve()
        if target.parent != self.data_dir:
            raise ValidationError("不允許存取資料夾以外的路徑")
        return safe_name, target

    def _read_raw_text(self, path: Path) -> str:
        if not self._is_safe_data_file(path):
            raise NotFoundError(f"找不到檔案：{path.name}")
        return path.read_text(encoding="utf-8")

    def list_files(self) -> List[Dict[str, Any]]:
        """List all .org files with active TODO/WAITING counts."""
        with self._lock:
            files_info: List[Dict[str, Any]] = []
            for p in sorted(self.data_dir.glob("*.org"), key=lambda x: (x.name.lower() == "archive.org", x.name.lower())):
                if not self._is_safe_data_file(p):
                    continue
                try:
                    raw = p.read_text(encoding="utf-8")
                except OSError:
                    continue
                doc = parse_org(raw)
                todo_count = sum(1 for n in doc.nodes if n.todo in doc.active_keywords)
                done_count = sum(1 for n in doc.nodes if n.todo in doc.done_keywords)
                files_info.append(
                    {
                        "name": p.name,
                        "is_archive": p.name.lower() == "archive.org",
                        "node_count": len(doc.nodes),
                        "todo_count": todo_count,
                        "done_count": done_count,
                        "etag": compute_etag(raw),
                    }
                )
            return files_info

    def read_file(self, name: str) -> Dict[str, Any]:
        """Read and parse a single .org file."""
        with self._lock:
            safe_name, path = self._resolve_org_path(name)
            raw = self._read_raw_text(path)
            doc = parse_org(raw)
            payload = document_to_dict(doc, filename=safe_name)
            payload["raw"] = raw
            payload["etag"] = compute_etag(raw)
            return payload

    def create_file(self, name: str, title: Optional[str] = None) -> Dict[str, Any]:
        """Create a new .org file with standard header."""
        with self._lock:
            safe_name, path = self._resolve_org_path(name)
            if path.exists():
                raise ValidationError(f"檔案已存在：{safe_name}")
            display_title = _sanitize_header_title(title or safe_name[:-4]) or safe_name[:-4]
            starter = (
                f"#+TITLE: {display_title}\n"
                "#+TODO: TODO WAITING | DONE\n\n"
                f"* TODO 新增的第一個項目\n"
            )
            _atomic_write_text(path, starter)
            return self.read_file(safe_name)

    def delete_file(self, name: str) -> None:
        """Delete an .org file."""
        with self._lock:
            safe_name, path = self._resolve_org_path(name)
            if not path.is_file():
                raise NotFoundError(f"找不到檔案：{safe_name}")
            path.unlink()

    def write_raw(
        self, name: str, raw_text: str, expected_etag: Optional[str] = None
    ) -> Dict[str, Any]:
        """Overwrite an .org file with raw text after checking optional ETag."""
        with self._lock:
            safe_name, path = self._resolve_org_path(name)
            current_raw = self._read_raw_text(path)
            if expected_etag and compute_etag(current_raw) != expected_etag:
                raise ConflictError("檔案已在外部被修改，請先重新載入後再儲存")
            _atomic_write_text(path, raw_text)
            return self.read_file(safe_name)

    def mutate_file(
        self,
        name: str,
        mutator: Callable[[OrgDocument], Tuple[OrgDocument, Optional[str]]],
        expected_etag: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Apply a pure OrgDocument transformation and atomically save."""
        with self._lock:
            safe_name, path = self._resolve_org_path(name)
            current_raw = self._read_raw_text(path)
            if expected_etag and compute_etag(current_raw) != expected_etag:
                raise ConflictError("檔案已在外部被修改，請先重新載入後再操作")
            doc = parse_org(current_raw)
            try:
                updated_doc, active_id = mutator(doc)
            except KeyError as exc:
                raise NotFoundError(str(exc)) from exc
            except ValueError as exc:
                raise ValidationError(str(exc)) from exc
            new_raw = serialize_org(updated_doc)
            _atomic_write_text(path, new_raw)
            res = self.read_file(safe_name)
            res["active_node_id"] = active_id
            return res

    def archive_node(
        self,
        name: str,
        node_id: str,
        expected_etag: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Move a node subtree from source file into archive.org."""
        with self._lock:
            safe_name, src_path = self._resolve_org_path(name)
            if safe_name.lower() == "archive.org":
                raise ValidationError("此項目已經在 archive.org 中")
            current_raw = self._read_raw_text(src_path)
            if expected_etag and compute_etag(current_raw) != expected_etag:
                raise ConflictError("檔案已在外部被修改，請先重新載入後再封存")

            doc = parse_org(current_raw)
            try:
                updated_doc, archived_chunk = extract_for_archive(doc, node_id, safe_name)
            except KeyError as exc:
                raise NotFoundError(str(exc)) from exc

            _, archive_path = self._resolve_org_path("archive.org")
            if archive_path.is_file():
                existing_archive = archive_path.read_text(encoding="utf-8")
                if existing_archive and not existing_archive.endswith("\n"):
                    existing_archive += "\n"
                new_archive = existing_archive + archived_chunk
            else:
                new_archive = (
                    "#+TITLE: 已封存項目\n"
                    "#+TODO: TODO WAITING | DONE\n\n"
                    + archived_chunk
                )

            _atomic_write_text(archive_path, new_archive)
            _atomic_write_text(src_path, serialize_org(updated_doc))
            return self.read_file(safe_name)

    def capture(
        self,
        title: str,
        todo: str = "TODO",
        filename: str = "inbox.org",
        scheduled: Any = None,
        deadline: Any = None,
        body: str = "",
        file_title: Optional[str] = None,
        tags: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """Quick-capture a new entry into filename (creating it if needed)."""
        with self._lock:
            safe_name, path = self._resolve_org_path(filename)
            created_file = not path.is_file()

            def _apply(doc: OrgDocument) -> Tuple[OrgDocument, Optional[str]]:
                return add_node(
                    doc,
                    title=title,
                    todo=todo,
                    level=1,
                    scheduled=scheduled,
                    deadline=deadline,
                    body=body,
                    tags=tags,
                )

            if created_file:
                display_title = _sanitize_header_title(file_title or safe_name[:-4]) or safe_name[:-4]
                doc = parse_org(
                    f"#+TITLE: {display_title}\n"
                    "#+TODO: TODO WAITING | DONE\n\n"
                )
                try:
                    updated_doc, active_id = _apply(doc)
                except ValueError as exc:
                    raise ValidationError(str(exc)) from exc
                _atomic_write_text(path, serialize_org(updated_doc))
                res = self.read_file(safe_name)
                res["active_node_id"] = active_id
                res["created_file"] = True
                return res

            res = self.mutate_file(safe_name, _apply)
            res["created_file"] = False
            return res

    def list_refile_targets(
        self,
        source_file: Optional[str] = None,
        source_node_id: Optional[str] = None,
        exclude_archive: bool = True,
    ) -> List[Dict[str, Any]]:
        """List valid refile destinations (file top-levels and headings) across .org files."""
        with self._lock:
            safe_src: Optional[str] = None
            if source_file:
                safe_src = validate_org_filename(source_file)

            targets: List[Dict[str, Any]] = []
            for p in sorted(
                self.data_dir.glob("*.org"),
                key=lambda x: (x.name.lower() == "archive.org", x.name.lower()),
            ):
                if not self._is_safe_data_file(p):
                    continue
                if exclude_archive and p.name.lower() == "archive.org":
                    continue
                try:
                    raw = p.read_text(encoding="utf-8")
                except OSError:
                    continue
                doc = parse_org(raw)
                targets.append(
                    {
                        "filename": p.name,
                        "node_id": None,
                        "level": 0,
                        "title": p.name,
                        "todo": "",
                        "outline_path": [],
                        "display_path": f"{p.name}（頂層）",
                    }
                )

                excluded_indices: Set[int] = set()
                if safe_src is not None and safe_src.lower() == p.name.lower() and source_node_id:
                    for idx, node in enumerate(doc.nodes):
                        if node.id == source_node_id:
                            start, end = get_subtree_range(doc.nodes, idx)
                            excluded_indices = set(range(start, end))
                            break

                for idx, node in enumerate(doc.nodes):
                    if idx in excluded_indices:
                        continue
                    olpath = get_outline_path(doc.nodes, idx)
                    targets.append(
                        {
                            "filename": p.name,
                            "node_id": node.id,
                            "level": node.level,
                            "title": node.title,
                            "todo": node.todo,
                            "outline_path": olpath,
                            "display_path": " › ".join([p.name, *olpath, node.title]),
                        }
                    )
            return targets

    def refile_node(
        self,
        source_file: str,
        node_id: str,
        target_file: str,
        target_parent_id: Optional[str] = None,
        expected_etag: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Move a node subtree to another file or under another heading."""
        with self._lock:
            safe_src, src_path = self._resolve_org_path(source_file)
            safe_tgt, tgt_path = self._resolve_org_path(target_file)
            src_raw = self._read_raw_text(src_path)
            if expected_etag and compute_etag(src_raw) != expected_etag:
                raise ConflictError("檔案已在外部被修改，請先重新載入後再移動")

            src_doc = parse_org(src_raw)
            clean_parent_id = str(target_parent_id).strip() if target_parent_id else None
            is_same_file = (safe_src.lower() == safe_tgt.lower()) or (
                tgt_path.exists() and os.path.samefile(src_path, tgt_path)
            )

            if is_same_file:
                try:
                    updated_doc, moved_id = refile_node_within_doc(
                        src_doc, node_id, target_parent_id=clean_parent_id
                    )
                except KeyError as exc:
                    raise NotFoundError(str(exc)) from exc
                except ValueError as exc:
                    raise ValidationError(str(exc)) from exc

                _atomic_write_text(src_path, serialize_org(updated_doc))
                res = self.read_file(safe_src)
                res["active_node_id"] = moved_id
                res["refile"] = {
                    "target_file": src_path.name,
                    "target_node_id": moved_id,
                    "created_file": False,
                }
                return res

            try:
                updated_src_doc, subtree, next_src_active = extract_subtree(src_doc, node_id)
            except KeyError as exc:
                raise NotFoundError(str(exc)) from exc

            created_file = not tgt_path.is_file()
            if created_file:
                if clean_parent_id is not None:
                    raise ValidationError("新建立的檔案尚未包含指定父項目")
                tgt_doc = parse_org(
                    f"#+TITLE: {safe_tgt[:-4]}\n"
                    "#+TODO: TODO WAITING | DONE\n\n"
                )
            else:
                tgt_doc = parse_org(self._read_raw_text(tgt_path))

            try:
                updated_tgt_doc, moved_id = insert_subtree(
                    tgt_doc, subtree, target_parent_id=clean_parent_id
                )
            except KeyError as exc:
                raise NotFoundError(str(exc)) from exc
            except ValueError as exc:
                raise ValidationError(str(exc)) from exc

            # Write destination before removing from source for crash safety.
            _atomic_write_text(tgt_path, serialize_org(updated_tgt_doc))
            _atomic_write_text(src_path, serialize_org(updated_src_doc))
            res = self.read_file(safe_src)
            res["active_node_id"] = next_src_active
            res["refile"] = {
                "target_file": safe_tgt,
                "target_node_id": moved_id,
                "created_file": created_file,
            }
            return res

    def _load_all_docs(self) -> Dict[str, OrgDocument]:
        docs: Dict[str, OrgDocument] = {}
        for p in sorted(self.data_dir.glob("*.org")):
            if not self._is_safe_data_file(p):
                continue
            try:
                raw = p.read_text(encoding="utf-8")
            except OSError:
                continue
            docs[p.name] = parse_org(raw)
        return docs

    def get_agenda(self, date_str: Optional[str] = None) -> Dict[str, Any]:
        """Build cross-file Agenda view for optional reference YYYY-MM-DD."""
        with self._lock:
            ref_date: Optional[_dt.date] = None
            if date_str:
                try:
                    ref_date = _dt.date.fromisoformat(date_str.strip())
                except ValueError as exc:
                    raise ValidationError(f"日期格式錯誤：{date_str}") from exc
            docs = self._load_all_docs()
            return build_agenda(docs, today=ref_date)

    def list_tags(self, exclude_archive: bool = True) -> List[str]:
        """Return sorted unique tags across all safe .org files."""
        with self._lock:
            docs = self._load_all_docs()
            tags_set: Set[str] = set()
            for fname, doc in docs.items():
                if exclude_archive and fname.lower() == "archive.org":
                    continue
                for node in doc.nodes:
                    for tag in node.tags:
                        if tag:
                            tags_set.add(tag)
            return sorted(tags_set, key=lambda s: (s.lower(), s))

    def search(self, query: str) -> List[Dict[str, Any]]:
        """Full-text search across all .org files."""
        with self._lock:
            docs = self._load_all_docs()
            return search_documents(docs, query)

    def save_asset(
        self, data: bytes, content_type: str, original_filename: str = ""
    ) -> Dict[str, str]:
        """Validate and save an uploaded image into data/assets/."""
        if not data:
            raise ValidationError("圖片內容為空")
        if len(data) > MAX_IMAGE_BYTES:
            raise ValidationError("圖片大小超過 15 MB 上限")

        clean_mime = content_type.split(";", 1)[0].strip().lower()
        ext = ALLOWED_IMAGE_MIMES.get(clean_mime)
        if not ext and original_filename:
            cand_ext = Path(original_filename).suffix.lower()
            if cand_ext in EXT_TO_MIME:
                ext = ".jpg" if cand_ext == ".jpeg" else cand_ext
        if not ext:
            raise ValidationError(f"不支援的圖片類型：{content_type}")

        detected_ext = _detect_image_format(data)
        if not detected_ext:
            raise ValidationError("無效的圖片檔案內容（Magic Bytes 驗證失敗）")
        if detected_ext != ext:
            raise ValidationError("圖片實際格式與宣告的類型不符")

        ts = _dt.datetime.now().strftime("%Y%m%d_%H%M%S")
        rand_hex = uuid.uuid4().hex[:6]
        filename = f"img_{ts}_{rand_hex}{ext}"
        target = (self.assets_dir / filename).resolve()
        if target.parent != self.assets_dir.resolve():
            raise ValidationError("圖片儲存路徑不合法")

        with self._lock:
            total_bytes = sum(
                p.stat().st_size
                for p in self.assets_dir.iterdir()
                if p.is_file() and not p.is_symlink()
            )
            if total_bytes + len(data) > MAX_TOTAL_ASSETS_BYTES:
                raise ValidationError("圖片資產總儲存空間已達上限")
            _atomic_write_bytes(target, data)

        return {
            "filename": filename,
            "path": f"assets/{filename}",
            "url": f"/assets/{filename}",
            "org_link": f"[[file:assets/{filename}]]",
        }

    def get_asset_path(self, filename: str) -> Tuple[Path, str]:
        """Resolve an image asset path inside data/assets/ safely."""
        safe_name = validate_asset_filename(filename)
        raw_target = self.assets_dir / safe_name
        if raw_target.is_symlink():
            raise ValidationError("不允許存取符號連結圖片")
        target = raw_target.resolve()
        if target.parent != self.assets_dir.resolve() or not target.is_file():
            raise NotFoundError(f"找不到圖片：{safe_name}")
        mime = EXT_TO_MIME.get(target.suffix.lower(), "application/octet-stream")
        return target, mime
