# 可选 Rust 本机舞台服务

支持统一双端口与原信号兼容两种方式。统一方式由同一个 Rust 进程提供 12345 静态画面、模型目录和公共舞台设置，以及 5500 字幕、口型信号；Python 启动器只生成模型元数据并通过 `os.execv` 交接，保留 Go 监管的 PID、启动标识和独立进程组。LLM、角色记忆和声音链路继续复用原实现。命令行默认仍为 Python，不自动构建或下载依赖。

本机采用动态链接系统 SQLite（至少 3.45.3；本次为 3.46.1），不内置另一份数据库。构建需要 SQLite 开发文件和 pkg-config；本轮复用已有安装，仅获取锁文件列出的必要 Rust 依赖。

已有本机受保护配置时，统一方式可显式选择：

```bash
LUNA_CONFIG_PATH="$HOME/.config/deepseek-ai-tuber/config.json" \
  .venv/bin/python tools/serve_linux_live2d.py --renderer-backend rust
```

能力探测、元数据准备或 `exec` 交接失败时保留原 Python 入口；**交接成功后没有常驻 Python 父进程，因此 Rust 随后的运行故障会使受管进程退出，不会自动重建 Python 服务**。库缺失、损坏或缺少原日志表时拒绝启动，不创建空库、不更换记忆库。修复后应由原主控重新启动，或显式选择 Python；已有端口不会被接管或终止。

统一方式直接使用已有 `runtime_records` 保存 `CAPTION_RECEIVED`、`EFFECT` 和仅含 `on` 的 `THINKING`；启动事件及互动快照不入该日志表。内容重建使用字段白名单，额外配置或工具字段丢弃。写入使用参数绑定与 500ms SQLite busy timeout；写日志失败只给出不含数据库细节的短告警，不让已处理的 HTTP 因此断开。模型清单放在 HOME 的私有状态目录，配置端点只投影 `cast`、`announcement`、`reactions`。

在仓库根目录构建并检查：

```bash
CARGO_BUILD_JOBS=2 cargo build --offline --locked --release --manifest-path rust/stage-signal/Cargo.toml
CARGO_BUILD_JOBS=2 cargo test --release --locked --offline --manifest-path rust/stage-signal/Cargo.toml
.venv/bin/python -m pytest tests/unit/test_stage_backend.py tests/unit/test_stage_signals.py tests/unit/test_linux_renderer_server.py -q
```

统一方式兼容 Cubism 在模型、moc 与动作 URL 中生成的内部重复斜杠；仍拒绝网络路径前缀、点段、编码分隔符和越界文件。不要直接改写上游 bundle 来规避路径兼容。

原信号兼容方式（Python 保留静态画面与父进程；不要与已运行服务同时启动）：

```bash
.venv/bin/python tools/serve_linux_live2d.py --stage-backend rust
```

兼容方式下，不传参数或传 `--stage-backend python` 沿用 Python。二进制缺失、启动失败时回退 Python；如果原端口已被占用，回退也会正常报错退出。Rust 子进程退出时，父进程先排空已发出的事件、沿用 Python `caption_printer.emit` 写入原日志/SQLite，再启动 Python 回退。字幕 ID、思考角色/时间、特效序号和互动序号保留，避免旧桥晚到覆盖新状态。慢存储会对写事件和故障回退产生背压，沿用原服务的日志持久化取舍；只读轮询不产生事件日志。

包装器使用专用 stdin 管道和 `--watch-stdin` 生命周期哨兵：即使父进程被 SIGKILL、来不及执行 Python 清理，Rust 也会在管道 EOF 时退出释放端口。无需轮询父 PID，也不使用多线程不安全的 `preexec_fn`；独立命令行未传该参数时仍可独立运行。集成测试实际杀死隔离父进程，以 Linux pidfd 确认子进程退出并重新绑定其端口。

保留 `/health`、`/state`、`/send_message`、`/thinking`、`/effect`、`/interaction` 的 GET 参数与成功 JSON 语义、默认角色、Unicode 字符截断、25 秒思考 TTL、15 秒/最多 12 条互动、Origin 白名单、CORS 和 `no-store`。POST（包括非法 JSON）、HEAD 等方法维持 501；错误响应保留状态码，Rust 使用短 JSON 错误体。新服务限制同时 32 个连接、整份请求头总计 2 秒和 64 KiB；超量返回 503/431。字幕文件使用独立写锁和原子发布，不阻塞状态锁，不让旧 ID 覆盖新 ID。

