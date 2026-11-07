// SPDX-License-Identifier: GPL-3.0-only
// Copyright (C) 2026 maplebirchleaf
//! Fixed-target /proc reader. No ptrace, signals, write handles or remote calls.
use std::fs::{self, File};
use std::io::Write;
use std::os::unix::fs::{FileExt, MetadataExt};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::time::{Duration, Instant};

pub type Result<T> = std::result::Result<T, &'static str>;
pub const ASSEMBLY_SHA: &str = "d9abc029f6b390619c31175df5735901aec6dc071c35c50ce5b3fdf92e3ede46";
pub const MONO_SHA: &str = "6ef9f938fe54c1d4ed6958f892596a39721b488d4ebed1a54f1644ecb230216f";
pub const VERSION: &str = "probably-stolen-100-rev12:d9abc029";

#[derive(Clone, Debug)]
pub struct Map {
    pub start: u64,
    pub end: u64,
    pub readable: bool,
    pub writable: bool,
    pub offset: u64,
    pub inode: u64,
    pub path: String,
}
impl Map {
    pub fn parse(line: &str) -> Result<Self> {
        let parts: Vec<_> = line.split_whitespace().collect();
        if parts.len() < 5 {
            return Err("invalid_maps");
        }
        let (start, end) = parts[0].split_once('-').ok_or("invalid_maps")?;
        let map = Self {
            start: u64::from_str_radix(start, 16).map_err(|_| "invalid_maps")?,
            end: u64::from_str_radix(end, 16).map_err(|_| "invalid_maps")?,
            readable: parts[1].starts_with('r'),
            writable: parts[1].as_bytes().get(1) == Some(&b'w'),
            offset: u64::from_str_radix(parts[2], 16).map_err(|_| "invalid_maps")?,
            inode: parts[4].parse().map_err(|_| "invalid_maps")?,
            path: parts[5..].join(" "),
        };
        if map.end <= map.start {
            return Err("invalid_maps");
        }
        Ok(map)
    }
    pub fn contains(&self, address: u64, length: usize) -> bool {
        self.readable
            && address >= self.start
            && address
                .checked_add(length as u64)
                .is_some_and(|end| end <= self.end)
    }
    /// Mono's PE raw image and class pools in this pinned Proton build are low,
    /// private anonymous allocations. GPU, desktop and foreign file maps excluded.
    pub fn discovery_region(&self) -> bool {
        self.readable
            && self.path.is_empty()
            && self.start >= 0x10000
            && self.end <= 0x1_0000_0000
            && self.end - self.start <= 64 * 1024 * 1024
    }
}

pub fn parse_start_ticks(stat: &str) -> Result<String> {
    let (_, tail) = stat.rsplit_once(')').ok_or("invalid_process")?;
    let parts: Vec<_> = tail.split_whitespace().collect();
    if parts.len() <= 19 || matches!(parts[0], "Z" | "X" | "x") {
        return Err("process_ended");
    }
    let ticks = parts[19];
    if ticks.is_empty() || !ticks.bytes().all(|c| c.is_ascii_digit()) {
        return Err("invalid_process");
    }
    Ok(ticks.to_owned())
}

