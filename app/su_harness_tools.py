"""Small typed SU surface shared by official Harnesses; no model-authored code.

The host compiles validated geometry data and uses the existing ProjectRuby
transaction, atomic document/root checks, path KEEP guard and disk checkpoint.
This module does not implement an agent loop or contain a building recipe.
"""
from __future__ import annotations

import base64
import copy
import hashlib
import json
import math
import re
import uuid
from pathlib import Path

from .agent_tools import AgentToolContext
from . import door_edit, entry_door, stair_edges, window_joint
from .level_joint import SPEC as LEVEL_JOINT_SPEC, TOOL as LEVEL_JOINT_TOOL
from .project_ruby import ProjectRubyExecutor
from .window_edit import check_resize, plan_window_edit, measure_bay
from .architecture_review import check_frame, fit_camera

NAMES = frozenset({"sketchup_model_state", "sketchup_apply_parts", "sketchup_inspect_part", "sketchup_view", "sketchup_save_plan", LEVEL_JOINT_TOOL})
SCRIPT_ID = "harness_building"
STAGES = ("structure", "enclosure", "sample", "repetition", "circulation", "finish", "correction")


def number(value, label, limit=100000):
    if type(value) not in (int, float) or not -limit <= value <= limit:
        raise ValueError(f"{label} must be a finite millimetre number within +/-{limit}.")
    return value


def vector(value, label):
    if not isinstance(value, list) or len(value) != 3:
        raise ValueError(f"{label} requires three coordinates.")
    return [number(x, label) for x in value]


def validate_color(color, label):
    if not isinstance(color, list) or len(color) != 3 or any(type(c) is not int or not 0 <= c <= 255 for c in color):
        raise ValueError(f"{label} is RGB 0..255.")


def require_coplanar(points):
    origin = points[0]
    previous = [v-o for v,o in zip(points[1], origin)]
    for point in points[2:]:
        current = [v-o for v,o in zip(point, origin)]
        x, y, z = previous
        u, v, w = current
        normal = (y*w-z*v, z*u-x*w, x*v-y*u)
        length = math.hypot(*normal)
        if length > 1e-6:
            if any(abs(sum((p-o)*n for p,o,n in zip(vertex,origin,normal))) > 0.001*length
                   for vertex in points):
                raise ValueError('Polygon points must be coplanar to within 0.001 mm.')
            return
        previous = current
    raise ValueError('Polygon points are degenerate.')


def _pane_intervals(piece, field, span, bar):
    """Intervals between bars, in clear-opening coordinates. Centers are ratios."""
    ratios = piece.get(field, [])
    if not isinstance(ratios, list) or len(ratios) > 5:
        raise ValueError(f"{field} must be an array of up to five ordered center ratios.")
    start, spans = 0, []
    for value in ratios:
        center = number(value, field, 1) * span
        if center - bar / 2 - start < 1:
            raise ValueError(f"{field} must increase and leave at least 1 mm of glass between bars.")
        spans.append([start, center - bar / 2])
        start = center + bar / 2
    if span - start < 1:
        raise ValueError(f"{field} must leave at least 1 mm of glass at the far edge.")
    return spans + [[start, span]]


def validate_window_bay(piece, repeat, step, rotation):
    width, thickness, height = vector(piece["size"], "size")
    vector(piece["origin"], "origin")
    opening = piece["opening"]
    if not isinstance(opening, list) or len(opening) != 4:
        raise ValueError("Opening needs [offset, sill, width, height] in mm.")
    offset, sill, opening_width, opening_height = [number(value, "opening") for value in opening]
    frame = number(piece["frame_width_mm"], "frame_width_mm")
    depth = number(piece["frame_depth_mm"], "frame_depth_mm")
    glass = number(piece.get("glass_thickness_mm", 6), "glass_thickness_mm")
    recess = number(piece["recess_mm"], "recess_mm")
    if min(offset, sill, width - offset - opening_width, height - sill - opening_height) < 1:
        raise ValueError("Window opening must be enclosed by at least 1 mm of wall on all four sides.")
    if frame < 1 or min(opening_width, opening_height) - 2 * frame < 1:
        raise ValueError("Frame must be at least 1 mm wide and leave a clear pane in both directions.")
    if not 1 <= glass <= depth or recess < 0 or recess + depth > thickness:
        raise ValueError("Frame must fit inside wall thickness after the recess, with glass at least 1 mm thick fitting inside the frame.")
    for key in ("frame_color", "glass_color"):
        if key in piece:
            validate_color(piece[key], key)
    if not 0 <= number(piece.get("glass_alpha", 0.45), "glass_alpha", 1) <= 1:
        raise ValueError("glass_alpha must be between 0 and 1.")
    if "mullions" in piece or "transoms" in piece:
        xs = _pane_intervals(piece, "mullions", opening_width - 2 * frame, frame)
        zs = _pane_intervals(piece, "transoms", opening_height - 2 * frame, frame)
        if len(xs) * len(zs) > 16:
            raise ValueError("Use up to 16 clear panes per bay.")
        piece["pane_rectangles"] = [
            [offset + frame + x, sill + frame + z, x2 - x, z2 - z]
            for x, x2 in xs for z, z2 in zs
        ]
    if repeat > 1:
        angle = math.radians(rotation)
        dx, dy, dz = step
        along = dx * math.cos(angle) + dy * math.sin(angle)
        across = -dx * math.sin(angle) + dy * math.cos(angle)
        dimensions = (width, thickness, height)
        if all(abs(delta) + 1e-6 < size for delta, size in zip((along, across, dz), dimensions)):
            raise ValueError("Repeated bays overlap; step is in part axes after rotation and needs at least one full bay dimension.")


def stair_flight_profiles(piece):
    """Return paired prism rings in part axes for one straight flight and landing."""
    x, y, start_z = vector(piece["origin"], "origin")
    top_z = number(piece["top_z_mm"], "top_z_mm")
    width = number(piece["width_mm"], "width_mm")
    going = number(piece["going_mm"], "going_mm")
    waist = number(piece["flight_thickness_mm"], "flight_thickness_mm")
    landing_depth = number(piece["landing_depth_mm"], "landing_depth_mm")
    landing_thickness = number(piece["landing_thickness_mm"], "landing_thickness_mm")
    risers = piece["risers"]
    if type(risers) is not int or not 2 <= risers <= 32:
        raise ValueError("A straight flight requires 2..32 integer risers.")
    rise = (top_z - start_z) / risers
    if min(rise, width, going, waist, landing_depth) < 1:
        raise ValueError("Rise, width, going, flight thickness and landing depth must each be at least 1 mm.")
    if landing_thickness - rise < 1:
        raise ValueError("Landing thickness must exceed the rise by at least 1 mm for this flight's full-width bearing face.")

    end_x = x + (risers - 1) * going
    end_y = y + width
    profile = [[x, y, start_z - waist]]
    for tread in range(1, risers):
        z = start_z + tread * rise
        profile.extend([[x + (tread - 1) * going, y, z], [x + tread * going, y, z]])
    profile.append([end_x, y, profile[-1][2] - waist])
    flight = [profile, [[px, end_y, pz] for px, _, pz in profile]]

    landing_xy = [[end_x, y], [end_x + landing_depth, y], [end_x + landing_depth, end_y], [end_x, end_y]]
    landing = [[[px, py, z] for px, py in landing_xy] for z in (top_z - landing_thickness, top_z)]
    for rings in (flight, landing):
        for ring in rings:
            for vertex in ring:
                vector(vertex, "stair vertex")
    return {"Flight": flight, "UpperLanding": landing}


