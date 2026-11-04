use super::{
    config::HostConfig,
    game,
    http::{self, Request, Response},
    load_game_guidance, new_boot_id,
};
mod events;
mod gift_queue;
use crate::{
    broadcast::{BroadcastStore, FeedConnection, InteractionKind, ManualEvent, clock_seconds},
    completion,
    conversation::{
        CompletedTurn, ConversationCore, CoreError, ModelReply, ModelRequest, MusicAction,
        NextStep, RequestId, TurnStart,
    },
    extraction::MemoryEngine,
    gift_reaction::GiftNotice,
    guard::Policy,
    history_search::HistorySearch,
    knowledge::LongTermStore,
    memory::{MemoryScope, MemoryStore},
    rpc::{RpcClient, WorkerRpc},
    runtime::{Character, ControlAction, EventKind, Mode, RuntimeError},
    thinking::{TaskKind, ThinkingLevel, ThinkingSession},
};
use serde_json::{Value, json};
use std::{
    collections::{HashMap, VecDeque},
    io::{self, Write},
    net::{SocketAddr, TcpListener, TcpStream},
    process::Command,
    sync::{
        Arc, Mutex,
        atomic::{AtomicBool, AtomicU64, AtomicUsize, Ordering},
        mpsc,
    },
    thread,
    time::{Duration, Instant, SystemTime, UNIX_EPOCH},
};

