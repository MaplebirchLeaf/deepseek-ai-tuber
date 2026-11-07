//! Trusted worker polling runs separately from model calls. No public real-event HTTP route.
use super::room_context::event_room;
use super::{App, CAP_TIMEOUT, PendingTurn, gift_queue::GiftQueue, song_lane::SongLane};
use crate::gift_reaction::GiftNotice;
use crate::{
    broadcast::{AcceptedInteraction, FeedBatch, FeedConnection, InteractionKind, clock_seconds},
    conversation::MusicTool,
    runtime::{Character, EventKind, Mode},
};
use serde_json::json;
use std::{
    collections::VecDeque,
    sync::{Arc, atomic::Ordering, mpsc},
    thread,
    time::Duration,
};

// Each wait step remains 100ms so shutdown never joins a long sleeping poller.
fn poll_wait_steps(mode: Mode, source: FeedConnection) -> u8 {
    if mode == Mode::Running && source == FeedConnection::Live {
        2
    } else {
        10
    }
}
fn ingest_nonempty_batch(
    batch: &FeedBatch,
    ingest: impl FnOnce() -> Result<Vec<AcceptedInteraction>, crate::broadcast::BroadcastError>,
) -> Result<Vec<AcceptedInteraction>, crate::broadcast::BroadcastError> {
    // FeedBatch already enforces an empty ID iff the event list is empty.
    // Heartbeats need no storage lock or SQLite write transaction.
    if batch.batch_id().is_empty() {
        Ok(Vec::new())
    } else {
        ingest()
    }
}

pub(super) fn poll_loop(app: Arc<App>) {
    let mut gifts = GiftQueue::default();
    let mut audience = AudienceQueue::default();
    let mut room_key = None;
    let songs = SongLane::new(app.clone());
    let reactions = GiftReactions::new(app.clone());
    while app.running.load(Ordering::SeqCst) {
        let polled = app.core.lock().unwrap().status();
        let epoch = polled.epoch;
        let result = app.rpc.call(
            "broadcast.poll",
            json!({"boot_id":app.boot,"epoch":epoch,"actor":"main"}),
            CAP_TIMEOUT,
        );
        let batch = result.ok().and_then(|value| {
            clock_seconds()
                .ok()
                .and_then(|now| FeedBatch::from_worker(&value, now).ok())
        });
        if let Some(batch) = batch {
            *app.broadcast_connection.lock().unwrap() = (batch.connection(), batch.heartbeat());
            if batch.connection() == FeedConnection::Live {
                let current_room = batch.room_key().map(str::to_owned);
                if current_room != room_key {
                    gifts.clear();
                    audience.clear();
                    app.room_context.lock().unwrap().clear();
                    room_key = current_room;
                }
                let accepted = ingest_nonempty_batch(&batch, || {
                    app.broadcast.lock().unwrap().ingest(&batch, &app.policy)
                });
                if let Ok(events) = accepted {
                    // Durable commit precedes ack. Failed ack causes a safe idempotent replay.
                    if !batch.batch_id().is_empty() {
                        let current = app.core.lock().unwrap().status().epoch;
                        let _=app.rpc.call("broadcast.ack",json!({"boot_id":app.boot,"epoch":current,"actor":"main","batch_id":batch.batch_id()}),CAP_TIMEOUT);
                    }
                    let _owner = app.owner.lock().unwrap();
                    let current = app.core.lock().unwrap().status();
                    if current.playback_epoch != polled.playback_epoch
                        || current.mode == Mode::Estopped
                    {
                        gifts.clear();
                        audience.clear();
                        app.room_context.lock().unwrap().clear();
                    }
                    if current.mode != Mode::Estopped
                        && current.playback_epoch == polled.playback_epoch
                        && app.running.load(Ordering::SeqCst)
                    {
                        let now = app.started.elapsed();
                        if current.mode == Mode::Running
                            && let Some(room) = batch.room_key()
                        {
                            app.room_context
                                .lock()
                                .unwrap()
                                .observe(room, current.epoch);
                        }
                        for event in events {
                            if event.kind == InteractionKind::Gift {
                                if !gifts.push(event, current.playback_epoch, now) {
                                    eprintln!("gift_reaction_overflow count=1");
                                }
                            } else if !audience.push(event, current.playback_epoch, now) {
                                eprintln!("audience_reaction_overflow count=1");
                            }
                        }
                        let gifts_waiting = gifts.has_pending(current.playback_epoch, now);
                        let audience_due = audience.autonomy_due(current.playback_epoch, now);
                        app.audience_waiting.store(
                            gifts_waiting || !audience.pending.is_empty(),
                            Ordering::SeqCst,
                        );
                        app.audience_due
                            .store(gifts_waiting || audience_due, Ordering::SeqCst);
                    }
                } else {
                    // A storage failure is not proof that the public stream ended.
                    *app.broadcast_connection.lock().unwrap() =
                        (FeedConnection::Disconnected, batch.heartbeat());
                }
            }
        } else {
            *app.broadcast_connection.lock().unwrap() = (FeedConnection::Disconnected, 0);
        }
        dispatch_gift_reaction(&app, &mut gifts, &reactions);
        dispatch_gift(&app, &mut gifts);
        let state = app.core.lock().unwrap().status();
        let now = app.started.elapsed();
        let gifts_waiting = gifts.has_pending(state.playback_epoch, now);
        let audience_due = audience.autonomy_due(state.playback_epoch, now);
        app.audience_waiting.store(
            gifts_waiting || !audience.pending.is_empty(),
            Ordering::SeqCst,
        );
        app.audience_due
            .store(gifts_waiting || audience_due, Ordering::SeqCst);
        dispatch_audience(&app, &mut audience, &songs, gifts_waiting);
        app.preempt_game_plan_for_audience();
        let mode = app.core.lock().unwrap().status().mode;
        let (connection, heartbeat) = *app.broadcast_connection.lock().unwrap();
        let source = clock_seconds()
            .map(|now| connection.with_freshness(heartbeat, now))
            .unwrap_or(FeedConnection::Disconnected);
        for _ in 0..poll_wait_steps(mode, source) {
            if !app.running.load(Ordering::SeqCst) {
                break;
            }
            thread::sleep(Duration::from_millis(100));
        }
    }
}

