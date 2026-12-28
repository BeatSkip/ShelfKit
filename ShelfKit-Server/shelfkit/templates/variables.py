"""The variables of a template: what each type holds, and what a layout gets to read.

    text number date bool choice    one value per tag
    list     rows with named columns: a menu, a timetable. Typed as lines with | between the
             columns, or followed from a JSON list at a web address, a topic or Home Assistant
    calc     worked out from the variables above it: "price / weight * 1000"
    rule     words, a colour and an icon that depend on another variable, for alarms without
             code. The layout reads data.<name>, data.<name>_color and data.<name>_icon

calc and rule hold nothing of their own, so nobody can set them. A number that remembers its last
values ("keep") also gives data.<name>_history and data.<name>_times, for a chart.
"""

from __future__ import annotations

import json
import math
import re
from datetime import date, datetime

from .. import series
from ..inklayout.expr import MISSING, NOW_FILTERS, ExprError, evaluate

TYPES = ("text", "number", "date", "bool", "choice", "list", "calc", "rule")
WORKED_OUT = ("calc", "rule")
MAX_VARIABLES = 40
MAX_TEXT = 500
MAX_ROWS, MAX_CELL, MAX_COLUMNS, MAX_CASES = 100, 200, 8, 12
HISTORY, TIMES = "_history", "_times"
OPS = ("<", "<=", ">", ">=", "=", "!=", "contains", "empty")
COLOURS = ("black", "red", "yellow/red", "white")
_NAME = re.compile(r"[a-z][a-z0-9_]{0,31}")
# the places a layout reads data from: {{ ... }}, and the attributes that take a bare path
_READS = re.compile(r"""\{\{(.*?)\}\}|\b(?:if|each|values|labels|mark)\s*=\s*(?:"([^"]*)"|'([^']*)')""", re.S)
_QUOTED = re.compile(r"'[^']*'|\"[^\"]*\"")
_PATH = re.compile(r"(?<![\w.])data\.([A-Za-z_]\w*)")
_NOW = re.compile(r"(?<![\w.])now\b|\|\s*(?:" + "|".join(NOW_FILTERS) + r")\b")


class TemplateError(Exception):
    """Something to show the owner."""


# ── values ────────────────────────────────────────────────────────────────────
def check_value(var: dict, value):
    """`value` as this variable stores it; TemplateError when it does not fit. An empty
    text, number, date or choice is a blank, which a layout can test with if=."""
    kind, label = var["type"], var["label"]
    if kind in WORKED_OUT:
        raise TemplateError(f"{label} is worked out from other variables, so it can't be set")
    if kind == "list":
        return _rows(var, value)
    if kind == "bool":
        if isinstance(value, bool):
            return value
        word = str("" if value is None else value).strip().lower()
        if word in ("1", "true", "yes", "on"):
            return True
        if word in ("", "0", "false", "no", "off"):
            return False
        raise TemplateError(f"{label} is yes or no")
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        raise TemplateError(f"{label} is a single value, not a list")
    if kind == "number":
        if isinstance(value, str):
            value = value.strip()
        if value == "":
            return ""
        try:
            number = float(value)
        except (TypeError, ValueError):
            raise TemplateError(f"{label} is a number, such as 12 or 2.50") from None
        if not math.isfinite(number):
            raise TemplateError(f"{label} is a number, such as 12 or 2.50")
        return int(number) if number.is_integer() else number
    text = str(value)
    if len(text) > MAX_TEXT:
        raise TemplateError(f"{label} is at most {MAX_TEXT} characters")
    if kind == "date" and text:
        try:
            return date.fromisoformat(text.strip()).isoformat()
        except ValueError:
            raise TemplateError(f"{label} is a date such as 2026-12-31") from None
    if kind == "choice" and text and text not in var["options"]:
        raise TemplateError(f"{label} is one of: {', '.join(var['options'])}")
    return text


def _cell(value):
    if value is None or isinstance(value, float) and not math.isfinite(value):
        return ""
    if isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, list):
        value = ", ".join(str(v) for v in value if not isinstance(v, (dict, list)))
    elif isinstance(value, dict):
        value = ""
    return " ".join(str(value).split())[:MAX_CELL]


