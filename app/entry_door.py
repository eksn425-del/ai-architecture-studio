"""Editable closed door assemblies. No cutting, swing simulation or code checks."""
from __future__ import annotations

from math import isfinite


def members(size, leaves, frame, transom):
    """The local Y axis points inside. Origin is the outside corner on finished floor."""
    w, d, h = size
    if type(leaves) is not int or leaves not in (1, 2):
        raise ValueError("Use 1 or 2 door leaves.")
    if not 30 <= frame <= 120 or not 40 <= d <= 300 or not 0 < w <= 8000 or h > 7000:
        raise ValueError("Glazed door needs frame 30..120, depth 40..300, width <=8000 and height <=7000 mm.")
    if transom != 0 and transom < 80:
        raise ValueError("Optional clear transom height must be zero or at least 80 mm.")
    head = h - frame
    clear = head - (transom + frame if transom else 0)
    gap = 3
    leaf_w = (w - 2 * frame - gap * (leaves + 1)) / leaves
    if clear < 1750 or leaf_w < 450:
        raise ValueError("This template needs at least 1750 mm below the header and 450 mm per leaf.")
    result = {}

    def box(group, name, x, y, z, width, depth, height):
        result.setdefault(group, {})[name] = [[x, y, z], [width, depth, height]]

    box("Frame", "Left", 0, 0, 0, frame, d, head)
    box("Frame", "Right", w-frame, 0, 0, frame, d, head)
    box("Frame", "Head", 0, 0, head, w, d, frame)
    if transom:
        box("Frame", "Rail", frame, 0, clear, w-2*frame, d, frame)
        box("Frame", "Glass", frame, d/2-4, head-transom, w-2*frame, 8, transom)
    depth = min(60, d-8)
    y = (d-depth)/2
    top, bottom = clear-gap, 8
    for i in range(leaves):
        label = f"Leaf{i+1}"
        left = frame + gap + i*(leaf_w + gap)
        right = left + leaf_w - frame
        for name, x in (("Left", left), ("Right", right)):
            box(label, name, x, y, bottom, frame, depth, top-bottom)
        for name, z in (("Bottom", bottom), ("Top", top-frame)):
            box(label, name, left+frame, y, z, leaf_w-2*frame, depth, frame)
        box(label, "Glass", left+frame, d/2-4, bottom+frame, leaf_w-2*frame, 8, top-bottom-2*frame)
        grip = (left if i else right) + frame/2 - 10
        box(label, "Pull", grip, y-70, 870, 20, 20, 360)
        for name, z in (("LowerMount", 880), ("UpperMount", 1200)):
            box(label, name, grip, y-50, z, 20, 50, 20)
    return result


# Executed only by the host in the same read-only, path-checked snapshot as inspection.
# Read native vertices, not stored build parameters. Reject unknown geometry and transforms.
INSPECT = r"""
visible_group = lambda do |g|
  g.is_a?(Sketchup::Group) && !g.hidden? && g.layer.visible? && g.transformation.identity?
end
observed = catch(:bad_door) do
  unit = [world.xaxis,world.yaxis,world.zaxis].all? { |v| (v.length - 1).abs < 1e-7 }
  throw :bad_door unless unit && world.zaxis.z > 0.99999999 && world.xaxis.cross(world.yaxis).dot(world.zaxis) > 0.99999999
  throw :bad_door unless door.is_a?(Sketchup::Group) && (2..3).cover?(door.entities.length)
  groups = {}
  door.entities.each do |set|
    throw :bad_door unless visible_group.call(set) && !groups.key?(set.name) && (3..8).cover?(set.entities.length)
    row = groups[set.name] = {}
    set.entities.each do |solid|
      throw :bad_door unless visible_group.call(solid) && !row.key?(solid.name) && solid.entities.length == 18
      fs = solid.entities.grep(Sketchup::Face)
      throw :bad_door unless fs.length == 6 && solid.manifold? && fs.all? { |f|
        !f.hidden? && f.layer.visible? && f.vertices.length == 4 && f.normal.to_a.map(&:abs).max > 0.99999999
      }
      b = solid.bounds
      corners = fs.flat_map(&:vertices).uniq.map(&:position)
      throw :bad_door unless corners.size == 8 && (0..7).all? { |i| corners.any? { |pt| pt.distance(b.corner(i)).to_mm < 0.01 } }
      row[solid.name] = KStudioStultusBounds.bounds_mm(b)
    end
  end
  groups
end
snapshot[:door_set] = {members: observed, origin_mm: world.origin.to_a.map { |n| n.to_mm.round(3) },
                       width_axis: world.xaxis.to_a, depth_axis: world.yaxis.to_a}
"""


def measure(snapshot):
    """Check measured boxes against each other in local axes, independent of any requested size."""
    check = {"kind": "glazed_door", "status": "UNMEASURED",
             "scope": "closed assembly only; compare frame location to wall, landing and floor separately"}
    data = snapshot.get("door_set")
    if not isinstance(data, dict) or not data.get("members"):
        return check
    actual = data["members"]
    try:
        def vec(v):
            if not isinstance(v, list) or len(v) != 3 or not all(
                    type(n) in (int, float) and abs(n) <= 1e6 and isfinite(n) for n in v):
                raise ValueError("Invalid native dimensions.")
            return v

        frame = actual["Frame"]
        width, depth, bar = vec(frame["Head"]["size"])
        height = vec(frame["Head"]["max"])[2]
        transom = vec(frame["Glass"]["size"])[2] if "Glass" in frame else 0
        leaf_count = len(actual) - 1
        expected = members([width, depth, height], leaf_count, bar, transom)
        if set(actual) != set(expected) or any(set(actual[k]) != set(v) for k, v in expected.items()):
            return dict(check, status="MISALIGNED", reason="missing or unexpected frame, pane, leaf or hardware")
        for group, row in expected.items():
            for label, (low, size) in row.items():
                box = actual[group][label]
                high = [a+b for a, b in zip(low, size)]
                if any(abs(a-b) > 0.05 for key, target in (("min",low),("max",high),("size",size))
                       for a,b in zip(vec(box[key]), target)):
                    return dict(check, status="MISALIGNED", reason=f"Check {group}/{label} dimensions or contact")
        origin, axis = vec(data["origin_mm"]), vec(data["width_axis"])
        clear_top = frame["Rail" if transom else "Head"]["min"][2]
        return dict(check, status="ALIGNED", outer_size_mm=[width, depth, height], leaves=leaf_count,
                    jamb_span_mm=width - 2*bar, header_height_mm=clear_top, transom_mm=transom,
                    fixed_sill=False, leaf_floor_gap_mm=actual["Leaf1"]["Bottom"]["min"][2],
                    outer_sill_endpoints_mm=[origin, [round(a+b*width,3) for a,b in zip(origin,axis)]])
    except (TypeError, KeyError, ValueError, IndexError, OverflowError):
        return check
