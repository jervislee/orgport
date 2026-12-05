"""Unit tests for orgport/org_parser.py."""

from __future__ import annotations

import datetime as dt
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "orgport"))

from org_parser import (  # noqa: E402
    add_node,
    build_agenda,
    delete_node,
    demote_node,
    extract_for_archive,
    extract_subtree,
    insert_subtree,
    move_node_down,
    move_node_up,
    parse_org,
    promote_node,
    refile_node_within_doc,
    search_documents,
    serialize_org,
    toggle_checklist_item,
    update_node,
)


SAMPLE_COMPLEX_ORG = """#+TITLE: 測試文件
#+TODO: TODO WAITING | DONE

# 這是前置註解
* TODO [#A] 主要專案 [1/2] :work:urgent:
DEADLINE: <2026-12-10 Thu +1w> SCHEDULED: <2026-12-05 Sat 09:30>
:PROPERTIES:
:Effort: 2:00
:CUSTOM_ID: proj-main
:END:
這是繁體中文筆記段落，含圖片連結：
[[file:assets/img_20261205_000001_abc123.png]]
- [X] 已完成子步驟
- [ ] 待處理子步驟
** WAITING 等待設計確認 :design:
** DONE 已完成的子任務
CLOSED: [2026-12-04 Fri 18:10]
完成備註內容
"""


