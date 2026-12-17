"""Regression for visible omissions, post-edit drift and omitted final tool calls."""
import json
from types import SimpleNamespace

import pytest

from app import architecture_acceptance as ac
from app.deepseek_studio import DeepSeekStudioRuntime, delivery_reply
from app.k_architecture import ArchitectureContext, validate_graph, specs


def proposal():
    return dict(summary="两层工坊，保留双扇门的固定上亮与分格", facts=[dict(text="双扇",basis="user",source="")],
                levels=[dict(name="floor",z_mm=0,role="ground")],
                relationships=["平台在门外"], parts=["Entry","Windows","Flight","Guard"],
                edit_parts=["Entry"], feature_checks=[
                    dict(kind="door",path=["Entry","piece_0"],source="user",leaves=2,transom=True),
                    dict(kind="window",path=["Windows","piece_1"],source="user",mullions=2,transoms=1),
                    dict(kind="stair",path=["Flight"],source="user",rails=[["Guard"]],treads=17)])


def record():
    rows = [dict(name=k,bounds_mm={"size":[10,10,5]}) for k in proposal()["parts"]]
    return dict(root_pid=19,revision=21,model_guid="doc1",durability_status="saved_unverified_reopen",
                last_verification=dict(verified=True,direct_part_readback=rows,direct_part_count=len(rows),
                                       direct_parts_complete=True),
                durable_checkpoint=dict(root_pid=19,revision=21,status="saved_unverified_reopen",sha256="a"*64))


def prepare(path):
    state = {"harness_building":record()}
    c = ArchitectureContext(path,"plan",[],[],state)
    c.save_graph(proposal())
    c.card.parent.mkdir(parents=True, exist_ok=True)
    c.card.write_text(ac.plan_text(proposal(), "按图修改入口门组。"),encoding="utf8")
    c.bind_plan()
    c = ArchitectureContext(path,"execute",[],[],state)
    assert c.execution_parts() == {"Entry"}
    return c


def observations():
    def row(path, **kw):
        return dict(root_pid=19,revision=21,path=path,status="ALIGNED",**kw)
    return dict(door_checks=[row(["Entry","piece_0"],leaves=2,transom_mm=0)],
                window_checks=[row(["Windows","piece_1"],mullions=[.3,.6],transoms=[.4])],
                stair_checks=[row(["Flight"],treads=17,rail_paths=[["Guard"]])])


@pytest.mark.parametrize("bad", [
    dict(path=["Entry",".."]), dict(path=["Alien"]), dict(leaves=True), dict(transom=1),
    dict(leaves=3), dict(source="source_7"), dict(mullions=2), dict(rails=[["Windows"]]),
    dict(kind="unsupported"),dict(kind="stair",treads=9),dict(path=[]),dict(path=None)])
def test_scope_and_typed_claims(bad):
    g=proposal()
    g["feature_checks"][0].update(bad)
    with pytest.raises(ValueError):
        validate_graph(g,set())


def test_schema_and_display_and_local_retention(tmp_path):
    import jsonschema
    g=proposal()
    spec=next(s for s in specs("plan") if s["name"]=="kstudio_save_design_graph")
    jsonschema.validate(g,spec["inputSchema"])
    text=ac.plan_text(g,"方案说明")
    assert "有上亮" in text and "踏步数17" in text and ac.plan_text(g,text)==text
    c=prepare(tmp_path)
    plan=ArchitectureContext(tmp_path,"plan",[],[],c.state)
    plan.save_graph({k:v for k,v in g.items() if k!="feature_checks"})
    assert json.loads(plan.graph_path.read_text("utf8"))==g
    g["feature_checks"][1]["mullions"]=1
    with pytest.raises(ValueError,match="保留"):
        plan.save_graph(g)
    g=proposal()
    g["feature_checks"][0]["transom"]=False
    plan.save_graph(g)
    with pytest.raises(ValueError):
        c.execution_parts()


