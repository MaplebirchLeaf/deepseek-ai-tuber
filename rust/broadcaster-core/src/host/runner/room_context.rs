//! Short-lived shared public room context, never a viewer identity or private memory.
use crate::runtime::Character;
use std::{collections::VecDeque, time::Duration};

pub(super) type PublicTurn = (Character, String, String);
struct Entry {
    at: Duration,
    turn: PublicTurn,
}
#[derive(Default)]
pub(super) struct RoomContext {
    room: Option<String>,
    epoch: u64,
    entries: VecDeque<Entry>,
}
impl RoomContext {
    pub(super) fn observe(&mut self, room: &str, epoch: u64) {
        if room.len() != 64
            || !room
                .bytes()
                .all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(&c))
        {
            self.clear();
            return;
        }
        if self.room.as_deref() != Some(room) || self.epoch != epoch {
            self.clear();
        }
        self.room = Some(room.into());
        self.epoch = epoch;
    }
    pub(super) fn clear(&mut self) {
        self.room = None;
        self.entries.clear();
    }
    pub(super) fn room(&self, epoch: u64) -> Option<&str> {
        (self.epoch == epoch)
            .then_some(self.room.as_deref())
            .flatten()
    }
    fn prune(&mut self, now: Duration) {
        self.entries
            .retain(|e| now >= e.at && now - e.at < Duration::from_secs(600));
    }
    pub(super) fn push(&mut self, room: &str, epoch: u64, turn: PublicTurn, now: Duration) {
        self.prune(now);
        if self.room(epoch) != Some(room) || encoded_chars(&turn) > 6000 {
            return;
        }
        self.entries.push_back(Entry { at: now, turn });
        while self.entries.len() > 6
            || self
                .entries
                .iter()
                .map(|e| encoded_chars(&e.turn))
                .sum::<usize>()
                > 6000
        {
            // A run of game narration must not erase the other speaker's last
            // contribution. Keep the original order and TTL; hard size bounds
            // still win when even one contribution from each cannot fit.
            let main = self
                .entries
                .iter()
                .filter(|entry| entry.turn.0 == Character::Main)
                .count();
            let pet = self.entries.len() - main;
            let oldest_repeated = self.entries.iter().position(|entry| {
                if entry.turn.0 == Character::Main {
                    main > 1
                } else {
                    pet > 1
                }
            });
            self.entries.remove(oldest_repeated.unwrap_or(0));
        }
    }
    pub(super) fn snapshot(&mut self, room: &str, epoch: u64, now: Duration) -> Vec<PublicTurn> {
        self.prune(now);
        if self.room(epoch) != Some(room) {
            return Vec::new();
        }
        self.entries.iter().map(|e| e.turn.clone()).collect()
    }
}
fn encoded_chars(turn: &PublicTurn) -> usize {
    serde_json::json!({"speaker":if turn.0==Character::Main{"main"}else{"pet"},"question":turn.1,"answer":turn.2}).to_string().chars().count()
}
/// Only used at the owned durable ingress. A caller's HTTP session is never passed here.
pub(super) fn event_room(session: &str) -> Option<String> {
    let (prefix, rest) = session.split_once(':')?;
    if !matches!(prefix, "companion" | "companion_event") {
        return None;
    }
    let (room, tail) = rest.split_once(':')?;
    (room.len() == 64
        && !tail.is_empty()
        && room
            .bytes()
            .all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(&c)))
    .then(|| room.into())
}