struct GiftReaction {
    epoch: u64,
    actor: Character,
    room: String,
    gesture: &'static str,
    at: Duration,
}
/// One bounded media lane: a slow stage must never stall viewer polling.
struct GiftReactions {
    sender: Option<mpsc::SyncSender<GiftReaction>>,
    worker: Option<thread::JoinHandle<()>>,
}
impl GiftReactions {
    fn new(app: Arc<App>) -> Self {
        let (sender, receiver) = mpsc::sync_channel::<GiftReaction>(1);
        let worker = thread::spawn(move || {
            while app.running.load(Ordering::SeqCst) {
                let command = match receiver.recv_timeout(Duration::from_millis(100)) {
                    Ok(command) => command,
                    Err(mpsc::RecvTimeoutError::Timeout) => continue,
                    Err(mpsc::RecvTimeoutError::Disconnected) => break,
                };
                let state = app.core.lock().unwrap().status();
                if state.mode != Mode::Running
                    || state.epoch != command.epoch
                    || app.started.elapsed().saturating_sub(command.at) > Duration::from_secs(2)
                    || app.active_public_room(command.epoch).as_deref() != Some(&command.room)
                    || !app
                        .config
                        .current_cast()
                        .is_ok_and(|cast| cast[usize::from(command.actor == Character::Pet)])
                {
                    continue;
                }
                // A typed stage rejection does not pause chat. Keep the shared
                // pipe's original deadline/protection; do not shorten it for UI.
                let sent = app
                    .capability(
                        "stage.react",
                        command.epoch,
                        command.actor,
                        json!({"gesture":command.gesture}),
                        CAP_TIMEOUT,
                    )
                    .is_ok_and(|result| result["status"] == "sent");
                if !sent {
                    eprintln!("gift_visual_unavailable count=1");
                }
            }
        });
        Self {
            sender: Some(sender),
            worker: Some(worker),
        }
    }
    fn submit(&self, command: GiftReaction) -> bool {
        self.sender
            .as_ref()
            .is_some_and(|sender| sender.try_send(command).is_ok())
    }
}
impl Drop for GiftReactions {
    fn drop(&mut self) {
        self.sender.take();
        if let Some(worker) = self.worker.take() {
            let _ = worker.join();
        }
    }
}
fn dispatch_gift_reaction(app: &App, gifts: &mut GiftQueue, reactions: &GiftReactions) {
    let state = app.core.lock().unwrap().status();
    let Some(room) = app.active_public_room(state.epoch) else {
        return;
    };
    if state.mode != Mode::Running {
        return;
    }
    // A model outage must not suppress the immediate visual acknowledgement.
    let Some(actor) = audience_actor(app.config.current_cast().unwrap_or([false; 2]), [false; 2])
    else {
        return;
    };
    let now = app.started.elapsed();
    let Some(event) = gifts.reaction_ready(state.playback_epoch, now) else {
        return;
    };
    if event_room(&event.session).as_deref() != Some(&room) {
        return;
    }
    let gesture = GiftNotice::new(&event.username, &event.text, event.quantity).gesture();
    if reactions.submit(GiftReaction {
        epoch: state.epoch,
        actor,
        room,
        gesture,
        at: now,
    }) {
        gifts.reacted(now);
    }
}

// Reuse the existing single-owner scheduler. A rate-limited gift keeps its place;
// no per-gift thread, model retry, preemption, or change to durable gift accounting.
fn dispatch_gift(app: &App, gifts: &mut GiftQueue) {
    let state = app.core.lock().unwrap().status();
    let (connection, heartbeat) = *app.broadcast_connection.lock().unwrap();
    let source = clock_seconds()
        .map(|now| connection.with_freshness(heartbeat, now))
        .unwrap_or(FeedConnection::Disconnected);
    // A transport flap does not erase a durable event. Inspecting ready prunes
    // the original epoch/45s deadline without renewing it or dispatching offline.
    // Unadmitted reactions bind to playback scope: ordinary pause/resume keeps
    // their original deadline, while clear_chat/estop revokes them immediately.
    let ready = gifts
        .ready(state.playback_epoch, app.started.elapsed())
        .is_some();
    if state.mode == Mode::Estopped || source == FeedConnection::WaitingLive {
        gifts.clear();
        app.room_context.lock().unwrap().clear();
        return;
    }
    if state.mode == Mode::Paused {
        return;
    }
    if source != FeedConnection::Live || !ready {
        return;
    }
    // The existing scheduler puts gifts ahead of game autonomy. Speech admission
    // need not wait for all narration to drain; the audio lane preserves current speech.
    let _owner = app.owner.lock().unwrap();
    let current = app.core.lock().unwrap().status();
    if current.epoch != state.epoch || current.mode != Mode::Running {
        return;
    }
    let cast = app.config.current_cast().unwrap_or([false, false]);
    let Some(actor) = audience_actor(cast, app.provider_blocked())
        .or_else(|| audience_actor(cast, app.social_outage_actors().map(|outage| !outage)))
    else {
        return;
    };
    let now = app.started.elapsed();
    let Some(event) = gifts.ready(current.playback_epoch, now).cloned() else {
        return;
    };
    let question = GiftNotice::new(&event.username, &event.text, event.quantity).encode();
    let gift_visual_reserved = gifts.visual_reserved();
    let result = app.admit(
        EventKind::Gift,
        PendingTurn {
            actor,
            username: event.username.clone(),
            session: event.session.clone(),
            question,
            speak: true,
            show: true,
            autonomous: false,
            viewer_comment: false,
            gift_visual_reserved,
            game: false,
            game_generation: 0,
            public_room: event_room(&event.session),
            reply: None,
        },
    );
    match result {
        Ok(_) => {
            gifts.pop();
            gifts.delivered(now);
        }
        Err(response) if response.status == 429 => {} // Retry admission, never repeat provider I/O.
        Err(_) => {
            gifts.pop();
        }
    }
}

