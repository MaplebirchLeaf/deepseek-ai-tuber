//! Provenanced long-term memory. Installation is explicit; no original turns are
//! deleted or rewritten. These are trusted storage APIs, not model tools or an
//! authentication boundary. Model inference cannot promote itself to a fact.

use crate::memory::{ConversationTurn, MemoryError, MemoryScope, MemoryStore};
use crate::recall_visibility::visible_clause;
use rusqlite::{Connection, OpenFlags, OptionalExtension, TransactionBehavior, params};
use std::error::Error;
use std::fmt;
use std::path::Path;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

macro_rules! text_enum {
    ($name:ident { $($variant:ident => $text:literal),+ $(,)? }) => {
        #[derive(Clone, Copy, Debug, Eq, PartialEq)]
        pub enum $name { $($variant),+ }
        impl $name {
            pub fn as_str(self) -> &'static str { match self { $(Self::$variant => $text),+ } }
            fn parse(value: &str) -> Result<Self, KnowledgeError> {
                match value { $($text => Ok(Self::$variant)),+, _ => Err(KnowledgeError::InvalidSchema) }
            }
        }
    };
}
text_enum!(MemoryKind { Fact => "fact", Preference => "preference", Event => "event", Summary => "summary", Goal => "goal" });
text_enum!(MemoryOrigin { UserStatement => "user_statement", ModelInference => "model_inference", ToolObserved => "tool_observed" });
text_enum!(MemoryStatus { Candidate => "candidate", Confirmed => "confirmed", Superseded => "superseded", Forgotten => "forgotten" });
text_enum!(RelationKind { Supports => "supports", Supersedes => "supersedes", RelatedTo => "related_to" });

#[derive(Clone, Debug)]
pub struct Proposal {
    pub scope: MemoryScope,
    pub kind: MemoryKind,
    pub key: String,
    pub content: String,
    pub source_turn_ids: Vec<i64>,
    pub origin: MemoryOrigin,
    pub confidence: f64,
}

#[derive(Clone, Debug, PartialEq)]
pub struct MemoryNode {
    pub id: i64,
    pub scope: MemoryScope,
    pub kind: MemoryKind,
    pub key: String,
    pub content: String,
    pub source_turn_ids: Vec<i64>,
    pub origin: MemoryOrigin,
    pub confidence: f64,
    pub status: MemoryStatus,
    pub created_at: f64,
    pub updated_at: f64,
}

#[derive(Clone, Debug, PartialEq)]
pub struct MemoryRelation {
    pub id: i64,
    pub scope: MemoryScope,
    pub from_node_id: i64,
    pub to_node_id: i64,
    pub kind: RelationKind,
    pub created_at: f64,
}

#[derive(Debug)]
pub enum KnowledgeError {
    InvalidProposal(&'static str),
    InvalidLimit,
    InvalidSchema,
    InvalidClock,
    MissingSource,
    SourceWithdrawn,
    NotFound,
    Conflict,
    InvalidTransition,
    UnverifiedInference,
    WriteRejected,
    Memory(MemoryError),
    Storage(rusqlite::Error),
}

impl fmt::Display for KnowledgeError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::InvalidProposal(field) => write!(f, "invalid memory proposal field: {field}"),
            Self::InvalidLimit => f.write_str("memory recall limit must be 1..=50"),
            Self::InvalidSchema => f.write_str("long-term memory schema is incompatible"),
            Self::InvalidClock => f.write_str("memory timestamp is unavailable"),
            Self::MissingSource => f.write_str("memory source is missing or outside its scope"),
            Self::SourceWithdrawn => f.write_str("memory source has been withdrawn from recall"),
            Self::NotFound => f.write_str("memory node is unavailable in this scope"),
            Self::Conflict => {
                f.write_str("memory conflicts with an existing source or current key")
            }
            Self::InvalidTransition => {
                f.write_str("invalid memory status or relationship transition")
            }
            Self::UnverifiedInference => {
                f.write_str("model inference must remain an unconfirmed candidate")
            }
            Self::WriteRejected => f.write_str("memory update was not applied"),
            Self::Memory(_) | Self::Storage(_) => f.write_str("long-term memory operation failed"),
        }
    }
}
impl Error for KnowledgeError {
    fn source(&self) -> Option<&(dyn Error + 'static)> {
        match self {
            Self::Memory(e) => Some(e),
            Self::Storage(e) => Some(e),
            _ => None,
        }
    }
}
impl From<rusqlite::Error> for KnowledgeError {
    fn from(error: rusqlite::Error) -> Self {
        Self::Storage(error)
    }
}

