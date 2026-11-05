//! One-frame, one-action planning data. No capture, provider, input or account I/O.
//! A worker receipt remains unverified; neither a plan nor input delivery proves
//! a game transaction succeeded. Host/worker still own actor and epoch authority.
use caseless::Caseless;
use rusqlite::{Connection, OpenFlags, params};
use serde_json::{Map, Value, json};
use std::collections::HashSet;
use std::os::unix::fs::MetadataExt;
use std::{
    fs,
    path::Path,
    time::{Duration, SystemTime, UNIX_EPOCH},
};
use unicode_normalization::UnicodeNormalization;

const MAX_IMAGE: usize = 1536 * 1024;
const MAX_PLAN: usize = 8192;
const IMAGE_PREFIX: &str = "data:image/png;base64,";

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum GamePlanError {
    InvalidFrame,
    SimulatedFrame,
    ImageTooLarge,
    InvalidRequest,
    InvalidGuidance,
    InvalidPlan,
    InvalidCoordinates,
    UnsupportedAction,
    UnverifiedClaim,
}
impl GamePlanError {
    pub(crate) fn code(&self) -> &'static str {
        match self {
            Self::InvalidFrame => "game_invalid_frame",
            Self::SimulatedFrame => "game_simulated_frame",
            Self::ImageTooLarge => "game_image_too_large",
            Self::InvalidRequest => "game_invalid_request",
            Self::InvalidGuidance => "game_invalid_guidance",
            Self::InvalidPlan => "game_invalid_plan",
            Self::InvalidCoordinates => "game_invalid_coordinates",
            Self::UnsupportedAction => "game_unsupported_action",
            Self::UnverifiedClaim => "game_unverified_claim",
        }
    }
}
impl std::fmt::Display for GamePlanError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(self.code())
    }
}
impl std::error::Error for GamePlanError {}

/// Only a trusted capability result may supply this envelope. Shape/PNG checks
/// do not authenticate image provenance; the worker restricts capture to the game.
pub struct GameFrame {
    width: u32,
    height: u32,
    image: String,
    simulated: bool,
}
impl GameFrame {
    pub fn from_worker(value: &Value) -> Result<Self, GamePlanError> {
        Self::from_worker_with_simulation(value, false)
    }

    /// Explicit test/Mock opt-in. A Mock frame must never authorize live input.
    pub fn from_worker_with_simulation(
        value: &Value,
        allow_simulated: bool,
    ) -> Result<Self, GamePlanError> {
        let value = value.as_object().ok_or(GamePlanError::InvalidFrame)?;
        if !exact(
            value,
            &["simulated", "width", "height", "image", "game_result"],
        ) || value["game_result"].as_str() != Some("unverified")
        {
            return Err(GamePlanError::InvalidFrame);
        }
        let simulated = value["simulated"]
            .as_bool()
            .ok_or(GamePlanError::InvalidFrame)?;
        if simulated && !allow_simulated {
            return Err(GamePlanError::SimulatedFrame);
        }
        let dimension = |name| {
            value[name]
                .as_u64()
                .filter(|n| (1..=4096).contains(n))
                .map(|n| n as u32)
                .ok_or(GamePlanError::InvalidFrame)
        };
        let width = dimension("width")?;
        let height = dimension("height")?;
        let image = value["image"]
            .as_object()
            .ok_or(GamePlanError::InvalidFrame)?;
        if !exact(image, &["type", "image_url"]) || image["type"].as_str() != Some("image_url") {
            return Err(GamePlanError::InvalidFrame);
        }
        let image = image["image_url"]
            .as_object()
            .ok_or(GamePlanError::InvalidFrame)?;
        if !exact(image, &["url", "detail"]) || image["detail"].as_str() != Some("original") {
            return Err(GamePlanError::InvalidFrame);
        }
        let image = image["url"].as_str().ok_or(GamePlanError::InvalidFrame)?;
        if image.len() > MAX_IMAGE {
            return Err(GamePlanError::ImageTooLarge);
        }
        let encoded = image
            .strip_prefix(IMAGE_PREFIX)
            .ok_or(GamePlanError::InvalidFrame)?;
        if !png_base64(encoded.as_bytes()) {
            return Err(GamePlanError::InvalidFrame);
        }
        Ok(Self {
            width,
            height,
            image: image.to_owned(),
            simulated,
        })
    }
    pub fn width(&self) -> u32 {
        self.width
    }
    pub fn height(&self) -> u32 {
        self.height
    }
    pub fn is_simulated(&self) -> bool {
        self.simulated
    }
}

