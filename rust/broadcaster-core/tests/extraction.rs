use deepseek_broadcaster_core::extraction::{MemoryEngine, MemoryUpdate, ModelMemoryDraft};
use deepseek_broadcaster_core::knowledge::{self, LongTermStore, MemoryKind, MemoryStatus};
use deepseek_broadcaster_core::memory::{MemoryScope, MemoryStore};
use rusqlite::Connection;
use std::path::PathBuf;

struct Fixture(PathBuf);
impl Fixture {
    fn new() -> Self {
        let t = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let p = std::env::temp_dir().join(format!("rust-extract-{}-{t}.db", std::process::id()));
        Connection::open(&p).unwrap().execute_batch("CREATE TABLE conversation_turns(id INTEGER PRIMARY KEY AUTOINCREMENT,character_id TEXT NOT NULL,channel TEXT NOT NULL,session_id TEXT NOT NULL,question TEXT NOT NULL,answer TEXT NOT NULL,created_at REAL NOT NULL);").unwrap();
        knowledge::install_schema(&p).unwrap();
        Self(p)
    }
    fn engine(&self) -> MemoryEngine {
        MemoryEngine::new(LongTermStore::open_existing(&self.0).unwrap())
    }
}
impl Drop for Fixture {
    fn drop(&mut self) {
        let _ = std::fs::remove_file(&self.0);
    }
}
fn scope(actor: &str, channel: &str) -> MemoryScope {
    MemoryScope::new(actor, channel, "viewer1").unwrap()
}
fn permit(text: &str) -> bool {
    !text.contains("private-sentinel")
}

#[test]
fn extracts_explicit_preferences_automatically_and_survives_restart_without_duplicates() {
    let f = Fixture::new();
    let s = scope("main", "live");
    let turn = MemoryStore::open(&f.0)
        .unwrap()
        .save_turn(&s, "我爱吃白米饭。", "我记住啦")
        .unwrap();
    let mut engine = f.engine();
    assert_eq!(
        engine.process_turn(&turn, permit).unwrap(),
        MemoryUpdate::Updated { nodes: 1 }
    );
    assert_eq!(
        engine.process_turn(&turn, permit).unwrap(),
        MemoryUpdate::Updated { nodes: 0 }
    );
    drop(engine);
    let mut reopened = f.engine();
    assert_eq!(
        reopened.process_turn(&turn, permit).unwrap(),
        MemoryUpdate::Updated { nodes: 0 }
    );
    let recalled = reopened.recall_for_context(&s, permit).unwrap();
    assert_eq!(recalled, vec!["观众明确自述：喜欢白米饭"]);
    assert_eq!(MemoryStore::open(&f.0).unwrap().count(&s).unwrap(), 1);
}
#[test]
fn correction_supersedes_old_preference_and_forgetting_cannot_be_undone_by_replay() {
    let f = Fixture::new();
    let s = scope("main", "live");
    let mut store = MemoryStore::open(&f.0).unwrap();
    let mut engine = f.engine();
    let old = store.save_turn(&s, "我喜欢白米饭", "收到").unwrap();
    engine.process_turn(&old, permit).unwrap();
    let new = store.save_turn(&s, "我不喜欢白米饭了", "好").unwrap();
    engine.process_turn(&new, permit).unwrap();
    assert_eq!(
        engine.recall_for_context(&s, permit).unwrap(),
        vec!["观众明确自述：不喜欢白米饭"]
    );
    let mut knowledge = LongTermStore::open_existing(&f.0).unwrap();
    let active = knowledge
        .current_by_key(&s, "preference:白米饭")
        .unwrap()
        .unwrap();
    assert!(!knowledge.relations(&s, active.id).unwrap().is_empty());
    knowledge.forget(active.id, &s).unwrap();
    assert_eq!(
        engine.process_turn(&new, permit).unwrap(),
        MemoryUpdate::NoCandidate
    );
    assert_eq!(
        engine.process_turn(&old, permit).unwrap(),
        MemoryUpdate::NoCandidate
    );
    assert!(engine.recall_for_context(&s, permit).unwrap().is_empty());
    assert_eq!(store.count(&s).unwrap(), 2);
}
#[test]
fn model_drafts_cannot_confirm_themselves_or_choose_another_scope() {
    let f = Fixture::new();
    let s = scope("main", "live");
    let mut engine = f.engine();
    let turn = MemoryStore::open(&f.0)
        .unwrap()
        .save_turn(&s, "聊聊游戏", "今天开店")
        .unwrap();
    let ids = engine
        .record_model_proposals(
            &turn,
            vec![ModelMemoryDraft {
                kind: MemoryKind::Fact,
                key: "world.fact".into(),
                content: "未经核实的猜测".into(),
                confidence: 1.0,
            }],
            permit,
        )
        .unwrap();
    let mut knowledge = LongTermStore::open_existing(&f.0).unwrap();
    assert_eq!(
        knowledge.get(ids[0], &s).unwrap().status,
        MemoryStatus::Candidate
    );
    assert!(knowledge.confirm(ids[0], &s).is_err());
    assert!(engine.recall_for_context(&s, permit).unwrap().is_empty());
    assert!(
        engine
            .recall_for_context(&scope("pet", "live"), permit)
            .unwrap()
            .is_empty()
    );
    assert!(
        engine
            .recall_for_context(&scope("main", "qq:owner"), permit)
            .is_err()
    );
}
#[test]
fn uncertain_text_and_assistant_output_do_not_turn_into_preferences() {
    let f = Fixture::new();
    let s = scope("main", "live");
    let mut engine = f.engine();
    let mut store = MemoryStore::open(&f.0).unwrap();
    for question in [
        "你猜我喜欢白米饭？",
        "他说我喜欢白米饭",
        "如果我喜欢白米饭",
        "我喜欢白米饭吗",
        "我爱吃白米饭么。",
        "我喜欢白米饭是不是有点奇怪",
        "今天聊点什么",
    ] {
        let turn = store.save_turn(&s, question, "我喜欢白米饭").unwrap();
        assert_eq!(
            engine.process_turn(&turn, permit).unwrap(),
            MemoryUpdate::NoCandidate
        );
    }
    assert!(engine.recall_for_context(&s, permit).unwrap().is_empty());
}