pub struct Process {
    pub pid: u32,
    pub start_ticks: String,
    pub maps: Vec<Map>,
    pub game_dir: PathBuf,
    pub assembly: Vec<u8>,
    mem: File,
    deadline: Instant,
    pub bytes_read: std::cell::Cell<u64>,
}
impl Process {
    pub fn open(pid: u32, ticks: &str) -> Result<Self> {
        if pid <= 1 || ticks.len() > 24 || !ticks.bytes().all(|b| b.is_ascii_digit()) {
            return Err("invalid_process");
        }
        let uid = fs::metadata("/proc/self")
            .map_err(|_| "process_access")?
            .uid();
        let root = PathBuf::from(format!("/proc/{pid}"));
        if fs::metadata(&root).map_err(|_| "process_ended")?.uid() != uid {
            return Err("wrong_owner");
        }
        let stat = fs::read_to_string(root.join("stat")).map_err(|_| "process_ended")?;
        if parse_start_ticks(&stat)? != ticks {
            return Err("process_generation_changed");
        }
        let comm = fs::read_to_string(root.join("comm")).map_err(|_| "process_ended")?;
        if comm.trim() != "Probably Stolen" {
            return Err("wrong_game");
        }
        let args = fs::read(root.join("cmdline")).map_err(|_| "process_access")?;
        let executable = args.split(|c| *c == 0).next().ok_or("wrong_game")?;
        let exe_name = executable
            .rsplit(|c| *c == b'\\' || *c == b'/')
            .next()
            .unwrap_or_default();
        if exe_name != b"Probably Stolen.exe" {
            return Err("wrong_game");
        }
        let env = fs::read(root.join("environ")).map_err(|_| "process_access")?;
        if !env.split(|c| *c == 0).any(|s| s == b"SteamAppId=4348910")
            || !env.split(|c| *c == 0).any(|s| s == b"SteamGameId=4348910")
        {
            return Err("wrong_app_id");
        }
        let home = std::env::var_os("HOME").ok_or("game_files_missing")?;
        let game_dir = PathBuf::from(home)
            .join(".local/share/Steam/steamapps/common/Probably Stolen")
            .canonicalize()
            .map_err(|_| "game_files_missing")?;
        let maps: Vec<Map> = fs::read_to_string(root.join("maps"))
            .map_err(|_| "process_access")?
            .lines()
            .map(Map::parse)
            .collect::<Result<_>>()?;
        let exe = game_dir.join("Probably Stolen.exe");
        verify_mapping(&maps, &exe)?;
        let mono = game_dir.join("MonoBleedingEdge/EmbedRuntime/mono-2.0-bdwgc.dll");
        verify_mapping(&maps, &mono)?;
        if sha256_file(&mono)? != MONO_SHA {
            return Err("unsupported_mono_version");
        }
        let assembly_path = game_dir.join("Probably Stolen_Data/Managed/Assembly-CSharp.dll");
        let assembly = fs::read(&assembly_path).map_err(|_| "game_files_missing")?;
        if assembly.len() != 4_752_136 || sha256_bytes(&assembly)? != ASSEMBLY_SHA {
            return Err("unsupported_game_version");
        }
        // File::open is O_RDONLY; no write/ptrace permission is requested.
        let mem = File::open(root.join("mem")).map_err(|_| "readonly_memory_denied")?;
        let this = Self {
            pid,
            start_ticks: ticks.to_owned(),
            maps,
            game_dir,
            assembly,
            mem,
            deadline: Instant::now() + Duration::from_secs(2),
            bytes_read: std::cell::Cell::new(0),
        };
        this.check_generation()?;
        Ok(this)
    }
    pub fn check_generation(&self) -> Result<()> {
        let current =
            fs::read_to_string(format!("/proc/{}/stat", self.pid)).map_err(|_| "process_ended")?;
        if parse_start_ticks(&current)? != self.start_ticks {
            return Err("process_generation_changed");
        }
        if Instant::now() >= self.deadline {
            return Err("read_budget_exceeded");
        }
        Ok(())
    }
    pub fn read(&self, address: u64, length: usize) -> Result<Vec<u8>> {
        if Instant::now() >= self.deadline {
            return Err("read_budget_exceeded");
        }
        if length == 0
            || length > 1024 * 1024
            || !self.maps.iter().any(|m| m.contains(address, length))
        {
            return Err("invalid_memory_range");
        }
        let read = self
            .bytes_read
            .get()
            .checked_add(length as u64)
            .ok_or("read_budget_exceeded")?;
        if read > 1024 * 1024 * 1024 {
            return Err("read_budget_exceeded");
        }
        let mut out = vec![0; length];
        self.mem
            .read_exact_at(&mut out, address)
            .map_err(|_| "memory_changed")?;
        self.bytes_read.set(read);
        Ok(out)
    }
    pub fn u64(&self, address: u64) -> Result<u64> {
        let pointer = u64::from_le_bytes(
            self.read(address, 8)?
                .try_into()
                .map_err(|_| "memory_changed")?,
        );
        if pointer != 0 && !(0x10000..0x0000_7fff_ffff_0000).contains(&pointer) {
            return Err("invalid_pointer");
        }
        Ok(pointer)
    }
    pub fn i32(&self, address: u64) -> Result<i32> {
        Ok(i32::from_le_bytes(
            self.read(address, 4)?
                .try_into()
                .map_err(|_| "memory_changed")?,
        ))
    }
    pub fn boolean(&self, address: u64) -> Result<bool> {
        match self.read(address, 1)?[0] {
            0 => Ok(false),
            1 => Ok(true),
            _ => Err("invalid_boolean"),
        }
    }
    pub fn name_equals(&self, address: u64, expected: &str) -> bool {
        self.read(address, expected.len() + 1)
            .is_ok_and(|v| v.last() == Some(&0) && &v[..expected.len()] == expected.as_bytes())
    }
    pub fn raw_image_matches(&self, address: u64) -> bool {
        self.read(address, 512)
            .is_ok_and(|b| b == self.assembly[..512])
    }
    pub fn verify_image_digest(&self, address: u64) -> Result<()> {
        let mut bytes = Vec::with_capacity(self.assembly.len());
        for offset in (0..self.assembly.len()).step_by(1024 * 1024) {
            bytes.extend(self.read(
                address + offset as u64,
                (self.assembly.len() - offset).min(1024 * 1024),
            )?);
        }
        if sha256_bytes(&bytes)? != ASSEMBLY_SHA {
            return Err("live_image_version_mismatch");
        }
        Ok(())
    }
}
fn verify_mapping(maps: &[Map], path: &Path) -> Result<()> {
    let info = fs::metadata(path).map_err(|_| "game_files_missing")?;
    if !maps.iter().any(|m| {
        m.inode == info.ino() && m.offset == 0 && m.path == path.to_string_lossy() && m.readable
    }) {
        return Err("wrong_game_mapping");
    }
    Ok(())
}
fn sha256_file(path: &Path) -> Result<String> {
    let output = Command::new("/usr/bin/sha256sum")
        .arg("--")
        .arg(path)
        .stdin(Stdio::null())
        .output()
        .map_err(|_| "hash_unavailable")?;
    if !output.status.success() {
        return Err("hash_unavailable");
    }
    parse_digest(&output.stdout)
}
pub fn sha256_bytes(bytes: &[u8]) -> Result<String> {
    let mut child = Command::new("/usr/bin/sha256sum")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()
        .map_err(|_| "hash_unavailable")?;
    child
        .stdin
        .take()
        .ok_or("hash_unavailable")?
        .write_all(bytes)
        .map_err(|_| "hash_unavailable")?;
    let output = child.wait_with_output().map_err(|_| "hash_unavailable")?;
    if !output.status.success() {
        return Err("hash_unavailable");
    }
    parse_digest(&output.stdout)
}
fn parse_digest(bytes: &[u8]) -> Result<String> {
    let digest = bytes.get(..64).ok_or("hash_unavailable")?;
    if !digest.iter().all(u8::is_ascii_hexdigit) {
        return Err("hash_unavailable");
    }
    String::from_utf8(digest.to_vec()).map_err(|_| "hash_unavailable")
}
