"""Unit tests for orgport/org_parser.py."""

from __future__ import annotations

import datetime as dt
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "orgport"))

import org_parser  # noqa: E402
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

    def test_custom_todo_directives_and_shortcuts(self) -> None:
        src = (
            "#+TODO: NEXT INPROGRESS(i) | DONE(d) CANCELLED(c)\n\n"
            "* NEXT 第一步\n"
            "* INPROGRESS 進行中\n"
            "* CANCELLED 已取消\n"
        )
        doc = parse_org(src)
        self.assertEqual(doc.active_keywords, ["NEXT", "INPROGRESS"])
        self.assertEqual(doc.done_keywords, ["DONE", "CANCELLED"])
        self.assertEqual([n.todo for n in doc.nodes], ["NEXT", "INPROGRESS", "CANCELLED"])

        # Updating from active to CANCELLED records CLOSED; reverting clears it
        fixed = dt.datetime(2026, 12, 5, 10, 15)
        doc2, _ = update_node(doc, "n0", {"todo": "CANCELLED"}, now=fixed)
        self.assertEqual(doc2.nodes[0].closed, "[2026-12-05 Sat 10:15]")
        doc3, _ = update_node(doc2, "n0", {"todo": "INPROGRESS"}, now=fixed)
        self.assertIsNone(doc3.nodes[0].closed)

        # #+TODO without pipe treats last keyword as done
        no_pipe = parse_org("#+TODO: QUEUED WORKING FINISHED\n* QUEUED A\n* FINISHED B\n")
        self.assertEqual(no_pipe.active_keywords, ["QUEUED", "WORKING"])
        self.assertEqual(no_pipe.done_keywords, ["FINISHED"])

    def test_edge_case_documents_and_crlf(self) -> None:
        empty_doc = parse_org("")
        self.assertEqual(empty_doc.preamble, "")
        self.assertEqual(empty_doc.nodes, [])
        self.assertEqual(serialize_org(empty_doc), "")

        preamble_only = parse_org("#+TITLE: 只有檔頭\n# 註解\n")
        self.assertEqual(preamble_only.nodes, [])
        self.assertEqual(serialize_org(preamble_only), "#+TITLE: 只有檔頭\n# 註解\n")

        crlf_src = (
            "#+TITLE: CRLF 測試\r\n\r\n"
            "* TODO [#B] 含優先權與標籤 :t1:t2:\r\n"
            "第一行\r\n第二行\r\n"
            "* :onlytag:\r\n"
            "* TODO\r\n"
        )
        doc = parse_org(crlf_src)
        self.assertEqual(len(doc.nodes), 3)
        self.assertEqual(doc.nodes[0].priority, "B")
        self.assertEqual(doc.nodes[0].tags, ["t1", "t2"])
        self.assertEqual(doc.nodes[0].body, "第一行\n第二行")
        self.assertEqual(doc.nodes[1].title, "")
        self.assertEqual(doc.nodes[1].tags, ["onlytag"])
        self.assertEqual(doc.nodes[2].todo, "TODO")
        self.assertEqual(doc.nodes[2].title, "")
        self.assertNotIn("\r", serialize_org(doc))

    def test_planning_order_indent_and_timestamp_validation(self) -> None:
        src = (
            "* TODO 保留排程順序與縮排\n"
            "  SCHEDULED: <2026-12-05 Sat 08:00 +1d> DEADLINE: <2026-12-10 Thu 17:30 +1w -2d>\n"
        )
        doc = parse_org(src)
        node = doc.nodes[0]
        self.assertEqual(node.planning_indent, "  ")
        self.assertEqual(node.planning_order, ["SCHEDULED", "DEADLINE"])
        self.assertEqual(node.scheduled["time"], "08:00")
        self.assertEqual(node.scheduled["suffix"], "+1d")
        self.assertEqual(node.deadline["suffix"], "+1w -2d")
        self.assertEqual(serialize_org(doc), src)

        with self.assertRaises(ValueError):
            update_node(doc, "n0", {"scheduled": "2026-13-45"})

    def test_checklist_percentage_cookie_and_errors(self) -> None:
        src = (
            "* TODO 百分比進度 [0%]\n"
            "- [ ] 項目一\n"
            "+ [x] 項目二\n"
            "* 純文字行\n"
        )
        doc = parse_org(src)
        # Note '* 純文字行' is parsed as a level-1 headline; use indented bullet inside body
        src2 = (
            "* TODO 百分比進度 [0%]\n"
            "- [ ] 項目一\n"
            "+ [ ] 項目二\n"
            "一般筆記\n"
        )
        doc2 = parse_org(src2)
        doc2, _ = toggle_checklist_item(doc2, "n0", 0)
        self.assertIn("[50%]", doc2.nodes[0].title)
        doc2, _ = toggle_checklist_item(doc2, "n0", 1)
        self.assertIn("[100%]", doc2.nodes[0].title)

        with self.assertRaises(ValueError):
            toggle_checklist_item(doc2, "n0", 2)  # non-checklist line
        with self.assertRaises(ValueError):
            toggle_checklist_item(doc2, "n0", 99)  # out of range

    def test_tree_mutation_boundaries_and_validation(self) -> None:
        doc = parse_org("* 第一項\n* 第二項\n")
        up_noop, up_id = move_node_up(doc, "n0")
        self.assertEqual([n.title for n in up_noop.nodes], ["第一項", "第二項"])
        self.assertEqual(up_id, "n0")

        down_noop, down_id = move_node_down(doc, "n1")
        self.assertEqual([n.title for n in down_noop.nodes], ["第一項", "第二項"])
        self.assertEqual(down_id, "n1")

        sole_doc = parse_org("* 唯一\n")
        empty_after, next_id = delete_node(sole_doc, "n0")
        self.assertEqual(empty_after.nodes, [])
        self.assertIsNone(next_id)

        with self.assertRaises(ValueError):
            add_node(doc, title="   ")
        with self.assertRaises(ValueError):
            update_node(doc, "n0", {"title": "\n  "})
        with self.assertRaises(ValueError):
            insert_subtree(doc, [])

    def test_agenda_sorting_tiebreakers_and_search_edges(self) -> None:
        today = dt.date(2026, 12, 5)
        doc = parse_org(
            "* TODO 同時有排程與到期\n"
            "DEADLINE: <2026-12-05 Sat> SCHEDULED: <2026-12-07 Mon>\n"
            "* 純排程無關鍵字\n"
            "SCHEDULED: <2026-12-05 Sat>\n"
            "* 純筆記不該進 Agenda\n"
            "內文 keyword_hit\n"
            "* TODO 遠期排程不該在 upcoming\n"
            "SCHEDULED: <2026-12-25 Fri>\n"
            "* WAITING 遠期等待應在 waiting\n"
            "SCHEDULED: <2026-12-25 Fri>\n"
        )
        agenda = build_agenda({"mix.org": doc}, today=today)
        today_titles = [x["title"] for x in agenda["today"]]
        self.assertIn("同時有排程與到期", today_titles)
        self.assertIn("純排程無關鍵字", today_titles)
        self.assertEqual(agenda["upcoming"], [])
        self.assertEqual(agenda["unscheduled"], [])
        self.assertEqual([x["title"] for x in agenda["waiting"]], ["遠期等待應在 waiting"])

        self.assertEqual(search_documents({"mix.org": doc}, "   "), [])
        body_hits = search_documents({"mix.org": doc}, "KEYWORD_HIT")
        self.assertEqual(len(body_hits), 1)
        self.assertEqual(body_hits[0]["snippet"], "內文 keyword_hit")
        file_hits = search_documents({"mix.org": doc}, "mix.org")
        self.assertEqual(len(file_hits), 5)

    def test_cjk_unicode_tags_parse_serialize_dedup_and_validation(self) -> None:
        self.assertEqual(org_parser.MAX_TAGS_PER_NODE, 50)
        self.assertEqual(org_parser.MAX_TAG_LENGTH, 64)
        self.assertEqual(org_parser.MAX_REPEATER_INTERVAL, 999)

        src = "* TODO 標籤解析測試 :工作:urgent:重要@1:work#2:100%:工作:\n"
        doc = parse_org(src)
        self.assertEqual(doc.nodes[0].tags, ["工作", "urgent", "重要@1", "work#2", "100%", "工作"])

        # add_node and update_node deduplicate tags preserving order and support CJK + @#%
        doc2, _ = add_node(doc, title="新增標籤", todo="TODO", tags=["工作", "urgent", "工作", "重要@1"])
        self.assertEqual(doc2.nodes[1].tags, ["工作", "urgent", "重要@1"])
        reparsed = parse_org(serialize_org(doc2))
        self.assertEqual(reparsed.nodes[1].tags, ["工作", "urgent", "重要@1"])

        doc3, _ = update_node(doc2, "n0", {"tags": ["個人", "work#2", "個人"]})
        self.assertEqual(doc3.nodes[0].tags, ["個人", "work#2"])

        # Boundary valid: 64-char tag and 50 tags
        max_len_tag = "a" * 64
        doc_ok, _ = update_node(doc2, "n0", {"tags": [max_len_tag]})
        self.assertEqual(doc_ok.nodes[0].tags, [max_len_tag])
        fifty_tags = [f"t{i}" for i in range(50)]
        doc_50, _ = update_node(doc2, "n0", {"tags": fifty_tags})
        self.assertEqual(len(doc_50.nodes[0].tags), 50)

        # Invalid tags must raise ValueError
        for bad_tags in (
            ["a:b"],
            ["a b"],
            ["a\nb"],
            ["a\rb"],
            ["a<b"],
            ["a>b"],
            ["a*b"],
            ["a/b"],
            ["x" * 65],
            [f"t{i}" for i in range(51)],
        ):
            with self.assertRaises(ValueError):
                add_node(doc, title="無效標籤", tags=bad_tags)
            with self.assertRaises(ValueError):
                update_node(doc, "n0", {"tags": bad_tags})

    def test_repeater_parsing_and_normalization(self) -> None:
        ts_plain = org_parser.parse_timestamp("<2026-12-05 Sat>")
        self.assertIsNotNone(ts_plain)
        self.assertEqual(ts_plain["repeater"], "")

        ts_rep = org_parser.parse_timestamp("<2026-12-05 Sat 09:30 +1w -2d>")
        self.assertIsNotNone(ts_rep)
        self.assertEqual(ts_rep["date"], "2026-12-05")
        self.assertEqual(ts_rep["time"], "09:30")
        self.assertEqual(ts_rep["suffix"], "+1w -2d")
        self.assertEqual(ts_rep["repeater"], "+1w")

        self.assertEqual(org_parser.parse_timestamp("<2026-12-05 Sat ++2w>")["repeater"], "++2w")
        self.assertEqual(org_parser.parse_timestamp("<2026-12-05 Sat .+1m>")["repeater"], ".+1m")

        # Merging and replacing repeater via update_node preserves time & non-repeater suffix
        doc = parse_org("* TODO 週期任務\n")
        doc, _ = update_node(
            doc,
            "n0",
            {
                "scheduled": {
                    "date": "2026-12-05",
                    "time": "09:30",
                    "suffix": "-2d",
                    "repeater": "+1w",
                }
            },
        )
        self.assertEqual(doc.nodes[0].scheduled["repeater"], "+1w")
        self.assertEqual(doc.nodes[0].scheduled["time"], "09:30")
        self.assertIn("-2d", doc.nodes[0].scheduled["suffix"])
        self.assertIn("+1w", doc.nodes[0].scheduled["suffix"])

        doc, _ = update_node(
            doc,
            "n0",
            {
                "scheduled": {
                    "date": "2026-12-05",
                    "time": "09:30",
                    "suffix": doc.nodes[0].scheduled["suffix"],
                    "repeater": "++2w",
                }
            },
        )
        self.assertEqual(doc.nodes[0].scheduled["repeater"], "++2w")
        self.assertIn("-2d", doc.nodes[0].scheduled["suffix"])
        self.assertNotIn("+1w", doc.nodes[0].scheduled["suffix"].replace("++2w", ""))

        # Invalid repeaters must raise ValueError
        for bad_rep in ("+0d", "+1000d", "+1x", "+1d\n* Hack", "++1d]", "1d"):
            with self.assertRaises(ValueError):
                add_node(
                    doc,
                    title="無效週期",
                    scheduled={"date": "2026-12-05", "repeater": bad_rep},
                )
            with self.assertRaises(ValueError):
                update_node(
                    doc,
                    "n0",
                    {"deadline": {"date": "2026-12-05", "repeater": bad_rep}},
                )

    def test_advance_timestamp_repeater_modes_and_clamping(self) -> None:
        # '+' mode advances by 1 interval from timestamp date
        shifted_plus = org_parser.advance_timestamp_repeater(
            {"date": "2026-12-01", "time": "09:00", "suffix": "+1w -2d", "repeater": "+1w"},
            today=dt.date(2026, 12, 20),
        )
        self.assertEqual(shifted_plus["date"], "2026-12-08")
        self.assertEqual(shifted_plus["time"], "09:00")
        self.assertEqual(shifted_plus["repeater"], "+1w")
        self.assertIn("-2d", shifted_plus["suffix"])

        # '.+' mode advances by 1 interval from today
        shifted_dot = org_parser.advance_timestamp_repeater(
            {"date": "2026-12-01", "repeater": ".+3d"},
            today=dt.date(2026, 12, 20),
        )
        self.assertEqual(shifted_dot["date"], "2026-12-23")

        # '++' mode catches up past today by multiples of interval
        shifted_double_overdue = org_parser.advance_timestamp_repeater(
            {"date": "2026-12-01", "repeater": "++1w"},
            today=dt.date(2026, 12, 20),
        )
        self.assertEqual(shifted_double_overdue["date"], "2026-12-22")

        # '++' mode when date is already strictly after today still advances at least 1 step
        shifted_double_future = org_parser.advance_timestamp_repeater(
            {"date": "2026-12-25", "repeater": "++1w"},
            today=dt.date(2026, 12, 20),
        )
        self.assertEqual(shifted_double_future["date"], "2027-01-01")

        # Month-end and leap-year clamping via calendar.monthrange
        self.assertEqual(
            org_parser.advance_timestamp_repeater(
                {"date": "2026-01-31", "repeater": "+1m"},
                today=dt.date(2026, 1, 31),
            )["date"],
            "2026-02-28",
        )
        self.assertEqual(
            org_parser.advance_timestamp_repeater(
                {"date": "2024-02-29", "repeater": "+1y"},
                today=dt.date(2024, 2, 29),
            )["date"],
            "2025-02-28",
        )
        self.assertEqual(
            org_parser.advance_timestamp_repeater(
                {"date": "2024-01-31", "repeater": "+1m"},
                today=dt.date(2024, 1, 31),
            )["date"],
            "2024-02-29",
        )

    def test_update_node_repeat_on_done_and_clear_repeater(self) -> None:
        src = (
            "#+TODO: NEXT WAITING | DONE\n\n"
            "* NEXT 週期回報\n"
            "SCHEDULED: <2026-12-05 Sat 09:30 +1w -2d> DEADLINE: <2026-12-10 Thu +1m>\n"
        )
        doc = parse_org(src)
        done_now = dt.datetime(2026, 12, 6, 10, 15)
        doc2, _ = update_node(doc, "n0", {"todo": "DONE"}, now=done_now)

        n0 = doc2.nodes[0]
        self.assertEqual(n0.todo, "NEXT")
        self.assertIsNone(n0.closed)
        self.assertEqual(n0.scheduled["date"], "2026-12-12")
        self.assertEqual(n0.scheduled["time"], "09:30")
        self.assertEqual(n0.scheduled["repeater"], "+1w")
        self.assertIn("-2d", n0.scheduled["suffix"])
        self.assertEqual(n0.deadline["date"], "2027-01-10")
        self.assertEqual(n0.deadline["repeater"], "+1m")
        self.assertIn(":LAST_REPEAT: [2026-12-06 Sun 10:15]", n0.properties_lines)

        # Completing again updates :LAST_REPEAT: without duplicating property line
        later_now = dt.datetime(2026, 12, 12, 8, 0)
        doc3, _ = update_node(doc2, "n0", {"todo": "DONE"}, now=later_now)
        last_repeat_lines = [
            ln for ln in doc3.nodes[0].properties_lines if ":LAST_REPEAT:" in ln
        ]
        self.assertEqual(last_repeat_lines, [":LAST_REPEAT: [2026-12-12 Sat 08:00]"])

        # Clearing repeaters and marking DONE in the same update transitions to DONE normally
        doc4, _ = update_node(
            doc3,
            "n0",
            {
                "scheduled": {"date": "2026-12-19", "repeater": ""},
                "deadline": None,
                "todo": "DONE",
            },
            now=later_now,
        )
        self.assertEqual(doc4.nodes[0].todo, "DONE")
        self.assertEqual(doc4.nodes[0].closed, "[2026-12-12 Sat 08:00]")


if __name__ == "__main__":
    unittest.main()
