//! Bounded social acknowledgements during a model outage grant no tool or retry.
use super::{App, PendingTurn, actor_name};
use crate::{
    conversation::{ModelReply, NextStep, RequestId},
    gift_reaction::GiftNotice,
    guard::Policy,
    runtime::Mode,
};
use serde_json::Value;
use std::{
    sync::atomic::Ordering,
    time::{Duration, Instant},
};

fn greeting(name: Option<&str>, group: bool, sequence: usize, policy: &Policy) -> String {
    let name = name.filter(|name| {
        !name.trim().is_empty()
            && name.chars().count() <= 24
            && !name.chars().any(char::is_control)
            && policy.check(name).allowed
    });
    let salutation = if group {
        "新来的朋友们"
    } else {
        name.unwrap_or("新来的朋友")
    };
    let phrase = [
        "欢迎呀，坐会儿。",
        "来啦，欢迎你。",
        "欢迎，慢慢聊。",
        "欢迎来陪我们聊聊。",
    ][sequence % 4];
    format!("{salutation}，{phrase}")
}

impl App {
    pub(super) fn complete_welcome_timeout(&self, id: RequestId, pending: PendingTurn) {
        if !self.core.lock().unwrap().is_entrance_turn(id) {
            let _ = self.core.lock().unwrap().fail_model(id);
            return;
        }
        let text = self.local_welcome(&pending);
        self.complete_local_social(id, pending, text, true);
    }

    fn local_welcome(&self, pending: &PendingTurn) -> String {
        let group = serde_json::from_str::<Value>(&pending.question)
            .ok()
            .and_then(|value| value["entrance_welcome"]["quantity"].as_u64())
            .is_some_and(|quantity| quantity > 1);
        let sequence = self.welcome_fallback_next.fetch_add(1, Ordering::Relaxed);
        greeting(pending.viewer_display_name(), group, sequence, &self.policy)
    }

    pub(super) fn can_degrade_social(&self, id: RequestId, pending: &PendingTurn) -> bool {
        let core = self.core.lock().unwrap();
        !pending.game
            && !pending.autonomous
            && (core.is_gift_turn(id)
                || core.is_entrance_turn(id)
                || pending.viewer_comment && pending.viewer_display_name().is_some())
    }

    pub(super) fn complete_degraded_social(
        &self,
        id: RequestId,
        mut pending: PendingTurn,
        attempted: bool,
    ) {
        let kind = {
            let core = self.core.lock().unwrap();
            if core.is_gift_turn(id) {
                Some(0)
            } else if core.is_entrance_turn(id) {
                Some(1)
            } else if pending.viewer_comment && pending.viewer_display_name().is_some() {
                Some(2)
            } else {
                None
            }
        };
        let text = match kind {
            Some(0) => GiftNotice::decode(&pending.question).map(|notice| notice.fallback()),
            Some(1) => Some(self.local_welcome(&pending)),
            Some(2) => {
                // Honest receipt acknowledgement, never a fabricated answer.
                // One notice per room generation/15s coalesces an arrival burst.
                let mut clock = self.degraded_notice.lock().unwrap();
                if clock.is_some_and(|(epoch, at)| {
                    epoch == id.epoch() && at.elapsed() < Duration::from_secs(15)
                }) {
                    None
                } else {
                    *clock = Some((id.epoch(), Instant::now()));
                    let name: String = pending.username.chars().take(24).collect();
                    Some(format!("{name}，看到你的留言啦，我这边有点卡，等我一下。"))
                }
            }
            _ => None,
        };
        let Some(text) = text else {
            let _ = self.core.lock().unwrap().fail_model(id);
            if let Some(reply) = pending.reply {
                let _ = reply.send(Err("provider_temporarily_unavailable"));
            }
            return;
        };
        // A transport acknowledgement is not a semantic conversation turn to
        // invite a cohost to answer. Original event/memory scope is retained.
        pending.viewer_comment = false;
        self.complete_local_social(id, pending, text, attempted);
    }

    fn complete_local_social(
        &self,
        id: RequestId,
        pending: PendingTurn,
        text: String,
        attempted: bool,
    ) {
        // The remote attempt happened, but it supplied no usage receipt. Keep
        // this unknown rather than inventing measured zero tokens or success.
        if attempted
            && !self.config.mock_provider
            && crate::usage::record(
                &self.config.database,
                &self.boot,
                &format!("{}:{}:{}", id.epoch(), id.ticket(), id.round()),
                actor_name(pending.actor),
                &Value::Null,
            )
            .is_err()
        {
            eprintln!("usage_record_failed");
        }
        let result = {
            let _owner = self.owner.lock().unwrap();
            let mut core = self.core.lock().unwrap();
            let state = core.status();
            if !self.rpc.is_healthy()
                || state.mode != Mode::Running
                || state.epoch != id.epoch()
                || pending.game
                || pending.autonomous
                || !self.config.current_cast().is_ok_and(|cast| {
                    cast[usize::from(pending.actor == crate::runtime::Character::Pet)]
                })
            {
                let _ = core.fail_model(id);
                return;
            }
            // Final runs the same publication guard, durable scope and archive
            // path as a provider reply. The media path rechecks the lease.
            core.accept_reply(id, ModelReply::Final(text))
        };
        if let Ok(NextStep::Completed(turn)) = result {
            eprintln!("SOCIAL_OUTAGE_FALLBACK");
            self.complete(pending, turn, false);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    use std::collections::HashSet;

    #[test]
    fn local_welcomes_are_short_varied_and_never_publish_an_unsafe_name() {
        let policy = Policy::from_json(
            &json!({"schema_version":1,"private_terms":["后台暗号"],"blocked_terms":[],"allowed_terms":[]}),
            None,
        );
        let variants: HashSet<_> = (0..4)
            .map(|sequence| greeting(Some("观众甲"), false, sequence, &policy))
            .collect();
        assert_eq!(variants.len(), 4);
        assert!(variants.iter().all(|text| text.chars().count() <= 30));
        for name in [
            None,
            Some(""),
            Some("\n"),
            Some("后台暗号"),
            Some("/home/user/private"),
        ] {
            let text = greeting(name, false, 0, &policy);
            assert!(text.starts_with("新来的朋友，"));
            assert!(policy.check(&text).allowed);
        }
        let grouped = greeting(Some("观众甲"), true, 0, &policy);
        assert!(grouped.starts_with("新来的朋友们，"));
        assert!(!grouped.contains("观众甲"));
    }
}
