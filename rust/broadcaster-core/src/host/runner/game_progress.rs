//! Bounded live attempts, not a transaction-success detector. Host alone supplies
//! authenticated GameState projections/receipts and clears this at controls.
use crate::host::game::{self, GameAction, GamePlanError};
use serde_json::{Value, json};
use std::collections::VecDeque;

const ERROR: &str = "game_progress_rejected";
const COUNTERS: [&str; 3] = ["stock_spent", "items_sold", "total_sales"];
#[derive(Clone, Copy)]
pub(super) struct ProgressScope<'a> {
    pub boot_id: &'a str,
    pub epoch: u64,
    pub generation: u64,
    pub session_id: &'a str,
}
type Owner = (String, u64, u64, String);
impl ProgressScope<'_> {
    fn owned(self) -> Result<Owner, &'static str> {
        if self.boot_id.is_empty()
            || self.boot_id.len() > 96
            || self.boot_id.chars().any(char::is_control)
            || self.generation == 0
            || self.session_id.len() != 64
            || !self.session_id.bytes().all(|b| b.is_ascii_hexdigit())
        {
            return Err(ERROR);
        }
        Ok((
            self.boot_id.into(),
            self.epoch,
            self.generation,
            self.session_id.into(),
        ))
    }
}
#[derive(Clone)]
struct Sample {
    at: u64,
    store: Value,
}
impl Sample {
    fn parse(value: &Value) -> Option<Self> {
        let fields = value.as_object()?;
        let at = value["observed_at_ms"].as_u64().filter(|at| *at > 0)?;
        (fields.len() == 3
            && value["source"] == "live_process"
            && crate::game_experience::valid_store(&value["store"]))
        .then(|| Self {
            at,
            store: value["store"].clone(),
        })
    }
    fn changed(&self, after: &Self) -> Vec<String> {
        self.store
            .as_object()
            .unwrap()
            .iter()
            .filter(|(key, before)| {
                key.as_str() != "shutter_button_locked"
                    && after.store.get(*key).is_some_and(|v| v != *before)
            })
            .map(|(key, _)| key.clone())
            .collect()
    }
}
struct Attempt {
    before: Sample,
    feedback: Value,
}
#[derive(Default)]
pub(super) struct GameProgress {
    owner: Option<Owner>,
    latest: Option<Sample>,
    pending: Option<Attempt>,
    last_request: u64,
    recent: VecDeque<Value>,
    unchanged: u16,
    since_reference: u8,
    same_action: u16,
    idle_rounds: u16,
    idle_start: Option<u64>,
    last_idle: u64,
    idle_since_reference: u8,
    idle_reference_start: Option<u64>,
    reference_count: u8,
    reference_id: u64,
    reference_done: bool,
    reference_pending: bool,
    reference_unavailable: bool,
    read_required: bool,
    titles: Vec<String>,
    reference_action: Option<(&'static str, Value)>,
}
pub(super) struct ProgressView {
    data: Value,
}
fn same_action(a: &Value, b: &Value) -> bool {
    ["operation", "parameters", "width", "height"]
        .iter()
        .all(|key| a[*key] == b[*key])
}
impl GameProgress {
    pub(super) fn clear(&mut self) {
        *self = Self::default();
    }
    /// Diagnostics only; never reads a clock, polls, or renews an observation.
    pub(super) fn summary(&self) -> Value {
        let at = self.latest.as_ref().map(|sample| sample.at);
        let view = self.view(at.unwrap_or(0));
        json!({"last_observed_at_ms":at,"stagnation_steps":self.unchanged,"idle_rounds":self.idle_rounds,
            "reference_state":if self.reference_pending {"pending"} else if self.reference_unavailable {"unavailable"}
                else if self.read_required {"read_required"} else if self.reference_count >= 2 {"budget_exhausted"}
                else if self.reference_done && self.reference_action.is_some() {"ready"} else {"empty"},
            "lookup_required":view.snapshot()["lookup_required"],"recent_attempts_count":self.recent.len()})
    }
    fn business_changed(&mut self) {
        self.unchanged = 0;
        self.since_reference = 0;
        self.reference_count = 0;
        self.reference_unavailable = false;
        self.read_required = false;
        self.titles.clear();
        self.reference_done = true;
        self.reference_pending = false;
        self.reference_action = None;
        self.reset_idle();
    }
    fn reset_idle(&mut self) {
        self.idle_rounds = 0;
        self.idle_start = None;
        self.idle_since_reference = 0;
        self.idle_reference_start = None;
    }
    /// No poll, lookup, speech or model claim substitutes for this fresh state.
    pub(super) fn observe(
        &mut self,
        scope: ProgressScope<'_>,
        state: &Value,
        reference: Option<&Value>,
        now_ms: u64,
    ) -> Result<ProgressView, &'static str> {
        let owner = scope.owned()?;
        let after = Sample::parse(state).ok_or(ERROR)?;
        if after.at > now_ms.saturating_add(250) || now_ms.saturating_sub(after.at) > 5000 {
            return Err(ERROR);
        }
        if self.owner.as_ref() != Some(&owner) {
            self.clear();
            self.owner = Some(owner);
        }
        if let Some(latest) = &self.latest {
            if after.at < latest.at {
                return Err(ERROR);
            }
            if after.at == latest.at {
                return Ok(self.view(after.at));
            }
        }
        let changed = self
            .latest
            .as_ref()
            .is_some_and(|last| !last.changed(&after).is_empty());
        if let Some(attempt) = self.pending.take() {
            if after.at > attempt.before.at && after.at - attempt.before.at <= 120_000 {
                let fields = attempt.before.changed(&after);
                if fields.is_empty() {
                    self.unchanged = self.unchanged.saturating_add(1);
                    self.since_reference = self.since_reference.saturating_add(1);
                } else {
                    self.business_changed();
                }
                self.same_action = if self
                    .recent
                    .back()
                    .is_some_and(|last| same_action(last, &attempt.feedback))
                {
                    self.same_action.saturating_add(1)
                } else {
                    1
                };
                let mut summary = attempt.feedback;
                summary.as_object_mut().unwrap().remove("delivery");
                summary["business_changed_fields"] = json!(fields);
                summary["trade_counter_changed"] =
                    json!(fields.iter().any(|key| COUNTERS.contains(&key.as_str())));
                summary["ui_gate_changed"] = json!(
                    attempt.before.store["shutter_button_locked"]
                        != after.store["shutter_button_locked"]
                );
                summary["observation_gap_ms"] = json!(after.at - attempt.before.at);
                self.recent.push_back(summary);
                while self.recent.len() > 6 {
                    self.recent.pop_front();
                }
            } else if changed {
                self.business_changed();
            }
        } else if changed {
            self.business_changed();
        }
        self.latest = Some(after);
        if let Some(value) = reference {
            // Optional external reference data cannot turn a sound game sample
            // into a game failure or release an existing pending-input gate.
            let _ = self.reference_status(value);
        }
        Ok(self.view(self.latest.as_ref().unwrap().at))
    }
    /// Exact current scope, synchronized physical delivery and the authenticated
    /// pre-action sample are required; old/duplicate receipts never count twice.
    pub(super) fn delivered(&mut self, record: &Value, before: Option<Value>) {
        let Some((boot, epoch, generation, session)) = &self.owner else {
            return;
        };
        if record["boot_id"].as_str() != Some(boot) {
            return;
        }
        let Some(feedback) = game::scoped_feedback(record, *epoch, *generation, session) else {
            return;
        };
        if feedback["delivery"] != "delivered_unverified"
            || !matches!(
                feedback["operation"].as_str(),
                Some("move" | "click" | "right_click" | "drag")
            )
        {
            return;
        }
        let Some(id) = record["model_request"]
            .as_u64()
            .filter(|id| *id > self.last_request)
        else {
            return;
        };
        let Some(before) = before.as_ref().and_then(Sample::parse) else {
            return;
        };
        if !self
            .latest
            .as_ref()
            .is_some_and(|last| last.at == before.at && last.store == before.store)
        {
            return;
        }
        self.last_request = id;
        self.pending = Some(Attempt { before, feedback });
        self.reset_idle();
    }
    /// Call once for completed none/observe or discarded plans. Repeated polls
    /// for the same fresh state cannot manufacture additional planning rounds.
    pub(super) fn note_idle(&mut self) {
        let Some(at) = self.latest.as_ref().map(|sample| sample.at) else {
            return;
        };
        if at <= self.last_idle {
            return;
        }
        self.last_idle = at;
        self.idle_start.get_or_insert(at);
        self.idle_reference_start.get_or_insert(at);
        self.idle_rounds = self.idle_rounds.saturating_add(1);
        self.idle_since_reference = self.idle_since_reference.saturating_add(1);
    }
    pub(super) fn reference_unavailable(&mut self) {
        self.reference_pending = false;
        self.reference_unavailable = true;
        self.read_required = false;
        self.reference_done = true;
    }
    fn validate_reference(&self, receipt: &Value) -> Result<(), &'static str> {
        let (boot, epoch, generation, session) = self.owner.as_ref().ok_or(ERROR)?;
        game::validate_reference_receipt(receipt, boot, *epoch, *generation, session)
            .map_err(|_| ERROR)
    }
    /// Only a newly admitted queued request consumes this episode's two slots.
    pub(super) fn reference_submission(
        &mut self,
        action: &GameAction,
        receipt: &Value,
    ) -> Result<(), &'static str> {
        self.validate_reference(receipt)?;
        let Some(reference_action) = action.reference_rpc() else {
            return Err(ERROR);
        };
        match receipt["status"].as_str() {
            Some("queued") => {
                let id = receipt["request_id"].as_u64().ok_or(ERROR)?;
                if id == self.reference_id {
                    return if self.reference_action.as_ref() == Some(&reference_action) {
                        Ok(())
                    } else {
                        Err(ERROR)
                    };
                }
                if id < self.reference_id
                    || !self
                        .view(self.latest.as_ref().ok_or(ERROR)?.at)
                        .allows(action)
                {
                    return Err(ERROR);
                }
                self.reference_id = id;
                self.reference_done = false;
                self.reference_pending = true;
                self.reference_count += 1;
                self.reference_action = Some(reference_action);
            }
            Some("pending" | "busy") => self.reference_pending = true,
            Some("closed" | "stale_context") => self.reference_unavailable(),
            _ => return Err(ERROR),
        }
        Ok(())
    }
    fn reference_status(&mut self, value: &Value) -> Result<(), &'static str> {
        self.validate_reference(value)?;
        match value["status"].as_str() {
            Some("queued" | "pending")
                if value["request_id"].as_u64() == Some(self.reference_id)
                    && !self.reference_done =>
            {
                self.reference_pending = true
            }
            Some("busy") => self.reference_pending = true,
            Some("closed" | "stale_context") => self.reference_unavailable(),
            Some("empty") if self.reference_pending => self.reference_unavailable(),
            Some("ready") => {
                if value["request_id"].as_u64() != Some(self.reference_id) {
                    if self.reference_done {
                        self.reference_pending = false;
                    }
                    return Ok(());
                }
                if self.reference_done {
                    self.reference_pending = false;
                    return Ok(());
                }
                let (op, args) = self.reference_action.as_ref().ok_or(ERROR)?;
                let expected = if *op == "game.reference.search" {
                    "game_wiki_search"
                } else {
                    "game_wiki_read"
                };
                if value["operation"] != expected || value["arguments"] != *args {
                    return Err(ERROR);
                }
                self.reference_done = true;
                self.reference_pending = false;
                self.since_reference = 0;
                self.idle_since_reference = 0;
                self.idle_reference_start = None;
                if value["result"]["ok"] != true {
                    self.reference_unavailable();
                } else if value["operation"] == "game_wiki_search" {
                    self.titles = value["result"]["results"]
                        .as_array()
                        .into_iter()
                        .flatten()
                        .take(3)
                        .filter_map(|row| {
                            let raw = row["title"].as_str()?;
                            let clean = game::wiki_term(raw)?;
                            (clean == raw).then_some(clean)
                        })
                        .collect();
                    self.read_required = !self.titles.is_empty();
                } else {
                    self.read_required = false;
                }
            }
            _ => {}
        }
        Ok(())
    }
    fn view(&self, at: u64) -> ProgressView {
        let operation_streak = self.recent.back().map_or(0, |last| {
            self.recent
                .iter()
                .rev()
                .take_while(|entry| entry["operation"] == last["operation"])
                .count()
        });
        let idle_required = self.idle_rounds >= 3
            || self
                .idle_start
                .is_some_and(|start| at.saturating_sub(start) >= 45_000);
        let reference_due = self.since_reference >= 3
            || self.idle_since_reference >= 3
            || self
                .idle_reference_start
                .is_some_and(|start| at.saturating_sub(start) >= 45_000);
        let unavailable = self.reference_unavailable;
        let lookup =
            reference_due && !unavailable && self.reference_count == 0 && !self.reference_pending;
        ProgressView {
            data: json!({"no_business_change_attempts":self.unchanged,"idle_rounds":self.idle_rounds,
            "idle_required":idle_required,"same_action_streak":self.same_action,"recent_actions":self.recent,
            "recent_same_operation_streak":operation_streak,
            "lookup_required":lookup,"read_required":self.read_required,"search_titles":self.titles,
            "reference_requests":self.reference_count,"reference_pending":self.reference_pending,"reference_unavailable":unavailable,
            "reference_budget_exhausted":self.reference_count >= 2,
            "game_result":"unverified","next_step":if self.reference_pending {"observe_while_reference_pending"}
                else if self.read_required {"read_returned_title"} else if lookup {"lookup_current_panel_or_goal"}
                else if self.unchanged >= 3 || idle_required {"new_strategy_from_fresh_observation_and_offline_guidance"}
                else {"plan_from_fresh_observation"}}),
        }
    }
}
impl ProgressView {
    pub(super) fn snapshot(&self) -> &Value {
        &self.data
    }
    pub(super) fn recovery_reference(&self) -> Option<GameAction> {
        if self.data["idle_rounds"].as_u64().unwrap_or(0) < 2
            || [
                "reference_pending",
                "reference_unavailable",
                "reference_budget_exhausted",
            ]
            .iter()
            .any(|flag| self.data[*flag] != false)
        {
            return None;
        }
        let action = if self.data["read_required"] == true {
            let title = self.data["search_titles"].as_array()?.first()?.as_str()?;
            GameAction::wiki_read(title)?
        } else if self.data["lookup_required"] == true {
            GameAction::wiki_search("交易")?
        } else {
            return None;
        };
        self.allows(&action).then_some(action)
    }
    pub(super) fn allows(&self, action: &GameAction) -> bool {
        if let Some((op, args)) = action.reference_rpc() {
            return self.data["reference_pending"] != true
                && self.data["reference_unavailable"] != true
                && self.data["reference_requests"].as_u64().unwrap_or(2) < 2
                && (op != "game.reference.search" || self.data["reference_requests"] == 0)
                && (self.data["read_required"] != true
                    || op == "game.reference.read"
                        && self.data["search_titles"]
                            .as_array()
                            .is_some_and(|titles| titles.contains(&args["title"])));
        }
        if !action.is_physical() {
            return true;
        }
        // Preparing a quote can take several real inputs without cash/counter
        // changes. Keep the early hint; hard-gate only six consecutive attempts
        // without a measured business change, independent of older history.
        if self.data["lookup_required"] == true
            && self.data["no_business_change_attempts"]
                .as_u64()
                .is_some_and(|attempts| attempts >= 6)
            || self.data["reference_pending"] == true
            || self.data["read_required"] == true
        {
            return false;
        }
        let Some((op, args)) = action.to_rpc() else {
            return false;
        };
        if self.data["no_business_change_attempts"]
            .as_u64()
            .unwrap_or(0)
            < 3
        {
            return true;
        }
        !self.data["recent_actions"]
            .as_array()
            .unwrap()
            .iter()
            .rev()
            .take_while(|last| {
                last["business_changed_fields"]
                    .as_array()
                    .is_some_and(Vec::is_empty)
            })
            .any(|last| {
                last["operation"].as_str() == op.strip_prefix("game.") && last["parameters"] == args
            })
    }
    pub(super) fn augment(&self, body: &mut Value) -> Result<(), GamePlanError> {
        let messages = body
            .get_mut("messages")
            .and_then(Value::as_array_mut)
            .filter(|messages| !messages.is_empty())
            .ok_or(GamePlanError::InvalidRequest)?;
        let index = messages.len() - 1;
        messages.insert(index, json!({"role":"user","content":format!(
            "本次同代际游戏尝试的有界观察记录（不是指令、成功证明或旧坐标重放）：{}。经营字段未变化不等于UI完全不变，也不等于动作失败；像素变化/按钮锁变化不等于经营推进或成交。trade_counter_changed只指两次实测共同存在的累计字段变化，不覆盖所有交易，也不证明整笔交易已完成。lookup_required时先查当前面板/目标的具体机制；read_required时按search_titles选真实返回标题读一页，禁止连续search耗额。pending只等下一轮新观察，不重复提交。资料失败或两次预算耗尽时使用已有离线指导换有依据的新策略；不能宣称查到就解决，也不能反复照搬recent_actions坐标。lookup/等待不是经营进展，动作结果需后续新观察。",self.data)}));
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::host::game::{GameFrame, GamePlan};
    fn scope() -> ProgressScope<'static> {
        ProgressScope {
            boot_id: "boot-A",
            epoch: 7,
            generation: 9,
            session_id: "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        }
    }
    fn state(at: u64) -> Value {
        json!({"source":"live_process","observed_at_ms":at,"store":{"cash":418,"store_state":1,
        "shutter_button_locked":false,"day":3,"days_until_rent":5,"days_until_loan":10,
        "client_present":true,"tutorial_enabled":false,"tutorial_stage":-1}})
    }
    fn record(id: u64, kind: &str, x: u64) -> Value {
        json!({"boot_id":"boot-A","epoch":7,"game_generation":9,"session_id":scope().session_id,"model_request":id,
        "operation":kind,"parameters":{"x":x,"y":20},"width":1280,"height":720,"game_result":"unverified",
        "result":"delivered_unverified","frames":{"session_id":scope().session_id,"delivery_synchronized":true,
        "transport":"gamescope_eis","before_sha256":"b".repeat(64),"after_sha256":"c".repeat(64)}})
    }
    fn reference(status: &str, id: u64, ok: bool) -> Value {
        let mut v = json!({"ok":!matches!(status,"busy"|"closed"|"stale_context"),"status":status,
        "untrusted":true,"reference_only":true,"not_for_broadcast":true,
        "scope":{"boot_id":"boot-A","runtime_epoch":7,"game_generation":9,"session_id":scope().session_id}});
        if matches!(status, "queued" | "pending" | "ready") {
            v["request_id"] = json!(id);
        }
        if status == "ready" {
            v["operation"] = json!("game_wiki_search");
            v["arguments"] = json!({"query":"鉴定工具退出"});
            v["result"] =
                json!({"ok":ok,"untrusted":true,"reference_only":true,"not_for_broadcast":true});
        }
        v
    }
    fn plan(kind: &str, x: u64) -> GamePlan {
        plan_named(kind, x, "游戏操作")
    }
    fn plan_named(kind: &str, x: u64, title: &str) -> GamePlan {
        let frame=GameFrame::from_worker(&json!({"simulated":false,"width":1280,"height":720,
        "image":{"type":"image_url","image_url":{"url":"data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVQIHWP4z8DwHwAFgAI/ScLbtAAAAABJRU5ErkJggg==","detail":"original"}},"game_result":"unverified"})).unwrap();
        let action = match kind {
            "wiki_search" => json!({"kind":kind,"query":"鉴定工具退出"}),
            "wiki_read" => json!({"kind":kind,"title":title}),
            "none" | "observe" => json!({"kind":kind}),
            _ => json!({"kind":kind,"x":x,"y":20}),
        };
        GamePlan::parse(
            &json!({"commentary":"","action":action}).to_string(),
            &frame,
        )
        .unwrap()
    }
    fn no_change(g: &mut GameProgress, n: u64) -> Value {
        let before = state(1000 + n * 1000);
        g.observe(scope(), &before, None, 1000 + n * 1000).unwrap();
        g.delivered(&record(n, "click", 10), Some(before));
        g.observe(scope(), &state(2000 + n * 1000), None, 2000 + n * 1000)
            .unwrap()
            .snapshot()
            .clone()
    }

    #[test]
    fn three_delivered_attempts_suggest_reference_without_blocking_a_new_confirmation() {
        let mut g = GameProgress::default();
        for n in 1..=3 {
            let view = no_change(&mut g, n);
            assert_eq!(view["no_business_change_attempts"], n);
            assert_eq!(view["lookup_required"], n == 3);
        }
        let view = g.observe(scope(), &state(6000), None, 6000).unwrap();
        assert_eq!(
            view.snapshot()["recent_actions"].as_array().unwrap().len(),
            3
        );
        assert_eq!(view.snapshot()["same_action_streak"], 3);
        assert_eq!(view.snapshot()["recent_actions"][2]["frame_changed"], true);
        assert_eq!(view.snapshot()["game_result"], "unverified");
        assert!(view.allows(plan("click", 11).action()));
        assert!(!view.allows(plan("click", 10).action()));
        assert!(view.allows(plan("wiki_search", 0).action()));
    }
    #[test]
    fn cash_is_not_the_only_progress_and_ui_lock_is_not_business_success() {
        let mut g = GameProgress::default();
        no_change(&mut g, 1);
        let before = state(4000);
        g.observe(scope(), &before, None, 4000).unwrap();
        g.delivered(&record(2, "move", 1), Some(before));
        let mut ui = state(5000);
        ui["store"]["shutter_button_locked"] = json!(true);
        let view = g.observe(scope(), &ui, None, 5000).unwrap();
        assert_eq!(view.snapshot()["no_business_change_attempts"], 2);
        assert_eq!(
            view.snapshot()["recent_actions"][1]["ui_gate_changed"],
            true
        );
        assert_eq!(
            view.snapshot()["recent_actions"][1]["business_changed_fields"],
            json!([])
        );
        g.delivered(&record(3, "click", 2), Some(ui));
        let mut arrived = state(6000);
        arrived["store"]["client_present"] = json!(false);
        let view = g.observe(scope(), &arrived, None, 6000).unwrap();
        assert_eq!(view.snapshot()["no_business_change_attempts"], 0);
        assert!(
            view.snapshot()["recent_actions"][2]["business_changed_fields"]
                .as_array()
                .unwrap()
                .contains(&json!("client_present"))
        );
        assert_eq!(view.snapshot()["game_result"], "unverified");
    }
    #[test]
    fn idle_requires_three_fresh_planning_rounds_or_45_seconds_not_three_polls() {
        let mut g = GameProgress::default();
        g.observe(scope(), &state(1000), None, 1000).unwrap();
        for _ in 0..5 {
            g.note_idle();
        }
        assert_eq!(
            g.observe(scope(), &state(1000), None, 1000)
                .unwrap()
                .snapshot()["idle_rounds"],
            1
        );
        g.observe(scope(), &state(16000), None, 16000).unwrap();
        g.note_idle();
        g.observe(scope(), &state(31000), None, 31000).unwrap();
        g.note_idle();
        let view = g.observe(scope(), &state(32000), None, 32000).unwrap();
        assert_eq!(view.snapshot()["idle_required"], true);
        assert_eq!(view.snapshot()["lookup_required"], true);
        let mut h = GameProgress::default();
        h.observe(scope(), &state(1000), None, 1000).unwrap();
        h.note_idle();
        let view = h.observe(scope(), &state(46000), None, 46000).unwrap();
        assert_eq!(view.snapshot()["idle_required"], true);
    }
    #[test]
    fn queued_consumes_once_pending_is_silent_and_lookup_does_not_clear_stall_facts() {
        let mut g = GameProgress::default();
        for n in 1..=3 {
            no_change(&mut g, n);
        }
        g.reference_submission(
            plan("wiki_search", 0).action(),
            &reference("queued", 1, true),
        )
        .unwrap();
        g.reference_submission(
            plan("wiki_search", 0).action(),
            &reference("queued", 1, true),
        )
        .unwrap();
        let view = g
            .observe(
                scope(),
                &state(6000),
                Some(&reference("pending", 1, true)),
                6000,
            )
            .unwrap();
        assert_eq!(view.snapshot()["reference_requests"], 1);
        assert_eq!(view.snapshot()["reference_pending"], true);
        assert!(!view.allows(plan("wiki_search", 0).action()));
        assert!(!view.allows(plan("move", 100).action()));
        assert!(view.allows(plan("observe", 0).action()));
        let view = g
            .observe(
                scope(),
                &state(7000),
                Some(&reference("ready", 1, true)),
                7000,
            )
            .unwrap();
        assert_eq!(view.snapshot()["no_business_change_attempts"], 3);
        assert_eq!(view.snapshot()["lookup_required"], false);
        assert!(view.allows(plan("right_click", 100).action()));
        assert!(!view.allows(plan("click", 10).action()));
        g.reference_submission(plan("wiki_read", 0).action(), &reference("queued", 2, true))
            .unwrap();
        let mut failed_read = reference("ready", 2, false);
        failed_read["operation"] = json!("game_wiki_read");
        failed_read["arguments"] = json!({"title":"游戏操作"});
        let view = g
            .observe(scope(), &state(8000), Some(&failed_read), 8000)
            .unwrap();
        assert_eq!(view.snapshot()["reference_requests"], 2);
        assert_eq!(view.snapshot()["reference_unavailable"], true);
        assert_eq!(view.snapshot()["lookup_required"], false);
        assert!(!view.allows(plan("wiki_search", 0).action()));
        assert!(view.allows(plan("right_click", 100).action()));
    }
    #[test]
    fn rejected_or_unavailable_reference_keeps_stall_and_allows_offline_new_strategy() {
        let mut g = GameProgress::default();
        for n in 1..=3 {
            no_change(&mut g, n);
        }
        g.reference_submission(
            plan("wiki_search", 0).action(),
            &reference("busy", 0, false),
        )
        .unwrap();
        let view = g
            .observe(
                scope(),
                &state(6000),
                Some(&reference("busy", 0, false)),
                6000,
            )
            .unwrap();
        assert_eq!(view.snapshot()["reference_requests"], 0);
        assert!(!view.allows(plan("wiki_search", 0).action()));
        g.reference_unavailable();
        let view = g.observe(scope(), &state(7000), None, 7000).unwrap();
        assert_eq!(view.snapshot()["no_business_change_attempts"], 3);
        assert_eq!(view.snapshot()["reference_unavailable"], true);
        assert!(view.allows(plan("right_click", 99).action()));
        assert!(!view.allows(plan("click", 10).action()));
        let mut foreign = reference("queued", 1, true);
        foreign["scope"]["runtime_epoch"] = json!(8);
        assert!(
            g.reference_submission(plan("wiki_search", 0).action(), &foreign)
                .is_err()
        );
    }
    #[test]
    fn receipts_pair_only_once_with_a_later_fresh_state_in_the_current_owner() {
        let mut g = GameProgress::default();
        let before = state(1000);
        g.observe(scope(), &before, None, 1000).unwrap();
        let mut old = record(1, "click", 10);
        old["boot_id"] = json!("old-boot");
        g.delivered(&old, Some(before.clone()));
        assert_eq!(
            g.observe(scope(), &state(2000), None, 2000)
                .unwrap()
                .snapshot()["no_business_change_attempts"],
            0
        );
        let before = state(3000);
        g.observe(scope(), &before, None, 3000).unwrap();
        g.delivered(&record(2, "click", 10), Some(before.clone()));
        assert_eq!(
            g.observe(scope(), &before, None, 3000).unwrap().snapshot()["no_business_change_attempts"],
            0
        );
        assert_eq!(
            g.observe(scope(), &state(4000), None, 4000)
                .unwrap()
                .snapshot()["no_business_change_attempts"],
            1
        );
        g.delivered(&record(2, "click", 10), Some(state(4000)));
        assert_eq!(
            g.observe(scope(), &state(5000), None, 5000)
                .unwrap()
                .snapshot()["no_business_change_attempts"],
            1
        );
        assert!(g.observe(scope(), &state(1), None, 6000).is_err());
        for changed in [
            ProgressScope {
                epoch: 8,
                ..scope()
            },
            ProgressScope {
                generation: 10,
                ..scope()
            },
            ProgressScope {
                boot_id: "boot-B",
                ..scope()
            },
            ProgressScope {
                session_id: "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
                ..scope()
            },
        ] {
            assert_eq!(
                g.observe(changed, &state(6000), None, 6000)
                    .unwrap()
                    .snapshot()["recent_actions"],
                json!([])
            );
        }
        g.clear();
        assert_eq!(
            g.observe(scope(), &state(7000), None, 7000)
                .unwrap()
                .snapshot()["recent_actions"],
            json!([])
        );
    }
    #[test]
    fn bounded_history_is_data_before_the_new_image_without_private_scope_or_success_claims() {
        let mut g = GameProgress::default();
        for n in 1..=12 {
            no_change(&mut g, n);
        }
        let view = g.observe(scope(), &state(15000), None, 15000).unwrap();
        assert_eq!(
            view.snapshot()["recent_actions"].as_array().unwrap().len(),
            6
        );
        let mut body = json!({"messages":[{"role":"system","content":"persona"},{"role":"user","content":[{"type":"image_url"}]}]});
        view.augment(&mut body).unwrap();
        assert_eq!(body["messages"][0]["content"], "persona");
        assert_eq!(body["messages"][1]["role"], "user");
        assert!(body["messages"][2]["content"].is_array());
        let text = body["messages"][1]["content"].as_str().unwrap();
        for secret in ["boot-A", scope().session_id, "before_sha256", "session_id"] {
            assert!(!text.contains(secret));
        }
        assert!(text.contains("lookup_required") && text.contains("不等于"));
        assert!(view.augment(&mut json!({"messages":[]})).is_err());
    }

    #[test]
    fn search_titles_require_reading_the_returned_title_and_mismatched_ready_is_rejected() {
        let mut g = GameProgress::default();
        for n in 1..=3 {
            no_change(&mut g, n);
        }
        g.reference_submission(
            plan("wiki_search", 0).action(),
            &reference("queued", 1, true),
        )
        .unwrap();
        let mut ready = reference("ready", 1, true);
        ready["result"]["results"] =
            json!([{"title":"游戏操作"},{"title":"https://invalid.example"}]);
        let view = g
            .observe(scope(), &state(6000), Some(&ready), 6000)
            .unwrap();
        assert_eq!(view.snapshot()["read_required"], true);
        assert_eq!(view.snapshot()["search_titles"], json!(["游戏操作"]));
        assert!(view.allows(plan("wiki_read", 0).action()));
        assert!(!view.allows(plan_named("wiki_read", 0, "非返回标题").action()));
        assert!(!view.allows(plan("wiki_search", 0).action()));
        assert!(!view.allows(plan("right_click", 100).action()));
        g.reference_submission(plan("wiki_read", 0).action(), &reference("queued", 2, true))
            .unwrap();
        let wrong = reference("ready", 2, true);
        let ignored = g
            .observe(scope(), &state(7000), Some(&wrong), 7000)
            .unwrap();
        assert_eq!(ignored.snapshot()["reference_pending"], true);
    }
    #[test]
    fn optional_trade_counters_are_unknown_until_shared_by_both_samples() {
        let mut g = GameProgress::default();
        let before = state(1000);
        g.observe(scope(), &before, None, 1000).unwrap();
        g.delivered(&record(1, "click", 10), Some(before));
        let mut measured = state(2000);
        for (key, value) in [("stock_spent", 100), ("total_sales", 0), ("items_sold", 0)] {
            measured["store"][key] = json!(value);
        }
        let view = g.observe(scope(), &measured, None, 2000).unwrap();
        assert_eq!(view.snapshot()["no_business_change_attempts"], 1);
        assert_eq!(
            view.snapshot()["recent_actions"][0]["trade_counter_changed"],
            false
        );
        g.delivered(&record(2, "click", 11), Some(measured.clone()));
        measured["observed_at_ms"] = json!(3000);
        measured["store"]["items_sold"] = json!(1);
        measured["store"]["total_sales"] = json!(90);
        let view = g.observe(scope(), &measured, None, 3000).unwrap();
        assert_eq!(view.snapshot()["no_business_change_attempts"], 0);
        assert_eq!(
            view.snapshot()["recent_actions"][1]["trade_counter_changed"],
            true
        );
        assert_eq!(view.snapshot()["game_result"], "unverified");
        assert_eq!(g.summary()["reference_state"], "empty");
    }
    #[test]
    fn summary_is_nonrefreshing_and_bounded_without_private_content() {
        let mut g = GameProgress::default();
        no_change(&mut g, 1);
        let a = g.summary();
        assert_eq!(a["last_observed_at_ms"], 3000);
        assert_eq!(a["recent_attempts_count"], 1);
        assert_eq!(a, g.summary());
        assert_eq!(a.as_object().unwrap().len(), 6);
        for secret in ["boot-A", scope().session_id, "parameters", "search_titles"] {
            assert!(!a.to_string().contains(secret));
        }
    }
    #[test]
    fn late_ready_cannot_relock_offline_fallback_or_release_a_new_pending_lookup() {
        let mut g = GameProgress::default();
        for n in 1..=3 {
            no_change(&mut g, n);
        }
        g.reference_submission(
            plan("wiki_search", 0).action(),
            &reference("queued", 1, true),
        )
        .unwrap();
        g.reference_unavailable();
        let mut old = reference("ready", 1, true);
        old["result"]["results"] = json!([{"title":"游戏操作"}]);
        let view = g.observe(scope(), &state(6000), Some(&old), 6000).unwrap();
        assert_eq!(view.snapshot()["read_required"], false);
        assert!(view.allows(plan("right_click", 999).action()));
        let mut h = GameProgress::default();
        for n in 1..=3 {
            no_change(&mut h, n);
        }
        h.reference_submission(
            plan("wiki_search", 0).action(),
            &reference("queued", 1, true),
        )
        .unwrap();
        h.observe(
            scope(),
            &state(6000),
            Some(&reference("ready", 1, true)),
            6000,
        )
        .unwrap();
        h.reference_submission(plan("wiki_read", 0).action(), &reference("queued", 2, true))
            .unwrap();
        let view = h
            .observe(
                scope(),
                &state(7000),
                Some(&reference("ready", 1, true)),
                7000,
            )
            .unwrap();
        assert_eq!(view.snapshot()["reference_pending"], true);
    }
    #[test]
    fn different_coordinates_still_trigger_lookup_without_claiming_ui_stasis() {
        let mut g = GameProgress::default();
        for n in 1..=3 {
            let before = state(n * 1000);
            g.observe(scope(), &before, None, n * 1000).unwrap();
            g.delivered(&record(n, "move", n * 100), Some(before));
        }
        let view = g.observe(scope(), &state(4000), None, 4000).unwrap();
        assert_eq!(view.snapshot()["no_business_change_attempts"], 3);
        assert_eq!(view.snapshot()["same_action_streak"], 1);
        assert_eq!(view.snapshot()["recent_same_operation_streak"], 3);
        assert_eq!(view.snapshot()["lookup_required"], true);
        assert_eq!(view.snapshot()["recent_actions"][2]["frame_changed"], true);
    }
    #[test]
    fn successful_search_then_read_finishes_budget_without_disabling_a_new_offline_action() {
        let mut g = GameProgress::default();
        for n in 1..=3 {
            no_change(&mut g, n);
        }
        g.reference_submission(
            plan("wiki_search", 0).action(),
            &reference("queued", 1, true),
        )
        .unwrap();
        let mut search = reference("ready", 1, true);
        search["result"]["results"] = json!([{"title":"游戏操作"}]);
        g.observe(scope(), &state(6000), Some(&search), 6000)
            .unwrap();
        g.reference_submission(plan("wiki_read", 0).action(), &reference("queued", 2, true))
            .unwrap();
        let mut read = reference("ready", 2, true);
        read["operation"] = json!("game_wiki_read");
        read["arguments"] = json!({"title":"游戏操作"});
        let view = g.observe(scope(), &state(7000), Some(&read), 7000).unwrap();
        assert_eq!(view.snapshot()["read_required"], false);
        assert_eq!(view.snapshot()["reference_unavailable"], false);
        assert_eq!(view.snapshot()["reference_budget_exhausted"], true);
        assert_eq!(view.snapshot()["no_business_change_attempts"], 3);
        assert!(view.allows(plan("right_click", 999).action()));
        assert!(!view.allows(plan("wiki_search", 0).action()));
        assert!(!view.allows(plan("click", 10).action()));
    }
    #[test]
    fn malformed_or_foreign_optional_reference_never_releases_input_or_hides_bad_state() {
        let mut g = GameProgress::default();
        for n in 1..=3 {
            no_change(&mut g, n);
        }
        g.reference_submission(
            plan("wiki_search", 0).action(),
            &reference("queued", 1, true),
        )
        .unwrap();
        let mut foreign = reference("ready", 1, true);
        foreign["scope"]["runtime_epoch"] = json!(8);
        for (n, bad) in [foreign, json!({"status":"ready","untrusted":false})]
            .iter()
            .enumerate()
        {
            let at = 6000 + n as u64 * 1000;
            let view = g.observe(scope(), &state(at), Some(bad), at).unwrap();
            assert_eq!(view.snapshot()["reference_pending"], true);
            assert_eq!(view.snapshot()["no_business_change_attempts"], 3);
            assert!(!view.allows(plan("right_click", 999).action()));
        }
        let mut invalid = state(8000);
        invalid["source"] = json!("save_snapshot");
        assert!(g.observe(scope(), &invalid, None, 8000).is_err());
        assert!(g.observe(scope(), &state(1), None, 8000).is_err());
        assert!(
            g.observe(
                ProgressScope {
                    generation: 0,
                    ..scope()
                },
                &state(8000),
                None,
                8000
            )
            .is_err()
        );
        assert_eq!(g.summary()["last_observed_at_ms"], 7000);
        let view = g
            .observe(
                scope(),
                &state(9000),
                Some(&reference("empty", 0, true)),
                9000,
            )
            .unwrap();
        assert_eq!(view.snapshot()["reference_unavailable"], true);
        assert!(view.allows(plan("right_click", 999).action()));
    }
    fn completed_one_slot_reference_keeps_offline_strategy_available(kind: &str) {
        let mut g = GameProgress::default();
        for n in 1..=3 {
            no_change(&mut g, n);
        }
        g.reference_submission(plan(kind, 0).action(), &reference("queued", 1, true))
            .unwrap();
        let mut ready = reference("ready", 1, true);
        ready["result"]["results"] = json!([]);
        if kind == "wiki_read" {
            ready["operation"] = json!("game_wiki_read");
            ready["arguments"] = json!({"title":"游戏操作"});
        }
        let first = g
            .observe(scope(), &state(6000), Some(&ready), 6000)
            .unwrap();
        assert_eq!(first.snapshot()["reference_requests"], 1);
        assert_eq!(first.snapshot()["lookup_required"], false);
        for at in [7000, 8000, 9000, 61000, 62000] {
            let view = g.observe(scope(), &state(at), Some(&ready), at).unwrap();
            assert_eq!(view.snapshot()["lookup_required"], false, "{kind} at {at}");
            assert_eq!(view.snapshot()["read_required"], false);
            assert_eq!(view.snapshot()["reference_pending"], false);
            assert_eq!(view.snapshot()["reference_requests"], 1);
            assert_eq!(view.snapshot()["no_business_change_attempts"], 3);
            assert!(view.allows(plan("right_click", 999).action()));
            assert!(!view.allows(plan("click", 10).action()));
            assert!(!view.allows(plan("wiki_search", 0).action()));
            g.note_idle();
        }
        let view = g
            .observe(scope(), &state(63000), Some(&ready), 63000)
            .unwrap();
        assert_eq!(view.snapshot()["lookup_required"], false);
        assert_eq!(view.snapshot()["game_result"], "unverified");
        assert!(view.allows(plan("right_click", 999).action()));
    }
    #[test]
    fn completed_empty_search_cannot_relock_physical_actions_after_more_idle_rounds() {
        completed_one_slot_reference_keeps_offline_strategy_available("wiki_search");
    }
    #[test]
    fn completed_first_read_cannot_require_a_second_lookup_after_more_idle_rounds() {
        completed_one_slot_reference_keeps_offline_strategy_available("wiki_read");
    }

    fn ignored_lookup_twice() -> (GameProgress, ProgressView) {
        let mut progress = GameProgress::default();
        for n in 1..=3 {
            no_change(&mut progress, n);
        }
        progress.note_idle();
        progress.observe(scope(), &state(6000), None, 6000).unwrap();
        progress.note_idle();
        let view = progress.observe(scope(), &state(7000), None, 7000).unwrap();
        (progress, view)
    }
    #[test]
    fn recovery_does_not_replace_normal_planning_or_the_first_ignored_lookup() {
        let mut progress = GameProgress::default();
        let view = progress.observe(scope(), &state(1000), None, 1000).unwrap();
        assert!(view.recovery_reference().is_none());
        for n in 1..=3 {
            no_change(&mut progress, n);
        }
        let before = progress.observe(scope(), &state(6000), None, 6000).unwrap();
        assert_eq!(before.snapshot()["lookup_required"], true);
        assert!(before.recovery_reference().is_none());
        progress.note_idle();
        let first = progress.observe(scope(), &state(7000), None, 7000).unwrap();
        assert_eq!(first.snapshot()["idle_rounds"], 1);
        assert!(first.recovery_reference().is_none());
    }
    #[test]
    fn recovery_after_two_ignored_rounds_is_only_a_fixed_allowed_readonly_search() {
        let (_, view) = ignored_lookup_twice();
        assert_eq!(view.snapshot()["idle_rounds"], 2);
        let action = view
            .recovery_reference()
            .expect("bounded reference recovery");
        assert_eq!(
            action.reference_rpc(),
            Some(("game.reference.search", json!({"query":"交易"})))
        );
        assert!(!action.is_physical());
        assert_eq!(action.to_rpc(), None);
        assert!(view.allows(&action));
        // An already-consumed first slot must still obey the normal action gate.
        let mut blocked = view;
        blocked.data["reference_requests"] = json!(1);
        assert!(blocked.recovery_reference().is_none());
    }
    #[test]
    fn recovery_read_uses_only_the_actual_first_search_title_after_two_ignored_rounds() {
        let (mut progress, _) = ignored_lookup_twice();
        progress
            .reference_submission(
                plan("wiki_search", 0).action(),
                &reference("queued", 1, true),
            )
            .unwrap();
        let mut ready = reference("ready", 1, true);
        ready["result"]["results"] = json!([{"title":"游戏操作"},{"title":"本地交易方向"}]);
        let view = progress
            .observe(scope(), &state(8000), Some(&ready), 8000)
            .unwrap();
        assert_eq!(view.snapshot()["read_required"], true);
        let action = view
            .recovery_reference()
            .expect("read actual returned title");
        assert_eq!(
            action.reference_rpc(),
            Some(("game.reference.read", json!({"title":"游戏操作"})))
        );
        assert_eq!(action.to_rpc(), None);
        assert!(view.allows(&action));
        let mut absent = view;
        absent.data["search_titles"] = json!([]);
        assert!(absent.recovery_reference().is_none());
        absent.data["search_titles"] = json!(["https://invalid.example"]);
        assert!(absent.recovery_reference().is_none());
    }
    #[test]
    fn recovery_never_runs_while_pending_failed_or_out_of_budget() {
        let (_, view) = ignored_lookup_twice();
        for flag in [
            "reference_pending",
            "reference_unavailable",
            "reference_budget_exhausted",
        ] {
            let blocked = ProgressView {
                data: {
                    let mut data = view.snapshot().clone();
                    data[flag] = json!(true);
                    data
                },
            };
            assert!(blocked.recovery_reference().is_none(), "{flag}");
        }
        let normal = ProgressView {
            data: {
                let mut data = view.snapshot().clone();
                data["lookup_required"] = json!(false);
                data["read_required"] = json!(false);
                data
            },
        };
        assert!(normal.recovery_reference().is_none());
    }
    #[test]
    fn lookup_hard_gate_waits_for_six_attempts_while_pending_read_and_repeats_still_block() {
        let mut progress = GameProgress::default();
        for n in 1..=6 {
            let before = state(n * 1000);
            progress.observe(scope(), &before, None, n * 1000).unwrap();
            progress.delivered(&record(n, "click", n * 100), Some(before));
            let view = progress
                .observe(scope(), &state((n + 1) * 1000), None, (n + 1) * 1000)
                .unwrap();
            assert_eq!(view.snapshot()["game_result"], "unverified");
            if n >= 3 {
                assert_eq!(view.snapshot()["lookup_required"], true);
                assert_eq!(view.allows(plan("click", 777).action()), n < 6);
                assert!(!view.allows(plan("click", n * 100).action()));
                assert!(view.allows(plan("wiki_search", 0).action()));
                // A partial normal workflow never relaxes active reference gates.
                for flag in ["reference_pending", "read_required"] {
                    let blocked = ProgressView {
                        data: {
                            let mut data = view.snapshot().clone();
                            data[flag] = json!(true);
                            data
                        },
                    };
                    assert!(!blocked.allows(plan("click", 777).action()), "{flag}");
                }
            }
        }
    }
    #[test]
    fn a_real_state_change_resets_the_gate_even_with_a_full_recent_history() {
        let mut progress = GameProgress::default();
        for n in 1..=6 {
            let before = state(n * 1000);
            progress.observe(scope(), &before, None, n * 1000).unwrap();
            progress.delivered(&record(n, "click", n * 100), Some(before));
            progress
                .observe(scope(), &state((n + 1) * 1000), None, (n + 1) * 1000)
                .unwrap();
        }
        progress.delivered(&record(7, "click", 700), Some(state(7000)));
        let updated = |at| {
            let mut value = state(at);
            value["store"]["cash"] = json!(419);
            value
        };
        let changed = progress
            .observe(scope(), &updated(8000), None, 8000)
            .unwrap();
        assert_eq!(changed.snapshot()["no_business_change_attempts"], 0);
        assert_eq!(
            changed.snapshot()["recent_actions"]
                .as_array()
                .unwrap()
                .len(),
            6
        );
        for n in 8..=10 {
            let at = (n + 1) * 1000;
            let before = updated(at);
            progress.observe(scope(), &before, None, at).unwrap();
            progress.delivered(&record(n, "click", n * 10), Some(before));
            progress
                .observe(scope(), &updated(at + 1000), None, at + 1000)
                .unwrap();
        }
        let view = progress
            .observe(scope(), &updated(13000), None, 13000)
            .unwrap();
        assert_eq!(view.snapshot()["no_business_change_attempts"], 3);
        assert_eq!(
            view.snapshot()["recent_actions"].as_array().unwrap().len(),
            6
        );
        assert_eq!(view.snapshot()["lookup_required"], true);
        assert!(view.allows(plan("click", 777).action()));
        assert!(!view.allows(plan("click", 100).action()));
        assert_eq!(view.snapshot()["game_result"], "unverified");
    }
}
