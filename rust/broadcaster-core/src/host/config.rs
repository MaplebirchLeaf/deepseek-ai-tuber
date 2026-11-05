//! Private host configuration projected onto business settings only.
//!
//! Provider endpoints, keys, voice credentials and cookies are deliberately not
//! retained here. Only the owned capability worker reads those configuration fields.
use crate::broadcast::GiftTiers;
use crate::conversation::{CharacterSettings, CoreConfig, MusicTool};
use crate::guard::Policy;
use crate::runtime::RuntimeConfig;
use crate::thinking::{ThinkingLevel, ThinkingPolicy};
use serde_json::{Map, Value};
use std::collections::BTreeMap;
use std::fs::{self, File, OpenOptions};
use std::io::Read;
use std::os::unix::fs::{MetadataExt, OpenOptionsExt};
use std::path::{Path, PathBuf};
use std::time::Duration;

const MAX_CONFIG_BYTES: u64 = 2 * 1024 * 1024;
const O_NOFOLLOW: i32 = 0x20000;

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum ConfigError {
    InvalidRoot,
    UnsafeConfig,
    UnsafeDatabase,
    InvalidPython,
    TooLarge,
    InvalidJson,
    InvalidField,
    ScopeCollision,
    PolicyUnavailable,
}
impl std::fmt::Display for ConfigError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(match self {
            Self::InvalidRoot => "host_config_invalid_root",
            Self::UnsafeConfig => "host_config_unsafe_file",
            Self::UnsafeDatabase => "host_config_unsafe_database",
            Self::InvalidPython => "host_config_invalid_python",
            Self::TooLarge => "host_config_too_large",
            Self::InvalidJson => "host_config_invalid_json",
            Self::InvalidField => "host_config_invalid_field",
            Self::ScopeCollision => "host_config_scope_collision",
            Self::PolicyUnavailable => "host_config_policy_unavailable",
        })
    }
}
impl std::error::Error for ConfigError {}

#[derive(Clone)]
pub struct Autonomy {
    pub enabled: bool,
    pub interval: Duration,
    pub goal: String,
}

// No Debug/serialization: personas, facts and private policy terms are not logs.
pub struct HostConfig {
    pub root: PathBuf,
    pub config_path: PathBuf,
    pub python: PathBuf,
    pub port: u16,
    pub origins: Vec<String>,
    pub stage_origin: String,
    pub callback_port: u16,
    pub database: PathBuf,
    pub runtime_storage_enabled: bool,
    pub runtime: RuntimeConfig,
    pub core: CoreConfig,
    pub model: String,
    pub personas: [String; 2],
    pub actor_ids: [String; 2],
    pub channels: [String; 2],
    pub actor_memory: [CharacterSettings; 2],
    pub thinking: ThinkingPolicy,
    pub autonomy: [Autonomy; 2],
    pub content_safety: Value,
    pub policy_library: Value,
    pub mock_provider: bool,
    pub no_audio: bool,
    pub companion_events_enabled: bool,
    pub gift_tiers: GiftTiers,
}

fn section<'a>(value: &'a Value, key: &str) -> Result<&'a Value, ConfigError> {
    match value.get(key) {
        None => Ok(&Value::Null),
        Some(value @ Value::Object(_)) => Ok(value),
        _ => Err(ConfigError::InvalidField),
    }
}
fn flag(value: &Value, key: &str, default: bool) -> Result<bool, ConfigError> {
    match value.get(key) {
        None => Ok(default),
        Some(Value::Bool(value)) => Ok(*value),
        _ => Err(ConfigError::InvalidField),
    }
}
fn integer(value: &Value, key: &str, default: u64, min: u64, max: u64) -> Result<u64, ConfigError> {
    let n = match value.get(key) {
        None => default,
        Some(value) => value.as_u64().ok_or(ConfigError::InvalidField)?,
    };
    if !(min..=max).contains(&n) {
        return Err(ConfigError::InvalidField);
    }
    Ok(n)
}
fn seconds(
    value: &Value,
    key: &str,
    default: Duration,
    min: f64,
    max: f64,
) -> Result<Duration, ConfigError> {
    let n = match value.get(key) {
        None => return Ok(default),
        Some(value) => value.as_f64().ok_or(ConfigError::InvalidField)?,
    };
    if !n.is_finite() || !(min..=max).contains(&n) {
        return Err(ConfigError::InvalidField);
    }
    Ok(Duration::from_secs_f64(n))
}
fn text(
    value: &Value,
    key: &str,
    default: &str,
    max: usize,
    empty: bool,
) -> Result<String, ConfigError> {
    let s = match value.get(key) {
        None => default,
        Some(value) => value.as_str().ok_or(ConfigError::InvalidField)?,
    };
    if s.chars().take(max + 1).count() > max || (!empty && s.trim().is_empty()) || s.contains('\0')
    {
        return Err(ConfigError::InvalidField);
    }
    Ok(s.to_owned())
}
fn identifier(value: &Value, key: &str, default: &str) -> Result<String, ConfigError> {
    let id = text(value, key, default, 64, false)?;
    if id.chars().any(char::is_control) {
        return Err(ConfigError::InvalidField);
    }
    Ok(id)
}
fn read_port(value: &Value, key: &str, default: u16) -> Result<u16, ConfigError> {
    Ok(integer(value, key, u64::from(default), 1, 65535)? as u16)
}
fn loopback(value: &Value, key: &str) -> Result<(), ConfigError> {
    match value.get(key) {
        None => Ok(()),
        Some(Value::String(host)) if host == "127.0.0.1" || host == "localhost" => Ok(()),
        _ => Err(ConfigError::InvalidField),
    }
}