fn connection(path: impl AsRef<Path>) -> Result<Connection, KnowledgeError> {
    // Reuse the original table/file validation, without creating an empty DB.
    MemoryStore::open(path.as_ref()).map_err(KnowledgeError::Memory)?;
    let path = std::path::absolute(path).map_err(|_| KnowledgeError::InvalidSchema)?;
    let connection = Connection::open_with_flags(
        path,
        OpenFlags::SQLITE_OPEN_READ_WRITE
            | OpenFlags::SQLITE_OPEN_NOFOLLOW
            | OpenFlags::SQLITE_OPEN_NO_MUTEX,
    )?;
    connection.busy_timeout(Duration::from_millis(500))?;
    connection.pragma_update(None, "foreign_keys", true)?;
    Ok(connection)
}

const SCHEMA: &str = "
CREATE TABLE memory_schema (id INTEGER PRIMARY KEY CHECK(id=1), version INTEGER NOT NULL);
INSERT INTO memory_schema VALUES (1,1);
CREATE TABLE memory_nodes (
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 character_id TEXT NOT NULL, channel TEXT NOT NULL, session_id TEXT NOT NULL,
 kind TEXT NOT NULL CHECK(kind IN ('fact','preference','event','summary','goal')),
 memory_key TEXT NOT NULL, content TEXT NOT NULL,
 origin TEXT NOT NULL CHECK(origin IN ('user_statement','model_inference','tool_observed')),
 confidence REAL NOT NULL CHECK(confidence>=0 AND confidence<=1),
 status TEXT NOT NULL CHECK(status IN ('candidate','confirmed','superseded','forgotten')),
 source_fingerprint TEXT NOT NULL, created_at REAL NOT NULL, updated_at REAL NOT NULL,
 CHECK(origin!='model_inference' OR status IN ('candidate','forgotten')));
CREATE TABLE memory_sources (
 node_id INTEGER NOT NULL REFERENCES memory_nodes(id),
 source_turn_id INTEGER NOT NULL REFERENCES conversation_turns(id),
 ordinal INTEGER NOT NULL CHECK(ordinal>=0 AND ordinal<64),
 PRIMARY KEY(node_id,source_turn_id), UNIQUE(node_id,ordinal));
CREATE TABLE memory_relations (
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 from_node_id INTEGER NOT NULL REFERENCES memory_nodes(id),
 to_node_id INTEGER NOT NULL REFERENCES memory_nodes(id),
 kind TEXT NOT NULL CHECK(kind IN ('supports','supersedes','related_to')),
 created_at REAL NOT NULL, CHECK(from_node_id!=to_node_id),
 UNIQUE(from_node_id,to_node_id,kind));";

const CANDIDATE_INDEX: &str = "CREATE UNIQUE INDEX memory_candidate_identity ON memory_nodes
 (character_id,channel,session_id,memory_key,kind,origin,source_fingerprint)";
const CURRENT_INDEX: &str = "CREATE UNIQUE INDEX memory_current_key ON memory_nodes
 (character_id,channel,session_id,memory_key) WHERE status='confirmed'";
const SOURCE_INDEX: &str =
    "CREATE INDEX memory_sources_by_turn ON memory_sources(source_turn_id,node_id)";

fn canonical_sql(sql: &str) -> String {
    sql.trim()
        .trim_end_matches(';')
        .split_whitespace()
        .collect::<Vec<_>>()
        .join(" ")
}

