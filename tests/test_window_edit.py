"""Local geometry and dispatch tests. No live model, driver or paid service."""
import json
from types import SimpleNamespace

import pytest

from app import su_harness_tools as su
from app.project_ruby import validate_project_ruby_source
from app.window_edit import plan_resize


PATH = ["UpperWindowBay", "piece_0_3"]
PIECE = {"kind": "resize_window", "target": PATH[1], "width_mm": 3200, "anchor": "center"}
STATE = {"revision": 12, "root_pid": 19}


def measured():
    def solid(lo, hi, hole=None):
        loops = [] if not hole else [
            {"min_mm": [hole[0], y, hole[1]], "max_mm": [hole[2], y, hole[3]]} for y in (lo[1], hi[1])]
        return {"manifold": True, "bounds_mm": {"min": lo, "max": hi}, "inner_loops": loops}
    return {"path": PATH, "revision": 12, "persistent_id": 888, "locked": False, "window_bay": {
        "definition_pid": 778, "definition_instances": 4, "status": "MEASURED", "units": "mm",
        "reference_frame": "bay_definition_local", "axes_in_world": [[0, 1, 0], [-1, 0, 0], [0, 0, 1]],
        "parts": {"Wall": solid([0, 0, 0], [3700, 350, 3400], [400, 150, 3300, 3300]),
                  "Frame": solid([400, 120, 150], [3300, 210, 3300], [460, 210, 3240, 3240]),
                  "Glass": solid([460, 161, 210], [3240, 169, 3240])}}}


def request(piece=PIECE):
    return {"parts": [{"name": PATH[0], "pieces": [piece]}]}


def test_readback_measures_caps_not_just_bounding_dimensions():
    scan = measured()
    assert su.measure_bay(scan)['status'] == 'UNMEASURED'
    caps = [[y,460,3240,210,3240] for y in (161,169)]
    scan['window_bay']['parts']['Glass']['pane_caps'] = caps
    result = su.measure_bay(scan)
    assert result['status'] == 'ALIGNED' and result['panes'] == 1 and result['glass_in_frame_mm'] == 41
    caps[1][3] += 1
    assert su.measure_bay(scan)['status'] == 'MISALIGNED'


@pytest.mark.parametrize("fixed,moves", [("left", [0, 300]), ("center", [-150, 150]), ("right", [-300, 0])])
def test_scope_projects_along_bay_x_and_never_clears_part(fixed, moves):
    prior = measured()
    piece = dict(PIECE, anchor=fixed)
    assert plan_resize(PATH, piece, prior, STATE)["shift_mm"] == moves
    source = su.compile_parts(request(piece), inspection=prior, state=STATE)
    assert validate_project_ruby_source("harness_building", source) == source
    assert "resize_window_bay.call" in source and "clear_owned_contents" not in source
    assert prior == measured()


def divided():
    obj = measured()
    parts = obj["window_bay"]["parts"]
    cells = [(a, b, lo, hi) for a, b in [(460, 1319.6), (1379.6, 3240)]
             for lo, hi in [(210, 967.8), (1027.8, 3240)]]
    parts["Frame"]["inner_loops"] = [
        {"min_mm": [a, y, lo], "max_mm": [b, y, hi]} for y in [120, 210] for a, b, lo, hi in cells]
    parts["Glass"]["pane_caps"] = [[y, *cell] for y in [161, 169] for cell in cells]
    return obj


def test_divided_window_follows_measured_center_ratio_without_stretching_bar():
    scan = divided()
    result = plan_resize(PATH, PIECE, scan, STATE)
    assert [round(v, 4) for _, v in result["pane_shifts_mm"]] == [-150, -54, -54, 150]
    assert scan == divided()
    with pytest.raises(ValueError, match="crush"):
        plan_resize(PATH, dict(PIECE, width_mm=180), scan, STATE)


@pytest.mark.parametrize("damage", ["cap", "missing", "flipped", "rear", "custom", "mirrored"])
def test_nonstock_divided_window_is_never_silently_rebuilt(damage):
    scan = divided()
    parts = scan["window_bay"]["parts"]
    caps = parts["Glass"]["pane_caps"]
    if damage == "cap":
        caps[0][3] += 1
    if damage == "missing":
        caps.pop()
    if damage == "flipped":
        caps.reverse()
    if damage == "rear":
        parts["Frame"]["inner_loops"][5]["min_mm"][1] -= 1
    if damage == "custom":
        caps[2][1] += 20
        parts["Frame"]["inner_loops"][2]["min_mm"][0] += 20
    if damage == "mirrored":
        scan["window_bay"]["axes_in_world"][2][2] = -1
    with pytest.raises(ValueError):
        plan_resize(PATH, PIECE, scan, STATE)


