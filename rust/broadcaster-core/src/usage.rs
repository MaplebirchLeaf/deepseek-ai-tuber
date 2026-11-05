//! Provider-reported totals; only the daily total is projected to the stage.
//! No prompts, keys or reasoning are saved in this numeric ledger.
//! A sidecar database keeps numeric telemetry separate from character memory.
use rusqlite::{Connection, OpenFlags, OptionalExtension, params};
use serde_json::{Value, json};
use std::fs::{self, OpenOptions};
use std::os::unix::fs::{MetadataExt, OpenOptionsExt};
use std::path::{Path, PathBuf};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

#[derive(Debug, Clone, Copy)]
pub struct UsageError;

const TABLE: &str = "CREATE TABLE token_usage (boot TEXT NOT NULL, request_key TEXT NOT NULL, actor TEXT NOT NULL CHECK(actor IN ('main','pet')), at INTEGER NOT NULL, input_tokens INTEGER, output_tokens INTEGER, PRIMARY KEY(boot,request_key), CHECK((input_tokens IS NULL AND output_tokens IS NULL) OR (input_tokens IS NOT NULL AND output_tokens IS NOT NULL AND input_tokens BETWEEN 0 AND 10000000 AND output_tokens BETWEEN 0 AND 10000000)))";

fn path(database: &Path) -> PathBuf {
    database.with_extension("usage.sqlite3")
}
fn now() -> Result<u64, UsageError> {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs())
        .map_err(|_| UsageError)
}
fn open(database: &Path, create: bool) -> Result<Option<Connection>, UsageError> {
    if !database.is_absolute() {
        return Err(UsageError);
    }
    let target = path(database);
    if create {
        match OpenOptions::new()
            .write(true)
            .create_new(true)
            .mode(0o600)
            .open(&target)
        {
            Ok(_) => (),
            Err(e) if e.kind() == std::io::ErrorKind::AlreadyExists => (),
            Err(_) => return Err(UsageError),
        }
    } else if !target.exists() {
        return Ok(None);
    }
    let meta = fs::symlink_metadata(&target).map_err(|_| UsageError)?;
    let original = fs::metadata(database).map_err(|_| UsageError)?;
    if !meta.file_type().is_file() || meta.uid() != original.uid() || meta.mode() & 0o077 != 0 {
        return Err(UsageError);
    }
    let mut connection = Connection::open_with_flags(
        target,
        OpenFlags::SQLITE_OPEN_READ_WRITE | OpenFlags::SQLITE_OPEN_NOFOLLOW,
    )
    .map_err(|_| UsageError)?;
    connection
        .busy_timeout(Duration::from_millis(200))
        .map_err(|_| UsageError)?;
    if create {
        let transaction = connection
            .transaction_with_behavior(rusqlite::TransactionBehavior::Immediate)
            .map_err(|_| UsageError)?;
        let existing: Option<String> = transaction
            .query_row(
                "SELECT sql FROM sqlite_schema WHERE type='table' AND name='token_usage'",
                [],
                |r| r.get(0),
            )
            .optional()
            .map_err(|_| UsageError)?;
        match existing {
            Some(sql) if sql == TABLE => (),
            None => {
                let count: u32 = transaction
                    .query_row("SELECT COUNT(*) FROM sqlite_schema", [], |r| r.get(0))
                    .map_err(|_| UsageError)?;
                if count != 0 {
                    return Err(UsageError);
                }
                transaction.execute_batch(TABLE).map_err(|_| UsageError)?;
            }
            _ => return Err(UsageError),
        }
        transaction.commit().map_err(|_| UsageError)?;
    }
    let sql: String = connection
        .query_row(
            "SELECT sql FROM sqlite_schema WHERE type='table' AND name='token_usage'",
            [],
            |r| r.get(0),
        )
        .map_err(|_| UsageError)?;
    let triggers: u32 = connection
        .query_row(
            "SELECT COUNT(*) FROM sqlite_schema WHERE type='trigger'",
            [],
            |r| r.get(0),
        )
        .map_err(|_| UsageError)?;
    if sql != TABLE || triggers != 0 {
        return Err(UsageError);
    }
    Ok(Some(connection))
}

