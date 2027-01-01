-- Reusable unattended Factorio acceptance scenario.
-- The Python launcher stages this file as scenarios/fcc/control.lua and writes
-- scenario-local fixture.lua containing one JSON payload.

local module = require("fixture")
local attach_final_probes
local fixture
local surface
local player
local STATUS_NO_POWER
local STATUS_NOT_PLUGGED

local state = {
  rows = {},
  start_tick = nil,
  finished = false,
  live = {},
  by_number = {},
  power_units = {},
  power_entities = {},
  expected_live = {},
  ports = {},
  port_order = {},
  probe_specs = {},
  actions_by_tick = {},
  deadline = 0,
  record_rows = 0,
  stop_count = 0,
  driven_values = {},
}

local function trace_filename()
  return fixture.run_id .. ".trace.json"
end

local function record_filename()
  return fixture.run_id .. ".record.json"
end

local function expected_row_count(complete)
  if fixture.early_finish and complete then
    return #state.rows
  end
  return fixture.record_rows
end

local function write_trace(complete, diagnostics)
  local trace = {
    schema = fixture.schema,
    case = fixture.case,
    run_id = fixture.run_id,
    engine_version = fixture.engine_version,
    complete = complete,
    expected_rows = expected_row_count(complete),
    diagnostics = diagnostics or {},
    rows = state.rows,
  }
  helpers.write_file(trace_filename(), helpers.table_to_json(trace))
end

local function write_record(status, diagnostics, complete)
  local world_seed = "unknown"
  if surface then
    local ok, value = pcall(function()
      return surface.map_gen_settings.seed
    end)
    if ok and value ~= nil then
      world_seed = value
    end
  end
  local record = {
    schema = fixture.schema,
    case = fixture.case,
    run_id = fixture.run_id,
    engine_version = fixture.engine_version,
    status = status,
    expected_rows = expected_row_count(complete),
    observed_rows = #state.rows,
    diagnostics = diagnostics or {},
    trace_file = trace_filename(),
    complete = complete and true or false,
    finished_tick = game.tick,
    seed = world_seed,
    mods = script.active_mods,
  }
  helpers.write_file(record_filename(), helpers.table_to_json(record))
end

local function stop_handlers()
  script.on_nth_tick(1, nil)
  script.on_nth_tick(2, nil)
end

local function fail(message)
  if state.finished then
    return
  end
  state.finished = true
  stop_handlers()
  attach_final_probes()
  local diagnostics = {tostring(message)}
  write_trace(false, diagnostics)
  write_record("failed", diagnostics, false)
  script.finish_test(false)
end

local function normalise_quality(value)
  if value == nil then
    return "normal"
  end
  if type(value) == "table" then
    return tostring(value.name or "normal")
  end
  return tostring(value)
end

local function read_signals(network)
  local result = {}
  if not network then
    return result
  end
  local signals = network.signals
  if not signals then
    return result
  end
  for _, entry in ipairs(signals) do
    local signal = entry.signal
    if signal then
      local signal_type = signal.type
      if signal_type == nil then
        signal_type = "item"
      end
      table.insert(result, {
        type = tostring(signal_type),
        name = tostring(signal.name),
        quality = normalise_quality(signal.quality),
        count = entry.count,
      })
    end
  end
  table.sort(result, function(a, b)
    local ka = a.type .. ":" .. a.name .. ":" .. a.quality
    local kb = b.type .. ":" .. b.name .. ":" .. b.quality
    return ka < kb
  end)
  return result
end

local function connector_id(port)
  return port.connector
end

local function read_port(port)
  local entity = state.by_number[port.entity]
  if not entity then
    return { connector_present = false, connected = false, signals = {} }
  end
  local wire_id = connector_id(port)
  local ok, connector = pcall(function()
    return entity.get_wire_connector(wire_id, false)
  end)
  if not ok or not connector then
    return { connector_present = false, connected = false, signals = {} }
  end
  local ok2, network = pcall(function()
    return entity.get_circuit_network(wire_id)
  end)
  if not ok2 or not network then
    return { connector_present = true, connected = false, signals = {} }
  end
  return {
    connector_present = true,
    connected = true,
    signals = read_signals(network),
  }
end

local function to_unsigned_count(count)
  if count < 0 then
    return count + 4294967296
  end
  return count
end

local function set_input_value(port, value)
  local entity = state.by_number[port.entity]
  if not entity then
    error("input port " .. port.name .. " entity is missing")
  end
  local behavior = entity.get_or_create_control_behavior()
  local section = behavior.get_section(1)
  if not section then
    section = behavior.add_section()
  end
  local filters = {}
  local function add_filter(kind, name, quality, count)
    if count == nil or count == 0 then
      return
    end
    if type(count) ~= "number" then
      error("input count must be numeric for " .. port.name)
    end
    filters[#filters + 1] = {
      value = { type = kind, name = name, quality = quality or "normal" },
      min = count,
      max = to_unsigned_count(count),
    }
  end
  if port.signal then
    add_filter(port.signal.kind, port.signal.name, port.signal.quality, tonumber(value) or 0)
  else
    if value == nil then
      value = {}
    end
    for key, count in pairs(value) do
      local kind, name, quality = string.match(key, "^([^:]+):([^:]+):([^:]+)$")
      if not kind then
        error("invalid vector signal key " .. tostring(key))
      end
      add_filter(kind, name, quality, count)
    end
    table.sort(filters, function(a, b)
      local ka = a.value.type .. ":" .. a.value.name .. ":" .. a.value.quality
      local kb = b.value.type .. ":" .. b.value.name .. ":" .. b.value.quality
      return ka < kb
    end)
  end
  section.filters = filters
