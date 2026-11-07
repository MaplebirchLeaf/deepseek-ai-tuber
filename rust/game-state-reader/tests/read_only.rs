use deepseek_game_state::process::{Map, parse_start_ticks};

#[test]
fn process_generation_handles_parentheses_and_rejects_dead_processes() {
    let stat = "42 (Probably Stolen) S 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 190 20";
    assert_eq!(parse_start_ticks(stat).unwrap(), "190");
    assert!(parse_start_ticks(&stat.replace(") S", ") Z")).is_err());
}

#[test]
fn memory_map_bounds_reject_wraparound_crossing_and_unreadable_regions() {
    let map = Map::parse("1000-2000 rw-p 00000000 00:00 0").unwrap();
    assert!(map.contains(0x1000, 4096));
    assert!(!map.contains(0x1fff, 2));
    assert!(!map.contains(u64::MAX - 2, 8));
    assert!(
        !Map::parse("1000-2000 ---p 00000000 00:00 0")
            .unwrap()
            .contains(0x1000, 4)
    );
}

#[test]
fn stale_or_unrelated_process_is_rejected_before_opening_memory() {
    let ours = std::process::id();
    assert!(deepseek_game_state::process::Process::open(ours, "1").is_err());
    assert!(deepseek_game_state::process::Process::open(0, "1").is_err());
}

#[test]
fn corrupted_cache_pointers_and_schema_fail_without_arithmetic_or_reads() {
    use deepseek_game_state::mono::Location;
    use serde_json::json;
    for image in [0, 1, u64::MAX, u64::MAX - 63, 0x1_0000_0000] {
        assert!(
            Location::from_json(
                &json!({"image":image,"classes":[0x10000,0x20000,0x30000,0x40000,0x50000,0x60000]})
            )
            .is_none()
        );
    }
    assert!(
        Location::from_json(
            &json!({"image":0x10000,"classes":[u64::MAX,0x20000,0x30000,0x40000,0x50000,0x60000]})
        )
        .is_none()
    );
    assert!(Location::from_json(&json!({"image":0x10000,"classes":[0x10000,0x20000]})).is_none());
    assert!(
        Location::from_json(
            &json!({"image":0x10000,"classes":[0x10000,0x20000,0x30000,0x40000,0x50000,0x60000]})
        )
        .is_some()
    );
}

#[test]
fn command_line_accepts_no_addresses_paths_or_writes() {
    let program = env!("CARGO_BIN_EXE_deepseek-game-state");
    for args in [
        vec![],
        vec!["read", "--address", "123"],
        vec!["write", "--pid", "1"],
        vec![
            "snapshot",
            "--pid",
            "1",
            "--start-ticks",
            "1",
            "--address",
            "1",
        ],
    ] {
        let out = std::process::Command::new(program)
            .args(args)
            .output()
            .unwrap();
        assert!(out.status.success());
        let value: serde_json::Value = serde_json::from_slice(&out.stdout).unwrap();
        assert_eq!(value["status"], "unavailable");
        assert!(value.get("store").is_none());
        assert!(out.stderr.is_empty());
    }
}

#[test]
fn previous_three_class_cache_is_rejected_before_run_stats_can_be_read() {
    use deepseek_game_state::mono::Location;
    use serde_json::json;
    assert!(
        Location::from_json(&json!({"image":0x10000,
        "classes":[0x10000,0x20000,0x30000]}))
        .is_none()
    );
    let value = json!({"image":0x10000,
        "classes":[0x10000,0x20000,0x30000,0x40000,0x50000,0x60000]});
    let location = Location::from_json(&value).unwrap();
    assert_eq!(location.to_json(), value);
}

#[test]
fn previous_four_class_cache_is_rejected_before_client_primitives_can_be_read() {
    use deepseek_game_state::mono::Location;
    use serde_json::json;
    assert!(
        Location::from_json(&json!({"image":0x10000,
        "classes":[0x10000,0x20000,0x30000,0x40000]}))
        .is_none()
    );
    let value = json!({"image":0x10000,
        "classes":[0x10000,0x20000,0x30000,0x40000,0x50000,0x60000]});
    let location = Location::from_json(&value).unwrap();
    assert_eq!(location.to_json(), value);
}
