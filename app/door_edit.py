"""One coordinated correction to a measured glazed door and its solid header.

No free-form code or coordinates from the model. Preserve both leaves, sill
height and wall top. Only a matching, box-shaped header may be shortened.
"""
import json
import math
import re

from . import entry_door

KINDS = ("add_overlight", "raise_lintel")


def is_edit(part):
    return (isinstance(part, dict) and isinstance(part.get("pieces"), list)
            and any(isinstance(p, dict) and p.get("kind") in KINDS for p in part["pieces"]))


def validate(parts):
    if len(parts) != 2:
        raise ValueError("Add an overlight and raise its lintel together, never separately.")
    for index, (p, kind) in enumerate(zip(parts, KINDS)):
        if (not isinstance(p, dict) or set(p) != {"name", "pieces"}
                or not isinstance(p["name"], str) or not re.fullmatch("[A-Za-z][A-Za-z0-9_-]{0,63}", p["name"])
                or not isinstance(p["pieces"], list) or len(p["pieces"]) != 1):
            raise ValueError("Use two named direct parts, each containing only one correction.")
        piece = p["pieces"][0]
        if (not isinstance(piece, dict) or piece.get("kind") != kind
                or set(piece) != ({"kind", "target"} if index else {"kind", "target", "transom_mm"})
                or not isinstance(piece["target"], str) or not re.fullmatch("piece_[0-9]{1,3}", piece["target"])):
            raise ValueError("Use add_overlight then raise_lintel, each with the exact piece_N target.")
    clear = parts[0]["pieces"][0]["transom_mm"]
    if (type(clear) not in (int, float) or not entry_door.MIN_TRANSOM_MM <= clear <= 1500
            or parts[0]["name"] == parts[1]["name"]):
        raise ValueError("Use different parents and 80..1500 mm clear overlight height.")
    return parts


def paths(parts):
    return [[part["name"], part["pieces"][0]["target"]] for part in validate(parts)]


def vec(value):
    if (not isinstance(value, list) or len(value) != 3
            or any(type(v) not in (int, float) or not math.isfinite(v) or abs(v) > 1e7 for v in value)):
        raise ValueError("Incomplete measurements.")
    return value


def plan(parts, snapshots, state):
    targets = paths(parts)
    if (not state.get("root_pid") or not state.get("revision") or state.get("write_in_flight")
            or state.get("durability_status") == "unconfirmed" or not isinstance(snapshots, list)
            or len(snapshots) != 2):
        raise ValueError("Inspect the exact door and header in this confirmed model first.")
    for path, row in zip(targets, snapshots):
        if (not isinstance(row, dict) or row.get("path") != path or not row.get("read_only") is True
                or row.get("revision") != state["revision"] or row.get("locked") is not False
                or row.get("definition_instances") != 1 or type(row.get("persistent_id")) is not int
                or row["persistent_id"] <= 0):
            raise ValueError("Both pieces must be current, unlocked, unique and explicitly inspected.")
    door, wall = snapshots
    measured = entry_door.measure(door)
    if measured["status"] != "ALIGNED" or measured["transom_mm"] != 0 or wall.get("objects_total") != 0:
        raise ValueError("Use an intact door without an overlight and one simple wall header.")
    w, d, h = measured["outer_size_mm"]
    bar = h - measured["header_height_mm"]
    rise = parts[0]["pieces"][0]["transom_mm"]
    delta = rise + bar
    existing = entry_door.members([w, d, h], measured["leaves"], bar, 0)
    updated = entry_door.members([w, d, h+delta], measured["leaves"], bar, rise)
    origin, end = measured["outer_sill_endpoints_mm"]
    width_axis = vec(door["door_set"].get("width_axis"))
    depth_axis = vec(door["door_set"].get("depth_axis"))
    axis = max((0, 1), key=lambda i: abs(width_axis[i]))
    other = 1-axis
    bounds = wall.get("bounds_mm") or {}
    low, high = vec(bounds.get("min")), vec(bounds.get("max"))
    x0, x1 = sorted((origin[axis], end[axis]))
    y0, y1 = sorted((origin[other], origin[other] + depth_axis[other]*d))
    if (abs(abs(width_axis[axis])-1) > 1e-7 or abs(abs(depth_axis[other])-1) > 1e-7
            or abs(low[axis]-x0) > .05 or abs(high[axis]-x1) > .05
            or low[other] > y0+.05 or high[other] < y1-.05 or high[other]-low[other] > 1200
            or abs(low[2]-origin[2]-h) > .05 or high[2]-low[2]-delta < 150):
        raise ValueError("Header must span exactly the opening and cover its depth. Leave >=150 mm of model geometry. No structural rating.")
    return dict(paths=targets, ids=[v["persistent_id"] for v in snapshots],
                before=existing, after=updated["Frame"], delta=delta, low=low, high=high,
                origin=origin, width_axis=width_axis, depth_axis=depth_axis)


