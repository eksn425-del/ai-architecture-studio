"""Bounded checks for two stock rectangular window walls, in millimetres.

The first wall runs through. The second returns to its face. Only horizontal
cardinal axes and upright Z are supported. An arbitrary rotated bounding box
is not evidence of solid contact. No geometry is changed here.
"""
from dataclasses import dataclass
import math

from .window_edit import measure_bay


AXES = (((1,0,0),(0,1,0)), ((0,1,0),(-1,0,0)),
        ((-1,0,0),(0,-1,0)), ((0,-1,0),(1,0,0)))
EPS = 1e-6


def paths(first, second):
    for p in (first, second):
        if not isinstance(p, list) or not 1 <= len(p) <= 8 or not all(
                isinstance(n, str) and 1 <= len(n) <= 200 for n in p):
            raise ValueError("Select two exact window paths.")
    if first == second:
        raise ValueError("Select two distinct window paths.")
    return [first, second]


def _extent(a, b):
    return tuple(min(hi, top) - max(lo, bottom) for (lo,hi),(bottom,top) in zip(a,b))


def _volume(a, b):
    return math.prod(max(0., x) for x in _extent(a, b))


@dataclass(frozen=True)
class Bay:
    origin: tuple
    turn: int
    size: tuple
    opening: tuple

    def box(self, x0, x1, z0, z1):
        u, v = AXES[self.turn]
        def point(x, y, z):
            return tuple(self.origin[i]+x*u[i]+y*v[i] for i in range(2)) + (self.origin[2]+z,)
        return tuple((min(a,b), max(a,b)) for a,b in zip(point(x0,0,z0),point(x1,self.size[1],z1)))

    @property
    def outside(self):
        return self.box(0,self.size[0],0,self.size[2])

    @property
    def solids(self):
        w, _, h = self.size
        left, bottom, width, height = self.opening
        right = left+width
        return (self.box(0,left,0,h), self.box(right,w,0,h),
                self.box(left,right,0,bottom), self.box(left,right,bottom+height,h))

    @classmethod
    def measured(cls, row):
        if row.get('stock_wall') is not True or measure_bay(row)['status'] != 'ALIGNED':
            raise ValueError("Need verified stock wall, opening, frame and glass.")
        bay = row['window_bay']
        origin = bay['origin_world_mm']
        if len(origin)!=3 or any(type(n) not in (int,float) or not math.isfinite(n) for n in origin):
            raise ValueError("Missing measured world origin.")
        axes = bay['axes_in_world']
        if len(axes)!=3 or axes[2] != [0,0,1]:
            raise ValueError("Unsupported vertical axis.")
        turn = AXES.index((tuple(axes[0]), tuple(axes[1])))
        wall = bay['parts']['Wall']['bounds_mm']
        frame = bay['parts']['Frame']['bounds_mm']
        lo = wall['min']
        x, _, z = frame['min']
        return cls(tuple(origin[i]+sum(lo[j]*axes[j][i] for j in range(3)) for i in range(3)),
                   turn, tuple(b-a for a,b in zip(lo,wall['max'])),
                   (x-lo[0],z-lo[2],frame['max'][0]-x,frame['max'][2]-z))


def compare(through, wing):
    """Measure a full-height butt joint. The opening is an exclusion zone."""
    if through.turn % 2 == wing.turn % 2:
        return dict(status='RECHECK', reason='perpendicular_return_required')
    spans = _extent(through.outside,wing.outside)
    along, across = wing.turn % 2, through.turn % 2
    if min(spans) < -EPS:
        return dict(status='MISALIGNED', relation='gap', gap_mm=round(math.hypot(*(min(0,x) for x in spans)),3))
    collision = sum(_volume(a,b) for a in through.solids for b in wing.solids)
    result = dict(status='MISALIGNED', wall_overlap_mm3=round(collision,3))
    full = (abs(spans[across]-wing.size[1]) < EPS and abs(spans[2]-wing.size[2]) < EPS)
    direction = AXES[wing.turn][0][along]
    start, end = sorted(((x-wing.origin[along])*direction for x in through.outside[along]))
    at_start, at_end = start <= EPS, end >= wing.size[0]-EPS
    if not full or at_start == at_end:
        return dict(result, relation='overlap' if collision>EPS else 'partial_or_wrong_face')
    # Reject a wing terminating in the through wall's window, even at exact
    # envelope contact where every box intersection has zero volume.
    x,z,w,h = through.opening
    hole = _extent(through.box(x,x+w,z,z+h),wing.outside)
    if hole[across]>EPS and hole[2]>EPS:
        return dict(result,relation='through_opening_blocked')
    cut = max(0.,spans[along])
    if cut <= EPS:
        return dict(status='ALIGNED',relation='butt_contact',wall_overlap_mm3=0,
                    contact_mm2=round(spans[across]*spans[2],3))
    offset, _, width, _ = wing.opening
    if min(offset-(cut if at_start else 0),
           wing.size[0]-offset-width-(0 if at_start else cut)) < 1:
        return dict(result, relation='return_opening_at_risk')
    return dict(result, relation='overlap', proposed_return_only={
        'trim_end':'start' if at_start else 'end', 'trim_mm':round(cut,3),
        'shift_local_x_mm':round(cut,3) if at_start else 0,
        'new_width_mm':round(wing.size[0]-cut,3),
        'new_opening_offset_mm':round(offset-cut if at_start else offset,3)})