def profile_vertices(piece):
    """Sample a closed planar cubic Bezier perimeter; no code or topology escapes."""
    segments=piece['segments']; samples=piece.get('samples',8)
    if not isinstance(segments,list) or not 2<=len(segments)<=32 or type(samples) is not int or not 4<=samples<=16 or len(segments)*samples>256:
        raise ValueError('Profile requires 2..32 cubic segments, 4..16 samples each, at most 256 vertices.')
    for segment in segments:
        if not isinstance(segment,list) or len(segment)!=4:raise ValueError('Each cubic segment needs four XYZ control points.')
        for point in segment:vector(point,'control point')
    for i,segment in enumerate(segments):
        if any(abs(a-b)>0.001 for a,b in zip(segment[-1],segments[(i+1)%len(segments)][0])):
            raise ValueError('Profile segments must join and close.')
    controls=[p for segment in segments for p in segment]
    origin=controls[0]; normal=None
    for i in range(1,len(controls)-1):
        a=[controls[i][k]-origin[k] for k in range(3)]; b=[controls[i+1][k]-origin[k] for k in range(3)]
        n=[a[1]*b[2]-a[2]*b[1],a[2]*b[0]-a[0]*b[2],a[0]*b[1]-a[1]*b[0]]
        length=math.sqrt(sum(x*x for x in n))
        if length>0.000001:normal=[x/length for x in n];break
    if normal is None or any(abs(sum((p[k]-origin[k])*normal[k] for k in range(3)))>0.001 for p in controls):
        raise ValueError('Profile controls must form a nondegenerate plane.')
    points=[]
    for segment in segments:
        for i in range(samples):
            t=i/samples; weights=((1-t)**3,3*(1-t)**2*t,3*(1-t)*t*t,t**3)
            points.append([sum(weights[j]*segment[j][k] for j in range(4)) for k in range(3)])
    return points


PIECE_FIELDS = {
    "folded_flight": {"origin", "treads", "rise_mm", "going_mm", "width_mm", "flight_thickness_mm", "base_z_mm"},
    "stair_guard": {"origin", "treads", "going_mm", "rise_mm", "height_mm", "cap_mm", "post_mm", "posts_per_tread"},
    "glazed_door": {"origin", "size", "leaves", "frame_width_mm"},
    "panel_run": {"origin", "size", "axis", "count", "gap_mm"},
    "box": {"origin", "size"}, "polygon": {"vertices", "extrude"},
    "cylinder": {"origin", "radius", "height"}, "profile": {"segments", "extrude"},
    "window_bay": {"origin", "size", "opening", "frame_width_mm", "frame_depth_mm", "recess_mm"},
    "stair_flight": {"origin", "top_z_mm", "width_mm", "risers", "going_mm", "flight_thickness_mm",
                     "landing_depth_mm", "landing_thickness_mm"},
    "resize_window": {"target", "width_mm", "anchor"},
    "add_overlight": {"target", "transom_mm"},
    "raise_lintel": {"target"},
}


