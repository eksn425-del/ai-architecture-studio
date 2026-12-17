import json
from types import SimpleNamespace

import pytest

from app import entry_door, su_harness_tools as su
from app.project_ruby import validate_project_ruby_source


def specs():
    return {"parts":[dict(name="Door",pieces=[dict(kind="add_overlight",target="piece_0",transom_mm=420)]),
                     dict(name="Wall",pieces=[dict(kind="raise_lintel",target="piece_2")])]}


def snapshots():
    common=dict(locked=False,read_only=True,definition_instances=1,revision=5)
    boxes=entry_door.members([1400,90,2200],2,45,0)
    members={k:{key:dict(min=a,max=[x+y for x,y in zip(a,b)],size=b)
                for key,(a,b) in group.items()} for k,group in boxes.items()}
    return [dict(common,path=["Door","piece_0"], persistent_id=7,
                 door_set=dict(origin_mm=[100,0,1000],width_axis=[0,1,0],depth_axis=[-1,0,0],members=members)),
            dict(common,path=["Wall","piece_2"],persistent_id=9,objects_total=0,
                 bounds_mm=dict(min=[-100,0,3200],max=[100,1400,4100]))]


def test_only_measured_geometry_and_no_parent_rebuild():
    args=specs()
    state=dict(revision=5,root_pid=1)
    data=su.door_edit.plan(args["parts"],snapshots(),state)
    assert data["delta"]==465 and data["after"]["Glass"][1]==[1310,8,420]
    assert data["after"]["Rail"][0][2]==data["before"]["Frame"]["Head"][0][2]
    source=su.compile_parts(args,inspection=snapshots(),state=state)
    assert validate_project_ruby_source(su.SCRIPT_ID,source)==source
    assert "transform_by_vectors" in source and all(k not in source for k in ("clear!","pushpull","erase!"))


@pytest.mark.parametrize("field,value",[
    ("locked",True),("revision",4),("definition_instances",2),("read_only",False),
    ("objects_total",1),("path",["Wall","piece_1"]),("bounds_mm",dict(min=[-100,0,3200],max=[100,1400,3700])),
    ("bounds_mm",dict(min=[-100,0,3200],max=[100,1300,4100])),
    ("bounds_mm",dict(min=[-100,0,3201],max=[100,1400,4400]))])
def test_refuses_unsafe_or_non_matching_header(field,value):
    rows=snapshots()
    rows[-1][field]=value
    with pytest.raises(ValueError):
        su.compile_parts(specs(),inspection=rows,state=dict(revision=5,root_pid=1))


@pytest.mark.parametrize("bad",["single","mixed","swapped","extra","repeat","nan","invalid","pending"])
def test_invalid_pair_stops_without_writer(bad):
    args=specs()
    parts=args["parts"]
    p=parts[0]["pieces"][0]
    if bad=="single":parts.pop()
    if bad=="mixed":parts[1]["pieces"][0]["kind"]="box"
    if bad=="swapped":parts.reverse()
    if bad=="extra":parts.append(parts[-1])
    if bad=="repeat":p["repeat"]=2
    if bad=="nan":p["transom_mm"]=float("nan")
    if bad=="invalid":p["target"]="other/secret"
    with pytest.raises(ValueError):
        su.compile_parts(args,inspection=snapshots(),state=dict(root_pid=1,revision=5,write_in_flight=bad=="pending"))


def test_scoped_two_target_edit_and_invalidation(tmp_path,monkeypatch):
    state={su.SCRIPT_ID:dict(root_pid=1,revision=5)}
    calls=[]
    def inspect(args):
        row=next(v for v in snapshots() if v["path"]==args["path"])
        return dict(success=True,contentItems=[dict(text=json.dumps(row))])
    proxy=SimpleNamespace(ruby_state=state,verify_active_model=lambda:None,inspect_owned=inspect,
                          run=lambda args:calls.append(args) or {"success":True})
    monkeypatch.setattr(su,"ProjectRubyExecutor",lambda *a,**kw:proxy)
    def prepare(parts):
        return su.SUHarnessTools(tmp_path,None).prepare(project_dir=tmp_path,model_path=tmp_path/"m.skp",
            model_guid="on-file",ruby_state=state,mcp_enabled=True,allowed_parts=parts)
    for parts in (None,{"Door"},{"Wall"}):
        with pytest.raises(ValueError):
            prepare(parts).dispatch("sketchup_apply_parts",specs())
    surf=prepare({"Door","Wall"})
    def apply():
        surf.dispatch("sketchup_apply_parts",specs())
    with pytest.raises(ValueError):apply()
    surf.dispatch("sketchup_inspect_part",dict(path=["Door","piece_0"],door_set=True))
    with pytest.raises(ValueError):apply()
    surf.dispatch("sketchup_inspect_part",dict(path=["Wall","piece_2"]))
    apply()
    assert calls[0]["allowed_mutation_paths"]==[["Door","piece_0","Frame"],["Wall","piece_2"]]
    with pytest.raises(ValueError):apply()
    with pytest.raises(ValueError):
        surf.dispatch("sketchup_apply_parts",{"parts":[dict(name="Wall",pieces=[
            dict(kind="box",origin=[0,0,0],size=[100,100,200])])]})
    assert len(calls)==1
