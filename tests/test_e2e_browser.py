"""Real headless Chromium/Edge UI & Keyboard End-to-End (E2E) tests for OrgPort."""

from __future__ import annotations

import base64
import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "orgport"))
sys.path.insert(0, str(ROOT / "tests"))

from app import create_server  # noqa: E402
from cdp_helper import HeadlessBrowser, find_chromium_binary  # noqa: E402

BROWSER_BIN = find_chromium_binary()

TINY_PNG_B64 = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII="
)


@unittest.skipUnless(BROWSER_BIN, "系統未安裝 Edge 或 Chrome，略過瀏覽器 UI E2E 測試")
class TestOrgPortBrowserE2E(unittest.TestCase):
    browser: HeadlessBrowser

    @classmethod
    def setUpClass(cls) -> None:
        cls.browser = HeadlessBrowser(BROWSER_BIN)
        cls.browser.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.browser.close()

    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.tmp_dir.name)
        self.server = create_server(host="127.0.0.1", port=0, data_dir=self.data_dir, auto_port=False)
        host, port = self.server.server_address
        self.base_url = f"http://{host}:{port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.browser.clear_errors()

    def tearDown(self) -> None:
        try:
            self.assertEqual(self.browser.console_errors, [], "瀏覽器 console 出現錯誤")
            self.assertEqual(self.browser.page_exceptions, [], "瀏覽器頁面發生未捕捉例外")
        finally:
            self.server.shutdown()
            self.server.server_close()
            self.thread.join(timeout=2)
            self.tmp_dir.cleanup()

    def _open_home_ready(self) -> None:
        self.browser.navigate(self.base_url)
        self.browser.wait_for(
            'document.querySelectorAll("#file-list .file-row").length >= 3 && '
            'document.querySelectorAll("#agenda-view .agenda-group").length >= 1'
        )

    def test_initial_load_agenda_and_arrow_navigation(self) -> None:
        self._open_home_ready()

        file_names = self.browser.eval(
            'Array.from(document.querySelectorAll("#file-list .file-name")).map(el => el.textContent)'
        )
        self.assertEqual(set(file_names), {"inbox.org", "personal.org", "projects.org"})

        # ArrowLeft from Agenda content enters sidebar focus
        self.browser.press_key("ArrowLeft")
        self.browser.wait_for('document.querySelector(".app-shell").classList.contains("focus-sidebar")')

        # ArrowDown across inbox -> personal -> projects.org previews projects.org in outline
        self.browser.press_key("ArrowDown")
        self.browser.wait_for('document.querySelector("#view-title").textContent === "inbox.org"')
        self.browser.press_key("ArrowDown")
        self.browser.press_key("ArrowDown")
        self.browser.wait_for('document.querySelector("#view-title").textContent === "projects.org"')

        # ArrowRight enters outline content focus with n0 selected
        self.browser.press_key("ArrowRight")
        self.browser.wait_for(
            '!document.querySelector(".app-shell").classList.contains("focus-sidebar") && '
            'document.querySelector(".org-node.selected")?.dataset.nodeId === "n0"'
        )

        # ArrowLeft folds n0 (has_children=true); ArrowRight unfolds n0; ArrowRight again enters n1
        self.browser.press_key("ArrowLeft")
        self.browser.wait_for('document.querySelectorAll(".org-node").length === 1')
        self.browser.press_key("ArrowRight")
        self.browser.wait_for('document.querySelectorAll(".org-node").length === 3')
        self.browser.press_key("ArrowRight")
        self.browser.wait_for(
            'document.querySelector(".org-node.selected")?.dataset.nodeId === "n1"'
        )

        # ArrowDown moves to n2, ArrowUp moves back to n1
        self.browser.press_key("ArrowDown")
        self.browser.wait_for('document.querySelector(".org-node.selected")?.dataset.nodeId === "n2"')
        self.browser.press_key("ArrowUp")
        self.browser.wait_for('document.querySelector(".org-node.selected")?.dataset.nodeId === "n1"')

    def test_shortcuts_edit_notes_schedule_deadline_and_delete(self) -> None:
        self._open_home_ready()
        self.browser.eval('document.querySelector(\'#file-list .file-row[data-sidebar-key="inbox.org"] .file-btn\').click()')
        self.browser.wait_for(
            'document.querySelector("#view-title").textContent === "inbox.org" && '
            'document.querySelector(".org-node.selected")?.dataset.nodeId === "n0"'
        )

        # Press 'e' -> enters note editor and focuses textarea
        self.browser.press_key("e")
        self.browser.wait_for(
            'document.activeElement && document.activeElement.classList.contains("body-textarea")'
        )
        self.browser.type_text("\nE2E_NOTE_APPENDED")
        self.browser.press_key("Enter", ctrl=True)
        self.browser.wait_for(
            'document.querySelector(".org-node[data-node-id=\\"n0\\"]")?.textContent.includes("E2E_NOTE_APPENDED") && '
            '!document.querySelector(".body-textarea")'
        )

        # Press 's' -> opens Date Popover focused on #input-scheduled
        self.browser.press_key("s")
        self.browser.wait_for(
            '!document.querySelector("#date-popover").classList.contains("hidden") && '
            'document.activeElement?.id === "input-scheduled"'
        )
        self.browser.eval('document.getElementById("input-scheduled").value = "2026-12-20"')
        self.browser.press_key("Enter")
        self.browser.wait_for(
            'document.querySelector("#date-popover").classList.contains("hidden") && '
            'document.querySelector(".org-node[data-node-id=\\"n0\\"] .node-dates")?.textContent.includes("2026-12-20")'
        )

        # Press 'd' -> opens Date Popover focused on #input-deadline
        self.browser.press_key("d")
        self.browser.wait_for(
            '!document.querySelector("#date-popover").classList.contains("hidden") && '
            'document.activeElement?.id === "input-deadline"'
        )
        self.browser.eval('document.getElementById("input-deadline").value = "2026-12-24"')
        self.browser.press_key("Enter")
        self.browser.wait_for(
            'document.querySelector("#date-popover").classList.contains("hidden") && '
            'document.querySelector(".org-node[data-node-id=\\"n0\\"] .node-dates")?.textContent.includes("2026-12-24")'
        )

        # Reload page & verify notes, scheduled, deadline persisted to disk
        self.browser.navigate(self.base_url)
        self.browser.wait_for('document.querySelectorAll("#file-list .file-row").length >= 3')
        self.browser.eval('document.querySelector(\'#file-list .file-row[data-sidebar-key="inbox.org"] .file-btn\').click()')
        self.browser.wait_for(
            'document.querySelector(".org-node[data-node-id=\\"n0\\"]")?.textContent.includes("E2E_NOTE_APPENDED") && '
            'document.querySelector(".org-node[data-node-id=\\"n0\\"] .node-dates")?.textContent.includes("2026-12-24")'
        )

        # Ctrl+D with confirm() -> deletes node n0 (leaving only 1 node in inbox.org)
        self.browser.eval("window.confirm = () => true")
        self.browser.press_key("d", ctrl=True)
        self.browser.wait_for('document.querySelectorAll("#outline-view .org-node").length === 1')

    def test_quick_capture_new_file_and_refile_jump(self) -> None:
        self._open_home_ready()

        # Open Quick Capture with Ctrl+Shift+C
        self.browser.press_key("C", code="KeyC", ctrl=True, shift=True)
        self.browser.wait_for('!document.getElementById("capture-modal").classList.contains("hidden")')

        # Choose "+ 新增 .org 檔案..."
        self.browser.eval(
            'const s = document.getElementById("capture-file");'
            's.value = "__new__";'
            's.dispatchEvent(new Event("change", { bubbles: true }));'
        )
        self.browser.wait_for(
            '!document.getElementById("capture-newfile-row").classList.contains("hidden") && '
            'document.activeElement?.id === "capture-new-filename"'
        )
        self.browser.type_text("端對端新檔")
        self.browser.eval('document.getElementById("capture-title").focus()')
        self.browser.type_text("瀏覽器建立的新待辦")
        self.browser.eval('document.getElementById("capture-form").requestSubmit()')

        self.browser.wait_for(
            'document.getElementById("capture-modal").classList.contains("hidden") && '
            'Array.from(document.querySelectorAll("#file-list .file-name")).some(e => e.textContent === "端對端新檔.org")'
        )

        # Open inbox.org, select n0, press 'm' to refile into 端對端新檔.org
        self.browser.eval('document.querySelector(\'#file-list .file-row[data-sidebar-key="inbox.org"] .file-btn\').click()')
        self.browser.wait_for('document.querySelector("#view-title").textContent === "inbox.org"')
        moved_title = self.browser.eval(
            'document.querySelector(".org-node[data-node-id=\\"n0\\"] .node-title")?.textContent'
        )

        self.browser.press_key("m")
        self.browser.wait_for(
            '!document.getElementById("refile-modal").classList.contains("hidden") && '
            'document.querySelectorAll("#refile-results .search-result-item").length > 0'
        )
        self.browser.type_text("端對端新檔")
        self.browser.wait_for(
            'document.querySelectorAll("#refile-results .search-result-item").length >= 1 && '
            'document.querySelector("#refile-results .search-result-item.active")?.textContent.includes("端對端新檔.org")'
        )
        self.browser.press_key("Enter")

        # Toast shows "前往查看" button; clicking jumps to 端對端新檔.org
        self.browser.wait_for(
            'document.getElementById("refile-modal").classList.contains("hidden") && '
            'document.querySelector("#toast-container .toast button") !== null'
        )
        self.browser.eval('document.querySelector("#toast-container .toast button").click()')
        self.browser.wait_for(
            'document.querySelector("#view-title").textContent === "端對端新檔.org" && '
            f'document.querySelector("#outline-view")?.textContent.includes({json.dumps(moved_title)})'
        )

    def test_raw_editor_search_and_inline_image_lightbox(self) -> None:
        self._open_home_ready()

        # Upload a PNG image via API and add a node referencing it
        uploaded = self.browser.eval(
            f"""(async () => {{
                const bytes = Uint8Array.from(atob({json.dumps(TINY_PNG_B64)}), c => c.charCodeAt(0));
                const asset = await fetch("/api/assets", {{
                    method: "POST",
                    headers: {{ "Content-Type": "image/png", "X-Filename": "ui_e2e.png", "X-OrgPort-Client": "1" }},
                    body: bytes
                }}).then(r => r.json());
                const doc = await fetch("/api/files/inbox.org").then(r => r.json());
                await fetch("/api/files/inbox.org/nodes", {{
                    method: "POST",
                    headers: {{ "Content-Type": "application/json", "X-OrgPort-Client": "1" }},
                    body: JSON.stringify({{
                        title: "圖片展示與搜尋項目",
                        todo: "TODO",
                        body: "含關鍵詞 img_e2e_kw\\n" + asset.org_link,
                        etag: doc.etag
                    }})
                }});
                return asset;
            }})()"""
        )
        self.assertTrue(uploaded["url"].startswith("/assets/"))

        # Navigate to inbox.org and verify inline thumbnail renders cleanly (naturalWidth > 0)
        self.browser.eval('document.querySelector(\'#file-list .file-row[data-sidebar-key="inbox.org"] .file-btn\').click()')
        self.browser.wait_for(
            '(() => { const img = document.querySelector(".org-image-thumb"); '
            'return img && img.complete && img.naturalWidth > 0; })()'
        )

        # Click image -> Lightbox opens; press Escape -> closes
        self.browser.eval('document.querySelector(".org-image-thumb").click()')
        self.browser.wait_for('!document.getElementById("lightbox-modal").classList.contains("hidden")')
        self.browser.press_key("Escape")
        self.browser.wait_for('document.getElementById("lightbox-modal").classList.contains("hidden")')

        # Ctrl+E switches to raw editor, edit raw text, Ctrl+S saves, Ctrl+E returns to outline
        self.browser.press_key("e", ctrl=True)
        self.browser.wait_for('!document.getElementById("raw-view").classList.contains("hidden")')
        self.browser.eval(
            'const r = document.getElementById("raw-editor");'
            'r.value = r.value + "\\n* TODO RAW_SAVED_LINE\\n";'
            'r.dispatchEvent(new Event("input", { bubbles: true }));'
        )
        self.browser.press_key("s", ctrl=True)
        self.browser.wait_for(
            'document.querySelector("#toast-container .toast")?.textContent.includes("已儲存")'
        )
        self.browser.press_key("e", ctrl=True)
        self.browser.wait_for(
            '!document.getElementById("outline-view").classList.contains("hidden") && '
            'document.getElementById("outline-view").textContent.includes("RAW_SAVED_LINE")'
        )

        # Ctrl+K opens cross-file search; searching img_e2e_kw + Enter jumps to the node
        self.browser.press_key("k", ctrl=True)
        self.browser.wait_for(
            '!document.getElementById("search-modal").classList.contains("hidden") && '
            'document.activeElement?.id === "search-input"'
        )
        self.browser.type_text("img_e2e_kw")
        self.browser.wait_for(
            'document.querySelectorAll("#search-results .search-result-item").length === 1'
        )
        self.browser.press_key("Enter")
        self.browser.wait_for(
            'document.getElementById("search-modal").classList.contains("hidden") && '
            'document.querySelector(".org-node.selected .node-title")?.textContent === "圖片展示與搜尋項目"'
        )

    def test_tags_and_repeaters_outline_and_agenda_e2e(self) -> None:
        self._open_home_ready()

        # Open inbox.org in Outline view and verify n0 is selected
        self.browser.eval(
            'document.querySelector(\'#file-list .file-row[data-sidebar-key="inbox.org"] .file-btn\').click()'
        )
        self.browser.wait_for(
            'document.querySelector("#view-title").textContent === "inbox.org" && '
            'document.querySelector(".org-node.selected")?.dataset.nodeId === "n0"'
        )

        # Press 't' -> opens #tag-popover focused on #input-tags; enter CJK + ASCII tags and press Enter
        self.browser.press_key("t")
        self.browser.wait_for(
            '!document.getElementById("tag-popover").classList.contains("hidden") && '
            'document.activeElement?.id === "input-tags"'
        )
        self.browser.type_text("工作, urgent, 重要")
        self.browser.press_key("Enter")
        self.browser.wait_for(
            'document.getElementById("tag-popover").classList.contains("hidden") && '
            'Array.from(document.querySelectorAll(".org-node[data-node-id=\\"n0\\"] .tag-pill"))'
            '.map(e => e.textContent.trim().replace(/^:|:$/g, "")).join(",") === "工作,urgent,重要"'
        )

        # Reload page and confirm tags persisted to disk
        self.browser.navigate(self.base_url)
        self.browser.wait_for('document.querySelectorAll("#file-list .file-row").length >= 3')
        self.browser.eval(
            'document.querySelector(\'#file-list .file-row[data-sidebar-key="inbox.org"] .file-btn\').click()'
        )
        self.browser.wait_for(
            'Array.from(document.querySelectorAll(".org-node[data-node-id=\\"n0\\"] .tag-pill"))'
            '.map(e => e.textContent.trim().replace(/^:|:$/g, "")).includes("工作")'
        )

        # Click a .tag-pill -> opens #tag-popover; click suggestion chip 'project' and save
        self.browser.eval(
            'document.querySelector(".org-node[data-node-id=\\"n0\\"] .tag-pill").click()'
        )
        self.browser.wait_for(
            '!document.getElementById("tag-popover").classList.contains("hidden") && '
            'Array.from(document.querySelectorAll("#tag-suggestions .chip-btn"))'
            '.some(el => el.textContent.includes("project"))'
        )
        self.browser.eval(
            'const chip = Array.from(document.querySelectorAll("#tag-suggestions .chip-btn"))'
            '.find(el => el.textContent.includes("project")); '
            'chip.click();'
        )
        self.browser.eval('document.getElementById("btn-save-tags").click()')
        self.browser.wait_for(
            'document.getElementById("tag-popover").classList.contains("hidden") && '
            'document.querySelectorAll(".org-node[data-node-id=\\"n0\\"] .tag-pill").length >= 4'
        )

        # Press 's' -> opens #date-popover, set date 2026-12-05 and +1w repeater, press Enter
        self.browser.press_key("s")
        self.browser.wait_for(
            '!document.getElementById("date-popover").classList.contains("hidden") && '
            'document.activeElement?.id === "input-scheduled"'
        )
        self.browser.eval(
            'document.getElementById("input-scheduled").value = "2026-12-05";'
            'document.querySelector(\'.quick-repeats[data-target="scheduled"] .chip-btn[data-repeat="+1w"]\').click();'
            'document.getElementById("input-scheduled").focus();'
        )
        self.browser.wait_for(
            'document.getElementById("input-scheduled-repeat-type").value === "+" && '
            'document.getElementById("input-scheduled-repeat-val").value === "1" && '
            'document.getElementById("input-scheduled-repeat-unit").value === "w"'
        )
        self.browser.press_key("Enter")
        self.browser.wait_for(
            'document.getElementById("date-popover").classList.contains("hidden") && '
            'document.querySelector(".org-node[data-node-id=\\"n0\\"] .node-dates")?.textContent.includes("2026-12-05") && '
            'document.querySelector(".org-node[data-node-id=\\"n0\\"] .node-dates")?.textContent.includes("+1w")'
        )

        # Reload and confirm scheduled date + repeater persisted
        self.browser.navigate(self.base_url)
        self.browser.wait_for('document.querySelectorAll("#file-list .file-row").length >= 3')
        self.browser.eval(
            'document.querySelector(\'#file-list .file-row[data-sidebar-key="inbox.org"] .file-btn\').click()'
        )
        self.browser.wait_for(
            'document.querySelector(".org-node[data-node-id=\\"n0\\"] .node-dates")?.textContent.includes("2026-12-05") && '
            'document.querySelector(".org-node[data-node-id=\\"n0\\"] .node-dates")?.textContent.includes("+1w")'
        )

        # Cycle .todo-badge TODO -> WAITING -> DONE; repeat-on-DONE shifts date to 2026-12-12 and stays TODO
        self.browser.eval(
            'document.querySelector(".org-node[data-node-id=\\"n0\\"] .todo-badge").click()'
        )
        self.browser.wait_for(
            'document.querySelector(".org-node[data-node-id=\\"n0\\"] .todo-badge")?.textContent.trim() === "WAITING"'
        )
        self.browser.eval(
            'document.querySelector(".org-node[data-node-id=\\"n0\\"] .todo-badge").click()'
        )
        self.browser.wait_for(
            'document.querySelector(".org-node[data-node-id=\\"n0\\"] .todo-badge")?.textContent.trim() === "TODO" && '
            'document.querySelector(".org-node[data-node-id=\\"n0\\"] .node-dates")?.textContent.includes("2026-12-12")'
        )

        # Agenda view: select an agenda item via ArrowDown, then 't' opens #tag-popover and 's' opens #date-popover
        self.browser.eval('document.getElementById("nav-agenda").click()')
        self.browser.wait_for(
            '!document.getElementById("agenda-view").classList.contains("hidden") && '
            'document.querySelectorAll("#agenda-view .agenda-item").length >= 1'
        )
        self.browser.press_key("ArrowDown")
        self.browser.wait_for('document.querySelector("#agenda-view .agenda-item.selected") !== null')
        self.browser.press_key("t")
        self.browser.wait_for('!document.getElementById("tag-popover").classList.contains("hidden")')
        self.browser.press_key("Escape")
        self.browser.wait_for('document.getElementById("tag-popover").classList.contains("hidden")')
        self.browser.press_key("s")
        self.browser.wait_for('!document.getElementById("date-popover").classList.contains("hidden")')
        self.browser.press_key("Escape")
        self.browser.wait_for('document.getElementById("date-popover").classList.contains("hidden")')

    def test_shift_arrow_cycles_todo_state_outline_and_agenda(self) -> None:
        self._open_home_ready()

        def open_inbox() -> None:
            self.browser.eval(
                'document.querySelector(\'#file-list .file-row[data-sidebar-key="inbox.org"] .file-btn\').click()'
            )
            self.browser.wait_for(
                'document.querySelector("#view-title").textContent === "inbox.org" && '
                'document.querySelector(".org-node.selected")?.dataset.nodeId === "n0"'
            )

        def assert_n0_badge(expected: str) -> None:
            self.browser.wait_for(
                'document.querySelector(".org-node[data-node-id=\\"n0\\"] .todo-badge")'
                f'?.textContent.trim() === {json.dumps(expected)}'
            )

        def reload_and_open_inbox() -> None:
            self.browser.navigate(self.base_url)
            self.browser.wait_for('document.querySelectorAll("#file-list .file-row").length >= 3')
            open_inbox()

        # 1. Outline view: inbox.org n0 starts as TODO
        open_inbox()
        assert_n0_badge("TODO")

        # Lowercase 'x' and unshifted 'X' must do nothing
        self.browser.press_key("x")
        time.sleep(0.15)
        assert_n0_badge("TODO")
        self.browser.press_key("X")
        time.sleep(0.15)
        assert_n0_badge("TODO")

        # Shift+ArrowRight cycles only NOTE <-> TODO <-> WAITING (never DONE)
        self.browser.press_key("ArrowRight", shift=True)
        assert_n0_badge("WAITING")
        self.browser.press_key("ArrowRight", shift=True)
        assert_n0_badge("NOTE")
        self.browser.press_key("ArrowRight", shift=True)
        assert_n0_badge("TODO")

        # Shift+ArrowLeft cycles backwards (never DONE)
        self.browser.press_key("ArrowLeft", shift=True)
        assert_n0_badge("NOTE")
        self.browser.press_key("ArrowLeft", shift=True)
        assert_n0_badge("WAITING")
        self.browser.press_key("ArrowLeft", shift=True)
        assert_n0_badge("TODO")

        # Shift+X marks DONE (persisted), Shift+X again reopens to TODO
        self.browser.press_key("X", shift=True)
        assert_n0_badge("DONE")
        reload_and_open_inbox()
        assert_n0_badge("DONE")
        self.browser.press_key("X", shift=True)
        assert_n0_badge("TODO")

        # DONE + Shift+ArrowLeft reopens to WAITING (last active keyword)
        self.browser.press_key("X", shift=True)
        assert_n0_badge("DONE")
        self.browser.press_key("ArrowLeft", shift=True)
        assert_n0_badge("WAITING")

        # DONE + Shift+ArrowRight reopens to NOTE (cycle[0])
        self.browser.press_key("X", shift=True)
        assert_n0_badge("DONE")
        self.browser.press_key("ArrowRight", shift=True)
        assert_n0_badge("NOTE")

        # Restore to TODO: NOTE -> TODO via Shift+ArrowRight
        self.browser.press_key("ArrowRight", shift=True)
        assert_n0_badge("TODO")

        # 2. Agenda view: select first dated TODO item via ArrowDown
        self.browser.eval('document.getElementById("nav-agenda").click()')
        self.browser.wait_for(
            '!document.getElementById("agenda-view").classList.contains("hidden") && '
            'document.querySelectorAll("#agenda-view .agenda-item").length >= 1'
        )
        self.browser.press_key("ArrowDown")
        self.browser.wait_for(
            'document.querySelector("#agenda-view .agenda-item.selected .todo-badge")'
            '?.textContent.trim() === "TODO"'
        )
        selected_key = self.browser.eval(
            'document.querySelector("#agenda-view .agenda-item.selected")?.dataset.agendaKey'
        )
        self.assertTrue(selected_key)

        def assert_agenda_selected_badge(expected: str, expect_done_class: Optional[bool] = None) -> None:
            done_cond = ""
            if expect_done_class is True:
                done_cond = ' && document.querySelector("#agenda-view .agenda-item.selected")?.classList.contains("is-done")'
            elif expect_done_class is False:
                done_cond = ' && !document.querySelector("#agenda-view .agenda-item.selected")?.classList.contains("is-done")'
            self.browser.wait_for(
                'document.querySelector("#agenda-view .agenda-item.selected")?.dataset.agendaKey === '
                f'{json.dumps(selected_key)} && '
                'document.querySelector("#agenda-view .agenda-item.selected .todo-badge")'
                f'?.textContent.trim() === {json.dumps(expected)}{done_cond}'
            )

        # Lowercase 'x' and unshifted 'X' must do nothing in Agenda
        self.browser.press_key("x")
        time.sleep(0.15)
        assert_agenda_selected_badge("TODO")
        self.browser.press_key("X")
        time.sleep(0.15)
        assert_agenda_selected_badge("TODO")

        # Dated items stay visible in Agenda even as NOTE; DONE is never entered via Shift+Arrow
        self.browser.press_key("ArrowRight", shift=True)
        assert_agenda_selected_badge("WAITING")
        self.browser.press_key("ArrowRight", shift=True)
        assert_agenda_selected_badge("NOTE")
        self.browser.press_key("ArrowLeft", shift=True)
        assert_agenda_selected_badge("WAITING")
        self.browser.press_key("ArrowLeft", shift=True)
        assert_agenda_selected_badge("TODO")

        # Shift+X marks selected Agenda item DONE and keeps it visible with .is-done
        self.browser.press_key("X", shift=True)
        assert_agenda_selected_badge("DONE", expect_done_class=True)

        # Shift+X again reopens it in place to TODO (removes .is-done, no duplicate item)
        self.browser.press_key("X", shift=True)
        assert_agenda_selected_badge("TODO", expect_done_class=False)
        matching_count = self.browser.eval(
            'Array.from(document.querySelectorAll("#agenda-view .agenda-item"))'
            f'.filter(el => el.dataset.agendaKey === {json.dumps(selected_key)}).length'
        )
        self.assertEqual(matching_count, 1)

        # Shift+X again marks DONE (still visible), then clicking #nav-agenda clears retained DONE items
        self.browser.press_key("X", shift=True)
        assert_agenda_selected_badge("DONE", expect_done_class=True)
        self.browser.eval('document.getElementById("nav-agenda").click()')
        self.browser.wait_for(
            'Array.from(document.querySelectorAll("#agenda-view .agenda-item"))'
            f'.every(el => el.dataset.agendaKey !== {json.dumps(selected_key)})'
        )

        # 3. Repeating task: Shift+X advances the date by +1w and stays TODO
        self.browser.eval(
            """(async () => {
                const doc = await fetch("/api/files/inbox.org").then(r => r.json());
                const res = await fetch("/api/files/inbox.org/nodes/n0", {
                    method: "PATCH",
                    headers: { "Content-Type": "application/json", "X-OrgPort-Client": "1" },
                    body: JSON.stringify({
                        todo: "TODO",
                        scheduled: { date: "2026-12-05", repeater: "+1w" },
                        etag: doc.etag
                    })
                });
                return res.status;
            })()"""
        )
        reload_and_open_inbox()
        self.browser.wait_for(
            'document.querySelector(".org-node[data-node-id=\\"n0\\"] .node-dates")?.textContent.includes("2026-12-05") && '
            'document.querySelector(".org-node[data-node-id=\\"n0\\"] .node-dates")?.textContent.includes("+1w")'
        )
        self.browser.press_key("X", shift=True)
        self.browser.wait_for(
            'document.querySelector(".org-node[data-node-id=\\"n0\\"] .node-dates")?.textContent.includes("2026-12-12")'
        )
        assert_n0_badge("TODO")

        # 4. Shortcuts modal documents Shift + <- / -> and Shift + X (no standalone lowercase x)
        self.browser.press_key("?")
        self.browser.wait_for('!document.getElementById("shortcuts-modal").classList.contains("hidden")')
        has_shift_arrow_doc = self.browser.eval(
            'Array.from(document.querySelectorAll("#shortcuts-modal .shortcut-table tr"))'
            '.some(tr => tr.textContent.includes("Shift") && '
            'tr.textContent.includes("←") && tr.textContent.includes("→"))'
        )
        self.assertTrue(has_shift_arrow_doc, "#shortcuts-modal 應說明 Shift + ← / → 快捷鍵")
        has_shift_x_doc = self.browser.eval(
            'Array.from(document.querySelectorAll("#shortcuts-modal .shortcut-table tr"))'
            '.some(tr => { '
            'const kbds = Array.from(tr.querySelectorAll("kbd")).map(k => k.textContent.trim()); '
            'return kbds.includes("Shift") && kbds.includes("X") && tr.textContent.includes("DONE"); })'
        )
        self.assertTrue(has_shift_x_doc, "#shortcuts-modal 應說明 Shift + X（切換 DONE）快捷鍵")
        has_standalone_x = self.browser.eval(
            'Array.from(document.querySelectorAll("#shortcuts-modal kbd"))'
            '.some(k => k.textContent.trim() === "x")'
        )
        self.assertFalse(has_standalone_x, "#shortcuts-modal 不應保留單獨的小寫 x 快捷鍵")


if __name__ == "__main__":
    unittest.main()
