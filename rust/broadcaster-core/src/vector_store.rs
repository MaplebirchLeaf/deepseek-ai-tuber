//! Local persistent f32 vectors with bounded, exact cosine search, not ANN.
//!
//! This is real vector storage and retrieval of caller-supplied vectors. It does
//! not include an embedding model, infer semantic vectors from text, or download
//! anything. A host must supply a licensed embedder before claiming semantic
//! retrieval. Namespace and scope never borrow vectors from a different model,
//! dimension, character, channel or session. Installing the two new tables is an
//! explicit transaction on an existing DB; conversation and knowledge stay intact.
use crate::memory::MemoryScope;
use crate::recall_visibility::visible_clause;
use rusqlite::{Connection, OpenFlags, OptionalExtension, TransactionBehavior, params};
use std::collections::BTreeMap;
use std::fmt;
use std::fs;
use std::path::Path;
use std::time::Duration;

pub const MAX_CANDIDATES: usize = 10_000;
const ENCODING: &str = "f32le-v1";
const SCHEMA: &str = "
CREATE TABLE IF NOT EXISTS vector_meta(
    model_id TEXT NOT NULL, dimensions INTEGER NOT NULL CHECK(dimensions BETWEEN 1 AND 4096),
    encoding TEXT NOT NULL CHECK(encoding='f32le-v1'), PRIMARY KEY(model_id,dimensions));
