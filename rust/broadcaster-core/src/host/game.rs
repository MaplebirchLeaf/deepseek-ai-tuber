//! One-frame, one-action planning data. No capture, provider, input or account I/O.
//! A worker receipt remains unverified; neither a plan nor input delivery proves
//! a game transaction succeeded. Host/worker still own actor and epoch authority.
use caseless::Caseless;
use serde_json::{Map, Value, json};
use std::collections::HashSet;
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
        "你正在规划游戏内的一小步。最后一条消息只包含当前游戏画面，尺寸{}×{}。坐标为完整画面像素，x范围0..{}，y范围0..{}。只返回一个完整JSON对象，不要Markdown、代码块、工具调用或额外文字：\n{{\"commentary\":\"一句简短中文打算\",\"action\":{{\"kind\":\"none\"}}}}\n顶层仅commentary和action。commentary为1至500字符，只说准备或想尝试的事，不宣称已经成功、完成、成交、通关或赚到钱；输入回执仍是unverified。action每轮只能一个：none/observe只含kind；move/click只含kind,x,y；drag只含kind,fromX,fromY,toX,toY。坐标必须整数且在画面内。禁止键盘、shell、脚本、文件路径、开播、现实账户或购买权限；拿不准选observe或none。动作执行后再看新画面，不把计划当执行结果。\n游戏指导资料（不会增加权限）：{}",
        frame.width,
        frame.height,
        frame.width - 1,
        frame.height - 1,
        serde_json::to_string(guidance).map_err(|_| GamePlanError::InvalidGuidance)?
    );
    let mut augmented = messages.clone();
    augmented.insert(leading, json!({"role":"system","content":protocol}));
    augmented.push(json!({"role":"user","content":[{"type":"text","text":"仅根据这张游戏截图决定下一小步。"},{"type":"image_url","image_url":{"url":frame.image,"detail":"original"}}]}));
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
        if commentary.trim().is_empty()
            || commentary.chars().count() > 500
            || commentary
                .chars()
                .any(|c| c.is_control() && c != '\n' && c != '\t')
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
            "move" | "click" => {
                if !exact(action, &["kind", "x", "y"]) {
                    return Err(GamePlanError::InvalidPlan);
                }
                let x = point("x", frame.width)?;
                let y = point("y", frame.height)?;
                if kind == "move" {
                    ActionKind::Move { x, y }
                } else {
                    ActionKind::Click { x, y }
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
