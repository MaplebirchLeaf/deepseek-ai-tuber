//! Derived long-term memory never replaces the original conversation archive.
//! Local extraction handles explicit preferences and quoted experiences without API calls. Other
//! model-produced proposals remain candidates; they cannot authorize themselves.
use crate::history_search::HistorySearch;
use crate::knowledge::{
    KnowledgeError, LongTermStore, MemoryKind, MemoryOrigin, MemoryStatus, Proposal,
};
use crate::memory::{ConversationTurn, MemoryScope};
use caseless::Caseless;
use unicode_normalization::UnicodeNormalization;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum MemoryUpdate {
    Disabled,
    NoCandidate,
    Updated { nodes: usize },
    Failed,
}
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum ExtractionError {
    InvalidDraft,
    ContentRejected,
    SourceWithdrawn,
    Storage,
}
impl std::fmt::Display for ExtractionError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "{self:?}")
    }
}
impl std::error::Error for ExtractionError {}

/// Model adapters may supply only these data fields, never scope, provenance,
/// origin, status, confirmation permissions, SQL, or a playback command.
pub struct ModelMemoryDraft {
    pub kind: MemoryKind,
    pub key: String,
    pub content: String,
    pub confidence: f64,
}

/// Untrusted extractor output cannot choose scope, source IDs, origin or status.
pub fn parse_model_drafts(text: &str) -> Result<Vec<ModelMemoryDraft>, ExtractionError> {
    if text.len() > 32768 {
        return Err(ExtractionError::InvalidDraft);
    }
    let value: serde_json::Value =
        serde_json::from_str(text).map_err(|_| ExtractionError::InvalidDraft)?;
    let entries = value
        .as_array()
        .filter(|items| items.len() <= 8)
        .ok_or(ExtractionError::InvalidDraft)?;
    entries
        .iter()
        .map(|entry| {
            let object = entry.as_object().ok_or(ExtractionError::InvalidDraft)?;
            if object.len() != 4
                || object
                    .keys()
                    .any(|key| !matches!(key.as_str(), "kind" | "key" | "content" | "confidence"))
            {
                return Err(ExtractionError::InvalidDraft);
            }
            let kind = match object["kind"].as_str() {
                Some("fact") => MemoryKind::Fact,
                Some("preference") => MemoryKind::Preference,
                Some("event") => MemoryKind::Event,
                Some("summary") => MemoryKind::Summary,
                Some("goal") => MemoryKind::Goal,
                _ => return Err(ExtractionError::InvalidDraft),
            };
            let key = object["key"]
                .as_str()
                .ok_or(ExtractionError::InvalidDraft)?;
            let content = object["content"]
                .as_str()
                .ok_or(ExtractionError::InvalidDraft)?;
            let confidence = object["confidence"]
                .as_f64()
                .ok_or(ExtractionError::InvalidDraft)?;
            if key.trim().is_empty()
                || key.chars().count() > 128
                || key.chars().any(char::is_control)
                || content.trim().is_empty()
                || content.chars().count() > 8000
                || content
                    .chars()
                    .any(|c| c.is_control() && c != '\n' && c != '\t')
                || !confidence.is_finite()
                || !(0.0..=1.0).contains(&confidence)
            {
                return Err(ExtractionError::InvalidDraft);
            }
            Ok(ModelMemoryDraft {
                kind,
                key: key.into(),
                content: content.into(),
                confidence,
            })
        })
        .collect()
}

pub struct MemoryEngine {
    store: LongTermStore,
    history: Option<HistorySearch>,
}
impl MemoryEngine {
    pub fn new(store: LongTermStore) -> Self {
        Self {
            store,
            history: None,
        }
    }

    pub fn with_history_search(mut self, history: HistorySearch) -> Self {
        self.history = Some(history);
        self
    }

    /// Called automatically only after the source complete Q/A was committed.
    pub fn process_turn(
        &mut self,
        turn: &ConversationTurn,
        permits: impl Fn(&str) -> bool,
    ) -> Result<MemoryUpdate, ExtractionError> {
        if turn.scope.channel() != "live" {
            return Err(ExtractionError::InvalidDraft);
        }
        match self.verify_source(turn) {
            Err(ExtractionError::SourceWithdrawn) => return Ok(MemoryUpdate::NoCandidate),
            result => result?,
        }
        if !permits(&turn.question) || !permits(&turn.answer) {
            return Err(ExtractionError::ContentRejected);
        }
        if declines_extraction(&turn.question) {
            return Ok(MemoryUpdate::NoCandidate);
        }
        let proposal = local_preference(&turn.question)
            .map(|(key, content)| (MemoryKind::Preference, key, content))
            .or_else(|| quoted_experience(turn));
        let Some((kind, key, content)) = proposal else {
            return Ok(MemoryUpdate::NoCandidate);
        };
        if !permits(&content) {
            return Err(ExtractionError::ContentRejected);
        }
        let id = self
            .store
            .save_candidate(Proposal {
                scope: turn.scope.clone(),
                kind,
                key: key.clone(),
                content,
                source_turn_ids: vec![turn.id],
                origin: MemoryOrigin::UserStatement,
                confidence: 1.0,
            })
            .map_err(|_| ExtractionError::Storage)?;
        let saved = self
            .store
            .get(id, &turn.scope)
            .map_err(|_| ExtractionError::Storage)?;
        // Replaying a derived job must never resurrect a forgotten revision.
        if matches!(
            saved.status,
            MemoryStatus::Forgotten | MemoryStatus::Superseded
        ) {
            return Ok(MemoryUpdate::NoCandidate);
        }
        if saved.status == MemoryStatus::Confirmed {
            return Ok(MemoryUpdate::Updated { nodes: 0 });
        }
        match self
            .store
            .current_by_key(&turn.scope, &key)
            .map_err(|_| ExtractionError::Storage)?
        {
            Some(old) if old.id != id => self.store.supersede(old.id, id, &turn.scope),
            _ => self.store.confirm(id, &turn.scope),
        }
        .map_err(|_| ExtractionError::Storage)?;
        Ok(MemoryUpdate::Updated { nodes: 1 })
    }

