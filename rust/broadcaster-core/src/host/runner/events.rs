//! Trusted worker polling runs separately from model calls. No public real-event HTTP route.
use super::{App, CAP_TIMEOUT, PendingTurn, gift_queue::GiftQueue};
use crate::gift_reaction::GiftNotice;
use crate::{
    broadcast::{FeedBatch, FeedConnection, InteractionKind, clock_seconds},
    runtime::{Character, EventKind, Mode},
};
use serde_json::json;
use std::{
    sync::{Arc, atomic::Ordering},
    thread,
    time::Duration,
};

pub(super) fn poll_loop(app: Arc<App>) {
    let mut gifts = GiftQueue::default();
    while app.running.load(Ordering::SeqCst) {
        let epoch = app.core.lock().unwrap().status().epoch;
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
                let accepted = app.broadcast.lock().unwrap().ingest(&batch, &app.policy);
                if let Ok(events) = accepted {
                    // Durable commit precedes ack. Failed ack causes a safe idempotent replay.
                    if !batch.batch_id().is_empty() {
                        let current = app.core.lock().unwrap().status().epoch;
                        let _=app.rpc.call("broadcast.ack",json!({"boot_id":app.boot,"epoch":current,"actor":"main","batch_id":batch.batch_id()}),CAP_TIMEOUT);
                    }
                    let _owner = app.owner.lock().unwrap();
                    let current = app.core.lock().unwrap().status();
                    if current.mode == Mode::Running
                        && current.epoch == epoch
                        && app.running.load(Ordering::SeqCst)
                    {
                        let cast = app.config.current_cast().unwrap_or([false, false]);
                        let actor = if cast[0] {
                            Some(Character::Main)
                        } else if cast[1] {
                            Some(Character::Pet)
                        } else {
                            None
                        };
                        if let Some(actor) = actor {
                            for event in events {
                                let (kind, question) = match event.kind {
                                    InteractionKind::Comment => (EventKind::Comment, event.text),
                                    InteractionKind::Gift => {
                                        if !gifts.push(event, epoch, app.started.elapsed()) {
                                            eprintln!(
                                                "gift reaction batch full; durable receipt retained"
                                            );
                                        }
                                        continue;
                                    }
                                    InteractionKind::Entrance => (
                                        EventKind::Entrance,
                                        format!("{}进入了直播间。请简短欢迎。", event.username),
                                    ),
                                };
                                let _ = app.admit(
                                    kind,
                                    PendingTurn {
                                        actor,
                                        username: event.username,
                                        session: event.session,
                                        question,
                                        speak: true,
                                        show: true,
                                        autonomous: false,
                                        game: false,
                                        game_generation: 0,
                                        reply: None,
                                    },
                                );
                            }
                        }
                    }
                } else {
                    *app.broadcast_connection.lock().unwrap() =
                        (FeedConnection::WaitingLive, batch.heartbeat());
                }
            }
        } else {
            *app.broadcast_connection.lock().unwrap() = (FeedConnection::Disconnected, 0);
        }
        dispatch_gift(&app, &mut gifts);
        // Short steps let normal shutdown release the pipe without a long sleeping join.
        for _ in 0..10 {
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
    let live = clock_seconds()
        .is_ok_and(|now| connection.with_freshness(heartbeat, now) == FeedConnection::Live);
    if state.mode != Mode::Running || !live {
        gifts.clear();
        return;
    }
    if state.inflight
        || state.pending != 0
        || gifts.ready(state.epoch, app.started.elapsed()).is_none()
    {
        return;
    }
    // Generating thanks must wait through both ongoing speech and queued synthesis.
    let Ok(audio) = app.query("speech.status", Character::Main) else {
        return;
    };
    if audio
        .get("speech_active")
        .and_then(serde_json::Value::as_bool)
        != Some(false)
        || audio
            .get("queued_speech")
            .and_then(serde_json::Value::as_u64)
            != Some(0)
        || audio
            .get("queued_synthesis")
            .and_then(serde_json::Value::as_u64)
            != Some(0)
    {
        return;
    }
    let _owner = app.owner.lock().unwrap();
    let current = app.core.lock().unwrap().status();
    if current.epoch != state.epoch
        || current.mode != Mode::Running
        || current.inflight
        || current.pending != 0
    {
        return;
    }
    let cast = app.config.current_cast().unwrap_or([false, false]);
    let actor = if cast[0] {
        Character::Main
    } else if cast[1] {
        Character::Pet
    } else {
        return;
    };
    let now = app.started.elapsed();
    let Some(event) = gifts.ready(current.epoch, now) else {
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
