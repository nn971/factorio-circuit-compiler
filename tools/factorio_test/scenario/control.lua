-- Reusable unattended Factorio acceptance scenario.
-- The Python launcher stages this file as scenarios/fcc/control.lua and writes
-- scenario-local fixture.lua containing one JSON payload.

local module = require("fixture")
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
}

local function trace_filename()
  return fixture.run_id .. ".trace.json"
end

local function record_filename()
  return fixture.run_id .. ".record.json"
end

local function write_trace(complete, diagnostics)
  local trace = {
    schema = fixture.schema,
    case = fixture.case,
    run_id = fixture.run_id,
    engine_version = fixture.engine_version,
    complete = complete,
    expected_rows = fixture.record_rows,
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
    expected_rows = fixture.record_rows,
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
  local function covers(entity_info, cx, cy)
    return math.abs(entity_info.x - cx) <= supply_radius
      and math.abs(entity_info.y - cy) <= supply_radius
  end
  local function free_at(cx, cy, half)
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
    if guard > #ghost_infos + 20 then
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
    for dx = -7, 7, 0.5 do
      for dy = -7, 7, 0.5 do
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
      return false, "no free electric-energy-interface placement near substation"
    end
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

local function collect_probes()
  local result = {}
  for _, spec in ipairs(state.probe_specs) do
    result[spec.name] = read_probe(spec)
  end
  return result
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
    else
      return false, "unknown action kind " .. tostring(action.kind)
    end
  end
  return true
end

local function apply_drive(tick_index)
  local schedule_index = tick_index + 1
  local row = fixture.schedule[schedule_index]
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
    if value == nil then
      if port.signal then
        value = 0
      else
        value = {}
      end
    end
    set_input_value(port, value)
    if port.signal then
      applied[drive_name] = value
    else
      local copy = {}
      for key, count in pairs(value) do
        copy[key] = count
      end
      applied[drive_name] = copy
    end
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
    probes = collect_probes(),
  }
  table.insert(state.rows, row)
  return row
end

local function finish_success()
  if state.finished then
    return
  end
  state.finished = true
  stop_handlers()
  local diagnostics = {}
  write_trace(true, diagnostics)
  write_record("passed", diagnostics, true)
  script.finish_test(true)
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
  if tick_index == state.record_rows - 1 then
    finish_success()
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
      error(string.format("build_blueprint returned %d ghosts, expected %d", #ghosts, #fixture.entities))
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
    for _, ghost in ipairs(ghosts) do
      if not ghost.valid then
        error("ghost became invalid before revive")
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
  script.on_nth_tick(2, setup)
end)