const PROVIDER_TIMEOUT: Duration = Duration::from_secs(65);
const CAP_TIMEOUT: Duration = Duration::from_secs(5);
struct PendingTurn {
    actor: Character,
    username: String,
    session: String,
    question: String,
    speak: bool,
    show: bool,
    autonomous: bool,
    game: bool,
    game_generation: u64,
    reply: Option<mpsc::Sender<Result<String, &'static str>>>,
}
struct App {
    config: Arc<HostConfig>,
    core: Mutex<ConversationCore<Policy>>,
    policy: Policy,
    boot: String,
    rpc: RpcClient,
    worker: Mutex<WorkerRpc>,
    owner: Mutex<()>,
    game_control: Mutex<()>,
    pending: Mutex<HashMap<u64, PendingTurn>>,
    running: AtomicBool,
    game_auto: AtomicBool,
    memory_degraded: AtomicBool,
    game_generation: AtomicU64,
    started: Instant,
    last_error: Mutex<&'static str>,
    connections: AtomicUsize,
    recent: Mutex<[VecDeque<(String, String)>; 2]>,
    broadcast: Mutex<BroadcastStore>,
    broadcast_connection: Mutex<(FeedConnection, u64)>,
}
fn actor_name(actor: Character) -> &'static str {
    if actor == Character::Pet {
        "pet"
    } else {
        "main"
    }
}
fn actor_from(body: &Value) -> Result<Character, &'static str> {
    match body
        .get("speaker")
        .or_else(|| body.get("actor"))
        .and_then(Value::as_str)
        .unwrap_or("main")
    {
        "main" => Ok(Character::Main),
        "pet" => Ok(Character::Pet),
        _ => Err("invalid_actor"),
    }
}
fn core_error(error: &CoreError) -> u16 {
    match error {
        CoreError::Runtime(
            RuntimeError::InputRateLimited
            | RuntimeError::QueueFull
            | RuntimeError::BudgetExhausted,
        ) => 429,
        CoreError::Runtime(_) => 409,
        CoreError::ContentRejected => 422,
        _ => 503,
    }
}
fn fixed_text(body: &Value, key: &str, max: usize) -> Result<String, &'static str> {
    let text = body
        .get(key)
        .and_then(Value::as_str)
        .ok_or("missing_text")?;
    if text.trim().is_empty()
        || text.chars().count() > max
        || text
            .chars()
            .any(|c| c.is_control() && c != '\n' && c != '\t')
    {
        Err("invalid_text")
    } else {
        Ok(text.into())
    }
}
fn stamp() -> String {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|v| format!("{}", v.as_secs()))
        .unwrap_or_default()
}
impl App {
    fn record_manual_interaction(
        &self,
        data: &Value,
        kind: InteractionKind,
        username: &str,
        text: &str,
    ) -> Result<(bool, bool), Response> {
        // This is an operator-only local ingress, never an authoritative platform event.
        if !self.policy.check(username).allowed || !self.policy.check(text).allowed {
            return Err(Response::error(422, "private_interaction_rejected"));
        }
        if ["source", "simulated", "points", "date", "occurred_at"]
            .iter()
            .any(|key| data.get(key).is_some())
        {
            return Err(Response::error(422, "reserved_interaction_field"));
        }
        let quantity = match data.get("quantity") {
            None => 1,
            Some(value) => match value.as_u64().filter(|n| (1..=10000).contains(n)) {
                Some(value) => value as u32,
                None => return Err(Response::error(422, "invalid_interaction_quantity")),
            },
        };
        if !matches!(kind, InteractionKind::Gift) && quantity != 1 {
            return Err(Response::error(422, "invalid_interaction_quantity"));
        }
        let event_id = match data.get("event_id") {
            None => new_boot_id()
                .map_err(|_| Response::error(503, "interaction_identity_unavailable"))?,
            Some(value) => value
                .as_str()
                .filter(|id| {
                    !id.trim().is_empty()
                        && id.chars().count() <= 128
                        && !id.chars().any(char::is_control)
                })
                .ok_or_else(|| Response::error(422, "invalid_interaction_identity"))?
                .to_owned(),
        };
        let seconds =
            clock_seconds().map_err(|_| Response::error(503, "interaction_clock_unavailable"))?;
        let username: String = username.chars().take(24).collect();
        let text: String = text.chars().take(160).collect();
        match self.broadcast.lock().unwrap().record_manual(
            ManualEvent {
                event_id: &event_id,
                kind,
                username: &username,
                text: &text,
                quantity,
            },
            seconds,
        ) {
            Ok(inserted) => Ok((inserted, !inserted)),
            Err(_) => {
                eprintln!("broadcast event storage unavailable; conversation remains available");
                Ok((false, false))
            }
        }
    }
    fn status(&self) -> Value {
        let state = self.core.lock().unwrap().status();
        json!({"brain_backend":"rust","memory_degraded":self.memory_degraded.load(Ordering::SeqCst),"ready":self.rpc.is_healthy(),"mode":match state.mode{Mode::Running=>"running",Mode::Paused=>"paused",Mode::Estopped=>"estopped"},"epoch":state.epoch,"playback_epoch":state.playback_epoch,"sound_epoch":state.sound_epoch,"pending":state.pending,"inflight":state.inflight,"cancelling":state.cancelling,"max_pending":self.config.runtime.max_pending,"min_interval_seconds":self.config.runtime.min_input_interval.as_secs_f64(),"audio_muted":state.audio_muted,"supported_player":self.config.runtime.supported_player,"rejected_count":state.rejected_count,"last_rejection":state.last_rejection.map(|_|"runtime_rejected").unwrap_or(""),"model_requests":state.model_requests,"request_limit":state.request_limit,"provider_mode":if self.config.mock_provider{"mock"}else{"configured"},"media_backend":if self.config.mock_provider||self.config.no_audio{"mock"}else{"python-capability"},"last_error":*self.last_error.lock().unwrap(),"uptime_seconds":self.started.elapsed().as_secs()})
    }
    fn envelope(&self, epoch: u64, actor: Character) -> Value {
        json!({"boot_id":self.boot,"epoch":epoch,"command_id":null,"actor":actor_name(actor)})
    }
    fn capability(
        &self,
        op: &str,
        epoch: u64,
        actor: Character,
        fields: Value,
        timeout: Duration,
    ) -> Result<Value, &'static str> {
        let mut payload = self.envelope(epoch, actor);
        let fields = fields.as_object().ok_or("invalid_capability_fields")?;
        for (key, value) in fields {
            if matches!(
                key.as_str(),
                "boot_id" | "epoch" | "command_id" | "actor" | "rpc_id" | "protocol" | "op"
            ) {
                return Err("reserved_capability_field");
            }
            payload[key] = value.clone();
        }
        self.rpc.call(op, payload, timeout).map_err(|e| e.code())
    }
    fn query(&self, op: &str, actor: Character) -> Result<Value, &'static str> {
        let epoch = self.core.lock().unwrap().status().epoch;
        self.rpc
            .call(
                op,
                json!({"boot_id":self.boot,"epoch":epoch,"actor":actor_name(actor)}),
                CAP_TIMEOUT,
            )
            .map_err(|e| e.code())
    }
    fn control(&self, action: ControlAction) -> Result<Value, &'static str> {
        let _owner = self.owner.lock().unwrap();
        self.control_locked(action)
    }
    fn control_locked(&self, action: ControlAction) -> Result<Value, &'static str> {
        let (before, state) = {
            let mut core = self.core.lock().unwrap();
            let before = core.status().epoch;
            let state = core.control(action).map_err(|_| "control_rejected")?;
            (before, state)
        };
        if before == state.epoch {
            return Ok(self.status());
        }
        self.game_auto.store(false, Ordering::SeqCst);
        self.game_generation.fetch_add(1, Ordering::SeqCst);
        self.reject_pending("generation_cancelled");
        if before != state.epoch {
            let name = match action {
                ControlAction::Pause => "pause",
                ControlAction::Resume => "resume",
                ControlAction::ClearChat => "clear",
                ControlAction::Estop => "estop",
                ControlAction::Reset => "reset",
            };
            if self
                .rpc
                .call(
                    "control",
                    json!({"boot_id":self.boot,"epoch":state.epoch,"action":name}),
                    CAP_TIMEOUT,
                )
                .is_err()
            {
                let _ = self.core.lock().unwrap().control(ControlAction::Estop);
                *self.last_error.lock().unwrap() = "capability_control_failed";
                // A local muted flag cannot prove media stopped. Revoking the
                // owned pipe triggers the worker's actual media cleanup.
                self.running.store(false, Ordering::SeqCst);
                self.worker.lock().unwrap().close();
                return Err("capability_control_failed");
            }
        }
        Ok(self.status())
    }
    fn reject_pending(&self, code: &'static str) {
        for (_, pending) in self.pending.lock().unwrap().drain() {
            if let Some(reply) = pending.reply {
                let _ = reply.send(Err(code));
            }
        }
    }
    fn pause_after_failure(&self, code: &'static str) {
        let _owner = self.owner.lock().unwrap();
        *self.last_error.lock().unwrap() = code;
        let _ = self.control_locked(ControlAction::Pause);
        if !self.rpc.is_healthy() {
            self.running.store(false, Ordering::SeqCst);
        }
    }
    fn pause_failure_epoch(&self, code: &'static str, epoch: u64) {
        let _owner = self.owner.lock().unwrap();
        let current = self.core.lock().unwrap().status();
        if current.epoch == epoch && current.mode == Mode::Running {
            *self.last_error.lock().unwrap() = code;
            self.reject_pending(code);
            let _ = self.control_locked(ControlAction::Pause);
        }
        if !self.rpc.is_healthy() {
            self.running.store(false, Ordering::SeqCst);
        }
    }
    fn game_current(&self, pending: &PendingTurn) -> bool {
        self.game_auto.load(Ordering::SeqCst)
            && self.game_generation.load(Ordering::SeqCst) == pending.game_generation
    }
    fn cancel_game_turn(&self, id: RequestId, pending: PendingTurn) {
        let _ = self.core.lock().unwrap().fail_model(id);
        if let Some(reply) = pending.reply {
            let _ = reply.send(Err("game_generation_cancelled"));
        }
    }
    fn admit(&self, kind: EventKind, mut pending: PendingTurn) -> Result<u64, Response> {
        if !self.policy.check(&pending.username).allowed {
            return Err(Response::error(422, "private_display_name"));
        }
        let scope = MemoryScope::new(actor_name(pending.actor), "live", pending.session.clone())
            .map_err(|_| Response::error(422, "invalid_session"))?;
        let mut core = self.core.lock().unwrap();
        let lease = core
            .admit(
                pending.actor,
                kind,
                scope,
                pending.question.clone(),
                self.started.elapsed(),
            )
            .map_err(|e| Response::error(core_error(&e), e.code()))?;
        let ticket = lease.ticket();
        pending.autonomous = kind == EventKind::Autonomous;
        pending.game_generation = self.game_generation.load(Ordering::SeqCst);
        self.pending.lock().unwrap().insert(ticket, pending);
        Ok(ticket)
    }
    fn callback(&self, pending: &PendingTurn, content: &str, answer: bool) {
        if !pending.show {
            return;
        }
        let body = json!({"type":"llm","data":{"type":if pending.actor==Character::Main{"大鲸鱼"}else{"小鲸鱼"},"username":pending.username,"content_type":if answer{"answer"}else{"question"},"content":content,"timestamp":stamp()}});
        let raw = body.to_string();
        let addr = SocketAddr::from(([127, 0, 0, 1], self.config.callback_port));
        if let Ok(mut socket) = TcpStream::connect_timeout(&addr, Duration::from_millis(300)) {
            let _ = socket.set_write_timeout(Some(Duration::from_millis(500)));
            let header = format!(
                "POST /callback HTTP/1.1\r\nHost: 127.0.0.1:{}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
                self.config.callback_port,
                raw.len()
            );
            if socket.write_all(header.as_bytes()).is_ok() {
                let _ = socket.write_all(raw.as_bytes());
            }
        }
    }
    fn complete(&self, pending: PendingTurn, turn: CompletedTurn) {
        if matches!(turn.memory_update, crate::extraction::MemoryUpdate::Failed) {
            self.memory_degraded.store(true, Ordering::SeqCst);
        }
        let text = turn.speech.text.clone();
        {
            let _owner = self.owner.lock().unwrap();
            let current = self.core.lock().unwrap().status();
            if current.epoch != turn.speech.envelope.epoch
                || current.mode != Mode::Running
                || (pending.game && !self.game_current(&pending))
            {
                if let Some(reply) = pending.reply {
                    let _ = reply.send(Err("generation_cancelled"));
                }
                return;
            }
            if pending.show
                && !self
                    .config
                    .current_cast()
                    .is_ok_and(|cast| cast[usize::from(pending.actor == Character::Pet)])
            {
                return;
            }
            if pending.show && pending.speak && !pending.autonomous {
                let mut recent = self.recent.lock().unwrap();
                let turns = &mut recent[usize::from(pending.actor == Character::Pet)];
                turns.push_back((pending.question.clone(), text.clone()));
                while turns.len() > 12 {
                    turns.pop_front();
                }
            }
            self.callback(&pending, &text, true);
            if !pending.speak {
                if let Some(reply) = pending.reply {
                    let _ = reply.send(Ok(text));
                }
                return;
            }
        }
        // The worker checks the epoch again at dispatch. Waiting for a media
        // receipt must not hold the owner lock needed by emergency controls.
        let (operation, fields) = match turn.speech.gift_gesture {
            Some(gesture) => ("speech.gift", json!({"text":text,"gesture":gesture})),
            None => ("speech.enqueue", json!({"text":text})),
        };
        if let Err(code) = self.capability(
            operation,
            turn.speech.envelope.epoch,
            pending.actor,
            fields,
            CAP_TIMEOUT,
        ) {
            self.pause_failure_epoch(code, turn.speech.envelope.epoch);
        }
    }
    fn music_tool(
        &self,
        request: &crate::conversation::ToolRequest,
    ) -> Result<crate::conversation::ToolOutcome, &'static str> {
        use crate::conversation::ToolOutcome;
        let (op, args) = match &request.action {
            MusicAction::Play { query } => ("music.play", json!({"query":query})),
            MusicAction::Skip => ("music.skip", json!({})),
            MusicAction::Volume { percent } => ("music.volume", json!({"percent":percent})),
            _ => return Ok(ToolOutcome::Rejected),
        };
        let result = self.capability(
            op,
            request.envelope.epoch,
            request.envelope.actor,
            args,
            CAP_TIMEOUT,
        )?;
        Ok(match result.get("status").and_then(Value::as_str) {
            Some("queued") => ToolOutcome::Queued,
            Some("skipped") => ToolOutcome::Skipped,
            Some("volume") => ToolOutcome::Volume {
                percent: result
                    .get("percent")
                    .and_then(Value::as_u64)
                    .filter(|v| *v <= 100)
                    .ok_or("invalid_music_receipt")? as u8,
            },
            Some("unavailable") => ToolOutcome::Unavailable,
            _ => ToolOutcome::Rejected,
        })
    }
    fn process_model(&self, mut request: ModelRequest, pending: PendingTurn) {
        if pending.autonomous {
            let index = usize::from(pending.actor == Character::Pet);
            let recent = self.recent.lock().unwrap()[index]
                .iter()
                .cloned()
                .collect::<Vec<_>>();
            let context = self.core.lock().unwrap().add_autonomous_context(
                request.id,
                &self.config.autonomy[index].goal,
                &recent,
            );
            match context {
                Ok(value) => request = value,
                Err(_) => {
                    self.fail_turn(request.id, pending, "autonomous_context_rejected");
                    return;
                }
            }
        }
        self.callback(&pending, &pending.question, false);
        let level = if self.core.lock().unwrap().is_gift_turn(request.id) {
            ThinkingLevel::Off // A short thank-you must not spend its 256 tokens on reasoning.
        } else {
            self.config.thinking.level(if pending.game {
                TaskKind::GamePlanning
            } else {
                TaskKind::Chat
            })
        };
        let mut thinking = if self.config.model.to_ascii_lowercase().contains("deepseek") {
            match ThinkingSession::new(&request, level) {
                Ok(value) => Some(value),
                Err(_) => {
                    self.fail_turn(request.id, pending, "thinking_context_rejected");
                    return;
                }
            }
        } else {
            None
        };
        let mut frame = None;
        if pending.game {
            if !self.game_current(&pending) {
                self.cancel_game_turn(request.id, pending);
                return;
            }
            match self
                .capability(
                    "game.observe",
                    request.id.epoch(),
                    Character::Main,
                    json!({"game_generation":pending.game_generation}),
                    Duration::from_secs(12),
                )
                .and_then(|value| {
                    game::GameFrame::from_worker(&value).map_err(|_| "game_frame_rejected")
                }) {
                Ok(value) => frame = Some(value),
                Err(code) => {
                    self.fail_turn(request.id, pending, code);
                    return;
                }
            }
        }
        loop {
            if pending.game && !self.game_current(&pending) {
                self.cancel_game_turn(request.id, pending);
                return;
            }
            let mut body = match &mut thinking {
                Some(session) => match session.encode_request(&request) {
                    Ok(v) => v,
                    Err(_) => {
                        self.fail_turn(request.id, pending, "thinking_request_rejected");
                        return;
                    }
                },
                None => completion::encode_request(&request),
            };
            if let Some(frame) = &frame
                && game::augment_request(&mut body, frame, &load_game_guidance(&self.config.root))
                    .is_err()
            {
                self.fail_turn(request.id, pending, "game_plan_context_rejected");
                return;
            }
            let raw = match self.capability(
                "provider.complete",
                request.id.epoch(),
                pending.actor,
                json!({"body":body}),
                PROVIDER_TIMEOUT,
            ) {
                Ok(value) => value,
                Err(code) => {
                    self.fail_turn(request.id, pending, code);
                    return;
                }
            };
            let Some(value) = raw.get("completion") else {
                self.fail_turn(request.id, pending, "invalid_provider_receipt");
                return;
            };
            let reply = match &mut thinking {
                Some(session) => session
                    .parse_completion(request.id, value)
                    .map_err(|_| "thinking_response_rejected"),
                None => {
                    completion::parse_completion(value).map_err(|_| "provider_response_rejected")
                }
            };
            let mut reply = match reply {
                Ok(value) => value,
                Err(code) => {
                    self.fail_turn(request.id, pending, code);
                    return;
                }
            };
            if let Some(frame) = &frame {
                if !self.game_current(&pending) {
                    self.cancel_game_turn(request.id, pending);
                    return;
                }
                let ModelReply::Final(text) = reply else {
                    self.fail_turn(request.id, pending, "game_plan_expected");
                    return;
                };
                let plan = match game::GamePlan::parse(&text, frame) {
                    Ok(plan) => plan,
                    Err(error) => {
                        self.fail_turn(request.id, pending, error.code());
                        return;
                    }
                };
                if !self.policy.check(&plan.commentary).allowed {
                    self.fail_turn(request.id, pending, "game_commentary_rejected");
                    return;
                }
                if let Some((op, mut args)) = plan.action().to_rpc() {
                    args["game_generation"] = json!(pending.game_generation);
                    let action_result = {
                        let state = self.core.lock().unwrap().status();
                        if !self.game_current(&pending)
                            || state.epoch != request.id.epoch()
                            || state.mode != Mode::Running
                        {
                            Err("game_generation_cancelled")
                        } else {
                            self.capability(
                                op,
                                request.id.epoch(),
                                Character::Main,
                                args,
                                Duration::from_secs(12),
                            )
                        }
                    };
                    if let Err(code) = action_result {
                        self.fail_turn(request.id, pending, code);
                        return;
                    }
                }
                reply = ModelReply::Final(plan.commentary);
            }
            let next = {
                let _owner = self.owner.lock().unwrap();
                let mut core = self.core.lock().unwrap();
                if pending.game && !self.game_current(&pending) {
                    let _ = core.fail_model(request.id);
                    Err(CoreError::Runtime(RuntimeError::StaleLease))
                } else {
                    core.accept_reply(request.id, reply)
                }
            };
            match next {
                Ok(NextStep::Completed(turn)) => {
                    self.complete(pending, turn);
                    return;
                }
                Ok(NextStep::Tool(tool)) => {
                    let result = match self.music_tool(&tool) {
                        Ok(value) => value,
                        Err(code) => {
                            let _ = self.core.lock().unwrap().fail_tool(tool.id);
                            if let Some(reply) = pending.reply {
                                let _ = reply.send(Err(code));
                            }
                            self.pause_failure_epoch(code, tool.id.epoch());
                            return;
                        }
                    };
                    let next = self
                        .core
                        .lock()
                        .unwrap()
                        .accept_tool_result(tool.id, result);
                    match next {
                        Ok(value) => request = value,
                        Err(_) => {
                            if let Some(reply) = pending.reply {
                                let _ = reply.send(Err("turn_cancelled"));
                            }
                            return;
                        }
                    }
                }
                Err(_) => {
                    if let Some(reply) = pending.reply {
                        let _ = reply.send(Err("turn_cancelled"));
                    }
                    return;
                }
            }
        }
    }
    fn fail_turn(&self, id: RequestId, pending: PendingTurn, code: &'static str) {
        if pending.game && !self.game_current(&pending) {
            self.cancel_game_turn(id, pending);
            return;
        }
        let still_current = {
            let mut core = self.core.lock().unwrap();
            let state = core.status();
            let current = state.epoch == id.epoch() && state.mode == Mode::Running;
            let _ = core.fail_model(id);
            current
        };
        if let Some(reply) = pending.reply {
            let _ = reply.send(Err(if still_current {
                code
            } else {
                "generation_cancelled"
            }));
        }
        if still_current {
            self.pause_failure_epoch(code, id.epoch())
        }
        if !self.rpc.is_healthy() {
            self.running.store(false, Ordering::SeqCst);
        }
    }
    fn route(&self, request: Request) -> Response {
        if request.method == "OPTIONS" {
            return Response::ok(json!({}));
        }
        if request.method == "GET" {
            return match request.path.as_str() {
                "/runtime/status" => Response::ok(self.status()),
                "/get_sys_info" => Response::ok(
                    json!({"brain_backend":"rust","ready":self.rpc.is_healthy(),"uptime_seconds":self.started.elapsed().as_secs()}),
                ),
                "/music/status" => match self.query("music.status", Character::Main) {
                    Ok(value) => Response::ok(value),
                    Err(code) => Response::error(503, code),
                },
                "/broadcast/status" => match clock_seconds().and_then(|seconds| {
                    let mut value = self
                        .broadcast
                        .lock()
                        .unwrap()
                        .public_status(seconds, &self.policy)?;
                    let (connection, heartbeat) = *self.broadcast_connection.lock().unwrap();
                    let effective = connection.with_freshness(heartbeat, seconds);
                    value["connection"] = json!(effective.connection_label());
                    value["source_state"] = json!(effective.source_label());
                    Ok(value)
                }) {
                    Ok(value) => Response::ok(value),
                    Err(_) => Response::error(503, "broadcast_status_unavailable"),
                },
                "/game/status" => match self.query("game.status", Character::Main) {
                    Ok(mut value) => {
                        let session = value.get("mode").cloned().unwrap_or(Value::Null);
                        value["session_mode"] = session;
                        value["mode"] = json!(if self.game_auto.load(Ordering::SeqCst) {
                            "auto"
                        } else {
                            "manual"
                        });
                        value["brain_backend"] = json!("rust");
                        Response::ok(value)
                    }
                    Err(code) => Response::error(503, code),
                },
                _ => Response::error(404, "unknown_route"),
            };
        }
        if request.method != "POST" {
            return Response::error(405, "method_not_allowed");
        }
        let body = request.body;
        if !body.is_object() {
            return Response::error(422, "object_required");
        }
        match request.path.as_str() {
            "/runtime/control" => {
                let action = match body.get("action").and_then(Value::as_str) {
                    Some("pause") => ControlAction::Pause,
                    Some("resume") => ControlAction::Resume,
                    Some("clear_chat") => ControlAction::ClearChat,
                    Some("estop") => ControlAction::Estop,
                    Some("reset") => ControlAction::Reset,
                    _ => return Response::error(422, "invalid_control"),
                };
                if body.as_object().unwrap().len() != 1 {
                    return Response::error(422, "unexpected_control_fields");
                }
                match self.control(action) {
                    Ok(value) => Response::ok(value),
                    Err(code) => Response::error(409, code),
                }
            }
            "/send" | "/llm" => {
                let sync = request.path == "/llm";
                let kind = body.get("type").and_then(Value::as_str).unwrap_or(if sync {
                    "chatgpt"
                } else {
                    "comment"
                });
                let data = if sync {
                    &body
                } else {
                    match body.get("data") {
                        Some(value) if value.is_object() => value,
                        _ => return Response::error(422, "invalid_message_data"),
                    }
                };
                let mut actor = match actor_from(data) {
                    Ok(value) => value,
                    Err(code) => return Response::error(422, code),
                };
                if !sync {
                    let cast = match self.config.current_cast() {
                        Ok(value) => value,
                        Err(_) => return Response::error(503, "cast_unavailable"),
                    };
                    if data.get("speaker").or_else(|| data.get("actor")).is_none() && !cast[0] {
                        actor = Character::Pet;
                    }
                    if !cast[usize::from(actor == Character::Pet)] {
                        return Response::error(409, "character_not_visible");
                    }
                }
                let text = match fixed_text(data, "content", 4000) {
                    Ok(value) => value,
                    Err(code) => return Response::error(422, code),
                };
                let username = data
                    .get("username")
                    .and_then(Value::as_str)
                    .unwrap_or("主人")
                    .to_string();
                if username.is_empty()
                    || username.chars().count() > 80
                    || !self.policy.check(&username).allowed
                {
                    return Response::error(422, "invalid_display_name");
                }
                if !self.policy.check(&text).allowed {
                    return Response::error(422, "content_rejected");
                }
                if !sync && matches!(kind, "reread" | "reread_top_priority" | "replay") {
                    let state = self.core.lock().unwrap().status();
                    if state.mode != Mode::Running {
                        return Response::error(409, "not_running");
                    }
                    let result = if kind == "replay" {
                        let Some(path) = data.get("file_path").and_then(Value::as_str) else {
                            return Response::error(422, "missing_asset_path");
                        };
                        match self.capability(
                            "speech.register_asset",
                            state.epoch,
                            actor,
                            json!({"file_path":path}),
                            CAP_TIMEOUT,
                        ) {
                            Ok(asset) => match asset.get("asset_id").and_then(Value::as_str) {
                                Some(id) => self.capability(
                                    "speech.replay",
                                    state.epoch,
                                    actor,
                                    json!({"asset_id":id,"content":text}),
                                    CAP_TIMEOUT,
                                ),
                                None => Err("invalid_asset_receipt"),
                            },
                            Err(code) => Err(code),
                        }
                    } else {
                        self.capability(
                            if kind == "reread_top_priority" {
                                "speech.priority"
                            } else {
                                "speech.enqueue"
                            },
                            state.epoch,
                            actor,
                            json!({"text":text}),
                            CAP_TIMEOUT,
                        )
                    };
                    return match result {
                        Ok(value) => Response::ok(value),
                        Err(code) => Response::error(409, code),
                    };
                }
                let event = match kind {
                    "comment" | "chatgpt" => EventKind::Comment,
                    "tuning" => EventKind::Talk,
                    "gift" => EventKind::Gift,
                    "entrance" => EventKind::Entrance,
                    _ => return Response::error(422, "unsupported_event_type"),
                };
                // This API is an operator-owned local ingress. A visible name
                // is never an identity; platform adapters must supply a stable ID.
                let session = match data.get("session_id") {
                    None => "local_operator".to_owned(),
                    Some(Value::String(value))
                        if !value.is_empty()
                            && value.len() <= 120
                            && !value.chars().any(char::is_control) =>
                    {
                        value.clone()
                    }
                    _ => return Response::error(422, "invalid_session"),
                };
                if session.starts_with("__") {
                    return Response::error(422, "reserved_session");
                }
                let mut interaction_recorded = false;
                if !sync {
                    let interaction_kind = match event {
                        EventKind::Gift => Some(InteractionKind::Gift),
                        EventKind::Entrance => Some(InteractionKind::Entrance),
                        EventKind::Comment => Some(InteractionKind::Comment),
                        _ => None,
                    };
                    if let Some(kind) = interaction_kind {
                        let (recorded, duplicate) =
                            match self.record_manual_interaction(data, kind, &username, &text) {
                                Ok(result) => result,
                                Err(response) => return response,
                            };
                        if duplicate {
                            return Response::ok(
                                json!({"accepted":false,"duplicate":true,"simulated":true,"brain_backend":"rust"}),
                            );
                        }
                        interaction_recorded = recorded;
                    }
                }
                let session = if sync {
                    format!("__private_preview__/{session}")
                } else {
                    session
                };
                let text = if event == EventKind::Gift {
                    let quantity = data.get("quantity").and_then(Value::as_u64).unwrap_or(1);
                    if !(1..=10000).contains(&quantity) {
                        return Response::error(422, "invalid_interaction_quantity");
                    }
                    GiftNotice::new(&username, &text, quantity as u32).encode()
                } else {
                    text
                };
                let (sender, receiver) = mpsc::channel();
                match self.admit(
                    event,
                    PendingTurn {
                        actor,
                        username,
                        session,
                        question: text,
                        speak: !sync,
                        show: !sync,
                        autonomous: false,
                        game: false,
                        game_generation: 0,
                        reply: if sync { Some(sender) } else { None },
                    },
                ) {
                    Err(response) => response,
                    Ok(ticket) if !sync => Response::ok(
                        json!({"accepted":true,"ticket":ticket,"brain_backend":"rust","interaction_recorded":interaction_recorded,"simulated":true}),
                    ),
                    Ok(_) => match receiver.recv_timeout(Duration::from_secs(75)) {
                        Ok(Ok(content)) => Response::ok(json!({"content":content})),
                        Ok(Err(code)) => Response::error(
                            if code == "budget_exhausted" { 429 } else { 409 },
                            code,
                        ),
                        Err(_) => Response::error(503, "turn_wait_expired_no_retry"),
                    },
                }
            }
            "/tts" => {
                let actor = match actor_from(&body) {
                    Ok(value) => value,
                    Err(code) => return Response::error(422, code),
                };
                let text = match fixed_text(&body, "content", 1000) {
                    Ok(v) => v,
                    Err(code) => return Response::error(422, code),
                };
                if !self.policy.check(&text).allowed {
                    return Response::error(422, "content_rejected");
                }
                let state = self.core.lock().unwrap().status();
                match self.capability(
                    "speech.synthesize",
                    state.epoch,
                    actor,
                    json!({"text":text}),
                    PROVIDER_TIMEOUT,
                ) {
                    Ok(value) => Response::ok(json!({"result":value})),
                    Err(code) => Response::error(409, code),
                }
            }
            "/music/control" => {
                let (op, args) = match body.get("action").and_then(Value::as_str) {
                    Some("request") => match fixed_text(&body, "keyword", 120) {
                        Ok(query) if self.policy.check(&query).allowed => {
                            ("music.play", json!({"query":query}))
                        }
                        _ => return Response::error(422, "invalid_music_query"),
                    },
                    Some("skip") => ("music.skip", json!({})),
                    Some("stop") => ("music.stop", json!({})),
                    Some("volume") => match body
                        .get("percent")
                        .and_then(Value::as_u64)
                        .filter(|n| *n <= 100)
                    {
                        Some(n) => ("music.volume", json!({"percent":n})),
                        None => return Response::error(422, "invalid_volume"),
                    },
                    _ => return Response::error(422, "invalid_music_control"),
                };
                let epoch = self.core.lock().unwrap().status().epoch;
                match self.capability(op, epoch, Character::Main, args, CAP_TIMEOUT) {
                    Ok(value) => Response::ok(value),
                    Err(code) => Response::error(409, code),
                }
            }
            "/game/control" => {
                let Some(action) = body
                    .get("action")
                    .and_then(Value::as_str)
                    .filter(|value| matches!(*value, "resume" | "pause" | "takeover" | "estop"))
                else {
                    return Response::error(422, "invalid_game_control");
                };
                let actor = match actor_from(&body) {
                    Ok(Character::Main) => Character::Main,
                    _ => return Response::error(403, "main_character_required"),
                };
                let _game_control = self.game_control.lock().unwrap();
                let state = self.core.lock().unwrap().status();
                self.game_auto.store(false, Ordering::SeqCst);
                let generation = self.game_generation.fetch_add(1, Ordering::SeqCst) + 1;
                if action == "resume" && state.mode != Mode::Running {
                    return Response::error(409, "resume_chat_before_game");
                }
                match self.capability(
                    "game.control",
                    state.epoch,
                    actor,
                    json!({"action":action,"game_generation":generation}),
                    CAP_TIMEOUT,
                ) {
                    Ok(value) => {
                        let _owner = self.owner.lock().unwrap();
                        let current = self.core.lock().unwrap().status();
                        if current.epoch != state.epoch
                            || self.game_generation.load(Ordering::SeqCst) != generation
                        {
                            return Response::error(409, "game_generation_cancelled");
                        }
                        if value.get("game_generation").and_then(Value::as_u64) != Some(generation)
                        {
                            return Response::error(503, "invalid_game_receipt");
                        }
                        self.game_auto.store(action == "resume", Ordering::SeqCst);
                        Response::ok(value)
                    }
                    Err(code) => Response::error(409, code),
                }
            }
            "/callback" => {
                if body.get("type").and_then(Value::as_str) != Some("audio_playback_completed") {
                    return Response::error(422, "unsupported_callback");
                }
                Response::ok(json!({"accepted":true}))
            }
            _ => Response::error(404, "unknown_route"),
        }
    }
}

