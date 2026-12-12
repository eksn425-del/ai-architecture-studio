"""Ledger fixtures only. No novice, model provider or SU acceptance is simulated as evidence."""
import hashlib
import pytest

from app.quality_cycle import VISUAL, RUBRIC, score, cohort
from app.architecture_review import fit_camera


def sha(value):
    return hashlib.sha256(value.encode()).hexdigest()


def run(tmp_path, i):
    refs = {}
    for role in ("reference","model_view","blind_review","client_trace","provider_receipt"):
        name = role+str(i%3 if role=="reference" else i)
        (tmp_path / name).write_text(name,encoding="utf8")
        refs[role] = dict(file=name,sha256=sha(name),role=role)
    return {"tester":str(i//2),"session_sha256":sha("client_trace"+str(i)),
            "route":"fixture","build_sha256":sha("candidate"),"source_sha256":sha("reference"+str(i%3)),
            "mode":"first_use","held_out":True,"assisted":False,"independent_review":True,
            "evidence":refs,"criteria":{key:dict(grade=4 if key in VISUAL else 1,
                note="unit fixture",proof=list(refs)) for key in RUBRIC}},tmp_path


def test_hold_self_review_and_untested_points(tmp_path):
    row,folder=run(tmp_path,0)
    row.update(mode="calibration",assisted=True,held_out=False,independent_review=False)
    row["criteria"]["actual_download"]["grade"]=None
    result=score(row,folder)
    assert result["demonstrated"]==95 and result["unseen"]==5
    assert result["verdict"]=="PARTIAL" and "needs_independent_review" in result["blockers"]
    row["criteria"]["keep"]["grade"]=0
    assert score(row,folder)["verdict"]=="FAIL"


def test_model_bar_cannot_be_bought_back_by_tool_success(tmp_path):
    row,folder=run(tmp_path,1)
    for k in VISUAL[:3]:
        row["criteria"][k]["grade"]=2
    result=score(row,folder)
    assert result["demonstrated"]==88 and result["categories"]["model"]["earned"]==48
    assert result["verdict"]=="FAIL"


@pytest.mark.parametrize("bad", ["changed","escape","missing","source","grade","bool"])
def test_reject_broken_proof_or_ratings(tmp_path,bad):
    row,folder=run(tmp_path,1)
    if bad=="changed":
        (tmp_path/"client_trace1").write_text("changed",encoding="utf8")
    if bad=="escape":
        row["evidence"]["reference"]["file"]="../reference1"
    if bad=="missing":
        del row["criteria"]["native_reopen"]
    if bad=="source":
        row["criteria"]["massing"]["proof"]=["model_view"]
    if bad=="grade":
        row["criteria"]["massing"]["grade"]=5
    if bad=="bool":
        row["criteria"]["keep"]["grade"]=True
    with pytest.raises(ValueError):
        score(row,folder)


def test_duplicate_trials_mixed_releases_or_cherry_picked_users_do_not_qualify(tmp_path):
    rows=[run(tmp_path,i) for i in range(10)]
    assert cohort(rows)["verdict"]=="READY_FOR_LOCAL_REVIEW"
    assert cohort(rows[:-1])["verdict"]=="HOLD"
    assert cohort(rows+[rows[-1]])["verdict"]=="HOLD"
    rows[2][0]["route"]="other"
    assert cohort(rows)["verdict"]=="HOLD"
    rows[2][0]["route"]="fixture"
    rows[2][0]["criteria"]["keep"]["grade"]=0
    assert cohort(rows)["verdict"]=="HOLD"


@pytest.mark.parametrize("view",["front","oblique","roof"])
def test_fit_all_corners_on_long_and_tall_cases(view):
    import itertools,math
    for size in [(1000,500,60000),(120000,950,1100),(3500,370,3000),(20000,35000,8800)]:
        low=[-18000,1200,300]
        high=[a+b for a,b in zip(low,size)]
        camera=fit_camera({"min":low,"max":high},view)
        eye,target,up=(camera[k] for k in ("eye_m","target_m","up_m"))
        d=math.dist(eye,target)
        back=[(a-b)/d for a,b in zip(eye,target)]
        right=[up[i-2]*back[i-1]-up[i-1]*back[i-2] for i in range(3)]
        for point in itertools.product(*zip(low,high)):
            vector=[x/1000-y for x,y in zip(point,eye)]
            dot=lambda a:sum(i*j for i,j in zip(vector,a))
            assert -dot(back)>0
            assert abs(dot(up))<=-dot(back)*.24 and abs(dot(right))<=-dot(back)*1.2*.24