@pytest.mark.parametrize("changes", [{"target": "../piece_0"}, {"width_mm": 3700}, {"width_mm": 120},
    {"width_mm": True}, {"width_mm": 2900}, {"anchor": "all"}, {"repeat": 2}, {"pid": 888},
    {"shift_mm": [100, 200]}, {"color": [90, 60, 90]}])
def test_unsafe_or_noop_request(changes):
    with pytest.raises(ValueError):
        su.compile_parts(request(dict(PIECE, **changes)), inspection=measured(), state=STATE)


@pytest.mark.parametrize("broken", ["hole", "definition", "scaled", "locked", "stale", "unknown", "path", "shared_request"])
def test_stale_or_custom_bays_must_not_fall_back_to_whole_part(broken):
    scan, state, args = measured(), dict(STATE), request()
    if broken == "hole":
        scan["window_bay"]["parts"]["Frame"]["inner_loops"][0]["max_mm"][0] -= 15
    if broken == "definition":
        del scan["window_bay"]["definition_pid"]
    if broken == "scaled":
        scan["window_bay"]["axes_in_world"][0][1] = 0.5
    if broken == "locked":
        scan["locked"] = True
    if broken == "stale":
        state["revision"] += 1
    if broken == "unknown":
        state["write_in_flight"] = {"operation": "pending"}
    if broken == "path":
        scan["path"] = [PATH[0], "piece_0_1"]
    if broken == "shared_request":
        args["parts"].append({"name": "Other", "pieces": [PIECE]})
    with pytest.raises(ValueError):
        su.compile_parts(args, inspection=scan, state=state)


def test_narrow_dispatch_requires_live_read_and_never_reuses_it(tmp_path, monkeypatch):
    calls = []
    def fake_run(params):
        calls.append(params)
        return {"success": True}
    executor = SimpleNamespace(verify_active_model=lambda: {}, ruby_state={su.SCRIPT_ID: dict(STATE)},
                               inspect_owned=lambda args: {"contentItems": [{"text": json.dumps(measured())}]},
                               run=fake_run)
    class FakeExecutor(su.ProjectRubyExecutor):
        def __new__(cls, *args, **kwargs):
            return executor
    monkeypatch.setattr(su, "ProjectRubyExecutor", FakeExecutor)
    def surface(approved):
        return su.SUHarnessTools(tmp_path, None).prepare(project_dir=tmp_path, mcp_enabled=True,
            model_path=tmp_path/"test.skp", model_guid="bound", stage_scoped=True, allowed_parts=approved)
    for approved in (set(), None, {"Other"}, {PATH[0]}):
        current = surface(approved)
        write = lambda: current.dispatch("sketchup_apply_parts", request())
        with pytest.raises(ValueError):
            write()
        current.dispatch("sketchup_inspect_part", {"path": PATH, "window_bay": True})
        if approved != {PATH[0]}:
            with pytest.raises(ValueError):
                write()
            continue
        good = executor.inspect_owned
        executor.inspect_owned = lambda args: {"success": False}
        current.dispatch("sketchup_inspect_part", {"path": PATH, "window_bay": True})
        with pytest.raises(ValueError):
            write()
        with pytest.raises(ValueError, match="Preserve the parent"):
            current.dispatch("sketchup_apply_parts", request(dict(kind="box", origin=[0,0,0], size=[300,300,300])))
        executor.inspect_owned = good
        current.dispatch("sketchup_inspect_part", {"path": PATH, "window_bay": True})
        executor.ruby_state[su.SCRIPT_ID]["root_pid"] += 1
        with pytest.raises(ValueError):
            write()
        executor.ruby_state[su.SCRIPT_ID]["root_pid"] = STATE["root_pid"]
        current.dispatch("sketchup_inspect_part", {"path": PATH, "window_bay": True})
        # Missing diagnostic directory must not turn a committed operation into a retry.
        result = write()
        assert result["success"] is True
        assert result["parts_record"] == "unavailable_after_dispatch_do_not_replay"
        with pytest.raises(ValueError):
            write()
    assert len(calls) == 1 and calls[0]["allowed_mutation_paths"] == [PATH]
    assert calls[0]["update_mode"] == "edit"


def test_public_piece_schema_exposes_input_and_excludes_compiled_fields():
    from jsonschema import Draft202012Validator
    schema = next(t["inputSchema"] for t in su.tool_specs() if t["name"] == "sketchup_apply_parts")
    Draft202012Validator.check_schema(schema)
    validator = Draft202012Validator(schema)
    assert validator.is_valid(request())
    for field in ("before", "shift_mm", "ruby_source", "stair_profiles"):
        assert not validator.is_valid(request({**PIECE, field: []}))
    with pytest.raises(ValueError, match=r"UpperWindowBay.pieces\[0\].+missing.+size.+unsupported.+sze"):
        su.validate_parts(request({"kind": "box", "origin": [0, 0, 0], "sze": [1, 1, 1]}))
