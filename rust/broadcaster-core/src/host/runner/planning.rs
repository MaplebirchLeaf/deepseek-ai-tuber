//! Yield only unexecuted game observations/plans, never a tool or delivered input.
use super::{App, PROVIDER_TIMEOUT, PendingTurn};
use crate::{
    conversation::{ModelRequest, RequestId},
    rpc::RpcError,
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
    fn public_audience_pending(&self, epoch: u64) -> bool {
        let Some(room) = self.active_public_room(epoch) else {
            return false;
        };
        self.pending.lock().unwrap().values().any(|pending| {
            !pending.autonomous
                && !pending.game
                && pending.public_room.as_deref() == Some(room.as_str())
                && pending.viewer_display_name().is_some()
        })
    }

    /// An observation may finish after a viewer was admitted. Release only
    /// this still-unexecuted game turn; no provider retry, media cancel or input.
    pub(super) fn yield_observed_game_for_audience(
        &self,
        id: RequestId,
        pending: &PendingTurn,
    ) -> bool {
        let _owner = self.owner.lock().unwrap();
        let state = self.core.lock().unwrap().status();
        if !pending.game
            || !self.game_current(pending)
            || state.mode != Mode::Running
            || state.epoch != id.epoch()
            || !self.public_audience_pending(state.epoch)
            || self.core.lock().unwrap().fail_model(id).is_err()
        {
            return false;
        }
        self.planning_yields.fetch_add(1, Ordering::SeqCst);
        if let Some(reply) = &pending.reply {
            let _ = reply.send(Err("game_yielded_to_audience"));
        }
        eprintln!("GAME_PLAN_YIELDED observed_audience_priority");
        true
    }

    pub(super) fn provider_call(
        &self,
        request: &ModelRequest,
        pending: &PendingTurn,
        body: Value,
    ) -> (Result<Value, RpcError>, bool) {
        if !pending.game {
            let mut payload = self.envelope(request.id.epoch(), pending.actor);
            payload["body"] = body;
            // Only the scheduler's typed lease can grant a social deadline.
            // Audience JSON never decides its request class.
            let class = {
                let core = self.core.lock().unwrap();
                if core.is_gift_turn(request.id) {
                    Some("gift")
                } else if core.is_entrance_turn(request.id) {
                    Some("welcome")
                } else {
                    None
                }
            };
            if let Some(class) = class {
                payload["request_class"] = json!(class);
            }
            return (
                self.rpc
                    .call("provider.complete", payload, PROVIDER_TIMEOUT),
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
        let result =
            self.rpc
                .call_with_queued("provider.complete", payload, PROVIDER_TIMEOUT, || {
                    *self.game_planning.lock().unwrap() = Some(GamePlanning {
                        id: id.clone(),
                        epoch: request.id.epoch(),
                        generation: pending.game_generation,
                        requested: false,
                    });
                });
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
        if !self.public_audience_pending(state.epoch) {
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