#[test]
fn quoted_personal_experiences_survive_restart_and_do_not_claim_current_emotion() {
    let f = Fixture::new();
    let s = scope("pet", "live");
    let question = "我今天加班被批评了，特别委屈。";
    let turn = MemoryStore::open(&f.0)
        .unwrap()
        .save_turn(&s, question, "我听着呢。")
        .unwrap();
    assert_eq!(
        f.engine().process_turn(&turn, permit).unwrap(),
        MemoryUpdate::Updated { nodes: 1 }
    );
    let mut engine = f.engine();
    assert_eq!(
        engine.process_turn(&turn, permit).unwrap(),
        MemoryUpdate::Updated { nodes: 0 }
    );
    let recalled = engine.recall_for_context(&s, permit).unwrap();
    assert_eq!(recalled.len(), 1);
    assert!(recalled[0].contains(question));
    assert!(recalled[0].contains("不是当前状态"));
    assert!(recalled[0].contains(&turn.id.to_string()));
    assert!(
        engine
            .recall_for_context(&scope("main", "live"), permit)
            .unwrap()
            .is_empty()
    );
    let another = MemoryScope::new("pet", "live", "viewer2").unwrap();
    assert!(
        engine
            .recall_for_context(&another, permit)
            .unwrap()
            .is_empty()
    );
    let mut store = LongTermStore::open_existing(&f.0).unwrap();
    let node = store
        .current_by_key(&s, &format!("experience:{}", turn.id))
        .unwrap()
        .unwrap();
    assert_eq!(node.kind, MemoryKind::Event);
    assert_eq!(node.source_turn_ids, vec![turn.id]);
    store.forget(node.id, &s).unwrap();
    assert_eq!(
        engine.process_turn(&turn, permit).unwrap(),
        MemoryUpdate::NoCandidate
    );
    assert!(engine.recall_for_context(&s, permit).unwrap().is_empty());
    assert_eq!(MemoryStore::open(&f.0).unwrap().count(&s).unwrap(), 1);
}

