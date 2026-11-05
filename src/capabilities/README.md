# Python capability worker

Rust owns admission, personas, context, memory, model budgets and tool planning.
This child executes typed media/game commands and one stateless provider call.
It creates no HTTP listener, autonomous chat loop or conversation database.

Zero-cost protocol fixture (no provider, TTS, music or game I/O):

```sh
PYTHONPATH=src .venv/bin/python -m capabilities --mode mock
```

Live assembly, only when launched and supervised by the Rust host:

```sh
PYTHONPATH=src .venv/bin/python -m capabilities --mode live --config "$HOME/.config/deepseek-ai-tuber/config.json"
```

The live config must be a regular, owner-only file (typically mode `0600`).
Live assembly opens the configured audio device; it does not call a provider,
TTS or music resolver until an authorized command arrives. It starts paused.
Do not use `live` as an unbudgeted smoke test.

Each input/output is one JSON object and newline, at most 2 MiB including newline.
Only the original stdout descriptor carries protocol; diagnostics use stderr.

```json
{"protocol":1,"rpc_id":"r1","op":"owner.register","boot_id":"example-boot","epoch":0}
{"protocol":1,"rpc_id":"r2","op":"control","boot_id":"example-boot","epoch":1,"action":"resume"}
{"protocol":1,"rpc_id":"r3","op":"speech.enqueue","boot_id":"example-boot","epoch":1,"command_id":"cmd-3","actor":"main","text":"本地测试"}
```

Success: `{protocol:1,rpc_id,ok:true,result:{...}}`.
Failure: `{protocol:1,rpc_id,ok:false,error:"fixed_lower_snake_code"}`.
Replies may arrive out of order. Each operation requires its exact fields.
A Rust writer assigns increasing `rN` and `cmd-N` in physical send order.
Same-boot command high-water marks survive pause/resume/reset; old epochs and
commands cannot replay. Register/control do not require a command ID. Status
queries require `boot_id`, `epoch`, `actor`, with no command ID.

Operations: `hello`, `owner.register`, `control` (pause/resume/clear/estop/reset),
`provider.complete` (`body`), `speech.enqueue` (`text`), `speech.priority` (`text`,
operator-only fixed high queue priority), `speech.synthesize` (`text`,
operator-only render without playback), `speech.cancel`,
`speech.register_asset` (owner-trusted `file_path`), `speech.replay` (`asset_id`,
`content`), `music.play` (`query`, 1–120 chars), `music.skip`, `music.stop`,
`music.volume` (`percent`, integer 0–100), `music.status`, `speech.status`, `game.status`,
`game.control` (resume/pause/takeover/estop), `game.observe`, `game.move`/`game.click`/`game.right_click`
(`x`,`y`), `game.drag` (`fromX`,`fromY`,`toX`,`toY`). All side effects require the
flat envelope shown above; only main can control/input the game. Media dispatch
acknowledgement means accepted execution, not proved synthesis/playback.
Every game control/observe/move/click/right_click/drag also requires host-owned
`game_generation` (positive u64). Controls must strictly increase it; observations
and inputs must match the last accepted control generation. A new owner resets
this counter; same-owner registration and chat resume never revive old plans.
`game.right_click` is a fixed BTN_RIGHT press/release, available only in the
owned Gamescope game session. It accepts no button selector, keyboard or text;
legacy sessions reject it without a host-input fallback. Cancellation releases
the actual held button before ending the EIS client.
Real mouse-input receipts additionally carry version-1 `diagnostic` metadata:
validated operation/coordinates, isolated-session hash, before/after PNG hashes
and local frame sequence, plus bounded transport/synchronization fields. Initial
`game.observe` retains its strict five-field frame contract. Rust rebuilds this
metadata into private `GAME_ACTION` runtime logs (latest 1000 owned rows only).
The next planner receives only the latest current epoch/generation/session's
operation, coordinates, delivery status and hash-change indication. Pause,
takeover, cancellation or a session change removes that temporary feedback.
No prompts, reasoning, image URLs, captions or personal text enter these records;
delivery and changed pixels never establish gameplay success.
While paused/estopped, only current-owner asset registration, music stop/volume,
and game pause/takeover/estop remain available; they cannot resume speech/input.
Additionally `speech.synthesize` is allowed while paused, and refused while
estopped. It returns only `{code:200,msg:"合成成功",audio_path:"out/..."}` after
validating the generated local audio. It never queues, captions or plays it.
Cancellation suppresses the result; another synthesis cannot overlap the still
running physical render. The model has no synthesis/priority tool definition.

`provider.complete.body` is the complete Rust-built nonstream request without
model/key/base URL. The configured provider is called once, with retries disabled
and an overall 20-second chat / 60-second game-JSON deadline. One worker-owned
client reuses its bounded TCP/TLS pool; changing the endpoint or credential closes
the old pool. Shutdown cancels and joins the request before closing the client.
Its result is `{completion:<native response>}` for the
Rust codec, including ephemeral thinking fields when required. No response body
or reasoning is written to memory or logs by this worker.

Only an automatic Main game JSON plan without tools can additionally carry
`planning_id` and `game_generation`. A matching `provider.cancel_plan` may yield
that unexecuted plan to current-room audience work. It cannot cancel Pet, an
ordinary reply or an already dispatched game input. The original RPC returns
`provider_preempted`; its physical slot stays occupied until it actually ends.
Cancellation does not retry the plan, refund a request or turn unknown usage into
zero. Pause/estop and owner/epoch/generation checks remain authoritative.

Optional `fish_audio.streaming` / `edge-tts.streaming` use the original voice
queue, pygame channel, captions and mouth meter. Rust approves the complete text
first; audio chunks then arrive while that same paragraph plays. Voice choices
remain per actor. Streaming does not create a per-utterance audio cache; use local
loopback/OBS recordings for playback evidence. Disabling the flag restores the
original file path. Edge streaming requires the pinned `edge-tts==7.3.1` private
state layout and FFmpeg; unsupported versions and HTTP 403 fail without retry or
fallback. Upgrade only with segmentation, cancellation and single-attempt tests.
PCM buffers and active producers are bounded. A stalled system DNS executor may
retain a producer slot during Edge cleanup even after sound and its decoder stop;
two retained slots reject new streams as busy until cleanup or a controlled worker
restart. The playback deadline does not claim to terminate operating-system DNS.

Assets are registered existing audio files under `ROOT/out`; replay cannot supply
a new path. EOF invalidates leases, cancels pending work, clears speech/music,
wakes owned audio threads and exits. It revokes game input without closing an
existing Steam game. Explicit `game.control:estop` retains the original bounded
game emergency-stop path. Main-screen input, arbitrary tool dictionaries, shell
commands and caller-selected provider URLs are unavailable.
