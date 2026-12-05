"""Pure-Python lossless Org-mode parser, serializer, tree editor, and Agenda engine.

Compatible with Python 3.8+ standard library with zero external dependencies.
"""

from __future__ import annotations

import calendar
import copy
import datetime as _dt
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

DEFAULT_ACTIVE_KEYWORDS: Tuple[str, ...] = ("TODO", "WAITING")
DEFAULT_DONE_KEYWORDS: Tuple[str, ...] = ("DONE",)
MAX_HEADLINE_LEVEL = 20
MAX_TAGS_PER_NODE = 50
MAX_TAG_LENGTH = 64
MAX_REPEATER_INTERVAL = 999

# Fixed English 3-letter weekday abbreviations so Windows locale never emits
# localized weekdays inside Org timestamps.
ENGLISH_WEEKDAYS: Tuple[str, ...] = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")

_HEADLINE_RE = re.compile(r"^(\*+)\s+(.*)$")
_PRIORITY_RE = re.compile(r"^\[#([A-Za-z0-9])\]\s+(.*)$")
_TAGS_RE = re.compile(r"^(.*?)\s+(:[\w@#%]+:(?:[\w@#%]+:)*)\s*$")
_TAGS_ONLY_RE = re.compile(r"^(:[\w@#%]+:(?:[\w@#%]+:)*)$")
_TODO_DIRECTIVE_RE = re.compile(r"^#\+(?:TODO|SEQ_TODO|TYP_TODO):\s*(.+)$", re.IGNORECASE)
_TODO_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_PRIORITY_TOKEN_RE = re.compile(r"^[A-Za-z0-9]$")
_TAG_TOKEN_RE = re.compile(r"^[\w@#%]+$")
_TIME_TOKEN_RE = re.compile(r"^(\d{1,2}):(\d{2})$")
_REPEATER_RE = re.compile(r"^(\+\+|\.\+|\+)([1-9]\d{0,2})([hdwmy])$")

_PLANNING_KEY_RE = re.compile(r"(SCHEDULED|DEADLINE|CLOSED):")
_TIMESTAMP_RE = re.compile(
    r"^([<\[])(\d{4}-\d{2}-\d{2})(?:\s+[A-Za-z]{2,3})?(?:\s+(\d{1,2}:\d{2}))?(?:\s+([^>\]]+))?([>\]])$"
)
_CHECKLIST_RE = re.compile(r"^(\s*[-+*]\s+\[)([ Xx-])(\]\s+.*)$")
_COOKIE_FRAC_RE = re.compile(r"\[(\d*)/(\d*)\]")
_COOKIE_PCT_RE = re.compile(r"\[(\d*)%\]")


@dataclass
class OrgNode:
    """Represents a single Org-mode headline and its attached planning/body content."""

    id: str
    level: int
    todo: str = ""
    priority: str = ""
    title: str = ""
    tags: List[str] = field(default_factory=list)
    planning_indent: str = ""
    scheduled: Optional[Dict[str, str]] = None
    deadline: Optional[Dict[str, str]] = None
    closed: Optional[str] = None
    planning_order: List[str] = field(default_factory=list)
    properties_lines: List[str] = field(default_factory=list)
    body: str = ""
    # Preserve raw tags spacing/line details if needed; standard formatting reconstructs cleanly.


@dataclass
class OrgDocument:
    """Represents a complete parsed .org document."""

    preamble: str = ""
    nodes: List[OrgNode] = field(default_factory=list)
    active_keywords: List[str] = field(default_factory=lambda: list(DEFAULT_ACTIVE_KEYWORDS))
    done_keywords: List[str] = field(default_factory=lambda: list(DEFAULT_DONE_KEYWORDS))


def english_weekday(d: _dt.date) -> str:
    """Return fixed English 3-letter weekday abbreviation for a date."""
    return ENGLISH_WEEKDAYS[d.weekday()]


def format_timestamp(
    date_str: str,
    time_str: str = "",
    suffix: str = "",
    active: bool = True,
) -> str:
    """Format an Org timestamp like <2026-12-05 Sat> or [2026-12-05 Sat 10:30]."""
    d = _dt.date.fromisoformat(date_str)
    day_abbr = english_weekday(d)
    parts = [date_str, day_abbr]
    if time_str:
        parts.append(time_str)
    if suffix:
        parts.append(suffix)
    inner = " ".join(parts)
    return f"<{inner}>" if active else f"[{inner}]"


def _extract_repeater(suffix: str) -> str:
    """Extract the canonical repeater token (+1d, ++2w, .+1m) from a timestamp suffix."""
    if not suffix:
        return ""
    for tok in suffix.split():
        if _REPEATER_RE.match(tok):
            return tok
    return ""


def _validate_repeater(val: Any) -> str:
    """Validate an Org-mode repeater token like +1d, ++2w, or .+1m."""
    if val is None:
        return ""
    raw = str(val)
    if "\n" in raw or "\r" in raw:
        raise ValueError("週期設定不可包含換行")
    cleaned = raw.strip()
    if not cleaned:
        return ""
    m = _REPEATER_RE.match(cleaned)
    if not m:
        raise ValueError(f"週期格式不合法：{cleaned}")
    interval = int(m.group(2))
    if interval < 1 or interval > MAX_REPEATER_INTERVAL:
        raise ValueError(f"週期數值必須介於 1 與 {MAX_REPEATER_INTERVAL} 之間")
    return cleaned


def _validate_suffix_tokens(suffix: str) -> None:
    """Reject malformed repeater-like tokens in timestamp suffixes while keeping warning cookies."""
    for tok in suffix.split():
        if tok.startswith("+") or tok.startswith(".+"):
            _validate_repeater(tok)


def _merge_repeater_into_suffix(suffix: str, repeater: str) -> str:
    """Replace any existing repeater in suffix while preserving non-repeater tokens (e.g. -2d)."""
    kept = [tok for tok in suffix.split() if tok and not _REPEATER_RE.match(tok)]
    if repeater:
        return " ".join([repeater] + kept)
    return " ".join(kept)


