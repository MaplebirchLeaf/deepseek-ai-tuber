use deepseek_broadcaster_core::host::config::{ConfigError, HostConfig};
use deepseek_broadcaster_core::thinking::ThinkingLevel;
use rusqlite::Connection;
use serde_json::{Value, json};
use std::fs;
use std::os::unix::fs::{PermissionsExt, symlink};
use std::path::PathBuf;
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::Duration;

static NEXT: AtomicU64 = AtomicU64::new(1);
struct Fixture {
    root: PathBuf,
    config: PathBuf,
    python: PathBuf,
    database: PathBuf,
}
impl Fixture {
    fn new() -> Self {
        let root = std::env::temp_dir().join(format!(
            "rust-host-config-{}-{}",
            std::process::id(),
            NEXT.fetch_add(1, Ordering::Relaxed)
        ));
        fs::create_dir(&root).unwrap();
        fs::set_permissions(&root, fs::Permissions::from_mode(0o700)).unwrap();
        fs::create_dir(root.join("configs")).unwrap();
        fs::copy(
            PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../configs/broadcast_rules.json"),
            root.join("configs/broadcast_rules.json"),
        )
        .unwrap();
        let database = root.join("events.db");
        Connection::open(&database).unwrap().execute_batch("CREATE TABLE conversation_turns(id INTEGER PRIMARY KEY, character_id TEXT, channel TEXT, session_id TEXT, question TEXT, answer TEXT, created_at TEXT);").unwrap();
        fs::set_permissions(&database, fs::Permissions::from_mode(0o600)).unwrap();
        let python = root.join("python");
        fs::write(&python, "test fixture, never executed").unwrap();
        fs::set_permissions(&python, fs::Permissions::from_mode(0o700)).unwrap();
        let fixture = Self {
            config: root.join("profile.json"),
            root,
            python,
            database,
        };
        fixture.write(&fixture.base());
        fixture
    }
    fn base(&self) -> Value {
        json!({"api_ip":"127.0.0.1","api_port":8082,"webui":{"ip":"127.0.0.1","port":8081},"database":{"path":"events.db"},"runtime_storage":{"enabled":true},"chatgpt":{"model":"configured-model","preset":"大鲸鱼独立角色卡，原样保留。","memory":{"max_turns":32}},"small_character":{"preset":"小鲸鱼独立角色卡，原样保留。","memory":{"max_turns":24}},"openai":{"api_key":["SYNTHETIC_KEY"],"api":"https://provider.invalid"},"fish_audio":{"api_key":"SYNTHETIC_FISH"},"netease":{"cookie":"SYNTHETIC_COOKIE"}})
    }
    fn write(&self, value: &Value) {
        fs::write(&self.config, serde_json::to_vec(value).unwrap()).unwrap();
        fs::set_permissions(&self.config, fs::Permissions::from_mode(0o600)).unwrap();
    }
    fn load(&self) -> Result<HostConfig, ConfigError> {
        HostConfig::load(&self.root, &self.config, &self.python, None, false, false)
    }
}
impl Drop for Fixture {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.root);
    }
}

#[test]
fn preserves_personas_existing_context_and_distinct_roles_without_writes() {
    let f = Fixture::new();
    let before = fs::read(&f.database).unwrap();
    let profile = fs::read(&f.config).unwrap();
    let c = f.load().unwrap();
    assert_eq!(c.actor_ids, ["main", "pet"]);
    assert_eq!(c.channels, ["live", "live"]);
    assert_eq!(c.actor_memory[0].max_turns, 32);
    assert_eq!(c.actor_memory[1].max_turns, 24);
    assert_eq!(
        c.personas,
        [
            "大鲸鱼独立角色卡，原样保留。",
            "小鲸鱼独立角色卡，原样保留。"
        ]
    );
    assert_eq!(c.core.history_turns, 32);
    assert_eq!(c.runtime.request_limit, 0);
    assert!(c.runtime.start_paused);
    assert!(c.runtime_storage_enabled);
    assert_eq!(c.model, "configured-model");
    assert!(!c.core.music_tools);
    assert!(!c.companion_events_enabled);
    assert!(c.core.music_actions.is_empty());
    assert_eq!(fs::read(&f.database).unwrap(), before);
    assert_eq!(fs::read(&f.config).unwrap(), profile);
    assert_eq!(
        c.origins,
        ["http://127.0.0.1:8081", "http://127.0.0.1:8082"]
    );
}