def piece_schema():
    # Keep a single object for providers that reject unions in function parameters.
    point = {"type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 3}
    rgb = {**point, "items": {"type": "integer", "minimum": 0, "maximum": 255}}
    ratios = {"type": "array", "items": {"type": "number", "exclusiveMinimum": 0, "exclusiveMaximum": 1},
              "maxItems": 5}
    fields = {key: {"type": "number"} for key in sorted(set.union(*PIECE_FIELDS.values()))}
    fields.update(kind={"type": "string", "enum": list(PIECE_FIELDS)}, origin=point, size=point, step=point,
                  axis={"type":"string", "enum":["x","y","z"]},
                  count={"type":"integer", "minimum":2, "maximum":100},
                  opening={**point, "minItems": 4, "maxItems": 4},
                  mullions=ratios, transoms=ratios, return_start_mm={"type":"number","minimum":1},
                  leaves={"type":"integer", "enum":[1, 2]}, transom_mm={"type":"number", "minimum":0},
                  vertices={"type": "array", "items": point, "minItems": 3, "maxItems": 48},
                  segments={"type": "array", "minItems": 2, "maxItems": 32,
                            "items": {"type": "array", "items": point, "minItems": 4, "maxItems": 4}},
                  samples={"type": "integer", "minimum": 4, "maximum": 16},
                  repeat={"type": "integer", "minimum": 1, "maximum": 100},
                  risers={"type": "integer", "minimum": 2, "maximum": 32},
                  treads={"type": "integer", "minimum": 2, "maximum": 31},
                  posts_per_tread={"type": "integer", "minimum": 1, "maximum": 4},
                  alpha={"type": "number"}, glass_alpha={"type": "number"}, glass_thickness_mm={"type": "number"},
                  color=rgb, frame_color=rgb, glass_color=rgb, rotation_deg={"type": "number"},
                  smooth={"type": "boolean"}, target={"type": "string"},
                  linked_targets={"type": "array", "minItems": 1, "maxItems": 47, "items": {"type": "string"}},
                  anchor={"type": "string", "enum": ["left", "center", "right"]})
    return {"type": "object", "properties": fields, "required": ["kind"], "additionalProperties": False}


def _panels(piece):
    """Compile an exact finish envelope into repeated, editable native boards."""
    size = vector(piece["size"], "panel envelope")
    count, axis = piece["count"], piece["axis"]
    gap = number(piece["gap_mm"], "clear joint", 100)
    if (axis not in ("x","y","z") or type(count) is not int or not 2 <= count <= 100
            or min(size) < 2 or gap < 1):
        raise ValueError("Use 2..100 panels, a local axis, thickness >=2 and a 1..100 mm joint.")
    k = "xyz".index(axis)
    width = (size[k] - (count - 1) * gap) / count
    if width < 10 or gap >= width:
        raise ValueError("Panel strip too narrow for these gaps. Preserve the full envelope.")
    size[k] = width
    step = [0, 0, 0]
    step[k] = width + gap
    return {"kind":"box", "origin":piece["origin"], "size":size, "repeat":count,
            "step":step, "color":piece.get("color", [190,180,160]), "board_definition":True}


def _check_buried_boxes(name, pieces):
    # Exact containment for same-axis boxes only. Other collisions need native evidence.
    boxes = []
    for i, p in enumerate(pieces):
        if p["kind"] != "box" or p.get("rotation_deg", 0):
            continue
        for j in range(p.get("repeat", 1)):
            lo = [a + j*b for a,b in zip(p["origin"], p.get("step",[0,0,0]))]
            hi = [a+b for a,b in zip(lo,p["size"])]
            boxes.append((lo, hi, p.get("alpha",1), (i,j)))
    active = []
    for a,b,opacity,idx in sorted(boxes):
        active = [row for row in active if row[1][0] > a[0]]
        for x,y,alpha,other in active:
            if ((alpha == 1 and all(x[k]<=a[k] and b[k]<=y[k] for k in range(3)))
                    or (opacity == 1 and all(a[k]<=x[k] and y[k]<=b[k] for k in range(3)))):
                raise ValueError(f"{name}: box {idx} and {other} have complete solid containment. "
                                 "Keep exposed trim outside the core with a shared face, no buried duplicate.")
        active.append((a,b,opacity,idx))


def validate_parts(arguments):
    if set(arguments) != {"parts"}:
        raise ValueError("Only parts is accepted; no code, paths or lifecycle options.")
    parts = copy.deepcopy(arguments["parts"])
    if not isinstance(parts, list) or not 1 <= len(parts) <= 32:
        raise ValueError("Supply 1..32 named parts per call.")
    if any(door_edit.is_edit(p) for p in parts):
        return door_edit.validate(parts)
    seen, count, bay_count = set(), 0, 0
    for part in parts:
        if not isinstance(part, dict) or set(part) != {"name", "pieces"}:
            raise ValueError("Each part requires exactly name and pieces.")
        name = part["name"]
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,63}", name) or name in seen:
            raise ValueError("Part names must be distinct ASCII identifiers, max 64 characters.")
        seen.add(name)
        pieces = part["pieces"]
        if not isinstance(pieces, list) or not 1 <= len(pieces) <= 300:
            raise ValueError("Each part requires 1..300 pieces.")
        for index, piece in enumerate(pieces):
            if not isinstance(piece, dict):
                raise ValueError("Invalid piece.")
            kind = piece.get("kind")
            if not isinstance(kind, str):
                raise ValueError("Piece requires a documented kind.")
            required = PIECE_FIELDS.get(kind)
            if required is None:
                raise ValueError(f"{name}.pieces[{index}] needs one documented kind: " + ", ".join(PIECE_FIELDS))
            if kind == "resize_window":
                if len(parts) != 1 or len(pieces) != 1:
                    raise ValueError("Submit one window edit per operation. No other parts or pieces.")
                check_resize(piece)
                continue
            optional={"kind", "color", "alpha", "repeat", "step", "rotation_deg", "smooth"}
            if kind == "panel_run":
                optional = {"kind", "color"}
            if kind == "glazed_door":
                optional = {"kind", "rotation_deg", "transom_mm", "glass_color", "glass_alpha", "frame_color"}
            if kind == "stair_guard":
                if len(pieces) != 1:
                    raise ValueError("One new guard per dedicated group. Keep existing rail assemblies intact.")
                optional = {"kind", "rotation_deg", "color"}
            if kind == "folded_flight":
                if len(pieces) != 1:
                    raise ValueError("Use one dedicated flight per part, excluding landings and guards.")
                optional = {"kind", "rotation_deg", "color"}
            if kind=='profile':optional.add('samples')
            if kind == "window_bay":
                optional = (optional - {"alpha", "smooth"}) | {
                    "frame_color", "glass_color", "glass_alpha", "glass_thickness_mm", "mullions", "transoms", "return_start_mm"}
            if kind == "stair_flight":
                optional -= {"repeat", "step", "smooth"}
            missing, extra = required - piece.keys(), piece.keys() - (required | optional)
            if missing or extra:
                raise ValueError(f"{name}.pieces[{index}] ({kind}): missing {sorted(missing)}, unsupported {sorted(extra)}.")
            if type(piece.get('smooth',False)) is not bool:raise ValueError('smooth must be boolean.')
            if kind == "panel_run":
                piece = pieces[index] = _panels(piece)
                kind = "box"
            if kind=='profile':
                piece['vertices']=profile_vertices(piece)
                piece.pop('segments');piece.pop('samples',None);piece['kind']='polygon'
            if kind in {"box", "cylinder"}:
                vector(piece["origin"], "origin")
            if kind == "box" and any(x <= 0 for x in vector(piece["size"], "size")):
                raise ValueError("Box dimensions must be positive.")
            if kind == "cylinder" and any(number(piece[k], k) <= 0 for k in ("radius", "height")):
                raise ValueError("Cylinder dimensions must be positive.")
            if kind in {"polygon","profile"}:
                vertices = piece["vertices"]
                if not isinstance(vertices, list) or not 3 <= len(vertices) <= (256 if kind=='profile' else 48):
                    raise ValueError("Polygon needs bounded coplanar perimeter vertices.")
                for v in vertices:
                    vector(v, "vertex")
                require_coplanar(vertices)
                number(piece["extrude"], "extrude")
            validate_color(piece.get("color", [190, 180, 160]), "color")
            alpha = number(piece.get("alpha", 1), "alpha", 1)
            if alpha < 0:
                raise ValueError("alpha is 0..1.")
            repeat = piece.get("repeat", 1)
            if type(repeat) is not int or not 1 <= repeat <= 100:
                raise ValueError("repeat is 1..100.")
            step = vector(piece.get("step", [0, 0, 0]), "step")
            if any(abs(c * (repeat-1)) > 100000 for c in step):
                raise ValueError("Repeated translation exceeds limit.")
            rotation = number(piece.get("rotation_deg", 0), "rotation_deg", 360)
            if kind == "glazed_door":
                vector(piece["origin"], "origin")
                for key in ("frame_color", "glass_color"):
                    if key in piece:
                        validate_color(piece[key], key)
                if not 0 < number(piece.get("glass_alpha", .45), "glass_alpha", 1) <= 1:
                    raise ValueError("Use visible glass with alpha in (0,1].")
                groups = entry_door.members(vector(piece["size"], "size"), piece["leaves"],
                                            number(piece["frame_width_mm"], "frame_width_mm"),
                                            number(piece.get("transom_mm", 0), "transom_mm"))
                piece["door_members"] = groups
                count += len(groups) + sum(len(v) for v in groups.values())
            if kind == "window_bay":
                if min(vector(piece["size"], "size")) < 1:
                    raise ValueError("Window wall dimensions must each be at least 1 mm.")
                if "return_start_mm" in piece:
                    vector(piece["origin"], "origin")
                    if not isinstance(piece["opening"],list) or len(piece["opening"])!=4:
                        raise ValueError("Expected four opening coordinates.")
                    number(piece["opening"][0], "offset")
                    strip = window_joint.plan_return(piece,repeat,step,rotation)
                    # Appended solids undergo the normal validation, material,
                    # operation limits and native checkpoint, like user boxes.
                    if strip:
                        if len(pieces)>=300:
                            raise ValueError("No room in this part for interior jambs.")
                        pieces.append(strip)
                validate_window_bay(piece, repeat, step, rotation)
                count += (len(piece.get("pane_rectangles", [None])) - 1) * repeat
                bay_count += 1
            if kind == "stair_flight":
                piece["stair_profiles"] = stair_flight_profiles(piece)
                count += 2 * piece["risers"]
            if kind == "folded_flight":
                piece["stair_profiles"] = stair_edges.folded_profiles(piece, vector, number)
                count += 4 * piece["treads"]
            if kind == "stair_guard":
                piece["stair_profiles"] = stair_edges.profiles(piece, vector, number)
                count += len(piece["stair_profiles"])
            count += repeat
    if count > 3000:
        raise ValueError("At most 3000 pieces per operation.")
    if bay_count > 128:
        raise ValueError("At most 128 window bay definitions fit the native method ledger per operation.")
    for part in parts:
        _check_buried_boxes(part["name"], part["pieces"])
    return parts


