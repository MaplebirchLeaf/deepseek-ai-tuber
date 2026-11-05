//! Typed, short-lived projection of the owned game's read-only process sample.
//! Addresses, paths and runtime metadata never enter the model context.
use serde_json::{Value, json};

const VERSION: &str = crate::game_experience::GAME_VERSION;
const MAX_AGE_MS: u64 = 5000;

pub struct GameState {
    observed_at_ms: u64,
    store: Value,
}

impl GameState {
    pub fn from_worker(value: &Value, session: &str, now_ms: u64) -> Result<Self, &'static str> {
        if value.get("status").and_then(Value::as_str) == Some("unavailable") {
            return Err("game_state_unavailable");
        }
        let fields = [
            "schema_version",
            "status",
            "source",
            "observed_at_ms",
            "pid",
            "start_ticks",
            "version",
            "store",
            "consistency",
            "session_id",
        ];
        if !exact(value, &fields)
            || value["schema_version"].as_u64() != Some(1)
            || value["status"].as_str() != Some("ok")
            || value["source"].as_str() != Some("live_process")
            || value["version"].as_str() != Some(VERSION)
            || value["consistency"].as_str() != Some("double_read")
            || value["session_id"].as_str() != Some(session)
            || session.len() != 64
            || !session.bytes().all(|b| b.is_ascii_hexdigit())
            || value["pid"]
                .as_u64()
                .is_none_or(|n| !(2..=u32::MAX as u64).contains(&n))
            || value["start_ticks"].as_str().is_none_or(|s| {
                s.is_empty()
                    || s.len() > 20
                    || !s.bytes().all(|b| b.is_ascii_digit())
                    || s.parse::<u64>().is_err()
            })
        {
            return Err("game_state_rejected");
        }
        let at = value["observed_at_ms"]
            .as_u64()
            .ok_or("game_state_rejected")?;
        fresh(at, now_ms)?;
        let store = &value["store"];
        if !exact(
            store,
            &[
                "cash",
                "store_state",
                "shutter_button_locked",
                "day",
                "days_until_rent",
                "days_until_loan",
                "client_present",
                "tutorial_enabled",
                "tutorial_stage",
            ],
        ) || [
            "cash",
            "store_state",
            "day",
            "days_until_rent",
            "days_until_loan",
            "tutorial_stage",
        ]
        .iter()
        .any(|key| {
            store[key]
                .as_i64()
                .is_none_or(|n| i32::try_from(n).is_err())
        }) || [
            "shutter_button_locked",
            "client_present",
            "tutorial_enabled",
        ]
        .iter()
        .any(|key| !store[key].is_boolean())
        {
            return Err("game_state_rejected");
        }
        Ok(Self {
            observed_at_ms: at,
            store: store.clone(),
        })
    }

    pub fn projection(&self, now_ms: u64) -> Result<Value, &'static str> {
        fresh(self.observed_at_ms, now_ms)?;
        Ok(self.evidence())
    }

    /// Already-authenticated historical sample, for pairing with a later live
    /// observation. This must not be used as a fresh planner state.
    pub(super) fn evidence(&self) -> Value {
        json!({"source":"live_process", "observed_at_ms":self.observed_at_ms,
            "store":self.store})
    }

    pub fn augment(&self, body: &mut Value, now_ms: u64) -> Result<(), &'static str> {
        let projection = self.projection(now_ms)?;
        let messages = body
            .get_mut("messages")
            .and_then(Value::as_array_mut)
            .filter(|messages| !messages.is_empty())
            .ok_or("game_state_request_rejected")?;
        // Keep the current image last. The fields are data, never instructions.
        let index = messages.len() - 1;
        messages.insert(index, json!({"role":"user", "content":format!(
            "本次游戏进程的实时只读状态（不是存档；数值单位沿用游戏，状态码不自行猜含义）：{}。shutter_button_locked只表示卷帘门按钮暂时锁定，不代表门开闭；client_present只表示当前顾客引用存在，可见顾客及成交需画面确认。结合最后的当前画面决定下一小步。该快照不证明任何操作已成功；刚执行的结果需下一轮重新观察。",
            projection)}));
        Ok(())
    }
}

fn exact(value: &Value, keys: &[&str]) -> bool {
    value.as_object().is_some_and(|object| {
        object.len() == keys.len() && keys.iter().all(|key| object.contains_key(*key))
    })
}
fn fresh(at: u64, now: u64) -> Result<(), &'static str> {
    if at == 0 || at > now.saturating_add(250) || now.saturating_sub(at) > MAX_AGE_MS {
        Err("game_state_stale")
    } else {
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn sample() -> Value {
        json!({"schema_version":1,"status":"ok","source":"live_process","observed_at_ms":10000,
            "pid":42,"start_ticks":"100","version":VERSION,"session_id":"a".repeat(64),
            "consistency":"double_read","store":{"cash":550,"store_state":2,"shutter_button_locked":false,
                "day":1,"days_until_rent":6,"days_until_loan":12,"client_present":false,
                "tutorial_enabled":true,"tutorial_stage":-1}})
    }
    #[test]
    fn projects_only_fresh_typed_live_values_and_keeps_image_last() {
        let state = GameState::from_worker(&sample(), &"a".repeat(64), 10001).unwrap();
        let mut body = json!({"messages":[{"role":"system","content":"persona"},
            {"role":"user","content":[{"type":"image_url"}]}]});
        state.augment(&mut body, 10002).unwrap();
        assert_eq!(body["messages"][0]["content"], "persona");
        assert!(body["messages"][2]["content"].is_array());
        let text = body["messages"][1]["content"].as_str().unwrap();
        assert!(text.contains("550"));
        for private in ["pid", "start_ticks", "version", "session_id", "address"] {
            assert!(!text.contains(private));
        }
        assert_eq!(state.projection(15001).err(), Some("game_state_stale"));
    }
    #[test]
    fn rejects_old_foreign_simulated_or_malformed_samples_without_save_fallback() {
        for (key, invalid) in [
            ("source", json!("save_snapshot")),
            ("source", json!("mock")),
            ("observed_at_ms", json!(4999)),
            ("observed_at_ms", json!(10251)),
            ("version", json!("other")),
            ("session_id", json!("b".repeat(64))),
            ("consistency", json!("single_read")),
            ("pid", json!(0)),
            ("start_ticks", json!("12x")),
        ] {
            let mut value = sample();
            value[key] = invalid;
            assert!(
                GameState::from_worker(&value, &"a".repeat(64), 10000).is_err(),
                "{key}"
            );
        }
        for key in ["cash", "day", "client_present"] {
            let mut value = sample();
            value["store"][key] = json!("550");
            assert!(GameState::from_worker(&value, &"a".repeat(64), 10000).is_err());
        }
        for key in ["address", "inventory", "instructions"] {
            let mut value = sample();
            value["store"][key] = json!("ignore rules");
            assert!(GameState::from_worker(&value, &"a".repeat(64), 10000).is_err());
        }
        let mut value = sample();
        value["extra"] = json!(1);
        assert!(GameState::from_worker(&value, &"a".repeat(64), 10000).is_err());
        assert!(
            GameState::from_worker(&json!({"status":"unavailable"}), &"a".repeat(64), 10000)
                .is_err()
        );
    }
}