增加固定只读 `/out/songroom/mouth.json`。Rust 与 Python 回退均只读取 `out/songroom/mouth.json`，最多 16 KiB，拒绝符号链接、非法 JSON、未知字段和无效口型值；只接受 PCM 估算/隔离演示的既有口型字段，不提供任意文件读取。正常响应保留 Origin/CORS/no-store，不进入日志。12345 原口型路由保留兼容；前端可渐进切换到信号服务。

隔离基准（两个随机端口，临时目录，固定相同客户请求量，不连接现场服务/OBS/模型/声音）：

```bash
.venv/bin/python rust/stage-signal/benchmark.py
```

输出每条路由各后端的请求量、延迟 p50/p95、服务进程 CPU 秒数及 RSS。state 用原 Python Handler 对比 Rust；mouth 用原 Python RendererHandler 对比 Rust。两者使用语义相同 JSON 输入；实际响应字节数一并报告（序列化空格会不同）。不会调整浏览器轮询/帧率。这是原独立信号片的基准：该方式保留 Python 渲染进程，Rust 作为附加进程会增加总 RSS。不能把这一结果当作当前统一方式的整机收益，也不能把 HTTP 基准当作帧率提速证明。

`Cargo.lock` 固定 serde_json、httparse、form_urlencoded、rusqlite 及其传递依赖。crate 代码沿用仓库 GPL-3.0；依赖各自许可见下表，不修改上游 SDK 或模型素材。正式分发二进制时需随附完整开源许可与依赖声明。最初信号片使用 cargo/rustc 1.97.0 和已有离线缓存；本轮为直接写入原 SQLite 日志，小范围获取了固定 `rusqlite 0.41.1` 及必要依赖，后续可按锁文件离线构建。

`rusqlite 0.41.1` 与 `libsqlite3-sys 0.39.1` 的原始声明为 **MIT**，不是推定的双许可。未启用 `bundled`、wasm 或语句缓存功能，不编译附带的 SQLite 源码；通过本机 `pkg-config` 链接系统 SQLite。本机系统版本 3.46.1，满足该依赖最低 3.45.3；构建限制为两并行任务。核对来源为[固定版本原始 Cargo.toml](https://github.com/rusqlite/rusqlite/blob/v0.41.1/Cargo.toml)与 crates.io 对应包，版本及校验和保存在 `Cargo.lock`。

锁文件中的完整依赖许可记录（来自本机对应版本原始 `Cargo.toml`；源码来自 crates.io，版本与校验和见 `Cargo.lock`）：

| 包 | 版本 | 上游许可 |
|---|---|---|
| form_urlencoded | 1.2.2 | MIT OR Apache-2.0 |
| httparse | 1.10.1 | MIT OR Apache-2.0 |
| itoa | 1.0.18 | MIT OR Apache-2.0 |
| memchr | 2.8.3 | Unlicense OR MIT |
| percent-encoding | 2.3.2 | MIT OR Apache-2.0 |
| proc-macro2 | 1.0.107 | MIT OR Apache-2.0 |
| quote | 1.0.47 | MIT OR Apache-2.0 |
| serde | 1.0.229 | MIT OR Apache-2.0 |
| serde_core | 1.0.229 | MIT OR Apache-2.0 |
| serde_derive | 1.0.229 | MIT OR Apache-2.0 |
| serde_json | 1.0.151 | MIT OR Apache-2.0 |
| syn | 3.0.3 | MIT OR Apache-2.0 |
| unicode-ident | 1.0.24 | (MIT OR Apache-2.0) AND Unicode-3.0 |
| zmij | 1.0.23 | MIT |
| bitflags | 2.13.2 | MIT OR Apache-2.0 |
| fallible-iterator | 0.3.0 | MIT/Apache-2.0 |
| fallible-streaming-iterator | 0.1.9 | MIT/Apache-2.0 |
| libsqlite3-sys | 0.39.1 | MIT |
| pkg-config | 0.3.34 | MIT OR Apache-2.0 |
| rusqlite | 0.41.1 | MIT |
| smallvec | 1.16.4 | MIT OR Apache-2.0 |
| vcpkg | 0.2.15 | MIT/Apache-2.0 |