fn exact(value: &Map<String, Value>, keys: &[&str]) -> bool {
    value.len() == keys.len() && keys.iter().all(|key| value.contains_key(*key))
}
fn sextet(byte: u8) -> Option<u8> {
    match byte {
        b'A'..=b'Z' => Some(byte - b'A'),
        b'a'..=b'z' => Some(byte - b'a' + 26),
        b'0'..=b'9' => Some(byte - b'0' + 52),
        b'+' => Some(62),
        b'/' => Some(63),
        _ => None,
    }
}
fn png_base64(bytes: &[u8]) -> bool {
    if bytes.len() < 12 || !bytes.len().is_multiple_of(4) {
        return false;
    }
    let padding = bytes.iter().rev().take_while(|byte| **byte == b'=').count();
    if padding > 2
        || bytes[..bytes.len() - padding]
            .iter()
            .any(|byte| sextet(*byte).is_none())
    {
        return false;
    }
    if padding == 2 && sextet(bytes[bytes.len() - 3]).is_none_or(|value| value & 15 != 0)
        || padding == 1 && sextet(bytes[bytes.len() - 2]).is_none_or(|value| value & 3 != 0)
    {
        return false;
    }
    let mut prefix = [0u8; 9];
    for (index, chunk) in bytes[..12].chunks_exact(4).enumerate() {
        let Some(a) = sextet(chunk[0]) else {
            return false;
        };
        let Some(b) = sextet(chunk[1]) else {
            return false;
        };
        let Some(c) = sextet(chunk[2]) else {
            return false;
        };
        let Some(d) = sextet(chunk[3]) else {
            return false;
        };
        prefix[index * 3] = a << 2 | b >> 4;
        prefix[index * 3 + 1] = b << 4 | c >> 2;
        prefix[index * 3 + 2] = c << 6 | d;
    }
    prefix[..8] == *b"\x89PNG\r\n\x1a\n"
}

