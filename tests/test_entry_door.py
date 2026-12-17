import itertools
import json
from types import SimpleNamespace

import pytest

from app import entry_door, su_harness_tools as su
from app.architecture_review import measured_review
from app.project_ruby import validate_project_ruby_source


def args(**kw):
    item = dict(kind="glazed_door", origin=[10,0,3000], size=[1620,90,2600],
                leaves=2, frame_width_mm=45, transom_mm=330, rotation_deg=90)
    return {"parts":[{"name":"Lobby", "pieces":[{**item, **kw}]}]}


def snapshot(**kw):
    assembly = su.validate_parts(args(**kw))[0]["pieces"][0]["door_members"]
    solids, measured = [], {}
    for group, row in assembly.items():
        measured[group] = {}
        for label, (low, dims) in row.items():
            high = [l+d for l,d in zip(low,dims)]
            assert min(dims) > 0
            solids.append((low,high))
            measured[group][label] = dict(min=low, max=high, size=dims)
    for (a,b),(c,d) in itertools.combinations(solids,2):
        assert any(min(x,y) <= max(u,v)+1e-6 for x,y,u,v in zip(b,d,a,c))
    return dict(path=["Lobby","piece_0"], revision=3, read_only=True,
                door_set=dict(members=measured, origin_mm=[10,0,3000], width_axis=[0,1,0]))


@pytest.mark.parametrize("leaves,overlight", [(1,0),(1,300),(2,0),(2,330)])
def test_frame_in_measured_opening(leaves,overlight):
    data = args(leaves=leaves,transom_mm=overlight)
    source = su.compile_parts(data)
    assert validate_project_ruby_source(su.SCRIPT_ID, source) == source
    assert "door_members" not in data["parts"][0]["pieces"][0]
    assert "door_members" not in su.piece_schema()["properties"]
    check = entry_door.measure(snapshot(leaves=leaves, transom_mm=overlight))
    assert check["status"] == "ALIGNED" and not check["fixed_sill"]
    assert check["outer_sill_endpoints_mm"] == [[10,0,3000],[10,1620,3000]]
    assert check["header_height_mm"] == 2555 - (45 + overlight if overlight else 0)
    assert check["leaf_floor_gap_mm"] == 8 and check["leaves"] == leaves


@pytest.mark.parametrize("kw", [dict(transom_mm=1500),dict(transom_mm=1),dict(frame_width_mm=True),
        dict(leaves=True),dict(leaves=3),dict(size=[900,80,2600]),dict(size=[1500,39,2200]),
        dict(glass_color=[0,0,-1]),dict(glass_alpha=float("nan")),dict(glass_alpha=0),
        dict(door_members={}),dict(repeat=2),dict(transom_mm=-2),dict(rotation_deg=float("inf"))])
def test_bad_spec_has_no_geometry(kw):
    with pytest.raises(ValueError):
        su.compile_parts(args(**kw))


def test_native_failures_do_not_disappear_on_revision_or_window_review():
    row = snapshot()
    data = row["door_set"]["members"]
    data["Frame"]["Sill"] = data["Frame"]["Head"]
    assert entry_door.measure(row)["status"] == "MISALIGNED"
    del data["Frame"]["Sill"], data["Frame"]["Glass"]
    assert entry_door.measure(row)["status"] == "MISALIGNED"
    row = snapshot()
    row["door_set"]["members"]["Leaf2"]["Glass"]["max"][2] -= 1
    bad = dict(entry_door.measure(row), root_pid=19, revision=3, path=row["path"])
    state = dict(root_pid=19,revision=3)
    old = measured_review(dict(door_checks=[bad]), state, {})
    assert old["geometry_status"] == "FAIL" and not old["window_checks"]
    state["revision"] = 4
    other = dict(root_pid=19,revision=4,path=row["path"],status="ALIGNED")
    assert measured_review(dict(window_checks=[other]), state, old)["geometry_status"] == "RECHECK"
    assert measured_review(dict(door_checks=[dict(other,kind="glazed_door")]),state,old)["geometry_status"] == "MEASURED_SUBSET"
    assert entry_door.measure({"door_set":{"members":None}})["status"] == "UNMEASURED"