def measure(rows, expected):
    try:
        if [r['path'] for r in rows]!=expected or rows[0]['persistent_id']==rows[1]['persistent_id']:
            raise ValueError("Unexpected path or instance.")
        result = compare(*(Bay.measured(row) for row in rows))
        if 'proposed_return_only' in result:
            result['shared_return'] = rows[1]['window_bay']['definition_instances'] > 1
        return result
    except (TypeError, AttributeError, KeyError, IndexError, ArithmeticError, ValueError):
        return dict(status='RECHECK',reason='unverified_stock_bays_or_axes')


def plan_return(piece, repeat, step, rotation):
    """Expand an explicitly requested setback on a *new* straight run.

    Shorten the common bay at its local start, keeping the opening in world
    position. Only interior joints need a separate solid jamb strip. Never
    alter pitch or substitute an unlinked first instance.
    """
    cut = piece.pop('return_start_mm')
    if (type(cut) not in (int,float) or not 1 <= cut <= 100000 or rotation%90
            or piece['opening'][0]-cut < 1):
        raise ValueError("Use a cardinal return and a positive setback leaving a solid jamb at least 1 mm wide.")
    u = AXES[int(rotation//90)%4][0]
    width, depth, height = piece['size']
    if repeat>1 and any(abs(step[i]-width*u[i])>EPS for i in range(3)):
        raise ValueError("A setback run needs one full uncut bay pitch along positive local X.")
    origin = piece['origin']
    piece['origin'] = [o+cut*d for o,d in zip(origin,u)]
    piece['size'] = [width-cut,depth,height]
    piece['opening'] = [piece['opening'][0]-cut,*piece['opening'][1:]]
    if repeat>1:
        return dict(kind='box',origin=[o+d for o,d in zip(origin,step)],size=[cut,depth,height],
                    color=piece.get('color',[190,180,160]),rotation_deg=rotation,repeat=repeat-1,step=step)


def preflight(parts, *, new_root):
    """Prevent intersecting wall envelopes before the first native operation.

    Existing parents may have independent transforms. Only compare proposals
    within the same frame. Inspect the actual corner after staged additions.
    """
    frames = {}
    for part in parts:
        frame = frames.setdefault(None if new_root else part['name'], [])
        for i,p in enumerate(part['pieces']):
            if p['kind']!='window_bay' or p.get('rotation_deg',0)%90:
                continue
            for k in range(p.get('repeat',1)):
                origin = tuple(a+k*d for a,d in zip(p['origin'],p.get('step',(0,0,0))))
                bay = Bay(origin,int(p.get('rotation_deg',0)//90)%4,tuple(p['size']),tuple(p['opening']))
                frame.append((bay.outside, part['name'], i, k, bay))
    for frame in frames.values():
        frame.sort(key=lambda entry: entry[0][0][0])
        active = []
        for bounds,name,i,k,bay in frame:
            active = [item for item in active if item[0][0][1] >= bounds[0][0]-EPS]
            for other,owner,j,n,peer in active:
                dims = _extent(bounds,other)
                if min(dims)<-EPS or dims[2]<=EPS:
                    continue
                if min(dims)<=EPS:
                    # A wall can end inside a window even with zero solid overlap.
                    if bay.turn%2 != peer.turn%2 and max(dims[:2])>EPS:
                        for a,b in ((bay,peer),(peer,bay)):
                            if compare(a,b).get('relation')=='through_opening_blocked':
                                raise ValueError(f"Window return obscures the opening at {owner} and {name}.")
                    continue
                result = compare(peer,bay)
                raise ValueError(f"Overlapping window walls {owner}[{j}] occurrence {n} and {name}[{i}] occurrence {k}. "
                                 f"Bring the return to the near face. Keep openings fixed. Diagnostic: {result}")
            active.append((bounds,name,i,k,bay))
