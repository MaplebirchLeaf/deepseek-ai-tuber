//! Bounded speech batching; the original durable gift rows are never changed.
use crate::broadcast::{AcceptedInteraction, InteractionKind};
use std::{collections::VecDeque, time::Duration};

struct Batch {
    event: AcceptedInteraction,
    epoch: u64,
    first_seen: Duration,
    reacted: bool,
}

#[derive(Default)]
pub(super) struct GiftQueue {
    pending: VecDeque<Batch>,
    last_success: Option<Duration>,
    last_reaction: Option<Duration>,
}
impl GiftQueue {
    fn prune(&mut self, epoch: u64, now: Duration) {
        self.pending.retain(|batch| {
            batch.epoch == epoch
                && now >= batch.first_seen
                && now - batch.first_seen < Duration::from_secs(45)
        });
    }
    pub(super) fn push(
        &mut self,
        mut event: AcceptedInteraction,
        epoch: u64,
        now: Duration,
    ) -> bool {
        if event.kind != InteractionKind::Gift || event.quantity == 0 {
            return false;
        }
        self.prune(epoch, now);
        event.quantity = event.quantity.min(320_000);
        if event.session.starts_with("companion:")
            && let Some(batch) = self.pending.iter_mut().find(|batch| {
                batch.event.session == event.session
                    && batch.event.username == event.username
                    && batch.event.text == event.text
            })
        {
            batch.event.quantity = batch
                .event
                .quantity
                .saturating_add(event.quantity)
                .min(320_000);
            return true;
        }
        if self.pending.len() >= 32 {
            return false;
        }
        self.pending.push_back(Batch {
            event,
            epoch,
            first_seen: now,
            reacted: false,
        });
        true
    }
    pub(super) fn has_pending(&mut self, epoch: u64, now: Duration) -> bool {
        self.prune(epoch, now);
        !self.pending.is_empty()
    }
    /// Inspection does not remove a batch or renew its dwell/expiry on a rejected admission.
    pub(super) fn ready(&mut self, epoch: u64, now: Duration) -> Option<&AcceptedInteraction> {
        self.prune(epoch, now);
        if self
            .last_success
            .is_some_and(|last| now < last || now - last < Duration::from_secs(2))
        {
            return None;
        }
        self.pending
            .front()
            .filter(|batch| now - batch.first_seen >= Duration::from_millis(200))
            .map(|batch| &batch.event)
    }
    pub(super) fn pop(&mut self) -> Option<AcceptedInteraction> {
        self.pending.pop_front().map(|batch| batch.event)
    }
    /// Visual acknowledgement is independent of model admission and its cooldown.
    pub(super) fn reaction_ready(
        &mut self,
        epoch: u64,
        now: Duration,
    ) -> Option<&AcceptedInteraction> {
        self.prune(epoch, now);
        if self
            .last_reaction
            .is_some_and(|last| now < last || now - last < Duration::from_millis(750))
        {
            return None;
        }
        self.pending
            .iter()
            .find(|batch| !batch.reacted)
            .map(|batch| &batch.event)
    }
    pub(super) fn reacted(&mut self, now: Duration) {
        if let Some(batch) = self.pending.iter_mut().find(|batch| !batch.reacted) {
            batch.reacted = true;
            self.last_reaction = Some(now);
        }
    }
    pub(super) fn visual_reserved(&self) -> bool {
        self.pending.front().is_some_and(|batch| batch.reacted)
    }
    pub(super) fn delivered(&mut self, now: Duration) {
        self.last_success = Some(now);
    }
    pub(super) fn clear(&mut self) {
        self.pending.clear();
        self.last_success = None;
        self.last_reaction = None;
    }
    #[cfg(test)]
    pub(super) fn len(&self) -> usize {
        self.pending.len()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn event(session: &str, text: &str, quantity: u32) -> AcceptedInteraction {
        AcceptedInteraction {
            kind: InteractionKind::Gift,
            username: "朋友".into(),
            text: text.into(),
            quantity,
            session: session.into(),
        }
    }
    fn at(seconds: u64) -> Duration {
        Duration::from_secs(seconds)
    }
    #[test]
    fn visual_ack_is_immediate_once_per_batch_without_waiting_for_speech_admission() {
        let mut queue = GiftQueue::default();
        queue.push(event("companion:r:a", "小心心", 1), 1, at(0));
        assert!(queue.ready(1, at(0)).is_none());
        assert!(queue.reaction_ready(1, at(0)).is_some());
        queue.reacted(at(0));
        queue.push(event("companion:r:a", "小心心", 2), 1, at(0));
        assert!(queue.reaction_ready(1, at(1)).is_none());
        assert_eq!(queue.ready(1, at(1)).unwrap().quantity, 3);
        queue.push(event("companion:r:b", "鲜花", 1), 1, at(1));
        assert_eq!(queue.reaction_ready(1, at(1)).unwrap().text, "鲜花");
        queue.reacted(at(1));
        assert!(queue.reaction_ready(1, at(2)).is_none());
        assert_eq!(queue.len(), 2);
    }
    #[test]
    fn visual_ack_respects_epoch_expiry_and_burst_cooldown() {
        let mut queue = GiftQueue::default();
        queue.push(event("companion:r:a", "小心心", 1), 7, at(0));
        queue.reacted(at(0));
        queue.push(event("companion:r:b", "鲜花", 1), 7, at(0));
        assert!(
            queue
                .reaction_ready(7, Duration::from_millis(749))
                .is_none()
        );
        assert!(
            queue
                .reaction_ready(7, Duration::from_millis(750))
                .is_some()
        );
        assert!(queue.reaction_ready(8, at(1)).is_none());
        queue.push(event("companion:r:b", "鲜花", 1), 8, at(1));
        assert!(queue.reaction_ready(8, at(46)).is_none());
    }
    #[test]
    fn rate_limit_retry_retains_the_same_batch_until_success() {
        let mut queue = GiftQueue::default();
        assert!(queue.push(event("companion:room:a", "小心心", 1), 1, at(0)));
        assert!(queue.ready(1, Duration::from_millis(199)).is_none());
        assert_eq!(
            queue.ready(1, Duration::from_millis(200)).unwrap().quantity,
            1
        );
        assert_eq!(
            queue.ready(1, Duration::from_millis(201)).unwrap().quantity,
            1
        );
        assert_eq!(queue.len(), 1);
        assert!(queue.pop().is_some());
        queue.delivered(Duration::from_millis(201));
        queue.push(
            event("companion:room:b", "鲜花", 1),
            1,
            Duration::from_millis(201),
        );
        assert!(queue.ready(1, Duration::from_millis(2200)).is_none());
        assert!(queue.ready(1, Duration::from_millis(2201)).is_some());
        assert!(queue.pop().is_some());
        assert!(queue.ready(1, at(3)).is_none());
    }
    #[test]
    fn pending_priority_survives_dwell_cooldown_but_not_expiry_or_epoch_change() {
        let mut queue = GiftQueue::default();
        queue.push(event("companion:room:a", "花", 1), 7, Duration::ZERO);
        assert!(queue.ready(7, Duration::ZERO).is_none());
        assert!(queue.has_pending(7, Duration::ZERO));
        queue.pop();
        queue.delivered(at(1));
        queue.push(event("companion:room:b", "花", 1), 7, at(1));
        assert!(queue.ready(7, at(2)).is_none());
        assert!(queue.has_pending(7, at(2)));
        assert!(!queue.has_pending(8, at(2)));
        queue.push(event("companion:room:b", "花", 1), 8, at(2));
        assert!(!queue.has_pending(8, at(47)));
    }
    #[test]
    fn rapid_combo_merges_before_first_admission_without_renewing_the_dwell() {
        let mut queue = GiftQueue::default();
        queue.push(event("companion:room:a", "小心心", 1), 1, Duration::ZERO);
        queue.push(
            event("companion:room:a", "小心心", 2),
            1,
            Duration::from_millis(150),
        );
        assert!(queue.ready(1, Duration::from_millis(199)).is_none());
        assert_eq!(
            queue.ready(1, Duration::from_millis(200)).unwrap().quantity,
            3
        );
        // Rejected admission is only inspected again, never popped or re-added.
        assert_eq!(
            queue.ready(1, Duration::from_millis(400)).unwrap().quantity,
            3
        );
        assert_eq!(queue.len(), 1);
        assert_eq!(queue.pop().unwrap().quantity, 3);
        queue.delivered(Duration::from_millis(400));
        assert!(queue.ready(1, Duration::from_secs(3)).is_none());
    }
    #[test]
    fn cumulative_delta_gifts_merge_without_extending_initial_dwell() {
        let mut queue = GiftQueue::default();
        queue.push(event("companion:r:a", "心心", 2), 1, at(0));
        queue.push(event("companion:r:a", "心心", 3), 1, at(1));
        assert_eq!(queue.len(), 1);
        assert_eq!(queue.ready(1, at(2)).unwrap().quantity, 5);
        queue.push(event("companion:r:a", "心心", u32::MAX), 1, at(2));
        assert_eq!(queue.ready(1, at(2)).unwrap().quantity, 320_000);
    }
    #[test]
    fn identity_name_and_gift_must_all_match_to_merge() {
        let mut queue = GiftQueue::default();
        queue.push(event("companion:r:a", "花", 1), 1, at(0));
        queue.push(event("companion:r:b", "花", 1), 1, at(0));
        queue.push(event("companion:r:a", "星", 1), 1, at(0));
        let mut renamed = event("companion:r:a", "花", 1);
        renamed.username = "另一个名字".into();
        queue.push(renamed, 1, at(0));
        queue.push(event("companion_event:r:event", "花", 1), 1, at(0));
        queue.push(event("companion_event:r:event", "花", 1), 1, at(0));
        assert_eq!(queue.len(), 6);
    }
    #[test]
    fn old_epochs_and_expired_batches_are_removed_not_revived() {
        let mut queue = GiftQueue::default();
        queue.push(event("companion:r:a", "花", 1), 1, at(0));
        assert!(queue.ready(2, at(2)).is_none());
        assert_eq!(queue.len(), 0);
        queue.push(event("companion:r:a", "花", 1), 2, at(2));
        assert!(queue.ready(2, at(46)).is_some());
        assert!(queue.ready(2, at(47)).is_none());
    }
    #[test]
    fn floods_do_not_keep_a_batch_alive_forever_or_grow_storage() {
        let mut queue = GiftQueue::default();
        for second in 0..45 {
            queue.push(event("companion:r:a", "花", 1), 1, at(second));
        }
        assert_eq!(queue.ready(1, at(44)).unwrap().quantity, 45);
        assert!(queue.ready(1, at(45)).is_none());
        for index in 0..32 {
            assert!(queue.push(event(&format!("companion:r:{index}"), "花", 1), 1, at(45)));
        }
        assert!(!queue.push(event("companion:r:overflow", "花", 1), 1, at(45)));
        assert_eq!(queue.len(), 32);
        assert!(queue.push(event("companion:r:0", "花", 1), 1, at(45)));
        assert_eq!(queue.ready(1, at(47)).unwrap().quantity, 2);
    }
    #[test]
    fn clear_removes_pending_and_cooldown_and_non_gifts_are_rejected() {
        let mut queue = GiftQueue::default();
        let mut comment = event("companion:r:a", "花", 1);
        comment.kind = InteractionKind::Comment;
        assert!(!queue.push(comment, 1, at(0)));
        queue.push(event("companion:r:a", "花", 1), 1, at(0));
        queue.delivered(at(1));
        queue.clear();
        assert_eq!(queue.len(), 0);
        queue.push(event("companion:r:a", "花", 1), 2, at(2));
        assert!(queue.ready(2, at(4)).is_some());
    }
}