end

local function entity_description(entity)
  local ok, value = pcall(function()
    return entity.combinator_description
  end)
  if ok and value ~= nil then
    return value
  end
  ok, value = pcall(function()
    return entity.player_description
  end)
  if ok and value ~= nil then
    return value
  end
  return nil
end

local function entity_name(entity)
  if entity.name == "entity-ghost" then
    return entity.ghost_name
  end
  return entity.name
end

local function entity_info(entity)
  return {
    entity = entity,
    name = entity_name(entity),
    x = entity.position.x,
    y = entity.position.y,
    direction = entity.direction or 0,
    description = entity_description(entity),
  }
end

local function box_of(actual)
  local entity = actual.entity
  local ok, box = pcall(function()
    return entity.bounding_box
  end)
  if ok and box then
    return {
      left = box.left_top.x,
      top = box.left_top.y,
      right = box.right_bottom.x,
      bottom = box.right_bottom.y,
    }
  end
  return {
    left = actual.x - 0.5,
    top = actual.y - 0.5,
    right = actual.x + 0.5,
    bottom = actual.y + 0.5,
  }
end

local function overlaps_any(cx, cy, half, boxes)
  for _, box in ipairs(boxes) do
    if cx + half > box.left and cx - half < box.right and cy + half > box.top and cy - half < box.bottom then
      return true
    end
  end
  return false
end

local function is_combinator_like(name)
  return name == "constant-combinator"
    or name == "arithmetic-combinator"
    or name == "decider-combinator"
    or name == "selector-combinator"
end

local function entity_matches(exp, act)
  if exp.name ~= act.name or exp.direction ~= act.direction then
    return false
  end
  if is_combinator_like(exp.name) then
    return exp.description == act.description
  end
  return true
end

