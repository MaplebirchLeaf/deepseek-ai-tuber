//! One bounded deterministic song lane; media receipts never block audience polling.
use super::{App, CAP_TIMEOUT, room_context::event_room};
use crate::{
    broadcast::AcceptedInteraction,
    runtime::{Character, Mode},
};
use serde_json::json;
use std::{
    sync::{
        Arc,
        atomic::{AtomicBool, Ordering},
        mpsc,
    },
    thread,
    time::Duration,
};

struct SongCommand {
    event: AcceptedInteraction,
    epoch: u64,
    actor: Character,
    query: String,
}
pub(super) struct SongLane {
    sender: Option<mpsc::SyncSender<SongCommand>>,
    busy: Arc<AtomicBool>,
    worker: Option<thread::JoinHandle<()>>,
}
impl SongLane {
    pub(super) fn new(app: Arc<App>) -> Self {
        let (sender, receiver) = mpsc::sync_channel::<SongCommand>(1);
        let busy = Arc::new(AtomicBool::new(false));
        let occupied = busy.clone();
        let worker = thread::spawn(move || {
            while app.running.load(Ordering::SeqCst) {
                match receiver.recv_timeout(Duration::from_millis(100)) {
                    Ok(command) => {
                        dispatch(&app, command);
                        occupied.store(false, Ordering::SeqCst);
                    }
                    Err(mpsc::RecvTimeoutError::Timeout) => {}
                    Err(mpsc::RecvTimeoutError::Disconnected) => break,
                }
            }
        });
        Self {
            sender: Some(sender),
            busy,
            worker: Some(worker),
        }
    }
    pub(super) fn available(&self) -> bool {
        !self.busy.load(Ordering::SeqCst)
    }
    pub(super) fn submit(
        &self,
        event: AcceptedInteraction,
        epoch: u64,
        actor: Character,
        query: String,
    ) -> bool {
        // The poller is the only sender. Reserve before send so a newly awoken
        // worker cannot finish and have its release overwritten by the poller.
        if self.busy.swap(true, Ordering::SeqCst) {
            return false;
        }
        let sent = self.sender.as_ref().is_some_and(|sender| {
            sender
                .try_send(SongCommand {
                    event,
                    epoch,
                    actor,
                    query,
                })
                .is_ok()
        });
        if !sent {
            self.busy.store(false, Ordering::SeqCst);
        }
        sent
    }
}
impl Drop for SongLane {
    fn drop(&mut self) {
        self.sender.take();
        // Host shutdown closes the shared RPC owner before joining its poller,
        // which releases any outstanding media call rather than retrying it.
        if let Some(worker) = self.worker.take() {
            let _ = worker.join();
        }
    }
}
fn current(app: &App, command: &SongCommand, room: &str) -> bool {
    let _owner = app.owner.lock().unwrap();
    let state = app.core.lock().unwrap().status();
    app.running.load(Ordering::SeqCst)
        && app.rpc.is_healthy()
        && state.mode == Mode::Running
        && state.epoch == command.epoch
        && app.active_public_room(command.epoch).as_deref() == Some(room)
        && app
            .config
            .current_cast()
            .is_ok_and(|cast| cast[usize::from(command.actor == Character::Pet)])
}
fn dispatch(app: &App, command: SongCommand) {
    let Some(room) = event_room(&command.event.session) else {
        return;
    };
    if !current(app, &command, &room) {
        return;
    }
    // Exactly one music admission. A timeout/rejection is never retried.
    let result = app.capability(
        "music.play",
        command.epoch,
        command.actor,
        json!({"query":command.query}),
        CAP_TIMEOUT,
    );
    if !current(app, &command, &room) {
        return;
    }
    let text = match result {
        Ok(receipt) if receipt["status"] == "queued" => {
            format!("好，我给你找《{}》。", command.query)
        }
        Ok(_) => "这首暂时没排上，带上歌手名再试试？".to_owned(),
        Err(_) => "还没等到这首的回音，先别重复点呀。".to_owned(),
    };
    if app
        .capability(
            "speech.priority",
            command.epoch,
            command.actor,
            json!({"text":text}),
            CAP_TIMEOUT,
        )
        .is_ok_and(|receipt| super::speech_dispatched(&receipt))
    {
        let question =
            json!({"viewer_display_name":command.event.username,"text":command.event.text})
                .to_string();
        app.record_public_turn(&room, command.epoch, command.actor, &question, &text, None);
    }
}