#[test]
fn companion_ingress_requires_an_explicit_bool_without_retaining_owner_secrets() {
    let f = Fixture::new();
    let mut value = f.base();
    value["companion_events"] =
        json!({"enabled":true,"owner_file":"PRIVATE_OWNER_PATH","token":"PRIVATE_CANARY"});
    f.write(&value);
    assert!(f.load().unwrap().companion_events_enabled);
    for invalid in [json!(1), json!("true"), Value::Null] {
        value["companion_events"]["enabled"] = invalid;
        f.write(&value);
        assert!(matches!(f.load(), Err(ConfigError::InvalidField)));
    }
}

#[test]
fn explicit_memory_flags_facts_quick_replies_and_scope_are_preserved() {
    let f = Fixture::new();
    let mut v = f.base();
    v["chatgpt"]["character_id"] = json!("OwnMain");
    v["chatgpt"]["memory"] = json!({"enabled":false,"persist":false,"max_turns":40,"facts":"已知的明确资料。","quick_replies":{" hello ":" 你好。 "}});
    v["small_character"]["channel"] = json!("own-live");
    f.write(&v);
    let c = f.load().unwrap();
    assert!(!c.actor_memory[0].enabled);
    assert!(!c.actor_memory[0].persist);
    assert_eq!(c.actor_memory[0].max_turns, 40);
    assert_eq!(c.actor_memory[0].facts, "已知的明确资料。");
    assert_eq!(c.actor_memory[0].quick_replies["hello"], "你好。");
    assert_eq!(c.actor_ids[0], "OwnMain");
    assert_eq!(c.channels[1], "own-live");
}

#[test]
fn missing_memory_defaults_are_separate_32_turn_settings() {
    let f = Fixture::new();
    let mut v = f.base();
    v["chatgpt"].as_object_mut().unwrap().remove("memory");
    v["small_character"]
        .as_object_mut()
        .unwrap()
        .remove("memory");
    f.write(&v);
    let c = f.load().unwrap();
    assert!(
        c.actor_memory
            .iter()
            .all(|m| m.enabled && m.persist && m.max_turns == 32)
    );
}

#[test]
fn rejects_colliding_scope_but_never_casefolds_identifiers() {
    let f = Fixture::new();
    let mut v = f.base();
    v["small_character"]["character_id"] = json!("main");
    f.write(&v);
    assert!(matches!(f.load(), Err(ConfigError::ScopeCollision)));
    v["small_character"]["character_id"] = json!("Main");
    f.write(&v);
    assert_eq!(f.load().unwrap().actor_ids[1], "Main");
}

#[test]
fn config_must_be_existing_private_regular_file_without_symlink() {
    for mode in [0o644, 0o640, 0o700] {
        let f = Fixture::new();
        fs::set_permissions(&f.config, fs::Permissions::from_mode(mode)).unwrap();
        assert!(matches!(f.load(), Err(ConfigError::UnsafeConfig)));
    }
    let f = Fixture::new();
    let original = f.root.join("original.json");
    fs::rename(&f.config, &original).unwrap();
    symlink(&original, &f.config).unwrap();
    assert!(matches!(f.load(), Err(ConfigError::UnsafeConfig)));
    fs::remove_file(&f.config).unwrap();
    assert!(matches!(f.load(), Err(ConfigError::UnsafeConfig)));
    assert!(!f.config.exists());
}