// Admission retries only: an event is removed as soon as the original scheduler
// accepts it. A provider request is never repeated by this queue.
#[derive(Default)]
struct AudienceQueue {
    pending: VecDeque<(AcceptedInteraction, u64, Duration)>,
    last_welcome: Option<(u64, Duration, bool)>,
    last_comment: Option<(u64, Character, Duration)>,
    welcome_busy: bool,
}
impl AudienceQueue {
    fn welcome_cooldown_remaining(&self, epoch: u64, now: Duration) -> Option<Duration> {
        match self.last_welcome {
            Some((seen_epoch, last, single)) if seen_epoch == epoch => now
                .checked_sub(last)
                .map(|age| Duration::from_secs(if single { 5 } else { 20 }).saturating_sub(age)),
            _ => Some(Duration::ZERO),
        }
    }
    /// Reserve a near-term audience slot without stopping the game for an
    /// entire batched-welcome cooldown. Comments and gifts never defer here.
    fn autonomy_due(&mut self, epoch: u64, now: Duration) -> bool {
        self.prune(epoch, now);
        self.pending.iter().any(|(event, _, _)| match event.kind {
            InteractionKind::Comment => true,
            InteractionKind::Entrance => self
                .welcome_cooldown_remaining(epoch, now)
                .is_none_or(|remaining| remaining <= Duration::from_secs(3)),
            InteractionKind::Gift => true,
        })
    }
    fn prune(&mut self, epoch: u64, now: Duration) {
        let before = self.pending.len();
        self.pending.retain(|(_, seen_epoch, seen)| {
            *seen_epoch == epoch && now >= *seen && now - *seen < Duration::from_secs(45)
        });
        if !self
            .pending
            .iter()
            .any(|(event, _, _)| event.kind == InteractionKind::Entrance)
        {
            self.welcome_busy = false;
        }
        let expired = before - self.pending.len();
        if expired != 0 {
            eprintln!("audience_reaction_expired count={expired}");
        }
    }
    fn push(&mut self, event: AcceptedInteraction, epoch: u64, now: Duration) -> bool {
        self.prune(epoch, now);
        if event.kind == InteractionKind::Entrance && event.quantity != 1 {
            return false;
        }
        // Speech-only batching: every original entrance remains in the durable
        // ledger. Keep one fixed deadline/count rather than one turn per arrival.
        if event.kind == InteractionKind::Entrance
            && let Some((batch, _, _)) = self.pending.iter_mut().find(|(queued, _, _)| {
                queued.kind == InteractionKind::Entrance
                    && match (event_room(&queued.session), event_room(&event.session)) {
                        (Some(left), Some(right)) => left == right,
                        (None, None) => queued.session == event.session,
                        _ => false,
                    }
            })
        {
            batch.quantity = batch.quantity.saturating_add(1);
            // A group welcome belongs to this room/playback scope, never to
            // the first arrival's long-lived proven-viewer memory.
            if let Some(room) = event_room(&batch.session) {
                batch.session = format!("companion_event:{room}:welcome:{epoch}");
            }
            batch.username = "新来的朋友".into();
            return true;
        }
        if self.pending.len() >= 32 || event.kind == InteractionKind::Gift {
            return false;
        }
        let recent = |seen_epoch, at| {
            seen_epoch == epoch
                && now
                    .checked_sub(at)
                    .is_none_or(|gap| gap < Duration::from_secs(5))
        };
        if event.kind == InteractionKind::Entrance
            && (self
                .pending
                .iter()
                .any(|(event, _, _)| event.kind == InteractionKind::Comment)
                || self
                    .last_welcome
                    .is_some_and(|(epoch, at, _)| recent(epoch, at))
                || self
                    .last_comment
                    .is_some_and(|(epoch, _, at)| recent(epoch, at)))
            || event.kind == InteractionKind::Comment
                && self
                    .pending
                    .iter()
                    .any(|(event, _, _)| event.kind == InteractionKind::Entrance)
        {
            // Real audience work keeps an already waiting greeting brief even
            // after the comment/gift is admitted. Game planning is irrelevant.
            self.welcome_busy = true;
        }
        let index = if event.kind == InteractionKind::Comment {
            self.pending
                .iter()
                .position(|(event, _, _)| event.kind == InteractionKind::Entrance)
                .unwrap_or(self.pending.len())
        } else {
            self.pending.len()
        };
        self.pending.insert(index, (event, epoch, now));
        true
    }
    fn ready(&mut self, epoch: u64, now: Duration) -> Option<&AcceptedInteraction> {
        self.prune(epoch, now);
        self.pending.front().map(|(event, _, _)| event)
    }
    fn pop(&mut self) -> Option<AcceptedInteraction> {
        let event = self.pending.pop_front().map(|(event, _, _)| event);
        if !self
            .pending
            .iter()
            .any(|(event, _, _)| event.kind == InteractionKind::Entrance)
        {
            self.welcome_busy = false;
        }
        event
    }
    fn ready_reply(
        &mut self,
        epoch: u64,
        now: Duration,
        songs_enabled: bool,
        gifts_waiting: bool,
    ) -> Option<&AcceptedInteraction> {
        self.prune(epoch, now);
        if gifts_waiting
            && self
                .pending
                .iter()
                .any(|(event, _, _)| event.kind == InteractionKind::Entrance)
        {
            self.welcome_busy = true;
        }
        let cooling_down = self
            .welcome_cooldown_remaining(epoch, now)
            .is_none_or(|remaining| remaining > Duration::ZERO);
        // Busy music and a deferred welcome must not block ordinary comments.
        // A gift keeps priority even during its short batching/rate-limit wait.
        let index = self.pending.iter().position(|(event, _, seen)| {
            if event.kind == InteractionKind::Entrance {
                let settle = if !self.welcome_busy && event.quantity == 1 {
                    Duration::from_millis(350)
                } else {
                    Duration::from_secs(3)
                };
                !gifts_waiting && !cooling_down && now - *seen >= settle
            } else {
                !songs_enabled || song_query(event).is_none()
            }
        })?;
        if index != 0 {
            let next = self.pending.remove(index)?;
            self.pending.push_front(next);
        }
        self.ready(epoch, now)
    }
    fn delivered(&mut self, epoch: u64, now: Duration, actor: Character) {
        let single = !self.welcome_busy
            && self
                .pending
                .front()
                .is_some_and(|(event, _, _)| event.quantity == 1);
        if let Some(event) = self.pop() {
            match event.kind {
                InteractionKind::Entrance => self.last_welcome = Some((epoch, now, single)),
                InteractionKind::Comment => self.last_comment = Some((epoch, actor, now)),
                InteractionKind::Gift => {}
            }
        }
    }
    fn promote_welcome(&mut self, epoch: u64, now: Duration) {
        self.prune(epoch, now);
        // A stream of new comments must not keep a verified welcome behind
        // them forever. Move only one aged entry; comment FIFO stays intact.
        if let Some(index) = self.pending.iter().position(|(event, _, seen)| {
            event.kind == InteractionKind::Entrance && now - *seen >= Duration::from_secs(3)
        }) && let Some(entry) = self.pending.remove(index)
        {
            self.pending.push_front(entry);
        }
    }
    fn take_song(&mut self, epoch: u64, now: Duration) -> Option<AcceptedInteraction> {
        self.prune(epoch, now);
        let index = self
            .pending
            .iter()
            .position(|(event, _, _)| song_query(event).is_some())?;
        self.pending.remove(index).map(|(event, _, _)| event)
    }
    fn clear(&mut self) {
        self.pending.clear();
        self.last_welcome = None;
        self.last_comment = None;
        self.welcome_busy = false;
    }
}

fn audience_actor(cast: [bool; 2], blocked: [bool; 2]) -> Option<Character> {
    if cast[1] && !blocked[1] {
        Some(Character::Pet)
    } else if cast[0] && !blocked[0] {
        Some(Character::Main)
    } else {
        None
    }
}

fn audience_reply_actor(
    event: &AcceptedInteraction,
    cast: [bool; 2],
    blocked: [bool; 2],
) -> Option<Character> {
    if event.kind == InteractionKind::Comment
        && let Some(actor) = addressed_actor(&event.text)
        && cast[usize::from(actor == Character::Pet)]
        && !blocked[usize::from(actor == Character::Pet)]
    {
        return Some(actor);
    }
    audience_actor(cast, blocked)
}

fn addressed_actor(text: &str) -> Option<Character> {
    let text = text.trim_start();
    let text = text.strip_prefix('@').unwrap_or(text);
    [
        (Character::Main, ["大鲸鱼", "大肥鱼"]),
        (Character::Pet, ["小鲸鱼", "小肥鱼"]),
    ]
    .into_iter()
    .find_map(|(actor, names)| {
        names
            .iter()
            .any(|name| {
                text.strip_prefix(name).is_some_and(|rest| {
                    rest.is_empty()
                        || rest.starts_with('你')
                        || [
                            "喷水",
                            "喷个水",
                            "吹泡泡",
                            "吹个泡泡",
                            "自拍",
                            "拍张",
                            "来个",
                        ]
                        .iter()
                        .any(|verb| rest.starts_with(verb))
                        || rest.starts_with(|c: char| {
                            c.is_whitespace() || ",，.。!！?？:：;；、".contains(c)
                        })
                })
            })
            .then_some(actor)
    })
}

fn audience_burst_actor(
    event: &AcceptedInteraction,
    cast: [bool; 2],
    blocked: [bool; 2],
    previous: Option<(u64, Character, Duration)>,
    epoch: u64,
    now: Duration,
) -> Option<Character> {
    let preferred = audience_reply_actor(event, cast, blocked);
    // Pet owns ordinary interaction. Main may take the next nearby comment,
    // without duplicating an event or rerouting an explicitly addressed host.
    if event.kind == InteractionKind::Comment
        && preferred == Some(Character::Pet)
        && addressed_actor(&event.text).is_none()
        && !matches!(
            event.text.trim().trim_end_matches(['！', '!', '。']),
            "喷水"
                | "喷个水"
                | "吹泡泡"
                | "吹个泡泡"
                | "自拍"
                | "自拍一下"
                | "表演喷水"
                | "表演吹泡泡"
                | "来个自拍"
        )
        && cast[0]
        && !blocked[0]
        && previous.is_some_and(|(seen_epoch, actor, at)| {
            seen_epoch == epoch
                && actor == Character::Pet
                && now
                    .checked_sub(at)
                    .is_some_and(|gap| gap <= Duration::from_secs(6))
        })
    {
        Some(Character::Main)
    } else {
        preferred
    }
}

fn song_query(event: &AcceptedInteraction) -> Option<&str> {
    if event.kind != InteractionKind::Comment {
        return None;
    }
    song_query_text(&event.username, &event.text)
}

