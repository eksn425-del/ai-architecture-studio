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
