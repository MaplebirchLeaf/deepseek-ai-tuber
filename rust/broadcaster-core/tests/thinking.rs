//! DeepSeek protocol fixtures only: no provider, media or real-user database I/O.
use deepseek_broadcaster_core::completion;
use deepseek_broadcaster_core::conversation::*;
use deepseek_broadcaster_core::memory::{MemoryScope, MemoryStore};
use deepseek_broadcaster_core::runtime::{Character, EventKind, RuntimeConfig};
use deepseek_broadcaster_core::thinking::{
    TaskKind, ThinkingLevel, ThinkingPolicy, ThinkingSession,
};
use rusqlite::Connection;
use serde_json::{Value, json};
use std::path::PathBuf;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

struct Allow;
impl ContentPolicy for Allow {
    fn permits(&self, _: &str) -> bool {
        true
    }
}
struct Fixture(PathBuf);
impl Fixture {
    fn new() -> Self {
        let stamp = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let folder =
            std::env::temp_dir().join(format!("thinking-codec-{}-{stamp}", std::process::id()));
        std::fs::create_dir(&folder).unwrap();
        let path = folder.join("history.db");
        Connection::open(&path).unwrap().execute_batch("CREATE TABLE conversation_turns(id INTEGER PRIMARY KEY AUTOINCREMENT,
            character_id TEXT NOT NULL,channel TEXT NOT NULL,session_id TEXT NOT NULL,question TEXT NOT NULL,
            answer TEXT NOT NULL,created_at REAL NOT NULL);").unwrap();
        Self(path)
    }
    fn core(&self) -> ConversationCore<Allow> {
        ConversationCore::new(
            RuntimeConfig {
                min_input_interval: Duration::ZERO,
                ..Default::default()
            },
            CoreConfig {
                max_tool_rounds: 8,
                ..Default::default()
            },
            ["大鲸鱼人设".into(), "小鲸鱼人设".into()],
            MemoryStore::open(&self.0).unwrap(),
            Allow,
        )
        .unwrap()
    }
}
impl Drop for Fixture {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(self.0.parent().unwrap());
    }
}
fn scope() -> MemoryScope {
    MemoryScope::new("main", "live", "viewer").unwrap()
}
fn start(core: &mut ConversationCore<Allow>, text: &str) -> ModelRequest {
    core.admit(
        Character::Main,
        EventKind::Comment,
        scope(),
        text.into(),
        Duration::ZERO,
    )
    .unwrap();
    core.start_next(Duration::ZERO).unwrap()
}
fn tool(id: &str, reasoning: Value, preface: Value) -> Value {
    json!({"choices":[{"index":0,"finish_reason":"tool_calls","message":{"role":"assistant",
        "content":preface,"reasoning_content":reasoning,"tool_calls":[{"id":id,"type":"function",
            "function":{"name":"music_skip","arguments":"{}"}}]}}]})
}
fn final_reply(text: &str) -> Value {
    json!({"choices":[{"index":0,"finish_reason":"stop","message":{"role":"assistant",
        "content":text,"reasoning_content":"PRIVATE-FINAL-REASONING"}}]})
}
fn advance(
    core: &mut ConversationCore<Allow>,
    request: &ModelRequest,
    reply: ModelReply,
) -> ModelRequest {
    let tool = match core.accept_reply(request.id, reply).unwrap() {
        NextStep::Tool(tool) => tool,
        _ => panic!("expected tool"),
    };
    core.accept_tool_result(tool.id, ToolOutcome::Skipped)
        .unwrap()
}

#[test]
fn task_policy_defaults_are_explicit_and_max_requires_an_explicit_choice() {
    let policy = ThinkingPolicy::default();
    assert_eq!(policy.level(TaskKind::Chat), ThinkingLevel::Off);
    assert_eq!(policy.level(TaskKind::GamePlanning), ThinkingLevel::High);
    assert_eq!(
        policy.level(TaskKind::MemoryExtraction),
        ThinkingLevel::High
    );
    let policy = ThinkingPolicy {
        game_planning: ThinkingLevel::Max,
        ..Default::default()
    };
    assert_eq!(policy.level(TaskKind::GamePlanning), ThinkingLevel::Max);
}

