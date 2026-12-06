"use strict";

(() => {
  const STATE_CYCLE = ["", "TODO", "WAITING", "DONE"];
  const CAPTURE_NEW_FILE_VALUE = "__new__";
  const ORG_FILENAME_RE = /^[\w\u4e00-\u9fff\u3400-\u4dbf\- ]+\.org$/;

  const state = {
    mode: "agenda", // "agenda" | "outline" | "raw"
    files: [],
    currentFile: null,
    doc: null,
    agenda: null,
    collapsed: new Set(),
    foldPhase: 0, // 0: expanded, 1: level-1 only, 2: bodies collapsed
    bodiesCollapsed: false,
    focusRegion: "content", // "content" | "sidebar"
    sidebarSelectedKey: "__agenda__",
    agendaSelectedKey: null,
    agendaSessionCompleted: new Map(), // agendaKey -> { sectionKey, item }
    selectedNodeId: null,
    editingTitleId: null,
    editingBodyId: null,
    rawDirty: false,
    dateTarget: null, // { filename, nodeId, scheduled, deadline }
    tagTarget: null, // { filename, nodeId }
    tagSuggestions: [],
    imageInsertTarget: null, // { textarea, onAfterInsert }
    searchSelectedIdx: 0,
    searchResults: [],
    refileTarget: null, // { filename, nodeId, title, childCount }
    refileAllTargets: [],
    refileFiltered: [],
    refileSelectedIdx: 0,
    refileBusy: false,
  };

  // DOM Shortcuts
  const $ = (sel) => document.querySelector(sel);
  const elAppShell = $(".app-shell");
  const elSidebar = $("#sidebar");
  const elSidebarBackdrop = $("#sidebar-backdrop");
  const elFileList = $("#file-list");
  const elArchiveList = $("#archive-list");
  const elArchiveSection = $("#archive-section");
  const elNavAgenda = $("#nav-agenda");
  const elAgendaBadge = $("#agenda-badge");
  const elViewTitle = $("#view-title");
  const elViewSubtitle = $("#view-subtitle");
  const elFileToolbar = $("#file-toolbar");
  const elToggleRawLabel = $("#toggle-raw-label");
  const elBtnSaveRaw = $("#btn-save-raw");
  const elAgendaView = $("#agenda-view");
  const elOutlineView = $("#outline-view");
  const elRawView = $("#raw-view");
  const elRawEditor = $("#raw-editor");
  const elDatePopover = $("#date-popover");
  const elInputScheduled = $("#input-scheduled");
  const elInputScheduledRepeatType = $("#input-scheduled-repeat-type");
  const elInputScheduledRepeatVal = $("#input-scheduled-repeat-val");
  const elInputScheduledRepeatUnit = $("#input-scheduled-repeat-unit");
  const elInputDeadline = $("#input-deadline");
  const elInputDeadlineRepeatType = $("#input-deadline-repeat-type");
  const elInputDeadlineRepeatVal = $("#input-deadline-repeat-val");
  const elInputDeadlineRepeatUnit = $("#input-deadline-repeat-unit");
  const elTagPopover = $("#tag-popover");
  const elInputTags = $("#input-tags");
  const elTagSuggestions = $("#tag-suggestions");
  const elHiddenImgInput = $("#hidden-image-input");
  const elToastContainer = $("#toast-container");

  // --- Utilities ---

  function escapeHtml(str) {
    return String(str)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function todayIso() {
    const d = new Date();
    const yyyy = d.getFullYear();
    const mm = String(d.getMonth() + 1).padStart(2, "0");
    const dd = String(d.getDate()).padStart(2, "0");
    return `${yyyy}-${mm}-${dd}`;
  }

  function offsetDateIso(offsetSpec) {
    const d = new Date();
    if (offsetSpec === "next-monday") {
      const day = d.getDay(); // 0=Sun..6=Sat
      const daysUntilMon = ((8 - day) % 7) || 7;
      d.setDate(d.getDate() + daysUntilMon);
    } else {
      d.setDate(d.getDate() + Number(offsetSpec));
    }
    const yyyy = d.getFullYear();
    const mm = String(d.getMonth() + 1).padStart(2, "0");
    const dd = String(d.getDate()).padStart(2, "0");
    return `${yyyy}-${mm}-${dd}`;
  }

  function showToast(message, options = {}) {
    const toast = document.createElement("div");
    toast.className = `toast ${options.error ? "error" : ""}`;
    const span = document.createElement("span");
    span.textContent = message;
    toast.appendChild(span);

    if (options.actionLabel && typeof options.onAction === "function") {
      const btn = document.createElement("button");
      btn.className = "btn btn-xs btn-outline";
      btn.textContent = options.actionLabel;
      btn.onclick = () => {
        toast.remove();
        options.onAction();
      };
      toast.appendChild(btn);
    }

    elToastContainer.appendChild(toast);
    setTimeout(() => {
      if (toast.parentNode) toast.remove();
    }, options.duration || 3600);
  }

  async function apiFetch(url, options = {}) {
    const opts = {
      method: options.method || "GET",
      headers: {
        "X-OrgPort-Client": "1",
        ...(options.headers || {}),
      },
    };
    if (options.json !== undefined) {
      opts.headers["Content-Type"] = "application/json; charset=utf-8";
      opts.body = JSON.stringify(options.json);
    } else if (options.body !== undefined) {
      opts.body = options.body;
    }

    const res = await fetch(url, opts);
    let data = null;
    try {
      data = await res.json();
    } catch {
      data = null;
    }

    if (!res.ok) {
      const msg = (data && data.error) || `請求失敗 (${res.status})`;
      if (res.status === 409) {
        showToast(msg, {
          error: true,
          duration: 7000,
          actionLabel: "重新載入",
          onAction: () => {
            if (state.currentFile) openFile(state.currentFile, { keepMode: true });
          },
        });
      } else {
        showToast(msg, { error: true });
      }
      const err = new Error(msg);
      err.status = res.status;
      throw err;
    }
    return data;
  }

  function isTypingElement(el) {
    if (!el) return false;
    const tag = el.tagName;
    return tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || el.isContentEditable;
  }

  function isAnyOverlayOpen() {
    if (!$("#lightbox-modal").classList.contains("hidden")) return true;
    if (!elDatePopover.classList.contains("hidden")) return true;
    if (!elTagPopover.classList.contains("hidden")) return true;
    return Array.from(document.querySelectorAll(".modal-backdrop")).some(
      (m) => !m.classList.contains("hidden")
    );
  }

  function syncFocusRegionClass() {
    if (elAppShell) {
      elAppShell.classList.toggle("focus-sidebar", state.focusRegion === "sidebar");
    }
  }

  function blurActiveButton() {
    const active = document.activeElement;
    if (active && active.tagName === "BUTTON") {
      active.blur();
    }
  }

  function getSidebarNavItems() {
    const items = [{ type: "agenda", key: "__agenda__" }];
    const regularFiles = state.files.filter((f) => !f.is_archive);
    const archiveFiles = state.files.filter((f) => f.is_archive);
    regularFiles.forEach((f) => items.push({ type: "file", key: f.name, name: f.name }));
    archiveFiles.forEach((f) => items.push({ type: "file", key: f.name, name: f.name }));
    return items;
  }

  function selectOutlineNode(nodeId, scroll = true) {
    state.selectedNodeId = nodeId;
    document.querySelectorAll(".org-node.selected").forEach((el) => el.classList.remove("selected"));
    if (!nodeId) return;
    const el = document.querySelector(`.org-node[data-node-id="${CSS.escape(nodeId)}"]`);
    if (el) {
      el.classList.add("selected");
      if (scroll) el.scrollIntoView({ block: "nearest" });
    }
  }

  function selectAgendaItem(itemEl, scroll = true) {
    document.querySelectorAll(".agenda-item.selected").forEach((el) => el.classList.remove("selected"));
    if (!itemEl) {
      state.agendaSelectedKey = null;
      return;
    }
    state.agendaSelectedKey = itemEl.dataset.agendaKey || null;
    itemEl.classList.add("selected");
    if (scroll) itemEl.scrollIntoView({ block: "nearest" });
  }

  function enterSidebarFocus() {
    state.focusRegion = "sidebar";
    state.sidebarSelectedKey =
      state.mode === "agenda" ? "__agenda__" : (state.currentFile || "__agenda__");
    blurActiveButton();
    syncFocusRegionClass();
    renderSidebar();
    const focused = elSidebar.querySelector(".kbd-focused");
    if (focused) focused.scrollIntoView({ block: "nearest" });
  }

  function enterContentFocus() {
    state.focusRegion = "content";
    blurActiveButton();
    syncFocusRegionClass();
    renderSidebar();
    if (state.mode === "outline") {
      const visible = getVisibleNodes(state.doc?.nodes || []);
      if (visible.length === 0) {
        selectOutlineNode(null, false);
        return;
      }
      const targetId = visible.some((n) => n.id === state.selectedNodeId)
        ? state.selectedNodeId
        : visible[0].id;
      selectOutlineNode(targetId, true);
    } else if (state.mode === "agenda") {
      const visibleItems = Array.from(
        elAgendaView.querySelectorAll(".agenda-group:not(.collapsed) .agenda-item")
      );
      if (visibleItems.length === 0) {
        selectAgendaItem(null, false);
        return;
      }
      const matched =
        visibleItems.find((el) => el.dataset.agendaKey === state.agendaSelectedKey) ||
        visibleItems[0];
      selectAgendaItem(matched, true);
    }
  }

  function findAgendaEntryByKey(agendaKey) {
    const ag = state.agenda;
    if (!ag || !agendaKey) return null;
    for (const secKey of ["overdue", "today", "upcoming", "waiting", "unscheduled"]) {
      const items = ag[secKey] || [];
      for (const item of items) {
        if (`${item.filename}::${item.node_id}` === agendaKey) {
          return { sectionKey: secKey, item };
        }
      }
    }
    return null;
  }

  function findAgendaItemByKey(agendaKey) {
    return findAgendaEntryByKey(agendaKey)?.item || null;
  }

  function isAgendaItemDone(item) {
    if (!item || !item.todo) return false;
    const done = item.done_keywords?.length ? item.done_keywords : ["DONE"];
    return done.includes(item.todo);
  }

  function buildUpdatedAgendaItem(baseItem, updatedNode, docRes) {
    return {
      ...baseItem,
      todo: updatedNode.todo,
      priority: updatedNode.priority,
      title: updatedNode.title,
      tags: Array.isArray(updatedNode.tags) ? updatedNode.tags : baseItem.tags,
      scheduled: updatedNode.scheduled ?? null,
      deadline: updatedNode.deadline ?? null,
      checklist_stats: updatedNode.checklist_stats || baseItem.checklist_stats,
      outline_path: updatedNode.outline_path || baseItem.outline_path,
      active_keywords: docRes?.active_keywords || baseItem.active_keywords || ["TODO", "WAITING"],
      done_keywords: docRes?.done_keywords || baseItem.done_keywords || ["DONE"],
    };
  }

  function syncAgendaSessionCompleted(filename, nodeId, docRes) {
    const agendaKey = `${filename}::${nodeId}`;
    const entry = state.agendaSessionCompleted.get(agendaKey);
    if (!entry || !docRes || !Array.isArray(docRes.nodes)) return;
    const updatedNode = docRes.nodes.find((n) => n.id === nodeId);
    if (!updatedNode) {
      state.agendaSessionCompleted.delete(agendaKey);
      return;
    }
    const doneKeywords = docRes.done_keywords || ["DONE"];
    if (doneKeywords.includes(updatedNode.todo)) {
      entry.item = buildUpdatedAgendaItem(entry.item, updatedNode, docRes);
    } else {
      state.agendaSessionCompleted.delete(agendaKey);
    }
  }

  function notifyIfRepeaterAdvanced(prevNode, targetDone, updatedDoc, nodeId) {
    if (!prevNode || !updatedDoc || !Array.isArray(updatedDoc.nodes)) return;
    const hadRepeater = Boolean(
      (prevNode.scheduled && prevNode.scheduled.repeater) ||
      (prevNode.deadline && prevNode.deadline.repeater)
    );
    if (!hadRepeater) return;
    const doneKeywords = updatedDoc.done_keywords || ["DONE"];
    if (!doneKeywords.includes(targetDone)) return;
    const updatedNode = updatedDoc.nodes.find((n) => n.id === nodeId);
    if (!updatedNode || doneKeywords.includes(updatedNode.todo)) return;
    const nextDate = updatedNode.scheduled?.date || updatedNode.deadline?.date || "";
    showToast(
      nextDate
        ? `已完成本次重複項目，日期已推進至 ${nextDate}`
        : "已完成本次重複項目，日期已推進"
    );
  }

  function nextTodoState(current, doc, delta = 1, includeDone = true) {
    const active = doc?.active_keywords?.length ? doc.active_keywords : ["TODO", "WAITING"];
    const done = doc?.done_keywords?.length ? doc.done_keywords : ["DONE"];
    const cycle = includeDone ? ["", ...active, ...done] : ["", ...active];
    const idx = cycle.indexOf(current || "");
    const base = idx === -1 ? (delta > 0 ? -1 : 0) : idx;
    return cycle[(base + delta + cycle.length) % cycle.length];
  }

  function toggleDoneState(current, doc) {
    const active = doc?.active_keywords?.length ? doc.active_keywords : ["TODO", "WAITING"];
    const done = doc?.done_keywords?.length ? doc.done_keywords : ["DONE"];
    if (done.includes(current || "")) {
      return active[0] || "";
    }
    return done[0] || "DONE";
  }

  async function setAgendaItemTodo(item, targetTodo) {
    if (!item) return;
    const agendaKey = `${item.filename}::${item.node_id}`;
    const currentEntry = findAgendaEntryByKey(agendaKey);
    const sectionKey = currentEntry?.sectionKey || "today";
    const res = await apiFetch(
      `/api/files/${encodeURIComponent(item.filename)}/nodes/${encodeURIComponent(item.node_id)}`,
      { method: "PATCH", json: { todo: targetTodo } }
    );
    const updatedNode = (res?.nodes || []).find((n) => n.id === item.node_id);
    const doneKeywords = res?.done_keywords || ["DONE"];
    if (updatedNode && doneKeywords.includes(updatedNode.todo)) {
      state.agendaSessionCompleted.set(agendaKey, {
        sectionKey,
        item: buildUpdatedAgendaItem(item, updatedNode, res),
      });
    } else {
      state.agendaSessionCompleted.delete(agendaKey);
    }
    notifyIfRepeaterAdvanced(item, targetTodo, res, item.node_id);
    await Promise.all([loadAgenda({ preserveSessionCompleted: true }), refreshSidebarFiles()]);
  }

  async function setOutlineNodeTodo(node, targetTodo) {
    if (!node || !state.currentFile) return;
    const res = await patchNode(state.currentFile, node.id, { todo: targetTodo });
    notifyIfRepeaterAdvanced(node, targetTodo, res, node.id);
  }

  async function cycleAgendaItemTodo(item, delta = 1, includeDone = true) {
    if (!item) return;
    await setAgendaItemTodo(item, nextTodoState(item.todo, item, delta, includeDone));
  }

  async function cycleOutlineNodeTodo(node, delta = 1, includeDone = true) {
    if (!node || !state.currentFile) return;
    await setOutlineNodeTodo(node, nextTodoState(node.todo, state.doc, delta, includeDone));
  }

  function badgeClassForTodo(todo, doc) {
    if (!todo) return "state-NONE";
    if (doc && doc.done_keywords && doc.done_keywords.includes(todo)) return "state-DONE";
    if (todo === "DONE") return "state-DONE";
    if (todo === "WAITING") return "state-WAITING";
    return "state-TODO";
  }

  // --- Image Upload & Textarea Insertion ---

  function insertTextAtCursor(textarea, text) {
    const start = textarea.selectionStart ?? textarea.value.length;
    const end = textarea.selectionEnd ?? textarea.value.length;
    const before = textarea.value.slice(0, start);
    const after = textarea.value.slice(end);
    const needLeadingNewline = before.length > 0 && !before.endsWith("\n") ? "\n" : "";
    const insertion = `${needLeadingNewline}${text}\n`;
    textarea.value = before + insertion + after;
    const newPos = before.length + insertion.length;
    textarea.setSelectionRange(newPos, newPos);
    textarea.dispatchEvent(new Event("input", { bubbles: true }));
  }

  async function uploadImageFile(file) {
    const allowed = new Set(["image/png", "image/jpeg", "image/jpg", "image/gif", "image/webp"]);
    const ctype = (file.type || "").toLowerCase();
    if (!allowed.has(ctype) && !/\.(png|jpe?g|gif|webp)$/i.test(file.name || "")) {
      showToast("僅支援 PNG / JPG / GIF / WebP 圖片", { error: true });
      return null;
    }
    const headers = {
      "Content-Type": ctype || "image/png",
    };
    if (file.name) {
      headers["X-Filename"] = encodeURIComponent(file.name);
    }
    return apiFetch("/api/assets", {
      method: "POST",
      headers,
      body: file,
    });
  }

  async function handleImageFilesForTextarea(files, textarea, onAfterInsert) {
    for (const file of files) {
      if (!file.type.startsWith("image/") && !/\.(png|jpe?g|gif|webp)$/i.test(file.name || "")) {
        continue;
      }
      showToast("正在上傳圖片...");
      try {
        const asset = await uploadImageFile(file);
        if (asset && asset.org_link) {
          insertTextAtCursor(textarea, asset.org_link);
          showToast(`已插入圖片：${asset.filename}`);
          if (typeof onAfterInsert === "function") onAfterInsert(asset);
        }
      } catch {
        // Error toast already shown by apiFetch
      }
    }
  }

  function bindImagePasteAndDrop(textarea, onAfterInsert) {
    if (!textarea || textarea.dataset.imgBound === "1") return;
    textarea.dataset.imgBound = "1";

    textarea.addEventListener("paste", async (e) => {
      const items = e.clipboardData && e.clipboardData.items;
      if (!items) return;
      const imgFiles = [];
      for (const item of items) {
        if (item.kind === "file" && item.type.startsWith("image/")) {
          const f = item.getAsFile();
          if (f) imgFiles.push(f);
        }
      }
      if (imgFiles.length > 0) {
        e.preventDefault();
        await handleImageFilesForTextarea(imgFiles, textarea, onAfterInsert);
      }
    });

    textarea.addEventListener("dragover", (e) => {
      if (e.dataTransfer && Array.from(e.dataTransfer.types).includes("Files")) {
        e.preventDefault();
        textarea.classList.add("drop-active");
      }
    });

    textarea.addEventListener("dragleave", () => {
      textarea.classList.remove("drop-active");
    });

    textarea.addEventListener("drop", async (e) => {
      textarea.classList.remove("drop-active");
      const files = e.dataTransfer && e.dataTransfer.files;
      if (!files || files.length === 0) return;
      const hasImage = Array.from(files).some(
        (f) => f.type.startsWith("image/") || /\.(png|jpe?g|gif|webp)$/i.test(f.name || "")
      );
      if (hasImage) {
        e.preventDefault();
        await handleImageFilesForTextarea(Array.from(files), textarea, onAfterInsert);
      }
    });
  }

  function triggerImagePicker(textarea, onAfterInsert) {
    state.imageInsertTarget = { textarea, onAfterInsert };
    elHiddenImgInput.value = "";
    elHiddenImgInput.click();
  }

  elHiddenImgInput.addEventListener("change", async () => {
    const files = Array.from(elHiddenImgInput.files || []);
    if (files.length && state.imageInsertTarget) {
      const { textarea, onAfterInsert } = state.imageInsertTarget;
      await handleImageFilesForTextarea(files, textarea, onAfterInsert);
    }
    state.imageInsertTarget = null;
  });

  // --- Safe Org Rich Text Formatting (XSS-safe) ---

  function extractSafeAssetUrl(rawTarget) {
    const m = rawTarget.trim().match(/^(?:file:)?(?:\.\/)?assets\/([A-Za-z0-9_.\-]+)$/);
    if (!m) return null;
    if (!/\.(png|jpe?g|gif|webp)$/i.test(m[1])) return null;
    return `/assets/${encodeURIComponent(m[1])}`;
  }

  function formatInlineOrgHtml(rawText) {
    // Tokenize [[target][label]], [[target]], and bare https?:// URLs cleanly before escaping.
    const tokenRe = /\[\[([^\[\]]+)\](?:\[([^\[\]]+)\])?\]|(https?:\/\/[^\s<>\]]+)/g;
    let out = "";
    let lastIdx = 0;
    let match;
    while ((match = tokenRe.exec(rawText)) !== null) {
      if (match.index > lastIdx) {
        out += escapeHtml(rawText.slice(lastIdx, match.index));
      }
      if (match[1]) {
        const target = match[1].trim();
        const label = match[2] !== undefined ? match[2].trim() : "";
        const assetUrl = extractSafeAssetUrl(target);
        if (assetUrl) {
          const cap = escapeHtml(label || target.replace(/^(?:file:)?(?:\.\/)?assets\//, ""));
          out +=
            `<figure class="org-image-figure">` +
            `<img class="org-image-thumb" src="${assetUrl}" alt="${cap}" data-caption="${cap}" loading="lazy">` +
            (label ? `<figcaption class="org-image-caption">${cap}</figcaption>` : "") +
            `</figure>`;
        } else if (/^https?:\/\//i.test(target)) {
          const safeHref = escapeHtml(target);
          const safeLabel = escapeHtml(label || target);
          out += `<a class="org-link" href="${safeHref}" target="_blank" rel="noopener noreferrer">${safeLabel}</a>`;
        } else {
          out += escapeHtml(match[0]);
        }
      } else if (match[3]) {
        const safeHref = escapeHtml(match[3]);
        out += `<a class="org-link" href="${safeHref}" target="_blank" rel="noopener noreferrer">${safeHref}</a>`;
      }
      lastIdx = tokenRe.lastIndex;
    }
    if (lastIdx < rawText.length) {
      out += escapeHtml(rawText.slice(lastIdx));
    }
    return out;
  }

  function renderBodyReadOnly(bodyText, nodeId) {
    const wrap = document.createElement("div");
    wrap.className = "node-body-wrap";

    const lines = bodyText.split("\n");
    const checklistRe = /^(\s*[-+*]\s+)\[([ Xx-])\]\s+(.*)$/;

    lines.forEach((line, lineIdx) => {
      if (line.trim() === "") {
        const blank = document.createElement("div");
        blank.className = "body-blank";
        wrap.appendChild(blank);
        return;
      }

      const cm = line.match(checklistRe);
      if (cm) {
        const checked = cm[2] === "X" || cm[2] === "x";
        const row = document.createElement("div");
        row.className = `checklist-row ${checked ? "checked" : ""}`;

        const cb = document.createElement("input");
        cb.type = "checkbox";
        cb.checked = checked;
        cb.addEventListener("change", (e) => {
          e.stopPropagation();
          runNodeAction(state.currentFile, nodeId, {
            action: "toggle_checklist",
            line_index: lineIdx,
          });
        });

        const textSpan = document.createElement("span");
        textSpan.className = "checklist-text";
        textSpan.innerHTML = formatInlineOrgHtml(cm[3]);

        row.appendChild(cb);
        row.appendChild(textSpan);
        wrap.appendChild(row);
        return;
      }

      const p = document.createElement("div");
      p.className = "body-line";
      p.innerHTML = formatInlineOrgHtml(line);
      wrap.appendChild(p);
    });

    // Click image thumbnail -> Lightbox
    wrap.querySelectorAll(".org-image-thumb").forEach((img) => {
      img.addEventListener("click", (e) => {
        e.stopPropagation();
        openLightbox(img.src, img.dataset.caption || "");
      });
    });

    // Double click body -> enter edit mode (unless clicking link/checkbox/image)
    wrap.addEventListener("dblclick", (e) => {
      if (e.target.closest("input, a, img, button")) return;
      startEditBody(nodeId);
    });

    return wrap;
  }

  // --- Data Loading ---

  async function refreshSidebarFiles() {
    const data = await apiFetch("/api/files");
    state.files = data.files || [];
    renderSidebar();
    populateCaptureFileSelect();
  }

  async function loadAgenda(options = {}) {
    state.mode = "agenda";
    state.currentFile = null;
    state.doc = null;
    state.editingBodyId = null;
    state.editingTitleId = null;
    if (!options.preserveSessionCompleted) {
      state.agendaSessionCompleted.clear();
    }
    if (options.keepFocusRegion === "sidebar") {
      state.focusRegion = "sidebar";
    } else {
      state.focusRegion = "content";
      state.sidebarSelectedKey = "__agenda__";
      blurActiveButton();
    }
    const data = await apiFetch("/api/agenda");
    if (options.preserveSessionCompleted && state.agendaSessionCompleted.size > 0) {
      const presentKeys = new Set();
      for (const secKey of ["overdue", "today", "upcoming", "waiting", "unscheduled"]) {
        for (const it of data[secKey] || []) {
          presentKeys.add(`${it.filename}::${it.node_id}`);
        }
      }
      for (const [key, entry] of state.agendaSessionCompleted.entries()) {
        if (!presentKeys.has(key)) {
          const bucket = Array.isArray(data[entry.sectionKey]) ? entry.sectionKey : "today";
          data[bucket].push(entry.item);
        }
      }
    }
    state.agenda = data;
    syncFocusRegionClass();
    renderHeader();
    renderSidebar();
    renderMainView();
  }

  async function openFile(filename, options = {}) {
    const prevFile = state.currentFile;
    const data = await apiFetch(`/api/files/${encodeURIComponent(filename)}`);
    state.currentFile = data.filename;
    state.doc = data;
    state.rawDirty = false;
    if (!options.keepMode) {
      state.mode = "outline";
    }
    if (!options.keepEditors) {
      state.editingBodyId = null;
      state.editingTitleId = null;
    }
    if (options.keepFocusRegion === "sidebar") {
      state.focusRegion = "sidebar";
    } else {
      state.focusRegion = "content";
      state.sidebarSelectedKey = data.filename;
      blurActiveButton();
    }
    if (options.focusNodeId) {
      expandAncestorsOf(options.focusNodeId);
      state.selectedNodeId = options.focusNodeId;
    } else if (
      prevFile !== data.filename ||
      !(data.nodes || []).some((n) => n.id === state.selectedNodeId)
    ) {
      state.selectedNodeId = data.nodes && data.nodes[0] ? data.nodes[0].id : null;
    }
    syncFocusRegionClass();
    renderHeader();
    renderSidebar();
    renderMainView();

    if (options.focusNodeId) {
      requestAnimationFrame(() => {
        const el = document.querySelector(`.org-node[data-node-id="${CSS.escape(options.focusNodeId)}"]`);
        if (el) {
          el.scrollIntoView({ behavior: "smooth", block: "center" });
          el.classList.add("flash-highlight");
          setTimeout(() => el.classList.remove("flash-highlight"), 1700);
        }
      });
    }
    await refreshSidebarFiles();
  }

  function expandAncestorsOf(nodeId) {
    if (!state.doc || !state.doc.nodes) return;
    const byId = new Map(state.doc.nodes.map((n) => [n.id, n]));
    let cur = byId.get(nodeId);
    while (cur && cur.parent_id) {
      state.collapsed.delete(cur.parent_id);
      cur = byId.get(cur.parent_id);
    }
  }

  // --- Rendering ---

  function renderSidebar() {
    elNavAgenda.classList.toggle("active", state.mode === "agenda");
    elNavAgenda.classList.toggle(
      "kbd-focused",
      state.focusRegion === "sidebar" && state.sidebarSelectedKey === "__agenda__"
    );

    if (state.agenda) {
      const dueCount =
        (state.agenda.overdue || []).filter((x) => !isAgendaItemDone(x)).length +
        (state.agenda.today || []).filter((x) => !isAgendaItemDone(x)).length;
      elAgendaBadge.textContent = String(dueCount);
      elAgendaBadge.classList.toggle("hidden", dueCount === 0);
    }

    elFileList.innerHTML = "";
    elArchiveList.innerHTML = "";

    const regularFiles = state.files.filter((f) => !f.is_archive);
    const archiveFiles = state.files.filter((f) => f.is_archive);

    regularFiles.forEach((f) => {
      elFileList.appendChild(createFileRow(f, false));
    });

    elArchiveSection.classList.toggle("hidden", archiveFiles.length === 0);
    archiveFiles.forEach((f) => {
      elArchiveList.appendChild(createFileRow(f, true));
    });
  }

  function createFileRow(f, isArchive) {
    const li = document.createElement("li");
    const isActive = state.mode !== "agenda" && state.currentFile === f.name;
    const isKbdFocused =
      state.focusRegion === "sidebar" && state.sidebarSelectedKey === f.name;
    li.className = `file-row ${isActive ? "active" : ""} ${isKbdFocused ? "kbd-focused" : ""}`;
    li.dataset.sidebarKey = f.name;

    const btn = document.createElement("button");
    btn.className = "file-btn";
    btn.innerHTML = `<span>${isArchive ? "📦" : "📄"}</span><span class="file-name">${escapeHtml(f.name)}</span>`;
    if (f.todo_count > 0 && !isArchive) {
      const cnt = document.createElement("span");
      cnt.className = "nav-count";
      cnt.textContent = String(f.todo_count);
      btn.appendChild(cnt);
    }
    btn.onclick = () => {
      closeMobileSidebar();
      openFile(f.name);
    };
    li.appendChild(btn);

    if (!isArchive && state.files.filter((x) => !x.is_archive).length > 1) {
      const delBtn = document.createElement("button");
      delBtn.className = "icon-btn file-del-btn";
      delBtn.title = `刪除 ${f.name}`;
      delBtn.textContent = "🗑";
      delBtn.onclick = async (e) => {
        e.stopPropagation();
        if (!confirm(`確定要刪除「${f.name}」嗎？此動作無法復原。`)) return;
        await apiFetch(`/api/files/${encodeURIComponent(f.name)}`, { method: "DELETE" });
        showToast(`已刪除 ${f.name}`);
        if (state.currentFile === f.name) {
          await loadAgenda();
        }
        await refreshSidebarFiles();
      };
      li.appendChild(delBtn);
    }
    return li;
  }

  function renderHeader() {
    if (state.mode === "agenda") {
      elViewTitle.textContent = "Agenda 總覽";
      elViewSubtitle.textContent = state.agenda ? `基準日：${state.agenda.today_date}` : "";
      elFileToolbar.classList.add("hidden");
      return;
    }

    elFileToolbar.classList.remove("hidden");
    elViewTitle.textContent = state.currentFile || "";
    const todoTotal = (state.doc?.nodes || []).filter((n) =>
      (state.doc?.active_keywords || ["TODO", "WAITING"]).includes(n.todo)
    ).length;
    elViewSubtitle.textContent = `共 ${state.doc?.nodes?.length || 0} 個節點・${todoTotal} 項待辦`;

    const isRaw = state.mode === "raw";
    elToggleRawLabel.textContent = isRaw ? "返回大綱模式" : "檢視原始 .org";
    elBtnSaveRaw.classList.toggle("hidden", !isRaw);
    $("#btn-fold-cycle").classList.toggle("hidden", isRaw);
    $("#btn-add-root").classList.toggle("hidden", isRaw);
  }

  function renderMainView() {
    elAgendaView.classList.toggle("hidden", state.mode !== "agenda");
    elOutlineView.classList.toggle("hidden", state.mode !== "outline");
    elRawView.classList.toggle("hidden", state.mode !== "raw");

    if (state.mode === "agenda") {
      renderAgendaView();
    } else if (state.mode === "outline") {
      renderOutlineView();
    } else if (state.mode === "raw") {
      elRawEditor.value = state.doc?.raw || "";
      state.rawDirty = false;
    }
  }

  // --- Agenda Rendering ---

  function renderAgendaView() {
    elAgendaView.innerHTML = "";
    const ag = state.agenda;
    if (!ag) return;

    const sections = [
      { key: "overdue", title: "⚠️ 已逾期（Overdue）", items: ag.overdue || [], collapsed: false },
      { key: "today", title: "☀️ 今日待辦（Today）", items: ag.today || [], collapsed: false },
      { key: "upcoming", title: "📆 未來 7 天（Upcoming）", items: ag.upcoming || [], collapsed: false },
      { key: "waiting", title: "⏳ 等待中（Waiting）", items: ag.waiting || [], collapsed: false },
      { key: "unscheduled", title: "📝 未排程 TODO（Unscheduled）", items: ag.unscheduled || [], collapsed: true },
    ];

    sections.forEach((sec) => {
      const box = document.createElement("div");
      box.className = `agenda-group ${sec.key} ${sec.collapsed ? "collapsed" : ""}`;

      const header = document.createElement("div");
      header.className = "agenda-group-header";
      header.innerHTML = `<span class="agenda-group-title">${escapeHtml(sec.title)}</span><span class="nav-count">${sec.items.length}</span>`;
      header.onclick = () => box.classList.toggle("collapsed");
      box.appendChild(header);

      if (sec.items.length === 0) {
        const empty = document.createElement("div");
        empty.className = "agenda-empty";
        empty.textContent = "目前沒有項目";
        const wrap = document.createElement("ul");
        wrap.className = "agenda-list";
        wrap.appendChild(empty);
        box.appendChild(wrap);
      } else {
        const list = document.createElement("ul");
        list.className = "agenda-list";
        sec.items.forEach((item) => {
          list.appendChild(createAgendaItem(item));
        });
        box.appendChild(list);
      }

      elAgendaView.appendChild(box);
    });
  }

  function createAgendaItem(item) {
    const agendaKey = `${item.filename}::${item.node_id}`;
    const isDone = isAgendaItemDone(item);
    const li = document.createElement("li");
    li.className = `agenda-item ${state.agendaSelectedKey === agendaKey ? "selected" : ""} ${
      isDone ? "is-done" : ""
    }`;
    li.dataset.filename = item.filename;
    li.dataset.nodeId = item.node_id;
    li.dataset.agendaKey = agendaKey;
    li.dataset.scheduled = item.scheduled?.date || "";
    li.dataset.deadline = item.deadline?.date || "";

    const badge = document.createElement("button");
    badge.className = `todo-badge ${badgeClassForTodo(item.todo, item)}`;
    badge.textContent = item.todo || "NOTE";
    badge.title = "點擊切換狀態（Shift+←/→ 切換進行中狀態，Shift+X 標記完成）";
    badge.onclick = async (e) => {
      e.stopPropagation();
      await cycleAgendaItemTodo(item, 1, true);
    };
    li.appendChild(badge);

    const main = document.createElement("div");
    main.className = "agenda-main";
    main.onclick = () => openFile(item.filename, { focusNodeId: item.node_id });

    const titleLine = document.createElement("div");
    titleLine.className = "agenda-title-line";
    if (item.priority) {
      const pr = document.createElement("span");
      pr.className = "priority-pill";
      pr.textContent = `#${item.priority}`;
      titleLine.appendChild(pr);
    }
    const titleSpan = document.createElement("span");
    titleSpan.className = "agenda-title";
    titleSpan.textContent = item.title;
    titleLine.appendChild(titleSpan);

    if (item.checklist_stats && item.checklist_stats.total > 0) {
      const ck = document.createElement("span");
      ck.className = "cookie-pill";
      ck.textContent = `${item.checklist_stats.done}/${item.checklist_stats.total}`;
      titleLine.appendChild(ck);
    }

    (item.tags || []).forEach((tag) => {
      const tg = document.createElement("span");
      tg.className = "tag-pill editable";
      tg.textContent = `:${tag}:`;
      tg.title = "點擊編輯標籤 (t)";
      tg.onclick = (e) => {
        e.stopPropagation();
        openTagPopover(tg, item.filename, item.node_id, item.tags || []);
      };
      titleLine.appendChild(tg);
    });

    const meta = document.createElement("div");
    meta.className = "agenda-meta";
    const pathParts = [item.filename, ...(item.outline_path || [])];
    meta.textContent = pathParts.join(" › ");

    main.appendChild(titleLine);
    main.appendChild(meta);
    li.appendChild(main);

    const datesDiv = document.createElement("div");
    datesDiv.className = "node-dates";
    const today = todayIso();
    if (item.scheduled) {
      datesDiv.appendChild(
        createDatePill("排程", item.scheduled, today, (anchor) =>
          openDatePopover(anchor, item.filename, item.node_id, item.scheduled, item.deadline)
        )
      );
    }
    if (item.deadline) {
      datesDiv.appendChild(
        createDatePill("期限", item.deadline, today, (anchor) =>
          openDatePopover(anchor, item.filename, item.node_id, item.scheduled, item.deadline, "deadline")
        )
      );
    }
    if (!item.scheduled && !item.deadline) {
      const setBtn = document.createElement("button");
      setBtn.className = "date-pill";
      setBtn.textContent = "📅 排程";
      setBtn.onclick = (e) => {
        e.stopPropagation();
        openDatePopover(setBtn, item.filename, item.node_id, null, null);
      };
      datesDiv.appendChild(setBtn);
    }
    li.appendChild(datesDiv);

    return li;
  }

  function createDatePill(label, dateVal, today, onClick) {
    const dateStr = typeof dateVal === "string" ? dateVal : (dateVal?.date || "");
    const repeater = typeof dateVal === "object" && dateVal ? (dateVal.repeater || "") : "";
    const btn = document.createElement("button");
    btn.className = "date-pill";
    if (dateStr < today) btn.classList.add("is-overdue");
    else if (dateStr === today) btn.classList.add("is-today");
    btn.appendChild(document.createTextNode(`${label} ${dateStr}`));
    if (repeater) {
      const repSpan = document.createElement("span");
      repSpan.className = "repeat-badge";
      repSpan.textContent = `↻ ${repeater}`;
      btn.appendChild(repSpan);
    }
    btn.title = repeater ? `點擊調整排程或期限（週期 ${repeater}）` : "點擊調整排程或期限";
    btn.onclick = (e) => {
      e.stopPropagation();
      onClick(btn);
    };
    return btn;
  }

  // --- Outline Rendering ---

  function getVisibleNodes(nodes) {
    const visible = [];
    let hiddenBelowLevel = null;
    for (const node of nodes) {
      if (hiddenBelowLevel !== null) {
        if (node.level > hiddenBelowLevel) continue;
        hiddenBelowLevel = null;
      }
      visible.push(node);
      if (node.has_children && state.collapsed.has(node.id)) {
        hiddenBelowLevel = node.level;
      }
    }
    return visible;
  }

  function renderOutlineView() {
    elOutlineView.innerHTML = "";
    const doc = state.doc;
    if (!doc) return;

    if (doc.preamble && doc.preamble.trim()) {
      const pre = document.createElement("div");
      pre.className = "preamble-banner";
      pre.textContent = doc.preamble.trim();
      elOutlineView.appendChild(pre);
    }

    const card = document.createElement("div");
    card.className = "outline-card";

    const visibleNodes = getVisibleNodes(doc.nodes || []);
    if (visibleNodes.length === 0) {
      const empty = document.createElement("div");
      empty.className = "empty-hint";
      empty.textContent = "這個檔案目前沒有大綱項目，在下方輸入標題新增第一筆吧！";
      card.appendChild(empty);
    } else {
      visibleNodes.forEach((node) => {
        card.appendChild(createOutlineNodeEl(node, doc));
      });
    }

    // Inline quick-add root item bar
    const addBar = document.createElement("form");
    addBar.className = "inline-add-bar";
    const addInput = document.createElement("input");
    addInput.type = "text";
    addInput.placeholder = "＋ 新增頂層 TODO 項目（輸入標題後按 Enter）...";
    const addBtn = document.createElement("button");
    addBtn.type = "submit";
    addBtn.className = "btn btn-outline btn-sm";
    addBtn.textContent = "新增";
    addBar.appendChild(addInput);
    addBar.appendChild(addBtn);
    addBar.onsubmit = async (e) => {
      e.preventDefault();
      const title = addInput.value.trim();
      if (!title) return;
      await addNodeToCurrentFile({ title, todo: "TODO", level: 1 });
      addInput.value = "";
    };
    card.appendChild(addBar);

    elOutlineView.appendChild(card);
  }

  function createOutlineNodeEl(node, doc) {
    const isDone = (doc.done_keywords || ["DONE"]).includes(node.todo);
    const wrap = document.createElement("div");
    wrap.className = `org-node level-${Math.min(node.level, 5)} ${
      state.selectedNodeId === node.id ? "selected" : ""
    } ${isDone ? "is-done" : ""}`;
    wrap.style.setProperty("--depth", String(Math.max(0, node.level - 1)));
    wrap.dataset.nodeId = node.id;

    wrap.addEventListener("click", () => {
      if (state.focusRegion !== "content") {
        state.focusRegion = "content";
        syncFocusRegionClass();
        renderSidebar();
      }
      if (state.selectedNodeId !== node.id) {
        selectOutlineNode(node.id, false);
      }
    });

    const headRow = document.createElement("div");
    headRow.className = "node-head-row";

    // Fold / unfold chevron
    const foldBtn = document.createElement("button");
    foldBtn.className = `fold-btn ${node.has_children ? "" : "is-leaf"}`;
    const isCollapsed = state.collapsed.has(node.id);
    foldBtn.textContent = node.has_children ? (isCollapsed ? "▶" : "▼") : "•";
    foldBtn.title = node.has_children ? "折疊/展開 (Tab)" : "";
    foldBtn.onclick = (e) => {
      e.stopPropagation();
      if (!node.has_children) return;
      toggleNodeCollapse(node.id);
    };
    headRow.appendChild(foldBtn);

    // Status badge
    const badge = document.createElement("button");
    badge.className = `todo-badge ${badgeClassForTodo(node.todo, doc)}`;
    badge.textContent = node.todo || "NOTE";
    badge.title = "點擊切換狀態（Shift+←/→ 切換進行中狀態，Shift+X 標記完成）";
    badge.onclick = async (e) => {
      e.stopPropagation();
      await cycleOutlineNodeTodo(node, 1, true);
    };
    headRow.appendChild(badge);

    // Title + badges
    const titleWrap = document.createElement("div");
    titleWrap.className = "node-title-wrap";

    if (state.editingTitleId === node.id) {
      const inp = document.createElement("input");
      inp.type = "text";
      inp.className = "inline-title-input";
      inp.value = node.title;
      let committed = false;
      const commit = async () => {
        if (committed) return;
        committed = true;
        const val = inp.value.trim();
        state.editingTitleId = null;
        if (val && val !== node.title) {
          await patchNode(state.currentFile, node.id, { title: val });
        } else {
          renderOutlineView();
        }
      };
      inp.addEventListener("keydown", (e) => {
        if (e.key === "Enter") {
          e.preventDefault();
          commit();
        } else if (e.key === "Escape") {
          committed = true;
          state.editingTitleId = null;
          renderOutlineView();
        }
      });
      inp.addEventListener("blur", commit);
      titleWrap.appendChild(inp);
      requestAnimationFrame(() => {
        inp.focus();
        inp.select();
      });
    } else {
      if (node.priority) {
        const pr = document.createElement("span");
        pr.className = "priority-pill";
        pr.textContent = `#${node.priority}`;
        titleWrap.appendChild(pr);
      }

      const titleSpan = document.createElement("span");
      titleSpan.className = "node-title";
      titleSpan.textContent = node.title;
      titleSpan.title = "雙擊編輯標題";
      titleSpan.ondblclick = (e) => {
        e.stopPropagation();
        state.editingTitleId = node.id;
        renderOutlineView();
      };
      titleWrap.appendChild(titleSpan);

      if (node.checklist_stats && node.checklist_stats.total > 0) {
        const ck = document.createElement("span");
        ck.className = "cookie-pill";
        ck.textContent = `${node.checklist_stats.done}/${node.checklist_stats.total}`;
        titleWrap.appendChild(ck);
      }

      (node.tags || []).forEach((tag) => {
        const tg = document.createElement("span");
        tg.className = "tag-pill editable";
        tg.textContent = `:${tag}:`;
        tg.title = "點擊編輯標籤 (t)";
        tg.onclick = (e) => {
          e.stopPropagation();
          openTagPopover(tg, state.currentFile, node.id, node.tags || []);
        };
        titleWrap.appendChild(tg);
      });
    }
    headRow.appendChild(titleWrap);

    // Date pills
    const today = todayIso();
    const datesDiv = document.createElement("div");
    datesDiv.className = "node-dates";
    if (node.scheduled) {
      datesDiv.appendChild(
        createDatePill("排程", node.scheduled, today, (anchor) =>
          openDatePopover(anchor, state.currentFile, node.id, node.scheduled, node.deadline)
        )
      );
    }
    if (node.deadline) {
      datesDiv.appendChild(
        createDatePill("期限", node.deadline, today, (anchor) =>
          openDatePopover(anchor, state.currentFile, node.id, node.scheduled, node.deadline, "deadline")
        )
      );
    }
    headRow.appendChild(datesDiv);

    // Node action toolbar
    const actions = document.createElement("div");
    actions.className = "node-actions";

    const addActBtn = (label, title, onClick, actionAttr) => {
      const b = document.createElement("button");
      b.className = "icon-btn";
      b.textContent = label;
      b.title = title;
      if (actionAttr) b.dataset.action = actionAttr;
      b.onclick = (e) => {
        e.stopPropagation();
        onClick(b);
      };
      actions.appendChild(b);
    };

    addActBtn(
      "📅",
      "設定排程 (s) / 期限 (d)",
      (btn) => openDatePopover(btn, state.currentFile, node.id, node.scheduled, node.deadline),
      "date"
    );
    addActBtn(
      "🏷️",
      "編輯標籤 (t)",
      (btn) => openTagPopover(btn, state.currentFile, node.id, node.tags || []),
      "tags"
    );
    addActBtn("📝", "編輯筆記 / 貼上圖片 (e)", () => startEditBody(node.id));
    addActBtn("↳", "新增子項目", async () => {
      const title = prompt("輸入子項目名稱：");
      if (title && title.trim()) {
        state.collapsed.delete(node.id);
        await addNodeToCurrentFile({ title: title.trim(), todo: "TODO", parent_id: node.id });
      }
    });
    addActBtn("↑", "向上移動 (Alt+↑)", () => runNodeAction(state.currentFile, node.id, { action: "move_up" }));
    addActBtn("↓", "向下移動 (Alt+↓)", () => runNodeAction(state.currentFile, node.id, { action: "move_down" }));
    addActBtn("←", "升級 (Alt+←)", () => runNodeAction(state.currentFile, node.id, { action: "promote" }));
    addActBtn("→", "降級 (Alt+→)", () => runNodeAction(state.currentFile, node.id, { action: "demote" }));
    addActBtn("↪", "移動 / Reorg (m)", () => openRefileModal(state.currentFile, node));
    if (state.currentFile && state.currentFile.toLowerCase() !== "archive.org") {
      addActBtn("📦", "封存至 archive.org", async () => {
        await runNodeAction(state.currentFile, node.id, { action: "archive" });
        showToast("已封存至 archive.org");
      });
    }
    addActBtn("🗑", "刪除節點（含子項目）(Ctrl+D)", () => deleteNodeFromCurrentFile(node));

    headRow.appendChild(actions);
    wrap.appendChild(headRow);

    // Body section (editor OR rendered view)
    if (state.editingBodyId === node.id) {
      wrap.appendChild(createBodyEditorEl(node));
    } else if (node.body && node.body.trim() !== "" && !state.bodiesCollapsed) {
      wrap.appendChild(renderBodyReadOnly(node.body, node.id));
    }

    return wrap;
  }

  function createBodyEditorEl(node) {
    const box = document.createElement("div");
    box.className = "body-editor-box";

    const toolbar = document.createElement("div");
    toolbar.className = "body-editor-toolbar";
    toolbar.innerHTML = `<span>支援 Checklist <code>- [ ]</code> 與直接 <kbd>Ctrl+V</kbd> 貼上 / 拖曳圖片</span>`;

    const tools = document.createElement("div");
    tools.className = "body-editor-tools";

    const imgBtn = document.createElement("button");
    imgBtn.type = "button";
    imgBtn.className = "btn btn-ghost btn-xs";
    imgBtn.textContent = "🖼️ 插入圖片";

    const chkBtn = document.createElement("button");
    chkBtn.type = "button";
    chkBtn.className = "btn btn-ghost btn-xs";
    chkBtn.textContent = "☑ Checklist";

    tools.appendChild(chkBtn);
    tools.appendChild(imgBtn);
    toolbar.appendChild(tools);

    const ta = document.createElement("textarea");
    ta.className = "body-textarea";
    ta.value = node.body || "";
    ta.placeholder = "輸入筆記、- [ ] Checklist，或按 Ctrl+V 貼上截圖 / 拖曳圖片檔至此...";

    bindImagePasteAndDrop(ta);

    imgBtn.onclick = () => triggerImagePicker(ta);
    chkBtn.onclick = () => {
      insertTextAtCursor(ta, "- [ ] ");
      ta.focus();
    };

    const footer = document.createElement("div");
    footer.className = "body-editor-footer";
    footer.innerHTML = `<span><kbd>Ctrl+Enter</kbd> 儲存・<kbd>Esc</kbd> 取消</span>`;

    const footerBtns = document.createElement("div");
    footerBtns.className = "body-editor-tools";

    const cancelBtn = document.createElement("button");
    cancelBtn.type = "button";
    cancelBtn.className = "btn btn-ghost btn-xs";
    cancelBtn.textContent = "取消";
    cancelBtn.onclick = () => {
      state.editingBodyId = null;
      renderOutlineView();
    };

    const saveBtn = document.createElement("button");
    saveBtn.type = "button";
    saveBtn.className = "btn btn-primary btn-xs";
    saveBtn.textContent = "儲存筆記";
    const commitBody = async () => {
      state.editingBodyId = null;
      await patchNode(state.currentFile, node.id, { body: ta.value });
    };
    saveBtn.onclick = commitBody;

    ta.addEventListener("keydown", (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
        e.preventDefault();
        commitBody();
      } else if (e.key === "Escape") {
        e.preventDefault();
        state.editingBodyId = null;
        renderOutlineView();
      }
    });

    footerBtns.appendChild(cancelBtn);
    footerBtns.appendChild(saveBtn);
    footer.appendChild(footerBtns);

    box.appendChild(toolbar);
    box.appendChild(ta);
    box.appendChild(footer);

    requestAnimationFrame(() => {
      ta.focus();
      ta.selectionStart = ta.selectionEnd = ta.value.length;
    });

    return box;
  }

  function startEditBody(nodeId) {
    state.selectedNodeId = nodeId;
    state.editingBodyId = nodeId;
    renderOutlineView();
  }

  // --- Mutations ---

  async function addNodeToCurrentFile(payload) {
    if (!state.currentFile) return;
    const res = await apiFetch(`/api/files/${encodeURIComponent(state.currentFile)}/nodes`, {
      method: "POST",
      json: { ...payload, etag: state.doc?.etag },
    });
    state.doc = res;
    state.selectedNodeId = res.active_node_id || null;
    renderHeader();
    renderOutlineView();
    await refreshSidebarFiles();
  }

  async function patchNode(filename, nodeId, fields) {
    const body = { ...fields };
    if (state.currentFile === filename && state.doc?.etag) {
      body.etag = state.doc.etag;
    }
    const res = await apiFetch(
      `/api/files/${encodeURIComponent(filename)}/nodes/${encodeURIComponent(nodeId)}`,
      { method: "PATCH", json: body }
    );
    if (state.currentFile === filename) {
      state.doc = res;
      renderHeader();
      renderOutlineView();
    }
    await refreshSidebarFiles();
    return res;
  }

  async function runNodeAction(filename, nodeId, actionPayload) {
    const payload = { ...actionPayload };
    if (state.currentFile === filename && state.doc?.etag) {
      payload.etag = state.doc.etag;
    }
    const res = await apiFetch(
      `/api/files/${encodeURIComponent(filename)}/nodes/${encodeURIComponent(nodeId)}/action`,
      { method: "POST", json: payload }
    );
    if (state.currentFile === filename) {
      state.doc = res;
      if (res.active_node_id) state.selectedNodeId = res.active_node_id;
      renderHeader();
      renderOutlineView();
    }
    await refreshSidebarFiles();
  }

  async function deleteNodeFromCurrentFile(node) {
    if (!state.currentFile || !node) return;
    if (!confirm(`確定要刪除「${node.title}」及其所有子項目嗎？`)) return;
    const res = await apiFetch(
      `/api/files/${encodeURIComponent(state.currentFile)}/nodes/${encodeURIComponent(node.id)}?etag=${encodeURIComponent(state.doc?.etag || "")}`,
      { method: "DELETE" }
    );
    state.doc = res;
    const validIds = new Set((res.nodes || []).map((n) => n.id));
    for (const id of Array.from(state.collapsed)) {
      if (!validIds.has(id)) state.collapsed.delete(id);
    }
    state.selectedNodeId = res.active_node_id || null;
    renderHeader();
    renderOutlineView();
    await refreshSidebarFiles();
  }

  function toggleNodeCollapse(nodeId) {
    if (state.collapsed.has(nodeId)) state.collapsed.delete(nodeId);
    else state.collapsed.add(nodeId);
    renderOutlineView();
  }

  function cycleGlobalFold() {
    if (!state.doc || !state.doc.nodes) return;
    state.foldPhase = (state.foldPhase + 1) % 3;
    if (state.foldPhase === 0) {
      state.collapsed.clear();
      state.bodiesCollapsed = false;
      showToast("已全部展開");
    } else if (state.foldPhase === 1) {
      state.collapsed.clear();
      state.doc.nodes.forEach((n) => {
        if (n.has_children) state.collapsed.add(n.id);
      });
      state.bodiesCollapsed = true;
      showToast("已收合為大綱總覽");
    } else {
      state.collapsed.clear();
      state.bodiesCollapsed = true;
      showToast("已展開全部標題（隱藏內文）");
    }
    renderOutlineView();
  }

  // --- Raw Mode ---

  async function saveRawEditor() {
    if (!state.currentFile) return;
    const res = await apiFetch(`/api/files/${encodeURIComponent(state.currentFile)}/raw`, {
      method: "PUT",
      json: { raw: elRawEditor.value, etag: state.doc?.etag },
    });
    state.doc = res;
    state.rawDirty = false;
    renderHeader();
    await refreshSidebarFiles();
    showToast("已儲存原始 .org 檔案");
  }

  async function toggleRawMode() {
    if (!state.currentFile) return;
    if (state.mode === "outline") {
      state.mode = "raw";
      renderHeader();
      renderMainView();
      elRawEditor.focus();
    } else if (state.mode === "raw") {
      if (state.rawDirty) {
        await saveRawEditor();
      }
      state.mode = "outline";
      renderHeader();
      renderMainView();
    }
  }

  // --- Date & Tag Popovers ---

  function positionPopover(popoverEl, anchorEl) {
    popoverEl.classList.remove("hidden");
    const rect = anchorEl.getBoundingClientRect();
    const popW = popoverEl.offsetWidth || 324;
    const popH = popoverEl.offsetHeight || 280;
    const left = Math.min(window.innerWidth - popW - 12, Math.max(12, rect.left));
    const top = Math.min(window.innerHeight - popH - 12, Math.max(12, rect.bottom + 6));
    popoverEl.style.left = `${left}px`;
    popoverEl.style.top = `${top}px`;
  }

  function getRepeatEls(kind) {
    if (kind === "deadline") {
      return {
        dateEl: elInputDeadline,
        typeEl: elInputDeadlineRepeatType,
        valEl: elInputDeadlineRepeatVal,
        unitEl: elInputDeadlineRepeatUnit,
      };
    }
    return {
      dateEl: elInputScheduled,
      typeEl: elInputScheduledRepeatType,
      valEl: elInputScheduledRepeatVal,
      unitEl: elInputScheduledRepeatUnit,
    };
  }

  function parseRepeaterToken(repeater) {
    const m = String(repeater || "").trim().match(/^(\+\+|\.\+|\+)([1-9]\d{0,2})([hdwmy])$/);
    if (!m) {
      return { type: "", val: "1", unit: "d" };
    }
    return { type: m[1], val: m[2], unit: m[3] };
  }

  function syncRepeatControls(kind, autoFillDate = false) {
    const { dateEl, typeEl, valEl, unitEl } = getRepeatEls(kind);
    const hasRepeat = Boolean(typeEl.value);
    valEl.disabled = !hasRepeat;
    unitEl.disabled = !hasRepeat;
    if (hasRepeat && autoFillDate && !dateEl.value) {
      dateEl.value = todayIso();
    }
    const curToken = hasRepeat ? `${typeEl.value}${valEl.value}${unitEl.value}` : "";
    elDatePopover
      .querySelectorAll(`.quick-repeats[data-target="${kind}"] .chip-btn`)
      .forEach((chip) => {
        chip.classList.toggle("active", Boolean(curToken && chip.dataset.repeat === curToken));
      });
  }

  function setDateRepeatInputs(kind, repeater) {
    const { typeEl, valEl, unitEl } = getRepeatEls(kind);
    const parsed = parseRepeaterToken(repeater);
    typeEl.value = parsed.type;
    valEl.value = parsed.val;
    if (parsed.unit && !Array.from(unitEl.options).some((o) => o.value === parsed.unit)) {
      const opt = document.createElement("option");
      opt.value = parsed.unit;
      opt.textContent = parsed.unit === "h" ? "時" : parsed.unit;
      unitEl.appendChild(opt);
    }
    unitEl.value = parsed.unit || "d";
    syncRepeatControls(kind, false);
  }

  function openDatePopover(anchorEl, filename, nodeId, scheduled, deadline, focusField = "scheduled") {
    closeTagPopover();
    state.dateTarget = {
      filename,
      nodeId,
      scheduled: scheduled || null,
      deadline: deadline || null,
    };
    elInputScheduled.value = scheduled?.date || "";
    elInputDeadline.value = deadline?.date || "";
    setDateRepeatInputs("scheduled", scheduled?.repeater || "");
    setDateRepeatInputs("deadline", deadline?.repeater || "");

    positionPopover(elDatePopover, anchorEl);
    requestAnimationFrame(() => {
      const targetInput = focusField === "deadline" ? elInputDeadline : elInputScheduled;
      targetInput.focus();
    });
  }

  function closeDatePopover() {
    if (document.activeElement && elDatePopover.contains(document.activeElement)) {
      document.activeElement.blur();
    }
    elDatePopover.classList.add("hidden");
    state.dateTarget = null;
  }

  $("#btn-close-date-popover").onclick = closeDatePopover;
  elDatePopover.querySelectorAll("[data-clear]").forEach((btn) => {
    btn.onclick = () => {
      const target = btn.dataset.clear;
      if (target === "scheduled" || target === "deadline") {
        const { dateEl } = getRepeatEls(target);
        dateEl.value = "";
        setDateRepeatInputs(target, "");
      }
    };
  });
  elDatePopover.querySelectorAll(".quick-dates").forEach((group) => {
    const target = group.dataset.target;
    group.querySelectorAll(".chip-btn").forEach((chip) => {
      chip.onclick = () => {
        const val = offsetDateIso(chip.dataset.offset);
        if (target === "scheduled") elInputScheduled.value = val;
        if (target === "deadline") elInputDeadline.value = val;
      };
    });
  });
  elDatePopover.querySelectorAll(".quick-repeats").forEach((group) => {
    const target = group.dataset.target;
    group.querySelectorAll(".chip-btn").forEach((chip) => {
      chip.onclick = () => {
        const { dateEl, typeEl, valEl, unitEl } = getRepeatEls(target);
        const curToken = typeEl.value ? `${typeEl.value}${valEl.value}${unitEl.value}` : "";
        if (curToken === chip.dataset.repeat) {
          setDateRepeatInputs(target, "");
        } else {
          setDateRepeatInputs(target, chip.dataset.repeat || "");
          if (!dateEl.value) dateEl.value = todayIso();
        }
      };
    });
  });

  ["scheduled", "deadline"].forEach((kind) => {
    const { typeEl, valEl, unitEl } = getRepeatEls(kind);
    typeEl.addEventListener("change", () => syncRepeatControls(kind, true));
    valEl.addEventListener("input", () => syncRepeatControls(kind, false));
    unitEl.addEventListener("change", () => syncRepeatControls(kind, false));
  });

  function buildTimestampPayload(kind, origObj) {
    const { dateEl, typeEl, valEl, unitEl } = getRepeatEls(kind);
    const dateStr = dateEl.value.trim();
    if (!dateStr) return { ok: true, value: null };

    const repType = typeEl.value;
    let repeater = "";
    if (repType) {
      const valNum = Number(valEl.value);
      if (!Number.isInteger(valNum) || valNum < 1 || valNum > 999) {
        return { ok: false, error: "重複間隔必須為 1 到 999 的整數" };
      }
      repeater = `${repType}${valNum}${unitEl.value}`;
    }

    return {
      ok: true,
      value: {
        date: dateStr,
        time: origObj?.time || "",
        suffix: origObj?.suffix || "",
        repeater,
      },
    };
  }

  async function applyDatePopover() {
    if (!state.dateTarget) return;
    const { filename, nodeId, scheduled, deadline } = state.dateTarget;
    const schedBuilt = buildTimestampPayload("scheduled", scheduled);
    if (!schedBuilt.ok) {
      showToast(schedBuilt.error, { error: true });
      elInputScheduledRepeatVal.focus();
      return;
    }
    const deadBuilt = buildTimestampPayload("deadline", deadline);
    if (!deadBuilt.ok) {
      showToast(deadBuilt.error, { error: true });
      elInputDeadlineRepeatVal.focus();
      return;
    }
    const payload = {
      scheduled: schedBuilt.value,
      deadline: deadBuilt.value,
    };
    closeDatePopover();
    const res = await patchNode(filename, nodeId, payload);
    if (state.mode === "agenda") {
      syncAgendaSessionCompleted(filename, nodeId, res);
      await loadAgenda({ preserveSessionCompleted: true });
    }
  }

  $("#btn-save-dates").onclick = applyDatePopover;
  [
    elInputScheduled,
    elInputScheduledRepeatType,
    elInputScheduledRepeatVal,
    elInputScheduledRepeatUnit,
    elInputDeadline,
    elInputDeadlineRepeatType,
    elInputDeadlineRepeatVal,
    elInputDeadlineRepeatUnit,
  ].forEach((inp) => {
    inp.addEventListener("keydown", (e) => {
      if (e.isComposing || e.keyCode === 229) return;
      if (e.key === "Enter") {
        e.preventDefault();
        applyDatePopover();
      }
    });
  });

  // --- Tag Popover ---

  function parseTagsInput(raw) {
    const parts = String(raw || "")
      .split(/[\s,:：]+/)
      .map((s) => s.trim())
      .filter(Boolean);
    const seen = new Set();
    const out = [];
    for (const part of parts) {
      if (!seen.has(part)) {
        seen.add(part);
        out.push(part);
      }
    }
    return out;
  }

  function renderTagSuggestions() {
    elTagSuggestions.innerHTML = "";
    const activeSet = new Set(parseTagsInput(elInputTags.value));
    const merged = Array.from(new Set([...(state.tagSuggestions || []), ...activeSet])).sort((a, b) =>
      a.toLowerCase().localeCompare(b.toLowerCase())
    );
    if (merged.length === 0) {
      const hint = document.createElement("span");
      hint.className = "form-hint";
      hint.textContent = "尚無既有標籤";
      elTagSuggestions.appendChild(hint);
      return;
    }
    merged.forEach((tag) => {
      const chip = document.createElement("button");
      chip.type = "button";
      chip.className = `chip-btn ${activeSet.has(tag) ? "active" : ""}`;
      chip.textContent = `:${tag}:`;
      chip.onclick = (e) => {
        e.stopPropagation();
        const cur = parseTagsInput(elInputTags.value);
        const idx = cur.indexOf(tag);
        if (idx >= 0) cur.splice(idx, 1);
        else cur.push(tag);
        elInputTags.value = cur.join(", ");
        renderTagSuggestions();
        elInputTags.focus();
      };
      elTagSuggestions.appendChild(chip);
    });
  }

  async function openTagPopover(anchorEl, filename, nodeId, currentTags) {
    closeDatePopover();
    state.tagTarget = { filename, nodeId };
    const initialTags = Array.isArray(currentTags) ? currentTags : [];
    elInputTags.value = initialTags.join(", ");

    const localTags = new Set(initialTags);
    (state.doc?.nodes || []).forEach((n) => {
      (n.tags || []).forEach((t) => localTags.add(t));
    });
    state.tagSuggestions = Array.from(localTags);
    renderTagSuggestions();
    positionPopover(elTagPopover, anchorEl);
    requestAnimationFrame(() => {
      elInputTags.focus();
      elInputTags.select();
    });

    try {
      const data = await apiFetch("/api/tags");
      if (!state.tagTarget || state.tagTarget.nodeId !== nodeId || state.tagTarget.filename !== filename) {
        return;
      }
      state.tagSuggestions = Array.from(new Set([...(data.tags || []), ...initialTags]));
      renderTagSuggestions();
    } catch {
      // Keep local suggestions if /api/tags fetch fails
    }
  }

  function closeTagPopover() {
    if (document.activeElement && elTagPopover.contains(document.activeElement)) {
      document.activeElement.blur();
    }
    elTagPopover.classList.add("hidden");
    state.tagTarget = null;
  }

  async function applyTagPopover() {
    if (!state.tagTarget) return;
    const { filename, nodeId } = state.tagTarget;
    const tags = parseTagsInput(elInputTags.value);
    const res = await patchNode(filename, nodeId, { tags });
    closeTagPopover();
    if (state.mode === "agenda") {
      syncAgendaSessionCompleted(filename, nodeId, res);
      await loadAgenda({ preserveSessionCompleted: true });
    }
  }

  $("#btn-close-tag-popover").onclick = closeTagPopover;
  $("#btn-clear-tags").onclick = () => {
    elInputTags.value = "";
    renderTagSuggestions();
    elInputTags.focus();
  };
  $("#btn-save-tags").onclick = applyTagPopover;
  elInputTags.addEventListener("input", renderTagSuggestions);
  elInputTags.addEventListener("keydown", (e) => {
    if (e.isComposing || e.keyCode === 229) return;
    if (e.key === "Enter") {
      e.preventDefault();
      applyTagPopover();
    }
  });

  // --- Modals (Capture, New File, Search, Shortcuts, Lightbox) ---

  function openModal(id) {
    $(`#${id}`).classList.remove("hidden");
  }

  function closeModal(id) {
    $(`#${id}`).classList.add("hidden");
  }

  document.querySelectorAll(".modal-close").forEach((btn) => {
    btn.onclick = () => closeModal(btn.dataset.modal);
  });
  document.querySelectorAll(".modal-backdrop").forEach((bd) => {
    bd.addEventListener("click", (e) => {
      if (e.target === bd) bd.classList.add("hidden");
    });
  });

  function normalizeOrgFilenameInput(raw) {
    const trimmed = String(raw || "").trim();
    if (!trimmed) return "";
    if (trimmed.includes("/") || trimmed.includes("\\") || trimmed.includes("..")) return "";
    const withExt = trimmed.toLowerCase().endsWith(".org") ? trimmed : `${trimmed}.org`;
    return ORG_FILENAME_RE.test(withExt) ? withExt : "";
  }

  function updateCaptureNewFileUI() {
    const sel = $("#capture-file");
    const row = $("#capture-newfile-row");
    const inp = $("#capture-new-filename");
    const hint = $("#capture-newfile-hint");
    const isNew = sel.value === CAPTURE_NEW_FILE_VALUE;
    row.classList.toggle("hidden", !isNew);
    inp.required = isNew;
    if (!isNew) {
      hint.textContent = "";
      return;
    }
    const raw = inp.value.trim();
    if (!raw) {
      hint.textContent = "可輸入英文、數字、中文或空格，送出時自動建立 .org 檔案";
      return;
    }
    const normalized = normalizeOrgFilenameInput(raw);
    if (!normalized) {
      hint.textContent = "檔名僅允許英數字、中文、空格、連字號與底線";
      return;
    }
    const existing = state.files.find((f) => f.name.toLowerCase() === normalized.toLowerCase());
    if (existing) {
      hint.textContent = `檔案「${existing.name}」已存在，送出後會直接新增至該檔案`;
    } else {
      hint.textContent = `將建立新檔案：${normalized}`;
    }
  }

  function populateCaptureFileSelect() {
    const sel = $("#capture-file");
    const current = sel.value;
    const captureOpen = !$("#capture-modal").classList.contains("hidden");
    sel.innerHTML = "";
    const candidates = state.files.filter((f) => !f.is_archive);
    if (candidates.length === 0) {
      const opt = document.createElement("option");
      opt.value = "inbox.org";
      opt.textContent = "inbox.org";
      sel.appendChild(opt);
    } else {
      candidates.forEach((f) => {
        const opt = document.createElement("option");
        opt.value = f.name;
        opt.textContent = f.name;
        sel.appendChild(opt);
      });
    }

    const newOpt = document.createElement("option");
    newOpt.value = CAPTURE_NEW_FILE_VALUE;
    newOpt.textContent = "＋ 新增 .org 檔案...";
    sel.appendChild(newOpt);

    if (captureOpen && current === CAPTURE_NEW_FILE_VALUE) {
      sel.value = CAPTURE_NEW_FILE_VALUE;
    } else if (current && candidates.some((f) => f.name === current)) {
      sel.value = current;
    } else if (candidates.some((f) => f.name === "inbox.org")) {
      sel.value = "inbox.org";
    } else if (candidates.length > 0) {
      sel.value = candidates[0].name;
    }
    updateCaptureNewFileUI();
  }

  function openCaptureModal() {
    openModal("capture-modal");
    populateCaptureFileSelect();
    if ($("#capture-file").value === CAPTURE_NEW_FILE_VALUE) {
      const firstExisting = state.files.find((f) => !f.is_archive);
      $("#capture-file").value =
        state.files.some((f) => f.name === "inbox.org")
          ? "inbox.org"
          : (firstExisting ? firstExisting.name : "inbox.org");
    }
    $("#capture-new-filename").value = "";
    updateCaptureNewFileUI();
    $("#capture-title").value = "";
    $("#capture-todo").value = "TODO";
    $("#capture-scheduled").value = "";
    $("#capture-scheduled-repeat").value = "";
    $("#capture-body").value = "";
    requestAnimationFrame(() => $("#capture-title").focus());
  }

  const elCaptureBody = $("#capture-body");
  bindImagePasteAndDrop(elCaptureBody);
  $("#btn-capture-img").onclick = () => triggerImagePicker(elCaptureBody);
  $("#capture-scheduled-repeat").addEventListener("change", () => {
    if ($("#capture-scheduled-repeat").value && !$("#capture-scheduled").value) {
      $("#capture-scheduled").value = todayIso();
    }
  });
  $("#capture-file").addEventListener("change", () => {
    updateCaptureNewFileUI();
    if ($("#capture-file").value === CAPTURE_NEW_FILE_VALUE) {
      requestAnimationFrame(() => $("#capture-new-filename").focus());
    }
  });
  $("#capture-new-filename").addEventListener("input", updateCaptureNewFileUI);

  $("#capture-form").onsubmit = async (e) => {
    e.preventDefault();
    const title = $("#capture-title").value.trim();
    if (!title) return;
    let filename = $("#capture-file").value || "inbox.org";
    if (filename === CAPTURE_NEW_FILE_VALUE) {
      const newName = $("#capture-new-filename").value.trim();
      if (!newName) {
        showToast("請輸入新 .org 檔案名稱", { error: true });
        $("#capture-new-filename").focus();
        return;
      }
      filename = newName;
    }
    const schedDate = $("#capture-scheduled").value;
    const schedRepeat = $("#capture-scheduled-repeat").value;
    const scheduledPayload = schedRepeat
      ? { date: schedDate || todayIso(), repeater: schedRepeat }
      : (schedDate || null);
    const res = await apiFetch("/api/capture", {
      method: "POST",
      json: {
        title,
        todo: $("#capture-todo").value,
        filename,
        scheduled: scheduledPayload,
        body: elCaptureBody.value,
      },
    });
    const actualFilename = res.filename || filename;
    closeModal("capture-modal");
    showToast(
      res.created_file ? `已建立 ${actualFilename} 並新增項目` : `已新增至 ${actualFilename}`
    );
    await refreshSidebarFiles();
    if (state.mode === "agenda") await loadAgenda({ preserveSessionCompleted: true });
    else if (state.currentFile === actualFilename) await openFile(actualFilename, { keepMode: true });
  };

  // New file modal
  $("#btn-new-file").onclick = () => {
    $("#newfile-name").value = "";
    $("#newfile-title").value = "";
    openModal("newfile-modal");
    requestAnimationFrame(() => $("#newfile-name").focus());
  };

  $("#newfile-form").onsubmit = async (e) => {
    e.preventDefault();
    const name = $("#newfile-name").value.trim();
    const title = $("#newfile-title").value.trim();
    if (!name) return;
    const created = await apiFetch("/api/files", {
      method: "POST",
      json: { name, title: title || null },
    });
    closeModal("newfile-modal");
    showToast(`已建立 ${created.filename}`);
    await openFile(created.filename);
  };

  // Search modal
  const elSearchInput = $("#search-input");
  const elSearchResults = $("#search-results");
  let searchTimer = null;

  function openSearchModal() {
    openModal("search-modal");
    elSearchInput.value = "";
    state.searchResults = [];
    state.searchSelectedIdx = 0;
    elSearchResults.innerHTML = `<div class="empty-hint">輸入關鍵字開始跨檔搜尋</div>`;
    requestAnimationFrame(() => elSearchInput.focus());
  }

  elSearchInput.addEventListener("input", () => {
    clearTimeout(searchTimer);
    const q = elSearchInput.value.trim();
    if (!q) {
      state.searchResults = [];
      elSearchResults.innerHTML = `<div class="empty-hint">輸入關鍵字開始跨檔搜尋</div>`;
      return;
    }
    searchTimer = setTimeout(async () => {
      const data = await apiFetch(`/api/search?q=${encodeURIComponent(q)}`);
      state.searchResults = data.results || [];
      state.searchSelectedIdx = 0;
      renderSearchResults();
    }, 120);
  });

  elSearchInput.addEventListener("keydown", (e) => {
    if (!state.searchResults.length) return;
    if (e.key === "ArrowDown") {
      e.preventDefault();
      state.searchSelectedIdx = (state.searchSelectedIdx + 1) % state.searchResults.length;
      renderSearchResults();
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      state.searchSelectedIdx =
        (state.searchSelectedIdx - 1 + state.searchResults.length) % state.searchResults.length;
      renderSearchResults();
    } else if (e.key === "Enter") {
      e.preventDefault();
      const target = state.searchResults[state.searchSelectedIdx];
      if (target) jumpToSearchResult(target);
    }
  });

  function renderSearchResults() {
    elSearchResults.innerHTML = "";
    if (!state.searchResults.length) {
      elSearchResults.innerHTML = `<div class="empty-hint">找不到符合的項目</div>`;
      return;
    }
    state.searchResults.forEach((r, idx) => {
      const btn = document.createElement("button");
      btn.className = `search-result-item ${idx === state.searchSelectedIdx ? "active" : ""}`;
      const pathStr = [r.filename, ...(r.outline_path || [])].join(" › ");
      btn.innerHTML =
        `<div class="search-res-top">` +
        (r.todo ? `<span class="todo-badge ${badgeClassForTodo(r.todo)}">${escapeHtml(r.todo)}</span>` : "") +
        `<span>${escapeHtml(r.title)}</span>` +
        `</div>` +
        `<div class="search-res-meta">${escapeHtml(pathStr)}${r.snippet ? " — " + escapeHtml(r.snippet) : ""}</div>`;
      btn.onclick = () => jumpToSearchResult(r);
      elSearchResults.appendChild(btn);
    });
  }

  function jumpToSearchResult(r) {
    closeModal("search-modal");
    openFile(r.filename, { focusNodeId: r.node_id });
  }

  // Refile / Reorg modal
  const elRefileInput = $("#refile-input");
  const elRefileResults = $("#refile-results");
  const elRefileSourceLabel = $("#refile-source-label");

  function countSubtreeChildren(nodes, nodeId) {
    const idx = nodes.findIndex((n) => n.id === nodeId);
    if (idx === -1) return 0;
    const rootLevel = nodes[idx].level;
    let count = 0;
    for (let i = idx + 1; i < nodes.length && nodes[i].level > rootLevel; i++) {
      count++;
    }
    return count;
  }

  async function openRefileModal(filename, node) {
    if (!filename || !node) return;
    const childCount = countSubtreeChildren(state.doc?.nodes || [], node.id);
    state.refileTarget = {
      filename,
      nodeId: node.id,
      title: node.title,
      childCount,
    };
    state.refileAllTargets = [];
    state.refileFiltered = [];
    state.refileSelectedIdx = 0;
    state.refileBusy = false;

    elRefileSourceLabel.textContent =
      childCount > 0 ? `${node.title}（含 ${childCount} 個子項目）` : node.title;
    elRefileInput.value = "";
    elRefileResults.innerHTML = `<div class="empty-hint">載入目標清單中...</div>`;
    openModal("refile-modal");
    requestAnimationFrame(() => elRefileInput.focus());

    try {
      const url = `/api/refile-targets?source_file=${encodeURIComponent(filename)}&source_node_id=${encodeURIComponent(node.id)}`;
      const data = await apiFetch(url);
      if (!state.refileTarget || state.refileTarget.nodeId !== node.id) return;
      state.refileAllTargets = data.targets || [];
      filterAndRenderRefileTargets();
    } catch {
      closeModal("refile-modal");
    }
  }

  function filterAndRenderRefileTargets() {
    const q = elRefileInput.value.trim();
    const tokens = q ? q.toLowerCase().split(/\s+/).filter(Boolean) : [];
    const srcFile = state.refileTarget?.filename || "";

    let list = state.refileAllTargets.filter((t) => {
      if (!tokens.length) return true;
      const hay = `${t.filename} ${t.display_path} ${t.title}`.toLowerCase();
      return tokens.every((tok) => hay.includes(tok));
    });

    if (!tokens.length && srcFile) {
      // Prioritize other .org files at the top for quick cross-file triage
      const otherFiles = list.filter((t) => t.filename !== srcFile);
      const sameFile = list.filter((t) => t.filename === srcFile);
      list = [...otherFiles, ...sameFile];
    }

    if (q) {
      const normalized = normalizeOrgFilenameInput(q);
      if (
        normalized &&
        !state.files.some((f) => f.name.toLowerCase() === normalized.toLowerCase())
      ) {
        list = [
          ...list,
          {
            isNewFile: true,
            filename: normalized,
            node_id: null,
            level: 0,
            title: normalized,
            todo: "",
            outline_path: [],
            display_path: normalized,
          },
        ];
      }
    }

    state.refileFiltered = list;
    if (state.refileSelectedIdx >= list.length) {
      state.refileSelectedIdx = Math.max(0, list.length - 1);
    }
    renderRefileResults();
  }

  function renderRefileResults() {
    elRefileResults.innerHTML = "";
    const list = state.refileFiltered;
    if (!list.length) {
      elRefileResults.innerHTML = `<div class="empty-hint">找不到符合的目標；也可直接輸入合法檔名建立新 .org 檔</div>`;
      return;
    }

    list.forEach((opt, idx) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = `search-result-item ${idx === state.refileSelectedIdx ? "active" : ""}`;

      const top = document.createElement("div");
      top.className = "refile-result-row";

      const left = document.createElement("div");
      left.className = "search-res-top";
      if (opt.todo) {
        const b = document.createElement("span");
        b.className = `todo-badge ${badgeClassForTodo(opt.todo)}`;
        b.textContent = opt.todo;
        left.appendChild(b);
      }
      const titleSpan = document.createElement("span");
      titleSpan.textContent = opt.isNewFile
        ? `建立新檔案「${opt.filename}」並移至頂層`
        : (opt.node_id === null ? `${opt.filename}（檔案頂層）` : opt.title);
      left.appendChild(titleSpan);

      const badge = document.createElement("span");
      if (opt.isNewFile) {
        badge.className = "refile-badge is-new";
        badge.textContent = "建立新檔";
      } else if (opt.node_id === null) {
        badge.className = "refile-badge is-root";
        badge.textContent = "檔案頂層";
      } else {
        badge.className = "refile-badge";
        badge.textContent = "成為子項目";
      }

      top.appendChild(left);
      top.appendChild(badge);
      btn.appendChild(top);

      const meta = document.createElement("div");
      meta.className = "search-res-meta";
      if (opt.isNewFile) {
        meta.textContent = `新建 ${opt.filename} 並作為頂層項目`;
      } else if (opt.node_id === null) {
        meta.textContent = `${opt.filename} › 頂層（*）`;
      } else {
        meta.textContent = [opt.filename, ...(opt.outline_path || []), opt.title].join(" › ");
      }
      btn.appendChild(meta);

      btn.onclick = () => executeRefile(opt);
      elRefileResults.appendChild(btn);
    });

    const activeBtn = elRefileResults.querySelector(".search-result-item.active");
    if (activeBtn) activeBtn.scrollIntoView({ block: "nearest" });
  }

  async function executeRefile(targetOption) {
    if (!state.refileTarget || !targetOption || state.refileBusy) return;
    state.refileBusy = true;
    const src = state.refileTarget;
    try {
      const res = await apiFetch(
        `/api/files/${encodeURIComponent(src.filename)}/nodes/${encodeURIComponent(src.nodeId)}/action`,
        {
          method: "POST",
          json: {
            action: "refile",
            target_file: targetOption.filename,
            target_parent_id: targetOption.node_id || null,
            etag: state.currentFile === src.filename ? state.doc?.etag : undefined,
          },
        }
      );

      closeModal("refile-modal");
      state.refileTarget = null;

      if (state.currentFile === src.filename) {
        state.doc = res;
        const validIds = new Set((res.nodes || []).map((n) => n.id));
        for (const id of Array.from(state.collapsed)) {
          if (!validIds.has(id)) state.collapsed.delete(id);
        }
        state.selectedNodeId = res.active_node_id || null;
        renderHeader();
        renderOutlineView();
      }
      await refreshSidebarFiles();

      const info = res.refile || {};
      const destFile = info.target_file || targetOption.filename;
      const destNodeId = info.target_node_id;
      if (destFile === src.filename) {
        const destDesc = targetOption.node_id ? `「${targetOption.title}」底下` : `${destFile} 頂層`;
        showToast(`已移動至${destDesc}`);
      } else {
        let msg;
        if (info.created_file) {
          msg = `已建立 ${destFile} 並移入項目`;
        } else if (targetOption.node_id) {
          msg = `已移動至 ${destFile} › ${targetOption.title}`;
        } else {
          msg = `已移動至 ${destFile}`;
        }
        showToast(msg, {
          duration: 6500,
          actionLabel: "前往查看",
          onAction: () => openFile(destFile, { focusNodeId: destNodeId }),
        });
      }
    } finally {
      state.refileBusy = false;
    }
  }

  elRefileInput.addEventListener("input", () => {
    state.refileSelectedIdx = 0;
    filterAndRenderRefileTargets();
  });

  elRefileInput.addEventListener("keydown", (e) => {
    if (e.isComposing || e.keyCode === 229) return;
    if (!state.refileFiltered.length) return;
    if (e.key === "ArrowDown") {
      e.preventDefault();
      state.refileSelectedIdx = (state.refileSelectedIdx + 1) % state.refileFiltered.length;
      renderRefileResults();
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      state.refileSelectedIdx =
        (state.refileSelectedIdx - 1 + state.refileFiltered.length) % state.refileFiltered.length;
      renderRefileResults();
    } else if (e.key === "Enter") {
      e.preventDefault();
      const chosen = state.refileFiltered[state.refileSelectedIdx];
      if (chosen) executeRefile(chosen);
    }
  });

  // Lightbox
  function openLightbox(src, caption) {
    $("#lightbox-img").src = src;
    $("#lightbox-caption").textContent = caption || "";
    openModal("lightbox-modal");
  }
  $("#btn-close-lightbox").onclick = () => closeModal("lightbox-modal");
  $("#lightbox-modal").addEventListener("click", (e) => {
    if (e.target === $("#lightbox-modal")) closeModal("lightbox-modal");
  });

  // --- Toolbar & Sidebar Wiring ---

  $("#nav-agenda").onclick = () => {
    closeMobileSidebar();
    loadAgenda();
  };
  $("#btn-quick-capture").onclick = openCaptureModal;
  $("#btn-open-search").onclick = openSearchModal;
  $("#btn-shortcuts").onclick = () => openModal("shortcuts-modal");
  $("#btn-toggle-raw").onclick = toggleRawMode;
  $("#btn-save-raw").onclick = saveRawEditor;
  $("#btn-fold-cycle").onclick = cycleGlobalFold;
  $("#btn-add-root").onclick = async () => {
    const title = prompt("輸入新項目名稱：");
    if (title && title.trim()) {
      await addNodeToCurrentFile({ title: title.trim(), todo: "TODO", level: 1 });
    }
  };

  bindImagePasteAndDrop(elRawEditor, () => {
    state.rawDirty = true;
  });
  elRawEditor.addEventListener("input", () => {
    state.rawDirty = true;
  });
  $("#btn-raw-upload-img").onclick = () =>
    triggerImagePicker(elRawEditor, () => {
      state.rawDirty = true;
    });

  // Mobile sidebar toggle
  function closeMobileSidebar() {
    elSidebar.classList.remove("open");
    elSidebarBackdrop.classList.add("hidden");
  }
  $("#btn-open-sidebar").onclick = () => {
    elSidebar.classList.add("open");
    elSidebarBackdrop.classList.remove("hidden");
  };
  $("#btn-close-sidebar").onclick = closeMobileSidebar;
  elSidebarBackdrop.onclick = closeMobileSidebar;

  // Prevent re-rendered buttons inside popovers from triggering document outside-click close
  elDatePopover.addEventListener("click", (e) => e.stopPropagation());
  elTagPopover.addEventListener("click", (e) => e.stopPropagation());

  // Close popover on outside click
  document.addEventListener("click", (e) => {
    if (!elDatePopover.classList.contains("hidden")) {
      if (!elDatePopover.contains(e.target) && !e.target.closest(".date-pill, .node-actions")) {
        closeDatePopover();
      }
    }
    if (!elTagPopover.classList.contains("hidden")) {
      if (!elTagPopover.contains(e.target) && !e.target.closest('.tag-pill, [data-action="tags"]')) {
        closeTagPopover();
      }
    }
  });

  // --- Global Keyboard Shortcuts ---

  document.addEventListener("keydown", async (e) => {
    const mod = e.ctrlKey || e.metaKey;

    if (e.key === "Escape") {
      if (!$("#lightbox-modal").classList.contains("hidden")) {
        closeModal("lightbox-modal");
        return;
      }
      if (!elDatePopover.classList.contains("hidden")) {
        closeDatePopover();
        return;
      }
      if (!elTagPopover.classList.contains("hidden")) {
        closeTagPopover();
        return;
      }
      let closedAny = false;
      document.querySelectorAll(".modal-backdrop").forEach((m) => {
        if (!m.classList.contains("hidden")) {
          m.classList.add("hidden");
          closedAny = true;
        }
      });
      if (closedAny) return;
    }

    if (mod && e.key.toLowerCase() === "k") {
      e.preventDefault();
      openSearchModal();
      return;
    }

    if (mod && e.shiftKey && e.key.toLowerCase() === "c") {
      e.preventDefault();
      openCaptureModal();
      return;
    }

    if (mod && e.key.toLowerCase() === "e" && state.currentFile) {
      e.preventDefault();
      await toggleRawMode();
      return;
    }

    if (mod && e.key.toLowerCase() === "s" && state.mode === "raw") {
      e.preventDefault();
      await saveRawEditor();
      return;
    }

    if (isTypingElement(document.activeElement)) {
      return;
    }

    if (e.key === "?" && !mod) {
      e.preventDefault();
      openModal("shortcuts-modal");
      return;
    }

    if (isAnyOverlayOpen()) {
      return;
    }

    const isPlainKey = !e.altKey && !mod && !e.shiftKey;

    if (
      e.shiftKey &&
      !e.altKey &&
      !mod &&
      e.key === "X" &&
      state.focusRegion === "content"
    ) {
      if (state.mode === "outline" && state.currentFile && state.selectedNodeId) {
        const node = (state.doc?.nodes || []).find((n) => n.id === state.selectedNodeId);
        if (node) {
          e.preventDefault();
          await setOutlineNodeTodo(node, toggleDoneState(node.todo, state.doc));
          return;
        }
      } else if (state.mode === "agenda") {
        const visibleItems = Array.from(
          elAgendaView.querySelectorAll(".agenda-group:not(.collapsed) .agenda-item")
        );
        const currentEl = visibleItems.find(
          (el) => el.dataset.agendaKey === state.agendaSelectedKey
        );
        if (currentEl) {
          const agendaItem = findAgendaItemByKey(currentEl.dataset.agendaKey);
          if (agendaItem) {
            e.preventDefault();
            await setAgendaItemTodo(agendaItem, toggleDoneState(agendaItem.todo, agendaItem));
            return;
          }
        }
      }
    }

    if (
      e.shiftKey &&
      !e.altKey &&
      !mod &&
      (e.key === "ArrowLeft" || e.key === "ArrowRight") &&
      state.focusRegion === "content"
    ) {
      const delta = e.key === "ArrowRight" ? 1 : -1;
      if (state.mode === "outline" && state.currentFile && state.selectedNodeId) {
        const node = (state.doc?.nodes || []).find((n) => n.id === state.selectedNodeId);
        if (node) {
          e.preventDefault();
          await cycleOutlineNodeTodo(node, delta, false);
          return;
        }
      } else if (state.mode === "agenda") {
        const visibleItems = Array.from(
          elAgendaView.querySelectorAll(".agenda-group:not(.collapsed) .agenda-item")
        );
        const currentEl = visibleItems.find(
          (el) => el.dataset.agendaKey === state.agendaSelectedKey
        );
        if (currentEl) {
          const agendaItem = findAgendaItemByKey(currentEl.dataset.agendaKey);
          if (agendaItem) {
            e.preventDefault();
            await cycleAgendaItemTodo(agendaItem, delta, false);
            return;
          }
        }
      }
    }

    // Arrow-key navigation across Sidebar <-> Outline <-> Agenda
    if (isPlainKey && ["ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight", "Enter"].includes(e.key)) {
      if (state.focusRegion === "sidebar") {
        if (e.key === "ArrowUp" || e.key === "ArrowDown") {
          e.preventDefault();
          const items = getSidebarNavItems();
          if (!items.length) return;
          let idx = items.findIndex((it) => it.key === state.sidebarSelectedKey);
          if (idx === -1) idx = 0;
          const nextIdx =
            e.key === "ArrowDown"
              ? Math.min(items.length - 1, idx + 1)
              : Math.max(0, idx - 1);
          const target = items[nextIdx];
          state.sidebarSelectedKey = target.key;
          renderSidebar();
          const focusedEl = elSidebar.querySelector(".kbd-focused");
          if (focusedEl) focusedEl.scrollIntoView({ block: "nearest" });
          if (target.type === "agenda") {
            await loadAgenda({ keepFocusRegion: "sidebar" });
          } else {
            await openFile(target.name, { keepFocusRegion: "sidebar" });
          }
          return;
        }
        if (e.key === "ArrowRight" || e.key === "Enter") {
          e.preventDefault();
          if (state.mode === "raw") {
            await toggleRawMode();
          }
          enterContentFocus();
          return;
        }
      } else if (state.focusRegion === "content" && state.mode === "outline" && state.currentFile) {
        const nodes = state.doc?.nodes || [];
        const visible = getVisibleNodes(nodes);

        if (e.key === "ArrowUp" || e.key === "ArrowDown") {
          e.preventDefault();
          if (!visible.length) return;
          const curIdx = visible.findIndex((n) => n.id === state.selectedNodeId);
          let nextNode;
          if (curIdx === -1) {
            nextNode = e.key === "ArrowDown" ? visible[0] : visible[visible.length - 1];
          } else {
            const nextIdx =
              e.key === "ArrowDown"
                ? Math.min(visible.length - 1, curIdx + 1)
                : Math.max(0, curIdx - 1);
            nextNode = visible[nextIdx];
          }
          selectOutlineNode(nextNode.id, true);
          return;
        }

        if (e.key === "ArrowRight") {
          e.preventDefault();
          if (!visible.length) return;
          const curNode = visible.find((n) => n.id === state.selectedNodeId);
          if (!curNode) {
            selectOutlineNode(visible[0].id, true);
            return;
          }
          if (curNode.has_children) {
            if (state.collapsed.has(curNode.id)) {
              state.collapsed.delete(curNode.id);
              renderOutlineView();
              selectOutlineNode(curNode.id, true);
            } else {
              const rawIdx = nodes.findIndex((n) => n.id === curNode.id);
              if (rawIdx !== -1 && rawIdx + 1 < nodes.length && nodes[rawIdx + 1].level > curNode.level) {
                selectOutlineNode(nodes[rawIdx + 1].id, true);
              }
            }
          }
          return;
        }

        if (e.key === "ArrowLeft") {
          e.preventDefault();
          const curNode = visible.find((n) => n.id === state.selectedNodeId);
          if (!curNode) {
            enterSidebarFocus();
            return;
          }
          if (curNode.has_children && !state.collapsed.has(curNode.id)) {
            state.collapsed.add(curNode.id);
            renderOutlineView();
            selectOutlineNode(curNode.id, true);
            return;
          }
          if (curNode.parent_id) {
            selectOutlineNode(curNode.parent_id, true);
            return;
          }
          enterSidebarFocus();
          return;
        }
      } else if (state.focusRegion === "content" && state.mode === "agenda") {
        const visibleItems = Array.from(
          elAgendaView.querySelectorAll(".agenda-group:not(.collapsed) .agenda-item")
        );
        if (e.key === "ArrowUp" || e.key === "ArrowDown") {
          e.preventDefault();
          if (!visibleItems.length) return;
          const curIdx = visibleItems.findIndex(
            (el) => el.dataset.agendaKey === state.agendaSelectedKey
          );
          let targetEl;
          if (curIdx === -1) {
            targetEl = e.key === "ArrowDown" ? visibleItems[0] : visibleItems[visibleItems.length - 1];
          } else {
            const nextIdx =
              e.key === "ArrowDown"
                ? Math.min(visibleItems.length - 1, curIdx + 1)
                : Math.max(0, curIdx - 1);
            targetEl = visibleItems[nextIdx];
          }
          selectAgendaItem(targetEl, true);
          return;
        }
        if (e.key === "ArrowRight" || e.key === "Enter") {
          const currentEl = visibleItems.find(
            (el) => el.dataset.agendaKey === state.agendaSelectedKey
          );
          if (currentEl) {
            e.preventDefault();
            await openFile(currentEl.dataset.filename, {
              focusNodeId: currentEl.dataset.nodeId,
            });
            return;
          }
        }
        if (e.key === "ArrowLeft") {
          e.preventDefault();
          enterSidebarFocus();
          return;
        }
      }
    }

    if (
      state.mode === "agenda" &&
      state.focusRegion === "content" &&
      isPlainKey &&
      (e.key.toLowerCase() === "s" ||
        e.key.toLowerCase() === "d" ||
        e.key.toLowerCase() === "t")
    ) {
      const key = e.key.toLowerCase();
      const visibleItems = Array.from(
        elAgendaView.querySelectorAll(".agenda-group:not(.collapsed) .agenda-item")
      );
      const currentEl = visibleItems.find(
        (el) => el.dataset.agendaKey === state.agendaSelectedKey
      );
      if (currentEl) {
        e.preventDefault();
        const agendaItem = findAgendaItemByKey(currentEl.dataset.agendaKey);
        if (key === "t") {
          const anchor = currentEl.querySelector(".agenda-title-line") || currentEl;
          await openTagPopover(
            anchor,
            currentEl.dataset.filename,
            currentEl.dataset.nodeId,
            agendaItem?.tags || []
          );
          return;
        }
        const focusField = key === "d" ? "deadline" : "scheduled";
        const anchor = currentEl.querySelector(".node-dates") || currentEl;
        openDatePopover(
          anchor,
          currentEl.dataset.filename,
          currentEl.dataset.nodeId,
          agendaItem?.scheduled || (currentEl.dataset.scheduled ? { date: currentEl.dataset.scheduled } : null),
          agendaItem?.deadline || (currentEl.dataset.deadline ? { date: currentEl.dataset.deadline } : null),
          focusField
        );
        return;
      }
    }

    if (state.mode === "outline" && state.currentFile) {
      if (
        mod &&
        !e.shiftKey &&
        !e.altKey &&
        e.key.toLowerCase() === "d" &&
        state.focusRegion === "content" &&
        state.selectedNodeId
      ) {
        const node = (state.doc?.nodes || []).find((n) => n.id === state.selectedNodeId);
        if (node) {
          e.preventDefault();
          await deleteNodeFromCurrentFile(node);
          return;
        }
      }
      if (isPlainKey && state.focusRegion === "content" && state.selectedNodeId) {
        const key = e.key.toLowerCase();
        const node = (state.doc?.nodes || []).find((n) => n.id === state.selectedNodeId);
        if (node) {
          if (key === "m") {
            e.preventDefault();
            await openRefileModal(state.currentFile, node);
            return;
          }
          if (key === "e") {
            e.preventDefault();
            startEditBody(node.id);
            return;
          }
          if (key === "t") {
            e.preventDefault();
            const nodeEl = document.querySelector(
              `.org-node[data-node-id="${CSS.escape(node.id)}"]`
            );
            const anchor =
              nodeEl?.querySelector('[data-action="tags"]') ||
              nodeEl?.querySelector(".node-title-wrap") ||
              nodeEl;
            if (anchor) {
              await openTagPopover(anchor, state.currentFile, node.id, node.tags || []);
            }
            return;
          }
          if (key === "s" || key === "d") {
            e.preventDefault();
            const focusField = key === "d" ? "deadline" : "scheduled";
            const nodeEl = document.querySelector(
              `.org-node[data-node-id="${CSS.escape(node.id)}"]`
            );
            const anchor =
              nodeEl?.querySelector('[data-action="date"]') ||
              nodeEl?.querySelector(".node-dates") ||
              nodeEl;
            if (anchor) {
              openDatePopover(
                anchor,
                state.currentFile,
                node.id,
                node.scheduled,
                node.deadline,
                focusField
              );
            }
            return;
          }
        }
      }
      if (e.key === "Tab" && e.shiftKey) {
        e.preventDefault();
        cycleGlobalFold();
        return;
      }
      if (e.key === "Tab" && state.selectedNodeId) {
        e.preventDefault();
        const node = (state.doc?.nodes || []).find((n) => n.id === state.selectedNodeId);
        if (node && node.has_children) toggleNodeCollapse(node.id);
        return;
      }
      if (e.altKey && !e.shiftKey && !mod && state.selectedNodeId) {
        if (e.key === "ArrowLeft") {
          e.preventDefault();
          await runNodeAction(state.currentFile, state.selectedNodeId, { action: "promote" });
        } else if (e.key === "ArrowRight") {
          e.preventDefault();
          await runNodeAction(state.currentFile, state.selectedNodeId, { action: "demote" });
        } else if (e.key === "ArrowUp") {
          e.preventDefault();
          await runNodeAction(state.currentFile, state.selectedNodeId, { action: "move_up" });
        } else if (e.key === "ArrowDown") {
          e.preventDefault();
          await runNodeAction(state.currentFile, state.selectedNodeId, { action: "move_down" });
        } else if (e.key === "Enter") {
          e.preventDefault();
          const title = prompt("輸入同層新事項標題：");
          if (title && title.trim()) {
            await addNodeToCurrentFile({
              title: title.trim(),
              todo: "TODO",
              after_id: state.selectedNodeId,
            });
          }
        }
      }
    }
  });

  // --- Bootstrap ---

  async function init() {
    await refreshSidebarFiles();
    await loadAgenda();
  }

  init().catch((err) => {
    showToast(`初始化失敗：${err.message}`, { error: true });
  });
})();
