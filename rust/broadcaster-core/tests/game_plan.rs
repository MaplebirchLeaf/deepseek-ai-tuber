#[path = "../src/host/game.rs"]
mod game;
use game::{GameFrame, GamePlan, GamePlanError, augment_request};
use serde_json::{Value, json};

// Public one-pixel PNG used only as synthetic codec data, never proof of capture.
const PNG: &str = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVQIHWP4z8DwHwAFgAI/ScLbtAAAAABJRU5ErkJggg==";
fn frame_value() -> Value {
    json!({"simulated":false,"width":1920,"height":1080,
        "image":{"type":"image_url","image_url":{"url":PNG,"detail":"original"}},"game_result":"unverified"})
}
fn frame() -> GameFrame {
    GameFrame::from_worker(&frame_value()).unwrap()
}
fn plan(action: Value) -> String {
    json!({"commentary":"我先试试这里。","action":action}).to_string()
}

#[test]
fn intentional_silence_is_a_valid_game_plan_but_not_whitespace_or_a_bypass_for_actions() {
    let raw = json!({"commentary":"","action":{"kind":"move","x":4,"y":5}}).to_string();
    let silent = GamePlan::parse(&raw, &frame()).unwrap();
    assert!(silent.commentary.is_empty());
    assert_eq!(silent.action().to_rpc().unwrap().0, "game.move");
    for invalid in [
        json!({"commentary":" \n","action":{"kind":"none"}}),
        json!({"commentary":"看\t一下","action":{"kind":"none"}}),
        json!({"commentary":"看\n一下","action":{"kind":"none"}}),
        json!({"commentary":"\0","action":{"kind":"none"}}),
        json!({"commentary":"","action":{"kind":"shell","command":"never"}}),
        json!({"commentary":"","action":{"kind":"click","x":1920,"y":5}}),
    ] {
        assert!(GamePlan::parse(&invalid.to_string(), &frame()).is_err());
    }
}

#[test]
fn live_frame_requires_the_exact_worker_envelope_and_unverified_receipt() {
    let frame = frame();
    assert_eq!((frame.width(), frame.height()), (1920, 1080));
    assert!(!frame.is_simulated());
    for key in ["account", "file_path", "shell", "operation"] {
        let mut value = frame_value();
        value[key] = json!("unknown");
        assert!(GameFrame::from_worker(&value).is_err());
    }
    let mut value = frame_value();
    value["game_result"] = json!("success");
    assert!(GameFrame::from_worker(&value).is_err());
}

#[test]
fn simulated_frames_require_explicit_mock_opt_in() {
    let mut value = frame_value();
    value["simulated"] = json!(true);
    assert!(matches!(
        GameFrame::from_worker(&value),
        Err(GamePlanError::SimulatedFrame)
    ));
    assert!(matches!(
        GameFrame::from_worker_with_simulation(&value, false),
        Err(GamePlanError::SimulatedFrame)
    ));
    assert!(
        GameFrame::from_worker_with_simulation(&value, true)
            .unwrap()
            .is_simulated()
    );
    value["simulated"] = json!("false");
    assert!(GameFrame::from_worker_with_simulation(&value, true).is_err());
}

#[test]
fn dimensions_are_integer_and_bounded_without_coordinate_scaling() {
    for invalid in [
        json!(0),
        json!(4097),
        json!(-1),
        json!(1.5),
        json!("1920"),
        Value::Null,
    ] {
        for key in ["width", "height"] {
            let mut value = frame_value();
            value[key] = invalid.clone();
            assert!(GameFrame::from_worker(&value).is_err());
        }
    }
    for dimension in [1, 4096] {
        let mut value = frame_value();
        value["width"] = json!(dimension);
        value["height"] = json!(dimension);
        assert!(GameFrame::from_worker(&value).is_ok());
    }
}

#[test]
fn only_original_inline_png_is_accepted_not_files_remote_urls_or_other_mime_types() {
    for url in [
        "file:///PRIVATE_PATH",
        "https://example.test/image.png",
        "data:image/svg+xml;base64,PHN2Zz4=",
        "data:image/jpeg;base64,/9j/",
    ] {
        let mut value = frame_value();
        value["image"]["image_url"]["url"] = json!(url);
        let error = match GameFrame::from_worker(&value) {
            Ok(_) => panic!("unexpected image"),
            Err(error) => error,
        };
        assert_eq!(error, GamePlanError::InvalidFrame);
        assert!(!error.to_string().contains("PRIVATE_PATH"));
    }
    let mut value = frame_value();
    value["image"]["image_url"]["detail"] = json!("auto");
    assert!(GameFrame::from_worker(&value).is_err());
    let mut value = frame_value();
    value["image"]["image_url"]["path"] = json!("other");
    assert!(GameFrame::from_worker(&value).is_err());
}