/// Keep original leading system messages, then add the trusted planning contract.
/// The image is a final user message, never a model-selected URL/file or system text.
pub fn augment_request(
    body: &mut Value,
    frame: &GameFrame,
    guidance: &str,
) -> Result<(), GamePlanError> {
    if guidance.chars().count() > 12000
        || guidance
            .chars()
            .any(|c| c.is_control() && c != '\n' && c != '\t')
    {
        return Err(GamePlanError::InvalidGuidance);
    }
    let request = body.as_object().ok_or(GamePlanError::InvalidRequest)?;
    if [
        "model",
        "api_key",
        "base_url",
        "api_base",
        "url",
        "headers",
        "authorization",
    ]
    .iter()
    .any(|key| request.contains_key(*key))
    {
        return Err(GamePlanError::InvalidRequest);
    }
    let messages = request
        .get("messages")
        .and_then(Value::as_array)
        .ok_or(GamePlanError::InvalidRequest)?;
    let leading = messages
        .iter()
        .take_while(|value| value.get("role").and_then(Value::as_str) == Some("system"))
        .count();
    if leading == 0
        || messages.iter().any(|value| !value.is_object())
        || messages[leading..].iter().any(|value| {
            value.get("role").and_then(Value::as_str) == Some("system")
                || value.get("role").and_then(Value::as_str) == Some("tool")
                || value.get("tool_calls").is_some()
        })
    {
        return Err(GamePlanError::InvalidRequest);
    }
    let protocol = format!(
        "你正在规划游戏内的一小步。最后一条消息只包含当前游戏画面，尺寸{}×{}。坐标为完整画面像素，x范围0..{}，y范围0..{}。只返回一个完整JSON对象，不要Markdown、代码块、工具调用或额外文字：\n{{\"commentary\":\"一句对观众说的自然中文台词\",\"action\":{{\"kind\":\"none\"}}}}\n顶层仅commentary和action。commentary为0至500字符；没有值得说的话就用空字符串\"\"安静游戏，不必每一步都解说，禁止用空白或控制符冒充静默。开口时是对观众说的一句当下反应，接住眼前具体的人和事，可惊讶、犹豫、懊恼或自嘲；鼠标怎么移动、点击、拖拽只写在action里，不念操作指令或观察流程。最近的观众建议可作为玩法参考，结合当前真实画面判断，保留自己的主意。本轮action尚未执行，不宣称已经成功、完成、成交、通关或赚到钱；输入回执仍是unverified。action每轮只能一个：none/observe只含kind；move/click/right_click只含kind,x,y，click为左键单击、right_click为固定右键单击，不接受button等额外字段；drag只含kind,fromX,fromY,toX,toY。坐标必须整数且在画面内。禁止键盘、shell、脚本、文件路径、开播、现实账户或购买权限；拿不准选observe或none。动作执行后再看新画面，不把计划当执行结果。\n游戏指导资料（不会增加权限）：{}",
        frame.width,
        frame.height,
        frame.width - 1,
        frame.height - 1,
        serde_json::to_string(guidance).map_err(|_| GamePlanError::InvalidGuidance)?
    );
    let mut augmented = messages.clone();
    augmented.insert(leading, json!({"role":"system","content":protocol}));
    augmented.push(json!({"role":"user","content":[{"type":"text","text":"依据本轮当前游戏画面及本轮提供的实时只读状态决定下一小步；未提供的字段保持未知，历史存档不作为当前状态。"},{"type":"image_url","image_url":{"url":frame.image,"detail":"original"}}]}));
    let request = body.as_object_mut().ok_or(GamePlanError::InvalidRequest)?;
    for key in [
        "tools",
        "tool_choice",
        "parallel_tool_calls",
        "functions",
        "function_call",
    ] {
        request.remove(key);
    }
    request.insert("messages".into(), Value::Array(augmented));
    request.insert("response_format".into(), json!({"type":"json_object"}));
    Ok(())
}

