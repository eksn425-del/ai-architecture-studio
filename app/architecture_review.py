"""Host-side evidence checks. No model call, geometry edit or visual approval."""
import hashlib
import io
import json
import math
from itertools import product
from pathlib import Path

from PIL import Image


VIEWS = ("front", "oblique", "roof")


def fit_camera(bounds, view):
    """Fit all 8 corners in a conservative perspective cone for the SU 1200x1000 export."""
    from .agent_tools import canonical_camera_from_bounds_mm
    standard = canonical_camera_from_bounds_mm(bounds, view)
    def unit(vector):
        size = math.hypot(*vector)
        return [x / size for x in vector]
    def cross(a, b):
        return [a[i-2] * b[i-1] - a[i-1] * b[i-2] for i in range(3)]
    def dot(a, b):
        return sum(x*y for x, y in zip(a, b))
    back = unit([a-b for a, b in zip(standard['eye_m'], standard['target_m'])])
    right = unit(cross(standard['up_m'], back))
    up = cross(back, right)
    center = [(a+b)/2000 for a, b in zip(bounds["min"], bounds["max"])]
    reach = .82 * math.tan(math.radians(16))
    distance = .25
    for corner in product(*zip(bounds['min'], bounds['max'])):
        delta = [x/1000 - y for x, y in zip(corner, center)]
        required = max(abs(dot(delta, right))/1.2, abs(dot(delta, up))) / reach
        distance = max(distance, dot(delta, back) + max(.2, required))
    return {"target_m": center, "eye_m": [c + distance*d for c, d in zip(center, back)], "up_m": up}


def check_frame(project, record, state, name):
    """Return a digest of decoded pixels. A path or an old thumbnail alone is insufficient."""
    if not isinstance(record, dict):
        return None, "missing"
    for key in ("root_pid", "revision"):
        if (type(record.get(key)) is not int or record[key] <= 0
                or type(state.get(key)) is not int or record[key] != state[key]):
            return None, "stale_" + key
    if state.get("write_in_flight") or state.get("durability_status") == "unconfirmed":
        return None, "unconfirmed_write"
    if record.get("view") != name:
        return None, "different_camera"
    try:
        root = Path(project).resolve()
        folder = root / "outputs" / "renders"
        path = Path(record["path"])
        if (path.parent != folder or path.suffix.lower() != ".png" or ":" in path.name
                or not path.is_file() or path.is_symlink() or path.resolve(strict=True) != path
                or path.stat().st_size > 20_000_000):
            return None, "unavailable_file"
        data = path.read_bytes()
        if not data or hashlib.sha256(data).hexdigest() != record.get("sha256"):
            return None, "content_changed"
        with Image.open(io.BytesIO(data), formats=["PNG"]) as png:
            if min(png.size) < 64 or max(png.size) > 4096 or png.is_animated:
                return None, "invalid_dimensions"
            png.verify()
        with Image.open(io.BytesIO(data), formats=["PNG"]) as png:
            rgba = png.convert("RGBA")
            rgb = Image.new("RGB", rgba.size, "white")
            rgb.paste(rgba, mask=rgba.getchannel("A"))
            if all(a == b for a, b in rgb.getextrema()):
                return None, "blank_frame"
            return hashlib.sha256(str(rgb.size).encode() + rgb.tobytes()).hexdigest(), None
    except (OSError, ValueError, KeyError, TypeError, SyntaxError, Image.DecompressionBombError, RuntimeError):
        return None, "unreadable_frame"


def view_issues(project, views, state):
    issues, by_pixels = {}, {}
    for name in VIEWS:
        if isinstance(views.get(name), dict) and views[name].get("focus_path"):
            issues[name] = "detail_only"
            continue
        pixels, error = check_frame(project, views.get(name), state, name)
        if error:
            issues[name] = error
        elif pixels in by_pixels:
            # Can't tell which one was mislabeled. Request both, no geometry retry.
            issues[name] = issues[by_pixels[pixels]] = "duplicate_image"
        else:
            by_pixels[pixels] = name
    return {name: issues[name] for name in VIEWS if name in issues}