def parse_timestamp(ts_text: str) -> Optional[Dict[str, str]]:
    """Parse an Org timestamp string into {date, time, suffix, repeater, raw}."""
    m = _TIMESTAMP_RE.match(ts_text.strip())
    if not m:
        return None
    date_str = m.group(2)
    try:
        _dt.date.fromisoformat(date_str)
    except ValueError:
        return None
    time_str = (m.group(3) or "").strip()
    suffix = (m.group(4) or "").strip()
    return {
        "date": date_str,
        "time": time_str,
        "suffix": suffix,
        "repeater": _extract_repeater(suffix),
        "raw": ts_text.strip(),
    }


def _validate_todo(val: Any) -> str:
    if val is None:
        return ""
    raw = str(val)
    if "\n" in raw or "\r" in raw:
        raise ValueError("待辦狀態不可包含換行")
    cleaned = raw.strip()
    if cleaned and not _TODO_TOKEN_RE.match(cleaned):
        raise ValueError(f"待辦狀態格式不合法：{cleaned}")
    return cleaned


def _validate_priority(val: Any) -> str:
    if val is None:
        return ""
    raw = str(val)
    if "\n" in raw or "\r" in raw:
        raise ValueError("優先權不可包含換行")
    cleaned = raw.strip()
    if cleaned and not _PRIORITY_TOKEN_RE.match(cleaned):
        raise ValueError(f"優先權僅允許單一英數字元：{cleaned}")
    return cleaned


def _validate_tags(raw_tags: Any) -> List[str]:
    if raw_tags is None:
        return []
    if not isinstance(raw_tags, (list, tuple)):
        raise ValueError("tags 必須為清單")
    out: List[str] = []
    seen = set()
    for item in raw_tags:
        if item is None:
            continue
        raw = str(item)
        if "\n" in raw or "\r" in raw:
            raise ValueError("標籤不可包含換行")
        cleaned = raw.strip()
        if not cleaned:
            continue
        if len(cleaned) > MAX_TAG_LENGTH:
            raise ValueError(f"單一標籤長度不可超過 {MAX_TAG_LENGTH} 字元")
        if not _TAG_TOKEN_RE.match(cleaned):
            raise ValueError(f"標籤格式不合法：{cleaned}")
        if cleaned not in seen:
            seen.add(cleaned)
            out.append(cleaned)
            if len(out) > MAX_TAGS_PER_NODE:
                raise ValueError(f"標籤數量不可超過 {MAX_TAGS_PER_NODE} 個")
    return out


def _normalize_date_input(val: Any) -> Optional[Dict[str, str]]:
    """Normalize dict or YYYY-MM-DD string into timestamp dict, or None to clear."""
    if val is None or val == "" or val is False:
        return None
    if isinstance(val, dict):
        date_raw = "" if val.get("date") is None else str(val.get("date"))
        if "\n" in date_raw or "\r" in date_raw:
            raise ValueError("日期不可包含換行")
        date_str = date_raw.strip()
        if not date_str:
            return None
        _dt.date.fromisoformat(date_str)
        time_raw = "" if val.get("time") is None else str(val.get("time"))
        if "\n" in time_raw or "\r" in time_raw:
            raise ValueError("時間不可包含換行")
        time_str = time_raw.strip()
        if time_str:
            tm = _TIME_TOKEN_RE.match(time_str)
            if not tm or not (0 <= int(tm.group(1)) <= 23 and 0 <= int(tm.group(2)) <= 59):
                raise ValueError(f"時間格式不合法：{time_str}")
        suffix_raw = "" if val.get("suffix") is None else str(val.get("suffix"))
        if any(ch in suffix_raw for ch in ("\n", "\r", "<", ">", "[", "]")):
            raise ValueError("時間戳後綴包含不合法字元")
        suffix = " ".join(suffix_raw.split())
        _validate_suffix_tokens(suffix)
        if "repeater" in val:
            repeater = _validate_repeater(val.get("repeater"))
            suffix = _merge_repeater_into_suffix(suffix, repeater)
        else:
            repeater = _extract_repeater(suffix)
        raw = format_timestamp(date_str, time_str=time_str, suffix=suffix, active=True)
        return {
            "date": date_str,
            "time": time_str,
            "suffix": suffix,
            "repeater": repeater,
            "raw": raw,
        }
    if isinstance(val, str):
        if "\n" in val or "\r" in val:
            raise ValueError("日期不可包含換行")
        s = val.strip()
        if not s:
            return None
        parsed = parse_timestamp(s)
        if parsed:
            if parsed.get("time"):
                tm = _TIME_TOKEN_RE.match(parsed["time"])
                if not tm or not (0 <= int(tm.group(1)) <= 23 and 0 <= int(tm.group(2)) <= 59):
                    raise ValueError(f"時間格式不合法：{parsed['time']}")
            _validate_suffix_tokens(parsed.get("suffix", ""))
            return parsed
        _dt.date.fromisoformat(s)
        raw = format_timestamp(s, active=True)
        return {"date": s, "time": "", "suffix": "", "repeater": "", "raw": raw}
    raise ValueError(f"Unsupported date value: {val!r}")


