//! Derived forgetting applies to every agent recall route, without deleting the
//! operator's original archive. Only compiled column expressions are accepted.
use rusqlite::Connection;

pub(crate) fn visible_clause(
    connection: &Connection,
    column: &'static str,
) -> rusqlite::Result<String> {
    if !matches!(
        column,
        "conversation_turns.id" | "t.id" | "v.source_turn_id"
    ) {
        return Err(rusqlite::Error::InvalidQuery);
    }
    let objects:i64=connection.query_row(
        "SELECT COUNT(*) FROM sqlite_schema WHERE name COLLATE NOCASE IN ('memory_schema','memory_nodes','memory_sources','memory_relations')",
        [],|row|row.get(0))?;
    if objects == 0 {
        return Ok("1".into());
    }
    let installed:i64=connection.query_row("SELECT COUNT(*) FROM sqlite_schema WHERE type='table' AND name COLLATE NOCASE IN ('memory_schema','memory_nodes','memory_sources','memory_relations')",[],|row|row.get(0))?;
    if objects != 4 || installed != 4 {
        return Err(rusqlite::Error::InvalidQuery);
    }
    let metadata: (i64, i64) = connection.query_row(
        "SELECT COUNT(*),COALESCE(MAX(CASE WHEN id=1 THEN version END),0) FROM memory_schema",
        [],
        |row| Ok((row.get(0)?, row.get(1)?)),
    )?;
    if metadata != (1, 1) {
        return Err(rusqlite::Error::InvalidQuery);
    }
    connection.prepare("SELECT n.id,n.status,s.node_id,s.source_turn_id FROM memory_nodes n JOIN memory_sources s ON s.node_id=n.id LIMIT 0")?;
    Ok(format!(
        "NOT EXISTS (SELECT 1 FROM memory_sources hidden_source JOIN memory_nodes hidden_node ON hidden_node.id=hidden_source.node_id WHERE hidden_source.source_turn_id={column} AND hidden_node.status IN ('forgotten','superseded'))"
    ))
}
