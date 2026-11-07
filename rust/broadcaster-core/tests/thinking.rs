//! DeepSeek protocol fixtures only: no provider, media or real-user database I/O.
use deepseek_broadcaster_core::completion;
use deepseek_broadcaster_core::conversation::*;
use deepseek_broadcaster_core::memory::{MemoryScope, MemoryStore};
use deepseek_broadcaster_core::runtime::{Character, EventKind, RuntimeConfig};
use deepseek_broadcaster_core::thinking::{
    TaskKind, ThinkingError, ThinkingLevel, ThinkingPolicy, ThinkingSession,
    recoverable_empty_final, recoverable_initial_invalid_tool_reply, rejection_diagnostic,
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

#[test]
fn pet_stage_tool_keeps_private_thinking_out_of_final_speech_and_cannot_repeat() {
    let fixture = Fixture::new();
    let mut core = fixture.core();
    core.admit(
        Character::Pet,
        EventKind::Comment,
        MemoryScope::new("pet", "live", "viewer").unwrap(),
        "自拍一下吧".into(),
        Duration::ZERO,
    )
    .unwrap();
    let request = core.start_next(Duration::ZERO).unwrap();
    assert!(request.stage_tools);
    let mut session = ThinkingSession::new(&request, ThinkingLevel::High).unwrap();
    let body = session.encode_request(&request).unwrap();
    assert!(
        body["tools"]
            .as_array()
            .unwrap()
            .iter()
            .any(|tool| tool["function"]["name"] == "stage_perform")
    );
    let response = json!({"choices":[{"index":0,"finish_reason":"tool_calls","message":{
        "role":"assistant","content":null,"reasoning_content":"PRIVATE_STAGE_REASONING",
        "tool_calls":[{"id":"stage-1","type":"function","function":{"name":"stage_perform","arguments":"{\"name\":\"selfie\"}"}}]}}]});
    let reply = session.parse_completion(request.id, &response).unwrap();
    let NextStep::Tool(tool) = core.accept_reply(request.id, reply).unwrap() else {
        panic!("expected tool")
    };
    let follow = core.accept_tool_result(tool.id, ToolOutcome::Sent).unwrap();
    let next = session.encode_request(&follow).unwrap();
    assert!(
        !next["tools"]
            .as_array()
            .unwrap()
            .iter()
            .any(|tool| tool["function"]["name"] == "stage_perform")
    );
    assert!(
        matches!(session.parse_completion(follow.id, &final_reply("靠近一点，一起入镜。")), Ok(ModelReply::Final(text)) if text == "靠近一点，一起入镜。")
    );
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
fn rejection_diagnostics_use_only_fixed_codes_and_finish_categories() {
    for (reason, expected) in [
        (json!("stop"), "stop"),
        (json!("tool_calls"), "tool_calls"),
        (json!("length"), "length"),
        (json!("content_filter"), "content_filter"),
        (json!("function_call"), "function_call"),
        (json!("PRIVATE_UNKNOWN_FINISH"), "other"),
        (json!({"PRIVATE":"SECRET"}), "invalid"),
        (Value::Null, "missing"),
    ] {
        let response = json!({"choices":[{"finish_reason":reason,"message":{"content":"PRIVATE_RESPONSE","reasoning_content":"PRIVATE_CHAIN"}}],"PRIVATE":"SECRET"});
        let diagnostic = rejection_diagnostic(ThinkingError::InvalidReasoning, &response);
        assert_eq!(
            diagnostic,
            json!({"schema_version":2,"code":"thinking_invalid_reasoning","finish_reason":expected,
                "message":{"object":true,"role":"other","content_type":"string","content_blank":false,"content_invalid_controls":false,"tool_calls_present":false,"tool_calls_count":null,"tool_calls_count_capped":false},
                "usage":{"prompt_tokens":null,"completion_tokens":null,"reasoning_tokens":null}})
        );
        assert!(!diagnostic.to_string().contains("PRIVATE"));
    }
    for response in [json!({}), json!({"choices":[]}), json!({"choices":[{},{}]})] {
        assert_eq!(
            rejection_diagnostic(
                ThinkingError::Codec(completion::CodecError::InvalidChoice),
                &response
            )["finish_reason"],
            "invalid_choices"
        );
    }
    assert_ne!(
        ThinkingError::InvalidReasoning.code(),
        ThinkingError::InvalidPreface.code()
    );
    assert_ne!(
        ThinkingError::UnauthorizedTool.code(),
        ThinkingError::Codec(completion::CodecError::UnknownTool).code()
    );
}

#[test]
fn rejection_shape_reports_final_message_predicates_without_copying_any_provider_text() {
    for (content, content_type, blank, controls) in [
        (None, "missing", Value::Null, Value::Null),
        (Some(Value::Null), "null", Value::Null, Value::Null),
        (Some(json!(" \n\t")), "string", json!(true), json!(false)),
        (
            Some(json!("PRIVATE_TEXT\n")),
            "string",
            json!(false),
            json!(false),
        ),
        (
            Some(json!("PRIVATE_TEXT\0")),
            "string",
            json!(false),
            json!(true),
        ),
        (
            Some(json!([{"PRIVATE":"SECRET"}])),
            "array",
            Value::Null,
            Value::Null,
        ),
        (
            Some(json!({"PRIVATE":"SECRET"})),
            "other",
            Value::Null,
            Value::Null,
        ),
        (Some(json!(true)), "other", Value::Null, Value::Null),
    ] {
        let mut message = json!({"role":"assistant","reasoning_content":"PRIVATE_CHAIN","tool_calls":[{"PRIVATE":"SECRET"}]});
        if let Some(content) = content {
            message["content"] = content;
        }
        let response = json!({"choices":[{"finish_reason":"stop","message":message}],"usage":{"prompt_tokens":123,"completion_tokens":8192,"completion_tokens_details":{"reasoning_tokens":99}}});
        let diagnostic = rejection_diagnostic(
            ThinkingError::Codec(completion::CodecError::InvalidMessage),
            &response,
        );
        assert_eq!(diagnostic["schema_version"], 2);
        assert_eq!(
            diagnostic["message"],
            json!({"object":true,"role":"assistant","content_type":content_type,"content_blank":blank,"content_invalid_controls":controls,"tool_calls_present":true,"tool_calls_count":1,"tool_calls_count_capped":false})
        );
        assert_eq!(
            diagnostic["usage"],
            json!({"prompt_tokens":123,"completion_tokens":8192,"reasoning_tokens":99})
        );
        assert_eq!(diagnostic.as_object().unwrap().len(), 5);
        assert!(!diagnostic.to_string().contains("PRIVATE"));
    }
    let response = json!({"choices":[{"finish_reason":"stop","message":{"role":"PRIVATE_ROLE","content":"","tool_calls":vec![Value::Null;33]}}],"usage":{"prompt_tokens":true,"completion_tokens":1.5,"completion_tokens_details":{"reasoning_tokens":10_000_001}}});
    let diagnostic = rejection_diagnostic(
        ThinkingError::Codec(completion::CodecError::InvalidMessage),
        &response,
    );
    assert_eq!(diagnostic["message"]["role"], "other");
    assert_eq!(diagnostic["message"]["tool_calls_count"], 32);
    assert_eq!(diagnostic["message"]["tool_calls_count_capped"], true);
    assert_eq!(
        diagnostic["usage"],
        json!({"prompt_tokens":null,"completion_tokens":null,"reasoning_tokens":null})
    );
    assert!(!diagnostic.to_string().contains("PRIVATE"));
    for message in [Value::Null, json!("PRIVATE_MESSAGE"), json!([])] {
        let diagnostic = rejection_diagnostic(
            ThinkingError::Codec(completion::CodecError::InvalidMessage),
            &json!({"choices":[{"finish_reason":"stop","message":message}]}),
        );
        assert_eq!(diagnostic["message"]["object"], false);
        assert_eq!(diagnostic["message"]["content_type"], "missing");
        assert_eq!(diagnostic["message"]["tool_calls_count"], Value::Null);
        assert_eq!(
            diagnostic["usage"],
            json!({"prompt_tokens":null,"completion_tokens":null,"reasoning_tokens":null})
        );
    }
}

#[test]
fn only_an_empty_assistant_final_without_tools_refusal_or_unsafe_controls_is_recoverable() {
    let error = ThinkingError::Codec(completion::CodecError::InvalidMessage);
    for content in [Value::Null, json!(""), json!(" \n\t")] {
        let base = json!({"choices":[{"index":0,"finish_reason":"stop","message":{"role":"assistant","content":content}}]});
        assert!(recoverable_empty_final(error, &base));
        for (key, value) in [
            ("role", json!("other")),
            ("content", json!([])),
            ("content", json!("\0")),
            ("content", json!("真实非空文本")),
            ("refusal", json!(false)),
            ("function_call", json!({})),
            ("tool_calls", json!([{}])),
        ] {
            let mut response = base.clone();
            response["choices"][0]["message"][key] = value;
            assert!(!recoverable_empty_final(error, &response), "{key}");
        }
        let mut response = base.clone();
        response["choices"][0]["finish_reason"] = json!("length");
        assert!(!recoverable_empty_final(error, &response));
        assert!(!recoverable_empty_final(
            ThinkingError::InvalidReasoning,
            &base
        ));
    }
}

#[test]
fn indexed_single_tool_reply_keeps_authority_and_private_trace_boundaries() {
    for level in [ThinkingLevel::Off, ThinkingLevel::High] {
        let fixture = Fixture::new();
        let mut core = fixture.core();
        let request = start(&mut core, "切换音乐");
        let mut response = tool(
            "call-indexed",
            json!("PRIVATE-TRACE"),
            json!("PRIVATE-PREFACE"),
        );
        response["choices"][0]["message"]["tool_calls"][0]["index"] = json!(0);
        assert!(completion::parse_completion(&response).is_err());
        let mut session = ThinkingSession::new(&request, level).unwrap();
        session.encode_request(&request).unwrap();
        let reply = session.parse_completion(request.id, &response).unwrap();
        let followup = advance(&mut core, &request, reply);
        let body = session.encode_request(&followup).unwrap();
        let message = &body["messages"][body["messages"].as_array().unwrap().len() - 2];
        assert_eq!(message["tool_calls"][0]["id"], "call-indexed");
        assert!(message["tool_calls"][0].get("index").is_none());
        assert!(
            matches!(session.parse_completion(followup.id, &final_reply("换好啦。")), Ok(ModelReply::Final(text)) if text == "换好啦。")
        );
        let db = Connection::open(&fixture.0).unwrap();
        assert_eq!(
            db.query_row("SELECT COUNT(*) FROM conversation_turns", [], |r| r
                .get::<_, i64>(0))
                .unwrap(),
            0
        );
    }
}

#[test]
fn indexed_tool_metadata_does_not_expand_shape_or_authority() {
    let fixture = Fixture::new();
    let mut core = fixture.core();
    let request = start(&mut core, "切换音乐");
    for index in [json!(1), json!(-1), json!("0"), Value::Null] {
        let mut response = tool("call-invalid", Value::Null, Value::Null);
        response["choices"][0]["message"]["tool_calls"][0]["index"] = index;
        let mut session = ThinkingSession::new(&request, ThinkingLevel::Off).unwrap();
        session.encode_request(&request).unwrap();
        assert!(session.parse_completion(request.id, &response).is_err());
    }
    let mut response = tool("call-indexed", Value::Null, Value::Null);
    response["choices"][0]["message"]["tool_calls"][0]["index"] = json!(0);
    let mut disabled = request.clone();
    disabled.music_tools = false;
    let mut session = ThinkingSession::new(&disabled, ThinkingLevel::Off).unwrap();
    session.encode_request(&disabled).unwrap();
    assert_eq!(
        session.parse_completion(disabled.id, &response).err(),
        Some(ThinkingError::UnauthorizedTool)
    );
    response["choices"][0]["message"]["tool_calls"][0]["extra"] = json!("PRIVATE-METADATA");
    let mut session = ThinkingSession::new(&request, ThinkingLevel::Off).unwrap();
    session.encode_request(&request).unwrap();
    assert!(session.parse_completion(request.id, &response).is_err());
}

#[test]
fn malformed_initial_tool_recovery_requires_current_authority_and_bounded_safe_shape() {
    let fixture = Fixture::new();
    let mut core = fixture.core();
    let request = start(&mut core, "测试格式异常");
    let mut response = tool("call-1", Value::Null, Value::Null);
    response["choices"][0]["message"]["tool_calls"][0]["index"] = json!(1);
    let error = ThinkingError::Codec(completion::CodecError::InvalidToolCall);
    let mut session = ThinkingSession::new(&request, ThinkingLevel::Off).unwrap();
    session.encode_request(&request).unwrap();
    assert_eq!(
        session.parse_completion(request.id, &response).err(),
        Some(error)
    );
    assert!(recoverable_initial_invalid_tool_reply(
        &request, error, &response
    ));
    for (pointer, value) in [
        ("/choices/0/finish_reason", json!("length")),
        ("/choices/0/message/role", json!("tool")),
        ("/choices/0/message/content", json!([])),
        ("/choices/0/message/content", json!("x".repeat(4001))),
        ("/choices/0/message/content", json!("\0")),
        (
            "/choices/0/message/tool_calls/0/function/name",
            json!("shell"),
        ),
        (
            "/choices/0/message/tool_calls/0/function/name",
            json!("music_pause"),
        ),
        (
            "/choices/0/message/tool_calls/0/function/arguments",
            json!("x".repeat(4097)),
        ),
        (
            "/choices/0/message/tool_calls/0/function/arguments",
            json!("{broken"),
        ),
        ("/choices/0/message/tool_calls/0/id", json!("x".repeat(97))),
        ("/choices/0/message/tool_calls/0/index", json!("PRIVATE")),
    ] {
        let mut invalid = response.clone();
        *invalid.pointer_mut(pointer).unwrap() = value;
        assert!(
            !recoverable_initial_invalid_tool_reply(&request, error, &invalid),
            "{pointer}"
        );
    }
    for key in ["refusal", "function_call"] {
        let mut invalid = response.clone();
        invalid["choices"][0]["message"][key] = json!({});
        assert!(!recoverable_initial_invalid_tool_reply(
            &request, error, &invalid
        ));
    }
    let mut disabled = request.clone();
    disabled.music_tools = false;
    assert!(!recoverable_initial_invalid_tool_reply(
        &disabled, error, &response
    ));
    disabled.music_tools = true;
    disabled.music_actions.clear();
    assert!(!recoverable_initial_invalid_tool_reply(
        &disabled, error, &response
    ));
    assert!(!recoverable_initial_invalid_tool_reply(
        &request,
        ThinkingError::UnauthorizedTool,
        &response
    ));
    response["choices"][0]["message"]["tool_calls"][0]
        .as_object_mut()
        .unwrap()
        .remove("index");
    let mut session = ThinkingSession::new(&request, ThinkingLevel::Off).unwrap();
    session.encode_request(&request).unwrap();
    let reply = session.parse_completion(request.id, &response).unwrap();
    let followup = advance(&mut core, &request, reply);
    response["choices"][0]["message"]["tool_calls"][0]["index"] = json!(1);
    assert!(!recoverable_initial_invalid_tool_reply(
        &followup, error, &response
    ));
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
