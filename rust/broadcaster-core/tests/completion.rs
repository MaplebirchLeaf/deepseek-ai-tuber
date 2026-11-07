use deepseek_broadcaster_core::completion::{CodecError, encode_request, parse_completion};
use deepseek_broadcaster_core::conversation::*;
use deepseek_broadcaster_core::memory::{MemoryScope, MemoryStore};
use deepseek_broadcaster_core::runtime::{Character, EventKind, RuntimeConfig};
use rusqlite::Connection;
use serde_json::{Value, json};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

struct Permit;
impl ContentPolicy for Permit {
    fn permits(&self, _: &str) -> bool {
        true
    }
}

fn request(messages: Vec<Message>, music_tools: bool) -> ModelRequest {
    let stamp = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap()
        .as_nanos();
    let path = std::env::temp_dir().join(format!("completion-{}-{stamp}.db", std::process::id()));
    let connection = Connection::open(&path).unwrap();
    connection.execute_batch("CREATE TABLE conversation_turns(id INTEGER PRIMARY KEY AUTOINCREMENT, character_id TEXT NOT NULL, channel TEXT NOT NULL, session_id TEXT NOT NULL, question TEXT NOT NULL, answer TEXT NOT NULL, created_at REAL NOT NULL);").unwrap();
    drop(connection);
    let mut core = ConversationCore::new(
        RuntimeConfig::default(),
        CoreConfig::default(),
        ["大鲸鱼的人设".into(), "小鲸鱼的人设".into()],
        MemoryStore::open(&path).unwrap(),
        Permit,
    )
    .unwrap();
    core.admit(
        Character::Main,
        EventKind::Comment,
        MemoryScope::new("main", "live", "viewer").unwrap(),
        "你好".into(),
        Duration::ZERO,
    )
    .unwrap();
    let mut request = core.start_next(Duration::ZERO).unwrap();
    request.messages = messages;
    request.music_tools = music_tools;
    drop(core);
    std::fs::remove_file(path).unwrap();
    request
}

fn response(finish: &str, message: Value) -> Value {
    json!({"choices": [{"index": 0, "finish_reason": finish, "message": message}]})
}

fn tool(name: &str, arguments: &str) -> Value {
    response(
        "tool_calls",
        json!({"role":"assistant", "content":null, "tool_calls":[{
            "id":"call-1", "type":"function", "function":{"name":name,"arguments":arguments}
        }]}),
    )
}

#[test]
fn stage_tool_exposes_only_three_typed_talents_and_reports_sent_not_completed() {
    let mut request = request(vec![Message::User("吹个泡泡吧".into())], false);
    request.stage_tools = true;
    let encoded = encode_request(&request);
    assert_eq!(encoded["tools"].as_array().unwrap().len(), 1);
    assert_eq!(encoded["tools"][0]["function"]["name"], "stage_perform");
    assert_eq!(
        encoded["tools"][0]["function"]["parameters"]["properties"]["name"]["enum"],
        json!(["spray", "bubble", "selfie"])
    );
    for (name, talent) in [
        ("spray", StageTalent::Spray),
        ("bubble", StageTalent::Bubble),
        ("selfie", StageTalent::Selfie),
    ] {
        let ModelReply::Tool(call) =
            parse_completion(&tool("stage_perform", &json!({"name":name}).to_string())).unwrap()
        else {
            panic!("tool expected")
        };
        assert_eq!(call.action(), &ToolAction::StagePerform { name: talent });
    }
    for args in [
        r#"{"name":"loop"}"#,
        r#"{"name":"selfie","actor":"main"}"#,
        r#"{"name":"../../private"}"#,
    ] {
        assert!(parse_completion(&tool("stage_perform", args)).is_err());
    }
    request.messages.push(Message::ToolResult {
        id: "stage-1".into(),
        outcome: ToolOutcome::Sent,
    });
    assert_eq!(
        serde_json::from_str::<Value>(
            encode_request(&request)["messages"][1]["content"]
                .as_str()
                .unwrap()
        )
        .unwrap(),
        json!({"status":"sent","completion":"unverified"})
    );
}