#[test]
fn database_must_exist_and_be_private_regular_file_without_symlink() {
    for mode in [0o644, 0o640] {
        let f = Fixture::new();
        fs::set_permissions(&f.database, fs::Permissions::from_mode(mode)).unwrap();
        assert!(matches!(f.load(), Err(ConfigError::UnsafeDatabase)));
    }
    let f = Fixture::new();
    let original = f.root.join("original.db");
    fs::rename(&f.database, &original).unwrap();
    symlink(&original, &f.database).unwrap();
    assert!(matches!(f.load(), Err(ConfigError::UnsafeDatabase)));
    fs::remove_file(&f.database).unwrap();
    assert!(matches!(f.load(), Err(ConfigError::UnsafeDatabase)));
    assert!(!f.database.exists());
    fs::create_dir(&f.database).unwrap();
    assert!(matches!(f.load(), Err(ConfigError::UnsafeDatabase)));
}

#[test]
fn rejects_malformed_or_oversized_json_without_echoing_values() {
    let f = Fixture::new();
    fs::write(&f.config, b"{SYNTHETIC_PRIVATE_KEY").unwrap();
    let error = match f.load() {
        Err(e) => e,
        Ok(_) => panic!("bad JSON accepted"),
    };
    assert_eq!(error, ConfigError::InvalidJson);
    assert!(!format!("{error:?} {error}").contains("SYNTHETIC"));
    fs::write(&f.config, vec![b' '; 2 * 1024 * 1024 + 1]).unwrap();
    assert!(matches!(f.load(), Err(ConfigError::TooLarge)));
}

#[test]
fn loopback_ports_are_fixed_and_override_is_validated() {
    let f = Fixture::new();
    for host in ["0.0.0.0", "::1", "https://example.invalid", ""] {
        let mut v = f.base();
        v["webui"]["ip"] = json!(host);
        f.write(&v);
        assert!(matches!(f.load(), Err(ConfigError::InvalidField)));
    }
    f.write(&f.base());
    let c = HostConfig::load(&f.root, &f.config, &f.python, Some(18182), true, true).unwrap();
    assert_eq!(c.port, 18182);
    assert_eq!(c.callback_port, 8081);
    assert!(c.mock_provider && c.no_audio);
    assert!(matches!(
        HostConfig::load(&f.root, &f.config, &f.python, Some(0), true, true),
        Err(ConfigError::InvalidField)
    ));
    let mut v = f.base();
    v["api_port"] = json!(8081);
    f.write(&v);
    assert!(matches!(f.load(), Err(ConfigError::InvalidField)));
}

#[test]
fn no_model_or_key_fallback_is_selected_for_real_provider() {
    let f = Fixture::new();
    let mut v = f.base();
    v["chatgpt"].as_object_mut().unwrap().remove("model");
    f.write(&v);
    assert!(matches!(f.load(), Err(ConfigError::InvalidField)));
    assert_eq!(
        HostConfig::load(&f.root, &f.config, &f.python, None, true, true)
            .unwrap()
            .model,
        "mock"
    );
}

#[test]
fn runtime_token_and_request_limits_are_strict_and_keep_unlimited_zero() {
    let f = Fixture::new();
    let mut v = f.base();
    v["runtime_control"] = json!({"start_paused":false,"max_pending":100,"min_interval_seconds":0.25,"min_speech_interval_seconds":1.5});
    v["chatgpt"]["request_limit"] = json!(1000);
    v["chatgpt"]["max_tokens"] = json!(32768);
    f.write(&v);
    let c = f.load().unwrap();
    assert_eq!(c.runtime.request_limit, 1000);
    assert_eq!(c.core.max_output_tokens, 32768);
    assert_eq!(c.runtime.min_input_interval, Duration::from_millis(250));
    assert_eq!(c.runtime.min_speech_interval, Duration::from_millis(1500));
    assert!(!c.runtime.start_paused);
    for bad in [json!(true), json!(-1), json!(1001), json!(1.5)] {
        v["chatgpt"]["request_limit"] = bad;
        f.write(&v);
        assert!(matches!(f.load(), Err(ConfigError::InvalidField)));
    }
}