def _moved_plane(prior, old, new):
    """Supersede an old edge only with evidence at BOTH stations, never by shifting the test."""
    if (not prior or prior.get("status") not in ("PARTIAL_WIDTH","NO_SEAM")
            or old.get("status") != "NO_SEAM" or new.get("status") != "FULL_WIDTH"
            or not old.get("read_only") or not new.get("read_only")
            or prior["revision"] >= new["revision"] or old["revision"] != new["revision"]):
        return False
    for k in ("root_pid","axis","span_mm","negative_path","positive_path","elevation_mm"):
        if k not in old or old[k] != new.get(k) or prior.get(k) != old[k]:
            return False
    if prior.get("position_mm") != old.get("position_mm") or new.get("position_mm") == old["position_mm"]:
        return False
    z = old["elevation_mm"]
    def touches(row, side):
        return any(abs(v-z) <= .05 for v in row[side+"_levels_at_plane_mm"])
    if not all(s+"_levels_at_plane_mm" in obj for s in ("positive","negative") for obj in (old,prior)):
        return False
    # Retreat of the slab at the old plane. The other surface still crosses
    # the entire old span. A narrowed span or a partial seam is not sufficient.
    away, through = ("negative","positive") if new["position_mm"] < old["position_mm"] else ("positive","negative")
    return (touches(prior,away) and touches(prior,through)
            and not touches(old,away) and touches(old,through)
            and old.get(through+"_beyond_plane_mm") == [old["span_mm"]]
            and new.get("shared_intervals_mm") == [old["span_mm"]])


def measured_review(quality, state, previous):
    """Keep failures open until the *same* joint or bay is measured again."""
    root, rev = state.get("root_pid"), state.get("revision")
    checks, outstanding = [], {}
    def key(item):
        if item.get("kind") == "window_joint":
            return json.dumps(["window_joint", item["paths"]], ensure_ascii=False)
        if item.get("kind") == "door_reference":
            return json.dumps(["door_reference", item["path"], item["feature"], item["expected"]], ensure_ascii=False)
        def normalized(v):
            if isinstance(v,list):
                return [normalized(x) for x in v]
            return int(v) if isinstance(v,float) and v.is_integer() else v
        return json.dumps([normalized(item.get(k)) for k in (
            "kind", "path", "negative_path", "positive_path", "axis", "position_mm", "elevation_mm", "span_mm"
        )], ensure_ascii=False)
    for item in previous.get("unresolved_measurements", []):
        if root and item.get("root_pid") == root and item.get("revision", 0) <= rev:
            outstanding[key(item)] = item
    current = {}
    for item in (quality.get("level_joints", []) + quality.get("window_checks", []) +
                 quality.get("door_checks", []) + quality.get("door_reference_checks", []) + quality.get("stair_checks", [])):
        if not root or item.get("root_pid") != root:
            continue
        if item.get("revision") == rev:
            current[key(item)] = item
        elif item.get("revision", 0) < rev and item.get("status") not in ("FULL_WIDTH", "ALIGNED"):
            outstanding[key(item)] = item
    moved = [m for m in previous.get("superseded_joint_stations",[])
             if m["new_edge"]["revision"] == rev and m["new_edge"]["root_pid"] == root
             and key(m["old_station"]) not in current and key(m["new_edge"]) not in current]
    stations = {key(m["old_station"]):m["prior"] for m in previous.get("superseded_joint_stations",[])
                if m["new_edge"]["revision"]==rev and m["new_edge"]["root_pid"]==root}
    for ident, item in current.items():
        checks.append(item)
        prior = outstanding.get(ident, stations.get(ident))
        replacement = next((j for j in current.values() if _moved_plane(prior, item, j)), None) if prior else None
        if replacement:
            outstanding.pop(ident, None)
            moved.append({"prior":prior, "old_station":item,"new_edge":replacement})
        elif item.get("status") in ("FULL_WIDTH", "ALIGNED"):
            outstanding.pop(ident, None)
        else:
            outstanding[ident] = item
    failed = any(x.get("revision") == rev and x.get("status") in ("NO_SEAM", "PARTIAL_WIDTH", "MISALIGNED")
                 for x in outstanding.values())
    status = ("FAIL" if failed else "RECHECK" if outstanding else
              "MEASURED_SUBSET" if checks else "NOT_RUN")
    return {"geometry_status": status, "unresolved_measurements": list(outstanding.values()),
            "superseded_joint_stations": moved,
            "level_joints": [x for x in checks if "negative_path" in x or "span_mm" in x][-12:],
            "window_checks": [x for x in checks if x.get("kind") == "window_joint" or
                              ("path" in x and x.get("kind") not in ("glazed_door", "door_reference", "stair_edges"))][-12:],
            "door_reference_checks": [x for x in checks if x.get("kind") == "door_reference"][-24:],
            "stair_checks": [x for x in checks if x.get("kind") == "stair_edges"][-12:],
            "door_checks": [x for x in checks if x.get("kind") == "glazed_door"][-12:]}
