"""Audit a straight flight, including the profile below and both edges uphill."""
from __future__ import annotations

import math


def validate_paths(flight, rails):
    if not isinstance(rails, list) or not 1 <= len(rails) <= 4:
        raise ValueError("Provide one to four exact guard, parapet or wall paths for one flight.")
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


def folded_profiles(piece, vector, number):
    """One closed, stepped underside. Adjacent treads must share a positive web."""
    x, y, z = vector(piece["origin"], "first nosing")
    n = piece["treads"]
    if type(n) is not int or not 2 <= n <= 31:
        raise ValueError("Use 2..31 actual treads without the landing.")
    rise, step, width, depth, foot = [number(piece[k], k) for k in (
        "rise_mm", "going_mm", "width_mm", "flight_thickness_mm", "base_z_mm")]
    if not (20 <= rise <= 400 and 100 <= step <= 800 and 300 <= width <= 10000
            and rise + 5 <= depth <= rise + 500 and z - depth <= foot <= z - rise):
        raise ValueError("Check flight depth, first underside and the overlap at each riser.")
    upper, lower = [], []
    for i in range(n):
        high = z + i * rise
        low = high - depth if i else foot
        for u in (x + i * step, x + (i + 1) * step):
            upper.append((u, high))
            lower.append((u, low))
    ring = upper + lower[::-1]
    return {"Flight": [[vector([u, v, h], "stepped section") for u, h in ring]
                       for v in (y, y + width)]}