#[test]
fn base64_syntax_png_signature_and_encoded_size_are_checked() {
    for url in [
        format!("{PNG}\n"),
        format!("{PNG}AAAA"),
        "data:image/png;base64,QUFBQUFBQUFB".into(),
        "data:image/png;base64,iVBORw0KGgoA===A".into(),
        "data:image/png;base64,iVBORw0KGgoAAAAB!".into(),
    ] {
        let mut value = frame_value();
        value["image"]["image_url"]["url"] = json!(url);
        assert!(GameFrame::from_worker(&value).is_err());
    }
    let mut value = frame_value();
    value["image"]["image_url"]["url"] =
        json!(format!("data:image/png;base64,{}", "A".repeat(1536 * 1024)));
    assert!(matches!(
        GameFrame::from_worker(&value),
        Err(GamePlanError::ImageTooLarge)
    ));
}

#[test]
fn augmentation_preserves_leading_persona_and_context_but_removes_music_tools() {
    let original = json!({"role":"system","content":"角色既有人设"});
    let history = json!({"role":"assistant","content":"之前的正常回应"});
    let mut body = json!({"messages":[original.clone(),{"role":"user","content":"当前目标"},history.clone()],
        "max_tokens":8192,"stream":false,"tools":[{"name":"music"}],"tool_choice":"auto","parallel_tool_calls":false,
        "functions":[],"function_call":"auto"});
    augment_request(&mut body, &frame(), "先确认按钮提示，再选一步。").unwrap();
    for key in [
        "tools",
        "tool_choice",
        "parallel_tool_calls",
        "functions",
        "function_call",
        "model",
        "api_key",
        "base_url",
    ] {
        assert!(body.get(key).is_none(), "{key}");
    }
    assert_eq!(body["max_tokens"], 8192);
    assert_eq!(body["response_format"], json!({"type":"json_object"}));
    let messages = body["messages"].as_array().unwrap();
    assert_eq!(messages[0], original);
    assert_eq!(messages[1]["role"], "system");
    let instruction = messages[1]["content"].as_str().unwrap();
    assert!(
        instruction.contains("JSON")
            && instruction.contains("1919")
            && instruction.contains("1079")
            && instruction.contains("unverified")
    );
    assert_eq!(messages[3], history);
    assert_eq!(messages[4]["role"], "user");
    assert_eq!(
        messages[4]["content"][1],
        json!({"type":"image_url","image_url":{"url":PNG,"detail":"original"}})
    );
}

#[test]
fn game_planning_enforces_json_object_without_accepting_prose_or_custom_schema() {
    for previous in [
        Value::Null,
        json!({"type":"text"}),
        json!({"type":"json_schema","json_schema":{"name":"custom"}}),
    ] {
        let mut body = json!({"messages":[{"role":"system","content":"角色人设"},{"role":"user","content":"游戏目标"}],"max_tokens":8192,"response_format":previous});
        augment_request(&mut body, &frame(), "").unwrap();
        assert_eq!(body["response_format"], json!({"type":"json_object"}));
        assert!(
            body["messages"][1]["content"]
                .as_str()
                .unwrap()
                .contains("JSON")
        );
        let valid = plan(json!({"kind":"observe"}));
        assert!(GamePlan::parse(&valid, &frame()).is_ok());
        assert!(matches!(
            GamePlan::parse(&format!("先看一下当前情况。\n\n{valid}"), &frame()),
            Err(GamePlanError::InvalidPlan)
        ));
        assert!(GamePlan::parse("   ", &frame()).is_err());
    }
}

#[test]
fn invalid_augmentation_does_not_partially_rewrite_the_request() {
    for mut body in [
        json!({"messages":[]}),
        json!({"messages":[{"role":"user","content":"x"}]}),
        json!({"messages":[{"role":"system","content":"p"},{"role":"user","content":"u"},{"role":"system","content":"late"}]}),
        json!({"messages":[{"role":"system","content":"p"},{"role":"tool","content":"legacy tool"}]}),
        json!({"messages":[{"role":"system","content":"p"}],"api_key":"PRIVATE_SECRET"}),
    ] {
        let before = body.clone();
        assert_eq!(
            augment_request(&mut body, &frame(), ""),
            Err(GamePlanError::InvalidRequest)
        );
        assert_eq!(body, before);
    }
    let mut body = json!({"messages":[{"role":"system","content":"p"}]});
    let before = body.clone();
    assert_eq!(
        augment_request(&mut body, &frame(), &"字".repeat(12001)),
        Err(GamePlanError::InvalidGuidance)
    );
    assert_eq!(body, before);
}

