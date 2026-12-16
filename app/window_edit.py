"""Derive an exact single or linked window edit from live native inspections."""
import math
import re


def check_resize(piece):
    if set(piece) - {"linked_targets"} != {"kind", "target", "width_mm", "anchor"}:
        raise ValueError("resize_window needs kind, target, final width_mm, anchor and optionally linked_targets.")
    linked = piece.get("linked_targets", [])
    if "linked_targets" in piece and (not isinstance(linked, list) or not 1 <= len(linked) <= 47):
        raise ValueError("Include 1..47 other exact child names for a linked edit, or omit linked_targets.")
    targets = [piece["target"], *linked]
    if any(not isinstance(t, str) or not re.fullmatch(r"piece_[0-9]{1,3}(?:_[0-9]{1,2})?", t) for t in targets):
        raise ValueError("Use the exact observed window_bay child name, e.g. piece_0_2.")
    if len(targets) != len(set(targets)):
        raise ValueError("List each linked window exactly once.")
    if type(piece["width_mm"]) not in (float, int) or not 1 <= piece["width_mm"] <= 100000:
        raise ValueError("width_mm must be the final wall opening width in mm.")
    if piece["anchor"] not in ("left", "center", "right"):
        raise ValueError("Choose one fixed local anchor: left, center, right.")
    return targets


def _box(row):
    bounds = row["bounds_mm"]
    lo, hi = bounds["min"], bounds["max"]
    if any(not isinstance(end, list) or len(end) != 3 or any(
            type(n) not in (int, float) or not -100000 <= n <= 100000 for n in end) for end in (lo, hi)):
        raise ValueError("Unusable local solid bounds.")
    if row["manifold"] is not True or min(b - a for a, b in zip(lo, hi)) < 1:
        raise ValueError("Open or degenerate window solid.")
    return lo, hi


def _check_hole(solid, outside, inside):
    lo, hi = outside
    a, b = inside
    if min(a[0] - lo[0], hi[0] - b[0], a[2] - lo[2], hi[2] - b[2]) < 1 or a[1] < lo[1] or b[1] > hi[1]:
        raise ValueError("The measured window layers are not nested.")
    loops = solid["inner_loops"]
    if len(loops) != 2:
        raise ValueError("Expected front and rear opening loops.")
    for loop, y in zip(loops, (lo[1], hi[1])):
        # Loop vertices have two decimals, the legacy bounds helper has one.
        for key, point in (("min_mm", a), ("max_mm", b)):
            values = loop[key]
            if len(values) != 3 or any(not math.isclose(v, wanted, abs_tol=0.056)
                                       for v, wanted in zip(values, (point[0], y, point[2]))):
                raise ValueError("Window solid and opening edges do not meet.")


def _pane_columns(rows, frame, glass):
    """Pair measured frame holes with both glass caps. Accept rectangular grids only."""
    loops = rows["Frame"]["inner_loops"]
    caps = rows["Glass"].get("pane_caps")
    if not caps and len(loops) == 2 and "pane_caps" not in rows["Glass"]:
        _check_hole(rows["Frame"], frame, glass)
        return [(glass[0][0], glass[1][0])]
    if not isinstance(caps, list) or len(caps) != len(loops) or len(caps) % 2 or not 2 <= len(caps) <= 32:
        raise ValueError("Missing paired glass measurements. Inspect the window again.")
    count = len(caps) // 2
    cells = []
    for i, (hole, cap) in enumerate(zip(loops, caps)):
        a, b = hole["min_mm"], hole["max_mm"]
        side = i // count
        if (len(cap) != 5 or len(a) != 3 or len(b) != 3
                or any(type(x) not in (float, int) or not math.isfinite(x) for x in cap + a + b)
                or cap[1:] != [a[0], b[0], a[2], b[2]] or a[1] != b[1]
                or abs(cap[0] - glass[side][1]) > .056 or abs(a[1] - frame[side][1]) > .056):
            raise ValueError("Frame grid and glass caps do not match.")
        cells.append(tuple(cap[1:]))
    xs = sorted(set(c[:2] for c in cells))
    zs = sorted(set(c[2:] for c in cells))
    if cells != [x + z for x in xs for z in zs] * 2:
        raise ValueError("Incomplete rectangular window grid.")
    for axis, spans in [(0, xs), (2, zs)]:
        lo, hi = spans[0][0], spans[-1][1]
        if (len(spans) > 6 or any(b-a < 1 for a, b in spans)
                or any(n[0] - p[1] < 1 for p, n in zip(spans, spans[1:]))
                or min(lo-frame[0][axis], frame[1][axis]-hi) < .94
                or abs(lo-glass[0][axis]) > .056 or abs(hi-glass[1][axis]) > .056):
            raise ValueError("Invalid grid extents or short pane edges.")
    if glass[0][1] < frame[0][1] or glass[1][1] > frame[1][1]:
        raise ValueError("Glass is outside the frame.")
    return xs


