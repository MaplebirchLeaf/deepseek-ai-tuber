//! Pure OpenAI-compatible JSON codec. Provider credentials and I/O live outside.
use crate::conversation::{
    Message, ModelReply, ModelRequest, MusicAction, MusicTool, StageTalent, ToolCall, ToolOutcome,
};
use serde_json::{Map, Value, json};
use std::fmt;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum CodecError {
    InvalidResponse,
    InvalidChoice,
    InvalidMessage,
    Incomplete,
    Refused,
    UnsupportedFinishReason,
    InvalidToolCall,
    UnknownTool,
    InvalidArguments,
}
impl fmt::Display for CodecError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(match self {
            Self::InvalidResponse => "invalid_completion_response",
            Self::InvalidChoice => "invalid_completion_choice",
            Self::InvalidMessage => "invalid_completion_message",
            Self::Incomplete => "incomplete_completion",
            Self::Refused => "refused_completion",
            Self::UnsupportedFinishReason => "unsupported_finish_reason",
            Self::InvalidToolCall => "invalid_tool_call",
            Self::UnknownTool => "unknown_tool",
            Self::InvalidArguments => "invalid_tool_arguments",
        })
    }
}
impl std::error::Error for CodecError {}

fn action_wire(action: &MusicAction) -> (&'static str, Value) {
    match action {
        MusicAction::Play { query } => ("music_play", json!({"query":query})),
        MusicAction::Skip => ("music_skip", json!({})),
        MusicAction::Pause => ("music_pause", json!({})),
        MusicAction::Resume => ("music_resume", json!({})),
        MusicAction::Volume { percent } => ("music_volume", json!({"percent":percent})),
        MusicAction::StagePerform { name } => ("stage_perform", json!({"name":name.name()})),
    }
}

fn outcome_wire(outcome: &ToolOutcome) -> Value {
    match outcome {
        ToolOutcome::Sent => json!({"status":"sent","completion":"unverified"}),
        ToolOutcome::Queued => json!({"status":"queued"}),
        ToolOutcome::Skipped => json!({"status":"skipped"}),
        ToolOutcome::Paused => json!({"status":"paused"}),
        ToolOutcome::Resumed => json!({"status":"resumed"}),
        ToolOutcome::Volume { percent } => json!({"status":"volume","percent":percent}),
        ToolOutcome::Unavailable => json!({"status":"unavailable"}),
        ToolOutcome::Rejected => json!({"status":"rejected"}),
    }
}

fn tool_schema(name: &str, description: &str, properties: Value, required: Value) -> Value {
    json!({"type":"function","function":{"name":name,"description":description,
        "parameters":{"type":"object","properties":properties,"required":required,"additionalProperties":false}}})
}

fn tools(actions: &[MusicTool]) -> Vec<Value> {
    let definitions = vec![
        tool_schema(
            "music_play",
            "按歌名或公开歌曲编号点歌，不访问本地文件或执行命令。",
            json!({"query":{"type":"string","minLength":1,"maxLength":120}}),
            json!(["query"]),
        ),
        tool_schema(
            "music_skip",
            "切换当前歌曲，不影响聊天语音。",
            json!({}),
            json!([]),
        ),
        tool_schema(
            "music_pause",
            "暂停音乐通道，不暂停聊天语音。",
            json!({}),
            json!([]),
        ),
        tool_schema(
            "music_resume",
            "恢复音乐通道，不改变聊天控制状态。",
            json!({}),
            json!([]),
        ),
        tool_schema(
            "music_volume",
            "设置音乐通道相对音量百分比，不调整聊天语音。",
            json!({"percent":{"type":"integer","minimum":0,"maximum":100}}),
            json!(["percent"]),
        ),
    ];
    [
        MusicTool::Play,
        MusicTool::Skip,
        MusicTool::Pause,
        MusicTool::Resume,
        MusicTool::Volume,
    ]
    .into_iter()
    .zip(definitions)
    .filter(|(tool, _)| actions.contains(tool))
    .map(|(_, schema)| schema)
    .collect()
}

pub fn encode_request(request: &ModelRequest) -> Value {
    let messages: Vec<Value> = request.messages.iter().map(|message| match message {
        Message::System(text) => json!({"role":"system","content":text}),
        Message::User(text) => json!({"role":"user","content":text}),
        Message::Assistant(text) => json!({"role":"assistant","content":text}),
        Message::ToolCall { id, action } => {
            let (name, arguments) = action_wire(action);
            json!({"role":"assistant","content":null,"tool_calls":[{
                "id":id,"type":"function","function":{"name":name,"arguments":arguments.to_string()}}]})
        }
        Message::ToolResult { id, outcome } => json!({"role":"tool","tool_call_id":id,
            "content":outcome_wire(outcome).to_string()}),
    }).collect();
    let mut encoded =
        json!({"messages":messages,"max_tokens":request.max_output_tokens,"stream":false,"n":1});
    {
        let mut enabled = if request.music_tools {
            tools(&request.music_actions)
        } else {
            Vec::new()
        };
        if request.stage_tools {
            enabled.push(tool_schema("stage_perform",
                "小鲸鱼可以按观众心情或聊天情境选一个小才艺：spray喷水、bubble吹泡泡、selfie自拍。每轮最多一次，避免反复表演打断倾诉；不适合时自然聊天即可。sent只表示指令发出，不证明演完；失败不重复调用。不要代大鲸鱼说话。",
                json!({"name":{"type":"string","enum":["spray","bubble","selfie"]}}), json!(["name"])));
        }
        if !enabled.is_empty() {
            encoded["tools"] = json!(enabled);
            encoded["tool_choice"] = json!("auto");
            encoded["parallel_tool_calls"] = json!(false);
        }
    }
    encoded
}