#[test]
fn experiences_do_not_infer_from_questions_fiction_or_assistant_text() {
    let f = Fixture::new();
    let s = scope("pet", "live");
    let mut engine = f.engine();
    let mut memory = MemoryStore::open(&f.0).unwrap();
    for question in [
        "你今天累吗？",
        "我今天累不累？",
        "我今天要面试吗",
        "我今天考试会不会紧张",
        "如果我今天被批评了",
        "我今天演个加班的故事",
        "他说他今天很累",
        "聊聊近况",
        "我今天很好\n他说他很累",
    ] {
        let turn = memory.save_turn(&s, question, "我今天很委屈").unwrap();
        assert_eq!(
            engine.process_turn(&turn, permit).unwrap(),
            MemoryUpdate::NoCandidate,
            "{question}"
        );
    }
    assert!(engine.recall_for_context(&s, permit).unwrap().is_empty());
    let turn = memory
        .save_turn(&s, "我今天因为private-sentinel难受", "我听着")
        .unwrap();
    assert!(engine.process_turn(&turn, permit).is_err());
}

#[test]
fn recent_experience_recall_is_bounded_and_does_not_bury_stable_preferences() {
    let f = Fixture::new();
    let s = scope("pet", "live");
    let mut engine = f.engine();
    let mut memory = MemoryStore::open(&f.0).unwrap();
    let preference = memory.save_turn(&s, "我喜欢白米饭", "记住了").unwrap();
    engine.process_turn(&preference, permit).unwrap();
    for index in 0..25 {
        let turn = memory
            .save_turn(&s, &format!("我今天面试了第{index}家公司。"), "我听着")
            .unwrap();
        engine.process_turn(&turn, permit).unwrap();
    }
    let recalled = engine.recall_for_context(&s, permit).unwrap();
    assert_eq!(recalled.len(), 3);
    assert!(
        recalled
            .iter()
            .any(|text| text == "观众明确自述：喜欢白米饭")
    );
    assert!(recalled.iter().any(|text| text.contains("第24家")));
    assert!(recalled.iter().any(|text| text.contains("第23家")));
    assert!(!recalled.iter().any(|text| text.contains("第22家")));
    assert_eq!(memory.count(&s).unwrap(), 26);
}

#[test]
fn present_self_reports_are_quotes_and_opt_out_also_blocks_model_drafts() {
    let f = Fixture::new();
    let s = scope("pet", "live");
    let mut engine = f.engine();
    let mut memory = MemoryStore::open(&f.0).unwrap();
    let turn = memory
        .save_turn(&s, "我有点委屈，刚才被领导批评了。", "我在听。")
        .unwrap();
    assert_eq!(
        engine.process_turn(&turn, permit).unwrap(),
        MemoryUpdate::Updated { nodes: 1 }
    );
    let private = memory
        .save_turn(&s, "我今天很难受，不要把这段记下来。", "明白。")
        .unwrap();
    let ids = engine
        .record_model_proposals(
            &private,
            vec![ModelMemoryDraft {
                kind: MemoryKind::Event,
                key: "ignored".into(),
                content: "不应被保存".into(),
                confidence: 1.0,
            }],
            permit,
        )
        .unwrap();
    assert!(ids.is_empty());
    assert_eq!(engine.recall_for_context(&s, permit).unwrap().len(), 1);
}

#[test]
fn experience_slots_only_replace_stable_context_when_events_exist() {
    let f = Fixture::new();
    let s = scope("pet", "live");
    let mut engine = f.engine();
    let mut memory = MemoryStore::open(&f.0).unwrap();
    for index in 0..20 {
        let turn = memory
            .save_turn(&s, &format!("我喜欢第{index}种米饭"), "收到")
            .unwrap();
        engine.process_turn(&turn, permit).unwrap();
    }
    assert_eq!(engine.recall_for_context(&s, permit).unwrap().len(), 20);
    for index in 0..2 {
        let turn = memory
            .save_turn(&s, &format!("我今天第{index}次面试"), "我听着")
            .unwrap();
        engine.process_turn(&turn, permit).unwrap();
    }
    let recalled = engine.recall_for_context(&s, permit).unwrap();
    assert_eq!(recalled.len(), 20);
    assert_eq!(
        recalled
            .iter()
            .filter(|text| text.contains("不是当前状态"))
            .count(),
        2
    );
}

