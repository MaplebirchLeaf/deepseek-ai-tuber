use super::{
    config::HostConfig,
    game,
    game_state::GameState,
    http::{self, Request, Response},
    load_game_guidance, new_boot_id,
};
mod events;
mod game_learning;
mod game_progress;
mod gift_queue;
mod planning;
mod room_context;
mod song_lane;
mod welcome;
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
    rpc::{RpcClient, RpcError, WorkerRpc},
    runtime::{Character, ControlAction, EventKind, Mode, RuntimeError},
    thinking::{TaskKind, ThinkingError, ThinkingLevel, ThinkingSession},
};
use game_learning::GameLearning;
use game_progress::{GameProgress, ProgressScope};
use planning::GamePlanning;
use room_context::RoomContext;
use serde_json::{Value, json};
use std::{
    collections::HashMap,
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
const PROVIDER_RECOVERY_COOLDOWN: Duration = Duration::from_secs(30);
const AUTONOMOUS_CHAT_PROMPT: &str = "这是运行时安排的自主发言机会，不是新观众的提问，也不是要求重答的留言清单。只接有值得补充的新内容；已经回应的旧留言和玩笑不换个说法再答。欢迎和感谢看实际事件自然变化，不为填满安静追加反问、安慰、加油或自我介绍。";

fn autonomy_interval(configured: Duration, game: bool) -> Duration {
    if game {
        configured
    } else {
        configured.max(Duration::from_secs(30))
    }
}

#[derive(Default)]
struct GameNarrationClock {
    last: Option<(u64, u64, Duration)>,
}

#[derive(Default)]
struct StageClock(Option<(u64, Duration)>);
impl StageClock {
    fn reserve(&mut self, epoch: u64, now: Duration) -> bool {
        if self.0.is_some_and(|(previous, at)| {
            previous == epoch
                && now
                    .checked_sub(at)
                    .is_none_or(|elapsed| elapsed < Duration::from_secs(8))
        }) {
            return false;
        }
        // Reserve before I/O: an uncertain outcome must not be replayed.
        self.0 = Some((epoch, now));
        true
    }
}

#[cfg(test)]
mod stage_clock_tests {
    use super::*;
    #[test]
    fn failed_or_uncertain_attempts_cannot_bypass_the_bounded_stage_cooldown() {
        let mut clock = StageClock::default();
        assert!(clock.reserve(1, Duration::ZERO));
        assert!(!clock.reserve(1, Duration::from_millis(7999)));
        assert!(clock.reserve(1, Duration::from_secs(8)));
        assert!(!clock.reserve(1, Duration::from_secs(7)));
        assert!(clock.reserve(2, Duration::from_secs(8)));
    }
}
impl GameNarrationClock {
    fn ready(&self, epoch: u64, generation: u64, now: Duration) -> bool {
        self.last.is_none_or(|(last_epoch, last_generation, at)| {
            last_epoch != epoch
                || last_generation != generation
                || now
                    .checked_sub(at)
                    .is_some_and(|elapsed| elapsed >= Duration::from_secs(15))
        })
    }
    fn delivered(&mut self, epoch: u64, generation: u64, now: Duration) {
        self.last = Some((epoch, generation, now));
    }
}
struct PendingTurn {
    actor: Character,
    username: String,
    session: String,
    question: String,
    speak: bool,
    show: bool,
    autonomous: bool,
    viewer_comment: bool,
    gift_visual_reserved: bool,
    game: bool,
    game_generation: u64,
    public_room: Option<String>,
    reply: Option<mpsc::Sender<Result<String, &'static str>>>,
}
impl PendingTurn {
    fn is_cohost(&self) -> bool {
        self.autonomous && !self.game && self.public_room.is_some() && self.session == "__cohost__"
    }
    fn memory_session(&self) -> String {
        // Only the owned durable poller sets public_room. Keep the room-bound
        // event session for provenance/batching, but a proven platform viewer
        // retains their own actor/channel memory after the room reader restarts.
        if !self.autonomous
            && !self.game
            && let Some(room) = self.public_room.as_deref()
            && room_context::event_room(&self.session).as_deref() == Some(room)
            && let Some(viewer) = self.session.strip_prefix(&format!("companion:{room}:"))
            && viewer.len() == 64
            && viewer
                .bytes()
                .all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(&c))
        {
            return format!("companion_viewer:{viewer}");
        }
        self.session.clone()
    }
    fn viewer_display_name(&self) -> Option<&str> {
        (!self.autonomous
            && !self.game
            && self.public_room.is_some()
            && room_context::event_room(&self.session) == self.public_room)
            .then_some(self.username.as_str())
    }
    fn public_question(&self) -> String {
        match self.viewer_display_name() {
            Some(name) => {
                let quoted = json!({"viewer_display_name":name,"text":self.question}).to_string();
                if quoted.chars().count() <= 4000 {
                    quoted
                } else {
                    self.question.clone()
                }
            }
            None => self.question.clone(),
        }
    }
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
    game_state_read: Mutex<()>,
    pending: Mutex<HashMap<u64, PendingTurn>>,
    running: AtomicBool,
    game_auto: AtomicBool,
    game_last_error: Mutex<&'static str>,
    memory_degraded: AtomicBool,
    game_generation: AtomicU64,
    game_feedback: Mutex<Option<Value>>,
    game_learning: Mutex<GameLearning>,
    game_progress: Mutex<GameProgress>,
    game_narration: Mutex<GameNarrationClock>,
    stage_clock: Mutex<StageClock>,
    started: Instant,
    last_error: Mutex<&'static str>,
    provider_failures: Mutex<[u8; 2]>,
    provider_cooldowns: Mutex<[Option<(u64, Instant)>; 2]>,
    provider_outages: Mutex<[bool; 2]>,
    game_planning: Mutex<Option<GamePlanning>>,
    planning_yields: AtomicU64,
    connections: AtomicUsize,
    room_context: Mutex<RoomContext>,
    audience_waiting: AtomicBool,
    audience_due: AtomicBool,
    welcome_fallback_next: AtomicUsize,
    degraded_notice: Mutex<Option<(u64, Instant)>>,
    broadcast: Mutex<BroadcastStore>,
    broadcast_connection: Mutex<(FeedConnection, u64)>,
}
fn speech_dispatched(receipt: &Value) -> bool {
    receipt.get("accepted").and_then(Value::as_bool) == Some(true)
        && receipt.get("state").and_then(Value::as_str) == Some("dispatched")
}
fn provider_data_error(error: ThinkingError) -> bool {
    matches!(
        error,
        ThinkingError::Codec(_)
            | ThinkingError::InvalidReasoning
            | ThinkingError::InvalidPreface
            | ThinkingError::TraceLimit
            | ThinkingError::DuplicateTool
            | ThinkingError::UnauthorizedTool
    )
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
        let failures = *self.provider_failures.lock().unwrap();
        let retry_after = self.provider_retry_after(state.epoch);
        let (connection, heartbeat) = *self.broadcast_connection.lock().unwrap();
        let source = clock_seconds()
            .map(|now| connection.with_freshness(heartbeat, now))
            .unwrap_or(FeedConnection::Disconnected);
        json!({"brain_backend":"rust","memory_degraded":self.memory_degraded.load(Ordering::SeqCst),"ready":self.rpc.is_healthy(),"mode":match state.mode{Mode::Running=>"running",Mode::Paused=>"paused",Mode::Estopped=>"estopped"},"public_source_state":source.source_label(),"epoch":state.epoch,"playback_epoch":state.playback_epoch,"sound_epoch":state.sound_epoch,"pending":state.pending,"inflight":state.inflight,"cancelling":state.cancelling,"max_pending":self.config.runtime.max_pending,"min_interval_seconds":self.config.runtime.min_input_interval.as_secs_f64(),"audio_muted":state.audio_muted,"supported_player":self.config.runtime.supported_player,"rejected_count":state.rejected_count,"last_rejection":state.last_rejection.map(|_|"runtime_rejected").unwrap_or(""),"model_requests":state.model_requests,"request_limit":state.request_limit,"provider_mode":if self.config.mock_provider{"mock"}else{"configured"},"media_backend":if self.config.mock_provider||self.config.no_audio{"mock"}else{"python-capability"},"last_error":*self.last_error.lock().unwrap(),"game_last_error":*self.game_last_error.lock().unwrap(),"provider_failures":{"main":failures[0],"pet":failures[1]},"provider_retry_after_seconds":{"main":retry_after[0],"pet":retry_after[1]},"game_planning_yields":self.planning_yields.load(Ordering::SeqCst),"provider_circuit_open":{"main":failures[0]>=3 && (state.mode != Mode::Running || retry_after[0]>0),"pet":failures[1]>=3 && (state.mode != Mode::Running || retry_after[1]>0)},"game_progress":self.game_progress.lock().unwrap().summary(),"token_usage":crate::usage::snapshot(&self.config.database,&self.boot),"uptime_seconds":self.started.elapsed().as_secs()})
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
        // Operator inspection and a planner must not collide at the worker's
        // single read slot. This lock is independent of pause/estop authority.
        let _state_read = (op == "game.state").then(|| self.game_state_read.lock().unwrap());
        let epoch = self.core.lock().unwrap().status().epoch;
        // Reader has its own 3s deadline plus two bounded session checks.
        // Leave RPC delivery margin without weakening transport fail-closed.
        let timeout = if op == "game.state" {
            Duration::from_secs(8)
        } else {
            CAP_TIMEOUT
        };
        self.rpc
            .call(
                op,
                json!({"boot_id":self.boot,"epoch":epoch,"actor":actor_name(actor)}),
                timeout,
            )
            .map_err(|e| e.code())
    }
    fn control(&self, action: ControlAction) -> Result<Value, &'static str> {
        let _owner = self.owner.lock().unwrap();
        *self.provider_failures.lock().unwrap() = [0; 2];
        *self.provider_cooldowns.lock().unwrap() = [None; 2];
        *self.provider_outages.lock().unwrap() = [false; 2];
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
        *self.game_feedback.lock().unwrap() = None;
        self.game_learning.lock().unwrap().clear();
        self.game_progress.lock().unwrap().clear();
        self.room_context.lock().unwrap().clear();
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
    fn provider_circuit_open(&self, actor: Character) -> bool {
        let state = self.core.lock().unwrap().status();
        let index = usize::from(actor == Character::Pet);
        self.provider_failures.lock().unwrap()[index] >= 3
            && (state.mode != Mode::Running || self.provider_retry_after(state.epoch)[index] != 0)
    }
    fn provider_retry_after(&self, epoch: u64) -> [u64; 2] {
        let now = Instant::now();
        self.provider_cooldowns.lock().unwrap().map(|cooldown| {
            cooldown
                .filter(|(seen_epoch, _)| *seen_epoch == epoch)
                .map(|(_, deadline)| deadline.saturating_duration_since(now))
                .map_or(0, |left| {
                    left.as_secs() + u64::from(left.subsec_nanos() != 0)
                })
        })
    }
    fn provider_ready(&self, epoch: u64) -> [bool; 2] {
        self.provider_retry_after(epoch).map(|seconds| seconds == 0)
    }
    fn provider_blocked(&self) -> [bool; 2] {
        let epoch = self.core.lock().unwrap().status().epoch;
        self.provider_ready(epoch).map(|ready| !ready)
    }
    fn social_outage_actors(&self) -> [bool; 2] {
        *self.provider_outages.lock().unwrap()
    }
    fn social_comment_actors(&self) -> [bool; 2] {
        let outages = self.social_outage_actors();
        let failures = *self.provider_failures.lock().unwrap();
        [
            outages[0] && failures[0] >= 3,
            outages[1] && failures[1] >= 3,
        ]
    }
    fn turn_ready(&self, epoch: u64) -> [bool; 2] {
        let mut ready = self.provider_ready(epoch);
        let failures = *self.provider_failures.lock().unwrap();
        for index in 0..2 {
            // Drain already admitted leases through the circuit check, rather
            // than replaying old work after recovery. This does no provider I/O.
            ready[index] |= failures[index] >= 3;
        }
        ready
    }
    fn admit(&self, kind: EventKind, mut pending: PendingTurn) -> Result<u64, Response> {
        let public_social = matches!(
            kind,
            EventKind::Comment | EventKind::Gift | EventKind::Entrance
        ) && !pending.game
            && pending.viewer_display_name().is_some()
            && (if kind == EventKind::Comment {
                self.social_comment_actors()
            } else {
                self.social_outage_actors()
            })[usize::from(pending.actor == Character::Pet)];
        if self.provider_circuit_open(pending.actor) && !public_social {
            return Err(Response::error(503, "actor_provider_circuit_open"));
        }
        if !self.policy.check(&pending.username).allowed {
            return Err(Response::error(422, "private_display_name"));
        }
        let scope = MemoryScope::new(actor_name(pending.actor), "live", pending.memory_session())
            .map_err(|_| Response::error(422, "invalid_session"))?;
        let mut core = self.core.lock().unwrap();
        if !public_social
            && !self.provider_ready(core.status().epoch)
                [usize::from(pending.actor == Character::Pet)]
        {
            return Err(Response::error(429, "actor_provider_rate_limited"));
        }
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
        pending.viewer_comment =
            kind == EventKind::Comment && pending.viewer_display_name().is_some();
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
    fn provider_succeeded(&self, actor: Character) {
        self.provider_outages.lock().unwrap()[usize::from(actor == Character::Pet)] = false;
        let failures_cleared = {
            let mut failures = self.provider_failures.lock().unwrap();
            let counter = &mut failures[usize::from(actor == Character::Pet)];
            // The single provider lane admits the next probe only after the
            // actor cooldown. A real success ends that actor's failure streak.
            *counter = 0;
            *failures == [0; 2]
        };
        let epoch = self.core.lock().unwrap().status().epoch;
        if failures_cleared
            && self.provider_ready(epoch) == [true; 2]
            && matches!(
                *self.last_error.lock().unwrap(),
                "thinking_invalid_completion_message"
                    | "thinking_invalid_completion_response"
                    | "thinking_invalid_completion_choice"
                    | "thinking_incomplete_completion"
                    | "thinking_refused_completion"
                    | "thinking_unsupported_finish_reason"
                    | "thinking_invalid_reasoning"
                    | "thinking_invalid_preface"
                    | "thinking_trace_limit"
                    | "thinking_duplicate_tool"
                    | "thinking_unauthorized_tool"
                    | "thinking_invalid_tool_call"
                    | "thinking_unknown_tool"
                    | "thinking_invalid_tool_arguments"
                    | "provider_response_rejected"
                    | "rpc_provider_failed"
                    | "rpc_provider_unavailable"
                    | "rpc_provider_cooling_down"
                    | "rpc_provider_unconfigured"
                    | "rpc_invalid_provider_request"
                    | "rpc_provider_rate_limited"
                    | "rpc_welcome_timeout"
                    | "game_invalid_plan"
                    | "game_invalid_coordinates"
                    | "game_unsupported_action"
                    | "game_unverified_claim"
            )
        {
            *self.last_error.lock().unwrap() = "";
        }
    }
    fn finish_silent_game(&self, id: RequestId, pending: PendingTurn) {
        let _game_control = self.game_control.lock().unwrap();
        let _owner = self.owner.lock().unwrap();
        let mut core = self.core.lock().unwrap();
        let state = core.status();
        let finished = if self.game_current(&pending)
            && state.epoch == id.epoch()
            && state.mode == Mode::Running
        {
            core.finish_silent_game(id).is_ok()
        } else {
            let _ = core.fail_model(id);
            false
        };
        drop(core);
        if finished {
            self.provider_succeeded(Character::Main);
        } else if let Some(reply) = pending.reply {
            let _ = reply.send(Err("generation_cancelled"));
        }
    }
    fn complete(&self, pending: PendingTurn, turn: CompletedTurn, provider_reply: bool) {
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
            if provider_reply {
                self.provider_succeeded(pending.actor);
            }
            if pending.game {
                // A silent game step has no public chat pair to present.
                self.callback(&pending, &pending.question, false);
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
        // A queued visual owns this gift's action even while its receipt is
        // pending/uncertain. Never replay it from the later speech callback.
        let (operation, fields) = match turn
            .speech
            .gift_gesture
            .filter(|_| !pending.gift_visual_reserved)
        {
            Some(gesture) => ("speech.gift", json!({"text":text,"gesture":gesture})),
            None if pending.game => ("speech.background", json!({"text":text})),
            None if !pending.autonomous => ("speech.priority", json!({"text":text})),
            None => ("speech.enqueue", json!({"text":text})),
        };
        match self.capability(
            operation,
            turn.speech.envelope.epoch,
            pending.actor,
            fields,
            CAP_TIMEOUT,
        ) {
            Err(code) => self.pause_failure_epoch(code, turn.speech.envelope.epoch),
            Ok(receipt) if speech_dispatched(&receipt) => {
                if pending.game {
                    self.game_narration.lock().unwrap().delivered(
                        turn.speech.envelope.epoch,
                        pending.game_generation,
                        self.started.elapsed(),
                    );
                }
                if let Some(room) = &pending.public_room {
                    self.record_public_turn(
                        room,
                        turn.speech.envelope.epoch,
                        pending.actor,
                        &pending.public_question(),
                        &text,
                        Some(&pending),
                    );
                }
            }
            Ok(_) => {}
        }
    }
    fn active_public_room(&self, epoch: u64) -> Option<String> {
        let (connection, heartbeat) = *self.broadcast_connection.lock().unwrap();
        if !clock_seconds()
            .is_ok_and(|now| connection.with_freshness(heartbeat, now) == FeedConnection::Live)
        {
            return None;
        }
        self.room_context
            .lock()
            .unwrap()
            .room(epoch)
            .map(str::to_owned)
    }
    fn record_public_turn(
        &self,
        room: &str,
        epoch: u64,
        actor: Character,
        question: &str,
        answer: &str,
        pending: Option<&PendingTurn>,
    ) {
        let game_generation = pending.and_then(|turn| turn.game.then_some(turn.game_generation));
        let _game_control = game_generation.map(|_| self.game_control.lock().unwrap());
        let _owner = self.owner.lock().unwrap();
        let state = self.core.lock().unwrap().status();
        if state.epoch != epoch
            || state.mode != Mode::Running
            || !self.policy.check(question).allowed
            || !self.policy.check(answer).allowed
            || game_generation.is_some_and(|generation| {
                generation != self.game_generation.load(Ordering::SeqCst)
                    || !self.game_auto.load(Ordering::SeqCst)
            })
        {
            return;
        }
        let now = self.started.elapsed();
        let mut context = self.room_context.lock().unwrap();
        context.push(
            room,
            epoch,
            (actor, question.into(), answer.into()),
            now,
            pending.is_some_and(|turn| turn.autonomous),
        );
        if pending.is_some_and(|turn| turn.viewer_comment) {
            context.offer_followup(room, epoch, (actor, question.into(), answer.into()), now);
        }
    }
    fn try_cohost_followup(&self) -> bool {
        let state = self.core.lock().unwrap().status();
        if state.mode != Mode::Running
            || state.pending != 0
            || state.inflight
            || self.audience_waiting.load(Ordering::SeqCst)
            || !self.config.autonomy.iter().all(|settings| settings.enabled)
        {
            return false;
        }
        let Some(room) = self.active_public_room(state.epoch) else {
            return false;
        };
        let Ok(cast) = self.config.current_cast() else {
            return false;
        };
        let candidate = self.room_context.lock().unwrap().cohost_followup(
            &room,
            state.epoch,
            self.started.elapsed(),
            cast,
        );
        let Some(candidate) = candidate else {
            return false;
        };
        if self.provider_blocked()[usize::from(candidate.actor == Character::Pet)] {
            return false;
        }
        let Ok(audio) = self.query("speech.status", candidate.actor) else {
            return false;
        };
        if audio["speech_active"] != false
            || audio["queued_speech"] != 0
            || audio["queued_synthesis"] != 0
        {
            return false;
        }
        let _owner = self.owner.lock().unwrap();
        let current = self.core.lock().unwrap().status();
        if current.epoch != state.epoch
            || current.mode != Mode::Running
            || current.pending != 0
            || current.inflight
            || self.audience_waiting.load(Ordering::SeqCst)
            || self.active_public_room(current.epoch).as_deref() != Some(&room)
        {
            return false;
        }
        let Ok(cast) = self.config.current_cast() else {
            return false;
        };
        if !self
            .room_context
            .lock()
            .unwrap()
            .cohost_followup(&room, current.epoch, self.started.elapsed(), cast)
            .is_some_and(|fresh| fresh.token == candidate.token && fresh.actor == candidate.actor)
        {
            return false;
        }
        let accepted = self
            .admit(
                EventKind::Autonomous,
                PendingTurn {
                    actor: candidate.actor,
                    username: "__autonomous__".into(),
                    session: "__cohost__".into(),
                    question: candidate.question,
                    speak: true,
                    show: true,
                    autonomous: true,
                    viewer_comment: false,
                    gift_visual_reserved: false,
                    game: false,
                    game_generation: 0,
                    public_room: Some(room),
                    reply: None,
                },
            )
            .is_ok();
        if accepted {
            self.room_context
                .lock()
                .unwrap()
                .consume_followup(candidate.token, self.started.elapsed());
        }
        accepted
    }
    fn dispatch_tool(
        &self,
        request: &crate::conversation::ToolRequest,
    ) -> Result<crate::conversation::ToolOutcome, &'static str> {
        use crate::conversation::ToolOutcome;
        if let MusicAction::StagePerform { name } = request.action {
            {
                let _owner = self.owner.lock().unwrap();
                let state = self.core.lock().unwrap().status();
                if request.envelope.actor != Character::Pet
                    || state.mode != Mode::Running
                    || state.epoch != request.envelope.epoch
                    || !self.config.current_cast().is_ok_and(|cast| cast[1])
                    || !self
                        .stage_clock
                        .lock()
                        .unwrap()
                        .reserve(state.epoch, self.started.elapsed())
                {
                    return Ok(ToolOutcome::Rejected);
                }
            }
            return match self.capability(
                "stage.perform",
                request.envelope.epoch,
                Character::Pet,
                json!({"name":name.name()}),
                CAP_TIMEOUT,
            ) {
                Ok(value) if value["status"] == "sent" => Ok(ToolOutcome::Sent),
                Ok(_) => Ok(ToolOutcome::Unavailable),
                Err(_) if self.rpc.is_healthy() => Ok(ToolOutcome::Unavailable),
                Err(code) => Err(code),
            };
        }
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
    fn record_game_action(
        &self,
        id: RequestId,
        pending: &PendingTurn,
        frame: &game::GameFrame,
        action: &game::GameAction,
        result: &Result<Value, &'static str>,
        evidence: (&str, Option<Value>),
    ) -> Result<(), &'static str> {
        let (session_id, before_state) = evidence;
        // Control changes cannot race a diagnostic into a delivered receipt.
        let _game_control = self.game_control.lock().unwrap();
        let _owner = self.owner.lock().unwrap();
        let state = self.core.lock().unwrap().status();
        let current =
            self.game_current(pending) && state.epoch == id.epoch() && state.mode == Mode::Running;
        let mut record = game::action_diagnostic(action, frame, result, current);
        if record["frames"]["session_id"]
            .as_str()
            .is_some_and(|value| value != session_id)
        {
            record["result"] = json!("receipt_invalid");
            record["frames"] = Value::Null;
        }
        record["boot_id"] = json!(self.boot);
        record["epoch"] = json!(id.epoch());
        record["game_generation"] = json!(pending.game_generation);
        record["session_id"] = json!(session_id);
        record["model_request"] = json!(state.model_requests);
        if self.config.runtime_storage_enabled {
            game::persist_action_diagnostic(&self.config.database, &record)?;
        }
        let invalid = record["result"] == "receipt_invalid";
        if current && !invalid {
            self.game_learning.lock().unwrap().delivered(
                &record,
                before_state.clone(),
                format!("{}:{}:{}", self.boot, id.epoch(), id.ticket()),
            );
            let mut progress = self.game_progress.lock().unwrap();
            progress.delivered(&record, before_state);
            if matches!(record["operation"].as_str(), Some("none" | "observe")) {
                progress.note_idle();
            }
        }
        *self.game_feedback.lock().unwrap() = if current && !invalid {
            Some(record)
        } else {
            None
        };
        if invalid {
            Err("game_diagnostic_invalid")
        } else {
            Ok(())
        }
    }
    fn process_model(&self, mut request: ModelRequest, pending: PendingTurn) {
        // Already queued turns must not bypass the same actor circuit checked
        // at admission. A healthy peer keeps its own turn and memory scope.
        if self.provider_blocked()[usize::from(pending.actor == Character::Pet)] {
            if self.can_degrade_social(request.id, &pending)
                && self.social_outage_actors()[usize::from(pending.actor == Character::Pet)]
            {
                self.complete_degraded_social(request.id, pending, false);
                return;
            }
            let _ = self.core.lock().unwrap().fail_model(request.id);
            if let Some(reply) = pending.reply {
                let _ = reply.send(Err("actor_provider_circuit_open"));
            }
            return;
        }
        if pending.autonomous
            && !pending.game
            && (pending.public_room.is_none()
                || self.active_public_room(request.id.epoch()) != pending.public_room)
        {
            let _ = self.core.lock().unwrap().fail_model(request.id);
            return; // Idle topics cannot start paid I/O after the room goes offline.
        }
        if pending.autonomous {
            let index = usize::from(pending.actor == Character::Pet);
            let context = self.core.lock().unwrap().add_autonomous_context(
                request.id,
                &self.config.autonomy[index].goal,
                &[],
            );
            match context {
                Ok(value) => request = value,
                Err(_) => {
                    self.fail_turn(request.id, pending, "autonomous_context_rejected");
                    return;
                }
            }
        }
        if let Some(room) = &pending.public_room {
            let mut recent = {
                let mut context = self.room_context.lock().unwrap();
                if pending.game {
                    context.planning_snapshot(room, request.id.epoch(), self.started.elapsed())
                } else {
                    context.snapshot(room, request.id.epoch(), self.started.elapsed())
                }
            };
            let mut received = clock_seconds()
                .ok()
                .and_then(|now| {
                    let broadcast = self.broadcast.lock().unwrap();
                    if pending.autonomous {
                        broadcast.recent_autonomous_comments(room, now, &self.policy)
                    } else {
                        broadcast.recent_comments(room, now, &self.policy)
                    }
                    .ok()
                })
                .unwrap_or_default();
            // Point-song commands have their own one-shot lane. An idle/game
            // turn must not turn that historical background into a new task.
            if pending.autonomous {
                events::filter_autonomous_song_context(&mut recent, &mut received);
            }
            let context = self.core.lock().unwrap().add_public_context(
                request.id,
                &recent,
                pending.viewer_display_name(),
                &received,
            );
            match context {
                Ok(value) => request = value,
                Err(_) => {
                    self.fail_turn(request.id, pending, "room_context_rejected");
                    return;
                }
            }
        }
        if !pending.game {
            self.callback(&pending, &pending.question, false);
        }
        if pending.is_cohost() {
            request.max_output_tokens = request.max_output_tokens.min(256);
            request.music_tools = false;
            request.stage_tools = false;
        }
        let brief_social = {
            let core = self.core.lock().unwrap();
            core.is_gift_turn(request.id) || core.is_entrance_turn(request.id)
        };
        let level = if brief_social || pending.is_cohost() {
            ThinkingLevel::Off // Short thanks, welcomes and asides leave room for viewers.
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
        let mut game_session = None;
        let mut previous_action = None;
        let mut game_state = None;
        let mut game_memories = Vec::new();
        let mut game_reference = None;
        let mut progress_view = None;
        let mut progress_error = None;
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
                    self.fail_game_observation(request.id, pending, code);
                    return;
                }
            }
            if self.yield_observed_game_for_audience(request.id, &pending) {
                return;
            }
            game_session = self
                .query("game.status", Character::Main)
                .ok()
                .and_then(|state| game::session_identity(&state));
            let Some(session_id) = game_session.as_ref() else {
                self.fail_game_observation(request.id, pending, "game_session_unavailable");
                return;
            };
            if self.yield_observed_game_for_audience(request.id, &pending) {
                return;
            }
            if !self.config.mock_provider {
                let state = self.query("game.state", Character::Main).and_then(|value| {
                    let now = SystemTime::now()
                        .duration_since(UNIX_EPOCH)
                        .map_err(|_| "game_state_clock_unavailable")?
                        .as_millis() as u64;
                    GameState::from_worker(&value, session_id, now)
                });
                match state {
                    Ok(value) => game_state = Some(value),
                    Err(code) => {
                        self.fail_game_observation(request.id, pending, code);
                        return;
                    }
                }
            }
            if self.yield_observed_game_for_audience(request.id, &pending) {
                return;
            }
            // Optional reference I/O never substitutes for this turn's fresh
            // capture and typed state. It returns immediately while HTTP runs
            // in the capability's one bounded background slot.
            if game_state.is_some() && self.game_current(&pending) {
                game_reference = self
                    .capability(
                        "game.reference.status",
                        request.id.epoch(),
                        Character::Main,
                        json!({"game_generation":pending.game_generation}),
                        CAP_TIMEOUT,
                    )
                    .ok()
                    .filter(|value| {
                        game::validate_reference_receipt(
                            value,
                            &self.boot,
                            request.id.epoch(),
                            pending.game_generation,
                            session_id,
                        )
                        .is_ok()
                    });
            }
            if let Some(state) = &game_state {
                let _game_control = self.game_control.lock().unwrap();
                let _owner = self.owner.lock().unwrap();
                let current = self.core.lock().unwrap().status();
                if self.game_current(&pending)
                    && current.epoch == request.id.epoch()
                    && current.mode == Mode::Running
                    && let Ok(projection) = SystemTime::now()
                        .duration_since(UNIX_EPOCH)
                        .map_err(|_| "game_state_clock_unavailable")
                        .and_then(|now| state.projection(now.as_millis() as u64))
                {
                    let now_ms = SystemTime::now()
                        .duration_since(UNIX_EPOCH)
                        .map(|now| now.as_millis() as u64)
                        .unwrap_or_default();
                    match self.game_progress.lock().unwrap().observe(
                        ProgressScope {
                            boot_id: &self.boot,
                            epoch: request.id.epoch(),
                            generation: pending.game_generation,
                            session_id,
                        },
                        &projection,
                        game_reference.as_ref(),
                        now_ms,
                    ) {
                        Ok(view) => progress_view = Some(view),
                        Err(code) => progress_error = Some(code),
                    }
                    game_memories = self.game_learning.lock().unwrap().observe(
                        request.id.epoch(),
                        pending.game_generation,
                        session_id,
                        &projection,
                    );
                    if let Some(frame) = &frame {
                        game_memories.retain(|memory| {
                            memory["action"]["width"] == frame.width()
                                && memory["action"]["height"] == frame.height()
                        });
                    }
                }
            }
            let mut feedback = self.game_feedback.lock().unwrap();
            previous_action = feedback.as_ref().and_then(|record| {
                game::scoped_feedback(
                    record,
                    request.id.epoch(),
                    pending.game_generation,
                    session_id,
                )
            });
            if previous_action.is_none() {
                *feedback = None;
            }
        }
        if let Some(code) = progress_error {
            self.fail_game_observation(request.id, pending, code);
            return;
        }
        loop {
            // A role may be hidden after admission while an earlier turn is
            // running. Recheck before every provider call, including tool
            // follow-ups; discard this ticket without rerouting or retrying.
            if pending.show
                && !self
                    .config
                    .current_cast()
                    .is_ok_and(|cast| cast[usize::from(pending.actor == Character::Pet)])
            {
                let _ = self.core.lock().unwrap().fail_model(request.id);
                if let Some(reply) = pending.reply {
                    let _ = reply.send(Err("character_not_visible"));
                }
                return;
            }
            if pending.autonomous
                && !pending.game
                && (pending.public_room.is_none()
                    || self.active_public_room(request.id.epoch()) != pending.public_room)
            {
                let _ = self.core.lock().unwrap().fail_model(request.id);
                return;
            }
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
            // Chat turns carry no image/state. Old narration must not become
            // an observation, including while game autonomy is unavailable.
            if !pending.game
                && game::add_chat_context(&mut body, self.game_auto.load(Ordering::SeqCst)).is_err()
            {
                self.fail_turn(request.id, pending, "game_identity_context_rejected");
                return;
            }
            if let Some(frame) = &frame
                && game::augment_request(&mut body, frame, &load_game_guidance(&self.config.root))
                    .is_err()
            {
                self.fail_turn(request.id, pending, "game_plan_context_rejected");
                return;
            }
            if let Some(feedback) = &previous_action
                && game::add_action_feedback(&mut body, feedback).is_err()
            {
                self.fail_turn(request.id, pending, "game_feedback_rejected");
                return;
            }
            if let Some(state) = &game_state {
                let result = SystemTime::now()
                    .duration_since(UNIX_EPOCH)
                    .map_err(|_| "game_state_clock_unavailable")
                    .and_then(|now| state.augment(&mut body, now.as_millis() as u64));
                if let Err(code) = result {
                    self.fail_game_observation(request.id, pending, code);
                    return;
                }
            }
            if let (Some(reference), Some(session_id)) = (&game_reference, &game_session) {
                let result = game::add_reference_context(
                    &mut body,
                    reference,
                    &self.boot,
                    request.id.epoch(),
                    pending.game_generation,
                    session_id,
                );
                if result.is_err() {
                    eprintln!("GAME_REFERENCE_REJECTED invalid_optional_context");
                } else if reference["status"] == "ready" {
                    // Fixed typed metadata only; no title, query or reference text.
                    eprintln!(
                        "GAME_REFERENCE_CONTEXT source={} ok={} read={}",
                        if reference["result"]["source_kind"] == "verified_local_guide" {
                            "local_guide"
                        } else {
                            "wiki"
                        },
                        reference["result"]["ok"] == true,
                        reference["operation"] == "game_wiki_read"
                    );
                }
            }
            if let Some(view) = &progress_view
                && view.augment(&mut body).is_err()
            {
                self.fail_game_observation(request.id, pending, "game_progress_context_rejected");
                return;
            }
            game_learning::augment(&mut body, &game_memories);
            if pending.game && self.yield_observed_game_for_audience(request.id, &pending) {
                return;
            }
            let provider_started = Instant::now();
            let (result, yielded) = self.provider_call(&request, &pending, body);
            // Fixed numeric timing only: no prompt, answer, endpoint or viewer.
            eprintln!(
                "TURN_TIMING {{\"phase\":\"model\",\"actor\":\"{}\",\"epoch\":{},\"ticket\":{},\"round\":{},\"elapsed_ms\":{},\"ok\":{},\"yielded\":{}}}",
                actor_name(pending.actor),
                request.id.epoch(),
                request.id.ticket(),
                request.id.round(),
                provider_started.elapsed().as_millis(),
                result.is_ok(),
                yielded
            );
            if yielded && self.rpc.is_healthy() {
                if !self.config.mock_provider
                    && !matches!(&result, Err(RpcError::WorkerProviderCoolingDown))
                {
                    let completion = result
                        .as_ref()
                        .ok()
                        .and_then(|raw| raw.get("completion"))
                        .unwrap_or(&Value::Null);
                    if crate::usage::record(
                        &self.config.database,
                        &self.boot,
                        &format!(
                            "{}:{}:{}",
                            request.id.epoch(),
                            request.id.ticket(),
                            request.id.round()
                        ),
                        actor_name(pending.actor),
                        completion,
                    )
                    .is_err()
                    {
                        eprintln!("usage_record_failed");
                    }
                }
                self.planning_yields.fetch_add(1, Ordering::SeqCst);
                // A real 429 may win the cancellation race. It still revokes
                // this plan, and its actor-only scheduling hint must survive.
                if let Err(error @ RpcError::WorkerProviderRateLimited(seconds)) = result {
                    self.skip_unusable_reply(request.id, pending, error.code(), Some(seconds));
                } else {
                    let _ = self.core.lock().unwrap().fail_model(request.id);
                }
                eprintln!("GAME_PLAN_YIELDED audience_priority");
                return; // No game input, speech, archive row or replay of this plan.
            }
            let raw = match result {
                Ok(value) => value,
                Err(error) => {
                    let code = error.code();
                    if error == RpcError::WorkerWelcomeTimeout && self.rpc.is_healthy() {
                        if self.core.lock().unwrap().is_entrance_turn(request.id) {
                            self.complete_welcome_timeout(request.id, pending);
                        } else {
                            self.skip_unusable_reply(request.id, pending, code, None);
                        }
                        return;
                    }
                    // Planning has delivered no game input. A remote provider
                    // failure on a healthy pipe discards only this attempt;
                    // the normal scheduler observes again before the next plan.
                    if let RpcError::WorkerProviderRateLimited(seconds) = error
                        && self.rpc.is_healthy()
                    {
                        self.skip_unusable_reply(request.id, pending, code, Some(seconds));
                    } else if pending.game
                        && matches!(
                            code,
                            "rpc_provider_failed"
                                | "rpc_provider_unavailable"
                                | "rpc_provider_cooling_down"
                                | "rpc_provider_unconfigured"
                                | "rpc_invalid_provider_request"
                        )
                        && self.rpc.is_healthy()
                    {
                        self.skip_unusable_reply(request.id, pending, code, None);
                    } else if pending.game {
                        self.fail_game_observation(request.id, pending, code);
                    } else if matches!(
                        code,
                        "rpc_provider_failed"
                            | "rpc_provider_unavailable"
                            | "rpc_provider_cooling_down"
                            | "rpc_provider_unconfigured"
                            | "rpc_invalid_provider_request"
                    ) {
                        // A follow-up starts only after an accepted, matching tool
                        // receipt. Discarding its missing reply does not replay that
                        // confirmed action or make the other role unsafe to speak.
                        self.skip_unusable_reply(request.id, pending, code, None);
                    } else {
                        self.fail_turn(request.id, pending, code);
                    }
                    return;
                }
            };
            let Some(value) = raw.get("completion") else {
                if pending.game {
                    self.fail_game_observation(request.id, pending, "invalid_provider_receipt");
                } else {
                    self.fail_turn(request.id, pending, "invalid_provider_receipt");
                }
                return;
            };
            if !self.config.mock_provider
                && crate::usage::record(
                    &self.config.database,
                    &self.boot,
                    &format!(
                        "{}:{}:{}",
                        request.id.epoch(),
                        request.id.ticket(),
                        request.id.round()
                    ),
                    actor_name(pending.actor),
                    value,
                )
                .is_err()
            {
                eprintln!("usage_record_failed");
            }
            let mut provider_data_rejected = false;
            let mut recoverable_reply = false;
            let reply = match &mut thinking {
                Some(session) => session
                    .parse_completion(request.id, value)
                    .map_err(|error| {
                        provider_data_rejected = provider_data_error(error);
                        recoverable_reply = if pending.game {
                            crate::thinking::recoverable_empty_final(error, value)
                                || crate::thinking::recoverable_initial_invalid_tool_reply(
                                    &request, error, value,
                                )
                        } else {
                            // Round zero has not executed any tool. Discard bad
                            // provider data, never host/session-state failures.
                            request.id.round() == 0 && provider_data_rejected
                        };
                        eprintln!(
                            "THINKING_REJECTION {}",
                            crate::thinking::rejection_diagnostic(error, value)
                        );
                        error.code()
                    }),
                None => completion::parse_completion(value).map_err(|_| {
                    provider_data_rejected = true;
                    recoverable_reply = !pending.game && request.id.round() == 0;
                    "provider_response_rejected"
                }),
            };
            let mut reply = match reply {
                Ok(value) => value,
                Err(code) => {
                    if recoverable_reply && self.rpc.is_healthy() {
                        self.skip_unusable_reply(request.id, pending, code, None);
                    } else if pending.game && provider_data_rejected {
                        self.fail_game_observation(request.id, pending, code);
                    } else {
                        self.fail_turn(request.id, pending, code);
                    }
                    return;
                }
            };
            if let Some(frame) = &frame {
                if self.yield_observed_game_for_audience(request.id, &pending) {
                    return;
                }
                if !self.game_current(&pending) {
                    self.cancel_game_turn(request.id, pending);
                    return;
                }
                let ModelReply::Final(text) = reply else {
                    self.fail_game_observation(request.id, pending, "game_plan_expected");
                    return;
                };
                let mut plan = match game::GamePlan::parse(&text, frame) {
                    Ok(plan) => plan,
                    Err(error) => {
                        if self.rpc.is_healthy()
                            && matches!(
                                error,
                                game::GamePlanError::InvalidPlan
                                    | game::GamePlanError::InvalidCoordinates
                                    | game::GamePlanError::UnsupportedAction
                                    | game::GamePlanError::UnverifiedClaim
                            )
                        {
                            self.skip_unusable_reply(request.id, pending, error.code(), None);
                        } else {
                            self.fail_game_observation(request.id, pending, error.code());
                        }
                        return;
                    }
                };
                if !self.policy.check(&plan.commentary).allowed {
                    self.fail_game_observation(request.id, pending, "game_commentary_rejected");
                    return;
                }
                if let Some(view) = &progress_view
                    && (plan.action().reference_rpc().is_none() || !view.allows(plan.action()))
                    && let Some(reference) = view
                        .recovery_reference()
                        .and_then(game::GamePlan::from_reference)
                {
                    // No extra model call or substitute mouse input. Normal valid
                    // reference plans remain the model's; idle observe can recover.
                    plan = reference;
                    eprintln!("GAME_REFERENCE_RECOVERY bounded_readonly");
                }
                if progress_view
                    .as_ref()
                    .is_some_and(|view| !view.allows(plan.action()))
                {
                    // A valid but unsuitable plan is neither a delivered action nor
                    // a provider failure. Yield this turn; never replay it or speak it.
                    if let Some(view) = &progress_view {
                        let operation = plan
                            .action()
                            .reference_rpc()
                            .map(|(op, _)| op)
                            .or_else(|| plan.action().to_rpc().map(|(op, _)| op))
                            .unwrap_or("game.none");
                        eprintln!(
                            "GAME_PROGRESS_DEFER operation={} state={}",
                            operation,
                            serde_json::json!({"lookup_required":view.snapshot()["lookup_required"],
                            "read_required":view.snapshot()["read_required"],
                            "reference_pending":view.snapshot()["reference_pending"],
                            "reference_requests":view.snapshot()["reference_requests"]})
                        );
                    }
                    {
                        let _game_control = self.game_control.lock().unwrap();
                        let _owner = self.owner.lock().unwrap();
                        let current = self.core.lock().unwrap().status();
                        if self.game_current(&pending)
                            && current.epoch == request.id.epoch()
                            && current.mode == Mode::Running
                        {
                            self.game_progress.lock().unwrap().note_idle();
                        }
                    }
                    self.finish_silent_game(request.id, pending);
                    return;
                }
                if let Some((op, mut args)) = plan.action().reference_rpc() {
                    args["game_generation"] = json!(pending.game_generation);
                    let current = self.core.lock().unwrap().status();
                    if !self.game_current(&pending)
                        || current.epoch != request.id.epoch()
                        || current.mode != Mode::Running
                    {
                        self.cancel_game_turn(request.id, pending);
                        return;
                    }
                    let receipt =
                        self.capability(op, request.id.epoch(), Character::Main, args, CAP_TIMEOUT);
                    if !self.rpc.is_healthy() {
                        self.fail_game_observation(
                            request.id,
                            pending,
                            "capability_worker_unavailable",
                        );
                        return;
                    }
                    if receipt.as_ref().ok().is_none_or(|value| {
                        game::validate_reference_receipt(
                            value,
                            &self.boot,
                            request.id.epoch(),
                            pending.game_generation,
                            game_session.as_deref().unwrap_or(""),
                        )
                        .is_err()
                    }) {
                        eprintln!("GAME_REFERENCE_REJECTED optional_lookup_unavailable");
                    } else if let Ok(value) = &receipt {
                        eprintln!(
                            "GAME_REFERENCE_LOOKUP operation={} status={}",
                            op,
                            value["status"].as_str().unwrap_or("invalid")
                        );
                    }
                    {
                        let _game_control = self.game_control.lock().unwrap();
                        let _owner = self.owner.lock().unwrap();
                        let current = self.core.lock().unwrap().status();
                        if self.game_current(&pending)
                            && current.epoch == request.id.epoch()
                            && current.mode == Mode::Running
                        {
                            let mut progress = self.game_progress.lock().unwrap();
                            if receipt.as_ref().ok().is_none_or(|value| {
                                progress.reference_submission(plan.action(), value).is_err()
                            }) {
                                progress.reference_unavailable();
                            }
                        }
                    }
                    // A lookup is neither physical input nor progress evidence.
                    // Its result can only inform the next freshly observed turn.
                    self.finish_silent_game(request.id, pending);
                    return;
                }
                let action_result = if let Some((op, mut args)) = plan.action().to_rpc() {
                    args["game_generation"] = json!(pending.game_generation);
                    {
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
                    }
                } else {
                    Ok(json!({}))
                };
                if let Err(code) = self.record_game_action(
                    request.id,
                    &pending,
                    frame,
                    plan.action(),
                    &action_result,
                    (
                        game_session.as_deref().unwrap_or(""),
                        game_state.as_ref().map(|state| {
                            // The sample was fresh before the model request. It is
                            // retained as historical evidence, not a new live sample.
                            state.evidence()
                        }),
                    ),
                ) {
                    self.fail_turn(request.id, pending, code);
                    return;
                }
                if let Err(code) = action_result {
                    self.fail_turn(request.id, pending, code);
                    return;
                }
                let narration_due = self.game_narration.lock().unwrap().ready(
                    request.id.epoch(),
                    pending.game_generation,
                    self.started.elapsed(),
                );
                // Action delivery and feedback above stay on the game clock;
                // only optional public narration uses this separate cooldown.
                if plan.commentary.is_empty() || !narration_due {
                    self.finish_silent_game(request.id, pending);
                    return;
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
                    self.complete(pending, turn, true);
                    return;
                }
                Ok(NextStep::Tool(tool)) => {
                    let result = match self.dispatch_tool(&tool) {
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
    fn skip_unusable_reply(
        &self,
        id: RequestId,
        pending: PendingTurn,
        code: &'static str,
        retry_after: Option<u16>,
    ) {
        let _game_control = pending.game.then(|| self.game_control.lock().unwrap());
        let _owner = self.owner.lock().unwrap();
        let local_social = matches!(
            code,
            "rpc_provider_unavailable" | "rpc_provider_cooling_down" | "rpc_provider_rate_limited"
        ) && (code != "rpc_provider_rate_limited" || !pending.viewer_comment)
            && self.can_degrade_social(id, &pending);
        let current = {
            let mut core = self.core.lock().unwrap();
            let state = core.status();
            let current = state.epoch == id.epoch()
                && state.mode == Mode::Running
                && (!pending.game || self.game_current(&pending));
            let released = local_social || core.fail_model(id).is_ok();
            current && released
        };
        if !current {
            if let Some(reply) = pending.reply {
                let _ = reply.send(Err("generation_cancelled"));
            }
            return;
        }
        *self.last_error.lock().unwrap() = code;
        self.provider_outages.lock().unwrap()[usize::from(pending.actor == Character::Pet)] = matches!(
            code,
            "rpc_provider_unavailable" | "rpc_provider_cooling_down" | "rpc_provider_rate_limited"
        );
        let mut game_pause = None;
        if !self.rpc.is_healthy() {
            let _ = self.control_locked(ControlAction::Pause);
            self.running.store(false, Ordering::SeqCst);
        } else if let Some(seconds) = retry_after {
            self.provider_cooldowns.lock().unwrap()[usize::from(pending.actor == Character::Pet)] =
                Some((
                    id.epoch(),
                    Instant::now() + Duration::from_secs(u64::from(seconds)),
                ));
            eprintln!(
                "PROVIDER_COOLDOWN {}",
                json!({"actor":actor_name(pending.actor),"retry_after_seconds":seconds})
            );
        } else {
            let count = {
                let mut failures = self.provider_failures.lock().unwrap();
                let counter = &mut failures[usize::from(pending.actor == Character::Pet)];
                *counter = counter.saturating_add(1).min(3);
                *counter
            };
            eprintln!(
                "PROVIDER_REPLY_DISCARDED {}",
                json!({"actor":actor_name(pending.actor),"consecutive":count,"cause":code})
            );
            if count == 3 {
                self.provider_cooldowns.lock().unwrap()
                    [usize::from(pending.actor == Character::Pet)] =
                    Some((id.epoch(), Instant::now() + PROVIDER_RECOVERY_COOLDOWN));
            }
            if count == 3 && pending.game {
                *self.game_last_error.lock().unwrap() = code;
                self.game_auto.store(false, Ordering::SeqCst);
                *self.game_feedback.lock().unwrap() = None;
                self.game_learning.lock().unwrap().clear();
                self.game_progress.lock().unwrap().clear();
                let generation = self.game_generation.fetch_add(1, Ordering::SeqCst) + 1;
                game_pause = Some(generation);
            }
        }
        drop(_owner);
        if let Some(generation) = game_pause
            && !self.confirm_game_pause(id.epoch(), generation)
        {
            self.pause_failure_epoch("game_pause_failed", id.epoch());
        }
        if local_social {
            self.complete_degraded_social(id, pending, code != "rpc_provider_cooling_down");
            return;
        }
        // No answer, action, speech or memory is synthesized for this turn.
        if let Some(reply) = pending.reply {
            let _ = reply.send(Err(code));
        }
    }

    fn confirm_game_pause(&self, epoch: u64, generation: u64) -> bool {
        self.capability(
            "game.control",
            epoch,
            Character::Main,
            json!({"action":"pause","game_generation":generation}),
            CAP_TIMEOUT,
        )
        .is_ok_and(|receipt| {
            receipt.get("game_generation").and_then(Value::as_u64) == Some(generation)
                && receipt.get("mode").and_then(Value::as_str) == Some("manual")
        })
    }

    // A failed observation or provider plan has executed no game input this turn.
    // Revoke only game autonomy, then require the worker's pause receipt before
    // allowing audience replies and music to continue on the healthy transport.
    fn fail_game_observation(&self, id: RequestId, pending: PendingTurn, code: &'static str) {
        if !self.rpc.is_healthy() {
            self.fail_turn(id, pending, code);
            return;
        }
        let _game_control = self.game_control.lock().unwrap();
        let generation = {
            let _owner = self.owner.lock().unwrap();
            let mut core = self.core.lock().unwrap();
            let state = core.status();
            let current = state.epoch == id.epoch()
                && state.mode == Mode::Running
                && pending.game
                && self.game_current(&pending);
            let released = core.fail_model(id).is_ok();
            if !current || !released {
                if let Some(reply) = pending.reply {
                    let _ = reply.send(Err("generation_cancelled"));
                }
                return;
            }
            drop(core);
            self.game_auto.store(false, Ordering::SeqCst);
            *self.game_feedback.lock().unwrap() = None;
            self.game_learning.lock().unwrap().clear();
            self.game_progress.lock().unwrap().clear();
            *self.last_error.lock().unwrap() = code;
            *self.game_last_error.lock().unwrap() = code;
            self.game_generation.fetch_add(1, Ordering::SeqCst) + 1
        };
        let paused = self.confirm_game_pause(id.epoch(), generation);
        if let Some(reply) = pending.reply {
            let _ = reply.send(Err(code));
        }
        if !paused {
            self.pause_failure_epoch("game_pause_failed", id.epoch());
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
                    let mut value = self.broadcast.lock().unwrap().public_status_with_tiers(
                        seconds,
                        &self.policy,
                        self.config.gift_tiers,
                    )?;
                    if let Some(fields) =
                        crate::usage::public_today(&self.config.database, &self.boot).as_object()
                    {
                        for (key, value_field) in fields {
                            value["today"][key] = value_field.clone();
                        }
                    }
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
                        value["autonomy_last_error"] = json!(*self.game_last_error.lock().unwrap());
                        Response::ok(value)
                    }
                    Err(code) => Response::error(503, code),
                },
                "/game/state" => match self.query("game.state", Character::Main) {
                    Ok(value) => Response::ok(value),
                    Err(code) => Response::error(503, code),
                },
                "/game/experience" => Response::ok(self.game_learning.lock().unwrap().status()),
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
                if session.starts_with("__") || session.starts_with("companion_viewer:") {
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
                        viewer_comment: false,
                        gift_visual_reserved: false,
                        game: false,
                        game_generation: 0,
                        public_room: None,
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
                *self.game_feedback.lock().unwrap() = None;
                self.game_learning.lock().unwrap().clear();
                self.game_progress.lock().unwrap().clear();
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
                        // A current generation alone does not prove recovery.
                        // Keep the cause if the worker did not acknowledge the
                        // explicitly requested game mode.
                        let target_mode = if action == "resume" { "auto" } else { "manual" };
                        if value.get("mode").and_then(Value::as_str) != Some(target_mode) {
                            return Response::error(503, "invalid_game_receipt");
                        }
                        *self.game_last_error.lock().unwrap() = "";
                        self.provider_failures.lock().unwrap()[0] = 0;
                        self.game_auto.store(action == "resume", Ordering::SeqCst);
                        Response::ok(value)
                    }
                    Err(code) => Response::error(409, code),
                }
            }
            "/game/experience" => {
                if body.as_object().unwrap().len() != 2 || body["action"] != "forget" {
                    return Response::error(422, "invalid_game_memory_control");
                }
                let Some(id) = body["id"].as_i64().filter(|id| *id > 0) else {
                    return Response::error(422, "invalid_game_memory_id");
                };
                // An in-flight plan may already contain this evidence. Revoke
                // game autonomy first, rather than pretending SQL retracts it.
                let _game_control = self.game_control.lock().unwrap();
                let _owner = self.owner.lock().unwrap();
                if self.game_auto.load(Ordering::SeqCst) {
                    return Response::error(409, "game_pause_required");
                }
                match self.game_learning.lock().unwrap().forget(id) {
                    Ok(forgotten) => Response::ok(json!({"forgotten":forgotten})),
                    Err(code) => Response::error(503, code),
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

// A successful autonomous admission yields the next shared idle slot to the
// other actor. Eligibility, due times and all input/voice guards stay in the loop.
#[derive(Default)]
struct AutonomyRotation {
    last: Option<usize>,
}
impl AutonomyRotation {
    fn candidates(&self) -> [usize; 2] {
        if self.last == Some(0) { [1, 0] } else { [0, 1] }
    }
    fn record(&mut self, index: usize, accepted: bool) {
        if accepted {
            self.last = Some(index);
        }
    }
}

fn conversation_loop(app: Arc<App>) {
    let mut due = [
        Instant::now() + autonomy_interval(app.config.autonomy[0].interval, false),
        Instant::now() + autonomy_interval(app.config.autonomy[1].interval, false),
    ];
    // Game planning keeps its own clock when Main enters or leaves game mode.
    let mut game_due = Instant::now() + app.config.autonomy[0].interval;
    let mut rotation = AutonomyRotation::default();
    while app.running.load(Ordering::SeqCst) {
        if !app.rpc.is_healthy() {
            app.pause_after_failure("capability_worker_unavailable");
            break;
        }
        let (start_epoch, start) = {
            let mut core = app.core.lock().unwrap();
            let epoch = core.status().epoch;
            (
                epoch,
                core.start_turn_social_ready(
                    app.started.elapsed(),
                    app.turn_ready(epoch),
                    app.social_outage_actors(),
                ),
            )
        };
        match start {
            Ok(TurnStart::Model(request)) => {
                let pending = app.pending.lock().unwrap().remove(&request.id.ticket());
                match pending {
                    Some(pending) => {
                        let idle_actor = (pending.autonomous && !pending.game)
                            .then_some(usize::from(pending.actor == Character::Pet));
                        app.process_model(request, pending);
                        if let Some(index) = idle_actor {
                            due[index] = Instant::now()
                                + autonomy_interval(app.config.autonomy[index].interval, false);
                        }
                    }
                    None => {
                        let _ = app.core.lock().unwrap().fail_model(request.id);
                        app.pause_after_failure("missing_turn_delivery");
                    }
                }
            }
            Ok(TurnStart::Completed { ticket, turn }) => {
                let pending = app.pending.lock().unwrap().remove(&ticket);
                if let Some(pending) = pending {
                    let idle_actor = (pending.autonomous && !pending.game)
                        .then_some(usize::from(pending.actor == Character::Pet));
                    app.callback(&pending, &pending.question, false);
                    app.complete(pending, turn, false);
                    if let Some(index) = idle_actor {
                        due[index] = Instant::now()
                            + autonomy_interval(app.config.autonomy[index].interval, false);
                    }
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
                let ready = app.provider_ready(state.epoch);
                let no_ready_pending = state.pending == 0
                    || app
                        .pending
                        .lock()
                        .unwrap()
                        .values()
                        .all(|pending| !ready[usize::from(pending.actor == Character::Pet)]);
                if state.mode == Mode::Running
                    && no_ready_pending
                    && !state.inflight
                    && !app.audience_due.load(Ordering::SeqCst)
                {
                    if app.try_cohost_followup() {
                        continue;
                    }
                    for index in rotation.candidates() {
                        let settings = &app.config.autonomy[index];
                        let is_game = index == 0 && app.game_auto.load(Ordering::SeqCst);
                        // Only preemptible game planning may fill a long
                        // welcome cooldown. Idle conversation cannot be cut.
                        if !is_game && app.audience_waiting.load(Ordering::SeqCst) {
                            continue;
                        }
                        let next = if is_game {
                            &mut game_due
                        } else {
                            &mut due[index]
                        };
                        if !settings.enabled || Instant::now() < *next {
                            continue;
                        }
                        *next = Instant::now() + autonomy_interval(settings.interval, is_game);
                        let actor = if index == 0 {
                            Character::Main
                        } else {
                            Character::Pet
                        };
                        if app.provider_circuit_open(actor) || !ready[index] {
                            *next = Instant::now() + Duration::from_secs(1);
                            continue;
                        }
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
                        // The audio query runs without owner locks. New real
                        // audience work may arrive while it waits; never admit
                        // autonomy from the earlier empty-queue snapshot.
                        let _owner = app.owner.lock().unwrap();
                        let current = app.core.lock().unwrap().status();
                        let current_ready = app.provider_ready(current.epoch);
                        if current.epoch != state.epoch
                            || current.mode != Mode::Running
                            || current.inflight
                            || current.pending != state.pending
                            || app.audience_due.load(Ordering::SeqCst)
                            || (!is_game && app.audience_waiting.load(Ordering::SeqCst))
                            || !current_ready[index]
                            || app.pending.lock().unwrap().values().any(|pending| {
                                current_ready[usize::from(pending.actor == Character::Pet)]
                            })
                            || !app.config.current_cast().is_ok_and(|cast| cast[index])
                            || is_game != (index == 0 && app.game_auto.load(Ordering::SeqCst))
                        {
                            continue;
                        }
                        let public_room = app.active_public_room(state.epoch);
                        if !is_game && public_room.is_none() {
                            // No admission: recheck eligibility without starting
                            // a full speech cooldown or weakening Live evidence.
                            *next = Instant::now() + Duration::from_secs(1);
                            continue;
                        }
                        let question = if is_game {
                            "继续根据当前画面推进店铺经营，只做一个可核验的小动作。"
                        } else {
                            AUTONOMOUS_CHAT_PROMPT
                        }
                        .to_string();
                        let accepted = app
                            .admit(
                                EventKind::Autonomous,
                                PendingTurn {
                                    actor,
                                    username: "__autonomous__".into(),
                                    session: "__autonomous__".into(),
                                    question,
                                    speak: true,
                                    show: true,
                                    autonomous: true,
                                    viewer_comment: false,
                                    gift_visual_reserved: false,
                                    game: is_game,
                                    game_generation: 0,
                                    public_room,
                                    reply: None,
                                },
                            )
                            .is_ok();
                        rotation.record(index, accepted);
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
    let game_learning = GameLearning::open(
        &config.database,
        config.runtime_storage_enabled
            && config.actor_memory[0].enabled
            && config.actor_memory[0].persist
            && !config.mock_provider,
    )?;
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
        game_state_read: Mutex::new(()),
        pending: Mutex::new(HashMap::new()),
        running: AtomicBool::new(true),
        game_auto: AtomicBool::new(false),
        game_last_error: Mutex::new(""),
        memory_degraded: AtomicBool::new(false),
        game_generation: AtomicU64::new(0),
        game_feedback: Mutex::new(None),
        game_learning: Mutex::new(game_learning),
        game_progress: Mutex::new(GameProgress::default()),
        game_narration: Mutex::new(GameNarrationClock::default()),
        stage_clock: Mutex::new(StageClock::default()),
        started: Instant::now(),
        last_error: Mutex::new(""),
        provider_failures: Mutex::new([0; 2]),
        provider_cooldowns: Mutex::new([None; 2]),
        provider_outages: Mutex::new([false; 2]),
        game_planning: Mutex::new(None),
        planning_yields: AtomicU64::new(0),
        connections: AtomicUsize::new(0),
        room_context: Mutex::new(RoomContext::default()),
        audience_waiting: AtomicBool::new(false),
        audience_due: AtomicBool::new(false),
        welcome_fallback_next: AtomicUsize::new(0),
        degraded_notice: Mutex::new(None),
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

#[cfg(test)]
mod provider_failure_tests {
    use super::*;

    #[test]
    fn provider_data_errors_never_include_host_session_invariants() {
        for error in [
            ThinkingError::Inactive,
            ThinkingError::WrongTurn,
            ThinkingError::WrongRound,
            ThinkingError::UnexpectedReply,
            ThinkingError::InvalidContext,
        ] {
            assert!(
                !provider_data_error(error),
                "host error was isolated: {error:?}"
            );
        }
        for error in [
            ThinkingError::Codec(completion::CodecError::InvalidResponse),
            ThinkingError::Codec(completion::CodecError::Incomplete),
            ThinkingError::Codec(completion::CodecError::Refused),
            ThinkingError::InvalidReasoning,
            ThinkingError::InvalidPreface,
            ThinkingError::TraceLimit,
            ThinkingError::DuplicateTool,
            ThinkingError::UnauthorizedTool,
        ] {
            assert!(
                provider_data_error(error),
                "provider data error escalated: {error:?}"
            );
        }
    }
}

#[cfg(test)]
mod autonomy_fairness_tests {
    use super::*;
    #[test]
    fn idle_chat_has_a_minimum_interval_without_slowing_game_planning() {
        assert_eq!(
            autonomy_interval(Duration::from_secs(45), false),
            Duration::from_secs(45)
        );
        assert_eq!(
            autonomy_interval(Duration::from_secs(1), false),
            Duration::from_secs(30)
        );
        assert_eq!(
            autonomy_interval(Duration::from_millis(29_999), false),
            Duration::from_secs(30)
        );
        assert_eq!(
            autonomy_interval(Duration::from_secs(120), false),
            Duration::from_secs(120)
        );
        assert_eq!(
            autonomy_interval(Duration::from_secs(15), true),
            Duration::from_secs(15)
        );
        assert_eq!(
            autonomy_interval(Duration::from_secs(1), true),
            Duration::from_secs(1)
        );
    }
    #[test]
    fn game_narration_waits_15_seconds_only_after_delivery_in_the_same_generation() {
        let mut clock = GameNarrationClock::default();
        assert!(clock.ready(1, 2, Duration::ZERO));
        clock.delivered(1, 2, Duration::from_secs(10));
        assert!(!clock.ready(1, 2, Duration::from_secs(9)));
        assert!(!clock.ready(1, 2, Duration::from_millis(24_999)));
        assert!(clock.ready(1, 2, Duration::from_secs(25)));
        assert!(clock.ready(2, 2, Duration::from_secs(11)));
        assert!(clock.ready(1, 3, Duration::from_secs(11)));
    }
    #[test]
    fn equal_due_autonomy_rotates_only_after_successful_admission() {
        let mut rotation = AutonomyRotation::default();
        assert_eq!(rotation.candidates(), [0, 1]);
        rotation.record(0, false);
        assert_eq!(rotation.candidates(), [0, 1]);
        for expected in [0, 1, 0, 1] {
            // Both due/eligible after speech drains, regardless of their reset due timestamps.
            assert_eq!(rotation.candidates()[0], expected);
            rotation.record(expected, true);
            let next = rotation.candidates();
            rotation.record(next[0], false);
            assert_eq!(rotation.candidates(), next);
        }
    }
}

#[cfg(test)]
mod audience_memory_tests {
    use super::*;
    fn turn(session: String, room: Option<String>) -> PendingTurn {
        PendingTurn {
            actor: Character::Pet,
            username: "同名显示".into(),
            session,
            question: "你好".into(),
            speak: true,
            show: true,
            autonomous: false,
            viewer_comment: false,
            gift_visual_reserved: false,
            game: false,
            game_generation: 0,
            public_room: room,
            reply: None,
        }
    }
    #[test]
    fn only_an_exact_proven_viewer_key_gets_a_room_independent_memory_scope() {
        let room = "a".repeat(64);
        let viewer = "b".repeat(64);
        let session = format!("companion:{room}:{viewer}");
        assert_eq!(
            turn(session.clone(), Some(room.clone())).memory_session(),
            format!("companion_viewer:{viewer}")
        );
        assert_eq!(turn(session.clone(), None).memory_session(), session);
        assert_eq!(
            turn(session.clone(), Some("c".repeat(64))).memory_session(),
            session
        );
        for session in [
            format!("companion:{room}:nickname"),
            format!("companion:{room}:{}", "B".repeat(64)),
            format!("companion:{room}:{viewer}:extra"),
            format!("companion_event:{room}:{viewer}"),
        ] {
            assert_eq!(
                turn(session.clone(), Some(room.clone())).memory_session(),
                session
            );
        }
        let mut autonomous = turn(session.clone(), Some(room.clone()));
        autonomous.autonomous = true;
        assert_eq!(autonomous.memory_session(), session);
        autonomous.autonomous = false;
        autonomous.game = true;
        assert_eq!(autonomous.memory_session(), session);
    }
}