fn validate_schema(connection: &Connection) -> Result<(), KnowledgeError> {
    let version: Option<i64> = connection
        .query_row("SELECT version FROM memory_schema WHERE id=1", [], |row| {
            row.get(0)
        })
        .optional()?;
    let count: i64 =
        connection.query_row("SELECT COUNT(*) FROM memory_schema", [], |row| row.get(0))?;
    if version != Some(1) || count != 1 {
        return Err(KnowledgeError::InvalidSchema);
    }
    for sql in [
        "SELECT id,character_id,channel,session_id,kind,memory_key,content,origin,confidence,status,source_fingerprint,created_at,updated_at FROM memory_nodes LIMIT 0",
        "SELECT node_id,source_turn_id,ordinal FROM memory_sources LIMIT 0",
        "SELECT id,from_node_id,to_node_id,kind,created_at FROM memory_relations LIMIT 0",
    ] {
        connection.prepare(sql)?;
    }
    for (name, expected) in [
        ("memory_candidate_identity", CANDIDATE_INDEX),
        ("memory_current_key", CURRENT_INDEX),
        ("memory_sources_by_turn", SOURCE_INDEX),
    ] {
        let actual: Option<String> = connection
            .query_row(
                "SELECT sql FROM sqlite_master WHERE type='index' AND name=?1",
                [name],
                |row| row.get(0),
            )
            .optional()?;
        if !actual.is_some_and(|sql| canonical_sql(&sql) == canonical_sql(expected)) {
            return Err(KnowledgeError::InvalidSchema);
        }
        // The same index SQL can inherit a different collation from its table.
        let non_binary: i64 = connection.query_row(
            "SELECT COUNT(*) FROM pragma_index_xinfo(?1) WHERE key=1 AND coll IS NOT 'BINARY'",
            [name],
            |row| row.get(0),
        )?;
        if non_binary != 0 {
            return Err(KnowledgeError::InvalidSchema);
        }
    }
    Ok(())
}

/// Explicit migration of an existing conversation DB only. A partial/unknown
/// schema is rejected, not repaired by dropping/replacing tables.
pub fn install_schema(path: impl AsRef<Path>) -> Result<(), KnowledgeError> {
    let mut connection = connection(path)?;
    let transaction = connection.transaction_with_behavior(TransactionBehavior::Immediate)?;
    let existing: i64 = transaction.query_row(
        "SELECT COUNT(*) FROM sqlite_master WHERE name IN
        ('memory_schema','memory_nodes','memory_sources','memory_relations')",
        [],
        |row| row.get(0),
    )?;
    match existing {
        0 => {
            transaction.execute_batch(SCHEMA)?;
            for index in [CANDIDATE_INDEX, CURRENT_INDEX, SOURCE_INDEX] {
                transaction.execute_batch(index)?;
            }
        }
        4 => validate_schema(&transaction)?,
        _ => return Err(KnowledgeError::InvalidSchema),
    }
    transaction.commit()?;
    Ok(())
}

fn now() -> Result<f64, KnowledgeError> {
    Ok(SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_err(|_| KnowledgeError::InvalidClock)?
        .as_secs_f64())
}
fn key_valid(key: &str) -> bool {
    !key.trim().is_empty()
        && key.chars().take(129).count() <= 128
        && !key.chars().any(char::is_control)
}
fn source_valid(
    connection: &Connection,
    scope: &MemoryScope,
    id: i64,
) -> Result<bool, KnowledgeError> {
    let source: Option<(String, String, String)> = connection
        .query_row(
            "SELECT character_id,channel,session_id FROM conversation_turns WHERE id=?1",
            [id],
            |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?)),
        )
        .optional()?;
    Ok(source.is_some_and(|(character, channel, session)| {
        character == scope.character_id()
            && channel == scope.channel()
            && session == scope.session_id()
    }))
}