fn song_query_text<'a>(username: &str, text: &'a str) -> Option<&'a str> {
    fn query(text: &str) -> Option<&str> {
        let rest = text.trim().strip_prefix("点歌")?;
        if !rest.starts_with(|c: char| c.is_whitespace() || matches!(c, ':' | '：')) {
            return None;
        }
        let query = rest
            .trim_start_matches(|c: char| c.is_whitespace() || matches!(c, ':' | '：'))
            .trim();
        let query = query
            .strip_prefix('『')
            .and_then(|s| s.strip_suffix('』'))
            .unwrap_or(query)
            .trim();
        (query.chars().count() <= 120 && !query.is_empty() && !query.chars().any(char::is_control))
            .then_some(query)
    }
    query(text).or_else(|| {
        let rest = text.trim().strip_prefix(username)?;
        if !rest.starts_with(|c: char| c.is_whitespace() || matches!(c, ':' | '：')) {
            return None;
        }
        query(rest.trim_start_matches(|c: char| c.is_whitespace() || matches!(c, ':' | '：')))
    })
}

fn background_song_command(username: &str, text: &str) -> bool {
    if song_query_text(username, text).is_some() {
        return true;
    }
    // The ledger truncates display names to 24 chars, but an observed command
    // can contain its full (at most 80-char) nickname. Recover only enough to
    // omit old background; candidates never authorize a real song admission.
    let text = text.trim();
    username.chars().count() == 24
        && text.starts_with(username)
        && text
            .char_indices()
            .skip(25)
            .take(56)
            .any(|(end, _)| song_query_text(&text[..end], text).is_some())
}

/// A scheduler-owned idle turn receives background only. Real song commands
/// still enter SongLane once through their original accepted event.
pub(super) fn filter_autonomous_song_context(
    recent: &mut Vec<super::room_context::PublicTurn>,
    received: &mut Vec<(String, String)>,
) {
    received.retain(|(name, text)| !background_song_command(name, text));
    recent.retain(|(_, question, _)| !crate::conversation::acknowledged_song_question(question));
}

fn welcome_question(event: &AcceptedInteraction, single: bool) -> String {
    json!({"viewer_display_name":event.username,
        "entrance_welcome":{"style":if single && event.quantity == 1 {"single_low_frequency"} else {"brief"},
            "quantity":event.quantity}}).to_string()
}