#[test]
fn encode_preserves_rust_selected_persona_and_history_without_provider_credentials() {
    let mut request = request(
        vec![
            Message::System("小鲸鱼的人设".into()),
            Message::User("上一句".into()),
            Message::Assistant("上次回答".into()),
            Message::User("这次的问题".into()),
        ],
        false,
    );
    request.max_output_tokens = 16_384;
    let encoded = encode_request(&request);
    assert_eq!(
        encoded["messages"],
        json!([
        {"role":"system","content":"小鲸鱼的人设"},
        {"role":"user","content":"上一句"}, {"role":"assistant","content":"上次回答"},
        {"role":"user","content":"这次的问题"}])
    );
    assert_eq!(encoded["max_tokens"], 16_384);
    assert_eq!(encoded["stream"], false);
    assert_eq!(encoded["n"], 1);
    for name in [
        "model",
        "key",
        "api_key",
        "base_url",
        "id",
        "tools",
        "tool_choice",
        "parallel_tool_calls",
    ] {
        assert!(encoded.get(name).is_none(), "unexpected {name}");
    }
}

#[test]
fn default_tools_do_not_advertise_unimplemented_music_pause_or_resume() {
    let encoded = encode_request(&request(vec![], true));
    let names: Vec<_> = encoded["tools"]
        .as_array()
        .unwrap()
        .iter()
        .map(|value| value["function"]["name"].as_str().unwrap())
        .collect();
    assert_eq!(names, ["music_play", "music_skip", "music_volume"]);
}

#[test]
fn tools_have_fixed_names_bounded_schemas_and_no_extra_properties() {
    let mut request = request(vec![], true);
    request.music_actions = vec![
        MusicTool::Play,
        MusicTool::Skip,
        MusicTool::Pause,
        MusicTool::Resume,
        MusicTool::Volume,
    ];
    let encoded = encode_request(&request);
    let tools = encoded["tools"].as_array().unwrap();
    let names: Vec<_> = tools
        .iter()
        .map(|v| v["function"]["name"].as_str().unwrap())
        .collect();
    assert_eq!(
        names,
        [
            "music_play",
            "music_skip",
            "music_pause",
            "music_resume",
            "music_volume"
        ]
    );
    assert_eq!(encoded["parallel_tool_calls"], false);
    for tool in tools {
        assert_eq!(tool["type"], "function");
        assert_eq!(
            tool["function"]["parameters"]["additionalProperties"],
            false
        );
    }
    assert_eq!(
        tools[0]["function"]["parameters"]["properties"]["query"]["maxLength"],
        120
    );
    assert_eq!(
        tools[4]["function"]["parameters"]["properties"]["percent"],
        json!({"type":"integer","minimum":0,"maximum":100})
    );
}

#[test]
fn empty_action_set_or_disabled_master_omits_all_tool_fields() {
    let mut request = request(vec![], true);
    request.music_actions.clear();
    for encoded in [encode_request(&request), {
        request.music_actions = vec![MusicTool::Play, MusicTool::Pause, MusicTool::Resume];
        request.music_tools = false;
        encode_request(&request)
    }] {
        for field in ["tools", "tool_choice", "parallel_tool_calls"] {
            assert!(encoded.get(field).is_none(), "unexpected {field}");
        }
    }
}

#[test]
fn capability_subset_is_filtered_and_not_duplicated_or_expanded() {
    let mut request = request(vec![], true);
    request.music_actions = vec![MusicTool::Volume, MusicTool::Skip, MusicTool::Volume];
    let encoded = encode_request(&request);
    let names: Vec<_> = encoded["tools"]
        .as_array()
        .unwrap()
        .iter()
        .map(|value| value["function"]["name"].as_str().unwrap())
        .collect();
    assert_eq!(names, ["music_skip", "music_volume"]);
}