fn ensure_sources_visible(connection: &Connection, sources: &[i64]) -> Result<(), KnowledgeError> {
    let clause = visible_clause(connection, "t.id")?;
    let sql = format!("SELECT {clause} FROM conversation_turns t WHERE t.id=?1");
    let mut statement = connection.prepare(&sql)?;
    for source in sources {
        match statement
            .query_row([source], |row| row.get::<_, bool>(0))
            .optional()?
        {
            Some(true) => {}
            Some(false) => return Err(KnowledgeError::SourceWithdrawn),
            None => return Err(KnowledgeError::MissingSource),
        }
    }
    Ok(())
}

fn load_node(
    connection: &Connection,
    id: i64,
    scope: &MemoryScope,
    validate_sources: bool,
) -> Result<MemoryNode, KnowledgeError> {
    let raw = connection
        .query_row(
            "SELECT kind,memory_key,content,origin,confidence,status,created_at,updated_at
        FROM memory_nodes WHERE id=?1 AND character_id=?2 COLLATE BINARY
        AND channel=?3 COLLATE BINARY AND session_id=?4 COLLATE BINARY",
            params![
                id,
                scope.character_id(),
                scope.channel(),
                scope.session_id()
            ],
            |row| {
                Ok((
                    row.get::<_, String>(0)?,
                    row.get::<_, String>(1)?,
                    row.get::<_, String>(2)?,
                    row.get::<_, String>(3)?,
                    row.get::<_, f64>(4)?,
                    row.get::<_, String>(5)?,
                    row.get::<_, f64>(6)?,
                    row.get::<_, f64>(7)?,
                ))
            },
        )
        .optional()?
        .ok_or(KnowledgeError::NotFound)?;
    let mut statement = connection
        .prepare("SELECT source_turn_id FROM memory_sources WHERE node_id=?1 ORDER BY ordinal")?;
    let sources = statement
        .query_map([id], |row| row.get::<_, i64>(0))?
        .collect::<Result<Vec<_>, _>>()?;
    if validate_sources {
        if sources.is_empty() {
            return Err(KnowledgeError::MissingSource);
        }
        for source in &sources {
            if !source_valid(connection, scope, *source)? {
                return Err(KnowledgeError::MissingSource);
            }
        }
    }
    Ok(MemoryNode {
        id,
        scope: scope.clone(),
        kind: MemoryKind::parse(&raw.0)?,
        key: raw.1,
        content: raw.2,
        origin: MemoryOrigin::parse(&raw.3)?,
        confidence: raw.4,
        status: MemoryStatus::parse(&raw.5)?,
        created_at: raw.6,
        updated_at: raw.7,
        source_turn_ids: sources,
    })
}

// Missing/retagged source rows exclude a node immediately; this is not deletion
// of its history. Exact BINARY joins do not inherit a source's custom collation.
const ELIGIBLE: &str = "n.status='confirmed' AND n.origin!='model_inference'
 AND EXISTS(SELECT 1 FROM memory_sources s WHERE s.node_id=n.id)
 AND NOT EXISTS(SELECT 1 FROM memory_sources s LEFT JOIN conversation_turns t
 ON t.id=s.source_turn_id WHERE s.node_id=n.id AND
 (t.id IS NULL OR t.character_id!=n.character_id COLLATE BINARY
 OR t.channel!=n.channel COLLATE BINARY OR t.session_id!=n.session_id COLLATE BINARY))";

fn eligible_clause(connection: &Connection) -> Result<String, KnowledgeError> {
    let visible = visible_clause(connection, "t.id")?;
    Ok(format!(
        "{ELIGIBLE} AND NOT EXISTS(SELECT 1 FROM memory_sources withdrawn
        JOIN conversation_turns t ON t.id=withdrawn.source_turn_id
        WHERE withdrawn.node_id=n.id AND NOT({visible}))"
    ))
}

pub struct LongTermStore {
    connection: Connection,
}
impl LongTermStore {
    pub fn open_existing(path: impl AsRef<Path>) -> Result<Self, KnowledgeError> {
        let connection = connection(path)?;
        validate_schema(&connection)?;
        Ok(Self { connection })
    }

