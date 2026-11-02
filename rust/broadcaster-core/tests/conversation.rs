use deepseek_broadcaster_core::conversation::*;
use deepseek_broadcaster_core::memory::{MemoryScope, MemoryStore};
use deepseek_broadcaster_core::runtime::{
    Character, ControlAction, EventKind, RuntimeConfig, RuntimeError,
};
use rusqlite::Connection;
use std::time::Duration;

struct Policy;
impl ContentPolicy for Policy {
    fn permits(&self, text: &str) -> bool {
        !text.contains("private-sentinel")
    }
}
struct Fixture(std::path::PathBuf);
impl Fixture {
    fn new() -> Self {
        let stamp = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let path = std::env::temp_dir().join(format!(
            "rust-conversation-{}-{stamp}.db",
            std::process::id()
        ));
        Connection::open(&path).unwrap().execute_batch("CREATE TABLE conversation_turns(id INTEGER PRIMARY KEY AUTOINCREMENT, character_id TEXT NOT NULL, channel TEXT NOT NULL, session_id TEXT NOT NULL, question TEXT NOT NULL, answer TEXT NOT NULL, created_at REAL NOT NULL);").unwrap();
        Self(path)
    }
    fn core(&self, limit: u64) -> ConversationCore<Policy> {
        ConversationCore::new(
            RuntimeConfig {
                min_input_interval: Duration::ZERO,
                request_limit: limit,
                ..Default::default()
            },
            CoreConfig::default(),
            ["大鲸鱼喜欢白米饭".into(), "小鲸鱼喜欢探索".into()],
            MemoryStore::open(&self.0).unwrap(),
            Policy,
        )
        .unwrap()
    }
}
impl Drop for Fixture {
    fn drop(&mut self) {
        let _ = std::fs::remove_file(&self.0);
    }
}
fn scope(actor: &str, session: &str) -> MemoryScope {
    MemoryScope::new(actor, "live", session).unwrap()
}
fn start(
    core: &mut ConversationCore<Policy>,
    actor: Character,
    viewer: &str,
    question: &str,
) -> ModelRequest {
    let name = if actor == Character::Main {
        "main"
    } else {
        "pet"
    };
    core.admit(
        actor,
        EventKind::Comment,
        scope(name, viewer),
        question.into(),
        Duration::ZERO,
    )
    .unwrap();
    core.start_next(Duration::ZERO).unwrap()
}
fn final_reply(text: &str) -> ModelReply {
    ModelReply::Final(text.into())
}

