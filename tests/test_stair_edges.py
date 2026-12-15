import json
from types import SimpleNamespace

import pytest

from app import stair_edges, su_harness_tools as su
from app.architecture_review import measured_review
from app.project_ruby import validate_project_ruby_source


def spec(**kw):
    piece = dict(kind="stair_guard", origin=[0, 20, 160], treads=6, posts_per_tread=2, rise_mm=160,
                 going_mm=270, height_mm=990, cap_mm=40, post_mm=10)
    return {"parts": [{"name": "WestSide", "pieces": [{**piece, **kw}]}]}


def sample(turn=0):
    def rotate(x, y, z):
        for _ in range(turn):
            x, y = -y, x
        return [x + 617, y - 952, z + 500]

    flats = [[rotate(i * 270 + u, v, (i+1)*160) for u,v in ((0,0),(270,0),(270,1100),(0,1100))]
             for i in range(6)]
    flats.append([rotate(u,v,0) for u,v in ((0,0),(120,0),(120,1100),(0,1100))])
    members = []
    for y in (20,1080):
        item = su.validate_parts(spec(origin=[0,y,160]))[0]["pieces"][0]
        for name,(a,b) in item["stair_profiles"].items():
            points = [rotate(*pt) for pt in a+b]
            members.append([[min(k) for k in zip(*points)], [max(k) for k in zip(*points)],
                            points if name == "Cap" else []])
    return dict(flats=flats[::-1],members=members)