def compile_parts(arguments, *, inspection=None, state=None):
    return _compile_validated(validate_parts(arguments), inspection, state)


def _compile_validated(parts, inspection, state):
    if door_edit.is_edit(parts[0]):
        return door_edit.compile_edit(parts, inspection, state or {})
    window_joint.preflight(parts, new_root=state is not None and not state.get("root_pid"))
    piece = parts[0]["pieces"][0]
    if piece["kind"] == "resize_window":
        spec = plan_window_edit(parts[0]["name"], piece, inspection, state or {})
        literal = ProjectRubyExecutor._ruby_string(json.dumps(spec, ensure_ascii=True, allow_nan=False))
        return "resize_window_bay.call(JSON.parse(" + literal + "))\n"
    literal = ProjectRubyExecutor._ruby_string(json.dumps(parts, ensure_ascii=True, allow_nan=False))
    return "parts = JSON.parse(" + literal + ")\n" + r'''
parts.each do |part|
  matches = root.entities.select do |entity|
    (entity.is_a?(Sketchup::Group) || entity.is_a?(Sketchup::ComponentInstance)) && entity.name == part['name']
  end
  raise 'Part name must resolve to one existing group' if matches.size > 1 || (matches.first && !matches.first.is_a?(Sketchup::Group))
  group = matches.first
  if group
    raise 'New guard needs its own unused part name' if part['pieces'].any? { |piece| piece['kind'] == 'stair_guard' }
    if part['pieces'].first['kind'] == 'folded_flight'
      # Only convert a dedicated, raw, flat-bottom flight. The path check alone
      # cannot protect a landing or a rail embedded in the same parent.
      p = part['pieces'].first
      n = p['treads']
      faces = group.entities.grep(Sketchup::Face)
      unless group.transformation.identity? && group.definition.instances.length == 1 &&
             !group.locked? && !group.hidden? && group.layer.visible? && faces.size == 6*n &&
             group.entities.all? { |e| (e.is_a?(Sketchup::Face) || e.is_a?(Sketchup::Edge)) && !e.hidden? && e.layer.visible? }
        raise 'Need one bare, unshared boxed flight without landings or other objects'
      end
      rot = Geom::Transformation.rotation(p['origin'].map(&:mm), [0,0,1], p.fetch('rotation_deg',0).degrees)
      mm = lambda { |pt| pt.to_a.map { |v| v.to_mm.round(3) } }
      level = p['origin'][2] - p['rise_mm']
      expected = p['stair_profiles']['Flight'].flat_map do |ring|
        ring.take(n*2).flat_map do |x,y,z|
          [z, level].map { |h| mm.call(rot * Geom::Point3d.new(x.mm, y.mm, h.mm)) }
        end
      end
      actual = group.entities.grep(Sketchup::Edge).flat_map { |e| [e.start, e.end] }.uniq.map { |v| mm.call(v.position) }
      raise 'Every tread corner and the original flat base must match' unless actual.sort == expected.uniq.sort
    end
    if part['pieces'].any? { |piece| ['window_bay', 'stair_flight', 'folded_flight', 'glazed_door'].include?(piece['kind']) }
      axes = group.transformation
      x, y, z = [axes.xaxis, axes.yaxis, axes.zaxis]
      unless [x, y, z].all? { |axis| (axis.length - 1.0).abs < 1e-6 } && x.cross(y).dot(z) > 1.0 - 1e-6
        raise 'Existing part axes are scaled, skewed or mirrored; use the scoped existing-model workflow'
      end
    end
    clear_owned_contents.call([part['name']])
  else
    group = root.entities.add_group
    group.name = part['name']
  end
  part['pieces'].each_with_index do |piece, index|
    window_bay = piece['kind'] == 'window_bay'
    name = "piece_#{index}"
    if window_bay
      child = build_window_bay.call(group, piece, name)
    else
      child = group.entities.add_group
      child.name = name
      ent = child.entities
    end
    origin = piece.fetch('origin', [0,0,0])
    material_groups = [child]
    draw_box = lambda do |solid, start, size|
      faces = solid.entities
      x,y,z = start.map { |n| n.mm }
      w,d,h = size.map { |n| n.mm }
      low = [[x,y,z], [x+w,y,z], [x+w,y+d,z], [x,y+d,z]]
      high = low.map { |px,py,pz| [px,py,pz+h] }
      raise 'Degenerate box cap' unless faces.add_face(low.reverse) && faces.add_face(high)
      4.times do |i|
        j = (i+1) % 4
        raise 'Degenerate box side' unless faces.add_face(low[i], low[j], high[j], high[i])
      end
      raise 'Box must form a closed native solid' unless solid.manifold?
    end
    case piece['kind']
    when 'box'
      draw_box.call(child, piece['board_definition'] ? [0,0,0] : origin, piece['size'])
    when 'glazed_door'
      material_groups = []
      piece.fetch('door_members').each do |label, items|
        assembly = ent.add_group
        assembly.name = label
        items.each do |id, dims|
          solid = assembly.entities.add_group
          solid.name = id
          draw_box.call(solid, *dims)
          material_groups << solid
        end
      end
    when 'polygon'
      face = ent.add_face(piece['vertices'].map { |v| v.map { |n| n.mm } })
      raise 'Nonplanar or degenerate polygon' unless face
      face.pushpull(piece['extrude'].mm) unless piece['extrude'] == 0
    when 'cylinder'
      edges = ent.add_circle(origin.map { |n| n.mm }, [0,0,1], piece['radius'].mm, 24)
      face = ent.add_face(edges)
      face.reverse! if face.normal.z < 0
      face.pushpull(piece['height'].mm)
    when 'stair_flight', 'folded_flight', 'stair_guard'
      material_groups = piece.fetch('stair_profiles').map do |label, rings|
        solid = ent.add_group
        solid.name = label
        low, high = rings.map { |ring| ring.map { |vertex| vertex.map { |n| n.mm } } }
        faces = solid.entities
        raise 'Degenerate stair cap' unless faces.add_face(low.reverse) && faces.add_face(high)
        low.each_index do |i|
          j = (i+1) % low.length
          raise 'Degenerate stair side' unless faces.add_face(low[i], low[j], high[j], high[i])
        end
        raise 'Stair part must form a closed native solid' unless solid.manifold?
        solid
      end
    end
    unless window_bay
      material_groups.each do |material_group|
        if piece['kind'] == 'glazed_door'
          glass = material_group.name == 'Glass'
          rgb = glass ? piece.fetch('glass_color', [140,178,186]) : piece.fetch('frame_color', [40,42,48])
          alpha = glass ? piece.fetch('glass_alpha', 0.45) : 1
        else
          rgb = piece.fetch('color', [190,180,160])
          alpha = piece.fetch('alpha', 1)
        end
        material_name = 'KStudioAB_' + rgb.join('_') + '_' + alpha.to_s
        material = model.materials[material_name]
        unless material
          material = model.materials.add(material_name)
          material.color = Sketchup::Color.new(*rgb)
          material.alpha = alpha
        end
        material_group.entities.grep(Sketchup::Face).each { |f| f.material = material; f.back_material = material }
      end
      if piece.fetch('smooth',false)
        ent.grep(Sketchup::Edge).each do |edge|
          faces = edge.faces
          if faces.length == 2 && faces[0].normal.dot(faces[1].normal) > 0.94
            edge.soft = true
            edge.smooth = true
          end
        end
      end
    end
    rotation = Geom::Transformation.rotation(origin.map { |n| n.mm }, [0,0,1], piece.fetch('rotation_deg',0).degrees)
    if piece['board_definition']
      child = child.to_component
      child.name = name
      child.definition.name = "Panel_#{part['name']}_#{index}"
    end
    if window_bay || piece['board_definition'] || piece['kind'] == 'glazed_door'
      rotation *= Geom::Transformation.translation(origin.map { |n| n.mm })
    end
    child.transform!(rotation)
    step = piece.fetch('step', [0,0,0])
    (1...piece.fetch('repeat',1)).each do |i|
      instance = group.entities.add_instance(child.definition, Geom::Transformation.translation(step.map { |n| (n*i).mm }) * child.transformation)
      instance.name = "piece_#{index}_#{i}"
      if window_bay && instance.definition.persistent_id != child.definition.persistent_id
        raise 'Repeated window bay did not retain its original component definition'
      end
    end
    if piece['board_definition'] && child.definition.instances.length != piece['repeat']
      raise 'Expected one shared definition per panel run'
    end
  end
end
'''