#[test]
fn rust_composes_persona_history_tools_and_commits_complete_turns() {
    let f = Fixture::new();
    let mut core = f.core(5);
    let request = start(&mut core, Character::Main, "viewer1", "点一首歌");
    assert_eq!(
        request.messages,
        vec![
            Message::System("大鲸鱼喜欢白米饭".into()),
            Message::User("点一首歌".into())
        ]
    );
    assert_eq!(request.max_output_tokens, 8192);
    let step = core
        .accept_reply(
            request.id,
            ModelReply::Tool(
                ToolCall::new(
                    "song1",
                    MusicAction::Play {
                        query: "合成测试歌曲".into(),
                    },
                )
                .unwrap(),
            ),
        )
        .unwrap();
    let NextStep::Tool(tool) = step else {
        panic!("tool expected")
    };
    assert_eq!(tool.envelope.actor, Character::Main);
    assert_eq!(tool.envelope.epoch, 0);
    let next = core
        .accept_tool_result(tool.id, ToolOutcome::Queued)
        .unwrap();
    assert!(matches!(
        next.messages.last(),
        Some(Message::ToolResult {
            outcome: ToolOutcome::Queued,
            ..
        })
    ));
    let NextStep::Completed(done) = core
        .accept_reply(next.id, final_reply("已经排好歌啦。"))
        .unwrap()
    else {
        panic!("completion expected")
    };
    assert_eq!(done.speech.text, "已经排好歌啦。");
    assert_eq!(done.turn_id, 1);
    assert_eq!(core.status().model_requests, 2);
    let next = start(&mut core, Character::Main, "viewer1", "接着聊");
    assert!(
        next.messages
            .contains(&Message::Assistant("已经排好歌啦。".into()))
    );
    core.fail_model(next.id).unwrap();
    let pet = start(&mut core, Character::Pet, "viewer1", "你好");
    assert_eq!(pet.messages.len(), 2);
    assert_eq!(pet.messages[0], Message::System("小鲸鱼喜欢探索".into()));
    core.fail_model(pet.id).unwrap();
    let other = start(&mut core, Character::Main, "viewer2", "你好");
    assert_eq!(other.messages.len(), 2);
    core.fail_model(other.id).unwrap();
    assert_eq!(
        MemoryStore::open(&f.0)
            .unwrap()
            .count(&scope("main", "viewer1"))
            .unwrap(),
        1
    );
}
#[test]
fn cancel_resume_keeps_physical_request_until_late_reply_and_never_writes_it() {
    let f = Fixture::new();
    let mut core = f.core(0);
    let request = start(&mut core, Character::Main, "viewer1", "慢请求");
    core.control(ControlAction::Pause).unwrap();
    core.control(ControlAction::Resume).unwrap();
    core.admit(
        Character::Main,
        EventKind::Talk,
        scope("main", "viewer1"),
        "新问题".into(),
        Duration::ZERO,
    )
    .unwrap();
    assert!(matches!(
        core.start_next(Duration::ZERO),
        Err(CoreError::Runtime(RuntimeError::InflightBusy))
    ));
    assert!(matches!(
        core.accept_reply(request.id, final_reply("过期回答")),
        Err(CoreError::Runtime(RuntimeError::StaleLease))
    ));
    let next = core.start_next(Duration::ZERO).unwrap();
    assert_eq!(next.messages.len(), 2);
    assert_eq!(
        MemoryStore::open(&f.0)
            .unwrap()
            .count(&scope("main", "viewer1"))
            .unwrap(),
        0
    );
}
#[test]
fn guarded_output_blocks_memory_and_speech_and_does_not_retry() {
    let f = Fixture::new();
    let mut core = f.core(1);
    let request = start(&mut core, Character::Main, "viewer1", "你好");
    assert!(matches!(
        core.accept_reply(request.id, final_reply("private-sentinel")),
        Err(CoreError::ContentRejected)
    ));
    assert_eq!(core.status().model_requests, 1);
    assert!(!core.status().inflight);
    assert_eq!(
        MemoryStore::open(&f.0)
            .unwrap()
            .count(&scope("main", "viewer1"))
            .unwrap(),
        0
    );
}
#[test]
fn budget_exhaustion_after_tool_is_not_retried_or_remembered() {
    let f = Fixture::new();
    let mut core = f.core(1);
    let request = start(&mut core, Character::Main, "viewer1", "切歌");
    let NextStep::Tool(tool) = core
        .accept_reply(
            request.id,
            ModelReply::Tool(ToolCall::new("skip", MusicAction::Skip).unwrap()),
        )
        .unwrap()
    else {
        panic!()
    };
    assert!(matches!(
        core.accept_tool_result(tool.id, ToolOutcome::Skipped),
        Err(CoreError::Runtime(RuntimeError::BudgetExhausted))
    ));
    assert!(!core.status().inflight);
    assert_eq!(
        MemoryStore::open(&f.0)
            .unwrap()
            .count(&scope("main", "viewer1"))
            .unwrap(),
        0
    );
}
#[test]
fn actor_scope_and_private_input_are_rejected_before_provider_budget() {
    let f = Fixture::new();
    let mut core = f.core(0);
    for (actor, text) in [("pet", "你好"), ("main", "private-sentinel")] {
        assert!(
            core.admit(
                Character::Main,
                EventKind::Comment,
                scope(actor, "v"),
                text.into(),
                Duration::ZERO
            )
            .is_err()
        );
    }
    assert_eq!(core.status().model_requests, 0);
    assert_eq!(core.status().pending, 0);
}