#[test]
fn explicit_requests_not_to_remember_prevent_derived_notes() {
    let f = Fixture::new();
    let s = scope("pet", "live");
    let mut engine = f.engine();
    let mut memory = MemoryStore::open(&f.0).unwrap();
    for text in [
        "我今天加班很累，请不要记住这件事。",
        "我今天特别开心，别把这个保存下来。",
        "我喜欢白米饭，不用记住。",
        "我昨天被批评了，不必记录这段话。",
        "我今天加班很累，别记着这段。",
        "我喜欢白米饭，不用你记着。",
    ] {
        let turn = memory.save_turn(&s, text, "我听着。").unwrap();
        assert_eq!(
            engine.process_turn(&turn, permit).unwrap(),
            MemoryUpdate::NoCandidate
        );
    }
    assert!(engine.recall_for_context(&s, permit).unwrap().is_empty());
    assert_eq!(memory.count(&s).unwrap(), 6); // Archive retention remains the operator-owned setting.
}

#[test]
fn question_words_inside_a_statement_do_not_erase_its_explicit_self_report() {
    let f = Fixture::new();
    let s = scope("pet", "live");
    let mut engine = f.engine();
    let mut memory = MemoryStore::open(&f.0).unwrap();
    for text in [
        "我喜欢什么都不加的白米饭",
        "我喜欢不需要记着歌词的歌",
        "我今天面试了，后来问了能不能下周入职",
        "我今天特别开心，想记着这个好日子",
    ] {
        let turn = memory.save_turn(&s, text, "我听着。").unwrap();
        assert_eq!(
            engine.process_turn(&turn, permit).unwrap(),
            MemoryUpdate::Updated { nodes: 1 },
            "{text}"
        );
    }
    let recalled = engine.recall_for_context(&s, permit).unwrap();
    assert_eq!(recalled.len(), 4);
    assert!(
        recalled
            .iter()
            .any(|text| text.contains("什么都不加的白米饭"))
    );
    assert!(
        recalled
            .iter()
            .any(|text| text.contains("后来问了能不能下周入职"))
    );
}

#[test]
fn reported_questions_stay_sourced_quotes_while_direct_questions_are_not_events() {
    let f = Fixture::new();
    let s = scope("pet", "live");
    let mut engine = f.engine();
    let mut memory = MemoryStore::open(&f.0).unwrap();
    let knowledge = LongTermStore::open_existing(&f.0).unwrap();
    for text in [
        "我今天面试时被问能不能接受加班",
        "我今天加班时问了主管是不是明天休息",
        "我今天面试时对方问我能不能出差",
        "我今天面试时被问你能加班吗",
    ] {
        let turn = memory.save_turn(&s, text, "我听着。").unwrap();
        assert_eq!(
            engine.process_turn(&turn, permit).unwrap(),
            MemoryUpdate::Updated { nodes: 1 },
            "{text}"
        );
        let node = knowledge
            .current_by_key(&s, &format!("experience:{}", turn.id))
            .unwrap()
            .unwrap();
        assert_eq!(node.kind, MemoryKind::Event);
        assert_eq!(node.source_turn_ids, vec![turn.id]);
        assert!(node.content.contains(&serde_json::to_string(text).unwrap()));
        assert!(node.content.contains("不是当前状态"));
    }
    for text in [
        "我今天累不累",
        "我今天面试顺不顺",
        "我今天面试能不能过",
        "我今天会不会被问能不能接受加班",
        "我今天面试是不是会有人问我能不能出差",
    ] {
        let turn = memory.save_turn(&s, text, "你可以慢慢说。").unwrap();
        assert_eq!(
            engine.process_turn(&turn, permit).unwrap(),
            MemoryUpdate::NoCandidate,
            "{text}"
        );
    }
}

#[test]
fn recent_experiences_get_character_budget_alongside_long_preferences() {
    let f = Fixture::new();
    let s = scope("pet", "live");
    let mut engine = f.engine();
    let mut memory = MemoryStore::open(&f.0).unwrap();
    for index in 0..18 {
        let turn = memory
            .save_turn(&s, &format!("我喜欢{}{index}", "米".repeat(70)), "嗯")
            .unwrap();
        engine.process_turn(&turn, permit).unwrap();
    }
    for index in 0..2 {
        let turn = memory
            .save_turn(
                &s,
                &format!("我今天第{index}次加班，{}", "很累".repeat(230)),
                "我听着",
            )
            .unwrap();
        engine.process_turn(&turn, permit).unwrap();
    }
    let recalled = engine.recall_for_context(&s, permit).unwrap();
    assert_eq!(
        recalled
            .iter()
            .filter(|text| text.contains("不是当前状态"))
            .count(),
        2
    );
    assert!(recalled.iter().any(|text| text.starts_with("观众明确自述")));
    assert!(
        recalled
            .iter()
            .map(|text| text.chars().count())
            .sum::<usize>()
            <= 2000
    );
}
#[test]
fn private_or_forged_source_does_not_become_a_confirmed_fact() {
    let f = Fixture::new();
    let s = scope("main", "live");
    let mut engine = f.engine();
    let mut store = MemoryStore::open(&f.0).unwrap();
    let private = store.save_turn(&s, "我喜欢private-sentinel", "好").unwrap();
    assert!(engine.process_turn(&private, permit).is_err());
    let mut forged = store.save_turn(&s, "聊聊今天", "好").unwrap();
    forged.question = "我喜欢白米饭".into();
    assert!(engine.process_turn(&forged, permit).is_err());
    assert!(engine.recall_for_context(&s, permit).unwrap().is_empty());
}