#[test]
fn parse_only_complete_text_and_preserve_it_without_silent_truncation() {
    let text = "  完整回复。\n第二行。  ";
    match parse_completion(&response(
        "stop",
        json!({"role":"assistant","content":text,"refusal":null}),
    ))
    .unwrap()
    {
        ModelReply::Final(actual) => assert_eq!(actual, text),
        _ => panic!("expected complete text"),
    }
    let truncated = response(
        "length",
        json!({"role":"assistant","content":"看起来像完整的一句话。"}),
    );
    assert!(matches!(
        parse_completion(&truncated),
        Err(CodecError::Incomplete)
    ));
}

#[test]
fn parse_each_typed_music_action_and_validate_call_identity() {
    let cases = [
        (
            "music_play",
            r#"{"query":"测试歌曲"}"#,
            MusicAction::Play {
                query: "测试歌曲".into(),
            },
        ),
        ("music_skip", "{}", MusicAction::Skip),
        ("music_pause", "{}", MusicAction::Pause),
        ("music_resume", "{}", MusicAction::Resume),
        (
            "music_volume",
            r#"{"percent":100}"#,
            MusicAction::Volume { percent: 100 },
        ),
    ];
    for (name, arguments, expected) in cases {
        match parse_completion(&tool(name, arguments)).unwrap() {
            ModelReply::Tool(call) => {
                assert_eq!(call.id(), "call-1");
                assert_eq!(call.action(), &expected);
            }
            _ => panic!("expected typed music action"),
        }
    }
}