def _inside(item: dict, path: str):
    """item["start"]["dateTime"] for "start.dateTime"; a key with a dot in it also counts."""
    if path in item:
        return item[path]
    at = item
    for key in path.split("."):
        if isinstance(at, list) and key.isdigit() and int(key) < len(at):
            at = at[int(key)]
        elif isinstance(at, dict) and key in at:
            at = at[key]
        else:
            return None
    return at


def _rows(var: dict, value) -> list[dict]:
    """Rows as [{column: value}], from lines of text, or a list of rows or of objects."""
    columns = var["columns"]
    if value in (None, ""):
        return []
    if isinstance(value, str):
        text = value.strip()
        if text[:1] == "[":
            try:
                value = json.loads(text)
            except ValueError:
                value = None
        if isinstance(value, str) or value is None:
            value = [[cell.strip() for cell in line.split("|")] for line in text.splitlines() if line.strip()]
    if isinstance(value, dict):                  # {"a": {...}, "b": {...}}: its values are the rows
        value = list(value.values())
    if not isinstance(value, list):
        raise TemplateError(f"{var['label']} is a list")
    out = []
    for item in value[:MAX_ROWS]:
        if isinstance(item, dict):
            row = {c["name"]: _cell(item[c["name"]] if c["name"] in item else _inside(item, c["from"]))
                   for c in columns}
        else:
            cells = item if isinstance(item, list) else [item]
            row = {c["name"]: _cell(cells[i] if i < len(cells) else "") for i, c in enumerate(columns)}
        if any(v != "" for v in row.values()):
            out.append(row)
    return out


# ── definitions ───────────────────────────────────────────────────────────────
def _columns(label: str, raw) -> list[dict]:
    out = []
    for item in (raw if isinstance(raw, list) else [])[:MAX_COLUMNS + 1]:
        item = item if isinstance(item, dict) else {"name": item}
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        if not _NAME.fullmatch(name):
            raise TemplateError(f"{label}: the column {name!r} starts with a small letter and has small "
                                "letters, digits and _ only")
        if any(c["name"] == name for c in out):
            raise TemplateError(f"{label} has two columns called {name}")
        out.append({"name": name, "from": str(item.get("from") or "").strip()[:200] or name})
    if not out:
        raise TemplateError(f"{label} needs at least one column")
    if len(out) > MAX_COLUMNS:
        raise TemplateError(f"{label} has at most {MAX_COLUMNS} columns")
    return out


def _look(label: str, raw: dict) -> dict:
    """What a rule shows: {text, color, icon}."""
    color, icon = str(raw.get("color") or "black"), str(raw.get("icon") or "")
    if color not in COLOURS:
        raise TemplateError(f"{label}: a colour is one of {', '.join(COLOURS)}")
    if icon:
        from ..inklayout import icons
        if icon not in icons.ICONS:
            raise TemplateError(f"{label}: there is no icon {icon!r}")
    return {"text": str(raw.get("text") or "").strip()[:80], "color": color, "icon": icon}


def _rule(label: str, item: dict, above: list[dict]) -> dict:
    of = str(item.get("of") or "").strip()
    source = next((v for v in above if v["name"] == of), None)
    if source is None:
        raise TemplateError(f"{label}: choose the variable it looks at; it has to stand above {label}")
    if source["type"] in ("rule", "list"):
        raise TemplateError(f"{label} can't look at {source['label']}: that is a {source['type']}")
    cases = []
    for case in (item.get("cases") if isinstance(item.get("cases"), list) else [])[:MAX_CASES]:
        if not isinstance(case, dict) or case.get("op") not in OPS:
            raise TemplateError(f"{label}: a rule compares with one of {', '.join(OPS)}")
        value = case.get("value")
        value = "" if value is None or case["op"] == "empty" else value if isinstance(value, bool) else str(value).strip()[:200]
        if case["op"] in ("<", "<=", ">", ">=") or source["type"] == "date" and case["op"] in ("=", "!="):
            try:
                value = float(value)
                value = int(value) if value.is_integer() else value
            except (TypeError, ValueError, OverflowError):
                raise TemplateError(f"{label}: '{case['op']}' needs a number"
                                    + (", the days from today" if source["type"] == "date" else "")) from None
        cases.append({"op": case["op"], "value": value, **_look(label, case)})
    if not cases:
        raise TemplateError(f"{label} needs at least one rule")
    return {"of": of, "cases": cases, "else": _look(label, item.get("else") if isinstance(item.get("else"), dict) else {})}