# Read physical faces, including nested instances. Coordinates use the owned
# root's axes so a new sibling part can use them without double-transforming.
INSPECT = r'''
samples = {flats: [], members: [], profiles: [], topology_recheck: []}
walk_budget = 800
walk_stair = lambda do |node, tr, path_index, depth|
  walk_budget -= 1
  raise 'Stair subtree over limit' if walk_budget < 0 || depth > 8
  if node.hidden? || !node.layer.visible?
    samples[:topology_recheck] |= [path_index]
    next
  end
  entities = node.definition.entities
  raise 'Select a single flight or rail' if entities.size > 2000
  faces = entities.grep(Sketchup::Face)
  unless faces.empty?
    visible = faces.reject { |f| f.hidden? || !f.layer.visible? }
    closed = node.manifold? && visible.size == faces.size
    # Legacy push/pull stairs can have internal faces. Keep measurable faces for
    # diagnosis, but never let partial geometry certify the flight or a guard.
    samples[:topology_recheck] |= [path_index] unless closed
    xyz = lambda { |v| (tr * v.position).to_a.map { |n| n.to_mm.round(4) } }
    if path_index == 0
      visible.each do |face|
        pts = face.outer_loop.vertices.map { |v| xyz.call(v) }
        zs = pts.transpose.last
        next if zs.max - zs.min > 0.01
        if face.loops.length != 1 || pts.size != 4
          samples[:topology_recheck] |= [path_index]
          next
        end
        samples[:flats] << pts
        raise 'Too many stair faces' if samples[:flats].size > 128
      end
    else
      vertices = visible.flat_map(&:vertices).uniq
      next if vertices.empty?
      raise 'Guard detail over limit' if vertices.length > 128 || samples[:members].size >= 400
      pts = vertices.map { |v| xyz.call(v) }
      lo, hi = pts.transpose.map(&:minmax).transpose
      # Long members need end faces for the slope; slender bars need foot and head bounds.
      long = hi[0]-lo[0] > 120 || hi[1]-lo[1] > 120
      samples[:members] << [lo, hi, long ? pts : []] if closed
      if long && hi[2]-lo[2] >= 300
        visible.each do |f|
          next unless f.loops.length == 1 && f.vertices.size == 4
          side = f.outer_loop.vertices.map { |v| xyz.call(v) }
          next unless [0,1].any? { |i| side.map { |p| p[i] }.uniq.size == 1 }
          low, high = side.map { |p| p[2] }.minmax
          next if high - low < 300
          raise 'Too many guard profiles' if samples[:profiles].size >= 256
          samples[:profiles] << [path_index, walk_budget, side]
        end
      end
    end
  end
  entities.each do |child|
    if child.is_a?(Sketchup::Group) || child.is_a?(Sketchup::ComponentInstance)
      walk_stair.call(child, tr * child.transformation, path_index, depth + 1)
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
  walk_stair.call(node, tr, index, 0)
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


def _underside(flats, axis, sign, start, lateral, z, going, rise, n):
    """Compare horizontal faces at each complete tread footprint, never a bounding box."""
    levels = [[] for _ in range(n)]
    for face in flats:
        across = [p[1-axis] for p in face]
        runs = [sign * (p[axis]-start) for p in face]
        i = round(min(runs) / going)
        if (0 <= i < n and abs(min(runs)-i*going) <= .1 and abs(max(runs)-(i+1)*going) <= .1
                and abs(min(across)-lateral[0]) <= .1 and abs(max(across)-lateral[1]) <= .1
                and max(p[2] for p in face) < z + i*rise - .1):
            levels[i].append(min(p[2] for p in face))
    if not all(len(row) == 1 for row in levels):
        return {"kind": "unresolved", "paired_treads": sum(len(row) == 1 for row in levels)}
    floor = [row[0] for row in levels]
    kind = "irregular"
    if max(floor) - min(floor) <= .1:
        kind = "level_base"
    elif all(a < b < z + i*rise - .1 for i, (a,b) in enumerate(zip(floor, floor[1:]))):
        kind = "stepped"
    return {"kind":kind, "paired_treads":n, "base_range_mm":[min(floor), max(floor)],
            "last_depth_mm":round(z + (n-1)*rise - floor[-1], 4)}


def _side_profiles(faces, axis, sign, start, boundary, outward, z, going, rise, n):
    # A panel requires two matching vertical quads of the SAME native member.
    # Look along the whole ascent. A return flight or a landing isn't a match.
    pairs = {}
    for path, member, face in faces:
        offsets = {outward * (p[1-axis] - boundary) for p in face}
        if len(offsets) != 1 or len(face) != 4:
            continue
        (offset,) = offsets
        if not -.1 <= offset <= 650:
            continue
        profile = tuple(sorted((sign*(p[axis]-start), p[2]) for p in face))
        (a, low), (a1, high), (b, end_low), (b1, end_high) = profile
        if (a != a1 or b != b1 or a > .1 or b < n*going - .1
                or min(high-low, end_high-end_low) < 300):
            continue
        pairs.setdefault((path,member,profile), set()).add(offset)
    found = []
    for (path, _, profile), offsets in pairs.items():
        if len(offsets) != 2 or min(offsets) > 100 or max(offsets)-min(offsets) < 1:
            continue
        (a, low), (_, high), (b, end_low), (_, end_high) = profile
        delta = (end_low-low)/(b-a)
        if abs(delta-(end_high-high)/(b-a))*(b-a) > .1:
            continue
        # Check both ends on every tread. The sloping bottom must never float.
        spans = [(i*going-a, z+i*rise) for i in range(n)]
        if any(low + max(u*delta,(u+going)*delta) > h+.1 or
               high + min(u*delta,(u+going)*delta) < h+300 for u,h in spans):
            continue
        if abs(delta * n*going - n*rise) <= .1:
            kind = "sloping_panel"
        elif abs(delta * n*going) <= .1:
            kind = "adjacent_wall"
        else:
            continue
        found.append({"kind":kind, "path_index":path, "side_gap_mm":round(min(offsets),4),
                      "thickness_mm":round(max(offsets)-min(offsets),4),
                      "vertical_span_mm":round(high-low,4)})
    return found


def measure(samples):
    """Read geometry conservatively. Paired side faces alone never certify a guard."""
    base = {"kind": "stair_edges", "status": "RECHECK", "frame": "owned_root_mm"}
    try:
        box, z, axis, sign, going, rise, n = _flight(samples["flats"])
        other = 1 - axis
        start = box[axis * 2 + int(sign < 0)]
        lateral = box[other * 2:other * 2 + 2]
        width = lateral[1] - lateral[0]
        if width < 300:
            raise ValueError("Need distinct stair edges.")
        underside = _underside(samples["flats"], axis, sign, start, lateral, z, going, rise, n)
        uncertain = samples.get("topology_recheck", [])
        mixed = bool(uncertain)
        edges = {}
        for k, boundary in enumerate(lateral):
            left = (sign if axis == 0 else -sign) == (1 if k else -1)
            side = "left" if left else "right"
            panels = _side_profiles(samples.get("profiles", []), axis, sign, start, boundary,
                                    1 if k else -1, z, going, rise, n)
            if panels:
                mixed = True
                edges[side] = {"evidence":"paired_side_faces", "profiles":panels,
                               "post_check":"not_applicable"}
                continue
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
            edges[side] = {
                "evidence": "rail_members" if caps or posts else "no_full_side_evidence",
                "full_slope": bool(caps), "supported_treads": len(feet),
                "missing_feet": [i + 1 for i in range(n) if i not in feet],
                "missing_head_contact": sorted(i + 1 for i in feet - joined),
            }
        if mixed:
            for edge in edges.values():
                if edge["evidence"] == "no_full_side_evidence":
                    edge.clear()
                    edge.update(evidence="no_full_side_evidence", post_check="unverified")
        good = all(e.get("full_slope") and not e["missing_feet"] and not e["missing_head_contact"]
                   for e in edges.values())
        status = "RECHECK" if mixed else "ALIGNED" if good else "MISALIGNED"
        return dict(base, status=status, edges=edges, underside=underside,
                    topology_recheck=uncertain,
                    uphill=("+" if sign > 0 else "-") + "XY"[axis], treads=n,
                    first_nosing_mm=[[start, v, z] if axis == 0 else [v, start, z] for v in lateral],
                    going_mm=going, rise_mm=round(rise, 5),
                    scope=("Path 0 = flight, 1.. = guard paths. Verify open sides, soffit, joints and clearances "
                           "against source. Paired side faces or unresolved topology need review. "
                           "Never infer missing posts on a wall or parapet from an incomplete scan."))
    except (TypeError, ValueError, KeyError, IndexError, OverflowError):
        return dict(base, reason="Need a complete single straight, root-axis flight with uniform rectangular treads.")