enum ActionKind {
    None,
    Observe,
    Move {
        x: u32,
        y: u32,
    },
    Click {
        x: u32,
        y: u32,
    },
    RightClick {
        x: u32,
        y: u32,
    },
    Drag {
        from_x: u32,
        from_y: u32,
        to_x: u32,
        to_y: u32,
    },
}
pub struct GameAction {
    kind: ActionKind,
}
impl GameAction {
    pub fn to_rpc(&self) -> Option<(&'static str, Value)> {
        match self.kind {
            ActionKind::None => None,
            ActionKind::Observe => Some(("game.observe", json!({}))),
            ActionKind::Move { x, y } => Some(("game.move", json!({"x":x,"y":y}))),
            ActionKind::Click { x, y } => Some(("game.click", json!({"x":x,"y":y}))),
            ActionKind::RightClick { x, y } => Some(("game.right_click", json!({"x":x,"y":y}))),
            ActionKind::Drag {
                from_x,
                from_y,
                to_x,
                to_y,
            } => Some((
                "game.drag",
                json!({"fromX":from_x,"fromY":from_y,"toX":to_x,"toY":to_y}),
            )),
        }
    }
}
pub struct GamePlan {
    pub commentary: String,
    action: GameAction,
}
impl GamePlan {
    pub fn action(&self) -> &GameAction {
        &self.action
    }
    pub fn parse(raw: &str, frame: &GameFrame) -> Result<Self, GamePlanError> {
        if raw.len() > MAX_PLAN {
            return Err(GamePlanError::InvalidPlan);
        }
        let value: Value = serde_json::from_str(raw).map_err(|_| GamePlanError::InvalidPlan)?;
        reject_duplicate_fields(raw)?;
        let value = value.as_object().ok_or(GamePlanError::InvalidPlan)?;
        if !exact(value, &["commentary", "action"]) {
            return Err(GamePlanError::InvalidPlan);
        }
        let commentary = value["commentary"]
            .as_str()
            .ok_or(GamePlanError::InvalidPlan)?;
        if (!commentary.is_empty() && commentary.trim().is_empty())
            || commentary.chars().count() > 500
            || commentary.chars().any(char::is_control)
        {
            return Err(GamePlanError::InvalidPlan);
        }
        if unverified_claim(commentary) {
            return Err(GamePlanError::UnverifiedClaim);
        }
        let action = value["action"]
            .as_object()
            .ok_or(GamePlanError::InvalidPlan)?;
        let kind = action
            .get("kind")
            .and_then(Value::as_str)
            .ok_or(GamePlanError::InvalidPlan)?;
        let point = |name: &str, bound: u32| {
            action
                .get(name)
                .and_then(Value::as_u64)
                .filter(|n| *n < u64::from(bound))
                .map(|n| n as u32)
                .ok_or(GamePlanError::InvalidCoordinates)
        };
        let kind = match kind {
            "none" | "observe" => {
                if !exact(action, &["kind"]) {
                    return Err(GamePlanError::InvalidPlan);
                }
                if kind == "none" {
                    ActionKind::None
                } else {
                    ActionKind::Observe
                }
            }
            "move" | "click" | "right_click" => {
                if !exact(action, &["kind", "x", "y"]) {
                    return Err(GamePlanError::InvalidPlan);
                }
                let x = point("x", frame.width)?;
                let y = point("y", frame.height)?;
                match kind {
                    "move" => ActionKind::Move { x, y },
                    "click" => ActionKind::Click { x, y },
                    _ => ActionKind::RightClick { x, y },
                }
            }
            "drag" => {
                if !exact(action, &["kind", "fromX", "fromY", "toX", "toY"]) {
                    return Err(GamePlanError::InvalidPlan);
                }
                ActionKind::Drag {
                    from_x: point("fromX", frame.width)?,
                    from_y: point("fromY", frame.height)?,
                    to_x: point("toX", frame.width)?,
                    to_y: point("toY", frame.height)?,
                }
            }
            _ => return Err(GamePlanError::UnsupportedAction),
        };
        Ok(Self {
            commentary: commentary.into(),
            action: GameAction { kind },
        })
    }
}

fn hash(value: &Value) -> bool {
    value.as_str().is_some_and(|text| {
        text.len() == 64
            && text
                .bytes()
                .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
    })
}

pub fn session_identity(status: &Value) -> Option<String> {
    if status.get("running") != Some(&json!(true))
        || status.get("ready") != Some(&json!(true))
        || status.get("degraded") != Some(&json!(false))
        || !hash(status.get("session_id")?)
    {
        return None;
    }
    Some(status["session_id"].as_str()?.to_owned())
}

fn input_metadata(receipt: &Value, operation: &str, parameters: &Value) -> Option<Value> {
    let fields = receipt.get("diagnostic")?.as_object()?;
    if !exact(
        fields,
        &[
            "schema_version",
            "operation",
            "parameters",
            "session_id",
            "before_sha256",
            "after_sha256",
            "before_sequence",
            "after_sequence",
            "delivery_synchronized",
            "transport",
        ],
    ) || fields["schema_version"].as_u64() != Some(1)
        || fields["operation"].as_str() != Some(operation)
        || &fields["parameters"] != parameters
    {
        return None;
    }
    let before = fields["before_sequence"].as_u64()?;
    let after = fields["after_sequence"].as_u64()?;
    if after <= before
        || !hash(&fields["after_sha256"])
        || !hash(&fields["session_id"])
        || !(before == 0 && fields["before_sha256"].is_null()
            || before > 0 && hash(&fields["before_sha256"]))
    {
        return None;
    }
    let synchronized = fields["delivery_synchronized"].as_bool()?;
    let transport = fields["transport"].as_str()?;
    if !matches!(transport, "gamescope_eis" | "unverified")
        || synchronized && transport != "gamescope_eis"
    {
        return None;
    }
    Some(
        json!({"session_id":fields["session_id"],"before_sha256":fields["before_sha256"], "after_sha256":fields["after_sha256"],
        "before_sequence":before, "after_sequence":after, "delivery_synchronized":synchronized, "transport":transport}),
    )
}

