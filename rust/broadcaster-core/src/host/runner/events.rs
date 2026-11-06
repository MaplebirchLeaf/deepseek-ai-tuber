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
    sync::{Arc, atomic::Ordering},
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
        dispatch_gift(&app, &mut gifts);
        dispatch_audience(&app, &mut audience, &songs);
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
    let Some(actor) = audience_actor(cast, app.provider_failures.lock().unwrap().map(|n| n >= 3))
    else {
        return;
    };
    let now = app.started.elapsed();
    let Some(event) = gifts.ready(current.playback_epoch, now) else {
        return;
    };
    let question = GiftNotice::new(&event.username, &event.text, event.quantity).encode();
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
}
impl AudienceQueue {
    fn prune(&mut self, epoch: u64, now: Duration) {
        let before = self.pending.len();
        self.pending.retain(|(_, seen_epoch, seen)| {
            *seen_epoch == epoch && now >= *seen && now - *seen < Duration::from_secs(45)
        });
        let expired = before - self.pending.len();
        if expired != 0 {
            eprintln!("audience_reaction_expired count={expired}");
        }
    }
    fn push(&mut self, event: AcceptedInteraction, epoch: u64, now: Duration) -> bool {
        self.prune(epoch, now);
        if self.pending.len() >= 32 || event.kind == InteractionKind::Gift {
            return false;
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
        self.pending.pop_front().map(|(event, _, _)| event)
    }
    fn ready_reply(
        &mut self,
        epoch: u64,
        now: Duration,
        songs_enabled: bool,
    ) -> Option<&AcceptedInteraction> {
        self.prune(epoch, now);
        if songs_enabled {
            // Busy music must not become a second model-driven song request,
            // nor keep unrelated comments/welcomes behind its original slot.
            let index = self
                .pending
                .iter()
                .position(|(event, _, _)| song_query(event).is_none())?;
            if index != 0 {
                let next = self.pending.remove(index)?;
                self.pending.push_front(next);
            }
        }
        self.ready(epoch, now)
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
    if event.kind == InteractionKind::Comment && cast[0] && !blocked[0] {
        let text = event.text.trim_start();
        let text = text.strip_prefix('@').unwrap_or(text);
        let addressed = ["大鲸鱼", "大肥鱼"].iter().any(|name| {
            text.strip_prefix(name).is_some_and(|rest| {
                rest.is_empty()
                    || rest.starts_with(|c: char| {
                        c.is_whitespace() || ",，.。!！?？:：;；、".contains(c)
                    })
            })
        });
        if addressed {
            return Some(Character::Main);
        }
    }
    audience_actor(cast, blocked)
}

fn song_query(event: &AcceptedInteraction) -> Option<&str> {
    if event.kind != InteractionKind::Comment {
        return None;
    }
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
    query(&event.text).or_else(|| {
        let rest = event.text.trim().strip_prefix(&event.username)?;
        if !rest.starts_with(|c: char| c.is_whitespace() || matches!(c, ':' | '：')) {
            return None;
        }
        query(rest.trim_start_matches(|c: char| c.is_whitespace() || matches!(c, ':' | '：')))
    })
}

fn dispatch_audience(app: &App, queue: &mut AudienceQueue, songs: &SongLane) {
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
    let Some(event) = queue.ready_reply(state.playback_epoch, app.started.elapsed(), songs_enabled)
    else {
        return;
    };
    let Some(actor) = audience_reply_actor(
        event,
        cast,
        app.provider_failures.lock().unwrap().map(|n| n >= 3),
    ) else {
        return; // Keep the event's original deadline while both roles need operator recovery.
    };
    let (kind, question) = match event.kind {
        InteractionKind::Comment => (EventKind::Comment, event.text.clone()),
        InteractionKind::Entrance => (
            EventKind::Entrance,
            format!("{}进入了直播间。请简短欢迎。", event.username),
        ),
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
            game: false,
            game_generation: 0,
            public_room: event_room(&event.session),
            reply: None,
        },
    );
    match result {
        Ok(_) => {
            queue.pop();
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
                .ready_reply(7, Duration::from_secs(1), true)
                .unwrap()
                .text,
            "普通弹幕"
        );
        queue.pop();
        assert!(
            queue
                .ready_reply(7, Duration::from_secs(1), true)
                .unwrap()
                .kind
                == InteractionKind::Entrance
        );
        queue.pop();
        assert!(queue.ready_reply(7, Duration::from_secs(2), true).is_none());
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
    fn explicitly_addressed_comments_route_to_main_without_matching_incidental_names() {
        for text in [
            "大鲸鱼，刚才看见了吗？",
            "大肥鱼 这里有东西",
            "@大鲸鱼：看看这里",
            " @大肥鱼!你好",
            "大鲸鱼",
            "@大鲸鱼",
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