def test_skipping_final_review_cannot_hide_missing_work(tmp_path,monkeypatch):
    monkeypatch.delenv("KSTUDIO_DSH_CAPABILITIES",raising=False)
    ctx=prepare(tmp_path)
    (tmp_path/"state").mkdir()
    (tmp_path/"state/project_context.json").write_text('{"conversation":[]}')
    runtime=DeepSeekStudioRuntime(tmp_path,connection={"mode":"codex-responses","model":"deepseek-v4.1-flash",
        "api_base":"https://example.invalid/v1","api_key":"offline-only"},mcp=None)
    q=observations()
    door=q.pop("door_checks")
    calls=[]
    def dispatch(name,args):
        calls.append((name,args))
        q["door_checks"]=door
    monkeypatch.setattr(runtime.tool_surface,"prepare",lambda **kw:
        SimpleNamespace(dynamic_tools=[],quality_state=q,dispatch=dispatch))
    monkeypatch.setattr(runtime,"_official_turn",lambda **kw: SimpleNamespace(reply="已全部完成。"))
    result=runtime.respond(project_dir=tmp_path,thread_id="test",prompt="请建模",mcp_enabled=True,
                           agent_action="execute",ruby_state=ctx.state)
    assert calls==[("sketchup_inspect_part",{"path":["Entry","piece_0"],"door_set":True})]
    assert result.reply.startswith("本轮尚未通过") and "实测无上亮" in result.reply
    assert ctx.memory()["last_design_review"]["status"]=="FAIL"
    ctx.state["harness_building"]["revision"]+=1
    assert "last_design_review" not in ctx.memory()


def test_absence_vs_truncated_and_ambiguous_inventory(tmp_path):
    ctx=prepare(tmp_path)
    inv=ctx.state["harness_building"]["last_verification"]
    inv["direct_part_readback"].pop()
    inv["direct_part_count"]=3
    r=ctx.review({})["design_review"]
    assert r["missing_parts"]==["Guard"] and r["status"]=="FAIL"
    inv["direct_parts_complete"]=False
    r=ctx.review({})["design_review"]
    assert not r["missing_parts"] and r["unverified_parts"]==["Guard"] and r["status"]=="RECHECK"
    inv["direct_part_readback"].append(inv["direct_part_readback"][0])
    assert ctx.review({})["design_review"]["ambiguous_parts"]==["Entry"]


def test_current_evidence_only_and_missing_views(tmp_path):
    ctx=prepare(tmp_path)
    q=observations()
    q["door_checks"][0]["transom_mm"]=520
    q["stair_checks"][0]["rail_paths"]=[["Other"]]
    q["window_checks"][0]["revision"]=20
    q["writes"]=[{"revision":21}]
    calls=[]
    reviewed=ctx.review(q,dispatch=lambda n,a:calls.append((n,a)))
    assert [r["status"] for r in reviewed["design_review"]["checks"]]==["ALIGNED","RECHECK","RECHECK"]
    assert [n for n,a in calls]==["sketchup_inspect_part"]*2+["sketchup_view"]*3
    assert not reviewed["evidence_current"]
    assert [a["view"] for n,a in calls[-3:]]==["front","oblique","roof"]
    q=observations()
    q["door_checks"][0]["transom_mm"]=520
    q["window_checks"][0]["mullions"]=[.3]
    q["stair_checks"][0]["treads"]=16
    result=ctx.review(q)
    assert result["design_review"]["status"]=="FAIL"
    text=delivery_reply("生成完成",result)
    assert "实测竖梃数1" in text and "实测踏步数16" in text


@pytest.mark.parametrize("blocked",["pending","unknown","changed","inflight","stale"])
def test_no_final_actions_on_uncertain_identity(tmp_path,blocked):
    ctx=prepare(tmp_path)
    state=ctx.state["harness_building"]
    if blocked=="pending":
        path=tmp_path/"runtime/native-recovery/pending.json"
        path.parent.mkdir()
        path.write_text("{}")
    if blocked=="unknown":state["durability_status"]="unconfirmed"
    if blocked=="inflight":state["write_in_flight"]=True
    if blocked=="stale":state["revision"]=22
    if blocked=="changed":ctx.graph_path.write_text("{}")
    report=ctx.review({"writes":[{"revision":21}]},dispatch=lambda *_:pytest.fail("unexpected MCP"))
    assert report["design_review"]["status"]=="RECHECK"


def test_transport_failure_stops_new_automatic_requests(tmp_path):
    ctx=prepare(tmp_path)
    calls=[]
    def broken(n,args):
        calls.append(n)
        raise RuntimeError("sensitive string")
    review=ctx.review({"writes":[{"revision":21}]},dispatch=broken)
    assert calls==["sketchup_inspect_part"]
    assert "sensitive" not in json.dumps(review)
    assert review["design_review"]["status"]=="RECHECK"
