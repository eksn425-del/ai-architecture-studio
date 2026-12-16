from copy import deepcopy
import pytest

from app import su_harness_tools as su
from app.window_joint import Bay, compare, paths, measure
from app.architecture_review import measured_review


def bay(**changes):
    return dict({'kind':'window_bay', 'origin':[200,100,300], 'size':[3200,250,3300],
                 'opening':[500,800,2200,1650], 'frame_width_mm':60, 'frame_depth_mm':95,
                 'glass_thickness_mm':12, 'recess_mm':75, 'color':[179,126,98]}, **changes)


def corner(**changes):
    wing = bay(origin=[9800,100,300], rotation_deg=90, repeat=2, step=[0,3200,0])
    wing.update(changes)
    return {'parts':[{'name':'FrontWall','pieces':[bay(repeat=3,step=[3200,0,0],recess_mm=90)]},
                     {'name':'WingWall','pieces':[wing]}]}


def test_new_root_rejects_corner_before_writer_and_expands_explicit_stock_setback():
    with pytest.raises(ValueError, match='Overlapping window walls'):
        su.compile_parts(corner(),state={})
    data=corner(return_start_mm=250)
    initial=deepcopy(data)
    parts=su.validate_parts(data)
    assert data==initial
    p,strip=parts[1]['pieces']
    assert p['origin']==[9800,350,300] and p['size']==[2950,250,3300]
    assert p['opening']==[250,800,2200,1650] and p['step']==[0,3200,0]
    assert strip['origin']==[9800,3300,300] and strip['size']==[250,250,3300]
    assert strip['rotation_deg']==90 and strip['repeat']==1
    assert 'return_start_mm' not in su.compile_parts(data,state={})
    with pytest.raises(ValueError, match='Overlapping'):
        su.compile_parts(corner(return_start_mm=249),state={})
    with pytest.raises(ValueError, match='obscures'):
        su.compile_parts(corner(origin=[9000,100,300],return_start_mm=250),state={})
    # Existing parent transforms are measured natively rather than guessed.
    su.compile_parts(corner(),state={'root_pid':19})


@pytest.mark.parametrize('changes',[dict(return_start_mm=v) for v in (None,True,-1,0,500,999)] + [
    dict(return_start_mm=200, step=[0,3300,0]),dict(return_start_mm=100,rotation_deg=45)])
def test_reject_uncertain_trims(changes):
    with pytest.raises(ValueError):
        su.compile_parts(corner(**changes),state={})


def test_geometry_contact_opening_and_false_positive_envelope():
    through=Bay((6600,100,300),0,(3200,250,3300),(500,800,2200,1650))
    def check(x=9800,y=100,width=3200,offset=500):
        return compare(through,Bay((x,y,300),1,(width,250,3300),(offset,800,2200,1650)))
    assert check()['wall_overlap_mm3']==206250000
    assert check()['proposed_return_only']['trim_mm']==250
    assert check(x=9000)['relation']=='through_opening_blocked'
    assert check(x=9000,y=350)['relation']=='through_opening_blocked'
    assert check(offset=250)['relation']=='return_opening_at_risk'
    assert check(y=351)['gap_mm']==1
    assert check(y=350)['contact_mm2']==825000
    assert check(x=9950,y=350)['status']=='MISALIGNED'
    assert check(x=9801)['status']=='MISALIGNED'
    # The return passes through the through-wall opening, with no wall material inside.
    conflict=compare(through,Bay((9000,100,1200),1,(3200,250,800),(500,100,2200,500)))
    assert conflict['wall_overlap_mm3']==0 and conflict['relation']=='through_opening_blocked'
    end=compare(through,Bay((9550,3500,300),3,(3400,250,3300),(500,800,2200,1650)))
    assert end['proposed_return_only']['trim_end']=='end'
    assert end['proposed_return_only']['shift_local_x_mm']==0


def test_pair_required_and_failed_check_survives_successful_single_bay():
    with pytest.raises(ValueError): paths(['one'],['one'])
    assert measure([], [['a'],['b']])['status']=='RECHECK'
    state=dict(root_pid=19,revision=4)
    issue=dict(state,kind='window_joint',paths=[['a'],['b']],status='MISALIGNED')
    review=lambda old,*rows: measured_review({'window_checks':list(rows)},state,old)
    first=review({},issue)
    assert first['geometry_status']=='FAIL'
    other=review(first,dict(state,status='ALIGNED',path=['b']),dict(issue,paths=[['a'],['c']],status='ALIGNED'))
    assert other['geometry_status']=='FAIL'
    assert review(other,dict(issue,status='ALIGNED'))['geometry_status']=='MEASURED_SUBSET'
