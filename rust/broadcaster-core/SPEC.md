# Rust 主核心：调度、上下文与记忆

状态：独立库、离线 Mock 验证；**尚未接替生产 Python 核心**。

目标是把真正的业务状态所有权逐步交给 Rust。此片拥有事件排队、调度、
请求预算和生成取消边界；不包含网络、音频播放器、游戏输入或常驻服务。
SQLite 记忆是独立模块，通过同一生成提交边界调用，不读取真实库做测试。
`ConversationCore` 另负责角色人设、隔离历史、上下文裁剪、有限工具轮次和最终问答提交。
它返回类型化 provider / media 请求，由宿主在独占状态机借用之外执行 I/O；不是代理到
原 `My_handle` 或 `Chatgpt` 再让 Python 决定上下文与工具。

## 契约

- 一个 Runtime 统一管理大小鲸鱼事件；角色为明确枚举，payload 不被解释为命令。
  只有操作者适配层可调用 control，观众和模型文本不能授权恢复、调预算或清锁存。
  payload 的长度限制和直播内容防护仍由原适配层负责；本库不取代 BroadcastGuard，
  不允许把未过滤的 payload 直接交给语音或公开字幕。
- Scheduler 使用数字越大越优先、同优先级 FIFO。优先级由可信适配层分配，
  不从观众正文或模型输出读取。满队列拒绝新事件，不默默删除旧事件。
- max_pending 为 1–100，统计排队和当前有效 inflight。沿用 Python 的全局
  min_input_interval（0–60 秒）；另外提供 min_speech_interval（0–60 秒），
  限制开始一轮的间隔，两者不混用。时间由调用者注入单调 Duration，倒退拒绝。
- 同时只有一轮物理 inflight。取消会清空队列、作废本轮 lease，但旧 provider
  尚未返回时仍占据槽位；必须 finish/commit 拒绝后回收，防止恢复后重叠请求。
  这是原 handle_lock/turn_lock 串行语义，不宣称已终止外部 HTTP 请求。
- 不可伪造的 lease 绑定 Runtime 实例、ticket、generation epoch。只有当前有效
  lease 可 reserve_model_request 或 commit_with；不同 Runtime、旧 epoch 和已完成
  lease 均拒绝。一次完成最多提交一次。
- 每次实际 provider 尝试前都调用 reserve_model_request；限额 0 表示无限。
  大小鲸鱼、同轮多工具回合共用计数。失败或取消也不退费，不自动重试，任何控制
  动作都不重置预算。配置只在构造时提供，本库不赋予模型修改权限。
- commit_with 在持有 Runtime 独占借用时验证并同步执行记忆/完成回调。
  取消后不调用回调；回调失败回收 inflight、返回错误，不报告完成。回调必须自行
  提供数据库事务原子性，不做 HTTP 等慢 I/O；不能在回调里重入控制 Runtime。
  事务成功后的日志和媒体发布应放在回调外，不能因日志异常把已保存问答当未提交重试。

| 控制 | 生成 epoch | 聊天播放 epoch | 全部声音 epoch | 最终模式 |
| --- | --- | --- | --- | --- |
| pause | +1，清待处理 | 不变，已有语音可结束 | 不变 | paused |
| resume | +1，清待处理，重置输入节流 | 不变 | 不变 | running，解除静音 |
| clear_chat | +1，清待处理 | +1 | 不变，歌曲可继续 | 保持原模式 |
| estop | +1，清待处理 | +1 | +1 | estopped，静音并锁存 |
| reset | +1，清待处理 | 不变 | 不变 | paused，保持静音 |

running→resume、paused→pause 为幂等；急停时 pause/resume 拒绝，只能 reset 后
另行 resume。reset 在非急停时拒绝。播放器未声明支持时启动 paused+静音，
resume 拒绝。此片只返回状态，不驱动游戏/播放器；未来适配层必须保留原清理动作。
尤其已暂停时再次 pause，游戏可能被另一路恢复；游戏适配层仍须执行必要的暂停，
不能因为本状态机 epoch 未改变而跳过游戏副作用。

## 与当前源码的对应

- `src/utils/runtime_control.py`：输入限流、三种 epoch、锁存急停和 guard_generation。
- `src/utils/my_handle.py:process_data/process_last_data`：pending、handle_lock 串行。
- `src/utils/audio.py:priority_mapping`：高数字优先；播放队列与歌曲有独立取消域。
- `src/utils/gpt_model/chatgpt.py:reserve_request/_reserve_request`：每次请求先记账，0 无限。
- `src/utils/secondary_brain.py:create_small_brain`：小角色共享主预算，独立记忆 scope。

