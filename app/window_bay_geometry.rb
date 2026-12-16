# frozen_string_literal: true
# Adapts the explicit opening-boundary shell method from Local MCP for SketchUp
# Copyright 2026 zhanglinqi and contributors.
# (Apache-2.0, see vendor/local_mcp_sketchup). Geometry only, under the owned writer.

module KStudioWindowBay
  module_function

  def rectangle(x, z, width, height)
    [[x, z], [x + width, z], [x + width, z + height], [x, z + height]]
  end

  def points(loop, y)
    loop.map { |x, z| Geom::Point3d.new(x.mm, y.mm, z.mm) }
  end

  def material(model, rgb, alpha)
    name = "KStudioBay_#{rgb.join('_')}_#{alpha}"
    material = model.materials[name]
    return material if material

    material = model.materials.add(name)
    material.color = Sketchup::Color.new(*rgb)
    material.alpha = alpha
    material
  end

  def shell(builder, exterior, holes, front_y, depth)
    front = points(exterior, front_y)
    back = points(exterior.reverse, front_y + depth)
    front_holes = holes.map { |loop| points(loop.reverse, front_y) }
    back_holes = holes.map { |loop| points(loop, front_y + depth) }
    loops = [front, *front_holes]
    front_face = builder.add_face(front, holes: front_holes)
    back_face = builder.add_face(back, holes: back_holes)
    loops.each do |loop|
      loop.each_index do |i|
        a = loop[i]
        b = loop[(i + 1) % loop.length]
        builder.add_face([b, a, Geom::Point3d.new(a.x, (front_y + depth).mm, a.z),
                          Geom::Point3d.new(b.x, (front_y + depth).mm, b.z)])
      end
    end
    [front_face, back_face, loops.size]
  end

  def solid(entities, name, profiles, front_y, depth, area, finish)
    group = entities.add_group
    group.name = name
    caps = []
    group.entities.build do |builder|
      profiles.each do |outer, holes|
        caps << shell(builder, outer, holes, front_y, depth)
      end
    end
    caps.each do |front, back, count|
      unless front.loops.size == count && back.loops.size == count
        raise "#{name}: native opening loops did not match the specification"
      end
    end
    expected_volume_mm3 = area * depth
    actual_volume_mm3 = group.volume * 25.4**3
    unless group.manifold? && (actual_volume_mm3 - expected_volume_mm3).abs <= [0.1, expected_volume_mm3 * 1e-6].max
      raise "#{name}: native solid volume or edge closure did not match the specification"
    end
    group.entities.grep(Sketchup::Face).each do |face|
      face.material = finish
      face.back_material = finish
    end
    group
  end

  def build(model, part, piece, instance_name)
    unless part.entities.respond_to?(:build)
      raise 'Window bays need the SketchUp 2022+ EntitiesBuilder API; use the established wall/opening workflow on this host.'
    end

    definition = model.definitions.add("WindowBay_#{part.name}_#{instance_name}")
    width, thickness, height = piece.fetch('size')
    offset, sill, opening_width, opening_height = piece.fetch('opening')
    frame_width = piece.fetch('frame_width_mm')
    frame_depth = piece.fetch('frame_depth_mm')
    glass_depth = piece.fetch('glass_thickness_mm', 6)
    frame_y = piece.fetch('recess_mm')
    glass_width = opening_width - 2 * frame_width
    glass_height = opening_height - 2 * frame_width
    rectangles = piece.fetch('pane_rectangles', [[offset + frame_width, sill + frame_width, glass_width, glass_height]])
    pane_area = rectangles.sum { |_x, _z, w, h| w * h }
    opening_area = opening_width * opening_height
    opening = rectangle(offset, sill, opening_width, opening_height)
    panes = rectangles.map { |rect| rectangle(*rect) }

    solid(definition.entities, 'Wall', [[rectangle(0, 0, width, height), [opening]]], 0, thickness,
          width * height - opening_area, material(model, piece.fetch('color', [190, 180, 160]), 1))
    solid(definition.entities, 'Frame', [[opening, panes]], frame_y, frame_depth,
          opening_area - pane_area, material(model, piece.fetch('frame_color', [52, 57, 61]), 1))
    solid(definition.entities, 'Glass', panes.map { |pane| [pane, []] }, frame_y + (frame_depth - glass_depth) / 2.0, glass_depth,
          pane_area, material(model, piece.fetch('glass_color', [146, 182, 195]), piece.fetch('glass_alpha', 0.45)))
    instance = part.entities.add_instance(definition, Geom::Transformation.new)
    instance.name = instance_name
    instance
  end

  def stock_vertices(group, row, changes = [])
    entities = group.definition.entities
    faces = entities.grep(Sketchup::Face)
    edges = entities.grep(Sketchup::Edge)
    vertices = edges.flat_map(&:vertices).uniq
    pane = group.name == 'Glass'
    bounds = row.fetch('bounds_mm')
    if pane
      caps = row.fetch('pane_caps')
      rings = caps.take(caps.size / 2).map do |_y, x0, x1, z0, z1|
        [[x0, bounds['min'][1], z0], [x1, bounds['max'][1], z1]]
      end
    else
      openings = row.fetch('inner_loops')
      rings = [[bounds['min'], bounds['max']]]
      openings.take(openings.size / 2).each do |loop|
        lo, hi = loop.fetch('min_mm'), loop.fetch('max_mm')
        rings << [[lo[0], bounds['min'][1], lo[2]], [hi[0], bounds['max'][1], hi[2]]]
      end
    end
    n = rings.size
    unless !group.locked? && group.manifold? && faces.size == (pane ? 6 * n : 2 + 4 * n) &&
           vertices.size == 8 * n && edges.size == 12 * n &&
           entities.size == faces.size + edges.size && group.transformation.identity?
      raise 'Custom or locked bay child. Preserve it and request a separate plan.'
    end
    pending = vertices.dup
    rings.each do |lo, hi|
      limits = lo.zip(hi)
      limits[0].product(limits[1], limits[2]).each do |corner|
        delta = changes.find { |x, _shift| (x - corner[0]).abs < 0.06 }
        corner[0] += delta.last if delta
        found = pending.find do |vertex|
          vertex.position.to_a.zip(corner).all? { |v, mm| (v.to_mm - mm).abs < 0.06 }
        end
        raise 'Window boundary is not a stock rectangular prism' unless found
        pending.delete(found)
      end
    end
    raise 'Unexpected window vertices' unless pending.empty?
    vertices
  end

  # All physical paths are proved separately by the host's graph guard.
  # Compare each inspected placement as well, including any unused definition
  # references which are outside the active document hierarchy.
  def linked_placements(root, part, bay, spec)
    entries = spec.fetch('linked')
    before = spec.fetch('before')
    members = [bay]
    entries.each do |entry|
      path = entry.fetch('path')
      raise 'Linked windows must be siblings' unless path.length == 2 && path.first == part.name
      sibling = KStudioProfessionalHelpers.named_owned_group(root, path)
      unless sibling.is_a?(Sketchup::ComponentInstance) && !sibling.locked? &&
             sibling.definition == bay.definition && sibling.persistent_id == entry.fetch('pid')
        raise 'Linked window changed or locked. Inspect the full set again.'
      end
      world = root.transformation * part.transformation * sibling.transformation
      current = JSON.parse(JSON.generate(inspect_bay(sibling, world)))
      unless current == before.merge('origin_world_mm' => entry.fetch('origin_world_mm'))
        raise 'Linked window moved or changed since inspection'
      end
      members << sibling
    end
    ids = members.map(&:persistent_id).sort
    unless ids.uniq == ids && ids == bay.definition.instances.map(&:persistent_id).sort
      raise 'Not all linked occurrences were confirmed'
    end
    members.map { |item| [item, item.transformation.to_a] }
  end

  def resize_width(root, spec)
    path = spec.fetch('path')
    part = KStudioProfessionalHelpers.named_owned_group(root, path.take(1), true)
    bay = KStudioProfessionalHelpers.named_owned_group(root, path)
    unless part.is_a?(Sketchup::Group) && bay.is_a?(Sketchup::ComponentInstance) &&
           !bay.locked? && bay.persistent_id == spec['pid']
      raise 'Window target changed or locked. Inspect the exact bay again.'
    end
    world = root.transformation * part.transformation * bay.transformation
    axes = [world.xaxis, world.yaxis, world.zaxis]
    unless axes.all? { |a| (a.length - 1).abs < 1e-6 } && axes[0].cross(axes[1]).dot(axes[2]) > 1 - 1e-6
      raise 'Scaled, mirrored or skewed bay. Preserve the existing geometry.'
    end
    before = spec.fetch('before')
    unless JSON.parse(JSON.generate(inspect_bay(bay, world))) == before &&
           bay.definition.entities.size == 3 && bay.definition.entities.grep(Sketchup::Group).size == 3
      raise 'Window or siblings changed since inspection. Do not rebuild the part.'
    end
    rows = before.fetch('parts')
    old_pose = bay.transformation.to_a
    frame = rows.fetch('Frame').fetch('bounds_mm')
    shifts = spec.fetch('shift_mm')
    jambs = [[frame['min'][0], shifts[0]], [frame['max'][0], shifts[1]]]
    glazing = spec.fetch('pane_shifts_mm')
    changes = {'Wall' => jambs, 'Frame' => jambs + glazing, 'Glass' => glazing}
    placements = []
    if spec.key?('linked')
      placements = linked_placements(root, part, bay, spec)
    else
      # A single exception must first stop sharing the outer definition.
      bay.make_unique
      raise 'Could not isolate the requested window' unless bay.definition.instances.length == 1
    end
    bay.definition.entities.grep(Sketchup::Group).each do |group|
      raise 'Locked bay child' if group.locked?
      group.make_unique
      raise 'Window solid remains shared' unless group.definition.instances.length == 1
      row = rows.fetch(group.name)
      vertices = stock_vertices(group, row)
      moves = {}
      changes.fetch(group.name).each do |plane, shift|
        selected = vertices.select { |v| (v.position.x.to_mm - plane).abs < 0.06 }
        raise 'Ambiguous bay side' if selected.empty? || selected.length % 4 != 0
        next if shift.abs < 1e-8
        selected.each do |v|
          raise 'Overlapping bay vertex sets' if moves.key?(v)
          moves[v] = Geom::Vector3d.new(shift.mm, 0, 0)
        end
      end
      raise 'Empty width edit' if moves.empty?
      group.definition.entities.transform_by_vectors(moves.keys, moves.values)
    end
    after = JSON.parse(JSON.generate(inspect_bay(bay, world)))
    unless placements.empty?
      unless bay.definition.persistent_id == before['definition_pid'] &&
             bay.definition.instances.length == placements.size &&
             placements.all? { |item, pose| item.valid? && item.definition == bay.definition && item.transformation.to_a == pose }
        raise 'Linked window placement or definition changed during edit'
      end
    end
    unless bay.transformation.to_a == old_pose && bay.persistent_id == spec['pid'] &&
           (after['parts']['Frame']['bounds_mm']['size'][0] - spec['width_mm']).abs < 0.11
      raise 'Window position or width did not verify'
    end
    bay.definition.entities.grep(Sketchup::Group).each do |group|
      expected = rows.fetch(group.name)
      # Independently check all local XYZ corners including reveal, sill and
      # the unchanged outer wall. Failure aborts the enclosing transaction.
      stock_vertices(group, expected, changes.fetch(group.name))
    end
    true
  end

  # Resolve both paths under the same native document/owned revision guard.
  # Use the existing stock vertex test without moving or unlocking anything.
  def joint_sample(root, path)
    world = Geom::Transformation.new
    (0..path.length).each do |i|
      world *= KStudioProfessionalHelpers.named_owned_group(root, path.take(i)).transformation
    end
    bay = KStudioProfessionalHelpers.named_owned_group(root, path)
    sample = inspect_bay(bay, world)
    wall = bay.definition.entities.grep(Sketchup::Group).find { |g| g.name == 'Wall' }
    stock = begin
      stock_vertices(wall, JSON.parse(JSON.generate(sample[:parts]['Wall'])))
      wall.entities.grep(Sketchup::Face).all? do |f|
        f.normal.to_a.any? { |v| (v.abs - 1.0).abs < 1e-10 }
      end
    rescue RuntimeError
      false
    end
    {path: path, persistent_id: bay.persistent_id, stock_wall: stock, window_bay: sample}
  end

  # Inspect current native faces rather than trusting the construction inputs.
  # Dimensions are in the bay's definition axes. The caller reports the current
  # revision and accumulated pose separately for rotated or transformed bays.
  def inspect_bay(bay, world)
    entries = bay.definition.entities
    groups = %w[Wall Frame Glass].map do |name|
      matches = entries.grep(Sketchup::Group).select { |group| group.name == name }
      raise "Expected one native #{name} group inside the bay" unless matches.length == 1
      matches.first
    end
    values = groups.to_h do |group|
      faces = group.entities.grep(Sketchup::Face)
      raise 'Empty or oversized window bay child' unless faces.length.between?(1, 96)
      frame_pose = group.transformation
      corners = faces.flat_map { |face| face.vertices.map { |v| frame_pose * v.position } }
      bounds = Geom::BoundingBox.new
      bounds.add(corners)
      inner_loops = faces.flat_map do |face|
        face.loops.reject(&:outer?).map do |loop|
          points = loop.vertices.map { |vertex| (frame_pose * vertex.position).to_a.map(&:to_mm) }
          ranges = (0..2).map { |i| points.map { |point| point[i] }.minmax }
          {min_mm: ranges.map { |a, _b| a.round(2) }, max_mm: ranges.map { |_a, b| b.round(2) }}
        end
      end
      depths = faces.filter_map do |face|
        front = face.vertices.map { |vertex| (frame_pose * vertex.position).y.to_mm }
        front.first.round(2) if front.max - front.min < 0.05
      end.uniq.sort
      info = {bounds_mm: KStudioStultusBounds.bounds_mm(bounds), manifold: group.manifold?,
              inner_loops: inner_loops.sort_by { |loop| loop[:min_mm].values_at(1, 0, 2) }, depth_planes_mm: depths}
      if group.name == 'Glass'
        # Both glass caps must independently agree with each clear frame opening.
        info[:pane_caps] = faces.filter_map do |face|
          pts = face.vertices.map { |v| (frame_pose * v.position).to_a.map(&:to_mm) }
          yr = pts.map { |p| p[1] }.minmax
          next unless yr[1] - yr[0] < 0.05
          [yr[0], *pts.map(&:first).minmax, *pts.map(&:last).minmax].map { |n| n.round(2) }
        end.sort
      end
      [group.name, info]
    end
    origin = world * Geom::Point3d.new
    {status: 'MEASURED', units: 'mm', reference_frame: 'bay_definition_local',
     origin_world_mm: KStudioStultusBounds.pt_mm(origin),
     axes_in_world: [world.xaxis, world.yaxis, world.zaxis].map { |axis| axis.to_a.map { |v| v.round(6) } },
     definition_pid: bay.definition.persistent_id, definition_instances: bay.definition.instances.length,
     parts: values}
  end
end