CREATE TABLE IF NOT EXISTS memory_vectors(
    character_id TEXT NOT NULL, channel TEXT NOT NULL, session_id TEXT NOT NULL,
    source_turn_id INTEGER NOT NULL CHECK(source_turn_id>0), model_id TEXT NOT NULL,
    dimensions INTEGER NOT NULL CHECK(dimensions BETWEEN 1 AND 4096),
    vector BLOB NOT NULL CHECK(typeof(vector)='blob' AND length(vector)=dimensions*4),
    PRIMARY KEY(character_id,channel,session_id,model_id,dimensions,source_turn_id),
    FOREIGN KEY(source_turn_id) REFERENCES conversation_turns(id) ON DELETE CASCADE,
    FOREIGN KEY(model_id,dimensions) REFERENCES vector_meta(model_id,dimensions));";

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum VectorError {
    InvalidPath,
    InvalidSchema,
    CorruptDatabase,
    InvalidNamespace,
    InvalidVector,
    InvalidTurn,
    InvalidLimit,
    SourceMissing,
    LimitExceeded,
    CorruptVector,
    WriteRejected,
    Storage,
}
impl fmt::Display for VectorError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "{self:?}")
    }
}
impl std::error::Error for VectorError {}
impl From<rusqlite::Error> for VectorError {
    fn from(_: rusqlite::Error) -> Self {
        Self::Storage
    }
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct VectorNamespace {
    model_id: String,
    dimensions: usize,
}
impl VectorNamespace {
    pub fn new(model_id: impl Into<String>, dimensions: usize) -> Result<Self, VectorError> {
        let model_id = model_id.into();
        if model_id.trim().is_empty()
            || model_id.chars().count() > 128
            || model_id.chars().any(char::is_control)
            || !(1..=4096).contains(&dimensions)
        {
            return Err(VectorError::InvalidNamespace);
        }
        Ok(Self {
            model_id,
            dimensions,
        })
    }
    pub fn model_id(&self) -> &str {
        &self.model_id
    }
    pub fn dimensions(&self) -> usize {
        self.dimensions
    }
}

#[derive(Clone, Debug, PartialEq)]
pub struct VectorHit {
    /// Original conversation_turns.id, not an unrelated vector row ID.
    pub id: i64,
    pub score: f64,
}

fn columns(
    connection: &Connection,
    table: &str,
    expected: &[(&str, &str, i64)],
    exact: bool,
) -> Result<(), VectorError> {
    let mut statement =
        connection.prepare("SELECT name,type,\"notnull\",pk FROM pragma_table_info(?1)")?;
    let actual = statement
        .query_map([table], |row| {
            Ok((
                row.get::<_, String>(0)?,
                row.get::<_, String>(1)?,
                row.get::<_, bool>(2)?,
                row.get::<_, i64>(3)?,
            ))
        })?
        .collect::<Result<Vec<_>, _>>()?;
    if (exact && actual.len() != expected.len())
        || expected.iter().any(|(name, kind, key)| {
            !actual.iter().any(|(column, declared, not_null, primary)| {
                column == name
                    && declared.eq_ignore_ascii_case(kind)
                    && primary == key
                    && (*not_null || *name == "id")
            })
        })
    {
        return Err(VectorError::InvalidSchema);
    }
    Ok(())
}

fn source_schema(connection: &Connection) -> Result<(), VectorError> {
    columns(
        connection,
        "conversation_turns",
        &[
            ("id", "INTEGER", 1),
            ("character_id", "TEXT", 0),
            ("channel", "TEXT", 0),
            ("session_id", "TEXT", 0),
            ("question", "TEXT", 0),
            ("answer", "TEXT", 0),
            ("created_at", "REAL", 0),
        ],
        false,
    )
}

fn binary_primary_key(
    connection: &Connection,
    table: &str,
    key_columns: usize,
) -> Result<(), VectorError> {
    let index: Option<String> = connection
        .query_row(
            "SELECT name FROM pragma_index_list(?1) WHERE origin='pk'",
            [table],
            |row| row.get(0),
        )
        .optional()?;
    let index = index.ok_or(VectorError::InvalidSchema)?;
    let mut statement =
        connection.prepare("SELECT coll FROM pragma_index_xinfo(?1) WHERE \"key\"=1")?;
    let collations = statement
        .query_map([index], |row| row.get::<_, String>(0))?
        .collect::<Result<Vec<_>, _>>()?;
    if collations.len() != key_columns || collations.iter().any(|value| value != "BINARY") {
        return Err(VectorError::InvalidSchema);
    }
    Ok(())
}

fn vector_schema(connection: &Connection) -> Result<(), VectorError> {
    columns(
        connection,
        "vector_meta",
        &[
            ("model_id", "TEXT", 1),
            ("dimensions", "INTEGER", 2),
            ("encoding", "TEXT", 0),
        ],
        true,
    )?;
    binary_primary_key(connection, "vector_meta", 2)?;
    binary_primary_key(connection, "memory_vectors", 6)?;
    columns(
        connection,
        "memory_vectors",
        &[
            ("character_id", "TEXT", 1),
            ("channel", "TEXT", 2),
            ("session_id", "TEXT", 3),
            ("source_turn_id", "INTEGER", 6),
            ("model_id", "TEXT", 4),
            ("dimensions", "INTEGER", 5),
            ("vector", "BLOB", 0),
        ],
        true,
    )?;
    let mut statement = connection.prepare("SELECT id,seq,\"table\",\"from\",\"to\",on_delete FROM pragma_foreign_key_list('memory_vectors') ORDER BY id,seq")?;
    let rows = statement.query_map([], |row| {
        Ok((
            row.get::<_, i64>(0)?,
            row.get::<_, i64>(1)?,
            row.get::<_, String>(2)?,
            row.get::<_, String>(3)?,
            row.get::<_, String>(4)?,
            row.get::<_, String>(5)?,
        ))
    })?;
    type ForeignKeyColumn = (i64, String, String, String, String);
    let mut groups = BTreeMap::<i64, Vec<ForeignKeyColumn>>::new();
    for row in rows {
        let (id, seq, table, from, to, on_delete) = row?;
        groups
            .entry(id)
            .or_default()
            .push((seq, table, from, to, on_delete));
    }
    let mut actual: Vec<_> = groups.into_values().collect();
    actual.sort();
    let mut expected = vec![
        vec![(
            0,
            "conversation_turns".into(),
            "source_turn_id".into(),
            "id".into(),
            "CASCADE".into(),
        )],
        vec![
            (
                0,
                "vector_meta".into(),
                "model_id".into(),
                "model_id".into(),
                "NO ACTION".into(),
            ),
            (
                1,
                "vector_meta".into(),
                "dimensions".into(),
                "dimensions".into(),
                "NO ACTION".into(),
            ),
        ],
    ];
    expected.sort();
    if actual != expected {
        return Err(VectorError::InvalidSchema);
    }
    Ok(())
}

fn open_existing(path: impl AsRef<Path>) -> Result<Connection, VectorError> {
    let path = std::path::absolute(path).map_err(|_| VectorError::InvalidPath)?;
    if !fs::symlink_metadata(&path)
        .map_err(|_| VectorError::InvalidPath)?
        .file_type()
        .is_file()
    {
        return Err(VectorError::InvalidPath);
    }
    let connection = Connection::open_with_flags(
        path,
        OpenFlags::SQLITE_OPEN_READ_WRITE
            | OpenFlags::SQLITE_OPEN_NO_MUTEX
            | OpenFlags::SQLITE_OPEN_NOFOLLOW,
    )?;
    connection.busy_timeout(Duration::from_millis(500))?;
    connection.pragma_update(None, "foreign_keys", true)?;
    let integrity: String = connection.query_row("PRAGMA quick_check(1)", [], |row| row.get(0))?;
    if integrity != "ok" {
        return Err(VectorError::CorruptDatabase);
    }
    source_schema(&connection)?;
    Ok(connection)
}

/// Adds only vector_meta and memory_vectors, rolling back all DDL on failure.
pub fn install_schema(path: impl AsRef<Path>) -> Result<(), VectorError> {
    let mut connection = open_existing(path)?;
    let transaction = connection.transaction_with_behavior(TransactionBehavior::Immediate)?;
    transaction.execute_batch(SCHEMA)?;
    vector_schema(&transaction)?;
    transaction.commit()?;
    Ok(())
}

fn norm(vector: &[f32], namespace: &VectorNamespace) -> Result<f64, VectorError> {
    if vector.len() != namespace.dimensions || vector.iter().any(|value| !value.is_finite()) {
        return Err(VectorError::InvalidVector);
    }
    let squared: f64 = vector.iter().map(|value| f64::from(*value).powi(2)).sum();
    if squared == 0. || !squared.is_finite() {
        return Err(VectorError::InvalidVector);
    }
    Ok(squared.sqrt())
}

fn cosine(blob: &[u8], query: &[f32], query_norm: f64) -> Result<f64, VectorError> {
    if blob.len() != query.len() * 4 {
        return Err(VectorError::CorruptVector);
    }
    let (mut dot, mut squared) = (0., 0.);
    for (bytes, query_value) in blob.chunks_exact(4).zip(query) {
        let value = f32::from_le_bytes([bytes[0], bytes[1], bytes[2], bytes[3]]);
        if !value.is_finite() {
            return Err(VectorError::CorruptVector);
        }
        let value = f64::from(value);
        dot += value * f64::from(*query_value);
        squared += value * value;
    }
    if squared == 0. || !squared.is_finite() {
        return Err(VectorError::CorruptVector);
    }
    Ok((dot / (squared.sqrt() * query_norm)).clamp(-1., 1.))
}

pub struct VectorStore {
    connection: Connection,
}
impl VectorStore {
    /// Opens an already installed store, without creating a database or schema.
    pub fn open_existing(path: impl AsRef<Path>) -> Result<Self, VectorError> {
        let connection = open_existing(path)?;
        vector_schema(&connection)?;
        Ok(Self { connection })
    }