#[cfg(test)]
mod tests {
    use super::*;
    fn turn(n: usize) -> PublicTurn {
        (
            if n.is_multiple_of(2) {
                Character::Main
            } else {
                Character::Pet
            },
            format!("问{n}"),
            format!("答{n}"),
        )
    }
    #[test]
    fn room_epoch_ttl_and_explicit_clear_prevent_cross_boundary_context() {
        let a = "a".repeat(64);
        let b = "b".repeat(64);
        let mut ctx = RoomContext::default();
        ctx.observe(&a, 1);
        ctx.push(&a, 1, turn(0), Duration::ZERO);
        assert_eq!(ctx.snapshot(&a, 1, Duration::from_secs(599)).len(), 1);
        assert!(ctx.snapshot(&a, 2, Duration::from_secs(599)).is_empty());
        assert!(ctx.snapshot(&b, 1, Duration::from_secs(599)).is_empty());
        ctx.observe(&a, 1); // A fresh heartbeat does not renew the dialogue's TTL.
        assert!(ctx.snapshot(&a, 1, Duration::from_secs(600)).is_empty());
        ctx.push(&a, 1, turn(1), Duration::from_secs(601));
        ctx.observe(&b, 1);
        assert!(ctx.snapshot(&b, 1, Duration::from_secs(602)).is_empty());
        ctx.push(&b, 1, turn(2), Duration::from_secs(602));
        ctx.clear();
        assert!(ctx.snapshot(&b, 1, Duration::from_secs(603)).is_empty());
    }
    #[test]
    fn six_shared_speaker_labeled_pairs_have_a_serialized_character_bound() {
        let a = "a".repeat(64);
        let mut ctx = RoomContext::default();
        ctx.observe(&a, 1);
        for n in 0..10 {
            ctx.push(&a, 1, turn(n), Duration::ZERO);
        }
        let turns = ctx.snapshot(&a, 1, Duration::ZERO);
        assert_eq!(turns.len(), 6);
        assert!(turns[0].0 == Character::Main && turns[1].0 == Character::Pet);
        ctx.push(
            &a,
            1,
            (Character::Pet, "字".repeat(4000), "答".repeat(4000)),
            Duration::ZERO,
        );
        assert_eq!(ctx.snapshot(&a, 1, Duration::ZERO).len(), 6);
        for _ in 0..6 {
            ctx.push(
                &a,
                1,
                (Character::Main, "问".repeat(1000), "答".repeat(1000)),
                Duration::ZERO,
            );
        }
        let turns = ctx.snapshot(&a, 1, Duration::ZERO);
        assert!(turns.iter().map(encoded_chars).sum::<usize>() <= 6000);
    }
    #[test]
    fn repeated_game_narration_does_not_erase_the_partners_latest_real_reply() {
        let room = "a".repeat(64);
        let mut ctx = RoomContext::default();
        ctx.observe(&room, 1);
        ctx.push(&room, 1, turn(1), Duration::ZERO);
        for n in 1..=12 {
            ctx.push(&room, 1, turn(n * 2), Duration::from_secs(n as u64));
        }
        let turns = ctx.snapshot(&room, 1, Duration::from_secs(13));
        assert_eq!(turns.len(), 6);
        assert_eq!(turns[0], turn(1));
        assert_eq!(
            turns[1..],
            [turn(16), turn(18), turn(20), turn(22), turn(24)]
        );
        // Keeping one contribution does not renew its TTL or create a memory.
        assert!(
            ctx.snapshot(&room, 1, Duration::from_secs(600))
                .iter()
                .all(|turn| turn.0 == Character::Main)
        );
    }
    #[test]
    fn partner_retention_is_symmetric_and_never_overrides_the_character_budget() {
        let room = "b".repeat(64);
        let mut ctx = RoomContext::default();
        ctx.observe(&room, 1);
        ctx.push(&room, 1, turn(0), Duration::ZERO);
        for n in 0..12 {
            ctx.push(&room, 1, turn(n * 2 + 1), Duration::ZERO);
        }
        let turns = ctx.snapshot(&room, 1, Duration::ZERO);
        assert_eq!(turns[0], turn(0));
        assert_eq!(turns.len(), 6);
        // If the two latest contributions cannot both fit, bounds win over retention.
        for actor in [Character::Main, Character::Pet] {
            ctx.push(
                &room,
                1,
                (actor, "问".repeat(1600), "答".repeat(1600)),
                Duration::ZERO,
            );
        }
        let turns = ctx.snapshot(&room, 1, Duration::ZERO);
        assert_eq!(turns.len(), 1);
        assert_eq!(turns[0].0, Character::Pet);
        assert!(turns.iter().map(encoded_chars).sum::<usize>() <= 6000);
    }
}