class TestOrgParser(unittest.TestCase):
    def test_lossless_round_trip(self) -> None:
        doc = parse_org(SAMPLE_COMPLEX_ORG)
        self.assertEqual(len(doc.nodes), 3)
        self.assertEqual(doc.nodes[0].todo, "TODO")
        self.assertEqual(doc.nodes[0].priority, "A")
        self.assertEqual(doc.nodes[0].tags, ["work", "urgent"])
        self.assertEqual(doc.nodes[0].scheduled["date"], "2026-12-05")
        self.assertEqual(doc.nodes[0].scheduled["time"], "09:30")
        self.assertEqual(doc.nodes[0].deadline["suffix"], "+1w")
        self.assertEqual(doc.nodes[2].closed, "[2026-12-04 Fri 18:10]")

        reserialized = serialize_org(doc)
        self.assertEqual(reserialized, SAMPLE_COMPLEX_ORG)

    def test_todo_done_closed_timestamp_behavior(self) -> None:
        doc = parse_org("* TODO 寫文件\n")
        fixed_now = dt.datetime(2026, 12, 5, 14, 25)
        doc2, _ = update_node(doc, "n0", {"todo": "DONE"}, now=fixed_now)
        self.assertEqual(doc2.nodes[0].closed, "[2026-12-05 Sat 14:25]")
        self.assertIn("CLOSED: [2026-12-05 Sat 14:25]", serialize_org(doc2))

        doc3, _ = update_node(doc2, "n0", {"todo": "WAITING"}, now=fixed_now)
        self.assertIsNone(doc3.nodes[0].closed)
        self.assertNotIn("CLOSED:", serialize_org(doc3))

    def test_promote_demote_and_move_subtree(self) -> None:
        src = (
            "* A\n"
            "** A1\n"
            "*** A1a\n"
            "* B\n"
            "** B1\n"
        )
        doc = parse_org(src)
        # Demote A (n0) -> levels become 2, 3, 4
        doc, _ = demote_node(doc, "n0")
        self.assertEqual([n.level for n in doc.nodes[:3]], [2, 3, 4])

        # Promote A back -> levels become 1, 2, 3 (promoting again stays >= 1)
        doc, _ = promote_node(doc, "n0")
        self.assertEqual([n.level for n in doc.nodes[:3]], [1, 2, 3])
        doc, _ = promote_node(doc, "n0")
        self.assertEqual([n.level for n in doc.nodes[:3]], [1, 2, 3])

        # Move B (n3) up before A -> B + B1 move together, B becomes n0
        doc, moved_id = move_node_up(doc, "n3")
        self.assertEqual([n.title for n in doc.nodes], ["B", "B1", "A", "A1", "A1a"])
        self.assertEqual(moved_id, "n0")

        # Move B (now n0) down back after A
        doc, _ = move_node_down(doc, "n0")
        self.assertEqual([n.title for n in doc.nodes], ["A", "A1", "A1a", "B", "B1"])

    def test_add_and_delete_subtree(self) -> None:
        doc = parse_org("* Root\n")
        doc, child_id = add_node(doc, title="Child", todo="TODO", parent_id="n0")
        self.assertEqual(len(doc.nodes), 2)
        self.assertEqual(doc.nodes[1].level, 2)
        self.assertEqual(child_id, "n1")

        doc, sib_id = add_node(doc, title="Root2", todo="WAITING", after_id="n0")
        self.assertEqual([n.title for n in doc.nodes], ["Root", "Child", "Root2"])
        self.assertEqual(doc.nodes[2].level, 1)
        self.assertEqual(sib_id, "n2")

        doc, _ = delete_node(doc, "n0")
        self.assertEqual([n.title for n in doc.nodes], ["Root2"])

    def test_toggle_checklist_and_cookie_sync(self) -> None:
        src = (
            "* TODO 清單任務 [0/2]\n"
            "備註行\n"
            "- [ ] 第一項\n"
            "- [ ] 第二項\n"
        )
        doc = parse_org(src)
        doc, _ = toggle_checklist_item(doc, "n0", 1)
        self.assertIn("[1/2]", doc.nodes[0].title)
        self.assertIn("- [X] 第一項", doc.nodes[0].body)

        doc, _ = toggle_checklist_item(doc, "n0", 2)
        self.assertIn("[2/2]", doc.nodes[0].title)

        doc, _ = toggle_checklist_item(doc, "n0", 1)
        self.assertIn("[1/2]", doc.nodes[0].title)
        self.assertIn("- [ ] 第一項", doc.nodes[0].body)

    def test_extract_for_archive(self) -> None:
        src = (
            "* 專案\n"
            "** DONE 要封存的子任務\n"
            "*** 孫項目\n"
            "** TODO 保留項目\n"
        )
        doc = parse_org(src)
        fixed_ts = dt.datetime(2026, 12, 5, 20, 0)
        updated, archived_text = extract_for_archive(
            doc, "n1", "projects.org", archived_at=fixed_ts
        )
        self.assertEqual([n.title for n in updated.nodes], ["專案", "保留項目"])
        self.assertIn("* DONE 要封存的子任務\n", archived_text)
        self.assertIn("** 孫項目\n", archived_text)
        self.assertIn(":ARCHIVE_TIME: 2026-12-05 Sat 20:00", archived_text)
        self.assertIn(":ARCHIVE_FILE: projects.org", archived_text)
        self.assertIn(":ARCHIVE_OLPATH: 專案", archived_text)

    def test_build_agenda_and_search(self) -> None:
        inbox = parse_org(
            "* TODO 逾期任務\n"
            "DEADLINE: <2026-12-04 Fri>\n"
            "* TODO 今日任務\n"
            "SCHEDULED: <2026-12-05 Sat>\n"
            "* TODO 未來任務\n"
            "SCHEDULED: <2026-12-08 Tue>\n"
            "* WAITING 等待回覆 :client:\n"
            "* TODO 未排程任務\n"
            "* DONE 已完成不該出現\n"
            "SCHEDULED: <2026-12-05 Sat>\n"
        )
        archive = parse_org(
            "* TODO 封存不該出現\n"
            "SCHEDULED: <2026-12-05 Sat>\n"
        )
        agenda = build_agenda(
            {"inbox.org": inbox, "archive.org": archive},
            today=dt.date(2026, 12, 5),
        )
        self.assertEqual([x["title"] for x in agenda["overdue"]], ["逾期任務"])
        self.assertEqual([x["title"] for x in agenda["today"]], ["今日任務"])
        self.assertEqual([x["title"] for x in agenda["upcoming"]], ["未來任務"])
        self.assertEqual([x["title"] for x in agenda["waiting"]], ["等待回覆"])
        self.assertEqual([x["title"] for x in agenda["unscheduled"]], ["未排程任務"])

        hits = search_documents({"inbox.org": inbox}, "client")
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["title"], "等待回覆")

    def test_extract_and_insert_subtree_across_docs(self) -> None:
        src = (
            "* 來源專案\n"
            "** TODO 要搬移的項目 :move:\n"
            "SCHEDULED: <2026-12-06 Sun>\n"
            ":PROPERTIES:\n"
            ":CUSTOM_ID: mv-1\n"
            ":END:\n"
            "內文說明\n"
            "*** 子步驟\n"
            "* 留下來的項目\n"
        )
        src_doc = parse_org(src)
        updated_src, subtree, next_id = extract_subtree(src_doc, "n1")
        self.assertEqual([n.title for n in updated_src.nodes], ["來源專案", "留下來的項目"])
        self.assertEqual(next_id, "n1")
        self.assertEqual([n.title for n in subtree], ["要搬移的項目", "子步驟"])

        # Insert at root -> rebases levels 2, 3 -> 1, 2
        root_tgt, moved_id = insert_subtree(parse_org("* 既有\n"), subtree, target_parent_id=None)
        self.assertEqual(moved_id, "n1")
        self.assertEqual(
            [(n.level, n.title) for n in root_tgt.nodes],
            [(1, "既有"), (1, "要搬移的項目"), (2, "子步驟")],
        )
        self.assertEqual(root_tgt.nodes[1].tags, ["move"])
        self.assertEqual(root_tgt.nodes[1].body, "內文說明")
        self.assertIn(":CUSTOM_ID: mv-1", root_tgt.nodes[1].properties_lines)
        self.assertEqual(root_tgt.nodes[1].scheduled["date"], "2026-12-06")

        # Insert under a level-2 parent -> rebases levels 2, 3 -> 3, 4
        nested_src = parse_org("* 章節\n** 目標父項\n* 另一章節\n")
        nested_tgt, moved_nested_id = insert_subtree(nested_src, subtree, target_parent_id="n1")
        self.assertEqual(moved_nested_id, "n2")
        self.assertEqual(
            [(n.level, n.title) for n in nested_tgt.nodes],
            [(1, "章節"), (2, "目標父項"), (3, "要搬移的項目"), (4, "子步驟"), (1, "另一章節")],
        )

    def test_refile_node_within_doc(self) -> None:
        doc = parse_org(
            "* 專案 A\n"
            "** 子任務 A1\n"
            "*** 孫任務 A1a\n"
            "* 專案 B\n"
        )
        # Move A1 subtree under 專案 B
        moved_doc, moved_id = refile_node_within_doc(doc, "n1", target_parent_id="n3")
        self.assertEqual(
            [(n.level, n.title) for n in moved_doc.nodes],
            [(1, "專案 A"), (1, "專案 B"), (2, "子任務 A1"), (3, "孫任務 A1a")],
        )
        self.assertEqual(moved_id, "n2")

        # Move 子任務 A1 back to document root
        root_doc, root_id = refile_node_within_doc(moved_doc, "n2", target_parent_id=None)
        self.assertEqual(
            [(n.level, n.title) for n in root_doc.nodes],
            [(1, "專案 A"), (1, "專案 B"), (1, "子任務 A1"), (2, "孫任務 A1a")],
        )
        self.assertEqual(root_id, "n2")

        # Cannot move a node into itself or its own descendant
        with self.assertRaises(ValueError):
            refile_node_within_doc(root_doc, "n2", target_parent_id="n2")
        with self.assertRaises(ValueError):
            refile_node_within_doc(root_doc, "n2", target_parent_id="n3")


if __name__ == "__main__":
    unittest.main()