local function match_entities(expected, actual, label)
  if #actual ~= #expected then
    return nil, string.format("%s entity count %d != expected %d", label, #actual, #expected)
  end
  local candidates = {}
  local seen = {}
  for _, exp in ipairs(expected) do
    for _, act in ipairs(actual) do
      if entity_matches(exp, act) then
        local dx = act.x - exp.x
        local dy = act.y - exp.y
        local key = string.format("%.4f:%.4f", dx, dy)
        if not seen[key] then
          seen[key] = true
          table.insert(candidates, { dx = dx, dy = dy })
        end
      end
    end
  end
  local valid = {}
  for _, delta in ipairs(candidates) do
    local mapped = {}
    local used = {}
    local ok = true
    for i, exp in ipairs(expected) do
      local found = nil
      for j, act in ipairs(actual) do
        if not used[j]
          and entity_matches(exp, act)
          and math.abs(act.x - (exp.x + delta.dx)) < 1e-4
          and math.abs(act.y - (exp.y + delta.dy)) < 1e-4 then
          found = j
          break
        end
      end
      if not found then
        ok = false
        break
      end
      used[found] = true
      mapped[i] = found
    end
    if ok then
      table.insert(valid, { delta = delta, mapped = mapped })
    end
  end
  if #valid == 0 then
    local parts = {}
    for i, exp in ipairs(expected) do
      local act = actual[i]
      table.insert(parts, string.format("exp[%d]=%s/%s/%s/(%.1f,%.1f) act=%s", i, tostring(exp.name), tostring(exp.direction), tostring(exp.description), exp.x, exp.y, act and string.format("%s/%s/%s/(%.1f,%.1f)", tostring(act.name), tostring(act.direction), tostring(act.description), act.x, act.y) or "nil"))
      if i >= 6 then break end
    end
    return nil, label .. " has no translation-consistent bijection: " .. table.concat(parts, " | ")
  end
  if #valid > 1 then
    return nil, string.format("%s has %d ambiguous translations", label, #valid)
  end
  return valid[1], nil
end

local function expected_metadata()
  local result = {}
  for _, item in ipairs(fixture.entities) do
    table.insert(result, {
      number = item.entity_number,
      name = item.name,
      x = item.position.x,
      y = item.position.y,
      direction = item.direction or 0,
      description = item.description,
    })
  end
  return result
end

local function place_power(ghost_infos, occupied)
  if not fixture.power then
    return true, nil
  end
  local min_x, max_x = math.huge, -math.huge
  local min_y, max_y = math.huge, -math.huge
  for _, info in ipairs(ghost_infos) do
    local box = box_of(info)
    min_x = math.min(min_x, box.left)
    max_x = math.max(max_x, box.right)
    min_y = math.min(min_y, box.top)
    max_y = math.max(max_y, box.bottom)
  end
  local remaining = {}
  for i = 1, #ghost_infos do
    remaining[i] = true
  end
  local remaining_count = #ghost_infos
  local supply_radius = 8.5
  local blocked_sites = {}
  local function covers(entity_info, cx, cy)
    return math.abs(entity_info.x - cx) <= supply_radius
      and math.abs(entity_info.y - cy) <= supply_radius
  end
  local function free_at(cx, cy, half)
    if blocked_sites[string.format("%.2f:%.2f", cx, cy)] then
      return false
    end
    if overlaps_any(cx, cy, half + 0.3, occupied) then
      return false
    end
    local ok, can = pcall(function()
      return surface.can_place_entity({
        name = "substation",
        position = { x = cx, y = cy },
        force = player.force,
      })
    end)
    return ok and can == true
  end
  local function free_eie(cx, cy)
    if overlaps_any(cx, cy, 1.5 + 0.3, occupied) then
      return false
    end
    local ok, can = pcall(function()
      return surface.can_place_entity({
        name = "electric-energy-interface",
        position = { x = cx, y = cy },
        force = player.force,
      })
    end)
    return ok and can == true
  end
  local start_x = math.floor(min_x) - 10
  local end_x = math.ceil(max_x) + 10
  local start_y = math.floor(min_y) - 10
  local end_y = math.ceil(max_y) + 10
  local guard = 0
  while remaining_count > 0 do
    guard = guard + 1
    if guard > #ghost_infos + 120 then
      return false, "power placement greedy guard exceeded"
    end
    local best = nil
    local best_score = 0
    for x = start_x, end_x do
      for y = start_y, end_y do
        for _, offset in ipairs({ 0.0, 0.5 }) do
          local cx = x + offset
          local cy = y + offset
          if free_at(cx, cy, 1.0) then
            local score = 0
            for i, info in ipairs(ghost_infos) do
              if remaining[i] and covers(info, cx, cy) then
                score = score + 1
              end
            end
            if score > best_score then
              best_score = score
              best = { x = cx, y = cy }
            end
          end
        end
      end
    end
    if not best or best_score == 0 then
      return false, "no free substation placement covers remaining entities"
    end
    local substation = surface.create_entity({
      name = "substation",
      position = { x = best.x, y = best.y },
      force = player.force,
    })
    if not substation then
      return false, "failed to create substation"
    end
    state.power_units[substation.unit_number] = true
    table.insert(state.power_entities, substation)
    table.insert(occupied, box_of(entity_info(substation)))
    local eie = nil
    local offsets = {}
    for dx = -16, 16, 0.5 do
      for dy = -16, 16, 0.5 do
        table.insert(offsets, { dx = dx, dy = dy })
      end
    end
    table.sort(offsets, function(a, b)
      local da = a.dx * a.dx + a.dy * a.dy
      local db = b.dx * b.dx + b.dy * b.dy
      return da < db
    end)
    for _, offset in ipairs(offsets) do
      local ex = best.x + offset.dx
      local ey = best.y + offset.dy
      if free_eie(ex, ey) then
        eie = surface.create_entity({
          name = "electric-energy-interface",
          position = { x = ex, y = ey },
          force = player.force,
        })
        if eie then
          break
        end
      end
    end
    if not eie then
      -- This site is too dense for an adjacent power source. Try another candidate
      -- substation instead of failing the whole blueprint.
      local unit_number = substation.unit_number
      substation.destroy()
      state.power_units[unit_number] = nil
      table.remove(state.power_entities)
      table.remove(occupied)
      blocked_sites[string.format("%.2f:%.2f", best.x, best.y)] = true
    else
      state.power_units[eie.unit_number] = true
      table.insert(state.power_entities, eie)
      table.insert(occupied, box_of(entity_info(eie)))
      for i, info in ipairs(ghost_infos) do
        if remaining[i] and covers(info, best.x, best.y) then
          remaining[i] = false
          remaining_count = remaining_count - 1
        end
      end
    end
  end
  return true, nil
end

local function verify_wires()
  local actual = {}
  local expected = {}
  for number, entity in pairs(state.by_number) do
    local name = entity_name(entity)
    local ids = { 1, 2 }
    if name == "arithmetic-combinator" or name == "decider-combinator" or name == "selector-combinator" then
      ids = { 1, 2, 3, 4 }
    end
    for _, id in ipairs(ids) do
      local ok, connector = pcall(function()
        return entity.get_wire_connector(id, false)
      end)
      if ok and connector then
        for _, connection in ipairs(connector.connections) do
          local target = connection.target
          local owner = target and target.owner
          if owner then
            local a1, a2 = entity.unit_number, owner.unit_number
            local b1, b2 = id, target.wire_connector_id
            if a1 > a2 or (a1 == a2 and b1 > b2) then
              a1, a2 = a2, a1
              b1, b2 = b2, b1
            end
            actual[string.format("%d:%d|%d:%d", a1, b1, a2, b2)] = true
          end
        end
      end
    end
  end
  for _, wire in ipairs(fixture.wires) do
    local a = state.by_number[wire[1]]
    local b = state.by_number[wire[3]]
    if not a or not b then
      return false, "wire references an unmapped blueprint entity"
    end
    local a1, a2 = a.unit_number, b.unit_number
    local b1, b2 = wire[2], wire[4]
    if a1 > a2 or (a1 == a2 and b1 > b2) then
      a1, a2 = a2, a1
      b1, b2 = b2, b1
    end
    expected[string.format("%d:%d|%d:%d", a1, b1, a2, b2)] = true
  end
  local missing = {}
  local extra = {}
  for key in pairs(expected) do
    if not actual[key] then
      table.insert(missing, key)
    end
  end
  for key in pairs(actual) do
    if not expected[key] then
      table.insert(extra, key)
    end
  end
  if #missing > 0 or #extra > 0 then
    table.sort(missing)
    table.sort(extra)
    return false, string.format(
      "live wire mismatch: missing=%d (%s) extra=%d (%s)",
      #missing,
      table.concat(missing, ",", 1, math.min(#missing, 4)),
      #extra,
      table.concat(extra, ",", 1, math.min(#extra, 4))
    )
  end
  return true, nil
end

local function encode_probe_value(value)
  if value == nil then
    return "<nil>"
  end
  local value_type = type(value)
  if value_type == "number" or value_type == "string" or value_type == "boolean" then
    return value
  end
  if value_type == "table" then
    local ok, name = pcall(function()
      return value.name
    end)
    if ok and name ~= nil then
      return tostring(name)
    end
    return helpers.table_to_json(value)
  end
  local ok, name = pcall(function()
    return value.name
  end)
  if ok and name ~= nil then
    return tostring(name)
  end
  return tostring(value)
end

local function read_probe(spec)
  local entity = state.by_number[spec.entity]
  if not entity then
    return { error = "missing entity" }
  end
  local result = { fields = {}, inventories = {} }
  for _, field in ipairs(spec.fields or {}) do
    if field == "recipe" then
      local ok, recipe = pcall(function()
        return entity.get_recipe()
      end)
      if ok then
        if recipe then
          result.fields[field] = tostring(recipe.name)
        else
          result.fields[field] = "<nil>"
        end
      else
        result.fields[field] = "<error>"
      end
    elseif field == "ground_items" then
      local counts = {}
      for _, entity in ipairs(surface.find_entities_filtered({ name = "item-on-ground" })) do
        local ok_stack, stack = pcall(function()
          return entity.stack
        end)
        if ok_stack and stack then
          local ok_valid, valid = pcall(function()
            return stack.valid
          end)
          if ok_valid and valid then
            local ok_name, name = pcall(function()
              return stack.name
            end)
            local ok_count, count = pcall(function()
              return stack.count
            end)
            if ok_name and ok_count and name and count and count > 0 then
              counts[name] = (counts[name] or 0) + count
            end
          end
        end
      end
      result.fields[field] = counts
    elseif field == "logistic_robot_cargo" then
      local counts = {}
      for _, robot in ipairs(surface.find_entities_filtered({
        name = { "logistic-robot", "construction-robot" },
      })) do
        local ok_stack, stack = pcall(function()
          return robot.held_stack
        end)
        if ok_stack and stack then
          local ok_valid, valid = pcall(function()
            return stack.valid
          end)
          if ok_valid and valid then
            local ok_name, name = pcall(function()
              return stack.name
            end)
            local ok_count, count = pcall(function()
              return stack.count
            end)
            if ok_name and ok_count and name and count and count > 0 then
              counts[name] = (counts[name] or 0) + count
            end
          end
        end
      end
      result.fields[field] = counts
    elseif field == "held_stack" then
      local ok, stack = pcall(function()
        return entity.held_stack
      end)
      if ok and stack then
        local ok_valid, valid = pcall(function()
          return stack.valid
        end)
        if ok_valid and valid then
          local ok_read, name = pcall(function()
            return stack.name
          end)
          local ok_count, count = pcall(function()
            return stack.count
          end)
          if ok_read and ok_count and name and count and count > 0 then
            result.fields[field] = { name = name, count = count }
          else
            result.fields[field] = {}
          end
        else
          result.fields[field] = {}
        end
      else
        result.fields[field] = "<unavailable>"
      end
    elseif field == "logistic_sections_meta" then
      local ok, points = pcall(function()
        return entity.get_logistic_point()
      end)
      local point = nil
      if ok and points then
        if type(points) == "table" then
          point = points[1]
        else
          point = points
        end
      end
      if point then
        local ok_trash, trash = pcall(function()
          return point.trash_not_requested
        end)
        local ok_buffers, buffers = pcall(function()
          return point.request_from_buffers
        end)
        result.fields[field] = {
          trash_not_requested = ok_trash and trash == true or false,
          request_from_buffers = ok_buffers and buffers == true or false,
        }
      else
        result.fields[field] = "<unavailable>"
      end
    elseif field == "logistic_sections" then
      local ok, sections = pcall(function()
        return entity.get_logistic_sections()
      end)
      if ok and sections then
        local out = {}
        for index = 1, 16 do
          local ok2, section = pcall(function()
            return sections.get_section(index)
          end)
          if not ok2 or not section then
            break
          end
          local filters = {}
          local ok3, raw_filters = pcall(function()
            return section.filters
          end)
          if ok3 and raw_filters then
            for _, filter in ipairs(raw_filters) do
              local value = filter.value
              local name = value and value.name or nil
              if not name and value and value.signal then
                name = value.signal.name
              end
              table.insert(filters, {
                name = tostring(name),
                min = filter.min,
                max = filter.max,
              })
            end
          end
          table.insert(out, {
            index = section.index,
            active = section.active,
            filters = filters,
          })
        end
        result.fields[field] = out
      else
        result.fields[field] = "<unavailable>"
      end
    else
      local ok, value = pcall(function()
        return entity[field]
      end)
      if ok then
        result.fields[field] = encode_probe_value(value)
      else
        result.fields[field] = "<error>"
      end
    end
  end
  for _, inventory_name in ipairs(spec.inventories or {}) do
    local index = defines.inventory[inventory_name]
    if index == nil then
      result.inventories[inventory_name] = { error = "unknown inventory" }
    else
      local ok, inventory = pcall(function()
        return entity.get_inventory(index)
      end)
      if ok and inventory then
        local contents = inventory.get_contents()
        local counts = {}
        for item, count in pairs(contents) do
          counts[item] = count
        end
        result.inventories[inventory_name] = counts
      else
        result.inventories[inventory_name] = { error = "missing inventory" }
      end
    end
  end
  return result
end

local function collect_probes(include_final)
  local result = {}
  for _, spec in ipairs(state.probe_specs) do
    if include_final or not spec.final_only then
      result[spec.name] = read_probe(spec)
    end
  end
  return result
end

attach_final_probes = function()
  local row = state.rows[#state.rows]
  if not row then
    return
  end
  for _, spec in ipairs(state.probe_specs) do
    if spec.final_only then
      row.probes[spec.name] = read_probe(spec)
    end
  end
end

local function check_power()
  local failures = {}
  for _, info in ipairs(state.expected_live) do
    local entity = info.entity
    if not entity.valid then
      table.insert(failures, "invalid entity " .. info.name)
    else
      local ok, status = pcall(function()
        return entity.status
      end)
      if ok and (status == STATUS_NO_POWER or status == STATUS_NOT_PLUGGED) then
        table.insert(failures, string.format("%s at (%.1f,%.1f) status=%s", info.name, info.x, info.y, tostring(status)))
      end
    end
  end
  for _, entity in ipairs(state.power_entities) do
    if entity and entity.valid and entity.name == "electric-energy-interface" then
      local ok, status = pcall(function()
        return entity.status
      end)
      if ok and (status == STATUS_NO_POWER or status == STATUS_NOT_PLUGGED) then
        table.insert(failures, "electric-energy-interface has no power")
      end
    end
  end
  return failures
end

local function run_actions(tick_index)
  local actions = state.actions_by_tick[tick_index]
  if not actions then
    return true
  end
  for _, action in ipairs(actions) do
    if action.kind == "insert_items" then
      local entity = state.by_number[action.entity]
      if not entity then
        return false, "action entity missing"
      end
      local payload = action.payload or {}
      local item = payload.item
      local count = payload.count
      local inventory_name = payload.inventory or "chest"
      local index = defines.inventory[inventory_name]
      local inventory = index and entity.get_inventory(index)
      if not inventory then
        return false, "action inventory missing: " .. tostring(inventory_name)
      end
      local inserted = inventory.insert({ name = item, count = count })
      if inserted ~= count then
        return false, string.format("inserted %s %s instead of %s", tostring(inserted), tostring(item), tostring(count))
      end
    elseif action.kind == "clear_inventory" then
      local entity = state.by_number[action.entity]
      if not entity then
        return false, "action entity missing"
      end
      local payload = action.payload or {}
      local inventory_name = payload.inventory or "chest"
      local index = defines.inventory[inventory_name]
      local inventory = index and entity.get_inventory(index)
      if not inventory then
        return false, "action inventory missing: " .. tostring(inventory_name)
      end
      inventory.clear()
    else
      return false, "unknown action kind " .. tostring(action.kind)
    end
  end
  return true
end

local function copy_value(port, value)
  if port.signal then
    return value
  end
  local copy = {}
  for key, count in pairs(value) do
    copy[key] = count
  end
  return copy
end

local function apply_drive(tick_index)
  local schedule_index = tick_index + 1
  local row = fixture.schedule[schedule_index]
  if row == nil and fixture.hold_schedule and #(fixture.schedule or {}) > 0 then
    row = fixture.schedule[#fixture.schedule]
  end
  local applied = {}
  for _, drive_name in ipairs(fixture.driven_ports or {}) do
    local port = state.ports[drive_name]
    if not port then
      error("missing driven port " .. tostring(drive_name))
    end
    local value = nil
    if row then
      value = row[drive_name]
    end
    if fixture.sparse_schedule then
      if value == nil then
        value = state.driven_values[drive_name]
      end
      if value == nil then
        if port.signal then
          value = 0
        else
          value = {}
        end
      end
      state.driven_values[drive_name] = copy_value(port, value)
    elseif value == nil then
      if port.signal then
        value = 0
      else
        value = {}
      end
    end
    set_input_value(port, value)
    applied[drive_name] = copy_value(port, value)
  end
  return applied
end

local function record_row(tick_index, tick)
  local inputs = {}
  local outputs = {}
  for _, port in ipairs(fixture.ports or {}) do
    local observation = read_port(port)
    if port.direction == "input" then
      inputs[port.name] = observation
    else
      outputs[port.name] = observation
    end
  end
  local row = {
    index = tick_index,
    tick = tick,
    inputs = inputs,
    outputs = outputs,
    probes = collect_probes(false),
  }
  if #(state.rounds or {}) > 0 then
    row.sequence = {
      round = state.round_index,
      offer = state.offer_index,
      phase = state.phase,
      round_complete = false,
    }
  end
  table.insert(state.rows, row)
  return row
end

local function finish_success()
  if state.finished then
    return
  end
  state.finished = true
  stop_handlers()
  attach_final_probes()
  local diagnostics = {}
  write_trace(true, diagnostics)
  write_record("passed", diagnostics, true)
  script.finish_test(true)
end

local function observed_scalar(row, name)
  local port = state.ports[name]
  if not port then
    return 0
  end
  local observation = row.outputs[name]
  if not observation or not port.signal then
    return 0
  end
  for _, entry in ipairs(observation.signals or {}) do
    if entry.type == port.signal.kind and entry.name == port.signal.name then
      return entry.count
    end
  end
  return 0
end

local function observed_lane(row, port_name, kind, name)
  local observation = row.outputs[port_name]
  if not observation then
    return nil
  end
  for _, entry in ipairs(observation.signals or {}) do
    if entry.type == kind and entry.name == name then
      return entry.count
    end
  end
  return 0
end

local function observed_stock_signature(row)
  local port = state.ports["stock"]
  if not port then
    return "no-stock-port"
  end
  local observation = row.outputs["stock"]
  local parts = {}
  for _, entry in ipairs((observation and observation.signals) or {}) do
    table.insert(parts, entry.type .. ":" .. entry.name .. ":" .. tostring(entry.count))
  end
  table.sort(parts)
  return table.concat(parts, ",")
end

local function drive_script_ports(request, valid, offer)
  local values = { request = request, valid = valid, offer = offer }
  local applied = {}
  for _, name in ipairs({ "request", "offer", "valid" }) do
    local port = state.ports[name]
    if not port then
      error("round script requires port " .. name)
    end
    local value = values[name]
    if value == nil then
      value = port.signal and 0 or {}
    end
    set_input_value(port, value)
    if port.signal then
      applied[name] = value
    else
      local copy = {}
      for key, count in pairs(value) do
        copy[key] = count
      end
      applied[name] = copy
    end
  end
  return applied
end

local function update_offer_script(row)
  if #(state.rounds or {}) == 0 then
    return nil
  end
  local accepted = observed_scalar(row, "accepted")
  local available = observed_scalar(row, "available")
  local finished_valid = state.ports["finished_valid"] and observed_scalar(row, "finished_valid") or 0
  local stock_signature = observed_stock_signature(row)
  local stock_ok = (state.ports["stock"] == nil) or (state.stock_signature == stock_signature)
  state.stock_signature = stock_signature
  local robots_ok = true
  if state.ports["robots"] then
    local available_logistic = observed_lane(row, "robots", "virtual", "signal-A")
    local total_logistic = observed_lane(row, "robots", "virtual", "signal-B")
    robots_ok = total_logistic ~= nil
      and total_logistic > 0
      and available_logistic == total_logistic
  end
  local quiescent = available == state.worker_count
    and accepted == 0
    and finished_valid == 0
    and stock_ok
    and robots_ok
  local applied = {}
  if state.phase == "wait_initial" or state.phase == "round_wait" then
    applied = drive_script_ports(0, 0, {})
    if quiescent then
      state.quiet_ticks = state.quiet_ticks + 1
      if state.quiet_ticks > state.round_settle_ticks then
        state.quiet_ticks = 0
        if state.phase == "round_wait" then
          row.sequence = row.sequence or {}
          row.sequence.round_complete = true
          state.round_index = state.round_index + 1
          state.offer_index = 0
        end
        if state.round_index > #state.rounds then
          state.script_done = true
          row.applied = applied
          finish_success()
          return applied
        end
        state.phase = "offer_present"
      end
    else
      state.quiet_ticks = 0
    end
  elseif state.phase == "offer_present" then
    local offers = state.rounds[state.round_index]
    state.offer_index = state.offer_index + 1
    state.phase = "offer_payload"
    -- Settle the job vector at the sender before asserting request and valid.
    applied = drive_script_ports(0, 0, offers[state.offer_index])
  elseif state.phase == "offer_payload" then
    local offer = state.rounds[state.round_index][state.offer_index]
    applied = drive_script_ports(0, 0, offer)
    state.phase = "offer_accept"
  elseif state.phase == "offer_accept" then
    local offer = state.rounds[state.round_index][state.offer_index]
    applied = drive_script_ports(1, 1, offer)
    if accepted > 1 then
      fail("multiple acknowledgements for round " .. tostring(state.round_index)
        .. " offer " .. tostring(state.offer_index))
    elseif accepted >= 1 then
      state.phase = "offer_release"
      applied = drive_script_ports(0, 0, {})
    end
  elseif state.phase == "offer_release" then
    applied = drive_script_ports(0, 0, {})
    local accepted_worker_busy
    if state.round_slot_reuse then
      accepted_worker_busy = available <= state.worker_count - 1
    else
      accepted_worker_busy = available <= state.worker_count - state.offer_index
    end
    if accepted == 0 and accepted_worker_busy then
      local offers = state.rounds[state.round_index]
      if state.offer_index < #offers then
        if state.round_slot_reuse and available <= 0 then
          state.phase = "offer_wait"
        else
          state.phase = "offer_present"
        end
      else
        state.phase = "round_wait"
        state.quiet_ticks = 0
      end
    end
  elseif state.phase == "offer_wait" then
    applied = drive_script_ports(0, 0, {})
    if available > 0 then
      state.phase = "offer_present"
    end
  end
  return applied
end

local function on_trace_tick(event)
  if state.finished then
    return
  end
  local tick = event.tick
  local tick_index = tick - state.start_tick
  if tick_index < 0 then
    return
  end
  if tick_index >= state.deadline then
    fail(string.format("Lua tick deadline %d exceeded at index %d", state.deadline, tick_index))
    return
  end
  local row = record_row(tick_index, tick)
  local power_failures = check_power()
  if #power_failures > 0 then
    fail("power interruption: " .. table.concat(power_failures, "; "))
    return
  end
  local actions_ok, action_error = run_actions(tick_index)
  if not actions_ok then
    fail("action failed: " .. tostring(action_error))
    return
  end
  row.applied = apply_drive(tick_index)
  if fixture.stop_port ~= nil and tick_index >= (fixture.stop_after_tick or 0) then
    local stop_value = observed_scalar(row, fixture.stop_port)
    if stop_value > 0 then
      state.stop_count = state.stop_count + 1
    else
      state.stop_count = 0
    end
    if state.stop_count >= fixture.stop_ticks then
      finish_success()
      return
    end
  end
  if #(state.rounds or {}) > 0 then
    local applied = update_offer_script(row)
    if applied ~= nil then
      row.applied = applied
    end
    if state.finished then
      return
    end
  end
  if tick_index == state.record_rows - 1 then
    if #(state.rounds or {}) > 0 then
      fail("round script did not finish within the configured record_rows budget")
    else
      finish_success()
    end
    return
  end
end

local function setup()
  script.on_nth_tick(2, nil)
  local ok, err = pcall(function()
    surface = game.surfaces[1]
    player = game.get_player(1)
    if not player then
      error("test player is unavailable")
    end
    for _, technology_name in ipairs(fixture.research or {}) do
      local technology = player.force.technologies[technology_name]
      if not technology then
        error("unknown research technology " .. tostring(technology_name))
      end
      technology.researched = true
    end
    player.teleport({ x = 0, y = -500 }, surface)
    -- Generate enough chunks around the expected blueprint and power harness.
    local min_x, max_x = math.huge, -math.huge
    local min_y, max_y = math.huge, -math.huge
    for _, item in ipairs(fixture.entities) do
      min_x = math.min(min_x, item.position.x)
      max_x = math.max(max_x, item.position.x)
      min_y = math.min(min_y, item.position.y)
      max_y = math.max(max_y, item.position.y)
    end
    local center = {
      x = (min_x + max_x) / 2 + fixture.build_position.x,
      y = (min_y + max_y) / 2 + fixture.build_position.y,
    }
    local radius_tiles = math.max(max_x - min_x, max_y - min_y) / 2 + 160
    local chunk_radius = math.ceil(radius_tiles / 32) + 1
    surface.request_to_generate_chunks(center, chunk_radius)
    surface.force_generate_chunk_requests()
    -- Deterministic empty build area: remove every non-player entity.
    for _, entity in pairs(surface.find_entities()) do
      if entity ~= player.character then
        entity.destroy()
      end
    end
    -- Large blueprints may extend over water in the deterministic test world. Clear only water
    -- tiles inside the declared footprint so placement stays deterministic and unobstructed.
    local footprint_min_x, footprint_max_x = math.huge, -math.huge
    local footprint_min_y, footprint_max_y = math.huge, -math.huge
    for _, item in ipairs(fixture.entities) do
      local px = item.position.x + fixture.build_position.x
      local py = item.position.y + fixture.build_position.y
      footprint_min_x = math.min(footprint_min_x, px)
      footprint_max_x = math.max(footprint_max_x, px)
      footprint_min_y = math.min(footprint_min_y, py)
      footprint_max_y = math.max(footprint_max_y, py)
    end
    local half_span_x = (footprint_max_x - footprint_min_x) / 2
    local half_span_y = (footprint_max_y - footprint_min_y) / 2
    local world_min_x = math.floor(fixture.build_position.x - half_span_x) - 5
    local world_max_x = math.ceil(fixture.build_position.x + half_span_x) + 5
    local world_min_y = math.floor(fixture.build_position.y - half_span_y) - 5
    local world_max_y = math.ceil(fixture.build_position.y + half_span_y) + 5
    local dry_tiles = {}
    for y = world_min_y, world_max_y do
      for x = world_min_x, world_max_x do
        local tile = surface.get_tile(x, y)
        if tile.name ~= "grass-1" then
          table.insert(dry_tiles, { name = "grass-1", position = { x = x, y = y } })
        end
      end
    end
    if #dry_tiles > 0 then
      surface.set_tiles(dry_tiles)
    end
    local stack = player.cursor_stack
    stack.set_stack({ name = "blueprint" })
    local import_result = stack.import_stack(fixture.blueprint)
    if import_result ~= 0 then
      error("blueprint import_stack returned " .. tostring(import_result))
    end
    local imported_entities = stack.get_blueprint_entities()
    local imported_count = #imported_entities
    if imported_count ~= #fixture.entities then
      error(
        string.format(
          "blueprint imported %d entities but fixture declares %d",
          imported_count,
          #fixture.entities
        )
      )
    end
    local imported_by_number = {}
    local expected = {}
    for i, item in ipairs(imported_entities) do
      local info = {
        number = item.entity_number,
        name = item.name,
        x = item.position.x,
        y = item.position.y,
        direction = item.direction or 0,
        description = item.player_description,
      }
      imported_by_number[info.number] = info
      expected[i] = info
    end
    for _, item in ipairs(fixture.entities) do
      local info = imported_by_number[item.entity_number]
      if not info then
        error("imported blueprint is missing serialized entity " .. tostring(item.entity_number))
      end
      local description_matches = true
      if is_combinator_like(item.name) then
        description_matches = info.description == item.description
      end
      if info.name ~= item.name
        or info.direction ~= (item.direction or 0)
        or not description_matches then
        error(
          string.format(
            "imported entity %d mismatches serialized blueprint: %s/%s/%s vs %s/%s/%s",
            item.entity_number,
            tostring(info.name),
            tostring(info.direction),
            tostring(info.description),
            tostring(item.name),
            tostring(item.direction),
            tostring(item.description)
          )
        )
      end
    end
    local ghosts = stack.build_blueprint({
      surface = surface,
      position = { x = fixture.build_position.x, y = fixture.build_position.y },
      force = player.force,
      build_mode = defines.build_mode.superforced,
    })
    stack.clear()
    if #ghosts ~= #fixture.entities then
      local diagnostic_infos = {}
      for _, ghost in ipairs(ghosts) do
        table.insert(diagnostic_infos, entity_info(ghost))
      end
      local function find_delta(name)
        for _, exp in ipairs(expected) do
          if exp.name == name then
            for _, g in ipairs(diagnostic_infos) do
              if g.name == name and g.direction == exp.direction then
                return { dx = g.x - exp.x, dy = g.y - exp.y }
              end
            end
          end
        end
        return nil
      end
      local delta = nil
      local anchor = "?"
      for _, name in ipairs({
        "assembling-machine-3",
        "requester-chest",
        "active-provider-chest",
        "storage-chest",
        "roboport",
        "substation",
        "electric-energy-interface",
      }) do
        delta = find_delta(name)
        if delta then
          anchor = name
          break
        end
      end
      local missing = {}
      if delta then
        local lookup = {}
        for _, g in ipairs(diagnostic_infos) do
          lookup[string.format("%.3f:%.3f:%s", g.x, g.y, g.name)] = true
        end
        for _, exp in ipairs(expected) do
          local key = string.format("%.3f:%.3f:%s", exp.x + delta.dx, exp.y + delta.dy, exp.name)
          if not lookup[key] then
            table.insert(missing, { exp.name, exp.x + delta.dx, exp.y + delta.dy })
          end
        end
      end
      local parts = {}
      for i = 1, math.min(#missing, 12) do
        table.insert(parts, string.format("%s@(%.1f,%.1f)", missing[i][1], missing[i][2], missing[i][3]))
      end
      error(string.format(
        "build_blueprint returned %d ghosts, expected %d; anchor=%s delta=(%.1f,%.1f) missing=%s",
        #ghosts,
        #fixture.entities,
        anchor,
        delta and delta.dx or 0,
        delta and delta.dy or 0,
        table.concat(parts, ", ")
      ))
    end
    local ghost_infos = {}
    local occupied = {}
    for i, ghost in ipairs(ghosts) do
      if not ghost.valid then
        error("build_blueprint returned an invalid ghost")
      end
      ghost_infos[i] = entity_info(ghost)
      table.insert(occupied, box_of(ghost_infos[i]))
    end
    local ghost_match, ghost_error = match_entities(expected, ghost_infos, "ghost placement")
    if not ghost_match then
      error(ghost_error)
    end
    local power_ok, power_error = place_power(ghost_infos, occupied)
    if not power_ok then
      error(power_error or "power placement failed")
    end
    local expected_for_ghost = {}
    for i, ghost_index in ipairs(ghost_match.mapped) do
      expected_for_ghost[ghost_index] = expected[i]
    end
    for ghoust_index, ghost in ipairs(ghosts) do
      if not ghost.valid then
        local exp = expected_for_ghost[ghoust_index]
        local info = ghost_infos[ghoust_index]
        local tile_name = "?"
        if info then
          local ok_tile, tile = pcall(function()
            return surface.get_tile(math.floor(info.x), math.floor(info.y))
          end)
          if ok_tile and tile then
            tile_name = tile.name
          end
        end
        error(string.format(
          "ghost became invalid before revive: index=%d entity=%s@(%.1f,%.1f) actual=(%.1f,%.1f) tile=%s",
          ghoust_index,
          exp and exp.name or "?",
          exp and exp.x or 0,
          exp and exp.y or 0,
          info and info.x or 0,
          info and info.y or 0,
          tile_name
        ))
      end
      ghost.revive()
    end
    local leftover_ghosts = surface.find_entities_filtered({ name = "entity-ghost" })
    if #leftover_ghosts > 0 then
      error(string.format("%d ghosts remain after revive", #leftover_ghosts))
    end
    local live_infos = {}
    for _, entity in pairs(surface.find_entities()) do
      if entity.valid
        and entity ~= player.character
        and entity.name ~= "character"
        and not state.power_units[entity.unit_number or -1] then
        table.insert(live_infos, entity_info(entity))
      end
    end
    local live_match, live_error = match_entities(expected, live_infos, "live placement")
    if not live_match then
      error(live_error)
    end
    if math.abs(live_match.delta.dx - ghost_match.delta.dx) > 1e-4
      or math.abs(live_match.delta.dy - ghost_match.delta.dy) > 1e-4 then
      error("live translation differs from ghost translation")
    end
    for i, item in ipairs(expected) do
      local info = live_infos[live_match.mapped[i]]
      state.by_number[item.number] = info.entity
      table.insert(state.expected_live, info)
    end
    for _, port in ipairs(fixture.ports or {}) do
      state.ports[port.name] = port
      table.insert(state.port_order, port.name)
    end
    local wires_ok, wire_error = verify_wires()
    if not wires_ok then
      error(wire_error)
    end
    state.start_tick = game.tick + 1
    script.on_nth_tick(1, on_trace_tick)
  end)
  if not ok then
    fail("setup failed: " .. tostring(err))
  end
end

script.on_init(function()
  fixture = helpers.json_to_table(module.json)
  surface = game.surfaces[1]
  STATUS_NO_POWER = defines.entity_status.no_power
  STATUS_NOT_PLUGGED = defines.entity_status.not_plugged_in_electric_network
  state.probe_specs = fixture.probes or {}
  state.actions_by_tick = {}
  for _, action in ipairs(fixture.actions or {}) do
    local key = action.tick_index
    if not state.actions_by_tick[key] then
      state.actions_by_tick[key] = {}
    end
    table.insert(state.actions_by_tick[key], action)
  end
  state.deadline = fixture.deadline_ticks
  state.record_rows = fixture.record_rows
  state.rounds = fixture.rounds or {}
  state.round_settle_ticks = fixture.round_settle_ticks or 0
  state.worker_count = fixture.worker_count or 0
  state.round_slot_reuse = fixture.round_slot_reuse or false
  state.round_index = 1
  state.offer_index = 0
  state.phase = (#state.rounds > 0) and "wait_initial" or "idle"
  state.quiet_ticks = 0
  state.stock_signature = nil
  state.script_done = false
  script.on_nth_tick(2, setup)
end)
