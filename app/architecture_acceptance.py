"""Bind visible design details to scoped, host-measured SketchUp evidence.

No inference or geometry writes here. The caller supplies the *same* guarded
tool surface used for execution. A measured subset never implies visual approval.
"""
from __future__ import annotations

import re
from collections import Counter

from .stair_edges import validate_paths

MAX_CHECKS = 6
TOKEN = r"^[A-Za-z][A-Za-z0-9_-]{0,63}$"
FIELDS = {"door": ("leaves", "transom"), "window": ("mullions", "transoms"),
          "stair": ("treads",)}
RANGES = {"leaves": (1, 2), "mullions": (0, 32), "transoms": (0, 32), "treads": (2, 31)}
LABEL = {"door": "门组", "window": "窗格", "stair": "梯段", "leaves": "门扇数",
         "transom": "上亮", "mullions": "竖梃数", "transoms": "横梃数", "treads": "踏步数"}


def schema():
    path = {"type": "array", "minItems": 1, "maxItems": 8,
            "items": {"type": "string", "pattern": TOKEN}}
    return {"type": "array", "maxItems": MAX_CHECKS,
            "description": "Only decisive visible or requested details. Use exact native paths. For door/window use [Part,piece_0] etc. Stair requires rails with exact guard paths. Omit uncertain counts.",
            "items": {"type": "object", "additionalProperties": False,
                      "required": ["kind", "path", "source"],
                      "properties": {
                          "kind": {"type": "string", "enum": list(FIELDS)},
                          "path": path, "source": {"type": "string", "description": "Supplied source ID or user for explicit user instructions."},
                          "rails": {"type": "array", "minItems": 1, "maxItems": 4, "items": path},
                          "transom": {"type": "boolean", "description": "Fixed glazing ABOVE the leaves."},
                          **{k: {"type": "integer", "minimum": lo, "maximum": hi}
                             for k, (lo, hi) in RANGES.items()}}}}


def validate_checks(graph, sources):
    checks = graph.get("feature_checks", [])
    if not isinstance(checks, list) or len(checks) > MAX_CHECKS:
        raise ValueError("Use at most six critical feature checks.")
    seen = set()
    for check in checks:
        if not isinstance(check, dict) or check.get("kind") not in tuple(FIELDS):
            raise ValueError("Check a door, window or stair.")
        kind, path = check["kind"], check.get("path")
        allowed = {"kind", "path", "source", *FIELDS[kind]}
        rails = []
        if kind == "stair":
            allowed.add("rails")
            rails = check.get("rails")
            validate_paths(path, rails)
        for item in [path, *rails]:
            if (not isinstance(item, list) or not 1 <= len(item) <= 8 or item[0] not in graph["parts"]
                    or any(not isinstance(v, str) or not re.fullmatch(TOKEN, v) for v in item)):
                raise ValueError("Use exact paths under named design parts.")
        if (set(check) - allowed or tuple(path) in seen
                or not isinstance(check.get("source"), str) or check["source"] not in {"user", *sources}
                or not any(k in check for k in FIELDS[kind])):
            raise ValueError("Each checked part needs one distinct path, a source and a typed expectation.")
        seen.add(tuple(path))
        for key in FIELDS[kind]:
            if key not in check:
                continue
            value = check[key]
            if key == "transom":
                if type(value) is not bool:
                    raise ValueError("Use a boolean for transom.")
            elif type(value) is not int or not RANGES[key][0] <= value <= RANGES[key][1]:
                raise ValueError(f"Out of range: {key}.")


def retain_checks(previous, proposal):
    """Do not silently forget acceptance criteria when proposing a local edit."""
    old = previous.get("feature_checks", [])
    if not old:
        return proposal
    checks = list(proposal.get("feature_checks", []))
    by_path = {tuple(v["path"]): v for v in checks}
    for item in old:
        new = by_path.get(tuple(item["path"]))
        if new is None:
            checks.append(item)
        elif new != item:
            if item["path"][0] not in proposal["edit_parts"] or item["kind"] != new["kind"]:
                raise ValueError("保留未授权部位的验收要求。")
            if not item.keys() <= new.keys():
                raise ValueError("局改不得丢失该构件已有的验收项。")
    return {**proposal, "feature_checks": checks}


def describe(k, v):
    if k == "transom":
        return "有上亮" if v else "无上亮"
    return LABEL[k] + str(v)


def plan_text(graph, text):
    checks = graph.get("feature_checks")
    if not checks:
        return text
    rows = []
    for item in checks:
        kind = item["kind"]
        source = "用户要求" if item["source"] == "user" else "参考图 " + item["source"].split("_")[-1]
        expected = "、".join(describe(k, item[k]) for k in FIELDS[kind] if k in item)
        rows.append(f"- {LABEL[kind]}（{source}）{expected}")
    suffix = "\n\n建模后实测\n" + "\n".join(rows)
    return text if text.endswith(suffix) else text + suffix