def test_typed_inspection_rejects_stale_or_ambiguous_readback(tmp_path, monkeypatch):
    row = snapshot()
    ex = SimpleNamespace(verify_active_model=lambda:{},ruby_state={su.SCRIPT_ID:dict(root_pid=5,revision=3)},
                         inspect_owned=lambda a:dict(success=True,contentItems=[dict(text=json.dumps(row))]))
    monkeypatch.setattr(su,"ProjectRubyExecutor",lambda *a,**kw:ex)
    ctx = su.SUHarnessTools(tmp_path,None).prepare(project_dir=tmp_path, mcp_enabled=True, model_path="a.skp", model_guid="m")
    request = dict(path=row["path"],door_set=True)
    reply = ctx.dispatch("sketchup_inspect_part",request)
    assert json.loads(reply["contentItems"][0]["text"])["native_quality"]["status"] == "ALIGNED"
    assert ctx.quality_state["door_checks"][0]["root_pid"] == 5
    row["revision"] += 1
    for extra in ({},dict(path=[]),dict(window_bay=True),dict(offset=1),dict(door_set="true")):
        with pytest.raises(ValueError):
            ctx.dispatch("sketchup_inspect_part",{**request,**extra})


def door_context(tmp_path, monkeypatch, state, read):
    ex = SimpleNamespace(verify_active_model=lambda: {}, ruby_state={su.SCRIPT_ID:state}, inspect_owned=read)
    monkeypatch.setattr(su, "ProjectRubyExecutor", lambda *a, **kw: ex)
    return su.SUHarnessTools(tmp_path, None).prepare(
        project_dir=tmp_path, mcp_enabled=True, model_path="qa.skp", model_guid="disposable")


def test_aligned_door_can_still_miss_source_glazing(tmp_path, monkeypatch):
    state = dict(root_pid=19, revision=3)
    row = snapshot(size=[1200,100,2100], frame_width_mm=42, transom_mm=0)

    def read(args):
        assert set(args) == {"path", "door_set", "limit", "script_id"}
        return dict(success=True, contentItems=[dict(text=json.dumps(row))])

    ctx = door_context(tmp_path, monkeypatch, state, read)
    def inspect(**extra):
        args = dict(path=row["path"], door_set=True, **extra)
        return json.loads(ctx.dispatch("sketchup_inspect_part", args)["contentItems"][0]["text"])

    report = inspect(expected_leaves=2, expected_transom=True)
    assert report["native_quality"]["status"] == "ALIGNED"
    assert report["native_quality"]["leaf_width_mm"] == 553.5
    assert report["reference_checks"][0]["actual"] == 2
    assert report["reference_checks"][1]["actual"] is False
    fit = report["reference_checks"][1]["fit"]
    assert fit["minimum_outer_height_mm"] == 2222
    raised = snapshot(size=[1200,100,fit["minimum_outer_height_mm"]], frame_width_mm=42,
                      transom_mm=fit["minimum_transom_mm"])
    for name in ("Leaf1", "Leaf2"):
        assert raised["door_set"]["members"][name] == row["door_set"]["members"][name]
    # A weaker check, the opposite assumption and a different door cannot erase the failure.
    inspect()
    inspect(expected_transom=False)
    old = measured_review(ctx.quality_state, state, {})
    assert old["geometry_status"] == "FAIL" and len(old["unresolved_measurements"]) == 1
    assert old["unresolved_measurements"][0]["feature"] == "transom"
    assert not old["window_checks"]
    from app.deepseek_studio import measurement_notice
    notice = measurement_notice(dict(old, revision=3))
    assert "门上方缺少" in notice and "2222" in notice and "2100" in notice
    assert "2222" not in measurement_notice(dict(old, revision=4))
    state["revision"] = 4
    row = dict(snapshot(), revision=4, path=["Porch","piece_0"])
    inspect(expected_transom=True)
    assert measured_review(ctx.quality_state, state, old)["geometry_status"] == "RECHECK"
    row["path"] = ["Lobby","piece_0"]
    inspect(expected_transom=True)
    assert measured_review(ctx.quality_state, state, old)["geometry_status"] == "MEASURED_SUBSET"


