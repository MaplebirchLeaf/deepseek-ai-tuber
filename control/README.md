# Linux Go 主控

Go 接管后台 HTTP、能力进程生命周期和原 Python 服务的转发；TS 管理页使用同源 `/api`。主播对话、双角色记忆、TTS、音频播放与 Live2D 控制继续使用原项目的 Python 和舞台链路。启动后台不会自动运行模型、合成语音或正式开播。

## 目录

- `cmd/dafeiyu/`：命令行入口、监听与退出。
- `internal/controller/`：管理接口、配置启动计划、Python 管理 worker。
- `internal/supervisor/`：Linux 进程登记、归属校验与恢复。
- `../src/control_worker/`：不依赖 NiceGUI 的 Python 管理服务，复用原配置、数据库、记忆和本机工具。
- `../ui/admin/`：TS 界面及已生成的浏览器资源。

Go 模块只用标准库，没有第三方 Go 依赖。`go.mod` 要求 Go 1.24 及以上；本轮校验使用 Go 1.27.3。Python 使用项目现有 `.venv`，不会因为切换主控重新安装模型或语音依赖。浏览器运行生成文件，不需要运行时 Bun、Node 或 TypeScript。

## 构建与启动

在仓库根目录执行：

```bash
bash tools/build_control.sh
bash start.sh
```

构建脚本按 `GO_BIN`、PATH 中的 `go`、`~/.local/lib/dafeiyu-toolchains/go*/bin/go` 顺序查找现有可执行工具链。设置 `GOTOOLCHAIN=local`、`GOPROXY=off`，不下载工具链或模块；编译成功才替换 `.local/bin/dafeiyu-control`。没有合适版本时会失败并保留原二进制。

```bash
GO_BIN=/path/to/go bash tools/build_control.sh
LUNA_CONFIG_PATH=/absolute/path/profile.json bash start.sh
```

`start.sh` 默认使用 `~/.config/deepseek-ai-tuber/config.json` 和本仓库 `.venv/bin/python`，保留原静音输出路由与 Linux 口型开关；`LUNA_CONFIG_PATH` 可显式选择其他配置。准备工具新建的测试配置默认暂停，需由操作者继续聊天。缺少环境、配置或二进制时只报告缺项；不会自动安装。额外参数传入 Go，例如 `bash start.sh --state-dir /absolute/path/state`。命令行完整选项见 `.local/bin/dafeiyu-control --help`。

改动管理页源码后另行生成并校验资源：

```bash
bun tools/build_admin.mjs
bun tools/build_admin.mjs --check
tsc --project ui/admin/tsconfig.json --noEmit
```

本轮生成和 CI 固定 Bun 1.4.4、TypeScript 6.0.3。原 Live2D 舞台源码仍由 `bun tools/build_stage.mjs` 生成；单纯构建 Go 不会覆盖这两组资源。已有 `.venv` 和生成资源齐全时，日常启动不需要这些开发工具。

## 数据与进程

原配置、数据库、双角色 ID、channel、人设与记忆全部沿用；没有切库或数据格式迁移。管理服务不会在原库缺失时自动用空库替代。保存配置使用修订号防止覆盖其他窗口；接口显示密钥占位符，原密钥保留在受保护配置中。

进程登记默认放在 `$XDG_STATE_HOME/dafeiyu/<仓库标识>/`，未设置时使用 `~/.local/state/dafeiyu/<仓库标识>/`。`--state-dir` 只改变管理状态位置，不搬迁记忆数据库。记忆导出/恢复继续走原工具；恢复写入全新目录及新 profile，再显式选择新配置启动。

管理主控只监听 `127.0.0.1`。修改后台端口后，要先在页面停止能力链，正常退出主控，再用 `start.sh` 启动，使监听地址和核心回显保持一致。核心 API 端口、舞台信号端口等也在对应进程重新启动后生效；运行中的进程不会被保存配置悄悄换端口。

Ctrl+C 退出 Go 会关闭管理 worker，已登记的主播核心/舞台进程会保留；需要完整停止时先用页面停止按钮。再次运行同一主控可校验并恢复登记。端口已被旧后台占用时，启动失败，不接管或终止其他程序。

## 回退与检查

先在新页面停止能力链并退出 Go，确认旧后台端口已释放，再执行：

```bash
bash start_legacy.sh
```

`start_legacy.sh` 保留切换前 `start.sh` 的 NiceGUI 启动行为，使用相同配置与数据库；回退不导入、不删除记忆。不要同时用两个后台启动同一能力链。

```bash
bash -n start.sh start_legacy.sh tools/build_control.sh
cd control
GOTOOLCHAIN=local go test -race ./...
GOTOOLCHAIN=local go vet ./...
```

主控接口契约见 `../docs/specs/go-control-migration.md`，管理页操作见 `../docs/Go主控与管理界面.md`。