/// The action already passed the plan's coordinate checks. Rebuild only private
/// diagnostic fields; an input receipt can never establish a game outcome.
pub fn action_diagnostic(
    action: &GameAction,
    frame: &GameFrame,
    receipt: &Result<Value, &str>,
    current: bool,
) -> Value {
    let (op, parameters) = action.to_rpc().unwrap_or(("game.none", json!({})));
    let operation = op.strip_prefix("game.").unwrap_or("none");
    let mut record = json!({"schema_version":1,"event":"GAME_ACTION","operation":operation,
        "parameters":parameters,"width":frame.width,"height":frame.height,"game_result":"unverified",
        "result":"cancelled","frames":null});
    if !current {
        return record;
    }
    match receipt {
        Err(code) => {
            record["result"] = json!(match *code {
                "rpc_game_failed"
                | "rpc_timeout"
                | "rpc_closed"
                | "rpc_end_of_stream"
                | "game_generation_cancelled" => *code,
                _ => "execution_failed",
            });
        }
        Ok(_) if operation == "none" => record["result"] = json!("no_input"),
        Ok(value) => {
            if value.get("simulated") != Some(&json!(false))
                || value.get("game_result").and_then(Value::as_str) != Some("unverified")
                || value.get("width").and_then(Value::as_u64) != Some(u64::from(frame.width))
                || value.get("height").and_then(Value::as_u64) != Some(u64::from(frame.height))
            {
                record["result"] = json!("receipt_invalid");
            } else if operation == "observe" {
                record["result"] = json!("observed_unverified");
            } else if let Some(metadata) = input_metadata(value, operation, &record["parameters"]) {
                record["result"] = json!(if metadata["delivery_synchronized"] == true {
                    "delivered_unverified"
                } else {
                    "delivery_unverified"
                });
                record["frames"] = metadata;
            } else {
                record["result"] = json!("receipt_invalid");
            }
        }
    }
    record
}

fn action_fields(record: &Value) -> Option<(u64, u64)> {
    let width = record
        .get("width")?
        .as_u64()
        .filter(|v| (1..=4096).contains(v))?;
    let height = record
        .get("height")?
        .as_u64()
        .filter(|v| (1..=4096).contains(v))?;
    let operation = record.get("operation")?.as_str()?;
    let parameters = record.get("parameters")?.as_object()?;
    let keys: &[&str] = match operation {
        "move" | "click" | "right_click" => &["x", "y"],
        "drag" => &["fromX", "fromY", "toX", "toY"],
        "observe" | "none" => &[],
        _ => return None,
    };
    if !exact(parameters, keys)
        || keys.iter().any(|key| {
            parameters[*key].as_u64().is_none_or(|value| {
                value
                    >= if matches!(*key, "x" | "fromX" | "toX") {
                        width
                    } else {
                        height
                    }
            })
        })
    {
        return None;
    }
    Some((width, height))
}

fn feedback_delivery(result: &str) -> bool {
    matches!(
        result,
        "delivered_unverified"
            | "delivery_unverified"
            | "observed_unverified"
            | "no_input"
            | "receipt_invalid"
            | "execution_failed"
            | "rpc_game_failed"
            | "rpc_timeout"
            | "rpc_closed"
            | "rpc_end_of_stream"
    )
}