fn private_file(path: &Path, write: bool, error: ConfigError) -> Result<File, ConfigError> {
    let file = OpenOptions::new()
        .read(true)
        .write(write)
        .custom_flags(O_NOFOLLOW | 0x800)
        .open(path)
        .map_err(|_| error)?;
    let metadata = file.metadata().map_err(|_| error)?;
    let uid = fs::metadata("/proc/self").map_err(|_| error)?.uid();
    if !metadata.is_file() || metadata.uid() != uid || metadata.mode() & 0o777 != 0o600 {
        return Err(error);
    }
    Ok(file)
}
fn bounded_json(mut file: File) -> Result<Value, ConfigError> {
    if file.metadata().map_err(|_| ConfigError::InvalidJson)?.len() > MAX_CONFIG_BYTES {
        return Err(ConfigError::TooLarge);
    }
    let mut bytes = Vec::new();
    file.by_ref()
        .take(MAX_CONFIG_BYTES + 1)
        .read_to_end(&mut bytes)
        .map_err(|_| ConfigError::InvalidJson)?;
    if bytes.len() as u64 > MAX_CONFIG_BYTES {
        return Err(ConfigError::TooLarge);
    }
    serde_json::from_slice(&bytes).map_err(|_| ConfigError::InvalidJson)
}
fn relative_to(root: &Path, value: &Path) -> PathBuf {
    if value.is_absolute() {
        value.to_path_buf()
    } else {
        root.join(value)
    }
}
fn memory(value: &Value) -> Result<CharacterSettings, ConfigError> {
    let settings = section(value, "memory")?;
    let mut replies = BTreeMap::new();
    if let Some(value) = settings.get("quick_replies") {
        let object = value.as_object().ok_or(ConfigError::InvalidField)?;
        if object.len() > 100 {
            return Err(ConfigError::InvalidField);
        }
        for (key, answer) in object {
            let answer = answer.as_str().ok_or(ConfigError::InvalidField)?;
            let key = key.trim();
            let answer = answer.trim();
            if key.is_empty()
                || key.chars().take(161).count() > 160
                || answer.is_empty()
                || answer.chars().take(1001).count() > 1000
                || key.chars().any(char::is_control)
                || answer.contains('\0')
                || replies.insert(key.to_owned(), answer.to_owned()).is_some()
            {
                return Err(ConfigError::InvalidField);
            }
        }
    }
    Ok(CharacterSettings {
        enabled: flag(settings, "enabled", true)?,
        persist: flag(settings, "persist", true)?,
        max_turns: integer(settings, "max_turns", 32, 1, 50)? as usize,
        facts: text(settings, "facts", "", 6000, true)?,
        quick_replies: replies,
    })
}
fn autonomy(
    value: &Value,
    fallback: Duration,
    default_goal: &str,
) -> Result<Autonomy, ConfigError> {
    let settings = section(value, "autonomy")?;
    let enabled = flag(settings, "enabled", false)?;
    let goal = text(settings, "goal", default_goal, 2000, !enabled)?;
    Ok(Autonomy {
        enabled,
        interval: seconds(settings, "interval_seconds", fallback, 1.0, 300.0)?,
        goal,
    })
}
fn stage_port(value: &Value) -> Result<u16, ConfigError> {
    let Some(programs) = value.get("coordination_program") else {
        return Ok(12345);
    };
    let programs = programs.as_array().ok_or(ConfigError::InvalidField)?;
    for program in programs {
        if program.get("enable").and_then(Value::as_bool) != Some(true) {
            continue;
        }
        let Some(args) = program.get("parameters").and_then(Value::as_array) else {
            continue;
        };
        if !args.first().and_then(Value::as_str).is_some_and(|p| {
            Path::new(p)
                .file_name()
                .is_some_and(|n| n == "serve_linux_live2d.py")
        }) {
            continue;
        }
        if let Some(index) = args.iter().position(|arg| arg.as_str() == Some("--port")) {
            return args
                .get(index + 1)
                .and_then(Value::as_str)
                .and_then(|v| v.parse::<u16>().ok())
                .filter(|v| *v != 0)
                .ok_or(ConfigError::InvalidField);
        }
    }
    Ok(12345)
}
fn thinking_level(
    value: &Value,
    key: &str,
    default: ThinkingLevel,
) -> Result<ThinkingLevel, ConfigError> {
    match value.get(key) {
        None => Ok(default),
        Some(Value::String(level)) => match level.as_str() {
            "off" => Ok(ThinkingLevel::Off),
            "low" => Ok(ThinkingLevel::Low),
            "high" => Ok(ThinkingLevel::High),
            "max" => Ok(ThinkingLevel::Max),
            _ => Err(ConfigError::InvalidField),
        },
        _ => Err(ConfigError::InvalidField),
    }
}

