//! Native owner of the production loopback API and the sole conversation loop.
pub mod config;
pub mod game;
mod game_state;
mod http;
mod runner;
use crate::{broadcast, game_experience, history_search, knowledge, vector_store};
use config::HostConfig;
use rusqlite::{Connection, OpenFlags};
use std::{
    fs, io,
    io::Read,
    os::unix::fs::{OpenOptionsExt, PermissionsExt},
    path::{Path, PathBuf},
};

pub fn new_boot_id() -> Result<String, io::Error> {
    let id = fs::read_to_string("/proc/sys/kernel/random/uuid")?
        .trim()
        .to_string();
    if id.len() != 36 || !id.bytes().all(|b| b.is_ascii_hexdigit() || b == b'-') {
        return Err(io::Error::other("boot_identity_unavailable"));
    }
    Ok(id)
}

/// Explicit additive migration, with an owner-only consistent backup first.
/// Ordinary server startup never silently creates a missing memory database.
pub fn migrate_memory(config: &HostConfig) -> Result<PathBuf, Box<dyn std::error::Error>> {
    let boot = new_boot_id()?;
    let folder = config
        .config_path
        .parent()
        .ok_or_else(|| io::Error::other("backup_directory_unavailable"))?
        .join("migration");
    fs::create_dir_all(&folder)?;
    fs::set_permissions(&folder, fs::Permissions::from_mode(0o700))?;
    let backup = folder.join(format!("events-before-rust-{boot}.sqlite3"));
    fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .mode(0o600)
        .open(&backup)?;
    let source = Connection::open_with_flags(
        &config.database,
        OpenFlags::SQLITE_OPEN_READ_ONLY
            | OpenFlags::SQLITE_OPEN_NO_MUTEX
            | OpenFlags::SQLITE_OPEN_NOFOLLOW,
    )?;
    source.busy_timeout(std::time::Duration::from_millis(500))?;
    let mut destination = Connection::open_with_flags(
        &backup,
        OpenFlags::SQLITE_OPEN_READ_WRITE
            | OpenFlags::SQLITE_OPEN_NO_MUTEX
            | OpenFlags::SQLITE_OPEN_NOFOLLOW,
    )?;
    {
        let job = rusqlite::backup::Backup::new(&source, &mut destination)?;
        job.run_to_completion(128, std::time::Duration::from_millis(5), None)?;
    }
    drop(destination);
    drop(source);
    knowledge::install_schema(&config.database)?;
    history_search::install_schema(&config.database)?;
    vector_store::install_schema(&config.database)?;
    broadcast::install_schema(&config.database)?;
    game_experience::install_schema(&config.database)?;
    let proof = Connection::open_with_flags(
        &config.database,
        OpenFlags::SQLITE_OPEN_READ_ONLY | OpenFlags::SQLITE_OPEN_NOFOLLOW,
    )?;
    proof.execute(
        "ATTACH DATABASE ?1 AS original_backup",
        [backup
            .to_str()
            .ok_or_else(|| io::Error::other("invalid_backup_path"))?],
    )?;
    let columns = "id,character_id,channel,session_id,question,answer,created_at";
    for (left, right) in [("main", "original_backup"), ("original_backup", "main")] {
        let sql = format!(
            "SELECT COUNT(*) FROM (SELECT {columns} FROM {left}.conversation_turns EXCEPT SELECT {columns} FROM {right}.conversation_turns)"
        );
        let changes: i64 = proof.query_row(&sql, [], |r| r.get(0))?;
        if changes != 0 {
            return Err(io::Error::other("original_conversation_changed").into());
        }
    }
    Ok(backup)
}

pub fn run(config: HostConfig) -> Result<(), Box<dyn std::error::Error>> {
    runner::run(config)
}

pub(crate) fn load_game_guidance(root: &Path) -> String {
    let path = root.join("configs/game_skills/probably-stolen.json");
    let Ok(file) = fs::OpenOptions::new()
        .read(true)
        .custom_flags(0x20000 | 0x800)
        .open(path)
    else {
        return String::new();
    };
    if !file.metadata().map(|m| m.is_file()).unwrap_or(false) {
        return String::new();
    }
    let mut raw = Vec::new();
    if file.take(32769).read_to_end(&mut raw).is_err() || raw.len() > 32768 {
        return String::new();
    }
    let Ok(value) = serde_json::from_slice::<serde_json::Value>(&raw) else {
        return String::new();
    };
    let common = value
        .get("guidance")
        .and_then(|v| v.as_array())
        .into_iter()
        .flatten();
    let version = value
        .get("version_guidance")
        .and_then(|v| v.get(game_experience::GAME_VERSION))
        .and_then(|v| v.as_array())
        .into_iter()
        .flatten();
    common
        .chain(version)
        .filter_map(|v| v.as_str())
        .take(20)
        .collect::<Vec<_>>()
        .join("\n")
}

#[cfg(test)]
mod guidance_tests {
    use super::*;
    #[test]
    fn only_current_version_guidance_is_exposed_and_old_sources_remain_on_disk() {
        let root = std::env::temp_dir().join(format!("game-guidance-{}", new_boot_id().unwrap()));
        let folder = root.join("configs/game_skills");
        fs::create_dir_all(&folder).unwrap();
        let path = folder.join("probably-stolen.json");
        let value = serde_json::json!({"guidance":["common"],"version_guidance":{
            "probably-stolen-100-rev6:6398d44a":["old-stage-number"],
            game_experience::GAME_VERSION:["current-layout"]}});
        fs::write(&path, value.to_string()).unwrap();
        let result = load_game_guidance(&root);
        assert_eq!(result, "common\ncurrent-layout");
        assert!(
            fs::read_to_string(path)
                .unwrap()
                .contains("old-stage-number")
        );
        fs::remove_dir_all(root).unwrap();
    }
}