def arguments(item):
    args = {"path": item["path"]}
    if item["kind"] == "door":
        return dict(args, door_set=True)
    if item["kind"] == "window":
        return dict(args, window_bay=True)
    return dict(args, stair_rails=item["rails"])


def measurement(quality, item, state):
    kind = item["kind"]
    for row in reversed(quality.get(kind + "_checks", [])):
        if (row.get("path") != item["path"] or row.get("root_pid") != state.get("root_pid")
                or row.get("revision") != state.get("revision")):
            continue
        if kind == "stair" and row.get("rail_paths") != item["rails"]:
            continue
        return row
    return None


def compare(item, row):
    kind = item["kind"]
    expected = {k: item[k] for k in FIELDS[kind] if k in item}
    result = dict(kind=kind, path=item["path"], source=item["source"], expected=expected,
                  status="RECHECK", actual={})
    if not row:
        return result
    if row.get("status") == "MISALIGNED":
        result["status"] = "MISALIGNED"
        return result
    if row.get("status") != "ALIGNED":
        return result
    for key in expected:
        if key == "transom":
            v = row.get("transom_mm")
            if type(v) not in (float, int) or not 0 <= v < 100000:
                return result
            v = v > 0
        elif key in ("mullions", "transoms"):
            v = row.get(key)
            if not isinstance(v, list):
                return result
            v = len(v)
        else:
            v = row.get(key)
            if type(v) is not int:
                return result
        result["actual"][key] = v
    if result["actual"] != expected:
        result["status"] = "MISALIGNED"
    elif not row.get("topology_recheck"):
        result["status"] = "ALIGNED"
    return result


def inspect_design(graph, state, quality, *, confirmed, dispatch=None, still_current=None):
    verification = state.get("last_verification", {}) if confirmed else {}
    direct = verification.get("direct_part_readback", [])
    counts = Counter(r.get("name") for r in direct)
    complete = (verification.get("direct_part_count") == len(direct)
                and verification.get("direct_parts_complete") is True)
    absent = [n for n in graph["parts"] if not counts[n]]
    ambiguous = [n for n in graph["parts"] if counts[n] > 1]
    empty = [r["name"] for r in direct if r.get("name") in graph["parts"] and not r.get("bounds_mm")]
    checks, reads = [], []
    for item in graph.get("feature_checks", []):
        row = measurement(quality, item, state) if confirmed else None
        if (confirmed and row is None and dispatch and counts[item["path"][0]] == 1
                and still_current and still_current()):
            receipt = {"path": item["path"], "status": "unverified"}
            reads.append(receipt)
            try:
                dispatch("sketchup_inspect_part", arguments(item))
                if still_current():
                    row = measurement(quality, item, state)
                    if row:
                        receipt["status"] = row.get("status", "unverified")
            except Exception as exc:
                # Only a diagnostic. No raw exception/path/credentials in chat or retries.
                receipt["error_type"] = type(exc).__name__
                dispatch = None
        checks.append(compare(item, row))
    if confirmed and still_current and not still_current():
        return inspect_design(graph, state, quality, confirmed=False) | {"reads": reads}
    failed = bool((complete and absent) or ambiguous or any(c["status"] == "MISALIGNED" for c in checks))
    pending = (not confirmed or not complete or empty or any(c["status"] == "RECHECK" for c in checks))
    return {"status": "FAIL" if failed else "RECHECK" if pending else "MEASURED_SUBSET",
            "inventory_complete": complete, "missing_parts": absent if complete else [],
            "unverified_parts": ([] if complete else absent) + empty, "ambiguous_parts": ambiguous,
            "checks": checks, "reads": reads, "expected_count": len(graph["parts"])}


def notice(report):
    if not report:
        return ""
    issues = []
    if report["missing_parts"]:
        issues.append(f"方案中有 {len(report['missing_parts'])} 个构件组未找到")
    if report["ambiguous_parts"]:
        issues.append("发现重名构件组，需确认修改对象")
    if report["unverified_parts"] or not report["inventory_complete"]:
        issues.append("构件清单未完整核实")
    for check in report["checks"]:
        kind = LABEL[check["kind"]]
        if check["status"] == "RECHECK":
            issues.append(kind + "待实测")
        elif check["status"] == "MISALIGNED":
            changes = [f"预期{describe(k,v)}，实测{describe(k,check['actual'][k])}"
                       for k,v in check["expected"].items() if k in check["actual"] and check["actual"][k] != v]
            issues.append(kind + ("、".join(changes) if changes else "几何不吻合"))
    if issues:
        return "本轮尚未通过方案核对。" + "。".join(dict.fromkeys(issues)) + "。"
    return ""
