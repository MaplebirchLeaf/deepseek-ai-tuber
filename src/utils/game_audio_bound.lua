-- One-shot WirePlumber bound-object write; no daemon or numeric-ID relookup.
-- API: https://pipewire.pages.freedesktop.org/wireplumber/scripting/lua_api/lua_proxies_api.html
local args = (...):parse()
assert(type(args) == "table" and type(args.serial) == "number" and args.serial > 0
  and args.serial % 1 == 0 and type(args.pid) == "number" and args.pid > 1
  and args.pid % 1 == 0 and type(args.percent) == "number" and args.percent % 1 == 0
  and args.percent >= 0 and args.percent <= 100, "invalid fixed game gain")

game_audio_nodes = ObjectManager { Interest { type = "node",
  Constraint { "object.serial", "=", tostring(args.serial) },
} }
game_audio_nodes:connect("installed", function(manager)
  local node = manager:lookup { type = "node" }
  assert(node and tonumber(node.properties["object.serial"]) == args.serial
    and tonumber(node.properties["application.process.id"]) == args.pid
    and node.properties["media.class"] == "Stream/Output/Audio",
    "game audio object unavailable")
  for param in node:iterate_params("Props") do
    local parsed = param:parse()
    local props = parsed.object_id == "Props" and parsed.properties or nil
    if props and type(props.channelVolumes) == "table" and #props.channelVolumes > 0
      and #props.channelVolumes <= 64 then
      local volumes = { "Spa:Float" }
      -- Match wpctl/PulseAudio's cubic UI scale; leave mute/master/other streams intact.
      for _ = 1, #props.channelVolumes do table.insert(volumes, (args.percent / 100) ^ 3) end
      node:set_param("Props", Pod.Object { "Spa:Pod:Object:Param:Props", "Props",
        channelVolumes = Pod.Array(volumes) })
      Core.sync(function() print("GAME_AUDIO_BOUND_APPLIED"); Core.quit() end)
      return
    end
  end
  error("game audio channel properties unavailable")
end)
game_audio_nodes:activate()