新优先级调度器尚未代替旧的按事件类型定时批处理。公平性/抢占、真实 provider、
TTS/OBS/Wine、观众事件入口、进程恢复预算持久化、Rust 主进程及生产切换均为非目标。
不因为库测试通过宣称真实游戏、公开互动或完整成交通过。

## 同片 SQLite 记忆边界

`MemoryScope` 精确匹配 character_id/channel/session_id，分别最多 64/64/256 个
Unicode 字符；拒绝空白标识和控制字符，不 trim、不归一、不把显示名当身份认证。
可信适配层负责提供稳定身份，不能把 QQ 等私聊 scope 改写成公开直播 scope。

`MemoryStore::open` 只打开已有常规文件和兼容 conversation_turns 表，NO_CREATE、
NOFOLLOW，拒绝符号链接，quick_check 校验，SQLite 等锁上限 500ms；不创建 schema、
不打开真实库测试。history 只读指定 scope，最近 1–50 对按 id 选择再按插入顺序返回，
窗口不会删除旧记忆，系统时间倒退不改变对话顺序。save_turn 保存完整问答及时间，
INSERT 或 COMMIT 失败均事务回滚，不返回成功；不提供任意 SQL 或无 scope 全库导出。

取消原子性由 `Runtime::commit_with` 持有：只有其检查通过的同步回调调用 save_turn。
MemoryStore 本身不能辨认模型回包是否过期，不能绕过该入口直接写入生成结果。
原问答层本身不做提炼或摘要；新增派生节点、检索与遗忘见后文。生产备份、迁移和媒体仍由原链路承担。

## 文件与验证

`src/runtime.rs` 是纯状态机；`src/memory.rs` 是独立 SQLite 边界；
`tests/runtime.rs` 使用合成事件、可控时钟和 Mock provider，无网络/真实音频。
类型与方法用 snake_case，错误用枚举，不解析任意工具参数，不增加 unsafe。

```sh
CARGO_BUILD_JOBS=2 cargo test --offline --manifest-path rust/broadcaster-core/Cargo.toml
CARGO_BUILD_JOBS=2 cargo clippy --offline --manifest-path rust/broadcaster-core/Cargo.toml --all-targets -- -D warnings
cargo fmt --manifest-path rust/broadcaster-core/Cargo.toml --check
```

成功条件：优先级/FIFO、容量、双节流、单 inflight、共享预算、控制矩阵、旧结果
禁止完成/写记忆、失败不记成功都有离线断言。保留原生产链路和回退，禁止自动切服务、
读取私聊、创建真实空库、调用付费 API、改变权限或提交密钥。源码通过验证后可发布到
既定私有开发分支；不因此自动启用生产或公开开播。

## Rust 对话决策契约

`conversation.rs` 是单所有者状态机。`start_next` 返回拥有上下文的 `ModelRequest`，
宿主调用 provider 时不持有状态锁；模型返回后必须把原不可伪造的 `RequestId` 交回
`accept_reply`，不能从模型文本或 HTTP 正文重建 lease。控制动作可在两步之间执行。
网络失败调用 `fail_model`；工具失败调用 `fail_tool`；没有自动重试。宿主崩溃后的预算
恢复、HTTP 超时、工作线程回收和监督重启尚未在此库实现。

- 当前只允许 `channel=live`，主/小角色固定匹配 `main` / `pet`。QQ 等私聊 scope
  明确拒绝，不借公开 SpeechCommand 交付私人回复。身份必须来自可信入口，昵称不是认证。
- 系统人设固定在首条 system 消息，后接相同角色/频道/会话的完整历史问答和当前输入。
  历史重新过内容规则；超出字符预算仅裁剪最旧的完整问答对，绝不删除数据库历史。
  字符预算不是 tokenizer 计算，实际 provider 的 token 上限仍需宿主检查。
- provider 请求前计入共享预算。工具后续调用同样计费；到限、失败和取消不退费。
  输出 token 默认 8192，可配置 32–65536；这只是请求值，不保证供应商接受该值。
- 固定音乐工具类型有播放查询、切歌、暂停/恢复、0–100 音量；默认只广告播放、切歌
  与音量，暂停/恢复需明确能力授权。模型输出不能扩大 `music_actions`。无任意 JSON 工具名、
  shell、文件路径、开播、模型改预算或游戏鼠标。游戏和其他能力须另做类型化适配验收。
