use deepseek_broadcaster_core::host::{self, config::HostConfig};
use std::{env, path::PathBuf};
fn main() {
    if let Err(code) = start() {
        eprintln!("{code}");
        std::process::exit(1)
    }
}
fn start() -> Result<(), &'static str> {
    let mut root = None;
    let mut config = None;
    let mut python = None;
    let mut port = None;
    let mut mock = false;
    let mut no_audio = false;
    let mut migrate = false;
    let mut args = env::args().skip(1);
    while let Some(arg) = args.next() {
        match arg.as_str() {
            "--root" => root = args.next().map(PathBuf::from),
            "--config" => config = args.next().map(PathBuf::from),
            "--python" => python = args.next().map(PathBuf::from),
            "--port" => {
                port = Some(
                    args.next()
                        .ok_or("missing_port")?
                        .parse::<u16>()
                        .map_err(|_| "invalid_port")?,
                )
            }
            "--mock-provider" => mock = true,
            "--no-audio" => no_audio = true,
            "--migrate-memory" => migrate = true,
            "--help" => {
                println!(
                    "deepseek-broadcaster --root ROOT --config PRIVATE_JSON --python VENV_PYTHON [--port PORT] [--migrate-memory] [--mock-provider --no-audio]"
                );
                return Ok(());
            }
            _ => return Err("unknown_argument"),
        }
    }
    if no_audio && !mock {
        return Err("no_audio_requires_mock_provider");
    }
    let config = HostConfig::load(
        &root.ok_or("missing_root")?,
        &config.ok_or("missing_config")?,
        &python.ok_or("missing_python")?,
        port,
        mock,
        no_audio,
    )
    .map_err(|_| "host_configuration_rejected")?;
    if migrate {
        host::migrate_memory(&config).map_err(|_| "memory_migration_failed_backup_retained")?;
        println!("memory_schema_ready_original_conversations_preserved");
        return Ok(());
    }
    host::run(config).map_err(|_| "rust_broadcaster_stopped")
}