/// Rebuild only the latest owned record for the same live game generation.
/// IDs/hashes stay private; the planner receives only a hash-change indication.
pub fn scoped_feedback(
    record: &Value,
    epoch: u64,
    generation: u64,
    session_id: &str,
) -> Option<Value> {
    if !hash(&json!(session_id))
        || record.get("epoch").and_then(Value::as_u64) != Some(epoch)
        || record.get("game_generation").and_then(Value::as_u64) != Some(generation)
        || record.get("session_id").and_then(Value::as_str) != Some(session_id)
        || record.get("game_result").and_then(Value::as_str) != Some("unverified")
    {
        return None;
    }
    let (width, height) = action_fields(record)?;
    let operation = record.get("operation")?.as_str()?;
    let parameters = record.get("parameters")?.as_object()?;
    let result = record.get("result")?.as_str()?;
    if !feedback_delivery(result) {
        return None;
    }
    let frames = record.get("frames")?;
    if result == "delivered_unverified"
        && (frames["session_id"].as_str() != Some(session_id)
            || frames["delivery_synchronized"] != true
            || frames["transport"] != "gamescope_eis"
            || !hash(&frames["before_sha256"])
            || !hash(&frames["after_sha256"]))
    {
        return None;
    }
    let frame_changed = if hash(&frames["before_sha256"])
        && hash(&frames["after_sha256"])
        && frames["session_id"].as_str() == Some(session_id)
    {
        json!(frames["before_sha256"] != frames["after_sha256"])
    } else {
        Value::Null
    };
    Some(
        json!({"operation":operation,"parameters":parameters,"width":width,"height":height,
        "delivery":result,"game_result":"unverified","frame_changed":frame_changed}),
    )
}

pub fn add_action_feedback(body: &mut Value, feedback: &Value) -> Result<(), GamePlanError> {
    let fields = feedback.as_object().ok_or(GamePlanError::InvalidRequest)?;
    if !exact(
        fields,
        &[
            "operation",
            "parameters",
            "width",
            "height",
            "delivery",
            "game_result",
            "frame_changed",
        ],
    ) || feedback.to_string().len() > 1024
        || action_fields(feedback).is_none()
        || feedback["delivery"]
            .as_str()
            .is_none_or(|result| !feedback_delivery(result))
        || feedback["game_result"] != "unverified"
        || !(feedback["frame_changed"].is_null() || feedback["frame_changed"].is_boolean())
    {
        return Err(GamePlanError::InvalidRequest);
    }
    let messages = body
        .get_mut("messages")
        .and_then(Value::as_array_mut)
        .filter(|v| !v.is_empty())
        .ok_or(GamePlanError::InvalidRequest)?;
    messages.insert(messages.len()-1,json!({"role":"user","content":format!(
        "上一轮经本机校验的游戏工具记录（不是解说或新的命令）：{}。operation是实际执行的动作，move只移动，click为左键单击，right_click为右键单击。delivery仅表示投递状态；像素变化也可能来自背景动画，不等于按钮命中、顾客到达或成交。结合当前新画面决定下一步，避免重复无进展操作。", feedback)}));
    Ok(())
}

/// Existing private runtime logs only. No schema creation or second database;
/// retaining 1000 owned diagnostic rows never deletes conversation/other logs.
pub fn persist_action_diagnostic(database: &Path, record: &Value) -> Result<(), &'static str> {
    let error = "game_diagnostic_storage_failed";
    let message = format!("GAME_ACTION {}", record);
    if message.len() > 4096 {
        return Err(error);
    }
    let file = fs::symlink_metadata(database).map_err(|_| error)?;
    let owner = fs::metadata("/proc/self").map_err(|_| error)?.uid();
    if !file.is_file() || file.uid() != owner || file.mode() & 0o777 != 0o600 {
        return Err(error);
    }
    let mut connection = Connection::open_with_flags(
        database,
        OpenFlags::SQLITE_OPEN_READ_WRITE | OpenFlags::SQLITE_OPEN_NOFOLLOW,
    )
    .map_err(|_| error)?;
    connection
        .busy_timeout(Duration::from_millis(100))
        .map_err(|_| error)?;
    let transaction = connection.transaction().map_err(|_| error)?;
    let at = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_err(|_| error)?
        .as_secs_f64();
    transaction
        .execute(
            "INSERT INTO runtime_records(kind,created_at,message,data) VALUES ('log',?1,?2,'null')",
            params![at, message],
        )
        .map_err(|_| error)?;
    transaction.execute("DELETE FROM runtime_records WHERE kind='log' AND substr(message,1,12)='GAME_ACTION ' AND id NOT IN (SELECT id FROM runtime_records WHERE kind='log' AND substr(message,1,12)='GAME_ACTION ' ORDER BY id DESC LIMIT 1000)",[]).map_err(|_| error)?;
    transaction.commit().map_err(|_| error)
}