#[test]
fn forgetting_applies_to_short_context_without_deleting_the_original_archive() {
    let f = Fixture::new();
    let s = scope("main", "live");
    let mut engine = f.engine();
    let mut memory = MemoryStore::open(&f.0).unwrap();
    let turn = memory.save_turn(&s, "我喜欢白米饭", "好").unwrap();
    engine.process_turn(&turn, permit).unwrap();
    let mut knowledge = LongTermStore::open_existing(&f.0).unwrap();
    let node = knowledge
        .current_by_key(&s, "preference:白米饭")
        .unwrap()
        .unwrap();
    knowledge.forget(node.id, &s).unwrap();
    assert!(memory.history(&s, 50).unwrap().is_empty());
    assert_eq!(memory.count(&s).unwrap(), 1);
}

#[test]
fn lost_visibility_tables_fail_closed_instead_of_relearning_forgotten_source() {
    let f = Fixture::new();
    let s = scope("main", "live");
    let mut memory = MemoryStore::open(&f.0).unwrap();
    memory.save_turn(&s, "我喜欢白米饭", "好").unwrap();
    let connection = Connection::open(&f.0).unwrap();
    connection
        .execute_batch("DROP TABLE memory_sources; DROP TABLE memory_nodes;")
        .unwrap();
    assert!(memory.history(&s, 50).is_err());
    assert_eq!(memory.count(&s).unwrap(), 1);
}

#[test]
fn structured_model_extraction_is_candidate_data_and_rejects_self_authorization() {
    use deepseek_broadcaster_core::extraction::parse_model_drafts;
    let f = Fixture::new();
    let s = scope("main", "live");
    let mut engine = f.engine();
    let turn = MemoryStore::open(&f.0)
        .unwrap()
        .save_turn(&s, "今天试了开店", "测试店门")
        .unwrap();
    let drafts = parse_model_drafts(
        r#"[{"kind":"summary","key":"game.summary","content":"谈过开店","confidence":0.9}]"#,
    )
    .unwrap();
    let ids = engine
        .record_model_proposals(&turn, drafts, permit)
        .unwrap();
    assert_eq!(
        LongTermStore::open_existing(&f.0)
            .unwrap()
            .get(ids[0], &s)
            .unwrap()
            .status,
        MemoryStatus::Candidate
    );
    for forbidden in ["origin", "source_turn_ids", "scope", "status", "sql"] {
        let mut value =
            serde_json::json!([{"kind":"fact","key":"k","content":"c","confidence":1.0}]);
        value[0][forbidden] = serde_json::json!("user_statement");
        assert!(parse_model_drafts(&value.to_string()).is_err());
    }
    assert!(
        parse_model_drafts(r#"[{"kind":"tool","key":"k","content":"c","confidence":1.0}]"#)
            .is_err()
    );
    assert!(
        parse_model_drafts(r#"[{"kind":"fact","key":"k","content":"c","confidence":2.0}]"#)
            .is_err()
    );
}

#[test]
fn relations_only_remnant_is_corruption_not_permission_to_restore_forgotten_history() {
    let f = Fixture::new();
    let s = scope("main", "live");
    let mut memory = MemoryStore::open(&f.0).unwrap();
    memory.save_turn(&s, "原档案", "原回答").unwrap();
    Connection::open(&f.0)
        .unwrap()
        .execute_batch(
            "DROP TABLE memory_schema; DROP TABLE memory_sources; DROP TABLE memory_nodes;",
        )
        .unwrap();
    assert!(memory.history(&s, 50).is_err());
    assert_eq!(memory.count(&s).unwrap(), 1);
}