#[test]
fn each_supported_action_maps_to_exact_worker_arguments_without_authority_fields() {
    for (action, expected) in [
        (json!({"kind":"none"}), None),
        (json!({"kind":"observe"}), Some(("game.observe", json!({})))),
        (
            json!({"kind":"move","x":0,"y":0}),
            Some(("game.move", json!({"x":0,"y":0}))),
        ),
        (
            json!({"kind":"click","x":1919,"y":1079}),
            Some(("game.click", json!({"x":1919,"y":1079}))),
        ),
        (
            json!({"kind":"right_click","x":1919,"y":1079}),
            Some(("game.right_click", json!({"x":1919,"y":1079}))),
        ),
        (
            json!({"kind":"drag","fromX":0,"fromY":1079,"toX":1919,"toY":0}),
            Some((
                "game.drag",
                json!({"fromX":0,"fromY":1079,"toX":1919,"toY":0}),
            )),
        ),
    ] {
        let parsed = GamePlan::parse(&plan(action), &frame()).unwrap();
        assert_eq!(parsed.commentary, "我先试试这里。");
        assert_eq!(parsed.action().to_rpc(), expected);
    }
}

#[test]
fn coordinates_are_strict_integers_inside_the_actual_frame() {
    for action in [
        json!({"kind":"click","x":1920,"y":0}),
        json!({"kind":"move","x":0,"y":1080}),
        json!({"kind":"click","x":-1,"y":0}),
        json!({"kind":"click","x":1.0,"y":0}),
        json!({"kind":"click","x":true,"y":0}),
        json!({"kind":"click","x":"1","y":0}),
        json!({"kind":"right_click","x":1920,"y":0}),
        json!({"kind":"right_click","x":0,"y":1080}),
        json!({"kind":"right_click","x":-1,"y":0}),
        json!({"kind":"right_click","x":1.0,"y":0}),
        json!({"kind":"drag","fromX":0,"fromY":0,"toX":0,"toY":1080}),
    ] {
        assert!(matches!(
            GamePlan::parse(&plan(action), &frame()),
            Err(GamePlanError::InvalidCoordinates)
        ));
    }
    assert!(
        GamePlan::parse(
            r#"{"commentary":"先看一下","action":{"kind":"click","x":NaN,"y":0}}"#,
            &frame()
        )
        .is_err()
    );
}

#[test]
fn unknown_fields_compound_scripts_and_non_game_capabilities_are_never_plans() {
    for action in [
        json!({"kind":"click","x":0,"y":0,"button":"right"}),
        json!({"kind":"right_click","x":0,"y":0,"button":"left"}),
        json!({"kind":"right_click","x":0,"y":0,"count":2}),
        json!({"kind":"observe","shell":"PRIVATE_SCRIPT"}),
        json!({"kind":"none","actions":[{"kind":"click","x":0,"y":0}]}),
        json!({"kind":"keyboard","key":"enter"}),
        json!({"kind":"shell","command":"anything"}),
        json!({"kind":"start_stream"}),
        json!({"kind":"purchase"}),
    ] {
        assert!(GamePlan::parse(&plan(action), &frame()).is_err());
    }
    let raw=json!({"commentary":"先看一下","action":{"kind":"none"},"boot_id":"cannot_claim_authority"}).to_string();
    assert!(GamePlan::parse(&raw, &frame()).is_err());
}

#[test]
fn one_complete_json_object_is_required_without_fences_prose_or_batches() {
    let valid = plan(json!({"kind":"none"}));
    for raw in [
        format!("```json\n{valid}\n```"),
        format!("我先操作：{valid}"),
        format!("{valid}然后继续"),
        format!("{valid}{valid}"),
        format!("[{valid}]"),
        valid[..valid.len() - 1].into(),
    ] {
        assert!(GamePlan::parse(&raw, &frame()).is_err());
    }
}

