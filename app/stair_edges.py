"""One straight open stair. Audit support along BOTH edges, independent of group names."""
from __future__ import annotations

import math


def validate_paths(flight, rails):
    if not isinstance(rails, list) or not 1 <= len(rails) <= 4:
        raise ValueError("Provide one to four exact guard paths for one open flight.")
    seen = []
    for path in [flight, *rails]:
        if (not isinstance(path, list) or not 1 <= len(path) <= 8 or
                any(not isinstance(v, str) or not v.strip() or len(v) > 200 for v in path) or
                any(path[:len(p)] == p or p[:len(path)] == path for p in seen)):
            raise ValueError("Use distinct, non-overlapping owned flight and guard paths.")
        seen.append(path)


def profiles(piece, vector, number):
    """One sloping cap and individually closed posts with tops cut to the cap underside."""
    x, y, z = vector(piece["origin"], "origin")
    n, bars = piece["treads"], piece["posts_per_tread"]
    if type(n) is not int or not 2 <= n <= 31 or type(bars) is not int or not 1 <= bars <= 4:
        raise ValueError("Use 2..31 treads excluding landing and 1..4 posts per tread.")
    rise, run, h, w, post = [number(piece[k], k) for k in (
        "rise_mm", "going_mm", "height_mm", "cap_mm", "post_mm")]
    if not (20 <= rise <= 400 and 100 <= run <= 800 and 400 <= h <= 1800 and
            15 <= w <= 120 and 6 <= post <= w and post + 2 < run / bars):
        raise ValueError("Invalid rail dimensions or post spacing for the straight stair template.")

    def solid(a, b, width, base):
        def section(u, across, top):
            cap_z = z + h + rise * (u / run)
            bottom, head = (cap_z - w, cap_z) if base is None else (base, cap_z - w)
            return vector([x + u, y + across, head if top else bottom], "rail corner")

        return [[section(u, side, top) for u, top in ((a, False), (a, True), (b, True), (b, False))]
                for side in (-width / 2, width / 2)]

    result = {"Cap": solid(0, n * run, w, None)}
    for i in range(n * bars):
        center = (i + .5) * run / bars
        result[f"Post_{i + 1:03}"] = solid(center - post / 2, center + post / 2, post, z + (i // bars) * rise)
    return result


# Read physical faces, including nested instances. Coordinates use the owned
# root's axes so a new sibling part can use them without double-transforming.
INSPECT = r'''
samples = {flats: [], members: []}
walk_budget = 800
walk_stair = lambda do |node, tr, flight, depth|
  walk_budget -= 1
  raise 'Stair subtree over limit' if walk_budget < 0 || depth > 8
  next if node.hidden? || !node.layer.visible?
  entities = node.definition.entities
  raise 'Select a single flight or rail' if entities.size > 2000
  faces = entities.grep(Sketchup::Face)
  unless faces.empty?
    raise 'Select closed visible stair solids' unless node.manifold? && faces.none? { |f| f.hidden? || !f.layer.visible? }
    xyz = lambda { |v| (tr * v.position).to_a.map { |n| n.to_mm.round(4) } }
    if flight
      faces.each do |face|
        next unless face.loops.length == 1 && face.vertices.length == 4
        pts = face.outer_loop.vertices.map { |v| xyz.call(v) }
        zs = pts.transpose.last
        next if zs.max - zs.min > 0.01
        samples[:flats] << pts
        raise 'Too many stair faces' if samples[:flats].size > 128
      end
    else
      vertices = faces.flat_map(&:vertices).uniq
      raise 'Guard detail over limit' if vertices.length > 128 || samples[:members].size >= 400
      pts = vertices.map { |v| xyz.call(v) }
      lo, hi = pts.transpose.map(&:minmax).transpose
      # Long members need end faces for the slope; slender bars need foot and head bounds.
      samples[:members] << [lo, hi, (hi[0]-lo[0] > 120 || hi[1]-lo[1] > 120) ? pts : []]
    end
  end
  entities.each do |child|
    if child.is_a?(Sketchup::Group) || child.is_a?(Sketchup::ComponentInstance)
      walk_stair.call(child, tr * child.transformation, flight, depth + 1)
    end
  end
end
stair_paths.each_with_index do |path, index|
  tr = Geom::Transformation.new
  node = root
  (0..path.length).each do |n|
    node = KStudioProfessionalHelpers.named_owned_group(root, path.take(n))
    raise 'Hidden stair assembly' if node.hidden? || !node.layer.visible?
    tr *= node.transformation if n > 0
  end
  walk_stair.call(node, tr, index == 0, 0)
end
snapshot[:stair_samples] = samples
'''


def _flight(flats):
    # Both horizontal faces of a rectangular tread may be returned. Retain the
    # upper face at each footprint. Never silently skip a landing or a winder.
    top = {}
    for face in flats:
        xs, ys, zs = zip(*face, strict=True)
        if (len(set(xs)) != 2 or len(set(ys)) != 2 or len(set(zip(xs, ys))) != 4
                or max(zs) - min(zs) > .01):
            raise ValueError("Need axis-aligned rectangular treads.")
        box = min(xs), max(xs), min(ys), max(ys)
        top[box] = max(top.get(box, -math.inf), max(zs))
    # A waist slab cut flush to grade can have a short horizontal underside
    # entirely below the first tread. Exclude only wholly covered lower flats.
    top = {b: z for b, z in top.items() if not any(
        v > z and x0 <= b[0] and b[1] <= x1 and y0 <= b[2] and b[3] <= y1
        for (x0, x1, y0, y1), v in top.items())}
    if not 2 <= len(top) <= 31:
        raise ValueError("Select the flight only, excluding the upper landing.")
    ordered = sorted(top, key=top.get)
    first, last = ordered[0], ordered[-1]
    axis = 0 if abs(first[0] - last[0]) > .1 else 1
    sign = 1 if last[2 * axis] > first[2 * axis] else -1
    step = first[2 * axis + 1] - first[2 * axis]
    rise = (top[last] - top[first]) / (len(top) - 1)
    if rise < 1 or step < 1:
        raise ValueError("No straight ascent.")
    for i, box in enumerate(ordered):
        if (abs(top[box] - top[first] - i * rise) > .1 or any(
                abs(v - first[k] - (i * step * sign if k // 2 == axis else 0)) > .1
                for k, v in enumerate(box))):
            raise ValueError("Unexpected gap, landing, or irregular tread.")
    return first, top[first], axis, sign, step, rise, len(top)


def measure(samples):
    """Coverage screen for straight open stairs, not a clearance or code test."""
    base = {"kind": "stair_edges", "status": "RECHECK", "frame": "owned_root_mm"}
    try:
        box, z, axis, sign, going, rise, n = _flight(samples["flats"])
        other = 1 - axis
        start = box[axis * 2 + int(sign < 0)]
        lateral = box[other * 2:other * 2 + 2]
        width = lateral[1] - lateral[0]
        if width < 300:
            raise ValueError("Need distinct stair edges.")
        edges = {}
        for k, boundary in enumerate(lateral):
            left = (sign if axis == 0 else -sign) == (1 if k else -1)
            caps, posts = [], []
            for lo, hi, pts in samples["members"]:
                if (max(abs(v[other] - boundary) for v in (lo, hi)) > min(120, width / 4) or
                        lo[other] < lateral[0] - 1 or hi[other] > lateral[1] + 1):
                    continue
                a, b = sorted(sign * (v[axis] - start) for v in (lo, hi))
                if a <= 1 and b >= n * going - 1 and len(pts) >= 8:
                    heights = [v[2] - z - sign * (v[axis] - start) * rise / going for v in pts]
                    if 300 <= min(heights) and 1 <= max(heights) - min(heights) <= 150:
                        caps.append((lo[other], hi[other], min(heights), max(heights)))
                elif 0 < b - a <= min(120, going / 2) and hi[2] - lo[2] >= 300:
                    i = int((a + b) / (2 * going))
                    if (0 <= i < n and a >= i * going - .1 and b <= (i + 1) * going + .1
                            and abs(lo[2] - (z + rise * i)) <= .1):
                        posts.append((i, (lo[other] + hi[other]) / 2, hi[2] - z - (a + b) / 2 * rise / going))
            feet = {i for i, _, _ in posts}
            joined = {i for i, offset, head in posts if any(
                near <= offset <= far and low - .1 <= head <= high + .1 for near, far, low, high in caps)}
            edges["left" if left else "right"] = {
                "full_slope": bool(caps), "supported_treads": len(feet),
                "missing_feet": [i + 1 for i in range(n) if i not in feet],
                "missing_head_contact": sorted(i + 1 for i in feet - joined),
            }
        good = all(e["full_slope"] and not e["missing_feet"] and not e["missing_head_contact"]
                   for e in edges.values())
        return dict(base, status="ALIGNED" if good else "MISALIGNED", edges=edges,
                    uphill=("+" if sign > 0 else "-") + "XY"[axis], treads=n,
                    first_nosing_mm=[[start, v, z] if axis == 0 else [v, start, z] for v in lateral],
                    going_mm=going, rise_mm=round(rise, 5),
                    scope="Both edges: cap extent, pitch and at least one post per tread by foot and head bounds. Check joints, landing and clearances separately.")
    except (TypeError, ValueError, KeyError, IndexError, OverflowError):
        return dict(base, reason="Need a complete single straight, root-axis flight with uniform rectangular treads.")