@pytest.mark.parametrize("extra", [dict(expected_transom="false"), dict(expected_transom=1),
    dict(expected_transom=None), dict(expected_leaves=False), dict(expected_leaves=0),
    dict(expected_leaves=3), dict(expected_leaves=2, door_set=False), dict(expected_transom=True, offset=1)])
def test_door_reference_contract_before_native_read(tmp_path, monkeypatch, extra):
    ctx = door_context(tmp_path, monkeypatch, dict(root_pid=1, revision=3), lambda _:pytest.fail("native read"))
    with pytest.raises(ValueError):
        ctx.dispatch("sketchup_inspect_part", {**dict(path=["D"], door_set=True), **extra})


@pytest.mark.parametrize("failure", ["stale", "failed", "empty", "unknown", "exception", "untrusted", "pending"])
def test_unreadable_door_keeps_review_open(tmp_path, monkeypatch, failure):
    state = dict(root_pid=1, revision=3)
    def read(_):
        if failure == "exception":
            raise ValueError("connector failure")
        row = snapshot()
        if failure == "stale":
            row["revision"] = 2
        if failure == "unknown":
            row["door_set"] = {}
        if failure == "untrusted":
            row["read_only"] = False
        assert failure != "pending"
        return dict(success=failure != "failed", contentItems=[] if failure == "empty" else [dict(text=json.dumps(row))])
    if failure == "pending":
        state["durability_status"] = "unconfirmed"
    ctx = door_context(tmp_path, monkeypatch, state, read)
    args = dict(path=["Lobby","piece_0"], door_set=True, expected_leaves=1)
    if failure in ("stale","exception","untrusted","pending"):
        with pytest.raises(ValueError):
            ctx.dispatch("sketchup_inspect_part", args)
    else:
        ctx.dispatch("sketchup_inspect_part", args)
    q = measured_review(ctx.quality_state, state, {})
    assert q["geometry_status"] == "RECHECK"
    assert q["door_reference_checks"][0]["status"] == "RECHECK"
    assert q["door_reference_checks"][0]["actual"] is None


def test_door_wrong_leaf_count_and_extra_overlight(tmp_path, monkeypatch):
    state = dict(root_pid=7, revision=3)
    row = snapshot(leaves=1, transom_mm=140)
    ctx = door_context(tmp_path, monkeypatch, state, lambda _:dict(success=True,contentItems=[dict(text=json.dumps(row))]))
    ctx.dispatch("sketchup_inspect_part",dict(path=row["path"],door_set=True,expected_leaves=2,expected_transom=False))
    bad = measured_review(ctx.quality_state, state, {})
    assert bad["geometry_status"] == "FAIL"
    assert len(bad["unresolved_measurements"]) == 2
    assert [q["actual"] for q in bad["door_reference_checks"]] == [1,True]
    assert not measured_review({}, dict(state, root_pid=8), bad)["unresolved_measurements"]


def test_door_failure_survives_identity_loss_in_next_turn(tmp_path, monkeypatch):
    from app.k_architecture import ArchitectureContext
    state = {su.SCRIPT_ID:dict(root_pid=19, revision=3)}
    def reject():
        raise ValueError("Changed document")
    ex = SimpleNamespace(ruby_state=state, verify_active_model=reject)
    monkeypatch.setattr(su,"ProjectRubyExecutor",lambda *a,**kw:ex)
    ctx = su.SUHarnessTools(tmp_path,None).prepare(project_dir=tmp_path,mcp_enabled=True,model_path="a.skp",model_guid="m")
    with pytest.raises(ValueError, match="Changed document"):
        ctx.dispatch("sketchup_inspect_part", dict(path=["D"], door_set=True, expected_transom=True))
    def review(quality):
        return ArchitectureContext(tmp_path, "execute", [], [], state, typed_only=True).review(quality)
    assert review(ctx.quality_state)["geometry_status"] == "RECHECK"
    state[su.SCRIPT_ID]["revision"] += 1
    assert len(review({})["unresolved_measurements"]) == 2