def measure_bay(snapshot):
    """Report actual pane layout and depth offsets in the definition's own coordinates."""
    try:
        bay = snapshot["window_bay"]
        if (bay.get("status") != "MEASURED" or bay.get("units") != "mm"
                or bay.get("reference_frame") != "bay_definition_local"):
            return {"status": "UNMEASURED"}
        rows = bay["parts"]
        if not rows["Glass"].get("pane_caps"):
            return {"status": "UNMEASURED", "reason": "missing_native_glass_caps"}
        wall, frame, glass = (_box(rows[k]) for k in ("Wall", "Frame", "Glass"))
        _check_hole(rows["Wall"], wall, frame)
        xs = _pane_columns(rows, frame, glass)
        zs = sorted(set(tuple(c[3:]) for c in rows["Glass"]["pane_caps"]))
        def centers(intervals):
            start, end = intervals[0][0], intervals[-1][1]
            return [round(((a[1] + b[0]) / 2 - start) / (end - start), 5)
                    for a, b in zip(intervals, intervals[1:])]
        return {"status": "ALIGNED", "panes": len(xs) * len(zs),
                "mullions": centers(xs), "transoms": centers(zs),
                "opening_width_mm": round(frame[1][0] - frame[0][0], 2),
                "frame_in_wall_mm": round(frame[0][1] - wall[0][1], 2),
                "glass_in_frame_mm": round(glass[0][1] - frame[0][1], 2)}
    except ValueError as error:
        return {"status": "MISALIGNED", "reason": str(error)}
    except (TypeError, AttributeError, IndexError, KeyError, ArithmeticError):
        return {"status": "UNMEASURED", "reason": "incomplete_native_readback"}


def _pane_shifts(columns, left, change):
    lo, hi = columns[0][0], columns[-1][1]
    # Keep each mullion's width fixed and its center proportional to the clear opening.
    deltas = [left]
    for prev, nxt in zip(columns, columns[1:]):
        ratio = ((prev[1] + nxt[0]) * .5 - lo) / (hi - lo)
        deltas.append(left + ratio * change)
    deltas.append(left + change)
    for i, (a, b) in enumerate(columns):
        if b - a + deltas[i+1] - deltas[i] < 1:
            raise ValueError("The new width would crush a glass pane.")
    return [[x, deltas[i+j]] for i, span in enumerate(columns) for j, x in enumerate(span)]