def tool_specs(writing=True, planning=False):
    specs = [
        {"name":"sketchup_save_plan","description":"Save the plain-language modeling plan in this project's fixed plan card, for the user's visible approval. Describe observations, estimates, coordinates, semantic parts and KEEP constraints. Does not approve or build anything. No filename or code accepted.","inputSchema":{"type":"object","properties":{"text":{"type":"string","minLength":40,"maxLength":16000}},"required":["text"],"additionalProperties":False}},
        {"name":"sketchup_model_state","description":"Read actual bound SU document identity and current owned root/revision. Always inspect before construction.","inputSchema":{"type":"object","properties":{},"additionalProperties":False}},
        {"name":"sketchup_inspect_part","description":"Read actual dimensions and hierarchy. Empty path reads the owned root. For long assemblies pass next_offset as offset on the same path and revision until null. For one window use its exact nested path (e.g. ['FrontEast','piece_0']) and window_bay:true without offset for native hole loops, depth, measured grid centers and instance count. For one glazed_door piece use door_set:true to check frame, overlight, leaf, glass, pulls and world jamb positions. For one X/Y straight flight (without landing), pass stair_rails with 1..4 exact paths to rails, solid parapets or flanking walls. Checks each uphill edge and paired horizontal underside faces. RECHECK is diagnostic only. Verify actual edge exposure before proposing a guard.","inputSchema":{"type":"object","properties":{"path":{"type":"array","items":{"type":"string"},"maxItems":8},"window_bay":{"type":"boolean"},"door_set":{"type":"boolean"},"stair_rails":{"type":"array","minItems":1,"maxItems":4,"items":{"type":"array","minItems":1,"maxItems":8,"items":{"type":"string"}}},"offset":{"type":"integer","minimum":0,"maximum":1000000}},"required":["path"],"additionalProperties":False}},
        {"name":"sketchup_view","description":"Capture real native view pixels. Omit focus_path for whole-building review. Optional exact owned focus_path frames one actual assembly, without hiding neighbors. A detail never counts as a whole view.","inputSchema":{"type":"object","properties":{"view":{"type":"string","enum":["front","oblique","roof"]},"focus_path":{"type":"array","items":{"type":"string"},"minItems":1,"maxItems":8}},"required":["view"],"additionalProperties":False}},
    ]
    if writing:
        specs.append(LEVEL_JOINT_SPEC)
        specs.append({"name": "sketchup_apply_parts", "description": (
            "Create/update only named direct architectural parts, retaining all others. Units are mm in the part's local axes. "
            "Each part has name (stable ASCII ID) and pieces. Piece kinds: box(origin[3],size[3]>0); "
            "panel_run(origin[3],size[3] full envelope,axis x/y/z,count 2..100,gap_mm 1..100,optional color only) "
            "divides that span exactly into equal shared boards, no end gaps, no rotation or repeat. "
            "Set the backing behind the finish. No box fully buried inside an opaque box of this part. "
            "polygon(vertices[3..48][3],extrude signed along normal); cylinder(origin[3],radius,height); "
            "profile(segments: 2..32 closed coplanar cubic Bezier segments of four XYZ points, extrude, samples default 8, max 256 sampled vertices). "
            "window_bay (SketchUp 2022+ API): origin at the outer lower left, size[width,thickness,height] along +X,+Y,+Z, "
            "opening[offset_from_left,sill,width,height], frame_width_mm, frame_depth_mm, recess_mm. "
            "For a new perpendicular return at local X start, specify return_start_mm=measured setback with UNTRIMMED size, offset and origin. Full-width step along +local X retains shared windows and fills intermediate jambs. Never combine with a manual trim. "
            "Use for a straight opaque wall with one fully enclosed rectangular window; it creates separate solid Wall, Frame and Glass. "
            "Optional frame_color, glass_color (RGB), glass_alpha and glass_thickness_mm (default 6). "
            "For visible divisions use mullions (X from left) and transoms (Z from bottom), each up to five ascending "
            "bar-center ratios of the clear opening, e.g. [0.33] and [0.26]. Bar width equals frame width, max 16 panes. "
            "glazed_door fills a measured existing rectangular opening only. origin at outer left jamb on floor, "
            "size[width,depth,height] along +X,+Y inward,+Z, leaves 1 or 2, frame_width_mm 30..120. Optional "
            "transom_mm (clear overlight height, >=80), frame_color, glass_color, glass_alpha, rotation_deg. "
            "Closed leaves, no fixed sill, pulls face -Y. No wall cut, repeat, swing or clearance guarantee. "
            "stair_flight: origin[3] at the first riser on the lower walking level, travels +X and width +Y, "
            "top_z_mm (exact upper walking level in part axes), width_mm, risers (integer 2..32), going_mm, "
            "flight_thickness_mm, landing_depth_mm and landing_thickness_mm (at least rise + 1 mm for vertical bearing contact). "
            "Makes editable Flight and UpperLanding closed solids. The landing's front forms the last riser at (risers-1)*going_mm from origin. "
            "Does not cut a slab opening, build rails, or certify headroom. Use one piece per approved straight flight. "
            "folded_flight makes one dedicated stepped underside flight without landing or guards. origin at first tread "
            "top, +X uphill, width_mm along +Y. treads 2..31, rise_mm, going_mm, flight_thickness_mm (vertical depth "
            "at least rise + 5), base_z_mm (first underside between first top minus depth and first top minus rise). "
            "Only for a visibly stepped underside. Keep existing landings separate and check the last tread height. "
            "stair_guard makes ONE straight sloping rail. origin[3] is cap centerline in plan at first nosing, Z on first TREAD top. "
            "Use +X uphill, rotation_deg, treads 2..31 excluding landing, going_mm, rise_mm, height_mm above nosing, cap_mm, post_mm, posts_per_tread 1..4. "
            "Measure first. Keep the full cap on the edge. Use a distinct approved part to add a missing side, never replace a correct rail. "
            "Use color[RGB] and (except panel_run) rotation_deg about origin Z. Ordinary pieces allow repeat[1..100] and step[3] along part axes. "
            "alpha and smooth apply to box, polygon, cylinder and profile; stair_flight supports alpha only. "
            "Check one bay before repeating. Window bay repeats share native component definitions and must not overlap. "
            "Normal pieces replace a whole part. For just one existing window width, NEVER replace its part. "
            "First sketchup_inspect_part(path=[part,target],window_bay=true), then submit only one piece "
            "kind=resize_window, target=exact child name, width_mm=final wall opening width, anchor=left/center/right fixed in local X. "
            "Only for a requested linked change, inspect every occurrence of one definition in this part, "
            "then add linked_targets=[all other exact child names]. Never guess or detach the series one by one. "
            "No other keys or pieces. If unsafe stop, do not widen the scope. "
            "Keep terraces, roof, slabs and entrance separate. Max three successful writes per part per task. "
            "To add a missing fixed pane above a glazed door, approve both parents. First inspect the door piece (door_set=true) "
            "and its plain, exact-width wall header piece. Pass only those two parents, in order. First piece "
            "{kind:add_overlight,target:piece_N,transom_mm:clear_height}, second {kind:raise_lintel,target:piece_M}. "
            "Preserves leaves, wall top and hardware. Stop if incompatible. Returns actual commit, KEEP and checkpoint evidence. No code accepted."
        ), "inputSchema": {"type": "object", "properties": {"parts": {"type": "array", "minItems": 1,
            "maxItems": 32, "items": {"type": "object", "properties": {"name": {"type": "string"},
                "pieces": {"type": "array", "minItems": 1, "maxItems": 300, "items": piece_schema()}}, "required": ["name", "pieces"],
                "additionalProperties": False}}, "construction_stage": {"type": "string", "enum": list(STAGES),
                    "description": "Optional label for the current bounded construction stage."}},
                "required": ["parts"], "additionalProperties": False}})
    inspect = next(s for s in specs if s["name"] == "sketchup_inspect_part")
    inspect["inputSchema"]["properties"].update(copy.deepcopy(entry_door.REFERENCE_FIELDS))
    inspect["description"] += (" With door_set=true, pass expected_leaves and expected_transom if clear in the "
                               "source. Check reference_checks separately from internal frame alignment.")
    inspect["inputSchema"]["properties"]["joint_with"] = {
        "type":"array", "minItems":1, "maxItems":8, "items":{"type":"string"},
        "description":"Exact path of the perpendicular return bay. Use path for the through bay. No other options."}
    inspect["description"] += " At a window wall corner, use path and joint_with together to measure solid overlap, gaps and opening blockage."
    return specs if planning else [s for s in specs if s['name']!='sketchup_save_plan']