#[test]
fn malformed_memory_never_becomes_enabled_by_truthiness() {
    let f = Fixture::new();
    for memory in [
        json!({"enabled":"false"}),
        json!({"persist":1}),
        json!({"max_turns":0}),
        json!({"max_turns":51}),
        json!({"facts":[]}),
        json!({"quick_replies":{"a":"x"," a ":"y"}}),
    ] {
        let mut v = f.base();
        v["chatgpt"]["memory"] = memory;
        f.write(&v);
        assert!(matches!(f.load(), Err(ConfigError::InvalidField)));
    }
}

#[test]
fn autonomy_and_thinking_project_only_explicit_flags() {
    let f = Fixture::new();
    let mut v = f.base();
    v["game_agent"] = json!({"autonomy":{"enabled":true,"interval_seconds":13.5,"goal":"当前目标。"},"broadcast_tools":{"enable":true}});
    v["small_character"]["autonomy"] = json!({"enabled":false,"goal":"小鲸鱼自己的目标。"});
    v["thinking"] = json!({"chat":"low","game_planning":"max","memory_extraction":"off"});
    f.write(&v);
    let c = f.load().unwrap();
    assert!(c.autonomy[0].enabled);
    assert_eq!(c.autonomy[0].interval, Duration::from_millis(13500));
    assert_eq!(c.autonomy[1].interval, c.autonomy[0].interval);
    assert_eq!(c.autonomy[1].goal, "小鲸鱼自己的目标。");
    assert_eq!(c.thinking.chat, ThinkingLevel::Low);
    assert_eq!(c.thinking.game_planning, ThinkingLevel::Max);
    assert_eq!(c.thinking.memory_extraction, ThinkingLevel::Off);
    assert!(c.core.music_tools);
    assert_eq!(c.core.music_actions.len(), 3);
}

#[test]
fn invalid_autonomy_or_thinking_fails_closed() {
    let f = Fixture::new();
    for autonomy in [
        json!({"enabled":"true"}),
        json!({"enabled":true,"goal":" "}),
        json!({"interval_seconds":0}),
        json!({"interval_seconds":301}),
    ] {
        let mut v = f.base();
        v["game_agent"] = json!({"autonomy":autonomy});
        f.write(&v);
        assert!(matches!(f.load(), Err(ConfigError::InvalidField)));
    }
    let mut v = f.base();
    v["thinking"] = json!({"chat":"automatic"});
    f.write(&v);
    assert!(matches!(f.load(), Err(ConfigError::InvalidField)));
}

#[test]
fn malformed_or_missing_rules_do_not_publish_with_an_empty_policy() {
    let f = Fixture::new();
    let mut v = f.base();
    v["content_safety"] = json!({"blocked_terms":[42]});
    f.write(&v);
    assert!(matches!(f.load(), Err(ConfigError::PolicyUnavailable)));
    f.write(&f.base());
    fs::remove_file(f.root.join("configs/broadcast_rules.json")).unwrap();
    assert!(matches!(f.load(), Err(ConfigError::PolicyUnavailable)));
}

#[test]
fn public_rule_library_must_be_an_existing_regular_source_file() {
    let f = Fixture::new();
    let rules = f.root.join("configs/broadcast_rules.json");
    let original = f.root.join("real-rules.json");
    fs::rename(&rules, &original).unwrap();
    symlink(&original, &rules).unwrap();
    assert!(matches!(f.load(), Err(ConfigError::PolicyUnavailable)));
}