#[test]
fn deepseek_fields_do_not_change_generic_codec_or_provider_model_configuration() {
    let fixture = Fixture::new();
    for (level, kind, effort) in [
        (ThinkingLevel::Off, "disabled", "none"),
        (ThinkingLevel::Low, "enabled", "low"),
        (ThinkingLevel::High, "enabled", "high"),
        (ThinkingLevel::Max, "enabled", "max"),
    ] {
        let mut core = fixture.core();
        let request = start(&mut core, "你好");
        let generic = completion::encode_request(&request);
        let mut session = ThinkingSession::new(&request, level).unwrap();
        let body = session.encode_request(&request).unwrap();
        assert_eq!(body["thinking"]["type"], kind);
        assert_eq!(body["reasoning_effort"], effort);
        assert!(body.get("tool_choice").is_none() && body.get("parallel_tool_calls").is_none());
        assert!(
            body.get("model").is_none()
                && body.get("api_key").is_none()
                && body.get("base_url").is_none()
        );
        assert!(generic.get("thinking").is_none() && generic.get("reasoning_effort").is_none());
        assert_eq!(generic["tool_choice"], "auto");
    }
}

#[test]
fn old_archive_and_recalled_background_are_user_data_not_fabricated_provider_thoughts() {
    let fixture = Fixture::new();
    MemoryStore::open(&fixture.0)
        .unwrap()
        .save_turn(&scope(), "旧问题", "旧回答")
        .unwrap();
    let mut core = fixture.core();
    let mut request = start(&mut core, "当前问题");
    request
        .messages
        .insert(1, Message::User("此前确认的观众记忆资料：喜欢米饭".into()));
    let mut session = ThinkingSession::new(&request, ThinkingLevel::High).unwrap();
    let body = session.encode_request(&request).unwrap();
    let messages = body["messages"].as_array().unwrap();
    assert_eq!(messages.len(), 3);
    assert_eq!(messages[0]["role"], "system");
    assert_eq!(messages[1]["role"], "user");
    assert_eq!(messages[2]["content"], "当前问题");
    let archive = messages[1]["content"].as_str().unwrap();
    assert!(
        archive.contains("历史档案数据")
            && archive.contains("旧问题")
            && archive.contains("旧回答")
            && archive.contains("喜欢米饭")
    );
    assert!(
        !messages
            .iter()
            .any(|message| message["role"] == "assistant")
    );
    assert!(!body.to_string().contains("reasoning_content"));
}

#[test]
fn current_tool_reasoning_and_preface_round_trip_privately_and_only_final_text_persists() {
    let fixture = Fixture::new();
    let mut core = fixture.core();
    let request = start(&mut core, "切首歌");
    let mut session = ThinkingSession::new(&request, ThinkingLevel::High).unwrap();
    session.encode_request(&request).unwrap();
    let response = tool(
        "call-1",
        json!("PRIVATE-REASONING"),
        json!("PRIVATE-PREFACE"),
    );
    assert!(completion::parse_completion(&response).is_err());
    let reply = session.parse_completion(request.id, &response).unwrap();
    let next = advance(&mut core, &request, reply);
    let body = session.encode_request(&next).unwrap();
    let assistant = body["messages"]
        .as_array()
        .unwrap()
        .iter()
        .find(|message| message["role"] == "assistant")
        .unwrap();
    assert_eq!(assistant["reasoning_content"], "PRIVATE-REASONING");
    assert_eq!(assistant["content"], "PRIVATE-PREFACE");
    assert_eq!(assistant["tool_calls"][0]["id"], "call-1");
    assert!(
        !completion::encode_request(&next)
            .to_string()
            .contains("PRIVATE-")
    );
    let reply = session
        .parse_completion(next.id, &final_reply("切好啦。"))
        .unwrap();
    assert!(!session.is_active() && session.cached_trace_chars() == 0);
    let completed = match core.accept_reply(next.id, reply).unwrap() {
        NextStep::Completed(turn) => turn,
        _ => panic!("expected final"),
    };
    assert_eq!(completed.speech.text, "切好啦。");
    let history = MemoryStore::open(&fixture.0)
        .unwrap()
        .history(&scope(), 50)
        .unwrap();
    assert_eq!(history.len(), 1);
    assert_eq!(history[0].answer, "切好啦。");
    assert!(!format!("{}{}", history[0].question, history[0].answer).contains("PRIVATE-"));
}

