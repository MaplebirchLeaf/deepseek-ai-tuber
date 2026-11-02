# 可选 Rust 本机舞台信号服务

只接管原 5500 HTTP 信号端口；Python 12345 静态资源、模型清单和舞台配置、LLM、记忆及声音链路继续使用原实现。默认仍为 Python，不自动构建或下载依赖。

在仓库根目录构建并检查：

```bash
cargo build --offline --release --manifest-path rust/stage-signal/Cargo.toml
cargo test --release --offline --manifest-path rust/stage-signal/Cargo.toml
.venv/bin/python -m pytest tests/unit/test_stage_backend.py tests/unit/test_stage_signals.py tests/unit/test_linux_renderer_server.py -q
```

显式选择方式（不要与已运行画面服务同时启动；已有端口不会被接管或终止）：

```bash
.venv/bin/python tools/serve_linux_live2d.py --stage-backend rust
```

不传参数或传 `--stage-backend python` 沿用 Python。二进制缺失、启动失败时回退 Python；如果原端口已被占用，回退也会正常报错退出。Rust 子进程退出时，父进程先排空已发出的事件、沿用 Python `caption_printer.emit` 写入原日志/SQLite，再启动 Python 回退。字幕 ID、思考角色/时间、特效序号和互动序号保留，避免旧桥晚到覆盖新状态。慢存储会对写事件和故障回退产生背压，沿用原服务的日志持久化取舍；只读轮询不产生事件日志。

包装器使用专用 stdin 管道和 `--watch-stdin` 生命周期哨兵：即使父进程被 SIGKILL、来不及执行 Python 清理，Rust 也会在管道 EOF 时退出释放端口。无需轮询父 PID，也不使用多线程不安全的 `preexec_fn`；独立命令行未传该参数时仍可独立运行。集成测试实际杀死隔离父进程，以 Linux pidfd 确认子进程退出并重新绑定其端口。

保留 `/health`、`/state`、`/send_message`、`/thinking`、`/effect`、`/interaction` 的 GET 参数与成功 JSON 语义、默认角色、Unicode 字符截断、25 秒思考 TTL、15 秒/最多 12 条互动、Origin 白名单、CORS 和 `no-store`。POST（包括非法 JSON）、HEAD 等方法维持 501；错误响应保留状态码，Rust 使用短 JSON 错误体。新服务限制同时 32 个连接、整份请求头总计 2 秒和 64 KiB；超量返回 503/431。字幕文件使用独立写锁和原子发布，不阻塞状态锁，不让旧 ID 覆盖新 ID。

增加固定只读 `/out/songroom/mouth.json`。Rust 与 Python 回退均只读取 `out/songroom/mouth.json`，最多 16 KiB，拒绝符号链接、非法 JSON、未知字段和无效口型值；只接受 PCM 估算/隔离演示的既有口型字段，不提供任意文件读取。正常响应保留 Origin/CORS/no-store，不进入日志。12345 原口型路由保留兼容；前端可渐进切换到信号服务。

隔离基准（两个随机端口，临时目录，固定相同客户请求量，不连接现场服务/OBS/模型/声音）：

```bash
.venv/bin/python rust/stage-signal/benchmark.py
```

输出每条路由各后端的请求量、延迟 p50/p95、服务进程 CPU 秒数及 RSS。state 用原 Python Handler 对比 Rust；mouth 用原 Python RendererHandler 对比 Rust。两者使用语义相同 JSON 输入；实际响应字节数一并报告（序列化空格会不同）。不会调整浏览器轮询/帧率。Python 渲染进程仍保留，所以 Rust 作为附加进程会增加总 RSS；独立信号进程 RSS 差不能当成整个项目内存下降，也不能把 HTTP 基准当成整机或帧率提速证明。

`Cargo.lock` 固定离线依赖：serde_json、httparse、form_urlencoded 及其传递依赖。crate 代码沿用仓库 GPL-3.0；依赖分别为 MIT/Apache-2.0、MIT/Apache-2.0、MIT/Apache-2.0 许可（详见依赖原始清单/许可文件），未修改上游 SDK 或模型素材。正式分发二进制时需随附完整开源许可与依赖声明。此切片本机验证使用 cargo/rustc 1.97.0，未安装或 fetch 新包。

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