#[test]
fn private_scope_never_becomes_a_public_speech_command_or_public_context() {
    let f = Fixture::new();
    let private = MemoryScope::new("main", "qq:owner", "viewer1").unwrap();
    MemoryStore::open(&f.0)
        .unwrap()
        .save_turn(&private, "private-sentinel", "私人回答")
        .unwrap();
    let mut core = f.core(0);
    assert!(matches!(
        core.admit(
            Character::Main,
            EventKind::Comment,
            private,
            "你好".into(),
            Duration::ZERO
        ),
        Err(CoreError::InvalidInput)
    ));
    assert_eq!(core.status().model_requests, 0);
    let request = start(&mut core, Character::Main, "viewer1", "公开消息");
    assert_eq!(request.messages.len(), 2);
}
#[test]
fn poisoned_history_is_excluded_but_persisted_rows_are_not_destroyed() {
    let f = Fixture::new();
    let mut memory = MemoryStore::open(&f.0).unwrap();
    memory
        .save_turn(&scope("main", "v"), "旧问题", "private-sentinel")
        .unwrap();
    memory
        .save_turn(&scope("main", "v"), "安全问题", "安全回答")
        .unwrap();
    let mut core = f.core(0);
    let request = start(&mut core, Character::Main, "v", "新问题");
    assert_eq!(request.messages.len(), 4);
    assert!(!format!("{:?}", request.messages).contains("private-sentinel"));
    assert_eq!(memory.count(&scope("main", "v")).unwrap(), 2);
}
#[test]
fn context_budget_removes_whole_old_pairs_without_deleting_memory() {
    let f = Fixture::new();
    let mut memory = MemoryStore::open(&f.0).unwrap();
    for prefix in ["old", "middle", "latest"] {
        memory
            .save_turn(
                &scope("main", "v"),
                &format!("{prefix}{}", "问".repeat(750)),
                &"答".repeat(750),
            )
            .unwrap();
    }
    let config = CoreConfig {
        max_context_chars: 4096,
        ..Default::default()
    };
    let mut core = ConversationCore::new(
        RuntimeConfig {
            min_input_interval: Duration::ZERO,
            ..Default::default()
        },
        config,
        ["主".into(), "副".into()],
        MemoryStore::open(&f.0).unwrap(),
        Policy,
    )
    .unwrap();
    let request = start(&mut core, Character::Main, "v", "新问题");
    assert_eq!(request.messages.len(), 6);
    let Message::User(first) = &request.messages[1] else {
        panic!()
    };
    assert!(first.starts_with("middle"));
    assert_eq!(memory.count(&scope("main", "v")).unwrap(), 3);
}
#[test]
fn cancelled_tool_result_cannot_start_another_model_request() {
    let f = Fixture::new();
    let mut core = f.core(0);
    let request = start(&mut core, Character::Main, "v", "切歌");
    let NextStep::Tool(tool) = core
        .accept_reply(
            request.id,
            ModelReply::Tool(ToolCall::new("skip", MusicAction::Skip).unwrap()),
        )
        .unwrap()
    else {
        panic!()
    };
    core.control(ControlAction::Estop).unwrap();
    assert!(matches!(
        core.accept_tool_result(tool.id, ToolOutcome::Skipped),
        Err(CoreError::Runtime(RuntimeError::StaleLease))
    ));
    assert_eq!(core.status().model_requests, 1);
    assert!(!core.status().inflight);
}
#[test]
fn duplicate_final_cannot_cancel_a_new_turn() {
    let f = Fixture::new();
    let mut core = f.core(0);
    let first = start(&mut core, Character::Main, "v", "问题1");
    core.accept_reply(first.id, final_reply("回答1")).unwrap();
    let second = start(&mut core, Character::Main, "v", "问题2");
    assert!(matches!(
        core.accept_reply(first.id, final_reply("重复回答")),
        Err(CoreError::UnexpectedReply)
    ));
    assert!(core.status().inflight);
    core.accept_reply(second.id, final_reply("回答2")).unwrap();
    assert_eq!(
        MemoryStore::open(&f.0)
            .unwrap()
            .count(&scope("main", "v"))
            .unwrap(),
        2
    );
}
#[test]
fn reused_tool_id_is_rejected_and_inflight_released() {
    let f = Fixture::new();
    let mut core = f.core(0);
    let first = start(&mut core, Character::Main, "v", "切歌");
    let NextStep::Tool(tool) = core
        .accept_reply(
            first.id,
            ModelReply::Tool(ToolCall::new("same", MusicAction::Skip).unwrap()),
        )
        .unwrap()
    else {
        panic!()
    };
    let second = core
        .accept_tool_result(tool.id, ToolOutcome::Skipped)
        .unwrap();
    assert!(matches!(
        core.accept_reply(
            second.id,
            ModelReply::Tool(ToolCall::new("same", MusicAction::Pause).unwrap())
        ),
        Err(CoreError::InvalidTool)
    ));
    assert!(!core.status().inflight);
}
#[test]
fn tool_round_limit_disables_tools_and_rejects_an_ignoring_provider() {
    let f = Fixture::new();
    let config = CoreConfig {
        max_tool_rounds: 1,
        ..Default::default()
    };
    let mut core = ConversationCore::new(
        RuntimeConfig {
            min_input_interval: Duration::ZERO,
            ..Default::default()
        },
        config,
        ["主".into(), "副".into()],
        MemoryStore::open(&f.0).unwrap(),
        Policy,
    )
    .unwrap();
    let first = start(&mut core, Character::Main, "v", "切歌");
    let NextStep::Tool(tool) = core
        .accept_reply(
            first.id,
            ModelReply::Tool(ToolCall::new("skip", MusicAction::Skip).unwrap()),
        )
        .unwrap()
    else {
        panic!()
    };
    let second = core
        .accept_tool_result(tool.id, ToolOutcome::Skipped)
        .unwrap();
    assert!(!second.music_tools);
    assert!(matches!(
        core.accept_reply(
            second.id,
            ModelReply::Tool(ToolCall::new("again", MusicAction::Skip).unwrap())
        ),
        Err(CoreError::ToolLimit)
    ));
}
#[test]
fn media_receipt_must_match_the_requested_action_and_failures_release_slot() {
    let f = Fixture::new();
    let mut core = f.core(0);
    let first = start(&mut core, Character::Main, "v", "切歌");
    let NextStep::Tool(tool) = core
        .accept_reply(
            first.id,
            ModelReply::Tool(ToolCall::new("skip", MusicAction::Skip).unwrap()),
        )
        .unwrap()
    else {
        panic!()
    };
    assert!(matches!(
        core.accept_tool_result(tool.id, ToolOutcome::Queued),
        Err(CoreError::InvalidTool)
    ));
    assert!(!core.status().inflight);
    let next = start(&mut core, Character::Main, "v", "慢工具");
    let NextStep::Tool(tool) = core
        .accept_reply(
            next.id,
            ModelReply::Tool(ToolCall::new("skip", MusicAction::Skip).unwrap()),
        )
        .unwrap()
    else {
        panic!()
    };
    core.fail_tool(tool.id).unwrap();
    assert!(!core.status().inflight);
}
#[test]
fn storage_failure_never_produces_a_speech_command_or_retry() {
    let f = Fixture::new();
    let mut core = f.core(0);
    let request = start(&mut core, Character::Main, "v", "问题");
    Connection::open(&f.0).unwrap().execute_batch("CREATE TRIGGER deny_turn BEFORE INSERT ON conversation_turns BEGIN SELECT RAISE(IGNORE); END;").unwrap();
    assert!(matches!(
        core.accept_reply(request.id, final_reply("回答")),
        Err(CoreError::Memory(_))
    ));
    assert_eq!(core.status().model_requests, 1);
    assert!(!core.status().inflight);
    assert_eq!(
        MemoryStore::open(&f.0)
            .unwrap()
            .count(&scope("main", "v"))
            .unwrap(),
        0
    );
}
#[test]
fn oversized_tool_query_context_is_rejected_before_executing_the_side_effect() {
    let f = Fixture::new();
    let config = CoreConfig {
        max_context_chars: 4096,
        ..Default::default()
    };
    let mut core = ConversationCore::new(
        RuntimeConfig {
            min_input_interval: Duration::ZERO,
            ..Default::default()
        },
        config,
        ["主".repeat(3900), "副".into()],
        MemoryStore::open(&f.0).unwrap(),
        Policy,
    )
    .unwrap();
    let first = start(&mut core, Character::Main, "v", "点歌");
    assert!(matches!(
        core.accept_reply(
            first.id,
            ModelReply::Tool(
                ToolCall::new(
                    "play",
                    MusicAction::Play {
                        query: "歌".repeat(200)
                    }
                )
                .unwrap()
            )
        ),
        Err(CoreError::ContextTooLarge)
    ));
    assert!(!core.status().inflight);
}