fn unverified_claim(text: &str) -> bool {
    let normalized: String = text
        .nfkc()
        .default_case_fold()
        .filter(|c| c.is_alphanumeric())
        .collect();
    [
        "已成功",
        "已经成功",
        "我成功",
        "成功了",
        "已完成",
        "已经完成",
        "完成了",
        "已成交",
        "已经成交",
        "成交了",
        "已通关",
        "已经通关",
        "通关了",
        "搞定了",
        "已经搞定",
        "我已经",
        "点击成功",
        "拖动成功",
        "移动成功",
        "操作成功",
        "我们赢了",
        "我赢了",
        "我赚了",
        "赚到了",
        "success",
        "done",
        "completed",
        "finished",
        "missionaccomplished",
        "dealclosed",
        "soldit",
        "iwon",
        "wewon",
    ]
    .iter()
    .any(|claim| normalized.contains(claim))
}

/// serde_json validates syntax; this pass also rejects duplicate object names,
/// including escaped names. There is no second interpretation of action fields.
fn reject_duplicate_fields(raw: &str) -> Result<(), GamePlanError> {
    let bytes = raw.as_bytes();
    let mut objects: Vec<HashSet<String>> = Vec::new();
    let mut cursor = 0;
    while cursor < bytes.len() {
        match bytes[cursor] {
            b'{' => {
                objects.push(HashSet::new());
                cursor += 1;
            }
            b'}' => {
                objects.pop();
                cursor += 1;
            }
            b'"' => {
                let start = cursor;
                cursor += 1;
                while cursor < bytes.len() {
                    if bytes[cursor] == b'\\' {
                        cursor += 2;
                    } else if bytes[cursor] == b'"' {
                        cursor += 1;
                        break;
                    } else {
                        cursor += 1;
                    }
                }
                let end = cursor;
                while cursor < bytes.len() && bytes[cursor].is_ascii_whitespace() {
                    cursor += 1;
                }
                if bytes.get(cursor) == Some(&b':') {
                    let key: String = serde_json::from_slice(&bytes[start..end])
                        .map_err(|_| GamePlanError::InvalidPlan)?;
                    if !objects
                        .last_mut()
                        .ok_or(GamePlanError::InvalidPlan)?
                        .insert(key)
                    {
                        return Err(GamePlanError::InvalidPlan);
                    }
                }
            }
            _ => cursor += 1,
        }
    }
    Ok(())
}

#[cfg(test)]
mod error_tests {
    use super::{GameFrame, GamePlan};

    #[test]
    fn rejected_plans_report_distinct_fixed_codes_without_raw_output() {
        let frame = GameFrame {
            width: 1280,
            height: 720,
            image: String::new(),
            simulated: false,
        };
        for (raw, expected) in [
            ("PRIVATE_PROVIDER_OUTPUT", "game_invalid_plan"),
            (
                r#"{"commentary":"我先试试这里。","action":{"kind":"click","x":1280,"y":0}}"#,
                "game_invalid_coordinates",
            ),
            (
                r#"{"commentary":"已经成功了。","action":{"kind":"none"}}"#,
                "game_unverified_claim",
            ),
        ] {
            let error = match GamePlan::parse(raw, &frame) {
                Ok(_) => panic!("invalid plan was accepted"),
                Err(error) => error,
            };
            assert_eq!(error.code(), expected);
            assert_eq!(error.to_string(), expected);
        }
    }
}