- 当前最多 4 个工具轮次（可配置 0–8）；禁止重复 tool ID；能力端只返回与动作匹配的
  固定事实枚举。`Queued` 仅表示入队，不能写成已经播放成功。
- 完整最终文字先过规则，再在 `Runtime::commit_with` 内同步写现有 SQLite 事务。
  写入失败不返回语音命令。保存成功后才返回携带 boot/epoch/command_id/actor 的语音
  命令；保存与实际播出是不同状态，尚无 durable outbox 或恰好一次播放保证。
- 能力宿主必须在真正执行副作用时再次核对 boot/epoch 并去重，控制动作须同步撤销旧
  能力授权和清理实际队列。只有生成 Rust 命令不能证明旧 TTS 已被取消。

`src/capabilities` 提供 Python 的纯注入媒体执行边界，直接调用原 Audio 队列，
不导入/构造 `My_handle`、`Chatgpt`、GameAgent 或自主定时器。它映射 Rust epoch 到
本地 Audio epoch，不假设两者整数相同。当前测试用 FakeAudio，尚未接 authenticated
RPC 或生产 Audio；不得称为生产 Python 核心已删除。

标准 completion 的 JSON 编解码放在 `completion.rs`，只组装受限函数与完整消息，
不包含 API Key、URL、模型配置或 HTTP 传输。供应商兼容格式依据
[DeepSeek 官方 API 文档](https://api-docs.deepseek.com/)；本片没有调用真实服务。

## 独立进程验收与尚未完成项

```sh
CARGO_BUILD_JOBS=2 cargo test --locked --manifest-path rust/broadcaster-core/Cargo.toml --all-targets
CARGO_BUILD_JOBS=2 cargo run --locked --manifest-path rust/broadcaster-core/Cargo.toml --example mock_conversation
```

示例在系统临时目录自建合成库，结束后删除；不读取本机私有配置、角色记忆或 API Key，
不连接外部网络。单行 JSON 收据标明 `brain_backend=rust`、`provider=mock`、`media=fake`、
`production=false`；断言双角色隔离、重开历史、两次迟回取消、工具轮次和预算拒绝。
本机也在清空环境、PATH 不含 Python/Go/Bun 时直接执行已编译示例，结果一致。
这证明业务核心的独立运行边界，不证明真实 DeepSeek、TTS 或自主游戏通过。

生产切换前还必须完成：

1. Rust 受管宿主与操作员入口，保留现有 Go/TS 面板，不另造 UI。
2. provider 传输、超时与原私有配置读取，真实 API 请求前逐次记预算、不自动重试。
3. 受保护的能力 RPC 和实际 Audio 构造，严格关闭原 Python 大脑、闲时循环及 copywriting
   producer；不可只设“暂停”后继续让两个调度器共存。
4. MusicAction 与原 SongRequests/BroadcastTools 的显式映射；游戏观察、输入、截图、
   暂停与会话失效保护另做类型化迁移，不能把任意旧工具 dict 穿透给执行器。
5. 同一缓存语音的声画回放、旧结果拒播、人工接管、恢复和连续运行；保存前后逐行核对
   现有角色库。通过后才切生产入口、清掉被替代 Python 职责和旧回退，再谈正式开播。

## 来源与依赖许可

本模块沿用项目 GPL-3.0-only；运行和媒体逻辑契约来自本仓库原 Python 源码，
不是复制第三方角色、语音或游戏素材。27 个 registry 包全部来自 crates.io，精确
版本与 SHA-256 在 `Cargo.lock`；下表来自对应版本的原始 Cargo metadata。
相比已有舞台依赖仅增加 Unicode/正则所需 8 个包；不安装系统组件，不引入向量服务
或 HTTP 框架。系统 SQLite 沿用舞台的动态链接方式与最低版本要求。原始依赖许可
保留在 registry 源码中；分发二进制仍须随附这些声明和项目许可证。

Unicode 策略明确固定 16.0.0；未知未分配码点拒绝公开输出。常见公开/合成向量
与 Python 对照，不能声称所有 Python/Unicode 版本逐码点完全一致。新隐私规则
会加强原实现的真实漏检，旧实现的放行不作为必须保持的兼容行为。

| 包 | 精确版本 | 原始许可声明 |
| --- | --- | --- |
| aho-corasick | 1.1.5 | Unlicense OR MIT |
| bitflags | 2.13.2 | MIT OR Apache-2.0 |
| caseless | 0.2.2 | MIT |
| fallible-iterator | 0.3.0 | MIT/Apache-2.0 |
| fallible-streaming-iterator | 0.1.9 | MIT/Apache-2.0 |
| itoa | 1.0.18 | MIT OR Apache-2.0 |
| libsqlite3-sys | 0.39.1 | MIT |
| memchr | 2.8.3 | Unlicense OR MIT |
| pkg-config | 0.3.34 | MIT OR Apache-2.0 |
| proc-macro2 | 1.0.107 | MIT OR Apache-2.0 |
| quote | 1.0.47 | MIT OR Apache-2.0 |
| regex | 1.13.1 | MIT OR Apache-2.0 |
| regex-automata | 0.4.18 | MIT OR Apache-2.0 |
| regex-syntax | 0.8.11 | MIT OR Apache-2.0 |
| rusqlite | 0.41.1 | MIT |
| serde | 1.0.229 | MIT OR Apache-2.0 |
| serde_core | 1.0.229 | MIT OR Apache-2.0 |
| serde_derive | 1.0.229 | MIT OR Apache-2.0 |
| serde_json | 1.0.151 | MIT OR Apache-2.0 |
| smallvec | 1.16.4 | MIT OR Apache-2.0 |
| syn | 3.0.3 | MIT OR Apache-2.0 |
| tinyvec | 1.13.3 | Zlib OR Apache-2.0 OR MIT |
| unicode-general-category | 1.0.0 | Apache-2.0 |
| unicode-ident | 1.0.24 | (MIT OR Apache-2.0) AND Unicode-3.0 |
| unicode-normalization | 0.1.24 | MIT/Apache-2.0 |
| vcpkg | 0.2.15 | MIT/Apache-2.0 |
| zmij | 1.0.23 | MIT |

## 长期记忆与最新 DeepSeek 思考适配

以下均为独立 Rust 实现和真实临时 SQLite 验证，生产宿主尚未切换。

- `knowledge`：节点与来源、候选/确认/修订/遗忘、同范围关系；同 key 单一有效版本，
  来源指回原始完整问答。保存候选幂等，重启不重复，模型推测不自动确认。
- `extraction`：源问答成功提交后自动提炼明确的用户偏好；其他模型草稿通过严格 JSON
  边界录为 Candidate，不能从模型 JSON 指定 scope/origin/status/source IDs。
  派生失败只报告 `MemoryUpdate::Failed`，不撤销已经保存的原问答或重试旧回复。
- `history_search`：显式安装 FTS5 trigram 索引及事务触发器；literal 查询、跨近期窗口
  查历史，短词全范围有界扫描。排序不读取其他角色/私聊的语料统计。
- `vector_store`：真实 SQLite f32LE 向量、精确 cosine、model/dimension/scope 隔离，
  候选扫描上限 10,000；暂未接 embedding 模型，不声称语义检索已启用或使用 ANN。
- `recall_visibility`：已遗忘/替代来源统一退出短期、全文、向量和节点召回；原问答与
  审计记录保留。残留知识表或不兼容 schema 失败关闭，不能认作从未启用而恢复召回。
- 原问答采用追加记录。纠错通过新来源和节点修订，不原地改写旧来源；外部直接编辑
  同 ID 的问答后，必须使派生记忆/向量失效并重新构建，当前不保证自动重新 embedding。
- `thinking`：按当前 DeepSeek-V4.1-Flash-1017 协议提供分任务 Off/Low/High/Max，
  当前工具回合的 `reasoning_content` 和工具前说明仅在有界会话中临时回传。
  旧问答作为 user 历史档案数据，不伪造丢失的旧助手推理；Final/错误/取消清缓存。
  原始推理不进入公开回复、TTS、字幕或长期事实。网关支持仍需真实预算内验证。

```sh
CARGO_BUILD_JOBS=2 cargo test --locked --manifest-path rust/broadcaster-core/Cargo.toml --test memory_system
CARGO_BUILD_JOBS=2 cargo test --locked --manifest-path rust/broadcaster-core/Cargo.toml --test thinking
```

整体记忆联测同时安装三种派生 schema，核对完整原问答、隔离、重开和跨层遗忘。
没有从实际私有库取样或执行 schema 迁移；没有 embedding、模型或 TTS 请求。
语义 embedder、通用模型自动摘要、操作员 UI、Rust 宿主和真实声画适配仍需下一片。
最新供应商依据和 DeepInfer 硬件调查见 [接入记录](../../docs/DEEPSEEK_PROVIDER.md)。