impl HostConfig {
    /// Read only the saved cast projection; invalid/unsafe updates never reveal
    /// hidden actors by falling back to an earlier or more permissive value.
    pub fn current_cast(&self) -> Result<[bool; 2], ConfigError> {
        let value = bounded_json(private_file(
            &self.config_path,
            false,
            ConfigError::UnsafeConfig,
        )?)?;
        if !value.is_object() {
            return Err(ConfigError::InvalidJson);
        }
        let stage = section(&value, "stage")?;
        match stage.get("cast") {
            None => Ok([true, true]),
            Some(Value::String(cast)) => match cast.as_str() {
                "main" => Ok([true, false]),
                "pet" => Ok([false, true]),
                "both" => Ok([true, true]),
                _ => Err(ConfigError::InvalidField),
            },
            _ => Err(ConfigError::InvalidField),
        }
    }

    pub fn load(
        root: &Path,
        config_path: &Path,
        python: &Path,
        port_override: Option<u16>,
        mock_provider: bool,
        no_audio: bool,
    ) -> Result<Self, ConfigError> {
        let root = fs::canonicalize(root).map_err(|_| ConfigError::InvalidRoot)?;
        if !root.is_dir() {
            return Err(ConfigError::InvalidRoot);
        }
        let config_path = relative_to(&root, config_path);
        let value = bounded_json(private_file(
            &config_path,
            false,
            ConfigError::UnsafeConfig,
        )?)?;
        if !value.is_object() {
            return Err(ConfigError::InvalidJson);
        }
        let python = relative_to(&root, python);
        let metadata = fs::metadata(&python).map_err(|_| ConfigError::InvalidPython)?;
        if !metadata.is_file() || metadata.mode() & 0o111 == 0 {
            return Err(ConfigError::InvalidPython);
        }
        // Keep the venv invocation path: canonicalizing it would select system Python.
        let webui = section(&value, "webui")?;
        loopback(webui, "ip")?;
        loopback(&value, "api_ip")?;
        let port = match port_override {
            Some(0) => return Err(ConfigError::InvalidField),
            Some(n) => n,
            None => read_port(&value, "api_port", 8082)?,
        };
        let callback_port = read_port(webui, "port", 8081)?;
        if port == callback_port {
            return Err(ConfigError::InvalidField);
        }
        let db = section(&value, "database")?;
        let path = text(db, "path", "", 4096, false)?;
        let database = relative_to(&root, Path::new(&path));
        drop(private_file(&database, true, ConfigError::UnsafeDatabase)?);
        let database = fs::canonicalize(database).map_err(|_| ConfigError::UnsafeDatabase)?;
        let storage = section(&value, "runtime_storage")?;
        let runtime_storage_enabled = flag(storage, "enabled", false)?;
        let main = section(&value, "chatgpt")?;
        let pet = section(&value, "small_character")?;
        let mut actor_memory = [memory(main)?, memory(pet)?];
        if !runtime_storage_enabled {
            for settings in &mut actor_memory {
                settings.persist = false;
            }
        }
        let actor_ids = [
            identifier(main, "character_id", "main")?,
            identifier(pet, "character_id", "pet")?,
        ];
        let channels = [
            identifier(main, "channel", "live")?,
            identifier(pet, "channel", "live")?,
        ];
        if actor_ids[0] == actor_ids[1] && channels[0] == channels[1] {
            return Err(ConfigError::ScopeCollision);
        }
        let personas = [
            text(main, "preset", "你是大鲸鱼。", 16384, false)?,
            text(pet, "preset", "你是小鲸鱼。", 16384, false)?,
        ];
        let model = text(
            main,
            "model",
            if mock_provider { "mock" } else { "" },
            256,
            false,
        )?;
        if model.chars().any(char::is_control) {
            return Err(ConfigError::InvalidField);
        }
        let settings = section(&value, "runtime_control")?;
        let player = section(&value, "play_audio")?;
        let runtime = RuntimeConfig {
            max_pending: integer(settings, "max_pending", 8, 1, 100)? as usize,
            min_input_interval: seconds(
                settings,
                "min_interval_seconds",
                Duration::from_secs(1),
                0.0,
                60.0,
            )?,
            min_speech_interval: seconds(
                settings,
                "min_speech_interval_seconds",
                Duration::ZERO,
                0.0,
                60.0,
            )?,
            request_limit: integer(main, "request_limit", 0, 0, 1000)?,
            start_paused: flag(settings, "start_paused", true)?,
            supported_player: no_audio || text(player, "player", "pygame", 64, false)? == "pygame",
        };
        let game = section(&value, "game_agent")?;
        let tools = section(game, "broadcast_tools")?;
        let music_tools = flag(tools, "enable", false)?;
        let core = CoreConfig {
            history_turns: actor_memory.iter().map(|m| m.max_turns).max().unwrap_or(32),
            max_output_tokens: integer(main, "max_tokens", 8192, 32, 32768)? as u32,
            music_tools,
            music_actions: if music_tools {
                vec![MusicTool::Play, MusicTool::Skip, MusicTool::Volume]
            } else {
                Vec::new()
            },
            ..CoreConfig::default()
        };
        let defaults = ThinkingPolicy::default();
        let thinking_settings = section(&value, "thinking")?;
        let thinking = ThinkingPolicy {
            chat: thinking_level(thinking_settings, "chat", defaults.chat)?,
            game_planning: thinking_level(
                thinking_settings,
                "game_planning",
                defaults.game_planning,
            )?,
            memory_extraction: thinking_level(
                thinking_settings,
                "memory_extraction",
                defaults.memory_extraction,
            )?,
        };
        let main_autonomy = autonomy(
            game,
            Duration::from_secs(10),
            "观察当前画面，自行决定下一步，继续经营；有需要时简短解说。",
        )?;
        let pet_autonomy = autonomy(
            pet,
            main_autonomy.interval,
            "观察当前直播内容，按自己的想法简短互动。",
        )?;
        let safety = section(&value, "content_safety")?;
        let mut content_safety = Map::new();
        for key in ["private_terms", "blocked_terms", "allowed_terms"] {
            content_safety.insert(
                key.into(),
                safety
                    .get(key)
                    .cloned()
                    .unwrap_or_else(|| Value::Array(Vec::new())),
            );
        }
        let content_safety = Value::Object(content_safety);
        let library = OpenOptions::new()
            .read(true)
            .custom_flags(O_NOFOLLOW | 0x800)
            .open(root.join("configs/broadcast_rules.json"))
            .map_err(|_| ConfigError::PolicyUnavailable)?;
        if !library
            .metadata()
            .map_err(|_| ConfigError::PolicyUnavailable)?
            .is_file()
        {
            return Err(ConfigError::PolicyUnavailable);
        }
        let library = bounded_json(library).map_err(|_| ConfigError::PolicyUnavailable)?;
        if !Policy::from_json(&library, Some(&content_safety)).ready() {
            return Err(ConfigError::PolicyUnavailable);
        }
        let stage_port = stage_port(&value)?;
        let companion_events_enabled =
            flag(section(&value, "companion_events")?, "enabled", false)?;
        let gift_tiers = GiftTiers::from_config(
            section(&value, "broadcast_interactions")?.get("gift_tier_thresholds"),
        )
        .ok_or(ConfigError::InvalidField)?;
        if stage_port == port || stage_port == callback_port {
            return Err(ConfigError::InvalidField);
        }
        Ok(Self {
            root,
            config_path,
            python,
            port,
            origins: vec![
                format!("http://127.0.0.1:{callback_port}"),
                format!("http://127.0.0.1:{port}"),
            ],
            stage_origin: format!("http://127.0.0.1:{stage_port}"),
            callback_port,
            database,
            runtime_storage_enabled,
            runtime,
            core,
            model,
            personas,
            actor_ids,
            channels,
            actor_memory,
            thinking,
            autonomy: [main_autonomy, pet_autonomy],
            content_safety,
            policy_library: library,
            mock_provider,
            no_audio,
            companion_events_enabled,
            gift_tiers,
        })
    }
}