#[test]
fn unsupported_media_capabilities_are_not_authorized_by_model_text() {
    let f = Fixture::new();
    let mut core = f.core(0);
    let request = start(&mut core, Character::Main, "v", "暂停音乐");
    assert!(!request.music_actions.contains(&MusicTool::Pause));
    assert!(matches!(
        core.accept_reply(
            request.id,
            ModelReply::Tool(ToolCall::new("pause", MusicAction::Pause).unwrap())
        ),
        Err(CoreError::InvalidTool)
    ));
    assert!(!core.status().inflight);
}

#[test]
fn real_rust_policy_protects_the_complete_memory_and_speech_boundary() {
    let f = Fixture::new();
    let library: serde_json::Value =
        serde_json::from_str(include_str!("../../../configs/broadcast_rules.json")).unwrap();
    let policy = deepseek_broadcaster_core::guard::Policy::from_json(&library, None);
    assert!(policy.ready());
    let mut core = ConversationCore::new(
        RuntimeConfig {
            min_input_interval: Duration::ZERO,
            ..Default::default()
        },
        CoreConfig::default(),
        ["大鲸鱼爱白米饭".into(), "小鲸鱼喜欢探索".into()],
        MemoryStore::open(&f.0).unwrap(),
        policy,
    )
    .unwrap();
    core.admit(
        Character::Main,
        EventKind::Comment,
        scope("main", "viewer1"),
        "你好".into(),
        Duration::ZERO,
    )
    .unwrap();
    let first = core.start_next(Duration::ZERO).unwrap();
    assert!(matches!(
        core.accept_reply(first.id, final_reply("DEEPSEEK\u{200b}—ＣＨＡＮ")),
        Err(CoreError::ContentRejected)
    ));
    assert_eq!(
        MemoryStore::open(&f.0)
            .unwrap()
            .count(&scope("main", "viewer1"))
            .unwrap(),
        0
    );
    core.admit(
        Character::Main,
        EventKind::Comment,
        scope("main", "viewer1"),
        "继续看游戏".into(),
        Duration::ZERO,
    )
    .unwrap();
    let next = core.start_next(Duration::ZERO).unwrap();
    assert_eq!(next.messages.len(), 2);
    assert!(matches!(
        core.accept_reply(next.id, final_reply("我们继续玩深空当铺吧。")),
        Ok(NextStep::Completed(_))
    ));
    assert_eq!(
        MemoryStore::open(&f.0)
            .unwrap()
            .count(&scope("main", "viewer1"))
            .unwrap(),
        1
    );
}

