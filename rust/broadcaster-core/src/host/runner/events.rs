//! Trusted worker polling runs separately from model calls. No public real-event HTTP route.
use super::{App, CAP_TIMEOUT, PendingTurn};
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
                                    InteractionKind::Gift => (
                                        EventKind::Gift,
                                        format!(
                                            "{}送来了{}份{}。请自然简短回应这个实际礼物事件。",
                                            event.username,
                                            event.quantity,
                                            event.text.chars().take(256).collect::<String>()
                                        ),
                                    ),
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
        // Short steps let normal shutdown release the pipe without a long sleeping join.
        for _ in 0..10 {
            if !app.running.load(Ordering::SeqCst) {
                break;
            }
            thread::sleep(Duration::from_millis(100));
        }
    }
}