def compile_edit(parts, snapshots, state):
    from .project_ruby import ProjectRubyExecutor
    data = json.dumps(plan(parts, snapshots, state), allow_nan=False)
    return "spec = JSON.parse(" + ProjectRubyExecutor._ruby_string(data) + ")\n" + RUBY


RUBY = r"""
close3 = lambda { |a,b| a.zip(b).all? { |u,v| (u-v).abs < 0.02 } }
child = lambda do |group, label|
  found = group.entities.select { |x| x.respond_to?(:name) && x.name == label }
  x = found.first
  raise 'Missing, shared, hidden or locked target' unless found.length == 1 &&
    x.is_a?(Sketchup::Group) && !x.locked? && x.definition.instances.length == 1 && !x.hidden? && x.layer.visible?
  x
end
raise 'Root transform changed' unless root.transformation.identity?
door, lintel = spec['paths'].each_with_index.map do |path,i|
  parent = child.call(root,path[0])
  x = child.call(parent,path[1])
  raise 'Parent frame or target changed' unless parent.transformation.identity? && x.persistent_id == spec['ids'][i]
  x
end
tr = door.transformation
raise 'Door moved' unless close3.call(tr.origin.to_a.map(&:to_mm),spec['origin']) &&
  [tr.xaxis,tr.yaxis,tr.zaxis].zip([spec['width_axis'],spec['depth_axis'],[0,0,1]]).all? { |v,expected|
    v.to_a.zip(expected).all? { |a,b| (a-b).abs < 1e-7 }
  }
solid = lambda do |x, dims|
  b = x.bounds
  lo, sizes = dims
  hi = lo.zip(sizes).map { |u,v| u+v }
  faces = x.entities.grep(Sketchup::Face)
  raise 'Changed rectangular member' unless x.transformation.identity? && x.entities.length == 18 &&
    faces.length == 6 && x.manifold? && faces.all? { |f|
      !f.hidden? && f.layer.visible? && f.vertices.size == 4 && f.normal.to_a.map(&:abs).max > 0.99999999 } &&
    close3.call(b.min.to_a.map(&:to_mm),lo) && close3.call(b.max.to_a.map(&:to_mm),hi)
  vs = faces.flat_map(&:vertices).uniq
  raise 'Non-box member' unless vs.size == 8 && (0..7).all? { |i| vs.any? { |v| v.position.distance(b.corner(i)).to_mm < 0.02 } }
  vs
end
lo,hi = spec['low'],spec['high']
dim = lambda { |a,b| [a,b.zip(a).map { |u,v| u-v }] }
base = solid.call(lintel,dim.call(lo,hi))
raise 'Door membership changed' unless door.entities.length == spec['before'].size
spec['before'].each do |name,boxes|
  g = child.call(door,name)
  raise 'Unexpected assembly' unless g.transformation.identity? && g.entities.length == boxes.size
  boxes.each { |key,box| solid.call(child.call(g,key),box) }
end
frame = child.call(door,'Frame')
materials = [child.call(frame,'Head'),child.call(child.call(door,'Leaf1'),'Glass')].map do |source|
  mats = source.entities.grep(Sketchup::Face).flat_map { |f| [f.material,f.back_material] }.uniq
  raise 'Ambiguous material' unless mats.size == 1 && mats.first
  mats.first
end
delta = spec['delta']
lift = lambda do |x,vertices,z|
  selected = vertices.select { |v| (v.position.z.to_mm-z).abs < 0.02 }
  raise 'Unexpected plane' unless selected.length == 4
  x.entities.transform_by_vectors(selected, selected.map { Geom::Vector3d.new(0,0,delta.mm) })
end
lift.call(lintel,base,lo[2])
solid.call(lintel,dim.call([lo[0],lo[1],lo[2]+delta],hi))
['Left','Right','Head'].each do |key|
  x = child.call(frame,key)
  verts = solid.call(x,spec['before']['Frame'][key])
  if key == 'Head'
    x.entities.transform_by_vectors(verts, verts.map { Geom::Vector3d.new(0,0,delta.mm) })
  else
    lift.call(x,verts,x.bounds.max.z.to_mm)
  end
  solid.call(x,spec['after'][key])
end
['Rail','Glass'].each_with_index do |key,i|
  box = spec['after'][key]
  x,y,z = box[0].map(&:mm)
  w,d,h = box[1].map(&:mm)
  member = frame.entities.add_group
  member.name = key
  lower = [[x,y,z],[x+w,y,z],[x+w,y+d,z],[x,y+d,z]]
  upper = lower.map { |a,b,c| [a,b,c+h] }
  faces = member.entities
  raise 'Missing caps' unless faces.add_face(lower.reverse) && faces.add_face(upper)
  4.times do |k|
    j = (k+1)%4
    raise 'Missing side' unless faces.add_face(lower[k],lower[j],upper[j],upper[k])
  end
  faces.grep(Sketchup::Face).each { |f| f.material = materials[i]; f.back_material = materials[i] }
  solid.call(member,box)
end
raise 'New header seam is open' unless (door.bounds.max.z.to_mm-lintel.bounds.min.z.to_mm).abs < 0.05
"""
