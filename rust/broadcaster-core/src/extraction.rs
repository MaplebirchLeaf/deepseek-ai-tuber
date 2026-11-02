//! Derived long-term memory never replaces the original conversation archive.
//! Local extraction handles explicit user preferences without API calls. Other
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
        let Some((key, content)) = local_preference(&turn.question) else {
            return Ok(MemoryUpdate::NoCandidate);
        };
        if !permits(&content) {
            return Err(ExtractionError::ContentRejected);
        }
        let id = self
            .store
            .save_candidate(Proposal {
                scope: turn.scope.clone(),
                kind: MemoryKind::Preference,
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
        let nodes = self
            .store
            .recall_confirmed(scope, 20)
            .map_err(|_| ExtractionError::Storage)?;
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

fn local_preference(question: &str) -> Option<(String, String)> {
    let text = question.trim();
    if text.contains(['?', '？', '"', '“', '”', '\n']) {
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