def check_variables(raw) -> list[dict]:
    if not isinstance(raw, list) or len(raw) > MAX_VARIABLES:
        raise TemplateError(f"variables is a list of at most {MAX_VARIABLES}")
    out, seen = [], set()
    for item in raw:
        if not isinstance(item, dict):
            raise TemplateError("each variable has a name, a label and a type")
        name = str(item.get("name") or "").strip()
        if not _NAME.fullmatch(name):
            raise TemplateError(f"{name or 'a variable'!r}: a variable name starts with a small letter "
                                "and has small letters, digits and _ only")
        if name in seen:
            raise TemplateError(f"there are two variables called {name}")
        seen.add(name)
        kind = str(item.get("type") or "text")
        if kind not in TYPES:
            raise TemplateError(f"{name}: the type is one of {', '.join(TYPES)}")
        label = str(item.get("label") or "").strip()[:60] or name.replace("_", " ").capitalize()
        var = {"name": name, "type": kind, "options": [], "label": label}
        if kind == "choice":
            raw_options = item.get("options")
            options = [str(o).strip()[:80] for o in raw_options] if isinstance(raw_options, list) else []
            var["options"] = list(dict.fromkeys(o for o in options if o))[:50]
            if not var["options"]:
                raise TemplateError(f"{label} needs at least one option to choose from")
        elif kind == "list":
            var["columns"] = _columns(label, item.get("columns"))
        elif kind == "calc":
            var["expr"] = str(item.get("expr") or "").strip()[:300]
            if not var["expr"]:
                raise TemplateError(f"{label} needs a sum, such as price / weight")
            _calc(var, _computed(out, {v["name"]: v["default"] for v in out}, datetime.now()), datetime.now(), strict=True)
        elif kind == "rule":
            var.update(_rule(label, item, out))
        var["default"] = "" if kind in WORKED_OUT else check_value(var, item.get("default"))
        if kind == "number" and item.get("keep"):
            try:
                keep, every = series.check(item.get("keep"), item.get("every"))
            except ValueError as exc:
                raise TemplateError(f"{label}: {exc}") from None
            if keep:
                var.update(keep=keep, every=every)
        out.append(var)
    for var in out:
        clash = sorted(set(extra_names(var)) & seen)
        if clash:
            what = f"the history of {var['name']}" if clash[0].endswith(HISTORY) else f"a part of {var['name']}"
            raise TemplateError(f"{clash[0]} is {what}: give that variable another name")
    return out


def extra_names(var: dict) -> list[str]:
    """The other names a layout can read of this variable."""
    if var.get("type") == "rule":
        return [var["name"] + "_color", var["name"] + "_icon"]
    return [var["name"] + HISTORY, var["name"] + TIMES] if var.get("keep") else []


# ── what a layout reads ───────────────────────────────────────────────────────
def _expressions(layout: str):
    for match in _READS.finditer(layout):
        yield _QUOTED.sub("''", next((g for g in match.groups() if g is not None), ""))


def variables_read(layout: str) -> set[str]:
    """The variable names a layout reads."""
    return {name for expr in _expressions(layout) for name in _PATH.findall(expr)}


def reads_today(layout: str) -> bool:
    """It looks at the clock ("in 3 days"), so the same values give another picture tomorrow."""
    return any(_NOW.search(expr) for expr in _expressions(layout))


def daily(layout: str, variables: list[dict]) -> bool:
    kinds = {v["name"]: v["type"] for v in variables}
    return (reads_today(layout) or any(_NOW.search(_QUOTED.sub("''", v.get("expr", ""))) for v in variables)
            or any(v["type"] == "rule" and kinds.get(v["of"]) == "date" for v in variables))


