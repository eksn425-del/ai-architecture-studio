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


def series():
    rows = []
    names = [PATH[1], "piece_0_1", "piece_0_2"]
    for i, name in enumerate(names):
        row = divided()
        row.update(path=[PATH[0], name], persistent_id=800 + i)
        row["window_bay"].update(origin_world_mm=[0, i*3700, 0], definition_instances=len(names))
        rows.append(row)
    return dict(PIECE, linked_targets=names[1:]), rows


def test_linked_series_uses_one_delta_and_keeps_explicit_paths(tmp_path, monkeypatch):
    piece, rows = series()
    source = su.compile_parts(request(piece), inspection=rows, state=STATE)
    assert validate_project_ruby_source(su.SCRIPT_ID, source) == source
    assert source.count("resize_window_bay.call") == 1 and "clear_owned_contents" not in source
    calls = []
    def observe(args):
        row = next(r for r in rows if r["path"] == args["path"])
        return {"contentItems": [{"text": json.dumps(row)}]}
    executor = SimpleNamespace(verify_active_model=lambda: {}, ruby_state={su.SCRIPT_ID: dict(STATE)},
                               inspect_owned=observe,
                               run=lambda params, **kw: calls.append((params, kw)) or {"success": True})
    class FakeExecutor(su.ProjectRubyExecutor):
        def __new__(cls, *args, **kwargs):
            return executor
    monkeypatch.setattr(su, "ProjectRubyExecutor", FakeExecutor)
    surf = su.SUHarnessTools(tmp_path, None).prepare(project_dir=tmp_path, mcp_enabled=True,
        model_path=tmp_path/"test.skp", model_guid="bound", stage_scoped=True, allowed_parts={PATH[0]})
    for row in rows:
        with pytest.raises(ValueError):
            surf.dispatch("sketchup_apply_parts", request(piece))
        surf.dispatch("sketchup_inspect_part", {"path": row["path"], "window_bay": True})
    with pytest.raises(ValueError, match="Preserve the parent"):
        surf.dispatch("sketchup_apply_parts", request(dict(kind="box", origin=[0,0,0], size=[300,300,300])))
    assert not calls
    surf.dispatch("sketchup_apply_parts", request(piece))
    assert len(calls) == 1 and calls[0][1] == {"linked_windows": True}
    assert calls[0][0]["allowed_mutation_paths"] == [r["path"] for r in rows]
    assert calls[0][0]["ruby_source"] == source
    with pytest.raises(ValueError):
        surf.dispatch("sketchup_apply_parts", request(piece))


@pytest.mark.parametrize("change", ["partial", "external", "wrong_definition", "wrong_path", "wrong_pid",
                                    "locked", "stale", "rotated", "no_pose", "missing_glass", "unconfirmed"])
def test_linked_series_rejects_incomplete_or_unrelated_windows(change):
    piece, rows = series()
    last = rows[-1]
    bay = last["window_bay"]
    state = dict(STATE)
    if change == "partial":
        rows.pop()
        piece["linked_targets"].pop()
    elif change == "external":
        bay["definition_instances"] += 1
    elif change == "wrong_definition":
        bay["definition_pid"] += 1
    elif change == "wrong_path":
        last["path"][0] = "WingWall"
    elif change == "wrong_pid":
        last["persistent_id"] = rows[0]["persistent_id"]
    elif change == "locked":
        last["locked"] = True
    elif change == "stale":
        last["revision"] -= 1
    elif change == "rotated":
        bay["axes_in_world"] = [[1,0,0],[0,1,0],[0,0,1]]
    elif change == "no_pose":
        del bay["origin_world_mm"]
    elif change == "missing_glass":
        del bay["parts"]["Glass"]["pane_caps"]
    else:
        state["durability_status"] = "unconfirmed"
    with pytest.raises(ValueError):
        su.compile_parts(request(piece), inspection=rows, state=state)


@pytest.mark.parametrize("other", [[], None, True, "all", [PATH[1]], ["piece_0","piece_0"],
                                   ["*"], [["piece_0"]], ["piece_0"]*48])
def test_linked_targets_cannot_be_inferred_or_broadened(other):
    with pytest.raises(ValueError):
        su.validate_parts(request(dict(PIECE, linked_targets=other)))


def test_only_typed_opt_in_requests_a_shared_precommit_proof(tmp_path, monkeypatch):
    from app import project_ruby
    monkeypatch.setattr(project_ruby, "geometry_helper", lambda *_: None)
    ex = object.__new__(su.ProjectRubyExecutor)
    ex.project_id, ex.expected_model_guid = "window-test", "verified"
    ex.expected_model_path = tmp_path / "blank-disposable.skp"
    _, rows = series()
    args = (tmp_path / "resize.rb", tmp_path / "receipt.json", 12, 19)
    params = dict(update_mode="edit", allowed_mutation_names=[PATH[0]],
                  allowed_mutation_paths=[r["path"] for r in rows])
    raw = ex._build_transport_script(*args, **params)
    assert "linked_windows: true" not in raw
    assert "(window_paths.length > 1) == false" in raw
    linked = ex._build_transport_script(*args, linked_windows=True, **params)
    assert "(window_paths.length > 1) == true" in linked
    assert linked.index("linked_windows: true") < linked.index("eval(source, binding")
    assert linked.index("eval(source, binding") < linked.index("KStudioPathScopeGuard.verify!")
    assert all(r["path"][-1] in linked for r in rows)


def test_single_planner_cannot_silently_drop_linked_members():
    piece, rows = series()
    with pytest.raises(ValueError):
        plan_resize(PATH, piece, rows[0], STATE)
    with pytest.raises(ValueError):
        su.compile_parts(request(piece), inspection=rows[0], state=STATE)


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