#[test]
fn duplicate_and_escaped_duplicate_fields_cannot_hide_another_action() {
    for raw in [
        r#"{"commentary":"先试试","action":{"kind":"none"},"action":{"kind":"click","x":0,"y":0}}"#,
        r#"{"commentary":"先试试","action":{"kind":"none","kind":"click","x":0,"y":0}}"#,
        r#"{"commentary":"先试试","action":{"kind":"click","x":2,"\u0078":0,"y":0}}"#,
    ] {
        assert!(matches!(
            GamePlan::parse(raw, &frame()),
            Err(GamePlanError::InvalidPlan)
        ));
    }
    assert!(
        GamePlan::parse(
            r#"{"commentary":"我先看提示里的‘{按钮}’和\"文字\"。","action":{"kind":"observe"}}"#,
            &frame()
        )
        .is_ok()
    );
}

#[test]
fn commentary_is_bounded_and_known_unverified_success_claims_are_refused() {
    for commentary in [
        "已经成功成交了。",
        "我 已-成-功。",
        "我已经打开门了。",
        "这次通关了！",
        "I successfully finished it.",
        "ＳＵＣＣＥＳＳ",
        "Done.",
        "我们赢了",
    ] {
        let raw = json!({"commentary":commentary,"action":{"kind":"none"}}).to_string();
        assert!(
            matches!(
                GamePlan::parse(&raw, &frame()),
                Err(GamePlanError::UnverifiedClaim)
            ),
            "{commentary}"
        );
    }
    for commentary in [" ".into(), "字".repeat(501), "尝试\0这里".into()] {
        let raw = json!({"commentary":commentary,"action":{"kind":"none"}}).to_string();
        assert!(GamePlan::parse(&raw, &frame()).is_err());
    }
    let raw = json!({"commentary":"字".repeat(500),"action":{"kind":"none"}}).to_string();
    assert!(GamePlan::parse(&raw, &frame()).is_ok());
}

fn input_receipt(operation: &str, parameters: Value) -> Value {
    let mut receipt = frame_value();
    receipt["diagnostic"] = json!({"schema_version":1,"operation":operation,"parameters":parameters,
        "session_id":"c".repeat(64),"before_sha256":"a".repeat(64),"after_sha256":"b".repeat(64),
        "before_sequence":1,"after_sequence":2,"delivery_synchronized":true,"transport":"gamescope_eis"});
    receipt
}

#[test]
fn right_click_feedback_keeps_button_identity_without_upgrading_cancelled_input() {
    let frame = frame();
    let parsed = GamePlan::parse(&plan(json!({"kind":"right_click","x":4,"y":5})), &frame).unwrap();
    let receipt = input_receipt("right_click", json!({"x":4,"y":5}));
    let mut record = game::action_diagnostic(parsed.action(), &frame, &Ok(receipt.clone()), true);
    assert_eq!(record["operation"], "right_click");
    assert_eq!(record["parameters"], json!({"x":4,"y":5}));
    assert_eq!(record["result"], "delivered_unverified");
    assert_eq!(record["game_result"], "unverified");
    record["epoch"] = json!(7);
    record["game_generation"] = json!(9);
    record["session_id"] = json!("c".repeat(64));
    let feedback = game::scoped_feedback(&record, 7, 9, &"c".repeat(64)).unwrap();
    assert_eq!(feedback["operation"], "right_click");
    let mut body = json!({"messages":[{"role":"system","content":"personality"},{"role":"user","content":"current frame"}]});
    game::add_action_feedback(&mut body, &feedback).unwrap();
    assert!(
        body["messages"][1]["content"]
            .as_str()
            .unwrap()
            .contains("right_click")
    );
    assert!(
        body["messages"][1]["content"]
            .as_str()
            .unwrap()
            .contains("右键")
    );

    let cancelled = game::action_diagnostic(parsed.action(), &frame, &Ok(receipt), false);
    assert_eq!(cancelled["result"], "cancelled");
    assert!(cancelled["frames"].is_null());
    let wrong_button_receipt = input_receipt("click", json!({"x":4,"y":5}));
    let wrong = game::action_diagnostic(parsed.action(), &frame, &Ok(wrong_button_receipt), true);
    assert_eq!(wrong["result"], "receipt_invalid");
    assert!(wrong["frames"].is_null());
}