    pub fn upsert(
        &mut self,
        scope: &MemoryScope,
        turn_id: i64,
        namespace: &VectorNamespace,
        vector: &[f32],
    ) -> Result<(), VectorError> {
        if turn_id <= 0 {
            return Err(VectorError::InvalidTurn);
        }
        norm(vector, namespace)?;
        let transaction = self
            .connection
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let source: Option<(String, String)> = transaction
            .query_row(
                "SELECT question,answer FROM conversation_turns
            WHERE id=?1 AND character_id=?2 COLLATE BINARY AND channel=?3 COLLATE BINARY AND session_id=?4 COLLATE BINARY",
                params![
                    turn_id,
                    scope.character_id(),
                    scope.channel(),
                    scope.session_id()
                ],
                |row| Ok((row.get(0)?, row.get(1)?)),
            )
            .optional()?;
        if !source.is_some_and(|(question, answer)| {
            !question.trim().is_empty() && !answer.trim().is_empty()
        }) {
            return Err(VectorError::SourceMissing);
        }
        transaction.execute(
            "INSERT INTO vector_meta(model_id,dimensions,encoding) VALUES(?1,?2,?3)
            ON CONFLICT(model_id,dimensions) DO NOTHING",
            params![namespace.model_id, namespace.dimensions as i64, ENCODING],
        )?;
        let encoding: String = transaction.query_row(
            "SELECT encoding FROM vector_meta WHERE model_id=?1 COLLATE BINARY AND dimensions=?2",
            params![namespace.model_id, namespace.dimensions as i64],
            |row| row.get(0),
        )?;
        if encoding != ENCODING {
            return Err(VectorError::InvalidSchema);
        }
        let bytes: Vec<u8> = vector
            .iter()
            .flat_map(|value| value.to_le_bytes())
            .collect();
        let written=transaction.execute("INSERT INTO memory_vectors(character_id,channel,session_id,source_turn_id,model_id,dimensions,vector)
            VALUES(?1,?2,?3,?4,?5,?6,?7) ON CONFLICT(character_id,channel,session_id,model_id,dimensions,source_turn_id)
            DO UPDATE SET vector=excluded.vector",params![scope.character_id(),scope.channel(),scope.session_id(),turn_id,
                namespace.model_id,namespace.dimensions as i64,bytes])?;
        if written != 1 {
            return Err(VectorError::WriteRejected);
        }
        transaction.commit()?;
        Ok(())
    }

