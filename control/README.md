# Linux Go 主控

Go 提供本机管理接口、TS 管理页和进程监管。新的启动计划直接运行 Rust 主播核心；Python 管理 worker 继续负责配置、备份和本机工具，Python 媒体适配器由 Rust 核心调用。启动面板本身不请求模型、不播放音频、不开播。

- `cmd/dafeiyu/`：命令行、监听和退出。
- `internal/controller/`：同源接口、启动计划和管理 worker 转发。
- `internal/supervisor/`：Linux PID、启动时间、进程组登记与核验。
- `../src/control_worker/`：独立的管理能力，不参与模型决策。
- `../ui/admin/`：TS 管理页及生成资源。

在仓库根目录使用现有工具链构建：

```bash
bash tools/build_control.sh
bash tools/build_core.sh
bash start.sh
```

Go 构建脚本按 `GO_BIN`、PATH、`~/.local/lib/dafeiyu-toolchains/go*/bin/go` 查找现有工具链；Rust 构建使用现有 Cargo、离线锁定依赖和两个构建任务。两个脚本都不安装工具链或依赖。缺少 Rust 可执行文件会明确失败，不自动回退到旧 Python 大脑。

`start.sh` 使用 `~/.config/deepseek-ai-tuber/config.json` 和项目 `.venv/bin/python`，保留静音输出路由与 Linux 口型开关。也可显式选择受保护配置：

```bash
LUNA_CONFIG_PATH=/absolute/path/profile.json bash start.sh
```

Go 直接以 `main` 进程名启动 `rust/broadcaster-core/target/release/deepseek-broadcaster`，传入 `--root/--config/--python/--port`。核心就绪响应必须包含 `data.brain_backend="rust"`。根 `main.py` 只为旧命令提供 `exec` 兼容入口，不保留常驻 Python 父进程。NiceGUI 旧启动入口已退役。

主控只监听 `127.0.0.1`，请求保持同源限制；不会接管来源不明的端口或进程。进程状态存于 `$XDG_STATE_HOME/dafeiyu/<仓库标识>/`，未设置时使用 `~/.local/state/dafeiyu/<仓库标识>/`。`--state-dir` 仅选择独立管理状态，不移动数据库。已有记忆、角色 ID、人设、模型与声音文件均继续使用受保护配置指向的原数据。

Ctrl+C 退出 Go 会关闭管理 worker，已登记的能力链保留供下一次核验恢复；完整停止使用面板停止按钮。核心或舞台改变端口后需显式停止并重新启动。源代码回退通过 Git 和独立旧仓库进行，不能同时用两套管理器启动同一能力链。

离线检查：

```bash
bash -n start.sh tools/build_control.sh tools/build_core.sh
cd control
GOTOOLCHAIN=local GOPROXY=off go test -race ./...
GOTOOLCHAIN=local GOPROXY=off go vet ./...
```

管理页改动使用 `bun tools/build_admin.mjs` 生成；Go/Rust 构建不会覆盖浏览器资源。运行时不需要 Bun、Node 或 TypeScript。