class SUHarnessTools:
    def __init__(self, runtime_root, mcp):
        self.runtime_root, self.mcp = Path(runtime_root), mcp

    def prepare(self, *, project_dir, mcp_enabled, model_path=None, model_guid="", ruby_state=None, allow_plan=False, allowed_parts=None, stage_scoped=False, **_):
        project_dir = Path(project_dir).resolve()
        if mcp_enabled and (not model_path or not model_guid):
            raise ValueError("Verified test model path and GUID required.")
        executor = (ProjectRubyExecutor(self.runtime_root, project_dir.name,
            expected_model_path=Path(model_path), expected_model_guid=model_guid, mcp=self.mcp, ruby_state=ruby_state) if mcp_enabled else None)
        writes={}
        views={}
        measured_bays = {}
        inspected_pieces = {}
        # Once a local edit is requested, a failed tool call must not lead to
        # wholesale replacement of that parent by a fallback in the same turn.
        local_only = set()
        quality={"backend":"sketchup", "views":{}, "writes":[]}
        def dispatch(name, arguments):
            if name not in NAMES:
                raise ValueError("Unknown controlled SU tool.")
            if name == "sketchup_save_plan":
                if not allow_plan or mcp_enabled:raise ValueError("Saving a plan is allowed only in the host's planning stage.")
                if set(arguments)!={"text"} or not isinstance(arguments['text'],str) or not 40<=len(arguments['text'])<=16000:
                    raise ValueError("Provide a bounded plain-language plan.")
                card=project_dir/'runtime/agent_workspace/notes/reconstruction_card.md'
                if any(p.is_symlink() for p in (project_dir,card.parent,card,project_dir/'runtime',project_dir/'runtime/agent_workspace')):
                    raise ValueError("Plan path must not be a link.")
                card.parent.mkdir(parents=True,exist_ok=True)
                card.write_text(arguments['text'],encoding='utf-8')
                return {'success':True,'saved_plan':True,'approval_granted':False,'sha256':hashlib.sha256(arguments['text'].encode()).hexdigest()}
            if executor is None:raise ValueError("This is discussion/planning; native model tools require host-confirmed execution.")
            if name == LEVEL_JOINT_TOOL:
                result = executor.measure_level_joint(SCRIPT_ID, arguments)
                quality.setdefault("level_joints", []).append(result)
                return result
            state = executor.ruby_state.get(SCRIPT_ID, {})
            path = arguments.get("path")
            exact = (name == "sketchup_inspect_part" and isinstance(path, list)
                     and len(path) == 2 and all(isinstance(k, str) for k in path))
            if exact:
                inspected_pieces.pop(tuple(path), None)

            def remember(result):
                if exact and result.get("success") is not False and result.get("contentItems"):
                    row = json.loads(result["contentItems"][0]["text"])
                    if row.get("read_only") is True and row.get("path") == path:
                        inspected_pieces[tuple(path)] = (state.get("root_pid"), row)
                return result

            if name == "sketchup_inspect_part" and arguments.get("door_set") is True:
                return remember(entry_door.inspect(executor, SCRIPT_ID, arguments, state, quality))
            identity = executor.verify_active_model()
            if name == "sketchup_model_state":
                if arguments: raise ValueError("No arguments accepted.")
                return {"success":True, "identity":identity, "script_id":SCRIPT_ID, "revision":state.get("revision",0), "root_pid":state.get("root_pid")}
            if name == "sketchup_inspect_part":
                if "joint_with" in arguments:
                    if set(arguments) != {"path","joint_with"}:
                        raise ValueError("Use only path and joint_with for one window corner.")
                    paths = window_joint.paths(arguments["path"],arguments["joint_with"])
                    check = {"kind":"window_joint", "paths":paths, "status":"RECHECK",
                             "root_pid":state.get("root_pid"), "revision":state.get("revision")}
                    quality.setdefault("window_checks", []).append(check)
                    for path in paths:
                        measured_bays.pop(tuple(path),None)
                    result = executor.inspect_owned({**arguments, "script_id": SCRIPT_ID, "limit": 1})
                    if result.get("success") is not False and result.get("contentItems"):
                        snapshot = json.loads(result["contentItems"][0]["text"])
                        if (snapshot.get("read_only") is not True or snapshot.get("path") != paths[0]
                                or snapshot.get("revision") != check["revision"]):
                            raise ValueError("Corner identity changed. Inspect both window walls again.")
                        check.update(window_joint.measure(snapshot.get("joint_samples"),paths))
                        result["contentItems"][0]["text"] = json.dumps({"read_only": True, "native_quality":check}, ensure_ascii=False)
                    return result
                if "path" not in arguments or set(arguments) - {"path", "window_bay", "door_set", "offset", "stair_rails"}:
                    raise ValueError("Provide a path and optional window_bay, door_set, stair_rails or offset.")
                if "stair_rails" in arguments:
                    if set(arguments) != {"path", "stair_rails"}:
                        raise ValueError("Inspect the open flight and rail paths separately from other options.")
                    stair_edges.validate_paths(arguments["path"], arguments["stair_rails"])
                if type(arguments.get("door_set", False)) is not bool:
                    raise ValueError("door_set must be a boolean.")
                if "offset" in arguments and (type(arguments["offset"]) is not int
                        or not 0 <= arguments["offset"] <= 1000000 or arguments.get("window_bay")):
                    raise ValueError("Use an integer page offset only for ordinary part inspection.")
                if arguments.get("window_bay"):
                    # Never reuse an earlier measurement after a failed refresh.
                    if isinstance(arguments["path"], list) and all(isinstance(k, str) for k in arguments["path"]):
                        measured_bays.pop(tuple(arguments["path"]), None)
                    else:
                        raise ValueError("Inspect an exact window path.")
                if "stair_rails" in arguments:
                    # A failed refresh must not disappear behind a successful landing check.
                    check = {"kind":"stair_edges", "status":"RECHECK", "path":list(arguments["path"]),
                             "rail_paths":arguments["stair_rails"], "root_pid":state.get("root_pid"),
                             "revision":state.get("revision"), "reason":"No verified stair readback. Recheck this exact flight."}
                    quality.setdefault("stair_checks", []).append(check)
                result = executor.inspect_owned({**arguments, "script_id": SCRIPT_ID, "limit": 100})
                if "stair_rails" in arguments and result.get("success") is not False and result.get("contentItems"):
                    snapshot = json.loads(result["contentItems"][0]["text"])
                    if snapshot.get("path") != arguments["path"] or snapshot.get("revision") != state.get("revision"):
                        raise ValueError("Stair path or revision changed. Refresh model identity.")
                    measured = stair_edges.measure(snapshot.pop("stair_samples", {}))
                    check.pop("reason")
                    check.update(measured)
                    result["contentItems"][0]["text"] = json.dumps({**snapshot, "native_quality":check}, ensure_ascii=False)
                if arguments.get("window_bay") and result.get("success") is not False and result.get("contentItems"):
                    snapshot = json.loads(result["contentItems"][0]["text"])
                    if snapshot.get("window_bay") and snapshot.get("path") == arguments["path"]:
                        measured_bays[tuple(arguments["path"])] = (state.get("root_pid"), snapshot)
                        check = {**measure_bay(snapshot), "path":snapshot["path"],
                                 "root_pid":state.get("root_pid"), "revision":snapshot.get("revision")}
                        quality.setdefault("window_checks", []).append(check)
                        result["contentItems"][0]["text"] = json.dumps(
                            {**snapshot, "native_quality":check}, ensure_ascii=False)
                return remember(result) if set(arguments) == {"path"} else result
            if name == "sketchup_apply_parts":
                stage = arguments.get('construction_stage')
                if 'construction_stage' in arguments and stage not in STAGES:
                    raise ValueError('Unknown construction stage.')
                parts = arguments.get('parts', [])
                if allowed_parts is not None and isinstance(parts, list) and any(
                    isinstance(p, dict) and isinstance(p.get('name'), str) and p['name'] not in allowed_parts
                    for p in parts
                ):
                    raise ValueError("Part is outside the approved scope; use only these direct part names: " + ", ".join(sorted(allowed_parts)) + ". Preserve all other parts; group subordinate elements inside the appropriate approved part.")
                data = {key: value for key, value in arguments.items() if key != 'construction_stage'}
                if isinstance(parts, list):
                    for p in parts:
                        if (isinstance(p, dict) and isinstance(p.get("name"), str) and isinstance(p.get("pieces"), list)
                                and (door_edit.is_edit(p) or any(isinstance(x, dict) and x.get("kind") == "resize_window" for x in p["pieces"]))):
                            local_only.add(p["name"])
                checked = validate_parts(data)
                first = checked[0]["pieces"][0]
                targets = []
                inspection = None
                if first["kind"] == "resize_window":
                    parent = checked[0]["name"]
                    if not allowed_parts or parent not in allowed_parts:
                        raise ValueError("Window edit requires an explicitly approved part.")
                    targets = [[parent, child] for child in check_resize(first)]
                    snapshots = []
                    for path in targets:
                        measured_root, row = measured_bays.get(tuple(path), (None, None))
                        if measured_root != state.get("root_pid") or not row:
                            raise ValueError("Inspect this exact unlocked bay at the current revision with window_bay=true first.")
                        snapshots.append(row)
                    inspection = snapshots if len(targets) > 1 else snapshots[0]
                elif first["kind"] == "add_overlight":
                    if not allowed_parts or any(p["name"] not in allowed_parts for p in checked):
                        raise ValueError("Explicit approval for both the door and wall is required.")
                    door, lintel = door_edit.paths(checked)
                    targets = [door + ["Frame"], lintel]
                    inspection = []
                    for path in (door, lintel):
                        owner, row = inspected_pieces.get(tuple(path), (None, None))
                        if not owner or owner != state.get("root_pid"):
                            raise ValueError("Inspect the exact door and header pieces first.")
                        inspection.append(row)
                elif any(p["name"] in local_only for p in checked):
                    raise ValueError("Local edit in progress. Preserve the parent and its other windows or doors.")
                source = _compile_validated(checked, inspection, state)
                if any(writes.get(p['name'],0)>=3 for p in arguments['parts']):
                    raise ValueError('Correction limit reached for this part. Preserve the current model, inspect once and report remaining mismatches; no further cosmetic rewriting this task.')
                params = {"script_id":SCRIPT_ID,"ruby_source":source,"update_mode":"edit" if state.get("root_pid") else "replace"}
                if state.get("root_pid"):
                    params["allowed_mutation_paths"] = targets or [[p["name"]] for p in arguments["parts"]]
                measured_bays.clear()
                inspected_pieces.clear()
                linked = first["kind"] == "resize_window" and len(targets) > 1
                result = executor.run(params, linked_windows=True) if linked else executor.run(params)
                if result.get('success') is not False:
                    for part in arguments['parts']:writes[part['name']]=writes.get(part['name'],0)+1
                    quality['writes'].append({'parts':[p['name'] for p in arguments['parts']],
                        'revision':executor.ruby_state.get(SCRIPT_ID,{}).get('revision',0)})
                record = project_dir / "runtime" / f"parts-{uuid.uuid4().hex}.json"
                try:
                    record.write_text(json.dumps(arguments,ensure_ascii=False,indent=2),encoding="utf-8")
                except OSError:
                    result = {**result, "parts_record": "unavailable_after_dispatch_do_not_replay"}
                return result
            if set(arguments) - {"view","focus_path"} or arguments.get("view") not in {"front","oblique","roof"}:
                raise ValueError("Unknown view.")
            focus = arguments.get("focus_path", [])
            if "focus_path" in arguments and (not isinstance(focus, list) or not 1 <= len(focus) <= 8
                    or any(not isinstance(n, str) or not 1 <= len(n) <= 200 for n in focus)):
                raise ValueError("Use the exact named owned path for a detail.")
            if not state.get("root_pid") or not state.get("revision") or state.get("write_in_flight") or state.get("durability_status") == "unconfirmed":
                raise ValueError("Confirm the owned model revision before review.")
            view_key=(state.get('root_pid'),state.get('revision',0),arguments['view'],tuple(focus))
            if view_key in views:
                prior_pixels = check_frame(project_dir, views[view_key], state, arguments['view'])[0]
                if prior_pixels and not any(other != arguments['view'] and
                        check_frame(project_dir, record, state, other)[0] == prior_pixels
                        for other, record in quality["views"].items()):
                    return views[view_key]
                del views[view_key]
            if not focus:
                quality['views'].pop(arguments['view'], None)
            if state.get("root_pid"):
                observed = executor.inspect_owned({"script_id":SCRIPT_ID,"path":focus,"limit":1,"_camera_bounds":bool(focus)})
                observed = json.loads(observed["contentItems"][0]["text"])
                if observed.get("revision") != state["revision"] or observed.get("path") != focus:
                    raise ValueError("Current native camera target is unverified.")
                bounds = observed.get("model_bounds_mm" if focus else "bounds_mm")
                if not bounds: raise ValueError("Actual owned bounds unavailable.")
                camera = fit_camera(bounds, arguments["view"])
                executor.adapter.set_camera(camera["eye_m"],camera["target_m"],camera["up_m"])
                executor.refresh_active_model_snapshot()
            dest = project_dir / "outputs" / "renders" / f"harness-{arguments['view']}-{uuid.uuid4().hex}.png"
            dest.parent.mkdir(parents=True,exist_ok=True)
            executor.adapter.capture_view(dest,width=1200,height=1000,zoom_extents=False)
            executor.refresh_active_model_snapshot()
            pixels = dest.read_bytes()
            info = {"success":True,"root_pid":state.get("root_pid"),"revision":state.get("revision",0),"view":arguments["view"],"path":str(dest),"sha256":hashlib.sha256(pixels).hexdigest()}
            _, error = check_frame(project_dir, info, state, arguments['view'])
            if error:
                raise ValueError(f"Native view unavailable ({error}). Check the current model and camera. No geometry retry.")
            info.update(camera=camera, bounds_mm=bounds, focus_path=focus)
            if focus:
                quality.setdefault("detail_views", []).append(info)
            else:
                quality['views'][arguments['view']]=info
            result={**info,"contentItems":[{"type":"inputText","text":json.dumps(info)}, {"type":"inputImage","imageUrl":"data:image/png;base64,"+base64.b64encode(pixels).decode()}]}
            views[view_key]=result
            return result
        available=tool_specs(planning=True)
        if stage_scoped:
            available=(tool_specs(writing=True,planning=False) if mcp_enabled else
                       [s for s in tool_specs(writing=False,planning=True) if s['name']=='sketchup_save_plan'] if allow_plan else [])
        return AgentToolContext(dynamic_tools=available,dispatch=dispatch,quality_state=quality)