#[test]
fn cancel_and_cross_turn_reuse_clear_all_private_cache() {
    let fixture = Fixture::new();
    let mut core = fixture.core();
    let first = start(&mut core, "第一轮");
    let mut session = ThinkingSession::new(&first, ThinkingLevel::High).unwrap();
    session.encode_request(&first).unwrap();
    session
        .parse_completion(
            first.id,
            &tool("call-1", json!("PRIVATE-REASONING"), Value::Null),
        )
        .unwrap();
    assert!(session.cached_trace_chars() > 0);
    session.cancel();
    assert!(!session.is_active() && session.cached_trace_chars() == 0);
    assert!(
        session
            .parse_completion(first.id, &final_reply("旧回复"))
            .is_err()
    );
    let mut other_core = fixture.core();
    let other = start(&mut other_core, "另一轮");
    let mut session = ThinkingSession::new(&first, ThinkingLevel::High).unwrap();
    session.encode_request(&first).unwrap();
    assert!(
        session
            .parse_completion(other.id, &final_reply("不能串回合"))
            .is_err()
    );
    assert!(!session.is_active());
}

#[test]
fn duplicate_responses_and_missing_current_turn_traces_are_refused() {
    let fixture = Fixture::new();
    let mut core = fixture.core();
    let request = start(&mut core, "工具");
    let mut session = ThinkingSession::new(&request, ThinkingLevel::High).unwrap();
    session.encode_request(&request).unwrap();
    let response = tool("call-1", json!("reasoning"), Value::Null);
    let reply = session.parse_completion(request.id, &response).unwrap();
    assert!(session.parse_completion(request.id, &response).is_err());
    assert_eq!(session.cached_trace_chars(), 0);
    let next = advance(&mut core, &request, reply);
    assert!(ThinkingSession::new(&next, ThinkingLevel::High).is_err());
    let mut session = ThinkingSession::new(&request, ThinkingLevel::High).unwrap();
    session.encode_request(&request).unwrap();
    let reply = session.parse_completion(request.id, &response).unwrap();
    let mut other_core = fixture.core();
    let other = start(&mut other_core, "不同输入");
    assert!(session.encode_request(&other).is_err());
    drop(reply);
}

