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