    /// A future paid/model extractor goes through this boundary and its own
    /// request budget. A confidence of 1 still does not make an inference a fact.
    pub fn record_model_proposals(
        &mut self,
        turn: &ConversationTurn,
        drafts: Vec<ModelMemoryDraft>,
        permits: impl Fn(&str) -> bool,
    ) -> Result<Vec<i64>, ExtractionError> {
        if turn.scope.channel() != "live" || drafts.len() > 8 {
            return Err(ExtractionError::InvalidDraft);
        }
        self.verify_source(turn)?;
        if !permits(&turn.question) || !permits(&turn.answer) {
            return Err(ExtractionError::ContentRejected);
        }
        if declines_extraction(&turn.question) {
            return Ok(Vec::new());
        }
        for draft in &drafts {
            if draft.key.trim().is_empty()
                || draft.key.chars().count() > 128
                || draft.content.trim().is_empty()
                || draft.content.chars().count() > 8000
                || !draft.confidence.is_finite()
                || !(0.0..=1.0).contains(&draft.confidence)
                || draft.key.chars().any(char::is_control)
                || draft
                    .content
                    .chars()
                    .any(|c| c.is_control() && c != '\n' && c != '\t')
            {
                return Err(ExtractionError::InvalidDraft);
            }
            if !permits(&draft.key) || !permits(&draft.content) {
                return Err(ExtractionError::ContentRejected);
            }
        }
        drafts
            .into_iter()
            .map(|draft| {
                self.store
                    .save_candidate(Proposal {
                        scope: turn.scope.clone(),
                        kind: draft.kind,
                        key: draft.key,
                        content: draft.content,
                        confidence: draft.confidence,
                        source_turn_ids: vec![turn.id],
                        origin: MemoryOrigin::ModelInference,
                    })
                    .map_err(|_| ExtractionError::Storage)
            })
            .collect()
    }

    pub fn recall_for_context(
        &self,
        scope: &MemoryScope,
        permits: impl Fn(&str) -> bool,
    ) -> Result<Vec<String>, ExtractionError> {
        if scope.channel() != "live" {
            return Err(ExtractionError::InvalidDraft);
        }
        let mut nodes = self
            .store
            .recall_context(scope)
            .map_err(|_| ExtractionError::Storage)?;
        // Protect the recent-event allowance in the character budget too.
        nodes.sort_by_key(|node| node.kind != MemoryKind::Event);
        let mut remaining = 2000;
        Ok(nodes
            .into_iter()
            .filter_map(|node| {
                let length = node.content.chars().count();
                if length > remaining || !permits(&node.content) {
                    return None;
                }
                remaining -= length;
                Some(node.content)
            })
            .collect())
    }

    pub fn recall_related_history(
        &self,
        scope: &MemoryScope,
        query: &str,
        recent_ids: &[i64],
        permits: impl Fn(&str) -> bool,
    ) -> Result<Vec<String>, ExtractionError> {
        if scope.channel() != "live" {
            return Err(ExtractionError::InvalidDraft);
        }
        let Some(history) = &self.history else {
            return Ok(Vec::new());
        };
        if !(3..=256).contains(&query.chars().count()) {
            return Ok(Vec::new());
        }
        let result = history
            .search(scope, query, 3)
            .map_err(|_| ExtractionError::Storage)?;
        let mut remaining = 1000;
        Ok(result
            .hits
            .into_iter()
            .filter_map(|hit| {
                let turn = hit.turn;
                let length = turn.question.chars().count() + turn.answer.chars().count();
                if recent_ids.contains(&turn.id)
                    || length > remaining
                    || !permits(&turn.question)
                    || !permits(&turn.answer)
                {
                    return None;
                }
                remaining -= length;
                Some(format!(
                    "历史对话资料：{}",
                    serde_json::json!({"question":turn.question,"answer":turn.answer})
                ))
            })
            .collect())
    }