    /// Exact cosine over <=10000 scoped stored candidates. Overflow is an error,
    /// including orphan rows left by external writers with foreign keys disabled.
    pub fn search(
        &self,
        scope: &MemoryScope,
        namespace: &VectorNamespace,
        query: &[f32],
        limit: usize,
    ) -> Result<Vec<VectorHit>, VectorError> {
        if !(1..=50).contains(&limit) {
            return Err(VectorError::InvalidLimit);
        }
        let query_norm = norm(query, namespace)?;
        let transaction = self.connection.unchecked_transaction()?;
        let visible = visible_clause(&transaction, "v.source_turn_id")
            .map_err(|_| VectorError::InvalidSchema)?;
        let count:i64=transaction.query_row("SELECT COUNT(*) FROM (SELECT source_turn_id FROM memory_vectors
            WHERE character_id=?1 COLLATE BINARY AND channel=?2 COLLATE BINARY AND session_id=?3 COLLATE BINARY
                AND model_id=?4 COLLATE BINARY AND dimensions=?5 LIMIT ?6)",
            params![scope.character_id(),scope.channel(),scope.session_id(),namespace.model_id,namespace.dimensions as i64,
                (MAX_CANDIDATES+1) as i64],|row|row.get(0))?;
        if count > MAX_CANDIDATES as i64 {
            return Err(VectorError::LimitExceeded);
        }
        if count == 0 {
            return Ok(Vec::new());
        }
        let visible_count:i64=transaction.query_row(&format!("SELECT COUNT(*) FROM memory_vectors v
            WHERE v.character_id=?1 COLLATE BINARY AND v.channel=?2 COLLATE BINARY AND v.session_id=?3 COLLATE BINARY
                AND v.model_id=?4 COLLATE BINARY AND v.dimensions=?5 AND ({visible})"),
            params![scope.character_id(),scope.channel(),scope.session_id(),namespace.model_id,namespace.dimensions as i64],
            |row|row.get(0))?;
        if visible_count == 0 {
            return Ok(Vec::new());
        }
        let encoding: Option<String> = transaction
            .query_row(
                "SELECT encoding FROM vector_meta WHERE model_id=?1 COLLATE BINARY AND dimensions=?2",
                params![namespace.model_id, namespace.dimensions as i64],
                |row| row.get(0),
            )
            .optional()?;
        if encoding.as_deref() != Some(ENCODING) {
            return Err(VectorError::InvalidSchema);
        }
        let mut statement=transaction.prepare(&format!("SELECT v.source_turn_id,v.vector FROM memory_vectors v
            JOIN conversation_turns c ON c.id=v.source_turn_id AND c.character_id=v.character_id COLLATE BINARY
                AND c.channel=v.channel COLLATE BINARY AND c.session_id=v.session_id COLLATE BINARY
            WHERE v.character_id=?1 COLLATE BINARY AND v.channel=?2 COLLATE BINARY AND v.session_id=?3 COLLATE BINARY
                AND v.model_id=?4 COLLATE BINARY AND v.dimensions=?5 AND ({visible})"))?;
        let mut rows = statement.query(params![
            scope.character_id(),
            scope.channel(),
            scope.session_id(),
            namespace.model_id,
            namespace.dimensions as i64
        ])?;
        let mut hits = Vec::with_capacity(visible_count as usize);
        while let Some(row) = rows.next()? {
            let id: i64 = row.get(0)?;
            let blob: Vec<u8> = row.get(1)?;
            hits.push(VectorHit {
                id,
                score: cosine(&blob, query, query_norm)?,
            });
        }
        hits.sort_by(|a, b| b.score.total_cmp(&a.score).then(a.id.cmp(&b.id)));
        hits.truncate(limit);
        drop(rows);
        drop(statement);
        transaction.commit()?;
        Ok(hits)
    }

    pub fn delete(
        &mut self,
        scope: &MemoryScope,
        id: i64,
        namespace: &VectorNamespace,
    ) -> Result<bool, VectorError> {
        if id <= 0 {
            return Err(VectorError::InvalidTurn);
        }
        let transaction = self
            .connection
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let exists:bool=transaction.query_row("SELECT EXISTS(SELECT 1 FROM memory_vectors
            WHERE character_id=?1 COLLATE BINARY AND channel=?2 COLLATE BINARY AND session_id=?3 COLLATE BINARY
                AND source_turn_id=?4 AND model_id=?5 COLLATE BINARY AND dimensions=?6)",
            params![scope.character_id(),scope.channel(),scope.session_id(),id,namespace.model_id,namespace.dimensions as i64],
            |row|row.get(0))?;
        if !exists {
            return Ok(false);
        }
        let removed = transaction.execute(
            "DELETE FROM memory_vectors WHERE character_id=?1 COLLATE BINARY AND channel=?2 COLLATE BINARY AND session_id=?3 COLLATE BINARY
            AND source_turn_id=?4 AND model_id=?5 COLLATE BINARY AND dimensions=?6",
            params![
                scope.character_id(),
                scope.channel(),
                scope.session_id(),
                id,
                namespace.model_id,
                namespace.dimensions as i64
            ],
        )?;
        if removed != 1 {
            return Err(VectorError::WriteRejected);
        }
        transaction.commit()?;
        Ok(true)
    }
}