#[test]
fn action_diagnostics_use_validated_arguments_and_never_upgrade_cancellation_or_echo_worker_text() {
    let frame = frame();
    let parsed = GamePlan::parse(&plan(json!({"kind":"move","x":4,"y":5})), &frame).unwrap();
    let receipt = input_receipt("move", json!({"x":4,"y":5}));
    let record = game::action_diagnostic(parsed.action(), &frame, &Ok(receipt.clone()), true);
    assert_eq!(record["operation"], "move");
    assert_eq!(record["parameters"], json!({"x":4,"y":5}));
    assert_eq!(record["result"], "delivered_unverified");
    assert_eq!(record["game_result"], "unverified");
    assert!(!record.to_string().contains("image_url"));
    let cancelled = game::action_diagnostic(parsed.action(), &frame, &Ok(receipt), false);
    assert_eq!(cancelled["result"], "cancelled");
    assert!(cancelled["frames"].is_null());
    let failed = game::action_diagnostic(
        parsed.action(),
        &frame,
        &Err("PRIVATE_PROVIDER_ERROR"),
        true,
    );
    assert_eq!(failed["result"], "execution_failed");
    assert!(!failed.to_string().contains("PRIVATE"));
    assert_eq!(
        parsed.action().to_rpc().unwrap(),
        ("game.move", json!({"x":4,"y":5}))
    );
    assert!(GamePlan::parse(&plan(json!({"kind":"move","x":1920,"y":5})), &frame).is_err());
}

#[test]
fn malformed_input_metadata_cannot_log_foreign_coordinates_hashes_or_extra_fields() {
    let frame = frame();
    let parsed = GamePlan::parse(&plan(json!({"kind":"click","x":4,"y":5})), &frame).unwrap();
    for (key, value) in [
        ("parameters", json!({"x":9999,"y":5})),
        ("before_sequence", json!(true)),
        ("after_sequence", json!(1)),
        ("after_sha256", json!("bad PRIVATE")),
        ("schema_version", json!(2)),
        ("session_id", json!("not a session")),
        ("reasoning_content", json!("PRIVATE_REASONING")),
    ] {
        let mut receipt = input_receipt("click", json!({"x":4,"y":5}));
        receipt["diagnostic"][key] = value;
        let record = game::action_diagnostic(parsed.action(), &frame, &Ok(receipt), true);
        assert_eq!(record["result"], "receipt_invalid", "{key}");
        assert!(record["frames"].is_null());
        assert_eq!(record["parameters"], json!({"x":4,"y":5}));
        assert!(!record.to_string().contains("PRIVATE"));
        assert!(!record.to_string().contains("9999"));
    }
}

#[test]
fn only_current_session_feedback_reaches_the_next_frame_and_preserves_move_identity() {
    let frame = frame();
    let parsed = GamePlan::parse(&plan(json!({"kind":"move","x":4,"y":5})), &frame).unwrap();
    let mut record = game::action_diagnostic(
        parsed.action(),
        &frame,
        &Ok(input_receipt("move", json!({"x":4,"y":5}))),
        true,
    );
    record["epoch"] = json!(7);
    record["game_generation"] = json!(9);
    record["session_id"] = json!("c".repeat(64));
    record["PRIVATE_FIELD"] = json!("DO_NOT_INJECT");
    let feedback = game::scoped_feedback(&record, 7, 9, &"c".repeat(64)).unwrap();
    assert_eq!(feedback["operation"], "move");
    assert_eq!(feedback["frame_changed"], true);
    assert!(!feedback.to_string().contains("DO_NOT_INJECT"));
    assert!(!feedback.to_string().contains("session_id"));
    for (epoch, generation, session) in [
        (8, 9, "c".repeat(64)),
        (7, 10, "c".repeat(64)),
        (7, 9, "d".repeat(64)),
    ] {
        assert!(game::scoped_feedback(&record, epoch, generation, &session).is_none());
    }
    record["result"] = json!("cancelled");
    assert!(game::scoped_feedback(&record, 7, 9, &"c".repeat(64)).is_none());
    let mut body = json!({"messages":[{"role":"system","content":"personality"},{"role":"user","content":"current frame"}]});
    game::add_action_feedback(&mut body, &feedback).unwrap();
    let text = body["messages"][1]["content"].as_str().unwrap();
    assert!(text.contains("\"operation\":\"move\""));
    assert!(text.contains("不等于按钮命中"));
    assert!(!text.contains("DO_NOT_INJECT"));
    assert_eq!(body["messages"][2]["content"], "current frame");
    let mut poisoned = feedback;
    poisoned["reasoning_content"] = json!("PRIVATE");
    assert!(game::add_action_feedback(&mut body, &poisoned).is_err());
    let mut failed = record.clone();
    failed["result"] = json!("rpc_game_failed");
    failed["frames"] = Value::Null;
    let failure = game::scoped_feedback(&failed, 7, 9, &"c".repeat(64)).unwrap();
    assert_eq!(failure["delivery"], "rpc_game_failed");
    assert!(failure["frame_changed"].is_null());
    for (key, value) in [
        ("operation", json!("PRIVATE")),
        ("parameters", json!({"x":1920,"y":5})),
        ("delivery", json!("completed")),
        ("frame_changed", json!("PRIVATE")),
    ] {
        let mut bad = failure.clone();
        bad[key] = value;
        let before = body.clone();
        assert!(game::add_action_feedback(&mut body, &bad).is_err());
        assert_eq!(body, before);
    }
}