def plan_resize(path, piece, inspection, state):
    check_resize(piece)
    if "linked_targets" in piece or path[-1] != piece["target"]:
        raise ValueError("Single-window plan requires the exact observed target.")
    try:
        if (not isinstance(inspection, dict) or inspection.get("path") != path
                or not state.get("root_pid") or type(state.get("revision")) is not int
                or inspection.get("revision") != state["revision"] or state.get("write_in_flight")
                or state.get("durability_status") == "unconfirmed" or inspection.get("locked") is not False):
            raise ValueError("Inspect this exact unlocked bay at the current revision with window_bay=true first.")
        bay = inspection["window_bay"]
        if (bay["status"] != "MEASURED" or bay["units"] != "mm" or bay["reference_frame"] != "bay_definition_local"
                or any(type(v) is not int or v < 1 for v in (inspection["persistent_id"], bay["definition_pid"]))):
            raise ValueError("Missing native window identity or dimensions.")
        rows = bay["parts"]
        wall, frame, glass = (_box(rows[name]) for name in ("Wall", "Frame", "Glass"))
        _check_hole(rows["Wall"], wall, frame)
        columns = _pane_columns(rows, frame, glass)
        if rows["Glass"]["inner_loops"]:
            raise ValueError("Unexpected holes in glass.")
        axes = bay["axes_in_world"]
        if (len(axes) != 3 or any(len(a) != 3 for a in axes)
                or any(not math.isclose(sum(x*y for x, y in zip(a, b)), float(i == k), abs_tol=5e-6)
                       for i, a in enumerate(axes) for k, b in enumerate(axes))):
            raise ValueError("Scaled or skewed bay axes.")
        a, b, c = axes
        if sum(c[i] * (a[i-2]*b[i-1] - a[i-1]*b[i-2]) for i in range(3)) < .99999:
            raise ValueError("Mirrored bay axes.")
    except (KeyError, TypeError, IndexError, OverflowError) as error:
        raise ValueError("Incomplete native window inspection. Reinspect the exact target.") from error
    old = frame[1][0] - frame[0][0]
    change = piece["width_mm"] - old
    if abs(change) < 0.1:
        raise ValueError("The requested width already matches the opening. Do not replay this edit.")
    left = -change * {"left": 0, "center": 0.5, "right": 1}[piece["anchor"]]
    right = left + change
    if min(frame[0][0] + left - wall[0][0], wall[1][0] - frame[1][0] - right,
           glass[1][0] - glass[0][0] + change) < 1:
        raise ValueError("The new opening must retain both side walls and a clear glass pane of at least 1 mm.")
    return {"path": path, "pid": inspection["persistent_id"], "before": bay,
            "pane_shifts_mm": _pane_shifts(columns, left, change),
            "shift_mm": [left, right], "width_mm": piece["width_mm"]}


def plan_window_edit(parent, piece, inspection, state):
    """A linked edit names every occurrence. Never infer membership from similar geometry."""
    targets = check_resize(piece)
    if len(targets) == 1:
        return plan_resize([parent, targets[0]], piece, inspection, state)
    if not isinstance(inspection, list) or len(inspection) != len(targets):
        raise ValueError("Inspect every linked window at the current revision before a linked edit.")
    single = {k: v for k, v in piece.items() if k != "linked_targets"}
    result = None
    seen = set()
    for name, row in zip(targets, inspection):
        plan = plan_resize([parent, name], dict(single, target=name), row, state)
        bay = plan["before"]
        origin = bay.get("origin_world_mm")
        if (not isinstance(origin, list) or len(origin) != 3 or
                any(type(v) not in (int, float) or not math.isfinite(v) for v in origin)
                or type(bay.get("definition_instances")) is not int
                or bay["definition_instances"] != len(targets) or plan["pid"] in seen
                or measure_bay(row)["status"] != "ALIGNED"):
            raise ValueError("Require the complete measured set of distinct linked windows. Preserve other bays.")
        seen.add(plan["pid"])
        if result is None:
            result = dict(plan, linked=[])
        else:
            # Same native definition and local frame. Pass only the pose difference
            # to the native guard so a large grid need not duplicate every pane.
            if bay != dict(result["before"], origin_world_mm=origin):
                raise ValueError("All linked windows must share one definition, orientation and pane layout.")
            result["linked"].append({"path": plan["path"], "pid": plan["pid"], "origin_world_mm": origin})
    return result