#[test]
fn thinking_tool_messages_require_an_explicit_string_reasoning_field_and_valid_schema() {
    let fixture = Fixture::new();
    let mut cases = vec![
        tool("call-1", Value::Null, Value::Null),
        tool("call-1", json!(3), Value::Null),
        tool("call-1", json!("x".repeat(65_537)), Value::Null),
        tool("call-1", json!("bad\0reasoning"), Value::Null),
        tool("call-1", json!("reasoning"), json!("x".repeat(4001))),
    ];
    let mut missing = tool("call-1", Value::Null, Value::Null);
    missing["choices"][0]["message"]
        .as_object_mut()
        .unwrap()
        .remove("reasoning_content");
    cases.push(missing);
    let mut bad = tool("call-1", json!("reasoning"), json!("private preface"));
    bad["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"] =
        json!(r#"{"shell":"forbidden"}"#);
    cases.push(bad);
    let mut incomplete = tool("call-1", json!("reasoning"), Value::Null);
    incomplete["choices"][0]["finish_reason"] = json!("length");
    cases.push(incomplete);
    for response in cases {
        let mut core = fixture.core();
        let request = start(&mut core, "测试");
        let mut session = ThinkingSession::new(&request, ThinkingLevel::High).unwrap();
        session.encode_request(&request).unwrap();
        let error = match session.parse_completion(request.id, &response) {
            Err(error) => error,
            Ok(_) => panic!("accepted invalid thinking reply"),
        };
        assert!(!format!("{error:?} {error}").contains("private preface"));
        assert!(!session.is_active() && session.cached_trace_chars() == 0);
    }
}

#[test]
fn explicit_empty_tool_reasoning_is_preserved_without_inventing_a_trace() {
    let fixture = Fixture::new();
    let mut core = fixture.core();
    let request = start(&mut core, "测试");
    let mut session = ThinkingSession::new(&request, ThinkingLevel::High).unwrap();
    session.encode_request(&request).unwrap();
    let reply = session
        .parse_completion(request.id, &tool("call-1", json!(""), Value::Null))
        .unwrap();
    let next = advance(&mut core, &request, reply);
    let body = session.encode_request(&next).unwrap();
    assert_eq!(body["messages"][2]["reasoning_content"], "");
}

#[test]
fn cache_limit_is_bounded_across_tool_rounds() {
    let fixture = Fixture::new();
    let mut core = fixture.core();
    let mut request = start(&mut core, "多轮");
    let mut session = ThinkingSession::new(&request, ThinkingLevel::High).unwrap();
    for round in 0..4 {
        session.encode_request(&request).unwrap();
        let reply = session
            .parse_completion(
                request.id,
                &tool(
                    &format!("call-{round}"),
                    json!("r".repeat(65_536)),
                    Value::Null,
                ),
            )
            .unwrap();
        request = advance(&mut core, &request, reply);
    }
    session.encode_request(&request).unwrap();
    assert!(
        session
            .parse_completion(request.id, &tool("overflow", json!("more"), Value::Null))
            .is_err()
    );
    assert!(!session.is_active() && session.cached_trace_chars() == 0);
}

#[test]
fn disabled_thinking_does_not_invent_missing_tool_reasoning() {
    let fixture = Fixture::new();
    let mut core = fixture.core();
    let request = start(&mut core, "切歌");
    let mut session = ThinkingSession::new(&request, ThinkingLevel::Off).unwrap();
    session.encode_request(&request).unwrap();
    let mut response = tool("call-1", Value::Null, Value::Null);
    response["choices"][0]["message"]
        .as_object_mut()
        .unwrap()
        .remove("reasoning_content");
    let reply = session.parse_completion(request.id, &response).unwrap();
    let next = advance(&mut core, &request, reply);
    let body = session.encode_request(&next).unwrap();
    assert_eq!(body["thinking"]["type"], "disabled");
    assert!(body["messages"][2].get("reasoning_content").is_none());
}

#[test]
fn current_tool_tail_identity_cannot_be_rewritten_or_attached_to_other_actions() {
    let fixture = Fixture::new();
    for changed in 0..3 {
        let mut core = fixture.core();
        let request = start(&mut core, "测试");
        let mut session = ThinkingSession::new(&request, ThinkingLevel::High).unwrap();
        session.encode_request(&request).unwrap();
        let reply = session
            .parse_completion(
                request.id,
                &tool("call-1", json!("PRIVATE-TRACE"), Value::Null),
            )
            .unwrap();
        let mut next = advance(&mut core, &request, reply);
        let index = next.messages.len() - 2;
        match changed {
            0 => {
                next.messages[index] = Message::ToolCall {
                    id: "wrong-id".into(),
                    action: MusicAction::Skip,
                }
            }
            1 => {
                next.messages[index] = Message::ToolCall {
                    id: "call-1".into(),
                    action: MusicAction::Pause,
                }
            }
            _ => {
                next.messages[index + 1] = Message::ToolResult {
                    id: "wrong-id".into(),
                    outcome: ToolOutcome::Skipped,
                }
            }
        }
        assert!(session.encode_request(&next).is_err());
        assert!(!session.is_active() && session.cached_trace_chars() == 0);
    }
}

#[test]
fn unadvertised_and_duplicate_tools_are_not_cached_for_a_later_request() {
    let fixture = Fixture::new();
    for master in [false, true] {
        let mut core = fixture.core();
        let mut request = start(&mut core, "测试");
        request.music_tools = master;
        request
            .music_actions
            .retain(|action| *action != MusicTool::Skip);
        let mut session = ThinkingSession::new(&request, ThinkingLevel::High).unwrap();
        session.encode_request(&request).unwrap();
        assert!(
            session
                .parse_completion(
                    request.id,
                    &tool("call-1", json!("PRIVATE-TRACE"), Value::Null)
                )
                .is_err()
        );
        assert!(!session.is_active() && session.cached_trace_chars() == 0);
    }
    let mut core = fixture.core();
    let request = start(&mut core, "测试");
    let mut session = ThinkingSession::new(&request, ThinkingLevel::High).unwrap();
    session.encode_request(&request).unwrap();
    let reply = session
        .parse_completion(request.id, &tool("call-1", json!("first"), Value::Null))
        .unwrap();
    let next = advance(&mut core, &request, reply);
    session.encode_request(&next).unwrap();
    assert!(
        session
            .parse_completion(next.id, &tool("call-1", json!("duplicate"), Value::Null))
            .is_err()
    );
    assert!(!session.is_active() && session.cached_trace_chars() == 0);
}