#[test]
fn bounded_action_logs_roll_only_owned_rows_in_the_existing_private_database() {
    use std::{
        fs,
        os::unix::fs::PermissionsExt,
        time::{SystemTime, UNIX_EPOCH},
    };
    let path = std::env::temp_dir().join(format!(
        "game-diag-{}-{}.db",
        std::process::id(),
        SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos()
    ));
    let mut db = rusqlite::Connection::open(&path).unwrap();
    fs::set_permissions(&path, fs::Permissions::from_mode(0o600)).unwrap();
    db.execute_batch("CREATE TABLE runtime_records(id INTEGER PRIMARY KEY,kind TEXT,created_at REAL,message TEXT,data TEXT);CREATE TABLE conversation_turns(value TEXT);INSERT INTO conversation_turns VALUES('retain');INSERT INTO runtime_records VALUES(1,'log',0,'other private log','null')").unwrap();
    let transaction = db.transaction().unwrap();
    for index in 0..1003 {
        transaction.execute("INSERT INTO runtime_records(kind,created_at,message,data) VALUES('log',0,?1,'null')",[format!("GAME-ACTION unrelated {index}")]).unwrap();
    }
    transaction.execute("INSERT INTO runtime_records(kind,created_at,message,data) VALUES('log',0,'game_action unrelated','null')",[]).unwrap();
    for _ in 0..1001 {
        transaction.execute("INSERT INTO runtime_records(kind,created_at,message,data) VALUES('log',0,'GAME_ACTION old','null')",[]).unwrap();
    }
    transaction.commit().unwrap();
    let frame = frame();
    let parsed = GamePlan::parse(&plan(json!({"kind":"click","x":4,"y":5})), &frame).unwrap();
    let record = game::action_diagnostic(
        parsed.action(),
        &frame,
        &Ok(input_receipt("click", json!({"x":4,"y":5}))),
        true,
    );
    game::persist_action_diagnostic(&path, &record).unwrap();
    assert_eq!(
        db.query_row(
            "SELECT COUNT(*) FROM runtime_records WHERE substr(message,1,12)='GAME_ACTION '",
            [],
            |r| r.get::<_, i64>(0)
        )
        .unwrap(),
        1000
    );
    assert_eq!(
        db.query_row(
            "SELECT COUNT(*) FROM runtime_records WHERE substr(message,1,12)='GAME-ACTION '",
            [],
            |r| r.get::<_, i64>(0)
        )
        .unwrap(),
        1003
    );
    assert_eq!(
        db.query_row(
            "SELECT COUNT(*) FROM runtime_records WHERE message='game_action unrelated'",
            [],
            |r| r.get::<_, i64>(0)
        )
        .unwrap(),
        1
    );
    assert_eq!(
        db.query_row("SELECT message FROM runtime_records WHERE id=1", [], |r| {
            r.get::<_, String>(0)
        })
        .unwrap(),
        "other private log"
    );
    assert_eq!(
        db.query_row("SELECT value FROM conversation_turns", [], |r| r
            .get::<_, String>(0))
            .unwrap(),
        "retain"
    );
    drop(db);
    fs::remove_file(path).unwrap();
}

#[test]
fn game_session_identity_requires_a_ready_real_source_and_valid_hash() {
    let status = json!({"running":true,"ready":true,"degraded":false,"session_id":"c".repeat(64)});
    assert_eq!(game::session_identity(&status), Some("c".repeat(64)));
    for (key, value) in [
        ("running", json!(false)),
        ("ready", json!(false)),
        ("degraded", json!(true)),
        ("session_id", json!("PRIVATE_PATH")),
    ] {
        let mut bad = status.clone();
        bad[key] = value;
        assert!(game::session_identity(&bad).is_none());
    }
}