#[test]
fn public_policy_projection_discards_unknown_fields() {
    let f = Fixture::new();
    let mut v = f.base();
    v["content_safety"] = json!({"private_terms":["本地内部词"],"cookie":"SYNTHETIC_COOKIE","openai":{"api_key":"SYNTHETIC_KEY"}});
    f.write(&v);
    let c = f.load().unwrap();
    assert_eq!(c.content_safety.as_object().unwrap().len(), 3);
    assert!(c.content_safety.get("cookie").is_none());
    assert_eq!(c.content_safety["private_terms"], json!(["本地内部词"]));
}

#[test]
fn relative_paths_use_canonical_root_without_losing_venv_invocation() {
    let f = Fixture::new();
    let executable = f.root.join("actual-python");
    fs::rename(&f.python, &executable).unwrap();
    symlink(&executable, &f.python).unwrap();
    let root = f.root.join(".");
    let c = HostConfig::load(
        &root,
        PathBuf::from("profile.json").as_path(),
        PathBuf::from("python").as_path(),
        None,
        false,
        false,
    )
    .unwrap();
    assert_eq!(c.root, fs::canonicalize(&f.root).unwrap());
    assert_eq!(c.python, f.python);
    assert_eq!(c.config_path, f.config);
    assert_eq!(c.database, f.database);
}

#[test]
fn stage_browser_origin_uses_only_the_saved_local_renderer_port() {
    let f = Fixture::new();
    let mut v = f.base();
    v["coordination_program"] =
        json!([{"enable":true,"parameters":["tools/serve_linux_live2d.py","--port","23456"]}]);
    f.write(&v);
    let c = f.load().unwrap();
    assert_eq!(c.stage_origin, "http://127.0.0.1:23456");
    assert_eq!(c.origins.len(), 2);
    assert!(!c.origins.contains(&c.stage_origin));
    assert!(!c.origins.contains(&"http://127.0.0.1:12345".into()));
    assert!(!c.origins.iter().any(|v| v.contains("*")));
}

#[test]
fn disabled_global_storage_never_silently_enables_persistent_role_memory() {
    let f = Fixture::new();
    let mut v = f.base();
    v["runtime_storage"]["enabled"] = json!(false);
    v["chatgpt"]["memory"]["persist"] = json!(true);
    v["small_character"]["memory"]["persist"] = json!(true);
    f.write(&v);
    let c = f.load().unwrap();
    assert!(c.actor_memory.iter().all(|m| m.enabled && !m.persist));
}

#[test]
fn current_cast_projects_three_states_and_hot_reads_only_the_saved_file() {
    let f = Fixture::new();
    let c = f.load().unwrap();
    assert_eq!(c.current_cast().unwrap(), [true, true]);
    for (cast, expected) in [
        ("main", [true, false]),
        ("pet", [false, true]),
        ("both", [true, true]),
    ] {
        let mut v = f.base();
        v["stage"] = json!({"cast":cast});
        f.write(&v);
        let before = fs::read(&f.config).unwrap();
        assert_eq!(c.current_cast().unwrap(), expected);
        assert_eq!(
            fs::read(&f.config).unwrap(),
            before,
            "cast query wrote the private profile"
        );
    }
    let mut v = f.base();
    v["stage"] = json!({});
    f.write(&v);
    assert_eq!(c.current_cast().unwrap(), [true, true]);
    // Other private fields are neither returned nor required for this projection.
    f.write(&json!({"stage":{"cast":"pet"},"openai":{"api_key":"SYNTHETIC_PRIVATE_KEY"}}));
    assert_eq!(c.current_cast().unwrap(), [false, true]);
    assert_eq!(c.personas[0], "大鲸鱼独立角色卡，原样保留。");
}