    /// Resolve a proposed citation against the real scoped source row, not a
    /// caller-constructed transcript. Does not expose any unscoped query.
    pub fn source_turn(
        &self,
        scope: &MemoryScope,
        id: i64,
    ) -> Result<ConversationTurn, KnowledgeError> {
        let transaction = self.connection.unchecked_transaction()?;
        let turn = transaction.query_row(
            "SELECT question,answer,created_at FROM conversation_turns WHERE id=?1
            AND character_id=?2 COLLATE BINARY AND channel=?3 COLLATE BINARY AND session_id=?4 COLLATE BINARY",
            params![id,scope.character_id(),scope.channel(),scope.session_id()], |row| Ok(ConversationTurn {
                id,scope:scope.clone(),question:row.get(0)?,answer:row.get(1)?,created_at:row.get(2)?,
            })).optional()?.ok_or(KnowledgeError::MissingSource)?;
        ensure_sources_visible(&transaction, &[id])?;
        transaction.commit()?;
        Ok(turn)
    }

    pub fn save_candidate(&mut self, mut proposal: Proposal) -> Result<i64, KnowledgeError> {
        if !key_valid(&proposal.key) {
            return Err(KnowledgeError::InvalidProposal("key"));
        }
        if proposal.content.trim().is_empty() || proposal.content.chars().take(8001).count() > 8000
        {
            return Err(KnowledgeError::InvalidProposal("content"));
        }
        if !proposal.confidence.is_finite() || !(0.0..=1.0).contains(&proposal.confidence) {
            return Err(KnowledgeError::InvalidProposal("confidence"));
        }
        proposal.source_turn_ids.sort_unstable();
        proposal.source_turn_ids.dedup();
        if proposal.source_turn_ids.is_empty()
            || proposal.source_turn_ids.len() > 64
            || proposal.source_turn_ids.iter().any(|id| *id <= 0)
        {
            return Err(KnowledgeError::InvalidProposal("sources"));
        }
        let fingerprint = serde_json::to_string(&proposal.source_turn_ids)
            .map_err(|_| KnowledgeError::InvalidProposal("sources"))?;
        let transaction = self
            .connection
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        for source in &proposal.source_turn_ids {
            if !source_valid(&transaction, &proposal.scope, *source)? {
                return Err(KnowledgeError::MissingSource);
            }
        }
        ensure_sources_visible(&transaction, &proposal.source_turn_ids)?;
        let existing: Option<(i64,String)> = transaction.query_row(
            "SELECT id,content FROM memory_nodes WHERE character_id=?1 AND channel=?2 AND session_id=?3
            AND memory_key=?4 AND kind=?5 AND origin=?6 AND source_fingerprint=?7",
            params![proposal.scope.character_id(),proposal.scope.channel(),proposal.scope.session_id(),
                proposal.key,proposal.kind.as_str(),proposal.origin.as_str(),fingerprint],
            |row|Ok((row.get(0)?,row.get(1)?))).optional()?;
        if let Some((id, content)) = existing {
            if content != proposal.content {
                return Err(KnowledgeError::Conflict);
            }
            transaction.commit()?;
            return Ok(id);
        }
        let timestamp = now()?;
        let inserted=transaction.execute(
            "INSERT INTO memory_nodes(character_id,channel,session_id,kind,memory_key,content,origin,
            confidence,status,source_fingerprint,created_at,updated_at)
            VALUES(?1,?2,?3,?4,?5,?6,?7,?8,'candidate',?9,?10,?10)",
            params![proposal.scope.character_id(),proposal.scope.channel(),proposal.scope.session_id(),
                proposal.kind.as_str(),proposal.key,proposal.content,proposal.origin.as_str(),proposal.confidence,fingerprint,timestamp])?;
        if inserted != 1 {
            return Err(KnowledgeError::WriteRejected);
        }
        let id = transaction.last_insert_rowid();
        for (ordinal, source) in proposal.source_turn_ids.iter().enumerate() {
            if transaction.execute(
                "INSERT INTO memory_sources(node_id,source_turn_id,ordinal) VALUES(?1,?2,?3)",
                params![id, source, ordinal as i64],
            )? != 1
            {
                return Err(KnowledgeError::WriteRejected);
            }
        }
        transaction.commit()?;
        Ok(id)
    }

    /// Scoped operator audit including retired content, never an LLM recall API.
    pub fn get(&self, id: i64, scope: &MemoryScope) -> Result<MemoryNode, KnowledgeError> {
        let transaction = self.connection.unchecked_transaction()?;
        let node = load_node(&transaction, id, scope, true)?;
        transaction.commit()?;
        Ok(node)
    }

    pub fn confirm(&mut self, id: i64, scope: &MemoryScope) -> Result<(), KnowledgeError> {
        let transaction = self
            .connection
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let node = load_node(&transaction, id, scope, true)?;
        ensure_sources_visible(&transaction, &node.source_turn_ids)?;
        if node.origin == MemoryOrigin::ModelInference {
            return Err(KnowledgeError::UnverifiedInference);
        }
        match node.status {
            MemoryStatus::Confirmed => {}
            MemoryStatus::Candidate => {
                let conflicts:bool=transaction.query_row("SELECT EXISTS(SELECT 1 FROM memory_nodes WHERE character_id=?1 AND channel=?2 AND session_id=?3 AND memory_key=?4 AND status='confirmed')",
                    params![scope.character_id(),scope.channel(),scope.session_id(),node.key],|row|row.get(0))?;
                if conflicts {
                    return Err(KnowledgeError::Conflict);
                }
                update_status(&transaction, id, MemoryStatus::Confirmed)?;
            }
            _ => return Err(KnowledgeError::InvalidTransition),
        }
        transaction.commit()?;
        Ok(())
    }

    /// Explicit revision: old/current and replacement must share key and kind.
    /// Both status changes and the directed replacement->old edge are atomic.
    pub fn supersede(
        &mut self,
        old: i64,
        new: i64,
        scope: &MemoryScope,
    ) -> Result<(), KnowledgeError> {
        let transaction = self
            .connection
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let previous = load_node(&transaction, old, scope, true)?;
        let replacement = load_node(&transaction, new, scope, true)?;
        ensure_sources_visible(&transaction, &previous.source_turn_ids)?;
        ensure_sources_visible(&transaction, &replacement.source_turn_ids)?;
        if replacement.origin == MemoryOrigin::ModelInference {
            return Err(KnowledgeError::UnverifiedInference);
        }
        if old == new
            || previous.status != MemoryStatus::Confirmed
            || replacement.status != MemoryStatus::Candidate
            || previous.key != replacement.key
            || previous.kind != replacement.kind
        {
            return Err(KnowledgeError::InvalidTransition);
        }
        update_status(&transaction, old, MemoryStatus::Superseded)?;
        update_status(&transaction, new, MemoryStatus::Confirmed)?;
        insert_relation(&transaction, new, old, RelationKind::Supersedes)?;
        transaction.commit()?;
        Ok(())
    }

    /// Forget also works for orphaned nodes, so their unique current key can be
    /// explicitly released. It keeps original content, links, and source turns.
    pub fn forget(&mut self, id: i64, scope: &MemoryScope) -> Result<(), KnowledgeError> {
        let transaction = self
            .connection
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let node = load_node(&transaction, id, scope, false)?;
        if node.status != MemoryStatus::Forgotten {
            update_status(&transaction, id, MemoryStatus::Forgotten)?;
        }
        transaction.commit()?;
        Ok(())
    }

    pub fn current_by_key(
        &self,
        scope: &MemoryScope,
        key: &str,
    ) -> Result<Option<MemoryNode>, KnowledgeError> {
        if !key_valid(key) {
            return Err(KnowledgeError::InvalidProposal("key"));
        }
        let transaction = self.connection.unchecked_transaction()?;
        let eligible = eligible_clause(&transaction)?;
        let sql = format!(
            "SELECT n.id FROM memory_nodes n WHERE n.character_id=?1 COLLATE BINARY AND n.channel=?2 COLLATE BINARY AND n.session_id=?3 COLLATE BINARY AND n.memory_key=?4 COLLATE BINARY AND {eligible}"
        );
        let id: Option<i64> = transaction
            .query_row(
                &sql,
                params![
                    scope.character_id(),
                    scope.channel(),
                    scope.session_id(),
                    key
                ],
                |row| row.get(0),
            )
            .optional()?;
        let node = id
            .map(|id| load_node(&transaction, id, scope, true))
            .transpose()?;
        transaction.commit()?;
        Ok(node)
    }

    pub fn recall_confirmed(
        &self,
        scope: &MemoryScope,
        limit: usize,
    ) -> Result<Vec<MemoryNode>, KnowledgeError> {
        if !(1..=50).contains(&limit) {
            return Err(KnowledgeError::InvalidLimit);
        }
        let transaction = self.connection.unchecked_transaction()?;
        let eligible = eligible_clause(&transaction)?;
        let sql = format!(
            "SELECT n.id FROM memory_nodes n WHERE n.character_id=?1 COLLATE BINARY AND n.channel=?2 COLLATE BINARY AND n.session_id=?3 COLLATE BINARY AND {eligible} ORDER BY n.updated_at DESC,n.id DESC LIMIT ?4"
        );
        let ids = {
            let mut statement = transaction.prepare(&sql)?;
            statement
                .query_map(
                    params![
                        scope.character_id(),
                        scope.channel(),
                        scope.session_id(),
                        limit as i64
                    ],
                    |row| row.get::<_, i64>(0),
                )?
                .collect::<Result<Vec<_>, _>>()?
        };
        let nodes = ids
            .into_iter()
            .map(|id| load_node(&transaction, id, scope, true))
            .collect::<Result<Vec<_>, _>>()?;
        transaction.commit()?;
        Ok(nodes)
    }

    /// Reserve a small recent-event window without burying stable preferences.
    /// Both branches share the same visibility/identity read snapshot and bounds.
    pub fn recall_context(&self, scope: &MemoryScope) -> Result<Vec<MemoryNode>, KnowledgeError> {
        let transaction = self.connection.unchecked_transaction()?;
        let eligible = eligible_clause(&transaction)?;
        let sql = format!(
            "WITH recent_events AS (SELECT n.id FROM memory_nodes n
             WHERE n.character_id=?1 COLLATE BINARY AND n.channel=?2 COLLATE BINARY
             AND n.session_id=?3 COLLATE BINARY AND {eligible} AND n.kind='event'
             ORDER BY n.updated_at DESC,n.id DESC LIMIT 2)
             SELECT id FROM (SELECT n.id FROM memory_nodes n
             WHERE n.character_id=?1 COLLATE BINARY AND n.channel=?2 COLLATE BINARY
             AND n.session_id=?3 COLLATE BINARY AND {eligible} AND n.kind!='event'
             ORDER BY n.updated_at DESC,n.id DESC LIMIT (20-(SELECT count(*) FROM recent_events)))
             UNION ALL SELECT id FROM recent_events"
        );
        let ids = {
            let mut statement = transaction.prepare(&sql)?;
            statement
                .query_map(
                    params![scope.character_id(), scope.channel(), scope.session_id()],
                    |row| row.get::<_, i64>(0),
                )?
                .collect::<Result<Vec<_>, _>>()?
        };
        let nodes = ids
            .into_iter()
            .map(|id| load_node(&transaction, id, scope, true))
            .collect::<Result<Vec<_>, _>>()?;
        transaction.commit()?;
        Ok(nodes)
    }

    /// Supersedes is reserved for the atomic status transition above.
    pub fn add_relation(
        &mut self,
        scope: &MemoryScope,
        from: i64,
        to: i64,
        kind: RelationKind,
    ) -> Result<i64, KnowledgeError> {
        if from == to || kind == RelationKind::Supersedes {
            return Err(KnowledgeError::InvalidTransition);
        }
        let transaction = self
            .connection
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let a = load_node(&transaction, from, scope, true)?;
        let b = load_node(&transaction, to, scope, true)?;
        ensure_sources_visible(&transaction, &a.source_turn_ids)?;
        ensure_sources_visible(&transaction, &b.source_turn_ids)?;
        if a.status == MemoryStatus::Forgotten || b.status == MemoryStatus::Forgotten {
            return Err(KnowledgeError::InvalidTransition);
        }
        let id = insert_relation(&transaction, from, to, kind)?;
        transaction.commit()?;
        Ok(id)
    }

    pub fn relations(
        &self,
        scope: &MemoryScope,
        node_id: i64,
    ) -> Result<Vec<MemoryRelation>, KnowledgeError> {
        let transaction = self.connection.unchecked_transaction()?;
        let node = load_node(&transaction, node_id, scope, true)?;
        if node.status == MemoryStatus::Forgotten {
            return Ok(Vec::new());
        }
        let mut statement=transaction.prepare("SELECT r.id,r.from_node_id,r.to_node_id,r.kind,r.created_at FROM memory_relations r JOIN memory_nodes a ON a.id=r.from_node_id JOIN memory_nodes b ON b.id=r.to_node_id WHERE (r.from_node_id=?1 OR r.to_node_id=?1) AND a.character_id=?2 COLLATE BINARY AND b.character_id=?2 COLLATE BINARY AND a.channel=?3 COLLATE BINARY AND b.channel=?3 COLLATE BINARY AND a.session_id=?4 COLLATE BINARY AND b.session_id=?4 COLLATE BINARY AND a.status!='forgotten' AND b.status!='forgotten' ORDER BY r.id")?;
        let raw = statement
            .query_map(
                params![
                    node_id,
                    scope.character_id(),
                    scope.channel(),
                    scope.session_id()
                ],
                |row| {
                    Ok((
                        row.get::<_, i64>(0)?,
                        row.get::<_, i64>(1)?,
                        row.get::<_, i64>(2)?,
                        row.get::<_, String>(3)?,
                        row.get::<_, f64>(4)?,
                    ))
                },
            )?
            .collect::<Result<Vec<_>, _>>()?;
        drop(statement);
        let mut result = Vec::new();
        for (id, from, to, kind, created_at) in raw {
            // A relation never reintroduces content whose provenance vanished.
            let mut unavailable = false;
            for id in [from, to] {
                match load_node(&transaction, id, scope, true) {
                    Ok(_) => {}
                    Err(KnowledgeError::MissingSource | KnowledgeError::NotFound) => {
                        unavailable = true
                    }
                    Err(error) => return Err(error),
                }
            }
            if unavailable {
                continue;
            }
            result.push(MemoryRelation {
                id,
                scope: scope.clone(),
                from_node_id: from,
                to_node_id: to,
                kind: RelationKind::parse(&kind)?,
                created_at,
            });
        }
        transaction.commit()?;
        Ok(result)
    }
}

fn update_status(
    connection: &Connection,
    id: i64,
    status: MemoryStatus,
) -> Result<(), KnowledgeError> {
    if connection.execute(
        "UPDATE memory_nodes SET status=?1,updated_at=?2 WHERE id=?3",
        params![status.as_str(), now()?, id],
    )? != 1
    {
        return Err(KnowledgeError::WriteRejected);
    }
    Ok(())
}
fn insert_relation(
    connection: &Connection,
    from: i64,
    to: i64,
    kind: RelationKind,
) -> Result<i64, KnowledgeError> {
    connection.execute("INSERT INTO memory_relations(from_node_id,to_node_id,kind,created_at) VALUES(?1,?2,?3,?4) ON CONFLICT(from_node_id,to_node_id,kind) DO NOTHING",params![from,to,kind.as_str(),now()?])?;
    connection
        .query_row(
            "SELECT id FROM memory_relations WHERE from_node_id=?1 AND to_node_id=?2 AND kind=?3",
            params![from, to, kind.as_str()],
            |row| row.get(0),
        )
        .optional()?
        .ok_or(KnowledgeError::WriteRejected)
}