def variable_problems(layouts: list[str], variables: list[dict]) -> list[dict]:
    """What the renderer cannot see: names on only one side, as layout diagnostics. The first
    layout is the one being looked at; a variable that only another size uses is fine."""
    have = {v["name"] for v in variables}
    of = {extra: v["name"] for v in variables for extra in extra_names(v)}
    here = {of.get(n, n) for n in variables_read(layouts[0])}
    used = {of.get(n, n) for layout in layouts for n in variables_read(layout)}
    for var in reversed(variables):              # what a rule or sum looks at is in use too
        if var["name"] in used and var.get("type") == "rule":
            used.add(var["of"])
        elif var["name"] in used and var.get("type") == "calc":
            used |= set(re.findall(r"[A-Za-z_]\w*", _QUOTED.sub("''", var["expr"]))) & have
    return ([{"level": "warn", "at": "variables", "msg": f"the layout reads data.{n}, but there is no "
              f"variable {n}: it stays empty"} for n in sorted(here - have)]
            + [{"level": "warn", "at": "variables", "msg": f"the layout never uses the variable {n}"}
               for n in sorted(have - used)])


# ── working out ───────────────────────────────────────────────────────────────
def _calc(var: dict, data: dict, now: datetime, strict: bool = False):
    missing: list[str] = []
    try:
        value = evaluate(var["expr"], {**data, "data": data, "now": now}, missing)
    except ExprError as exc:
        if strict:
            raise TemplateError(f"{var['label']}: {exc}") from None
        return ""
    if strict and missing:
        raise TemplateError(f"{var['label']}: there is no variable {missing[0].removeprefix('data.')} above it")
    if value is MISSING or value is None or isinstance(value, (list, dict)):
        return ""
    if isinstance(value, float):
        value = round(value, 6)
        return int(value) if value.is_integer() else value
    return value


def _matches(case: dict, value, kind: str, now: datetime) -> bool:
    op, wanted = case["op"], case["value"]
    if op == "empty":
        return value in ("", None)
    if value in ("", None):
        return False
    if kind == "date":                           # compared as days from today
        try:
            value = (date.fromisoformat(str(value)) - now.date()).days
        except ValueError:
            return False
    if op == "contains":
        return str(wanted).lower() in str(value).lower()
    if op in ("=", "!="):
        if isinstance(value, bool):
            same = value == (str(wanted).lower() in ("true", "yes", "on", "1"))
        else:
            try:
                same = float(value) == float(wanted)
            except (TypeError, ValueError):
                same = str(value).strip().lower() == str(wanted).strip().lower()
        return same == (op == "=")
    try:
        number, limit = float(value), float(wanted)
    except (TypeError, ValueError):
        return False
    return {"<": number < limit, "<=": number <= limit, ">": number > limit, ">=": number >= limit}[op]


def _computed(variables: list[dict], data: dict, now: datetime) -> dict:
    """Add what the calcs and rules give, from top to bottom."""
    kinds = {v["name"]: v["type"] for v in variables}
    for var in variables:
        if var["type"] == "calc":
            data[var["name"]] = _calc(var, data, now)
        elif var["type"] == "rule":
            look = next((c for c in var["cases"] if _matches(c, data.get(var["of"]), kinds[var["of"]], now)), var["else"])
            data.update({var["name"]: look["text"], f"{var['name']}_color": look["color"],
                         f"{var['name']}_icon": look["icon"]})
    return data


def data_of(variables: list[dict], values: dict, now: float | None = None) -> dict:
    """What the layout gets as `data`. `values` are the tag's stored ones; one that no longer
    fits (the variable's type or options changed) falls back to the default."""
    data = {}
    for var in variables:
        data[var["name"]] = var["default"]
        if var["name"] in values and var["type"] not in WORKED_OUT:
            try:
                data[var["name"]] = check_value(var, values[var["name"]]["value"])
            except TemplateError:
                pass
    return _computed(variables, data, datetime.now() if now is None else datetime.fromtimestamp(now))


def layout_data(variables: list[dict], values: dict, now: float, sample: bool = False) -> dict:
    """data_of(), with the last values of each variable that keeps them. `sample`: made-up ones
    where there are none yet, to design with."""
    data = data_of(variables, values, now)
    for var in variables:
        if var.get("keep"):
            points = (values.get(var["name"]) or {}).get("history")
            past = series.read(points, now, var["keep"], var["every"])
            here = data[var["name"]]
            if sample and sum(v is not None for v in past) < 2:
                middle = here if here != "" else 20
                past = [round(middle + (abs(middle) * 0.15 or 1) * math.sin((i - var["keep"] + 1) / 3), 2)
                        for i in range(var["keep"])]
            data[var["name"] + HISTORY] = past
            data[var["name"] + TIMES] = series.times(now, var["keep"], var["every"])
    return data