#[test]
fn current_cast_invalid_saved_values_never_fall_back_to_both_or_cached_state() {
    let f = Fixture::new();
    let c = f.load().unwrap();
    for cast in [
        json!("none"),
        json!("MAIN"),
        json!("both "),
        json!(""),
        Value::Null,
        json!(true),
        json!(1),
        json!([]),
        json!({}),
    ] {
        let mut v = f.base();
        v["stage"] = json!({"cast":cast});
        f.write(&v);
        assert_eq!(c.current_cast(), Err(ConfigError::InvalidField));
    }
    for stage in [Value::Null, json!([]), json!("main")] {
        let mut v = f.base();
        v["stage"] = stage;
        f.write(&v);
        assert_eq!(c.current_cast(), Err(ConfigError::InvalidField));
    }
    fs::write(&f.config, b"{SYNTHETIC_PRIVATE_KEY").unwrap();
    assert_eq!(c.current_cast(), Err(ConfigError::InvalidJson));
    fs::write(&f.config, vec![b' '; 2 * 1024 * 1024 + 1]).unwrap();
    assert_eq!(c.current_cast(), Err(ConfigError::TooLarge));
    f.write(&Value::Null);
    assert_eq!(c.current_cast(), Err(ConfigError::InvalidJson));
    fs::remove_file(&f.config).unwrap();
    assert_eq!(c.current_cast(), Err(ConfigError::UnsafeConfig));
}

#[test]
fn current_cast_rechecks_private_permissions_nofollow_and_non_regular_files() {
    let f = Fixture::new();
    let c = f.load().unwrap();
    for mode in [0o644, 0o640, 0o700] {
        fs::set_permissions(&f.config, fs::Permissions::from_mode(mode)).unwrap();
        assert_eq!(c.current_cast(), Err(ConfigError::UnsafeConfig));
    }
    f.write(&f.base());
    let original = f.root.join("cast-original.json");
    fs::rename(&f.config, &original).unwrap();
    symlink(&original, &f.config).unwrap();
    assert_eq!(c.current_cast(), Err(ConfigError::UnsafeConfig));
    fs::remove_file(&f.config).unwrap();
    fs::create_dir(&f.config).unwrap();
    assert_eq!(c.current_cast(), Err(ConfigError::UnsafeConfig));
    fs::remove_dir(&f.config).unwrap();
    assert!(
        std::process::Command::new("mkfifo")
            .args(["-m", "600"])
            .arg(&f.config)
            .status()
            .unwrap()
            .success()
    );
    let start = std::time::Instant::now();
    assert_eq!(c.current_cast(), Err(ConfigError::UnsafeConfig));
    assert!(
        start.elapsed() < Duration::from_secs(1),
        "cast reader blocked on a FIFO"
    );
}

#[test]
fn stage_and_operator_origins_cannot_share_a_port() {
    let f = Fixture::new();
    for port in [8081, 8082] {
        let mut value = f.base();
        value["coordination_program"] = json!([{"enable":true,"parameters":["tools/serve_linux_live2d.py","--port",port.to_string()]}]);
        f.write(&value);
        assert!(matches!(f.load(), Err(ConfigError::InvalidField)));
    }
}

#[test]
fn gift_tier_thresholds_are_optional_strict_and_configurable() {
    let f = Fixture::new();
    assert_eq!(
        f.load().unwrap().gift_tiers.definitions()[1]["min_price"],
        10
    );
    let mut value = f.base();
    value["broadcast_interactions"] = json!({"gift_tier_thresholds":[5,50,500]});
    f.write(&value);
    assert_eq!(
        f.load().unwrap().gift_tiers.definitions()[1]["min_price"],
        5
    );
    for invalid in [
        json!([1, 10, 100]),
        json!([10, 10, 100]),
        json!([100, 10, 1000]),
        json!([10, 100]),
        json!([10, 100, "1000"]),
        json!([10, 100, 1_000_000_001_u64]),
    ] {
        value["broadcast_interactions"]["gift_tier_thresholds"] = invalid;
        f.write(&value);
        assert!(f.load().is_err());
    }
}