def test_closed_post_fits_real_sloping_cap_and_flat_foot():
    data = spec(rotation_deg=90)
    code = su.compile_parts(data)
    assert validate_project_ruby_source(su.SCRIPT_ID, code) == code
    assert "solid.manifold?" in code and "New guard needs its own unused part" in code
    assert "stair_profiles" not in su.piece_schema()["properties"]
    profiles = su.validate_parts(data)[0]["pieces"][0]["stair_profiles"]
    assert len(profiles)==13
    for n, pair in enumerate(list(profiles.values())[1:]):
        for a,b,c,d in pair:
            assert a[2] == d[2] == (n//2+1)*160
            for x, _, z in (b,c):
                assert z == pytest.approx(160+990-40+x*160/270)


@pytest.mark.parametrize("turn,axis", enumerate(("+X", "+Y", "-X", "-Y")))
def test_finds_a_missing_uphill_side_under_rotations(turn, axis):
    raw = sample(turn)
    check = stair_edges.measure(raw)
    assert check["status"] == "ALIGNED" and check["uphill"] == axis and check["treads"] == 6
    raw["members"] = raw["members"][:13]
    check = stair_edges.measure(raw)
    assert check["status"] == "MISALIGNED"
    assert check["edges"]["left"]["missing_feet"] == [1,2,3,4,5,6]
    assert check["edges"]["right"]["supported_treads"] == 6
    assert not check["edges"]["left"]["full_slope"]


def test_level_or_detached_members_cannot_clear_a_failure():
    raw = sample()
    for v in raw["members"][0][2]:
        v[2] = 1200
    assert stair_edges.measure(raw)["status"] == "MISALIGNED"
    raw = sample()
    for foot,head,_ in raw["members"][1:3]:
        foot[2] += 20
    for foot,head,_ in raw["members"][3:5]:
        head[2] -= 30
    check = stair_edges.measure(raw)
    assert check["status"] == "MISALIGNED"
    assert check["edges"]["right"]["missing_feet"] == [1]
    assert check["edges"]["right"]["missing_head_contact"] == [2]
    raw["flats"][0][0][1] += 1
    assert stair_edges.measure(raw)["status"] == "RECHECK"


@pytest.mark.parametrize("change",[dict(posts_per_tread=True), dict(treads=32), dict(rise_mm=-1),
    dict(origin=[99990,0,0]), dict(post_mm=50), dict(repeat=2), dict(height_mm=float("nan")),
    dict(stair_profiles={}),dict(cap_mm=6),dict(going_mm=100,posts_per_tread=4,post_mm=24)])
def test_rejects_bad_or_oversized_guards(change):
    with pytest.raises(ValueError):
        su.compile_parts(spec(**change))


def test_stair_review_keeps_miss_until_same_flight_checked_and_strips_raw_vertices(tmp_path, monkeypatch):
    row = dict(path=["Steps"],revision=5,stair_samples=sample())
    row["stair_samples"]["members"] = row["stair_samples"]["members"][:13]
    state = dict(root_pid=14, revision=5)
    ex = SimpleNamespace(verify_active_model=lambda:{},ruby_state={su.SCRIPT_ID:state},
                         inspect_owned=lambda a:dict(success=True,contentItems=[dict(text=json.dumps(row))]))
    monkeypatch.setattr(su,"ProjectRubyExecutor",lambda *a,**kw:ex)
    ctx = su.SUHarnessTools(tmp_path,None).prepare(project_dir=tmp_path, mcp_enabled=True, model_path="a.skp", model_guid="m")
    request = dict(path=row["path"],stair_rails=[["East"]])
    read = lambda **kw: ctx.dispatch("sketchup_inspect_part", {**request, **kw})
    out = json.loads(read()["contentItems"][0]["text"])
    assert out["native_quality"]["status"] == "MISALIGNED" and "stair_samples" not in out
    failed = measured_review(ctx.quality_state,state,{})
    assert failed["geometry_status"] == "FAIL" and not failed["window_checks"]
    state["revision"] += 1
    assert measured_review({},state,failed)["geometry_status"] == "RECHECK"
    for extra in ({},dict(offset=0),dict(stair_rails=[["Steps","Child"]]),dict(stair_rails=[[]]),
                  dict(stair_rails=[["East"],["East"]]),dict(door_set=True),dict(stair_rails=1)):
        with pytest.raises(ValueError):
            read(**extra)
    row.update(revision=6,stair_samples=sample())
    read(stair_rails=[["East"],["West"]])
    after = measured_review(ctx.quality_state,state,failed)
    assert after["geometry_status"] == "MEASURED_SUBSET" and len(after["stair_checks"])==1
    assert not after["unresolved_measurements"]


def folded(**kw):
    part = dict(kind="folded_flight", origin=[0,0,175], rise_mm=175, treads=24,
                going_mm=260, width_mm=1100, flight_thickness_mm=255, base_z_mm=0)
    return {"parts":[{"name":"IndependentFlight","pieces":[{**part,**kw}]}]}


def test_stepped_underside_keeps_original_tread_levels_and_opens_space():
    data = folded()
    code = su.compile_parts(data)
    assert validate_project_ruby_source(su.SCRIPT_ID, code) == code
    assert "Every tread corner" in code and "group.definition.instances.length == 1" in code
    piece = su.validate_parts(data)[0]["pieces"][0]
    assert set(piece["stair_profiles"]) == {"Flight"}
    a,b = piece["stair_profiles"]["Flight"]
    assert len(a) == len(b) == 96
    assert a[0] == [0,0,175] and a[47] == [6240,0,4200] and a[-1] == [0,0,0]
    assert all(a[i][2] > a[-(i+3)][2] for i in range(0,46,2))
    flats = [[a[i],a[i+1],b[i+1],b[i]] for i in range(0,96,2)]
    raw = {"flats":flats, "members":[], "topology_recheck":[1]}
    done = stair_edges.measure(raw)
    assert done["underside"] == {"kind":"stepped", "paired_treads":24,
                                "base_range_mm":[0,3945],"last_depth_mm":255}
    for face in flats[24:]:
        for p in face:
            p[2] = 0
    before = stair_edges.measure(raw)
    assert before["underside"]["kind"] == "level_base" and before["underside"]["last_depth_mm"] == 4200
    assert all(done[k] == before[k] for k in ("first_nosing_mm","going_mm","rise_mm","treads"))
    flats.pop()
    assert stair_edges.measure(raw)["underside"]["kind"] == "unresolved"


@pytest.mark.parametrize("change", [
    dict(treads=True), dict(going_mm=0), dict(flight_thickness_mm=175), dict(base_z_mm=1),
    dict(base_z_mm=-81), dict(origin=[99000,0,175]), dict(repeat=1), dict(stair_profiles=[]),
    dict(width_mm=float("inf")), dict(rise_mm=0)])
def test_bad_folded_flight_does_not_compile(change):
    with pytest.raises(ValueError):
        su.compile_parts(folded(**change))


def test_panel_pair_whole_slope_wall_setback_and_nonmanifold_are_diagnostic_only():
    raw = sample()
    raw["members"] = []
    def panel(y):
        return [1, 10, [[617,y,500],[2237,y,1460],[2237,y,2560],[617,y,1600]]]
    def wall(y):
        return [2, 11, [[100,y,500],[2600,y,500],[2600,y,3200],[100,y,3200]]]
    raw.update(profiles=[panel(148),panel(348),wall(-982),wall(-1132)],topology_recheck=[0,1])
    check = stair_edges.measure(raw)
    assert check["status"] == "RECHECK" and check["topology_recheck"] == [0,1]
    left, right = (check["edges"][side] for side in ("left","right"))
    assert left["profiles"][0]["kind"] == "sloping_panel" and left["profiles"][0]["thickness_mm"] == 200
    assert right["profiles"][0]["kind"] == "adjacent_wall" and right["profiles"][0]["side_gap_mm"] == 30
    assert "missing_feet" not in left and "missing_feet" not in right
    raw["profiles"][0][1] += 1
    assert stair_edges.measure(raw)["edges"]["left"]["evidence"] == "no_full_side_evidence"
    raw["profiles"][0][1] -= 1
    for _, _, pts in raw["profiles"][:2]:
        for pt in pts:
            pt[2] += 960 if pt[0] == 617 else -960
    assert stair_edges.measure(raw)["edges"]["left"]["evidence"] == "no_full_side_evidence"
    assert stair_edges.measure({**sample(),"topology_recheck":[0]})["status"] == "RECHECK"


def test_inspection_error_survives_a_good_landing_and_a_previous_success(tmp_path,monkeypatch):
    state = dict(root_pid=19, revision=13)
    row = dict(path=["Flight"],revision=13,stair_samples=sample())
    ex = SimpleNamespace(verify_active_model=lambda:{},ruby_state={su.SCRIPT_ID:state},
                         inspect_owned=lambda a:dict(success=True,contentItems=[dict(text=json.dumps(row))]))
    monkeypatch.setattr(su,"ProjectRubyExecutor",lambda *a,**kw:ex)
    ctx = su.SUHarnessTools(tmp_path,None).prepare(project_dir=tmp_path,mcp_enabled=True,model_path="m.skp",model_guid="g")
    ctx.quality_state["level_joints"] = [dict(**state, negative_path=["Landing"],status="FULL_WIDTH")]
    def read():
        return ctx.dispatch("sketchup_inspect_part",dict(path=["Flight"],stair_rails=[["Sides"]]))
    read()
    def unavailable(a):
        raise RuntimeError("no fresh measurement")
    ex.inspect_owned = unavailable
    with pytest.raises(RuntimeError):
        read()
    report = measured_review(ctx.quality_state,state,{})
    assert report["geometry_status"] == "RECHECK"
    assert report["unresolved_measurements"][0]["path"] == ["Flight"]
    assert report["level_joints"][0]["status"] == "FULL_WIDTH"