/// One completion receipt, including rejected/empty finals which may be billed.
/// Missing usage stays unknown; max_tokens and character counts are never used.
pub fn record(
    database: &Path,
    boot: &str,
    key: &str,
    actor: &str,
    completion: &Value,
) -> Result<(), UsageError> {
    record_at(database, boot, key, actor, completion, now()?)
}
fn record_at(
    database: &Path,
    boot: &str,
    key: &str,
    actor: &str,
    completion: &Value,
    at: u64,
) -> Result<(), UsageError> {
    if !matches!(actor, "main" | "pet")
        || boot.is_empty()
        || boot.len() > 128
        || key.is_empty()
        || key.len() > 128
    {
        return Err(UsageError);
    }
    let bounded = |field| {
        completion
            .get("usage")
            .and_then(|v| v.get(field))
            .and_then(Value::as_i64)
            .filter(|n| (0..=10_000_000).contains(n))
    };
    let (input, output) = match (bounded("prompt_tokens"), bounded("completion_tokens")) {
        (Some(a), Some(b)) => (Some(a), Some(b)),
        _ => (None, None),
    };
    let connection = open(database, true)?.ok_or(UsageError)?;
    connection.execute("INSERT OR IGNORE INTO token_usage(boot,request_key,actor,at,input_tokens,output_tokens) VALUES(?1,?2,?3,?4,?5,?6)",
        params![boot,key,actor,i64::try_from(at).map_err(|_| UsageError)?,input,output]).map_err(|_| UsageError)?;
    Ok(())
}
fn empty() -> Value {
    json!({"responses":0,"measured_responses":0,"unknown_responses":0,"input_tokens":0,"output_tokens":0,"total_tokens":0})
}
fn aggregate(
    connection: &Connection,
    boot: Option<&str>,
    day_start: u64,
) -> Result<Value, UsageError> {
    let (responses,measured,input,output): (i64,i64,i64,i64) = connection.query_row(
        "SELECT COUNT(*),COUNT(input_tokens),COALESCE(SUM(input_tokens),0),COALESCE(SUM(output_tokens),0) FROM token_usage WHERE (?1 IS NULL OR boot=?1) AND at>=?2",
        params![boot,i64::try_from(day_start).map_err(|_| UsageError)?], |r| Ok((r.get(0)?,r.get(1)?,r.get(2)?,r.get(3)?))).map_err(|_| UsageError)?;
    Ok(
        json!({"responses":responses,"measured_responses":measured,"unknown_responses":responses-measured,"input_tokens":input,"output_tokens":output,"total_tokens":input.saturating_add(output)}),
    )
}
pub fn snapshot(database: &Path, boot: &str) -> Value {
    match now() {
        Ok(at) => snapshot_at(database, boot, at),
        Err(_) => json!({"available":false,"basis":"provider_reported","timezone":"Asia/Shanghai"}),
    }
}
fn snapshot_at(database: &Path, boot: &str, at: u64) -> Value {
    let day_start = (at.saturating_add(28_800) / 86_400) * 86_400;
    let day_start = day_start.saturating_sub(28_800);
    match open(database, false).and_then(|connection| match connection {
        None => Ok((empty(), empty(), None)),
        Some(c) => Ok((
            aggregate(&c, Some(boot), 0)?,
            aggregate(&c, None, day_start)?,
            c.query_row("SELECT MIN(at) FROM token_usage", [], |r| {
                r.get::<_, Option<i64>>(0)
            })
            .map_err(|_| UsageError)?,
        )),
    }) {
        Ok((session, today, started)) => {
            // No retrospective estimate for the first day this ledger existed.
            let first_day = started.is_none_or(|first| first >= day_start as i64);
            json!({"available":true,"basis":"provider_reported","timezone":"Asia/Shanghai","session":session,"today":today,"today_partial":first_day,"tracked_since":started})
        }
        Err(_) => json!({"available":false,"basis":"provider_reported","timezone":"Asia/Shanghai"}),
    }
}

