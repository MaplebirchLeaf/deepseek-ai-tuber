//! Yield only an unexecuted game model plan, never a tool or delivered input.
use super::{App, PROVIDER_TIMEOUT, PendingTurn};
use crate::{
    conversation::ModelRequest,
    runtime::{Character, Mode},
};
use serde_json::{Value, json};
use std::sync::atomic::Ordering;

pub(super) struct GamePlanning {
    id: String,
    epoch: u64,
    generation: u64,
    requested: bool,
}

impl App {
    pub(super) fn provider_call(
        &self,
        request: &ModelRequest,
        pending: &PendingTurn,
        body: Value,
    ) -> (Result<Value, &'static str>, bool) {
        if !pending.game {
            return (
                self.capability(
                    "provider.complete",
                    request.id.epoch(),
                    pending.actor,
                    json!({"body":body}),
                    PROVIDER_TIMEOUT,
                ),
                false,
            );
        }
        let id = format!(
            "game:{}:{}:{}:{}",
            self.boot,
            request.id.epoch(),
            request.id.ticket(),
            request.id.round()
        );
        let mut payload = self.envelope(request.id.epoch(), Character::Main);
        payload["body"] = body;
        payload["planning_id"] = json!(id);
        payload["game_generation"] = json!(pending.game_generation);
        // Publishing Flight after enqueue keeps a subsequent cancel behind the
        // original plan in the single writer FIFO, even before stdin is written.
        let result = self
            .rpc
            .call_with_queued("provider.complete", payload, PROVIDER_TIMEOUT, || {
                *self.game_planning.lock().unwrap() = Some(GamePlanning {
                    id: id.clone(),
                    epoch: request.id.epoch(),
                    generation: pending.game_generation,
                    requested: false,
                });
            })
            .map_err(|error| error.code());
        let mut flight = self.game_planning.lock().unwrap();
        let yielded = if flight.as_ref().is_some_and(|current| current.id == id) {
            flight.take().is_some_and(|current| current.requested)
        } else {
            false
        };
        (result, yielded)
    }

    pub(super) fn preempt_game_plan_for_audience(&self) {
        let state = self.core.lock().unwrap().status();
        if state.mode != Mode::Running || !self.game_auto.load(Ordering::SeqCst) {
            return;
        }
        let Some(room) = self.active_public_room(state.epoch) else {
            return;
        };
        let waiting = self.pending.lock().unwrap().values().any(|p| {
            !p.autonomous
                && !p.game
                && p.public_room.as_deref() == Some(room.as_str())
                && p.viewer_display_name().is_some()
        });
        if !waiting {
            return;
        }
        let target = {
            let mut flight = self.game_planning.lock().unwrap();
            let Some(plan) = flight.as_mut() else {
                return;
            };
            if plan.requested
                || plan.epoch != state.epoch
                || plan.generation != self.game_generation.load(Ordering::SeqCst)
            {
                return;
            }
            plan.requested = true;
            (plan.id.clone(), plan.epoch, plan.generation)
        };
        // No owner/core/flight lock is held across I/O: pause and estop retain priority.
        // The acknowledgement means requested, never that the physical call ended.
        let _ = self.capability(
            "provider.cancel_plan",
            target.1,
            Character::Main,
            json!({"planning_id":target.0,"game_generation":target.2}),
            super::CAP_TIMEOUT,
        );
    }
}