fn serve_connection(mut stream: TcpStream, app: Arc<App>) {
    let response = http::read_request(
        &mut stream,
        app.config.port,
        &app.config.origins,
        &app.config.stage_origin,
    );
    match response {
        Ok((request, origin)) => {
            http::write_response(&mut stream, app.route(request), origin.as_ref())
        }
        Err(status) => http::write_response(
            &mut stream,
            Response::error(status, "http_request_rejected"),
            None,
        ),
    }
    app.connections.fetch_sub(1, Ordering::SeqCst);
}

fn conversation_loop(app: Arc<App>) {
    let mut due = [
        Instant::now() + app.config.autonomy[0].interval,
        Instant::now() + app.config.autonomy[1].interval,
    ];
    while app.running.load(Ordering::SeqCst) {
        if !app.rpc.is_healthy() {
            app.pause_after_failure("capability_worker_unavailable");
            break;
        }
        let (start_epoch, start) = {
            let mut core = app.core.lock().unwrap();
            (core.status().epoch, core.start_turn(app.started.elapsed()))
        };
        match start {
            Ok(TurnStart::Model(request)) => {
                let pending = app.pending.lock().unwrap().remove(&request.id.ticket());
                match pending {
                    Some(pending) => app.process_model(request, pending),
                    None => {
                        let _ = app.core.lock().unwrap().fail_model(request.id);
                        app.pause_after_failure("missing_turn_delivery");
                    }
                }
            }
            Ok(TurnStart::Completed { ticket, turn }) => {
                let pending = app.pending.lock().unwrap().remove(&ticket);
                if let Some(pending) = pending {
                    app.callback(&pending, &pending.question, false);
                    app.complete(pending, turn);
                } else {
                    app.pause_after_failure("missing_turn_delivery");
                }
            }
            Err(CoreError::Runtime(
                RuntimeError::NoPending
                | RuntimeError::NotRunning
                | RuntimeError::InflightBusy
                | RuntimeError::SpeechRateLimited,
            )) => {
                let state = app.core.lock().unwrap().status();
                if state.mode == Mode::Running && state.pending == 0 && !state.inflight {
                    for (index, next) in due.iter_mut().enumerate() {
                        let settings = &app.config.autonomy[index];
                        if !settings.enabled || Instant::now() < *next {
                            continue;
                        }
                        *next = Instant::now() + settings.interval;
                        let actor = if index == 0 {
                            Character::Main
                        } else {
                            Character::Pet
                        };
                        let Ok(cast) = app.config.current_cast() else {
                            continue;
                        };
                        if !cast[index] {
                            continue;
                        }
                        let Ok(audio) = app.query("speech.status", actor) else {
                            continue;
                        };
                        if audio.get("speech_active").and_then(Value::as_bool) != Some(false)
                            || audio.get("queued_speech").and_then(Value::as_u64) != Some(0)
                            || audio.get("queued_synthesis").and_then(Value::as_u64) != Some(0)
                        {
                            *next = Instant::now() + Duration::from_secs(1);
                            continue;
                        }
                        let is_game = index == 0 && app.game_auto.load(Ordering::SeqCst);
                        let question = if is_game {
                            "继续根据当前画面推进店铺经营，只做一个可核验的小动作。"
                        } else {
                            "根据最近的公开交流，自然接一个话题；没有合适内容时简短回应即可。"
                        }
                        .to_string();
                        let _ = app.admit(
                            EventKind::Autonomous,
                            PendingTurn {
                                actor,
                                username: "__autonomous__".into(),
                                session: "__autonomous__".into(),
                                question,
                                speak: true,
                                show: true,
                                autonomous: true,
                                game: is_game,
                                game_generation: 0,
                                reply: None,
                            },
                        );
                        break;
                    }
                }
                thread::sleep(Duration::from_millis(100));
            }
            Err(error) => {
                let code = if matches!(error, CoreError::Runtime(RuntimeError::BudgetExhausted)) {
                    "budget_exhausted"
                } else {
                    error.code()
                };
                app.pause_failure_epoch(code, start_epoch);
                thread::sleep(Duration::from_millis(100));
            }
        }
    }
    app.reject_pending("core_stopped");
}