/// Intentionally excludes input/output breakdown, model and operational data.
pub fn public_today(database: &Path, boot: &str) -> Value {
    public_projection(&snapshot(database, boot))
}
fn public_projection(value: &Value) -> Value {
    let unknown = value["today"]["unknown_responses"].as_u64().unwrap_or(0);
    let measured = value["today"]["measured_responses"].as_u64().unwrap_or(0);
    let partial = value["today_partial"].as_bool().unwrap_or(true) || unknown > 0;
    let tokens = if value["available"] == true && (measured > 0 || !partial) {
        value["today"]["total_tokens"]
            .as_u64()
            .filter(|n| *n <= 9_007_199_254_740_991)
    } else {
        None
    };
    json!({"tokens":tokens,"tokens_partial":partial})
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicU64, Ordering};
    static NEXT: AtomicU64 = AtomicU64::new(0);
    fn database() -> PathBuf {
        let dir = std::env::temp_dir().join(format!(
            "tuber-usage-{}-{}",
            std::process::id(),
            NEXT.fetch_add(1, Ordering::Relaxed)
        ));
        fs::create_dir(&dir).unwrap();
        let p = dir.join("events.db");
        fs::write(&p, []).unwrap();
        p
    }
    #[test]
    fn records_reported_totals_idempotently_and_keeps_today_across_restarts() {
        let p = database();
        let at = 2_000_000;
        let v = json!({"usage":{"prompt_tokens":100,"completion_tokens":40,"total_tokens":140,"completion_tokens_details":{"reasoning_tokens":30}}});
        for _ in 0..2 {
            record_at(&p, "boot1", "1:2:0", "main", &v, at).unwrap();
        }
        let s = snapshot_at(&p, "boot1", at);
        assert_eq!(s["session"]["total_tokens"], 140);
        assert_eq!(s["session"]["responses"], 1);
        let s = snapshot_at(&p, "boot2", at);
        assert_eq!(s["session"]["responses"], 0);
        assert_eq!(s["today"]["total_tokens"], 140);
        assert_eq!(
            public_projection(&s),
            json!({"tokens":140,"tokens_partial":true})
        );
        fs::remove_dir_all(p.parent().unwrap()).unwrap();
    }
    #[test]
    fn invalid_or_missing_usage_is_unknown_and_does_not_fake_zero_consumption() {
        let p = database();
        for (i, v) in [
            json!({}),
            json!({"usage":{"prompt_tokens":true,"completion_tokens":4}}),
            json!({"usage":{"prompt_tokens":3}}),
        ]
        .iter()
        .enumerate()
        {
            record_at(&p, "boot", &i.to_string(), "pet", v, 2_000_000).unwrap();
        }
        let s = snapshot_at(&p, "boot", 2_000_000);
        assert_eq!(s["today"]["unknown_responses"], 3);
        assert_eq!(s["today"]["measured_responses"], 0);
        fs::remove_dir_all(p.parent().unwrap()).unwrap();
    }
    #[test]
    fn china_midnight_separates_daily_totals_without_deleting_history() {
        let p = database();
        let boundary = 86_400 * 24 - 28_800;
        let v = json!({"usage":{"prompt_tokens":10,"completion_tokens":5}});
        record_at(&p, "boot", "1", "main", &v, boundary - 1).unwrap();
        record_at(&p, "boot", "2", "main", &v, boundary).unwrap();
        let s = snapshot_at(&p, "boot", boundary);
        assert_eq!(s["today"]["total_tokens"], 15);
        assert_eq!(s["session"]["total_tokens"], 30);
        assert_eq!(
            public_projection(&s),
            json!({"tokens":15,"tokens_partial":false})
        );
        fs::remove_dir_all(p.parent().unwrap()).unwrap();
    }
    #[test]
    fn public_projection_only_exposes_safe_total_and_does_not_turn_unknown_into_zero() {
        for value in [
            json!({"available":false}),
            json!({"available":true,"today_partial":true,"today":{"total_tokens":0,"unknown_responses":1,"measured_responses":0}}),
        ] {
            assert_eq!(public_projection(&value)["tokens"], Value::Null);
        }
        let v = json!({"available":true,"today_partial":false,"model":"PRIVATE","today":{"total_tokens":3,"input_tokens":2,"output_tokens":1,"unknown_responses":1,"measured_responses":1}});
        assert_eq!(
            public_projection(&v),
            json!({"tokens":3,"tokens_partial":true})
        );
    }
    #[test]
    fn sidecar_symlink_is_rejected_without_modifying_target() {
        let p = database();
        std::os::unix::fs::symlink(&p, path(&p)).unwrap();
        assert!(record_at(&p, "boot", "1", "main", &json!({}), 2_000_000).is_err());
        assert_eq!(fs::metadata(&p).unwrap().len(), 0);
        assert_eq!(snapshot_at(&p, "boot", 2_000_000)["available"], false);
        fs::remove_dir_all(p.parent().unwrap()).unwrap();
    }
}
