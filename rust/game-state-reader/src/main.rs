// SPDX-License-Identifier: GPL-3.0-only
// Copyright (C) 2026 maplebirchleaf
use deepseek_game_state::{
    mono::{Location, locate, snapshot},
    process::{Process, Result, VERSION},
};
use serde_json::{Value, json};
use std::fs::{self, OpenOptions};
use std::io::Write;
use std::os::unix::fs::{MetadataExt, OpenOptionsExt, PermissionsExt};
use std::path::PathBuf;
use std::time::{Instant, SystemTime, UNIX_EPOCH};

fn now_ms() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_millis() as u64
}
fn cache_path(pid: u32, ticks: &str) -> Option<PathBuf> {
    let home = PathBuf::from(std::env::var_os("HOME")?);
    let base = home.join(".cache/deepseek-ai-tuber");
    let directory = base.join("game-state");
    for path in [&base, &directory] {
        if !path.exists() {
            fs::DirBuilder::new().recursive(true).create(path).ok()?;
            fs::set_permissions(path, fs::Permissions::from_mode(0o700)).ok()?;
        }
        let info = path.symlink_metadata().ok()?;
        if !info.is_dir()
            || info.file_type().is_symlink()
            || info.mode() & 0o077 != 0
            || info.uid() != fs::metadata("/proc/self").ok()?.uid()
        {
            return None;
        }
    }
    Some(directory.join(format!("{pid}-{ticks}.json")))
}
fn cached(p: &Process, path: &PathBuf) -> Option<Location> {
    let info = path.symlink_metadata().ok()?;
    if !info.is_file()
        || info.file_type().is_symlink()
        || info.len() > 4096
        || info.mode() & 0o077 != 0
        || info.uid() != fs::metadata("/proc/self").ok()?.uid()
    {
        return None;
    }
    let file = OpenOptions::new()
        .read(true)
        .custom_flags(0x20000)
        .open(path)
        .ok()?;
    let value: Value = serde_json::from_reader(file).ok()?;
    if value["pid"] != p.pid || value["start_ticks"] != p.start_ticks || value["version"] != VERSION
    {
        return None;
    }
    let location = Location::from_json(&value["location"])?;
    location.verify(p).ok()?;
    Some(location)
}
fn save_cache(p: &Process, location: &Location, path: &PathBuf) {
    let temp = path.with_extension(format!("{}.tmp", std::process::id()));
    let Ok(mut file) = OpenOptions::new()
        .write(true)
        .create_new(true)
        .mode(0o600)
        .custom_flags(0x20000)
        .open(&temp)
    else {
        return;
    };
    let value = json!({"pid":p.pid,"start_ticks":p.start_ticks,"version":VERSION,"location":location.to_json()});
    if file
        .write_all(value.to_string().as_bytes())
        .and_then(|_| file.sync_all())
        .is_ok()
    {
        let _ = fs::rename(&temp, path);
    }
    let _ = fs::remove_file(temp);
}
fn run(pid: u32, ticks: &str) -> Result<Value> {
    let started = Instant::now();
    let p = Process::open(pid, ticks)?;
    let path = cache_path(pid, ticks);
    let hit = path.as_ref().and_then(|path| cached(&p, path));
    let cache_hit = hit.is_some();
    let location = match hit {
        Some(location) => location,
        None => locate(&p)?,
    };
    if cache_hit {
        p.verify_image_digest(location.image)?;
    }
    let store = snapshot(&p, &location)?;
    if !cache_hit && let Some(path) = path {
        save_cache(&p, &location, &path);
    }
    Ok(
        json!({"schema_version":1,"status":"ok","source":"live_process","observed_at_ms":now_ms(),
        "pid":pid,"start_ticks":ticks,"version":VERSION,"store":store,"consistency":"double_read",
        "diagnostics":{"elapsed_ms":started.elapsed().as_millis() as u64,"bytes_read":p.bytes_read.get(),"cache_hit":cache_hit}}),
    )
}
fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let parsed = if args.len() == 5
        && args[0] == "snapshot"
        && args[1] == "--pid"
        && args[3] == "--start-ticks"
    {
        args[2]
            .parse::<u32>()
            .ok()
            .map(|pid| (pid, args[4].as_str()))
    } else {
        None
    };
    let result = match parsed {
        Some((pid, ticks)) => run(pid, ticks),
        None => Err("invalid_arguments"),
    };
    match result {
        Ok(value) => println!("{value}"),
        Err(reason) => println!(
            "{}",
            json!({"schema_version":1,"status":"unavailable","source":"live_process",
            "observed_at_ms":now_ms(),"reason":reason})
        ),
    }
}