#[test]
fn rust_core_automatically_extracts_and_recalls_a_preference_outside_the_recent_window() {
    let f = Fixture::new();
    deepseek_broadcaster_core::knowledge::install_schema(&f.0).unwrap();
    let engine = deepseek_broadcaster_core::extraction::MemoryEngine::new(
        deepseek_broadcaster_core::knowledge::LongTermStore::open_existing(&f.0).unwrap(),
    );
    let mut core = ConversationCore::new(
        RuntimeConfig {
            min_input_interval: Duration::ZERO,
            ..Default::default()
        },
        CoreConfig {
            history_turns: 1,
            ..Default::default()
        },
        ["主".into(), "副".into()],
        MemoryStore::open(&f.0).unwrap(),
        Policy,
    )
    .unwrap();
    core.attach_memory_engine(engine).unwrap();
    let first = start(&mut core, Character::Main, "v", "我爱吃白米饭。");
    let NextStep::Completed(done) = core
        .accept_reply(first.id, final_reply("记住啦。"))
        .unwrap()
    else {
        panic!()
    };
    assert_eq!(
        done.memory_update,
        deepseek_broadcaster_core::extraction::MemoryUpdate::Updated { nodes: 1 }
    );
    let mut memory = MemoryStore::open(&f.0).unwrap();
    for i in 0..60 {
        memory
            .save_turn(&scope("main", "v"), &format!("无关问题{i}"), "无关回答")
            .unwrap();
    }
    let next = start(&mut core, Character::Main, "v", "你记得我爱吃什么吗");
    assert!(next.messages.iter().any(
        |message| matches!(message,Message::User(text) if text.contains("观众明确自述：喜欢白米饭"))
    ));
    assert!(
        !next
            .messages
            .contains(&Message::Assistant("记住啦。".into()))
    );
    core.fail_model(next.id).unwrap();
    let pet = start(&mut core, Character::Pet, "v", "你记得吗");
    assert!(!format!("{:?}", pet.messages).contains("白米饭"));
}
#[test]
fn derived_memory_failure_keeps_original_turn_and_is_reported_separately() {
    let f = Fixture::new();
    deepseek_broadcaster_core::knowledge::install_schema(&f.0).unwrap();
    let mut core = f.core(0);
    core.attach_memory_engine(deepseek_broadcaster_core::extraction::MemoryEngine::new(
        deepseek_broadcaster_core::knowledge::LongTermStore::open_existing(&f.0).unwrap(),
    ))
    .unwrap();
    let first = start(&mut core, Character::Main, "v", "我喜欢白米饭");
    Connection::open(&f.0).unwrap().execute_batch("CREATE TRIGGER deny_memory BEFORE INSERT ON memory_nodes BEGIN SELECT RAISE(ABORT,'synthetic'); END;").unwrap();
    let NextStep::Completed(done) = core.accept_reply(first.id, final_reply("好。")).unwrap()
    else {
        panic!()
    };
    assert_eq!(
        done.memory_update,
        deepseek_broadcaster_core::extraction::MemoryUpdate::Failed
    );
    assert_eq!(
        MemoryStore::open(&f.0)
            .unwrap()
            .count(&scope("main", "v"))
            .unwrap(),
        1
    );
    assert_eq!(core.status().model_requests, 1);
}