def _add_interval(d: _dt.date, amount: int, unit: str) -> _dt.date:
    """Shift a date forward by amount * unit with calendar month/year day clamping."""
    try:
        if unit == "h":
            return d + _dt.timedelta(days=amount // 24)
        if unit == "d":
            return d + _dt.timedelta(days=amount)
        if unit == "w":
            return d + _dt.timedelta(weeks=amount)
        if unit == "m":
            total_months = (d.year * 12 + (d.month - 1)) + amount
            new_year, month_zero = divmod(total_months, 12)
            if new_year > _dt.MAXYEAR:
                raise ValueError("計算後的日期超出有效年份範圍")
            new_month = month_zero + 1
            last_day = calendar.monthrange(new_year, new_month)[1]
            return _dt.date(new_year, new_month, min(d.day, last_day))
        if unit == "y":
            new_year = d.year + amount
            if new_year > _dt.MAXYEAR:
                raise ValueError("計算後的日期超出有效年份範圍")
            last_day = calendar.monthrange(new_year, d.month)[1]
            return _dt.date(new_year, d.month, min(d.day, last_day))
    except OverflowError as exc:
        raise ValueError("計算後的日期超出有效年份範圍") from exc
    raise ValueError(f"不支援的週期單位：{unit}")


def advance_timestamp_repeater(
    ts: Dict[str, str],
    today: Optional[_dt.date] = None,
) -> Dict[str, str]:
    """Advance an Org timestamp dict according to its repeater (+, ++, .+) in O(1) time."""
    base = _dt.date.fromisoformat(str(ts["date"]))
    repeater = _validate_repeater(ts.get("repeater") or _extract_repeater(str(ts.get("suffix") or "")))
    if not repeater:
        raise ValueError("時間戳未包含週期設定")
    m = _REPEATER_RE.match(repeater)
    assert m is not None
    mode, interval_str, unit = m.group(1), m.group(2), m.group(3)
    interval = int(interval_str)
    ref_today = today or _dt.date.today()

    if mode == "+":
        new_date = _add_interval(base, interval, unit)
    elif mode == ".+":
        new_date = _add_interval(ref_today, interval, unit)
    else:  # mode == "++"
        if base > ref_today:
            new_date = _add_interval(base, interval, unit)
        else:
            if unit == "h":
                delta_days = (ref_today - base).days + 1
                k = max(1, (delta_days * 24 + interval - 1) // interval)
                new_date = _add_interval(base, k * interval, unit)
            elif unit == "d":
                k = ((ref_today - base).days // interval) + 1
                new_date = _add_interval(base, k * interval, unit)
            elif unit == "w":
                k = ((ref_today - base).days // (interval * 7)) + 1
                new_date = _add_interval(base, k * interval, unit)
            elif unit == "m":
                m_diff = (ref_today.year * 12 + ref_today.month - 1) - (base.year * 12 + base.month - 1)
                k = max(1, m_diff // interval)
                new_date = _add_interval(base, k * interval, "m")
                if new_date <= ref_today:
                    new_date = _add_interval(base, (k + 1) * interval, "m")
            else:  # unit == "y"
                y_diff = ref_today.year - base.year
                k = max(1, y_diff // interval)
                new_date = _add_interval(base, k * interval, "y")
                if new_date <= ref_today:
                    new_date = _add_interval(base, (k + 1) * interval, "y")

    time_str = str(ts.get("time") or "").strip()
    raw_suffix = str(ts.get("suffix") or "").strip()
    suffix = _merge_repeater_into_suffix(raw_suffix, repeater)
    new_iso = new_date.isoformat()
    raw = format_timestamp(new_iso, time_str=time_str, suffix=suffix, active=True)
    return {
        "date": new_iso,
        "time": time_str,
        "suffix": suffix,
        "repeater": repeater,
        "raw": raw,
    }


def _now_closed_timestamp(now: Optional[_dt.datetime] = None) -> str:
    """Return standard inactive CLOSED timestamp [YYYY-MM-DD Day HH:MM]."""
    dt = now or _dt.datetime.now()
    day_abbr = english_weekday(dt.date())
    return f"[{dt.strftime('%Y-%m-%d')} {day_abbr} {dt.strftime('%H:%M')}]"


def _parse_todo_keywords(preamble_lines: List[str]) -> Tuple[List[str], List[str]]:
    """Extract custom #+TODO: keywords from preamble, preserving defaults if absent."""
    active: List[str] = []
    done: List[str] = []
    found = False
    for line in preamble_lines:
        m = _TODO_DIRECTIVE_RE.match(line.strip())
        if not m:
            continue
        found = True
        spec = m.group(1)
        if "|" in spec:
            left, right = spec.split("|", 1)
            left_tokens = [re.sub(r"\(.*?\)", "", tok).strip() for tok in left.split()]
            right_tokens = [re.sub(r"\(.*?\)", "", tok).strip() for tok in right.split()]
            active.extend(t for t in left_tokens if t and t not in active)
            done.extend(t for t in right_tokens if t and t not in done)
        else:
            tokens = [re.sub(r"\(.*?\)", "", tok).strip() for tok in spec.split()]
            tokens = [t for t in tokens if t]
            if tokens:
                active.extend(t for t in tokens[:-1] if t not in active)
                if tokens[-1] not in done:
                    done.append(tokens[-1])
    if not found:
        return list(DEFAULT_ACTIVE_KEYWORDS), list(DEFAULT_DONE_KEYWORDS)
    if not active and not done:
        return list(DEFAULT_ACTIVE_KEYWORDS), list(DEFAULT_DONE_KEYWORDS)
    return active, done


def _parse_headline_content(
    rest: str, known_keywords: List[str]
) -> Tuple[str, str, str, List[str]]:
    """Parse todo keyword, priority, title, and tags from a headline after '* '."""
    todo = ""
    priority = ""
    tags: List[str] = []

    work = rest
    if known_keywords:
        first_space = work.find(" ")
        if first_space > 0:
            candidate = work[:first_space]
            if candidate in known_keywords:
                todo = candidate
                work = work[first_space + 1 :].lstrip(" ")
        elif work in known_keywords:
            todo = work
            work = ""

    pm = _PRIORITY_RE.match(work)
    if pm:
        priority = pm.group(1)
        work = pm.group(2)

    tm = _TAGS_RE.match(work)
    if tm:
        title = tm.group(1).rstrip()
        tag_str = tm.group(2)
        tags = [t for t in tag_str.strip(":").split(":") if t]
    elif _TAGS_ONLY_RE.match(work.strip()):
        title = ""
        tags = [t for t in work.strip().strip(":").split(":") if t]
    else:
        title = work.rstrip()

    return todo, priority, title, tags


def _parse_planning_line(line: str) -> Optional[Dict[str, Any]]:
    """Parse a line containing SCHEDULED:, DEADLINE:, and/or CLOSED:."""
    stripped = line.strip()
    if not stripped:
        return None
    matches = list(_PLANNING_KEY_RE.finditer(stripped))
    if not matches or matches[0].start() != 0:
        return None

    indent = line[: len(line) - len(line.lstrip(" \t"))]
    result: Dict[str, Any] = {
        "indent": indent,
        "order": [],
        "scheduled": None,
        "deadline": None,
        "closed": None,
    }
    for i, match in enumerate(matches):
        key = match.group(1)
        val_start = match.end()
        val_end = matches[i + 1].start() if i + 1 < len(matches) else len(stripped)
        val_text = stripped[val_start:val_end].strip()
        if key == "SCHEDULED":
            parsed = parse_timestamp(val_text)
            if not parsed:
                return None
            result["scheduled"] = parsed
            result["order"].append("SCHEDULED")
        elif key == "DEADLINE":
            parsed = parse_timestamp(val_text)
            if not parsed:
                return None
            result["deadline"] = parsed
            result["order"].append("DEADLINE")
        elif key == "CLOSED":
            if not (val_text.startswith("[") and "]" in val_text):
                return None
            end_bracket = val_text.index("]") + 1
            result["closed"] = val_text[:end_bracket]
            result["order"].append("CLOSED")
    return result


def parse_org(text: str) -> OrgDocument:
    """Parse an Org-mode text string into an OrgDocument."""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = normalized.split("\n")
    # Preserve trailing newline behavior accurately: if text ends with \n, split has trailing "".
    # We'll work line-by-line by tracking preamble and node line chunks.
    preamble_lines: List[str] = []
    node_chunks: List[Tuple[int, str, List[str]]] = []

    current_level = 0
    current_rest = ""
    current_lines: List[str] = []
    in_nodes = False

    for line in lines:
        hm = _HEADLINE_RE.match(line)
        if hm:
            if in_nodes:
                node_chunks.append((current_level, current_rest, current_lines))
            in_nodes = True
            current_level = len(hm.group(1))
            current_rest = hm.group(2)
            current_lines = []
        else:
            if in_nodes:
                current_lines.append(line)
            else:
                preamble_lines.append(line)

    if in_nodes:
        node_chunks.append((current_level, current_rest, current_lines))

    active_kw, done_kw = _parse_todo_keywords(preamble_lines)
    known_kw = list(dict.fromkeys(active_kw + done_kw))

    # Avoid extra empty trailing element when file has nodes and ends with \n
    if in_nodes and node_chunks:
        last_lvl, last_rest, last_lines = node_chunks[-1]
        if normalized.endswith("\n") and last_lines and last_lines[-1] == "":
            node_chunks[-1] = (last_lvl, last_rest, last_lines[:-1])
    elif not in_nodes and normalized.endswith("\n") and preamble_lines and preamble_lines[-1] == "":
        preamble_lines = preamble_lines[:-1]

    preamble = "\n".join(preamble_lines)

    nodes: List[OrgNode] = []
    for idx, (level, rest, body_lines) in enumerate(node_chunks):
        todo, priority, title, tags = _parse_headline_content(rest, known_kw)
        pos = 0
        planning_indent = ""
        scheduled: Optional[Dict[str, str]] = None
        deadline: Optional[Dict[str, str]] = None
        closed: Optional[str] = None
        planning_order: List[str] = []

        # Parse consecutive planning lines immediately after headline (typically 1 line)
        while pos < len(body_lines):
            parsed_plan = _parse_planning_line(body_lines[pos])
            if not parsed_plan:
                break
            if not planning_indent:
                planning_indent = parsed_plan["indent"]
            if parsed_plan["scheduled"] is not None:
                scheduled = parsed_plan["scheduled"]
            if parsed_plan["deadline"] is not None:
                deadline = parsed_plan["deadline"]
            if parsed_plan["closed"] is not None:
                closed = parsed_plan["closed"]
            for k in parsed_plan["order"]:
                if k not in planning_order:
                    planning_order.append(k)
            pos += 1

        # Parse :PROPERTIES: drawer if present immediately after planning lines
        properties_lines: List[str] = []
        if pos < len(body_lines) and body_lines[pos].strip() == ":PROPERTIES:":
            end_pos = -1
            for scan in range(pos + 1, len(body_lines)):
                if body_lines[scan].strip() == ":END:":
                    end_pos = scan
                    break
            if end_pos != -1:
                properties_lines = body_lines[pos : end_pos + 1]
                pos = end_pos + 1

        body = "\n".join(body_lines[pos:])
        nodes.append(
            OrgNode(
                id=f"n{idx}",
                level=level,
                todo=todo,
                priority=priority,
                title=title,
                tags=tags,
                planning_indent=planning_indent,
                scheduled=scheduled,
                deadline=deadline,
                closed=closed,
                planning_order=planning_order,
                properties_lines=properties_lines,
                body=body,
            )
        )

    return OrgDocument(
        preamble=preamble,
        nodes=nodes,
        active_keywords=active_kw,
        done_keywords=done_kw,
    )


def _format_headline(node: OrgNode) -> str:
    """Format a single OrgNode headline."""
    parts = ["*" * max(1, node.level)]
    if node.todo:
        parts.append(node.todo)
    if node.priority:
        parts.append(f"[#{node.priority}]")
    if node.title:
        parts.append(node.title)
    head = " ".join(parts)
    if node.tags:
        tag_str = ":" + ":".join(node.tags) + ":"
        head = f"{head} {tag_str}" if (node.title or node.todo or node.priority) else f"{head} {tag_str}"
    return head


def _format_planning(node: OrgNode) -> Optional[str]:
    """Format planning line (SCHEDULED / DEADLINE / CLOSED) for an OrgNode."""
    items: Dict[str, str] = {}
    if node.scheduled:
        raw = node.scheduled.get("raw") or format_timestamp(
            node.scheduled["date"],
            time_str=node.scheduled.get("time", ""),
            suffix=node.scheduled.get("suffix", ""),
            active=True,
        )
        items["SCHEDULED"] = f"SCHEDULED: {raw}"
    if node.deadline:
        raw = node.deadline.get("raw") or format_timestamp(
            node.deadline["date"],
            time_str=node.deadline.get("time", ""),
            suffix=node.deadline.get("suffix", ""),
            active=True,
        )
        items["DEADLINE"] = f"DEADLINE: {raw}"
    if node.closed:
        items["CLOSED"] = f"CLOSED: {node.closed}"

    if not items:
        return None

    default_order = ["CLOSED", "DEADLINE", "SCHEDULED"]
    ordered_keys = [k for k in node.planning_order if k in items]
    for k in default_order:
        if k in items and k not in ordered_keys:
            ordered_keys.append(k)

    return f"{node.planning_indent}{' '.join(items[k] for k in ordered_keys)}"


def serialize_node(node: OrgNode) -> str:
    """Serialize a single OrgNode (headline + planning + properties + body)."""
    lines: List[str] = [_format_headline(node)]
    plan_line = _format_planning(node)
    if plan_line is not None:
        lines.append(plan_line)
    if node.properties_lines:
        lines.extend(node.properties_lines)
    if node.body != "":
        lines.extend(node.body.split("\n"))
    return "\n".join(lines)


def serialize_org(doc: OrgDocument) -> str:
    """Serialize an OrgDocument back to standard UTF-8 Org-mode text."""
    chunks: List[str] = []
    if doc.preamble != "":
        chunks.append(doc.preamble)
    for node in doc.nodes:
        chunks.append(serialize_node(node))
    if not chunks:
        return ""
    return "\n".join(chunks) + "\n"


def reassign_ids(doc: OrgDocument) -> OrgDocument:
    """Assign deterministic preorder IDs n0, n1, ... to all nodes in doc."""
    for idx, node in enumerate(doc.nodes):
        node.id = f"n{idx}"
    return doc


def _find_node_index(doc: OrgDocument, node_id: str) -> int:
    for idx, node in enumerate(doc.nodes):
        if node.id == node_id:
            return idx
    raise KeyError(f"Node not found: {node_id}")


def get_subtree_range(nodes: List[OrgNode], idx: int) -> Tuple[int, int]:
    """Return [start, end) slice indices for the node at idx and all its descendants."""
    root_level = nodes[idx].level
    end = idx + 1
    while end < len(nodes) and nodes[end].level > root_level:
        end += 1
    return idx, end


def get_parent_index(nodes: List[OrgNode], idx: int) -> Optional[int]:
    """Return index of nearest preceding node with lower level, or None for root."""
    lvl = nodes[idx].level
    for j in range(idx - 1, -1, -1):
        if nodes[j].level < lvl:
            return j
    return None


def get_outline_path(nodes: List[OrgNode], idx: int) -> List[str]:
    """Return ancestor titles leading up to (excluding) nodes[idx]."""
    path: List[str] = []
    cur = get_parent_index(nodes, idx)
    while cur is not None:
        path.append(nodes[cur].title)
        cur = get_parent_index(nodes, cur)
    path.reverse()
    return path


def get_checklist_stats(body: str) -> Dict[str, int]:
    """Count total and completed checklist items in a node's body."""
    total = 0
    done = 0
    if not body:
        return {"done": 0, "total": 0}
    for line in body.split("\n"):
        m = _CHECKLIST_RE.match(line)
        if m:
            total += 1
            if m.group(2) in ("X", "x"):
                done += 1
    return {"done": done, "total": total}


def _update_title_cookies(title: str, done: int, total: int) -> str:
    """Update [x/y] or [p%] progress cookies in headline title if present."""
    updated = _COOKIE_FRAC_RE.sub(f"[{done}/{total}]", title)
    pct = int((done * 100) / total) if total > 0 else 0
    updated = _COOKIE_PCT_RE.sub(f"[{pct}%]", updated)
    return updated


def document_to_dict(doc: OrgDocument, filename: str = "") -> Dict[str, Any]:
    """Convert an OrgDocument to a JSON-serializable dictionary for API responses."""
    serialized_nodes: List[Dict[str, Any]] = []
    nodes = doc.nodes
    for idx, node in enumerate(nodes):
        p_idx = get_parent_index(nodes, idx)
        parent_id = nodes[p_idx].id if p_idx is not None else None
        has_children = idx + 1 < len(nodes) and nodes[idx + 1].level > node.level
        checklist_stats = get_checklist_stats(node.body)
        serialized_nodes.append(
            {
                "id": node.id,
                "level": node.level,
                "todo": node.todo,
                "priority": node.priority,
                "title": node.title,
                "tags": list(node.tags),
                "scheduled": copy.deepcopy(node.scheduled),
                "deadline": copy.deepcopy(node.deadline),
                "closed": node.closed,
                "body": node.body,
                "parent_id": parent_id,
                "has_children": has_children,
                "checklist_stats": checklist_stats,
                "outline_path": get_outline_path(nodes, idx),
            }
        )
    return {
        "filename": filename,
        "preamble": doc.preamble,
        "active_keywords": list(doc.active_keywords),
        "done_keywords": list(doc.done_keywords),
        "nodes": serialized_nodes,
    }


def add_node(
    doc: OrgDocument,
    title: str,
    todo: str = "",
    level: int = 1,
    parent_id: Optional[str] = None,
    after_id: Optional[str] = None,
    scheduled: Any = None,
    deadline: Any = None,
    body: str = "",
    tags: Optional[List[str]] = None,
    priority: str = "",
) -> Tuple[OrgDocument, str]:
    """Insert a new node into doc and return (updated_doc, new_node_id)."""
    new_doc = copy.deepcopy(doc)
    clean_title = title.replace("\r", "").replace("\n", " ").strip()
    if not clean_title:
        raise ValueError("Node title cannot be empty")

    clean_todo = _validate_todo(todo)
    clean_prio = _validate_priority(priority)
    clean_tags = _validate_tags(tags)
    sched_obj = _normalize_date_input(scheduled)
    dead_obj = _normalize_date_input(deadline)
    closed_val = _now_closed_timestamp() if clean_todo in new_doc.done_keywords else None

    if isinstance(level, bool):
        raise ValueError("Node level must be an integer")
    target_level = int(level)
    if target_level < 1 or target_level > MAX_HEADLINE_LEVEL:
        raise ValueError(f"Node level must be between 1 and {MAX_HEADLINE_LEVEL}")
    insert_idx = len(new_doc.nodes)

    if after_id is not None:
        a_idx = _find_node_index(new_doc, after_id)
        _, insert_idx = get_subtree_range(new_doc.nodes, a_idx)
        target_level = min(MAX_HEADLINE_LEVEL, max(1, new_doc.nodes[a_idx].level))
    elif parent_id is not None:
        p_idx = _find_node_index(new_doc, parent_id)
        _, insert_idx = get_subtree_range(new_doc.nodes, p_idx)
        target_level = new_doc.nodes[p_idx].level + 1
        if target_level > MAX_HEADLINE_LEVEL:
            raise ValueError(f"Node level cannot exceed {MAX_HEADLINE_LEVEL}")

    node = OrgNode(
        id="new",
        level=target_level,
        todo=clean_todo,
        priority=clean_prio,
        title=clean_title,
        tags=clean_tags,
        scheduled=sched_obj,
        deadline=dead_obj,
        closed=closed_val,
        body=body.replace("\r\n", "\n").replace("\r", "\n"),
    )
    new_doc.nodes.insert(insert_idx, node)
    reassign_ids(new_doc)
    return new_doc, node.id


def update_node(
    doc: OrgDocument,
    node_id: str,
    fields: Dict[str, Any],
    now: Optional[_dt.datetime] = None,
) -> Tuple[OrgDocument, str]:
    """Update fields on an existing node and return (updated_doc, node_id)."""
    new_doc = copy.deepcopy(doc)
    idx = _find_node_index(new_doc, node_id)
    node = new_doc.nodes[idx]

    if "title" in fields:
        clean_title = str(fields["title"]).replace("\r", "").replace("\n", " ").strip()
        if not clean_title:
            raise ValueError("Node title cannot be empty")
        node.title = clean_title

    if "priority" in fields:
        node.priority = _validate_priority(fields["priority"])

    if "tags" in fields:
        node.tags = _validate_tags(fields["tags"])

    if "scheduled" in fields:
        node.scheduled = _normalize_date_input(fields["scheduled"])

    if "deadline" in fields:
        node.deadline = _normalize_date_input(fields["deadline"])

    if "todo" in fields:
        new_todo = _validate_todo(fields["todo"])
        was_done = node.todo in new_doc.done_keywords
        is_done = new_todo in new_doc.done_keywords
        has_repeater = bool(
            (node.scheduled and node.scheduled.get("repeater"))
            or (node.deadline and node.deadline.get("repeater"))
        )
        if is_done and not was_done and has_repeater:
            ref_dt = now or _dt.datetime.now()
            ref_today = ref_dt.date()
            if node.scheduled and node.scheduled.get("repeater"):
                node.scheduled = advance_timestamp_repeater(node.scheduled, today=ref_today)
            if node.deadline and node.deadline.get("repeater"):
                node.deadline = advance_timestamp_repeater(node.deadline, today=ref_today)
            node.todo = new_doc.active_keywords[0] if new_doc.active_keywords else ""
            node.closed = None
            node.properties_lines = _upsert_property(
                node.properties_lines, "LAST_REPEAT", _now_closed_timestamp(ref_dt)
            )
        else:
            node.todo = new_todo
            if is_done and not was_done:
                node.closed = _now_closed_timestamp(now)
            elif not is_done and was_done:
                node.closed = None

    if "body" in fields:
        node.body = str(fields["body"] or "").replace("\r\n", "\n").replace("\r", "\n")

    return new_doc, node.id


def delete_node(doc: OrgDocument, node_id: str) -> Tuple[OrgDocument, Optional[str]]:
    """Delete a node and its entire subtree."""
    new_doc = copy.deepcopy(doc)
    idx = _find_node_index(new_doc, node_id)
    start, end = get_subtree_range(new_doc.nodes, idx)
    del new_doc.nodes[start:end]
    reassign_ids(new_doc)
    next_id = None
    if new_doc.nodes:
        next_idx = min(start, len(new_doc.nodes) - 1)
        next_id = new_doc.nodes[next_idx].id
    return new_doc, next_id


def promote_node(doc: OrgDocument, node_id: str) -> Tuple[OrgDocument, str]:
    """Promote a node and its subtree (decrease star level by 1, minimum 1)."""
    new_doc = copy.deepcopy(doc)
    idx = _find_node_index(new_doc, node_id)
    if new_doc.nodes[idx].level <= 1:
        return new_doc, node_id
    start, end = get_subtree_range(new_doc.nodes, idx)
    for i in range(start, end):
        new_doc.nodes[i].level = max(1, new_doc.nodes[i].level - 1)
    return new_doc, node_id


def demote_node(doc: OrgDocument, node_id: str) -> Tuple[OrgDocument, str]:
    """Demote a node and its subtree (increase star level by 1, capped at MAX_HEADLINE_LEVEL)."""
    new_doc = copy.deepcopy(doc)
    idx = _find_node_index(new_doc, node_id)
    start, end = get_subtree_range(new_doc.nodes, idx)
    if any(new_doc.nodes[i].level >= MAX_HEADLINE_LEVEL for i in range(start, end)):
        raise ValueError(f"大綱層級不可超過 {MAX_HEADLINE_LEVEL}")
    for i in range(start, end):
        new_doc.nodes[i].level += 1
    return new_doc, node_id


def _sibling_spans(nodes: List[OrgNode], parent_idx: Optional[int], level: int) -> List[Tuple[int, int]]:
    """Return list of (start, end) spans for siblings sharing parent_idx and level."""
    if parent_idx is None:
        bound_start = 0
        bound_end = len(nodes)
    else:
        _, bound_end = get_subtree_range(nodes, parent_idx)
        bound_start = parent_idx + 1

    spans: List[Tuple[int, int]] = []
    pos = bound_start
    while pos < bound_end:
        if nodes[pos].level == level:
            s, e = get_subtree_range(nodes, pos)
            spans.append((s, e))
            pos = e
        else:
            pos += 1
    return spans


def move_node_up(doc: OrgDocument, node_id: str) -> Tuple[OrgDocument, str]:
    """Move a node's subtree before its previous sibling of the same parent and level."""
    new_doc = copy.deepcopy(doc)
    idx = _find_node_index(new_doc, node_id)
    target_node = new_doc.nodes[idx]
    p_idx = get_parent_index(new_doc.nodes, idx)
    spans = _sibling_spans(new_doc.nodes, p_idx, target_node.level)
    cur_pos = next(i for i, (s, _) in enumerate(spans) if s == idx)
    if cur_pos == 0:
        return new_doc, node_id

    prev_s, prev_e = spans[cur_pos - 1]
    cur_s, cur_e = spans[cur_pos]
    # Note: prev_e == cur_s for contiguous siblings; handle safely via slice reconstruction
    new_nodes = (
        new_doc.nodes[:prev_s]
        + new_doc.nodes[cur_s:cur_e]
        + new_doc.nodes[prev_e:cur_s]
        + new_doc.nodes[prev_s:prev_e]
        + new_doc.nodes[cur_e:]
    )
    new_doc.nodes = new_nodes
    reassign_ids(new_doc)
    return new_doc, target_node.id


def move_node_down(doc: OrgDocument, node_id: str) -> Tuple[OrgDocument, str]:
    """Move a node's subtree after its next sibling of the same parent and level."""
    new_doc = copy.deepcopy(doc)
    idx = _find_node_index(new_doc, node_id)
    target_node = new_doc.nodes[idx]
    p_idx = get_parent_index(new_doc.nodes, idx)
    spans = _sibling_spans(new_doc.nodes, p_idx, target_node.level)
    cur_pos = next(i for i, (s, _) in enumerate(spans) if s == idx)
    if cur_pos >= len(spans) - 1:
        return new_doc, node_id

    cur_s, cur_e = spans[cur_pos]
    next_s, next_e = spans[cur_pos + 1]
    new_nodes = (
        new_doc.nodes[:cur_s]
        + new_doc.nodes[next_s:next_e]
        + new_doc.nodes[cur_e:next_s]
        + new_doc.nodes[cur_s:cur_e]
        + new_doc.nodes[next_e:]
    )
    new_doc.nodes = new_nodes
    reassign_ids(new_doc)
    return new_doc, target_node.id


def toggle_checklist_item(
    doc: OrgDocument, node_id: str, line_index: int
) -> Tuple[OrgDocument, str]:
    """Toggle - [ ] <-> - [X] on the specified body line index and sync title cookie."""
    new_doc = copy.deepcopy(doc)
    idx = _find_node_index(new_doc, node_id)
    node = new_doc.nodes[idx]
    lines = node.body.split("\n") if node.body != "" else []
    if line_index < 0 or line_index >= len(lines):
        raise ValueError(f"Checklist line index out of range: {line_index}")

    m = _CHECKLIST_RE.match(lines[line_index])
    if not m:
        raise ValueError(f"Line {line_index} is not a checklist item")

    new_mark = " " if m.group(2) in ("X", "x") else "X"
    lines[line_index] = f"{m.group(1)}{new_mark}{m.group(3)}"
    node.body = "\n".join(lines)

    stats = get_checklist_stats(node.body)
    node.title = _update_title_cookies(node.title, stats["done"], stats["total"])
    return new_doc, node.id


def _upsert_property(properties_lines: List[str], key: str, value: str) -> List[str]:
    """Insert or update a single :KEY: VALUE entry inside a node's :PROPERTIES: drawer."""
    existing_inner: List[str] = []
    if len(properties_lines) >= 2:
        existing_inner = list(properties_lines[1:-1])
    prefix = f":{key}:"
    filtered = [ln for ln in existing_inner if not ln.strip().startswith(prefix)]
    filtered.append(f":{key}: {value}")
    return [":PROPERTIES:"] + filtered + [":END:"]


def _upsert_archive_properties(
    properties_lines: List[str],
    archived_time: str,
    source_filename: str,
    outline_path: List[str],
) -> List[str]:
    """Insert or update ARCHIVE_* keys in a node's :PROPERTIES: drawer."""
    olpath = "/".join(outline_path) if outline_path else ""
    new_entries = [
        ("ARCHIVE_TIME", archived_time),
        ("ARCHIVE_FILE", source_filename),
    ]
    if olpath:
        new_entries.append(("ARCHIVE_OLPATH", olpath))

    existing_inner: List[str] = []
    if len(properties_lines) >= 2:
        existing_inner = list(properties_lines[1:-1])

    key_set = {k for k, _ in new_entries}
    filtered = [
        ln
        for ln in existing_inner
        if not any(ln.strip().startswith(f":{k}:") for k in key_set)
    ]
    for k, v in new_entries:
        filtered.append(f":{k}: {v}")

    return [":PROPERTIES:"] + filtered + [":END:"]


def extract_for_archive(
    doc: OrgDocument,
    node_id: str,
    source_filename: str,
    archived_at: Optional[_dt.datetime] = None,
) -> Tuple[OrgDocument, str]:
    """Extract a node subtree for archive.org and remove it from doc."""
    new_doc = copy.deepcopy(doc)
    idx = _find_node_index(new_doc, node_id)
    olpath = get_outline_path(new_doc.nodes, idx)
    start, end = get_subtree_range(new_doc.nodes, idx)
    subtree = copy.deepcopy(new_doc.nodes[start:end])
    del new_doc.nodes[start:end]
    reassign_ids(new_doc)

    level_shift = subtree[0].level - 1
    for item in subtree:
        item.level = max(1, item.level - level_shift)

    dt = archived_at or _dt.datetime.now()
    archive_ts = f"{dt.strftime('%Y-%m-%d')} {english_weekday(dt.date())} {dt.strftime('%H:%M')}"
    subtree[0].properties_lines = _upsert_archive_properties(
        subtree[0].properties_lines, archive_ts, source_filename, olpath
    )

    archived_text = "\n".join(serialize_node(item) for item in subtree) + "\n"
    return new_doc, archived_text


def _rebase_subtree_levels(subtree: List[OrgNode], desired_root_level: int) -> None:
    """Shift a subtree's headline levels so its root sits at desired_root_level."""
    delta = desired_root_level - subtree[0].level
    for item in subtree:
        item.level = min(MAX_HEADLINE_LEVEL, max(1, item.level + delta))


def extract_subtree(
    doc: OrgDocument, node_id: str
) -> Tuple[OrgDocument, List[OrgNode], Optional[str]]:
    """Remove a node subtree from doc and return (updated_doc, subtree, next_active_id)."""
    new_doc = copy.deepcopy(doc)
    idx = _find_node_index(new_doc, node_id)
    start, end = get_subtree_range(new_doc.nodes, idx)
    subtree = copy.deepcopy(new_doc.nodes[start:end])
    del new_doc.nodes[start:end]
    reassign_ids(new_doc)
    next_active_id = (
        new_doc.nodes[min(start, len(new_doc.nodes) - 1)].id
        if new_doc.nodes
        else None
    )
    return new_doc, subtree, next_active_id


def insert_subtree(
    doc: OrgDocument,
    subtree: List[OrgNode],
    target_parent_id: Optional[str] = None,
) -> Tuple[OrgDocument, str]:
    """Insert a subtree into doc at root or under target_parent_id and rebase levels."""
    if not subtree:
        raise ValueError("Subtree cannot be empty")
    new_doc = copy.deepcopy(doc)
    cloned = copy.deepcopy(subtree)

    if target_parent_id is None:
        insert_idx = len(new_doc.nodes)
        desired_root_level = 1
    else:
        p_idx = _find_node_index(new_doc, target_parent_id)
        _, insert_idx = get_subtree_range(new_doc.nodes, p_idx)
        desired_root_level = new_doc.nodes[p_idx].level + 1

    _rebase_subtree_levels(cloned, desired_root_level)
    moved_root = cloned[0]
    new_doc.nodes[insert_idx:insert_idx] = cloned
    reassign_ids(new_doc)
    return new_doc, moved_root.id


def refile_node_within_doc(
    doc: OrgDocument,
    node_id: str,
    target_parent_id: Optional[str] = None,
) -> Tuple[OrgDocument, str]:
    """Move a node subtree to root or under target_parent_id within the same document."""
    new_doc = copy.deepcopy(doc)
    src_idx = _find_node_index(new_doc, node_id)
    src_start, src_end = get_subtree_range(new_doc.nodes, src_idx)

    target_marker: Optional[OrgNode] = None
    if target_parent_id is not None:
        tgt_idx = _find_node_index(new_doc, target_parent_id)
        if src_start <= tgt_idx < src_end:
            raise ValueError("無法將項目移動到自己或自己的子項目底下")
        target_marker = new_doc.nodes[tgt_idx]

    subtree = new_doc.nodes[src_start:src_end]
    del new_doc.nodes[src_start:src_end]

    if target_marker is not None:
        new_tgt_idx = new_doc.nodes.index(target_marker)
        _, insert_idx = get_subtree_range(new_doc.nodes, new_tgt_idx)
        desired_root_level = target_marker.level + 1
    else:
        insert_idx = len(new_doc.nodes)
        desired_root_level = 1

    _rebase_subtree_levels(subtree, desired_root_level)
    moved_root = subtree[0]
    new_doc.nodes[insert_idx:insert_idx] = subtree
    reassign_ids(new_doc)
    return new_doc, moved_root.id


def _effective_agenda_date(node: OrgNode) -> Optional[Tuple[str, str]]:
    """Return earliest relevant date tuple (YYYY-MM-DD, kind) for agenda sorting."""
    candidates: List[Tuple[str, str]] = []
    if node.deadline and node.deadline.get("date"):
        candidates.append((node.deadline["date"], "deadline"))
    if node.scheduled and node.scheduled.get("date"):
        candidates.append((node.scheduled["date"], "scheduled"))
    if not candidates:
        return None
    candidates.sort(key=lambda x: (x[0], 0 if x[1] == "deadline" else 1))
    return candidates[0]


def build_agenda(
    files_docs: Dict[str, OrgDocument],
    today: Optional[_dt.date] = None,
) -> Dict[str, Any]:
    """Build cross-file Agenda buckets excluding archive.org and DONE items."""
    ref_day = today or _dt.date.today()
    today_iso = ref_day.isoformat()
    upcoming_end_iso = (ref_day + _dt.timedelta(days=7)).isoformat()

    overdue: List[Dict[str, Any]] = []
    today_items: List[Dict[str, Any]] = []
    upcoming: List[Dict[str, Any]] = []
    waiting: List[Dict[str, Any]] = []
    unscheduled: List[Dict[str, Any]] = []

    for filename in sorted(files_docs.keys()):
        if filename.lower() == "archive.org":
            continue
        doc = files_docs[filename]
        for idx, node in enumerate(doc.nodes):
            if node.todo in doc.done_keywords:
                continue

            eff = _effective_agenda_date(node)
            has_active_todo = node.todo in doc.active_keywords
            if eff is None and not has_active_todo:
                continue

            entry = {
                "filename": filename,
                "node_id": node.id,
                "level": node.level,
                "todo": node.todo,
                "priority": node.priority,
                "title": node.title,
                "tags": list(node.tags),
                "scheduled": copy.deepcopy(node.scheduled),
                "deadline": copy.deepcopy(node.deadline),
                "checklist_stats": get_checklist_stats(node.body),
                "outline_path": get_outline_path(doc.nodes, idx),
            }

            if eff is not None:
                date_iso, _ = eff
                entry["agenda_date"] = date_iso
                if date_iso < today_iso:
                    entry["days_delta"] = (_dt.date.fromisoformat(date_iso) - ref_day).days
                    overdue.append(entry)
                elif date_iso == today_iso:
                    entry["days_delta"] = 0
                    today_items.append(entry)
                elif date_iso <= upcoming_end_iso:
                    entry["days_delta"] = (_dt.date.fromisoformat(date_iso) - ref_day).days
                    upcoming.append(entry)
                elif node.todo == "WAITING":
                    waiting.append(entry)
            else:
                if node.todo == "WAITING":
                    waiting.append(entry)
                elif has_active_todo:
                    unscheduled.append(entry)

    overdue.sort(key=lambda x: (x["agenda_date"], x["filename"], x["node_id"]))
    today_items.sort(key=lambda x: (0 if x.get("deadline") else 1, x["filename"], x["node_id"]))
    upcoming.sort(key=lambda x: (x["agenda_date"], x["filename"], x["node_id"]))

    return {
        "today_date": today_iso,
        "overdue": overdue,
        "today": today_items,
        "upcoming": upcoming,
        "waiting": waiting,
        "unscheduled": unscheduled,
    }


def search_documents(
    files_docs: Dict[str, OrgDocument], query: str
) -> List[Dict[str, Any]]:
    """Case-insensitive cross-file search across titles, bodies, tags, and filenames."""
    q = query.strip().lower()
    if not q:
        return []

    results: List[Dict[str, Any]] = []
    for filename in sorted(files_docs.keys()):
        doc = files_docs[filename]
        for idx, node in enumerate(doc.nodes):
            title_l = node.title.lower()
            body_l = node.body.lower()
            tags_l = " ".join(node.tags).lower()
            if q in title_l or q in body_l or q in tags_l or q in filename.lower():
                snippet = ""
                if q in body_l:
                    for ln in node.body.split("\n"):
                        if q in ln.lower():
                            snippet = ln.strip()[:140]
                            break
                elif node.body:
                    first_line = next((ln.strip() for ln in node.body.split("\n") if ln.strip()), "")
                    snippet = first_line[:140]

                results.append(
                    {
                        "filename": filename,
                        "node_id": node.id,
                        "todo": node.todo,
                        "title": node.title,
                        "tags": list(node.tags),
                        "scheduled": copy.deepcopy(node.scheduled),
                        "deadline": copy.deepcopy(node.deadline),
                        "outline_path": get_outline_path(doc.nodes, idx),
                        "snippet": snippet,
                    }
                )
    return results