fn exact_fields(object: &Map<String, Value>, fields: &[&str]) -> bool {
    object.len() == fields.len() && fields.iter().all(|key| object.contains_key(*key))
}

fn parse_action(name: &str, raw: &str) -> Result<MusicAction, CodecError> {
    if raw.len() > 4096 {
        return Err(CodecError::InvalidArguments);
    }
    let value: Value = serde_json::from_str(raw).map_err(|_| CodecError::InvalidArguments)?;
    let args = value.as_object().ok_or(CodecError::InvalidArguments)?;
    match name {
        "music_play" if exact_fields(args, &["query"]) => {
            let query = args["query"].as_str().ok_or(CodecError::InvalidArguments)?;
            Ok(MusicAction::Play {
                query: query.into(),
            })
        }
        "music_volume" if exact_fields(args, &["percent"]) => {
            let percent = args["percent"]
                .as_u64()
                .filter(|value| *value <= 100)
                .ok_or(CodecError::InvalidArguments)?;
            Ok(MusicAction::Volume {
                percent: percent as u8,
            })
        }
        "music_skip" if args.is_empty() => Ok(MusicAction::Skip),
        "music_pause" if args.is_empty() => Ok(MusicAction::Pause),
        "music_resume" if args.is_empty() => Ok(MusicAction::Resume),
        "stage_perform" if exact_fields(args, &["name"]) => Ok(MusicAction::StagePerform {
            name: StageTalent::parse(args["name"].as_str().ok_or(CodecError::InvalidArguments)?)
                .ok_or(CodecError::InvalidArguments)?,
        }),
        "stage_perform" => Err(CodecError::InvalidArguments),
        "music_play" | "music_volume" | "music_skip" | "music_pause" | "music_resume" => {
            Err(CodecError::InvalidArguments)
        }
        _ => Err(CodecError::UnknownTool),
    }
}

/// Complete non-streaming responses only; errors never retain provider JSON.
pub fn parse_completion(value: &Value) -> Result<ModelReply, CodecError> {
    let choices = value
        .get("choices")
        .and_then(Value::as_array)
        .ok_or(CodecError::InvalidResponse)?;
    if choices.len() != 1 || choices[0].get("index").and_then(Value::as_u64) != Some(0) {
        return Err(CodecError::InvalidChoice);
    }
    let choice = &choices[0];
    let finish = match choice.get("finish_reason").and_then(Value::as_str) {
        Some("stop") => "stop",
        Some("tool_calls") => "tool_calls",
        Some("length") => return Err(CodecError::Incomplete),
        Some("content_filter") => return Err(CodecError::Refused),
        _ => return Err(CodecError::UnsupportedFinishReason),
    };
    let message = choice
        .get("message")
        .and_then(Value::as_object)
        .ok_or(CodecError::InvalidMessage)?;
    if message.get("role").and_then(Value::as_str) != Some("assistant") {
        return Err(CodecError::InvalidMessage);
    }
    if message.get("refusal").is_some_and(|value| !value.is_null()) {
        return Err(CodecError::Refused);
    }
    if message
        .get("function_call")
        .is_some_and(|value| !value.is_null())
    {
        return Err(CodecError::InvalidToolCall);
    }
    let calls = match message.get("tool_calls") {
        None | Some(Value::Null) => &[][..],
        Some(Value::Array(values)) => values.as_slice(),
        _ => return Err(CodecError::InvalidToolCall),
    };
    if finish == "stop" {
        if !calls.is_empty() {
            return Err(CodecError::InvalidToolCall);
        }
        let text = message
            .get("content")
            .and_then(Value::as_str)
            .ok_or(CodecError::InvalidMessage)?;
        if text.trim().is_empty()
            || text
                .chars()
                .any(|ch| ch.is_control() && ch != '\n' && ch != '\t')
        {
            return Err(CodecError::InvalidMessage);
        }
        return Ok(ModelReply::Final(text.into()));
    }
    if !matches!(message.get("content"), None | Some(Value::Null))
        && message.get("content").and_then(Value::as_str) != Some("")
    {
        return Err(CodecError::InvalidMessage);
    }
    if calls.len() != 1 {
        return Err(CodecError::InvalidToolCall);
    }
    let call = calls[0].as_object().ok_or(CodecError::InvalidToolCall)?;
    if !exact_fields(call, &["id", "type", "function"]) || call["type"].as_str() != Some("function")
    {
        return Err(CodecError::InvalidToolCall);
    }
    let function = call["function"]
        .as_object()
        .ok_or(CodecError::InvalidToolCall)?;
    if !exact_fields(function, &["name", "arguments"]) {
        return Err(CodecError::InvalidToolCall);
    }
    let name = function["name"]
        .as_str()
        .ok_or(CodecError::InvalidToolCall)?;
    let args = function["arguments"]
        .as_str()
        .ok_or(CodecError::InvalidArguments)?;
    let action = parse_action(name, args)?;
    let id = call["id"].as_str().ok_or(CodecError::InvalidToolCall)?;
    let call = ToolCall::new(id, action).map_err(|_| CodecError::InvalidToolCall)?;
    Ok(ModelReply::Tool(call))
}
