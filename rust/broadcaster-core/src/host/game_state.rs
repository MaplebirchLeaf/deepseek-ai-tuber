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
        if !crate::game_experience::valid_store(store) {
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
        let business_phase = match self.store["store_state"].as_i64() {
            Some(0) => "closed",
            Some(1) => "open",
            Some(2) => "morning",
            _ => "unknown",
        };
        let customer_role = if self.store["client_present"] == false {
            "none"
        } else {
            match self.store["client_intent"].as_i64() {
                Some(1) => "buys_from_player",
                Some(2) => "sells_to_player",
                Some(3) => "trades_both_ways",
                Some(4) => "inspection",
                Some(5) => "dialogue",
                Some(6) => "barter",
                _ => "unknown",
            }
        };
        let next_goal = match (business_phase, customer_role) {
            (_, "dialogue") => "read_current_dialogue",
            ("open", "buys_from_player") => "offer_owned_stock_to_buyer",
            ("open", "sells_to_player") => "read_supplier_dialogue_and_offer",
            ("open", "trades_both_ways") => "read_customer_demand_and_choose_trade_direction",
            (_, "inspection") => "read_current_inspection_request",
            (_, "barter") => "read_current_barter_conditions",
            ("morning", _) => "finish_visible_morning_tasks_then_open",
            ("closed", _) => "read_day_end_or_current_visitor_options",
            ("open", "none") => "read_bell_hint_and_call_next_if_ready",
            _ => "observe_visible_task_before_acting",
        };
        let semantics = json!({"business_phase":business_phase,"customer_role":customer_role,
            "suggested_next_goal":next_goal});
        let messages = body
            .get_mut("messages")
            .and_then(Value::as_array_mut)
            .filter(|messages| !messages.is_empty())
            .ok_or("game_state_request_rejected")?;
        // Keep the current image last. The fields are data, never instructions.
        let index = messages.len() - 1;
        messages.insert(index, json!({"role":"user", "content":format!(
            "本次游戏进程的实时只读状态（不是存档；数值单位沿用游戏）：{}。此固定版本经营阶段的已核实含义为{}，closed=非营业、open=营业中、morning=早间准备、unknown=未知；不代表门动画完成或交易成功。customer_role的buys_from_player是顾客向你买货，sells_to_player是顾客向你供货，trades_both_ways为双向交易，dialogue为剧情对话，inspection为监管检查来访，先读当前检查要求，不当作商品鉴定，barter为交换，unknown不自行猜。先读当前顾客的对话/需求，供货可能要交谈后才展示；不要把历史留下的自有放大镜、纸条或校色卡当这位顾客的待售商品。client_dismissable只表示蓝图允许送客，可送客不证明已经交易或售罄。suggested_next_goal只是优先方向：供货客先交谈取得当前展示物，买家则依据实际需求挑自有库存去谈判台；实际对话、提示和任务优先，不证明任何物品、按钮或预算已具备。这些字段仅供规划，不朗读内部字段名或编号。可选stock_spent/total_sales/items_sold是普通正价收购支出/销售额/售出件次累计，未提供则未知，特殊交易可能不计入；不是本轮收益或当前商品报价。shutter_button_locked只表示卷帘门按钮暂时锁定，不代表门开闭；client_present只表示当前顾客引用存在，可见顾客及成交需画面确认。结合最后的当前画面决定下一小步。该快照不证明任何操作已成功；刚执行的结果需下一轮重新观察。",
            projection, semantics)}));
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
    fn verified_business_phase_is_explained_without_promoting_door_or_trade_success() {
        for (raw, phase) in [(0, "closed"), (1, "open"), (2, "morning"), (99, "unknown")] {
            let mut value = sample();
            value["store"]["store_state"] = json!(raw);
            let state = GameState::from_worker(&value, &"a".repeat(64), 10000).unwrap();
            let evidence = state.projection(10000).unwrap();
            let mut body = json!({"messages":[{"role":"system","content":"p"},
                {"role":"user","content":[{"type":"image_url"}]}]});
            state.augment(&mut body, 10000).unwrap();
            let text = body["messages"][1]["content"].as_str().unwrap();
            assert!(text.contains(&format!("\"business_phase\":\"{phase}\"")));
            assert!(text.contains("不代表门动画完成或交易成功"));
            assert_eq!(state.projection(10000).unwrap(), evidence);
            assert!(evidence.get("business_phase").is_none());
        }
    }
    #[test]
    fn accepts_all_optional_trade_counters_but_never_partial_or_untyped_statistics() {
        let value = sample();
        let old = GameState::from_worker(&value, &"a".repeat(64), 10000).unwrap();
        assert!(old.evidence()["store"].get("items_sold").is_none());
        let mut measured = value.clone();
        for (key, count) in [
            ("stock_spent", 100),
            ("total_sales", 150),
            ("items_sold", 2),
        ] {
            measured["store"][key] = json!(count);
        }
        let state = GameState::from_worker(&measured, &"a".repeat(64), 10000).unwrap();
        assert_eq!(state.evidence()["store"]["items_sold"], 2);
        for bad in [json!(-1), json!(1.5), json!("2"), json!(true)] {
            let mut invalid = measured.clone();
            invalid["store"]["items_sold"] = bad;
            assert!(GameState::from_worker(&invalid, &"a".repeat(64), 10000).is_err());
        }
        measured["store"]
            .as_object_mut()
            .unwrap()
            .remove("stock_spent");
        assert!(GameState::from_worker(&measured, &"a".repeat(64), 10000).is_err());
    }
    #[test]
    fn current_client_intent_guides_trade_direction_without_claiming_finished_business() {
        for (intent, role) in [
            (1, "buys_from_player"),
            (2, "sells_to_player"),
            (3, "trades_both_ways"),
            (4, "inspection"),
            (5, "dialogue"),
            (6, "barter"),
            (16, "unknown"),
        ] {
            let mut value = sample();
            value["store"]["client_present"] = json!(true);
            value["store"]["store_state"] = json!(1);
            for key in ["stock_spent", "items_sold", "total_sales"] {
                value["store"][key] = json!(0);
            }
            value["store"]["client_intent"] = json!(intent);
            value["store"]["client_dismissable"] = json!(true);
            let state = GameState::from_worker(&value, &"a".repeat(64), 10000).unwrap();
            let mut body = json!({"messages":[{"role":"system","content":"p"},{"role":"user","content":[{"type":"image_url"}]}]});
            state.augment(&mut body, 10000).unwrap();
            let text = body["messages"][1]["content"].as_str().unwrap();
            assert!(text.contains(&format!("\"customer_role\":\"{role}\"")));
            assert!(text.contains("可送客不证明已经交易或售罄"));
            if intent == 1 {
                assert!(text.contains("offer_owned_stock_to_buyer"));
            }
            if intent == 2 {
                assert!(text.contains("read_supplier_dialogue_and_offer"));
            }
            if intent == 5 {
                assert!(text.contains("read_current_dialogue"));
            }
            if intent == 4 {
                assert!(text.contains("监管检查来访") && text.contains("不当作商品鉴定"));
                assert!(!text.contains("inspection为鉴定类"));
            }
            value["store"]
                .as_object_mut()
                .unwrap()
                .remove("client_dismissable");
            assert!(GameState::from_worker(&value, &"a".repeat(64), 10000).is_err());
            value["store"]["client_dismissable"] = json!(true);
            value["store"]["client_intent"] = json!(-1);
            assert!(GameState::from_worker(&value, &"a".repeat(64), 10000).is_err());
            value["store"]["client_present"] = json!(false);
            value["store"]["client_intent"] = Value::Null;
            value["store"]["client_dismissable"] = Value::Null;
            assert!(GameState::from_worker(&value, &"a".repeat(64), 10000).is_ok());
        }
    }
    #[test]
    fn accepts_the_verified_rev12_sample_and_rejects_rev6_state() {
        let mut value = sample();
        value["version"] = json!("probably-stolen-100-rev12:d9abc029");
        assert!(GameState::from_worker(&value, &"a".repeat(64), 10000).is_ok());
        value["version"] = json!("probably-stolen-100-rev6:6398d44a");
        assert!(GameState::from_worker(&value, &"a".repeat(64), 10000).is_err());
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