    fn verify_source(&self, turn: &ConversationTurn) -> Result<(), ExtractionError> {
        let source = self
            .store
            .source_turn(&turn.scope, turn.id)
            .map_err(|error| match error {
                KnowledgeError::SourceWithdrawn => ExtractionError::SourceWithdrawn,
                _ => ExtractionError::Storage,
            })?;
        if source != *turn {
            return Err(ExtractionError::InvalidDraft);
        }
        Ok(())
    }
}

fn declines_extraction(text: &str) -> bool {
    ["不要", "别", "不用", "不必", "不许"]
        .iter()
        .any(|negation| {
            text.match_indices(negation).any(|(at, word)| {
                if word == "别" && text[..at].ends_with('特') {
                    return false; // “特别开心” is a self-report, not an opt-out.
                }
                let following: String = text[at + word.len()..].chars().take(16).collect();
                [
                    "记住", "记录", "记下", "记着", "记忆", "保存", "存储", "留档",
                ]
                .iter()
                .any(|verb| following.contains(verb))
            })
        })
}

fn asks_question(text: &str) -> bool {
    if text.contains(['?', '？']) {
        return true;
    }
    let clause = text
        .split(['，', ',', '。', '!', '！', '；', ';'])
        .next()
        .unwrap_or(text)
        .trim();
    let mut tail = clause.char_indices().rev();
    let last = tail.next();
    let middle = tail.next();
    let first = tail.next();
    let alternative = match (first, middle, last) {
        (Some((at, a)), Some((_, '不')), Some((_, b))) if a == b => Some(at),
        _ => None,
    };
    let question_at = [
        "是不是",
        "会不会",
        "能不能",
        "要不要",
        "喜不喜欢",
        "爱不爱吃",
    ]
    .iter()
    .filter_map(|word| clause.find(word))
    .chain(
        last.filter(|(_, c)| matches!(c, '吗' | '么'))
            .map(|(at, _)| at),
    )
    .chain(alternative)
    .min();
    let Some(at) = question_at else {
        return false;
    };
    // Keep explicit reports of a past question as literal sourced quotations;
    // the question's contents are not the viewer's belief or current state.
    !["被问", "问了", "问我"]
        .iter()
        .any(|marker| clause[..at].contains(marker))
}

fn local_preference(question: &str) -> Option<(String, String)> {
    let text = question.trim();
    if asks_question(text) || text.contains(['"', '“', '”', '\n']) {
        return None;
    }
    let prefixes = [
        ("我不喜欢", false),
        ("我不爱吃", false),
        ("我喜欢", true),
        ("我爱吃", true),
    ];
    for (prefix, likes) in prefixes {
        let Some(object) = text.strip_prefix(prefix) else {
            continue;
        };
        let object = object
            .split(['，', ',', '。', '!', '！', '；', ';'])
            .next()?
            .trim();
        let object = object.strip_suffix('了').unwrap_or(object).trim();
        if object.is_empty() || object.chars().count() > 80 || object.chars().any(char::is_control)
        {
            return None;
        }
        let normalized: String = object
            .nfkc()
            .default_case_fold()
            .filter(|c| c.is_alphanumeric())
            .collect();
        if normalized.is_empty() {
            return None;
        }
        return Some((
            format!("preference:{normalized}"),
            format!(
                "观众明确自述：{}{}",
                if likes { "喜欢" } else { "不喜欢" },
                object
            ),
        ));
    }
    None
}

/// Preserve a bounded literal self-report, not an inferred mood or a diagnosis.
/// Source time and turn ID prevent treating a past moment as today's state.
fn quoted_experience(turn: &ConversationTurn) -> Option<(MemoryKind, String, String)> {
    let text = turn.question.trim();
    if text.chars().count() > 500
        || asks_question(text)
        || text.contains(['"', '“', '”', '\n', '\r', '\t'])
        || [
            "如果", "假如", "假设", "要是", "比如", "扮演", "故事", "小说", "台词", "梦见", "梦到",
        ]
        .iter()
        .any(|word| text.contains(word))
        || ![
            "我今天",
            "我昨天",
            "我最近",
            "我这几天",
            "我刚",
            "我这周",
            "我上周",
            "今天我",
            "昨天我",
            "最近我",
            "我有点",
            "我感觉",
            "我好",
            "我很",
            "我挺",
            "我特别",
            "我被",
            "我加班",
            "我下班",
            "我考试",
            "我面试",
        ]
        .iter()
        .any(|prefix| text.starts_with(prefix))
        || ![
            "累",
            "难过",
            "委屈",
            "开心",
            "高兴",
            "紧张",
            "焦虑",
            "失落",
            "难受",
            "压力",
            "被批评",
            "被骂",
            "加班",
            "失眠",
            "找到工作",
            "考试",
            "面试",
            "生日",
        ]
        .iter()
        .any(|word| text.contains(word))
    {
        return None;
    }
    Some((
        MemoryKind::Event,
        format!("experience:{}", turn.id),
        format!(
            "观众过去的自述，不是当前状态；只按原话接续，不推断心理、身份或关系：{}",
            serde_json::json!({"source_turn_id":turn.id,"recorded_at":turn.created_at,"quote":text})
        ),
    ))
}