#[test]
fn tool_call_and_bounded_result_encode_as_a_valid_conversation_round_trip() {
    let action = match parse_completion(&tool("music_play", r#"{"query":"歌名\"与标点"}"#)).unwrap()
    {
        ModelReply::Tool(call) => call.action().clone(),
        _ => panic!("expected tool"),
    };
    let encoded = encode_request(&request(
        vec![
            Message::System("既有人设".into()),
            Message::User("点歌".into()),
            Message::ToolCall {
                id: "call-1".into(),
                action,
            },
            Message::ToolResult {
                id: "call-1".into(),
                outcome: ToolOutcome::Queued,
            },
        ],
        true,
    ));
    let call = &encoded["messages"][2]["tool_calls"][0];
    assert_eq!(call["function"]["name"], "music_play");
    assert_eq!(
        serde_json::from_str::<Value>(call["function"]["arguments"].as_str().unwrap()).unwrap(),
        json!({"query":"歌名\"与标点"})
    );
    assert_eq!(encoded["messages"][3]["role"], "tool");
    assert_eq!(encoded["messages"][3]["tool_call_id"], "call-1");
    assert_eq!(
        serde_json::from_str::<Value>(encoded["messages"][3]["content"].as_str().unwrap()).unwrap(),
        json!({"status":"queued"})
    );
}

#[test]
fn refuses_multiple_choices_calls_and_mixed_tool_text() {
    let mut choices = response("stop", json!({"role":"assistant","content":"一句"}));
    let choice = choices["choices"][0].clone();
    choices["choices"].as_array_mut().unwrap().push(choice);
    assert!(parse_completion(&choices).is_err());
    let mut calls = tool("music_skip", "{}");
    let call = calls["choices"][0]["message"]["tool_calls"][0].clone();
    calls["choices"][0]["message"]["tool_calls"]
        .as_array_mut()
        .unwrap()
        .push(call);
    assert!(parse_completion(&calls).is_err());
    let mut mixed = tool("music_skip", "{}");
    mixed["choices"][0]["message"]["content"] = json!("顺便说一句");
    assert!(parse_completion(&mixed).is_err());
    mixed["choices"][0]["finish_reason"] = json!("stop");
    assert!(parse_completion(&mixed).is_err());
}

#[test]
fn rejects_unknown_tools_shell_path_fields_and_malformed_arguments() {
    for (name, args) in [
        ("shell", r#"{"command":"do not execute"}"#),
        ("music.play", r#"{"query":"wrong alias"}"#),
        ("music_play", r#"{"query":"song","shell":"do not execute"}"#),
        ("music_play", r#"{"query":"song","path":"/private"}"#),
        ("music_skip", r#"{"query":"extra"}"#),
        ("music_volume", r#"{"percent":50,"channel":"speech"}"#),
        ("music_volume", r#"{"percent":101}"#),
        ("music_volume", r#"{"percent":-1}"#),
        ("music_volume", r#"{"percent":50.0}"#),
        ("music_volume", r#"{"percent":true}"#),
        ("music_play", r#"{"query":"  "}"#),
        ("music_play", r#"{"query":3}"#),
        ("music_play", r#"{}"#),
        ("music_skip", r#"[]"#),
        ("music_skip", r#"{} trailing"#),
        ("music_skip", r#"not JSON"#),
    ] {
        assert!(
            parse_completion(&tool(name, args)).is_err(),
            "accepted invalid {name}"
        );
    }
}

#[test]
fn rejects_refusal_filter_incomplete_and_invalid_message_schemas_without_echo() {
    let invalid = [
        Value::Null,
        json!({"error":{"message":"PRIVATE-SECRET"}}),
        json!({"choices":[]}),
        response("stop", json!({"role":"user","content":"PRIVATE-SECRET"})),
        response("stop", json!({"role":"assistant","content":[]})),
        response("stop", json!({"role":"assistant","content":" "})),
        response(
            "stop",
            json!({"role":"assistant","content":"PRIVATE-SECRET","refusal":"no"}),
        ),
        response(
            "content_filter",
            json!({"role":"assistant","content":"PRIVATE-SECRET"}),
        ),
        response(
            "function_call",
            json!({"role":"assistant","content":"PRIVATE-SECRET"}),
        ),
        response("tool_calls", json!({"role":"assistant","tool_calls":[]})),
    ];
    for input in invalid {
        let error = match parse_completion(&input) {
            Err(error) => error,
            Ok(_) => panic!("accepted invalid completion"),
        };
        assert!(!format!("{error:?} {error}").contains("PRIVATE-SECRET"));
    }
    let mut bad = tool("music_skip", "{}");
    bad["choices"][0]["message"]["tool_calls"][0]["id"] = json!("/private/path");
    assert!(parse_completion(&bad).is_err());
}

#[test]
fn rejects_invalid_call_objects_and_oversized_or_control_character_queries() {
    for query in ["x".repeat(121), "a\0b".into()] {
        assert!(
            parse_completion(&tool("music_play", &json!({"query":query}).to_string())).is_err()
        );
    }
    assert!(parse_completion(&tool("music_play", &" ".repeat(4097))).is_err());
    let mut bad = tool("music_skip", "{}");
    bad["choices"][0]["message"]["tool_calls"][0]["function"]["path"] = json!("/private");
    assert!(parse_completion(&bad).is_err());
    let mut bad = tool("music_skip", "{}");
    bad["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"] = json!({});
    assert!(parse_completion(&bad).is_err());
    let mut bad = tool("music_skip", "{}");
    bad["choices"][0]["message"]["tool_calls"][0]["type"] = json!("shell");
    assert!(parse_completion(&bad).is_err());
    let mut bad = tool("music_skip", "{}");
    bad["choices"][0]["index"] = json!(1);
    assert!(parse_completion(&bad).is_err());
}

#[test]
fn provider_metadata_and_reasoning_are_not_returned_as_public_text() {
    let mut input = response(
        "stop",
        json!({"role":"assistant", "content":"公开的一句话", "reasoning_content":"PRIVATE-REASONING"}),
    );
    input["model"] = json!("PRIVATE-MODEL");
    input["usage"] = json!({"completion_tokens": 1});
    match parse_completion(&input).unwrap() {
        ModelReply::Final(text) => assert_eq!(text, "公开的一句话"),
        _ => panic!("expected final text only"),
    }
}