fn dispatch_audience(app: &App, queue: &mut AudienceQueue, songs: &SongLane, gifts_waiting: bool) {
    let _owner = app.owner.lock().unwrap();
    let state = app.core.lock().unwrap().status();
    let (connection, heartbeat) = *app.broadcast_connection.lock().unwrap();
    let source = clock_seconds()
        .map(|now| connection.with_freshness(heartbeat, now))
        .unwrap_or(FeedConnection::Disconnected);
    queue.prune(state.playback_epoch, app.started.elapsed());
    if state.mode == Mode::Estopped || source == FeedConnection::WaitingLive {
        queue.clear();
        app.room_context.lock().unwrap().clear();
        return;
    }
    if state.mode == Mode::Paused {
        return;
    }
    if source != FeedConnection::Live {
        return;
    }
    let cast = app.config.current_cast().unwrap_or([false, false]);
    // A deterministic song request does not need the model provider.
    let Some(actor) = audience_actor(cast, [false, false]) else {
        return;
    };
    let songs_enabled =
        app.config.core.music_tools && app.config.core.music_actions.contains(&MusicTool::Play);
    if songs_enabled
        && songs.available()
        && let Some(event) = queue.take_song(state.playback_epoch, app.started.elapsed())
    {
        // The one bounded lane owns music/acknowledgement I/O. While busy,
        // later songs keep their original queue position and 45s deadline;
        // polling, gifts and ordinary audience admission continue here.
        let query = song_query(&event).unwrap().to_owned();
        if !songs.submit(event, state.epoch, actor, query) {
            eprintln!("audience_song_lane_unavailable count=1");
        }
        return;
    }
    queue.promote_welcome(state.playback_epoch, app.started.elapsed());
    let previous_comment = queue.last_comment;
    let single_welcome = !queue.welcome_busy && !gifts_waiting;
    let Some(event) = queue.ready_reply(
        state.playback_epoch,
        app.started.elapsed(),
        songs_enabled,
        gifts_waiting,
    ) else {
        return;
    };
    let Some(actor) = audience_burst_actor(
        event,
        cast,
        app.provider_blocked(),
        previous_comment,
        state.playback_epoch,
        app.started.elapsed(),
    )
    .or_else(|| {
        let actors = if event.kind == InteractionKind::Comment {
            app.social_comment_actors()
        } else {
            app.social_outage_actors()
        };
        audience_reply_actor(event, cast, actors.map(|outage| !outage))
    }) else {
        return; // A refusal/configuration fault never grants local outage replies.
    };
    let (kind, question) = match event.kind {
        InteractionKind::Comment => (EventKind::Comment, event.text.clone()),
        InteractionKind::Entrance => (EventKind::Entrance, welcome_question(event, single_welcome)),
        InteractionKind::Gift => return,
    };
    let result = app.admit(
        kind,
        PendingTurn {
            actor,
            username: event.username.clone(),
            session: event.session.clone(),
            question,
            speak: true,
            show: true,
            autonomous: false,
            viewer_comment: false,
            gift_visual_reserved: false,
            game: false,
            game_generation: 0,
            public_room: event_room(&event.session),
            reply: None,
        },
    );
    match result {
        Ok(_) => {
            queue.delivered(state.playback_epoch, app.started.elapsed(), actor);
        }
        Err(response) if response.status == 429 => {}
        Err(_) => {
            queue.pop();
            eprintln!("audience_reaction_rejected count=1");
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn event(kind: InteractionKind, text: &str) -> crate::broadcast::AcceptedInteraction {
        crate::broadcast::AcceptedInteraction {
            kind,
            text: text.into(),
            username: "观众甲".into(),
            session: "companion:test".into(),
            quantity: 1,
        }
    }
    fn batch(events: Vec<serde_json::Value>) -> FeedBatch {
        FeedBatch::from_worker(
            &json!({"connection":"live","source_instance":"owned-fixture",
            "room_key":"a".repeat(64),"heartbeat_at":1000,"degraded":false,
            "batch_id":if events.is_empty(){""}else{"batch-fixture"},"events":events}),
            1000,
        )
        .unwrap()
    }
    #[test]
    fn only_a_running_fresh_live_source_uses_the_short_poll_wait() {
        for mode in [Mode::Running, Mode::Paused, Mode::Estopped] {
            for source in [
                FeedConnection::Disconnected,
                FeedConnection::Attached,
                FeedConnection::WaitingLive,
                FeedConnection::Live,
            ] {
                assert_eq!(
                    poll_wait_steps(mode, source),
                    if mode == Mode::Running && source == FeedConnection::Live {
                        2
                    } else {
                        10
                    }
                );
            }
        }
        assert_eq!(
            poll_wait_steps(
                Mode::Running,
                FeedConnection::Live.with_freshness(994, 1000)
            ),
            10
        );
    }
    #[test]
    fn audience_urgency_reserves_settling_welcomes_but_not_the_whole_cooldown() {
        for single in [true, false] {
            let mut queue = AudienceQueue::default();
            queue.push(event(InteractionKind::Entrance, ""), 7, Duration::ZERO);
            if !single {
                queue.push(event(InteractionKind::Entrance, ""), 7, Duration::ZERO);
            }
            assert!(queue.autonomy_due(7, Duration::ZERO));
            assert!(queue.ready_reply(7, Duration::ZERO, false, false).is_none());
            let delivered = if single {
                Duration::from_millis(350)
            } else {
                Duration::from_secs(3)
            };
            assert!(queue.ready_reply(7, delivered, false, false).is_some());
            queue.delivered(7, delivered, Character::Pet);
            let now = delivered + Duration::from_millis(150);
            queue.push(event(InteractionKind::Entrance, ""), 7, now);
            assert!(!queue.autonomy_due(7, now));
            let cooldown_end = delivered + Duration::from_secs(if single { 5 } else { 20 });
            assert!(!queue.autonomy_due(7, cooldown_end - Duration::from_millis(3001)));
            assert!(queue.autonomy_due(7, cooldown_end - Duration::from_secs(3)));
            assert!(
                queue
                    .ready_reply(7, cooldown_end - Duration::from_secs(3), false, false)
                    .is_none()
            );
            assert!(queue.ready_reply(7, cooldown_end, false, false).is_some());
            queue.push(event(InteractionKind::Comment, "新的留言"), 7, cooldown_end);
            assert!(queue.autonomy_due(7, cooldown_end));
            assert!(!queue.autonomy_due(8, cooldown_end));
        }
    }
    #[test]
    fn validated_empty_heartbeats_never_invoke_storage_but_nonempty_batches_do() {
        let empty = batch(vec![]);
        let accepted = ingest_nonempty_batch(&empty, || {
            panic!("empty heartbeat must not acquire the database or start a transaction")
        })
        .unwrap();
        assert!(accepted.is_empty());
        let nonempty = batch(vec![
            json!({"event_id":"fixture-1","kind":"comment","username":"观众甲","text":"你好","quantity":1,"received_at":1000}),
        ]);
        let calls = std::cell::Cell::new(0);
        let accepted = ingest_nonempty_batch(&nonempty, || {
            calls.set(calls.get() + 1);
            Ok(vec![event(InteractionKind::Comment, "唯一一次准入")])
        })
        .unwrap();
        assert_eq!(calls.get(), 1);
        assert_eq!(accepted.len(), 1);
        assert_eq!(accepted[0].text, "唯一一次准入");
    }
    #[test]
    fn audience_admission_retry_is_bounded_epoch_scoped_and_keeps_comments_before_entrances() {
        let mut queue = AudienceQueue::default();
        assert!(queue.push(event(InteractionKind::Entrance, ""), 1, Duration::ZERO));
        assert!(queue.push(event(InteractionKind::Comment, "你好"), 1, Duration::ZERO));
        assert!(queue.ready(1, Duration::from_secs(1)).unwrap().kind == InteractionKind::Comment);
        // Inspection during a 429 neither consumes the event nor renews its TTL.
        assert_eq!(
            queue.ready(1, Duration::from_secs(44)).unwrap().text,
            "你好"
        );
        assert!(queue.pop().unwrap().kind == InteractionKind::Comment);
        assert!(queue.ready(1, Duration::from_secs(44)).unwrap().kind == InteractionKind::Entrance);
        assert!(queue.ready(1, Duration::from_secs(45)).is_none());
        for _ in 0..32 {
            assert!(queue.push(
                event(InteractionKind::Comment, "你好"),
                2,
                Duration::from_secs(50)
            ));
        }
        assert!(!queue.push(
            event(InteractionKind::Comment, "超量"),
            2,
            Duration::from_secs(50)
        ));
        assert!(queue.ready(3, Duration::from_secs(51)).is_none());
        assert!(queue.push(
            event(InteractionKind::Comment, "新会话"),
            3,
            Duration::from_secs(51)
        ));
        queue.clear();
        assert!(queue.ready(3, Duration::from_secs(52)).is_none());
    }
    #[test]
    fn entrance_flood_is_one_bounded_welcome_without_renewing_the_first_deadline() {
        let mut queue = AudienceQueue::default();
        for index in 0..10_000 {
            let mut entrance = event(InteractionKind::Entrance, "");
            entrance.username = format!("观众{index}");
            assert!(queue.push(entrance, 7, Duration::from_millis(index)));
        }
        assert_eq!(queue.pending.len(), 1);
        assert_eq!(
            queue.ready(7, Duration::from_secs(10)).unwrap().quantity,
            10_000
        );
        assert!(queue.push(
            event(InteractionKind::Comment, "你好"),
            7,
            Duration::from_secs(10)
        ));
        assert_eq!(queue.pop().unwrap().text, "你好");
        assert!(queue.ready(7, Duration::from_secs(45)).is_none());
    }
    #[test]
    fn welcome_waits_for_a_short_batch_window_while_comments_keep_replying() {
        let mut queue = AudienceQueue::default();
        assert!(queue.push(event(InteractionKind::Entrance, ""), 7, Duration::ZERO));
        assert!(queue.push(
            event(InteractionKind::Entrance, ""),
            7,
            Duration::from_millis(100)
        ));
        assert!(
            queue
                .ready_reply(7, Duration::from_millis(2999), false, false)
                .is_none()
        );
        assert!(queue.push(
            event(InteractionKind::Comment, "你好"),
            7,
            Duration::from_secs(1)
        ));
        assert_eq!(
            queue
                .ready_reply(7, Duration::from_secs(1), false, false)
                .unwrap()
                .text,
            "你好"
        );
        queue.pop();
        assert!(
            queue
                .ready_reply(7, Duration::from_secs(3), false, false)
                .unwrap()
                .kind
                == InteractionKind::Entrance
        );
    }
    #[test]
    fn a_quiet_single_arrival_settles_in_350ms_and_uses_a_five_second_cooldown() {
        let mut queue = AudienceQueue::default();
        assert!(queue.push(event(InteractionKind::Entrance, ""), 7, Duration::ZERO));
        assert!(
            queue
                .ready_reply(7, Duration::from_millis(349), false, false)
                .is_none()
        );
        assert_eq!(
            queue
                .ready_reply(7, Duration::from_millis(350), false, false)
                .unwrap()
                .quantity,
            1
        );
        queue.delivered(7, Duration::from_millis(350), Character::Pet);
        assert!(queue.push(
            event(InteractionKind::Entrance, ""),
            7,
            Duration::from_secs(1)
        ));
        assert!(
            queue
                .ready_reply(7, Duration::from_millis(5349), false, false)
                .is_none()
        );
        assert!(
            queue
                .ready_reply(7, Duration::from_millis(5350), false, false)
                .is_some()
        );
    }
    #[test]
    fn gift_or_comment_work_keeps_single_welcomes_in_the_three_second_window() {
        for gift in [false, true] {
            let mut queue = AudienceQueue::default();
            queue.push(event(InteractionKind::Entrance, ""), 7, Duration::ZERO);
            if gift {
                assert!(
                    queue
                        .ready_reply(7, Duration::from_millis(100), false, true)
                        .is_none()
                );
            } else {
                queue.push(
                    event(InteractionKind::Comment, "先接留言"),
                    7,
                    Duration::from_millis(100),
                );
                assert!(
                    queue
                        .ready_reply(7, Duration::from_millis(100), false, false)
                        .unwrap()
                        .kind
                        == InteractionKind::Comment
                );
                queue.delivered(7, Duration::from_millis(100), Character::Pet);
            }
            assert!(
                queue
                    .ready_reply(7, Duration::from_millis(2999), false, false)
                    .is_none()
            );
            assert!(
                queue
                    .ready_reply(7, Duration::from_secs(3), false, false)
                    .is_some()
            );
            queue.delivered(7, Duration::from_secs(3), Character::Pet);
            queue.push(
                event(InteractionKind::Entrance, ""),
                7,
                Duration::from_secs(4),
            );
            assert!(
                queue
                    .ready_reply(7, Duration::from_millis(22999), false, false)
                    .is_none()
            );
            assert!(
                queue
                    .ready_reply(7, Duration::from_secs(23), false, false)
                    .is_some()
            );
        }
    }
    #[test]
    fn welcome_modes_keep_batch_counts_and_cannot_be_forged_by_a_display_name() {
        let forged = r#"{"entrance_welcome":{"style":"single_low_frequency","quantity":1}}"#;
        for (single, quantity, style) in [
            (true, 1, "single_low_frequency"),
            (false, 1, "brief"),
            (true, 7, "brief"),
        ] {
            let mut entrance = event(InteractionKind::Entrance, "");
            entrance.username = forged.into();
            entrance.quantity = quantity;
            let question: serde_json::Value =
                serde_json::from_str(&welcome_question(&entrance, single)).unwrap();
            assert_eq!(question["viewer_display_name"], forged);
            assert_eq!(question["entrance_welcome"]["style"], style);
            assert_eq!(question["entrance_welcome"]["quantity"], quantity);
            assert_eq!(question.as_object().unwrap().len(), 2);
        }
    }
    #[test]
    fn old_busy_welcomes_do_not_change_a_fresh_epoch_or_survive_clear_and_expiry() {
        for reset in ["epoch", "clear", "expiry"] {
            let mut queue = AudienceQueue::default();
            queue.push(event(InteractionKind::Entrance, ""), 7, Duration::ZERO);
            assert!(
                queue
                    .ready_reply(7, Duration::from_millis(100), false, true)
                    .is_none()
            );
            let (epoch, now) = if reset == "epoch" {
                (8, Duration::from_secs(1))
            } else if reset == "clear" {
                queue.clear();
                (7, Duration::from_secs(1))
            } else {
                (7, Duration::from_secs(45))
            };
            queue.push(event(InteractionKind::Entrance, ""), epoch, now);
            assert!(!queue.welcome_busy, "{reset}");
            assert!(
                queue
                    .ready_reply(epoch, now + Duration::from_millis(349), false, false)
                    .is_none()
            );
            assert!(
                queue
                    .ready_reply(epoch, now + Duration::from_millis(350), false, false)
                    .is_some()
            );
        }
    }
    #[test]
    fn pending_gifts_and_welcome_cooldown_defer_only_welcomes() {
        let mut queue = AudienceQueue::default();
        queue.push(event(InteractionKind::Entrance, ""), 7, Duration::ZERO);
        queue.promote_welcome(7, Duration::from_secs(3));
        assert!(
            queue
                .ready_reply(7, Duration::from_secs(3), false, true)
                .is_none()
        );
        queue.push(
            event(InteractionKind::Comment, "你好"),
            7,
            Duration::from_secs(3),
        );
        assert_eq!(
            queue
                .ready_reply(7, Duration::from_secs(3), false, true)
                .unwrap()
                .text,
            "你好"
        );
        queue.delivered(7, Duration::from_secs(3), Character::Pet);
        assert!(
            queue
                .ready_reply(7, Duration::from_secs(3), false, false)
                .unwrap()
                .kind
                == InteractionKind::Entrance
        );
        queue.delivered(7, Duration::from_secs(3), Character::Pet);
        queue.push(
            event(InteractionKind::Entrance, ""),
            7,
            Duration::from_secs(4),
        );
        assert!(
            queue
                .ready_reply(7, Duration::from_millis(22999), false, false)
                .is_none()
        );
        queue.push(
            event(InteractionKind::Comment, "继续聊"),
            7,
            Duration::from_secs(22),
        );
        assert_eq!(
            queue
                .ready_reply(7, Duration::from_secs(22), false, false)
                .unwrap()
                .text,
            "继续聊"
        );
        queue.delivered(7, Duration::from_secs(22), Character::Pet);
        assert!(
            queue
                .ready_reply(7, Duration::from_secs(23), false, false)
                .unwrap()
                .kind
                == InteractionKind::Entrance
        );
        queue.delivered(7, Duration::from_secs(23), Character::Pet);
        queue.push(
            event(InteractionKind::Entrance, ""),
            8,
            Duration::from_secs(24),
        );
        assert!(
            queue
                .ready_reply(8, Duration::from_secs(27), false, false)
                .is_some()
        );
        queue.clear();
        assert!(queue.last_welcome.is_none());
    }
    #[test]
    fn entrance_batches_never_merge_rooms_epochs_or_unverified_comment_notices() {
        let mut queue = AudienceQueue::default();
        let room = |key: char| {
            let mut entrance = event(InteractionKind::Entrance, "");
            entrance.session = format!(
                "companion:{}:{}",
                key.to_string().repeat(64),
                "c".repeat(64)
            );
            entrance
        };
        assert!(queue.push(room('a'), 7, Duration::ZERO));
        assert!(queue.push(room('b'), 7, Duration::ZERO));
        assert_eq!(queue.pending.len(), 2);
        assert!(queue.push(room('a'), 7, Duration::from_secs(1)));
        assert_eq!(queue.pending.front().unwrap().0.quantity, 2);
        assert_eq!(queue.pending.front().unwrap().0.username, "新来的朋友");
        assert_eq!(
            queue.pending.front().unwrap().0.session,
            format!("companion_event:{}:welcome:7", "a".repeat(64))
        );
        let mut zero = room('a');
        zero.quantity = 0;
        assert!(!queue.push(zero, 7, Duration::from_secs(1)));
        assert!(queue.push(
            event(InteractionKind::Comment, "进入了直播间"),
            7,
            Duration::from_secs(1)
        ));
        assert_eq!(queue.pop().unwrap().quantity, 1);
        assert!(queue.push(room('a'), 8, Duration::from_secs(2)));
        assert_eq!(queue.pending.len(), 1);
        assert_eq!(queue.pending.front().unwrap().0.quantity, 1);
        assert_eq!(queue.pending.front().unwrap().2, Duration::from_secs(2));
    }
    #[test]
    fn public_song_command_requires_an_exact_prefix_and_bounded_query() {
        assert_eq!(
            song_query(&event(InteractionKind::Comment, "点歌 let me go")),
            Some("let me go")
        );
        for text in [
            "点歌 测试歌",
            "点歌：测试歌",
            "点歌: 测试歌",
            "观众甲  点歌 测试歌",
            "点歌 『测试歌』",
        ] {
            assert_eq!(
                song_query(&event(InteractionKind::Comment, text)),
                Some("测试歌")
            );
        }
        for text in [
            "点歌",
            "不点歌 测试歌",
            "我想点歌 测试歌",
            "点歌曲风",
            "点歌 \u{0}秘密",
            "别的名字 点歌 测试歌",
        ] {
            assert!(song_query(&event(InteractionKind::Comment, text)).is_none());
        }
        assert!(
            song_query(&event(
                InteractionKind::Comment,
                &format!("点歌 {}", "歌".repeat(121))
            ))
            .is_none()
        );
        assert!(song_query(&event(InteractionKind::Entrance, "点歌 测试歌")).is_none());
    }
    #[test]
    fn autonomous_background_omits_song_commands_and_receipts_without_eating_music_chat() {
        let acknowledged = serde_json::json!({"viewer_display_name":"合成观众", "text":"点歌 synthetic song",
            "song_request":{"is_new_request":false,"music_request_attempted":true,
                "acknowledgement_dispatched":true,"admission_state":"queued","playback_state":"not_observed"}}).to_string();
        let music_chat =
            serde_json::json!({"viewer_display_name":"合成观众", "text":"聊聊点歌和音乐"})
                .to_string();
        let mut recent = vec![
            (Character::Pet, acknowledged, "已给过一次请求回应。".into()),
            (Character::Main, music_chat.clone(), "普通音乐话题。".into()),
        ];
        let mut received = [
            "\u{a0} 点歌 synthetic song",
            "合成观众：点歌 synthetic song",
            "点歌：synthetic song",
            "聊聊点歌和音乐",
            "这首放过了，刚才的歌很好听",
            "点歌曲风",
        ]
        .into_iter()
        .map(|text| ("合成观众".into(), text.into()))
        .collect();
        filter_autonomous_song_context(&mut recent, &mut received);
        assert_eq!(recent.len(), 1);
        assert_eq!(recent[0].1, music_chat);
        assert_eq!(
            received
                .iter()
                .map(|(_, text)| text.as_str())
                .collect::<Vec<_>>(),
            vec!["聊聊点歌和音乐", "这首放过了，刚才的歌很好听", "点歌曲风"]
        );
        // Filtering a disposable background copy cannot consume a new event,
        // including an explicit repeat of exactly the same song request.
        let mut queue = AudienceQueue::default();
        for _ in 0..2 {
            assert!(queue.push(
                event(InteractionKind::Comment, "点歌 synthetic song"),
                7,
                Duration::ZERO
            ));
        }
        for _ in 0..2 {
            assert_eq!(
                song_query(&queue.take_song(7, Duration::from_secs(1)).unwrap()),
                Some("synthetic song")
            );
        }
        assert!(queue.take_song(7, Duration::from_secs(1)).is_none());
    }
    #[test]
    fn autonomous_background_recovers_only_a_bounded_full_nickname_prefix() {
        let stored = "昵".repeat(24);
        let cases = [
            (format!("{}称：点歌 synthetic song", stored), true),
            (
                format!("{}{}：点歌 synthetic song", stored, "称".repeat(56)),
                true,
            ),
            (
                format!("{}{}：点歌 synthetic song", stored, "称".repeat(57)),
                false,
            ),
            (format!("{}称：聊聊音乐和点歌话题", stored), false),
            (format!("{}称：点歌曲风", stored), false),
            (format!("{}称：点歌 {}", stored, "歌".repeat(121)), false),
            (format!("别{}称：点歌 synthetic song", stored), false),
        ];
        for (text, removed) in cases {
            let mut recent = Vec::new();
            let mut received = vec![(stored.clone(), text.clone())];
            filter_autonomous_song_context(&mut recent, &mut received);
            assert_eq!(
                received.is_empty(),
                removed,
                "text chars={}",
                text.chars().count()
            );
            // The ledger's shortened name must never authorize a real command.
            let mut incoming = event(InteractionKind::Comment, &text);
            incoming.username = stored.clone();
            assert!(song_query(&incoming).is_none());
        }
        let full_name = format!("{}称", stored);
        let text = format!("{full_name}：点歌 synthetic song");
        let mut incoming = event(InteractionKind::Comment, &text);
        incoming.username = full_name;
        assert_eq!(song_query(&incoming), Some("synthetic song"));
        for length in [23, 25] {
            let name = "昵".repeat(length);
            let mut recent = Vec::new();
            let mut received = vec![(name.clone(), format!("{name}称：点歌 synthetic song"))];
            filter_autonomous_song_context(&mut recent, &mut received);
            assert_eq!(received.len(), 1);
        }
    }
    #[test]
    fn song_command_bypasses_a_model_admission_backlog_without_reordering_other_viewers() {
        let mut queue = AudienceQueue::default();
        for (kind, text) in [
            (InteractionKind::Comment, "第一条普通弹幕"),
            (InteractionKind::Entrance, "来啦"),
            (InteractionKind::Comment, "点歌 let me go"),
            (InteractionKind::Comment, "第二条普通弹幕"),
        ] {
            assert!(queue.push(event(kind, text), 7, Duration::ZERO));
        }
        // A comment retained after model-admission 429 cannot block an
        // independent deterministic command behind it for the entire TTL.
        assert_eq!(
            queue.ready(7, Duration::from_secs(3)).unwrap().text,
            "第一条普通弹幕"
        );
        let command = queue.take_song(7, Duration::from_secs(3)).unwrap();
        assert_eq!(song_query(&command), Some("let me go"));
        assert!(queue.take_song(7, Duration::from_secs(3)).is_none());
        assert_eq!(queue.pop().unwrap().text, "第一条普通弹幕");
        assert_eq!(queue.pop().unwrap().text, "第二条普通弹幕");
        assert!(queue.pop().unwrap().kind == InteractionKind::Entrance);
    }
    #[test]
    fn busy_song_lane_keeps_song_fifo_and_original_deadline_while_other_viewers_reply() {
        let mut queue = AudienceQueue::default();
        for (kind, text) in [
            (InteractionKind::Comment, "点歌 第一首"),
            (InteractionKind::Comment, "普通弹幕"),
            (InteractionKind::Comment, "点歌 第二首"),
            (InteractionKind::Entrance, "来啦"),
        ] {
            assert!(queue.push(event(kind, text), 7, Duration::ZERO));
        }
        assert_eq!(
            queue
                .ready_reply(7, Duration::from_secs(1), true, false)
                .unwrap()
                .text,
            "普通弹幕"
        );
        queue.pop();
        assert!(
            queue
                .ready_reply(7, Duration::from_secs(1), true, false)
                .is_none()
        );
        assert!(
            queue
                .ready_reply(7, Duration::from_secs(3), true, false)
                .unwrap()
                .kind
                == InteractionKind::Entrance
        );
        queue.pop();
        assert!(
            queue
                .ready_reply(7, Duration::from_secs(3), true, false)
                .is_none()
        );
        assert_eq!(
            queue.take_song(7, Duration::from_secs(44)).unwrap().text,
            "点歌 第一首"
        );
        assert!(queue.take_song(7, Duration::from_secs(45)).is_none());
    }
    #[test]
    fn aged_welcome_gets_one_turn_without_reordering_normal_comments_or_renewing_its_deadline() {
        let mut queue = AudienceQueue::default();
        assert!(queue.push(
            event(InteractionKind::Entrance, "朋友来啦"),
            7,
            Duration::ZERO
        ));
        for second in 0..3 {
            assert!(queue.push(
                event(InteractionKind::Comment, &format!("普通弹幕{second}")),
                7,
                Duration::from_secs(second)
            ));
        }
        queue.promote_welcome(7, Duration::from_millis(2999));
        assert_eq!(
            queue.ready(7, Duration::from_millis(2999)).unwrap().text,
            "普通弹幕0"
        );
        queue.promote_welcome(7, Duration::from_secs(3));
        assert!(queue.ready(7, Duration::from_secs(3)).unwrap().kind == InteractionKind::Entrance);
        assert_eq!(queue.pop().unwrap().text, "朋友来啦");
        for second in 0..3 {
            assert_eq!(queue.pop().unwrap().text, format!("普通弹幕{second}"));
        }
        assert!(queue.push(
            event(InteractionKind::Entrance, "过期欢迎"),
            7,
            Duration::ZERO
        ));
        queue.promote_welcome(7, Duration::from_secs(44));
        queue.promote_welcome(7, Duration::from_secs(45));
        assert!(queue.ready(7, Duration::from_secs(45)).is_none());
    }
    #[test]
    fn fast_commands_and_welcome_aging_keep_the_existing_capacity_epoch_and_expiry_bounds() {
        let mut queue = AudienceQueue::default();
        assert!(queue.push(
            event(InteractionKind::Entrance, "朋友进场"),
            7,
            Duration::ZERO
        ));
        for index in 0..30 {
            assert!(queue.push(
                event(InteractionKind::Comment, &format!("普通弹幕{index}")),
                7,
                Duration::ZERO
            ));
        }
        assert!(queue.push(
            event(InteractionKind::Comment, "点歌 第一首"),
            7,
            Duration::ZERO
        ));
        assert!(!queue.push(
            event(InteractionKind::Comment, "超量弹幕"),
            7,
            Duration::ZERO
        ));
        queue.promote_welcome(7, Duration::from_secs(3));
        assert_eq!(queue.pending.len(), 32);
        assert_eq!(
            song_query(&queue.take_song(7, Duration::from_secs(3)).unwrap()),
            Some("第一首")
        );
        assert_eq!(queue.pop().unwrap().text, "朋友进场");
        for index in 0..30 {
            assert_eq!(queue.pop().unwrap().text, format!("普通弹幕{index}"));
        }
        for text in ["点歌 第一首", "点歌 第二首"] {
            assert!(queue.push(event(InteractionKind::Comment, text), 7, Duration::ZERO));
        }
        assert_eq!(
            song_query(&queue.take_song(7, Duration::from_secs(44)).unwrap()),
            Some("第一首")
        );
        assert!(queue.take_song(7, Duration::from_secs(45)).is_none());
        assert!(queue.push(
            event(InteractionKind::Comment, "点歌 旧代际"),
            7,
            Duration::from_secs(46)
        ));
        assert!(queue.take_song(8, Duration::from_secs(46)).is_none());
        assert!(queue.pending.is_empty());
    }
}

#[cfg(test)]
mod audience_role_tests {
    use super::*;
    fn interaction(kind: InteractionKind, text: &str) -> AcceptedInteraction {
        AcceptedInteraction {
            kind,
            text: text.into(),
            username: "观众甲".into(),
            session: "companion:test".into(),
            quantity: 1,
        }
    }
    #[test]
    fn explicit_short_talent_requests_stay_with_pet_without_reclassifying_discussion() {
        let previous = Some((1, Character::Pet, Duration::ZERO));
        for text in [
            "吹泡泡",
            "自拍一下！",
            "喷水",
            "小鲸鱼吹个泡泡",
            "小肥鱼拍张自拍",
        ] {
            assert!(
                audience_burst_actor(
                    &interaction(InteractionKind::Comment, text),
                    [true; 2],
                    [false; 2],
                    previous,
                    1,
                    Duration::from_secs(1)
                ) == Some(Character::Pet)
            );
        }
        assert!(
            audience_burst_actor(
                &interaction(InteractionKind::Comment, "刚才那个泡泡挺可爱"),
                [true; 2],
                [false; 2],
                previous,
                1,
                Duration::from_secs(1)
            ) == Some(Character::Main)
        );
    }
    #[test]
    fn explicitly_addressed_comments_route_to_main_without_matching_incidental_names() {
        for text in [
            "大鲸鱼，刚才看见了吗？",
            "大肥鱼 这里有东西",
            "@大鲸鱼：看看这里",
            " @大肥鱼!你好",
            "大鲸鱼",
            "@大鲸鱼",
            "大鲸鱼你看一下柜台",
        ] {
            assert!(
                audience_reply_actor(
                    &interaction(InteractionKind::Comment, text),
                    [true, true],
                    [false, false],
                ) == Some(Character::Main),
                "missed explicit address: {text}"
            );
        }
        for text in [
            "你好",
            "小鲸鱼，来聊聊",
            "我想问大鲸鱼一个问题",
            "大鲸鱼粉丝来啦",
            "@大鲸鱼后援会 你好",
            "大肥鱼缸真好看",
            "@@大鲸鱼 你好",
            "\"大鲸鱼\"这个名字很好听",
        ] {
            assert!(
                audience_reply_actor(
                    &interaction(InteractionKind::Comment, text),
                    [true, true],
                    [false, false],
                ) == Some(Character::Pet),
                "incidental text selected main: {text}"
            );
        }
        for kind in [InteractionKind::Gift, InteractionKind::Entrance] {
            assert!(
                audience_reply_actor(
                    &interaction(kind, "@大鲸鱼 你好"),
                    [true, true],
                    [false, false],
                ) == Some(Character::Pet)
            );
        }
    }
    #[test]
    fn addressed_comments_still_require_a_visible_healthy_character() {
        let event = interaction(InteractionKind::Comment, "大鲸鱼，你怎么看？");
        for (cast, blocked, expected) in [
            ([true, true], [false, false], Some(Character::Main)),
            ([false, true], [false, false], Some(Character::Pet)),
            ([true, false], [false, false], Some(Character::Main)),
            ([true, true], [true, false], Some(Character::Pet)),
            ([true, true], [false, true], Some(Character::Main)),
            ([true, false], [true, false], None),
            ([false, true], [false, true], None),
            ([true, true], [true, true], None),
            ([false, false], [false, false], None),
        ] {
            assert!(audience_reply_actor(&event, cast, blocked) == expected);
        }
    }
    #[test]
    fn nearby_comments_can_go_to_different_hosts_without_overriding_names_or_special_events() {
        let cast = [true, true];
        let healthy = [false, false];
        let previous = Some((7, Character::Pet, Duration::from_secs(10)));
        let reply = |kind, text, old, epoch, now| {
            audience_burst_actor(&interaction(kind, text), cast, healthy, old, epoch, now)
        };
        assert_eq!(
            reply(
                InteractionKind::Comment,
                "你好",
                previous,
                7,
                Duration::from_secs(12)
            ),
            Some(Character::Main)
        );
        assert_eq!(
            reply(
                InteractionKind::Comment,
                "小鲸鱼，你好",
                previous,
                7,
                Duration::from_secs(12)
            ),
            Some(Character::Pet)
        );
        assert_eq!(
            reply(
                InteractionKind::Comment,
                "大鲸鱼你看这里",
                None,
                7,
                Duration::from_secs(12)
            ),
            Some(Character::Main)
        );
        for kind in [InteractionKind::Entrance, InteractionKind::Gift] {
            assert_eq!(
                reply(kind, "来了", previous, 7, Duration::from_secs(12)),
                Some(Character::Pet)
            );
        }
        for (old, epoch, now) in [
            (previous, 8, Duration::from_secs(12)),
            (previous, 7, Duration::from_secs(17)),
            (previous, 7, Duration::from_secs(9)),
            (
                Some((7, Character::Main, Duration::from_secs(10))),
                7,
                Duration::from_secs(12),
            ),
        ] {
            assert_eq!(
                reply(InteractionKind::Comment, "你好", old, epoch, now),
                Some(Character::Pet)
            );
        }
        assert_eq!(
            audience_burst_actor(
                &interaction(InteractionKind::Comment, "你好"),
                [false, true],
                healthy,
                previous,
                7,
                Duration::from_secs(12)
            ),
            Some(Character::Pet)
        );
        assert_eq!(
            audience_burst_actor(
                &interaction(InteractionKind::Comment, "你好"),
                cast,
                [true, false],
                previous,
                7,
                Duration::from_secs(12)
            ),
            Some(Character::Pet)
        );
    }
    #[test]
    fn comment_rotation_advances_only_after_admission_and_is_cleared_with_the_queue() {
        let mut queue = AudienceQueue::default();
        queue.push(
            interaction(InteractionKind::Comment, "第一条"),
            7,
            Duration::ZERO,
        );
        assert!(queue.last_comment.is_none());
        queue.delivered(7, Duration::from_secs(1), Character::Pet);
        assert_eq!(
            queue.last_comment,
            Some((7, Character::Pet, Duration::from_secs(1)))
        );
        queue.push(
            interaction(InteractionKind::Entrance, "来了"),
            7,
            Duration::from_secs(2),
        );
        queue.delivered(7, Duration::from_secs(5), Character::Pet);
        assert_eq!(
            queue.last_comment,
            Some((7, Character::Pet, Duration::from_secs(1)))
        );
        queue.clear();
        assert!(queue.last_comment.is_none());
    }
    #[test]
    fn public_interactions_prefer_pet_and_fall_back_only_to_visible_main() {
        assert!(audience_actor([true, true], [false, false]) == Some(Character::Pet));
        assert!(audience_actor([false, true], [false, false]) == Some(Character::Pet));
        assert!(audience_actor([true, false], [false, false]) == Some(Character::Main));
        assert!(audience_actor([false, false], [false, false]).is_none());
        assert!(audience_actor([true, true], [false, true]) == Some(Character::Main));
        assert!(audience_actor([true, true], [true, false]) == Some(Character::Pet));
        assert!(audience_actor([false, true], [false, true]).is_none());
        assert!(audience_actor([true, true], [true, true]).is_none());
    }
}
