"""Unit tests for orgport/storage.py."""

from __future__ import annotations

import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "orgport"))

import storage as storage_mod  # noqa: E402
from storage import (  # noqa: E402
    ConflictError,
    NotFoundError,
    OrgStorage,
    ValidationError,
    validate_asset_filename,
    validate_org_filename,
)

TINY_JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"


class TestOrgStorageUnit(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.tmp_dir.name)

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def test_validate_org_and_asset_filenames(self) -> None:
        self.assertEqual(validate_org_filename("notes"), "notes.org")
        self.assertEqual(validate_org_filename("  學習 筆記-1_a.org  "), "學習 筆記-1_a.org")
        self.assertEqual(validate_asset_filename("img_20261205_010203_abcdef.webp"), "img_20261205_010203_abcdef.webp")

        for bad_org in ("", "   ", "../evil.org", "sub/a.org", "sub\\a.org", "bad?name.org", "UPPER.ORG"):
            with self.assertRaises(ValidationError):
                validate_org_filename(bad_org)

        for bad_asset in ("", "../a.png", "a/b.png", "bad name.png", "vector.svg", "page.html"):
            with self.assertRaises(ValidationError):
                validate_asset_filename(bad_asset)

    def test_seeding_behavior_and_file_lifecycle(self) -> None:
        # seed_if_empty=False creates directories without seeding files
        empty_store = OrgStorage(self.data_dir / "empty", seed_if_empty=False)
        self.assertEqual(empty_store.list_files(), [])

        # seed_if_empty=True creates starter files with LF endings
        store = OrgStorage(self.data_dir / "seeded", seed_if_empty=True)
        names = [f["name"] for f in store.list_files()]
        self.assertEqual(sorted(names), ["inbox.org", "personal.org", "projects.org"])
        raw_inbox = (self.data_dir / "seeded" / "inbox.org").read_bytes()
        self.assertNotIn(b"\r", raw_inbox)

        # Re-initializing on non-empty dir must never overwrite user content
        custom_path = self.data_dir / "seeded" / "inbox.org"
        custom_path.write_text("#+TITLE: Custom\n* TODO 保留我的資料\n", encoding="utf-8")
        store_again = OrgStorage(self.data_dir / "seeded", seed_if_empty=True)
        self.assertIn("保留我的資料", store_again.read_file("inbox.org")["raw"])

        # create_file duplicate and delete_file missing
        store.create_file("extra", title="額外檔")
        with self.assertRaises(ValidationError):
            store.create_file("extra.org")
        store.delete_file("extra.org")
        with self.assertRaises(NotFoundError):
            store.delete_file("extra.org")

    def test_write_raw_etag_and_archive_edge_cases(self) -> None:
        store = OrgStorage(self.data_dir, seed_if_empty=False)
        store.create_file("work.org")
        doc = store.read_file("work.org")

        updated = store.write_raw(
            "work.org",
            "#+TITLE: Work\r\n* TODO 第一筆\r\n* TODO 第二筆\r\n",
            expected_etag=doc["etag"],
        )
        self.assertNotIn("\r", updated["raw"])
        self.assertEqual(len(updated["nodes"]), 2)

        # Stale etag fails with ConflictError
        with self.assertRaises(ConflictError):
            store.write_raw("work.org", "* TODO 覆蓋\n", expected_etag=doc["etag"])

        # Pre-seed archive.org WITHOUT trailing newline
        (self.data_dir / "archive.org").write_text("#+TITLE: Archive\n* DONE 舊項", encoding="utf-8")
        res = store.archive_node("work.org", "n0", expected_etag=updated["etag"])
        self.assertEqual([n["title"] for n in res["nodes"]], ["第二筆"])
        archive_text = (self.data_dir / "archive.org").read_text(encoding="utf-8")
        self.assertIn("* DONE 舊項\n* TODO 第一筆\n", archive_text)

        # Archiving from archive.org itself must be rejected
        arch_doc = store.read_file("archive.org")
        with self.assertRaises(ValidationError):
            store.archive_node("archive.org", "n0", expected_etag=arch_doc["etag"])

    def test_save_asset_validation_and_limits(self) -> None:
        store = OrgStorage(self.data_dir, seed_if_empty=False)
        with self.assertRaises(ValidationError):
            store.save_asset(b"", "image/png", "empty.png")

        with mock.patch.object(storage_mod, "MAX_IMAGE_BYTES", 8):
            with self.assertRaises(ValidationError):
                store.save_asset(b"123456789", "image/png", "big.png")

        with self.assertRaises(ValidationError):
            store.save_asset(b"plain text", "text/plain", "note.txt")

        # Fallback to original filename extension when MIME is generic octet-stream
        saved = store.save_asset(TINY_JPEG, "application/octet-stream", "clip.jpeg")
        self.assertTrue(saved["filename"].endswith(".jpg"))
        path, mime = store.get_asset_path(saved["filename"])
        self.assertTrue(path.is_file())
        self.assertEqual(mime, "image/jpeg")

        with self.assertRaises(NotFoundError):
            store.get_asset_path("nonexistent_image.png")

    def test_concurrent_captures_thread_safety(self) -> None:
        store = OrgStorage(self.data_dir, seed_if_empty=False)
        store.capture(title="初始基準項目", filename="concurrent.org")

        errors: list = []

        def worker(idx: int) -> None:
            try:
                store.capture(title=f"並行項目-{idx}", filename="concurrent.org")
            except Exception as exc:  # pragma: no cover
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5)

        self.assertEqual(errors, [])
        doc = store.read_file("concurrent.org")
        titles = [n["title"] for n in doc["nodes"]]
        self.assertEqual(len(titles), 7)
        for i in range(6):
            self.assertIn(f"並行項目-{i}", titles)

    def test_list_tags_excludes_archive(self) -> None:
        store = OrgStorage(self.data_dir, seed_if_empty=False)
        store.create_file("a.org")
        store.write_raw("a.org", "* TODO 任務一 :工作:alpha:\n* TODO 任務二 :重要:alpha:\n")
        store.create_file("b.org")
        store.write_raw("b.org", "* TODO 任務三 :個人:\n")
        (self.data_dir / "archive.org").write_text(
            "#+TITLE: Archive\n* DONE 舊項 :archived_only:\n",
            encoding="utf-8",
        )

        tags = store.list_tags()
        self.assertEqual(tags, sorted(["alpha", "個人", "工作", "重要"]))
        self.assertNotIn("archived_only", tags)


if __name__ == "__main__":
    unittest.main()