pub fn run(mut config: HostConfig) -> Result<(), Box<dyn std::error::Error>> {
    if config.actor_ids != ["main", "pet"] || config.channels != ["live", "live"] {
        return Err(io::Error::other("unsupported_character_scope_no_implicit_remap").into());
    }
    if config.no_audio && !config.mock_provider {
        return Err(io::Error::other("no_audio_requires_mock_provider").into());
    }
    let boot = new_boot_id()?;
    config.core.boot_id = boot.clone();
    let rules = &config.policy_library;
    let policy = Policy::from_json(rules, Some(&config.content_safety));
    if !policy.ready() {
        return Err(io::Error::other("policy_unavailable").into());
    }
    let mut core = ConversationCore::new(
        config.runtime.clone(),
        config.core.clone(),
        config.personas.clone(),
        MemoryStore::open(&config.database)?,
        Policy::from_json(rules, Some(&config.content_safety)),
    )?;
    for (actor, settings) in [Character::Main, Character::Pet]
        .into_iter()
        .zip(config.actor_memory.iter().cloned())
    {
        core.configure_character_memory(actor, settings)?;
    }
    let memory = MemoryEngine::new(LongTermStore::open_existing(&config.database)?)
        .with_history_search(HistorySearch::open_existing(&config.database)?);
    core.attach_memory_engine(memory)?;
    let broadcast = BroadcastStore::open_existing(&config.database)?;
    let mut command = Command::new(&config.python);
    command
        .current_dir(&config.root)
        .env("PYTHONPATH", config.root.join("src"))
        .env("LUNA_CONFIG_PATH", &config.config_path)
        .env("LUNA_LINUX_LIPSYNC", "1")
        .arg("-m")
        .arg("capabilities")
        .arg("--mode")
        .arg(if config.mock_provider || config.no_audio {
            "mock"
        } else {
            "live"
        })
        .arg("--config")
        .arg(&config.config_path)
        .arg("--root")
        .arg(&config.root);
    let worker = WorkerRpc::spawn(command)?;
    let rpc = worker.client();
    let hello = rpc.call("hello", json!({}), Duration::from_secs(15))?;
    if hello.get("ready").and_then(Value::as_bool) != Some(true) {
        return Err(io::Error::other("capability_not_ready").into());
    }
    rpc.call(
        "owner.register",
        json!({"boot_id":boot,"epoch":0}),
        CAP_TIMEOUT,
    )?;
    // The native owner always starts paused, including profiles saved while running.
    // Reconcile the worker before exposing readiness; only an operator resumes.
    core.control(ControlAction::Pause)?;
    let epoch = core.status().epoch;
    if epoch > 0 {
        rpc.call(
            "control",
            json!({"boot_id":boot,"epoch":epoch,"action":"pause"}),
            CAP_TIMEOUT,
        )?;
    }
    let listener = TcpListener::bind(("127.0.0.1", config.port))?;
    listener.set_nonblocking(true)?;
    let app = Arc::new(App {
        config: Arc::new(config),
        core: Mutex::new(core),
        policy,
        boot,
        rpc,
        worker: Mutex::new(worker),
        owner: Mutex::new(()),
        game_control: Mutex::new(()),
        pending: Mutex::new(HashMap::new()),
        running: AtomicBool::new(true),
        game_auto: AtomicBool::new(false),
        memory_degraded: AtomicBool::new(false),
        game_generation: AtomicU64::new(0),
        started: Instant::now(),
        last_error: Mutex::new(""),
        connections: AtomicUsize::new(0),
        recent: Mutex::new([VecDeque::new(), VecDeque::new()]),
        broadcast: Mutex::new(broadcast),
        broadcast_connection: Mutex::new((FeedConnection::Disconnected, 0)),
    });
    let engine = {
        let app = app.clone();
        thread::spawn(move || conversation_loop(app))
    };
    let event_source = if app.config.companion_events_enabled {
        let app = app.clone();
        Some(thread::spawn(move || events::poll_loop(app)))
    } else {
        None
    };
    eprintln!("rust_broadcaster_ready");
    while app.running.load(Ordering::SeqCst) {
        match listener.accept() {
            Ok((mut stream, _)) => {
                if app.connections.fetch_add(1, Ordering::SeqCst) >= 32 {
                    app.connections.fetch_sub(1, Ordering::SeqCst);
                    http::write_response(
                        &mut stream,
                        Response::error(503, "connection_limit"),
                        None,
                    );
                    continue;
                }
                let app = app.clone();
                thread::spawn(move || serve_connection(stream, app));
            }
            Err(error) if error.kind() == io::ErrorKind::WouldBlock => {
                thread::sleep(Duration::from_millis(20))
            }
            Err(_) => break,
        }
    }
    app.running.store(false, Ordering::SeqCst);
    app.reject_pending("core_stopped");
    app.worker.lock().unwrap().close();
    let _ = engine.join();
    if let Some(source) = event_source {
        let _ = source.join();
    }
    Err(io::Error::other("capability_owner_stopped").into())
}
