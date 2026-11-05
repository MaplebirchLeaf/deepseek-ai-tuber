# Rust 主核心契约

2026-11-02 本机生产入口已切到 `deepseek-broadcaster`。Go 直接启动可执行程序，
`main.py` 仅作 exec 门面；旧 Python 大脑不参与决策。这里只声明实际已验证的边界，
不把 Mock 回答、模型动作描述或旧链路录像当成真实游戏和公开直播证明。

## 业务所有权

`ConversationCore` 负责角色人设、隔离历史、完整窗口裁剪、请求预算、有限工具轮次、
最终内容检查与问答提交。宿主在借用状态机之外执行慢 I/O；不代理到原 My_handle 或
Chatgpt。Python 能力 worker 只执行单次原始模型 HTTP、媒体和绑定游戏的动作。

- Runtime 统一管理明确枚举的大小角色和事件种类；高优先级先行、同级 FIFO。
- 满队列拒绝新事件，不默默删旧事件；输入节流与开始一轮的节流分别计时。
- 一个物理模型槽位；取消使 lease 失效，旧请求回收前不重叠发起新一轮。
- 每次 provider 尝试先记账，两角色和工具轮次共享预算；0 为无限。失败或取消不退计数，
  不自动重试。预算暂不跨进程持久化。
- lease 绑定 Runtime、ticket 和 epoch；旧轮次、异源实例和重复完成均拒绝提交。
- 记忆事务期间仅持短状态锁，不在事务回调中执行 HTTP 或媒体 I/O。
- 模型只得到明确音乐工具；游戏采用经过图像和坐标校验的 observe/move/click/right_click/drag 计划。right_click仅为私有Gamescope游戏窗口的固定右键单击，不接受任意button、键盘或宿主桌面回退。
  无键盘、桌面回退、任意 shell、购买、凭据读取、预算修改或开播工具。

## 控制与媒体协议

| 控制 | 生成 epoch | 聊天播放 epoch | 全部声音 epoch | 最终模式 |
| --- | --- | --- | --- | --- |
| pause | +1，清待处理 | 不变，已有语音可结束 | 不变 | paused |
| resume | +1，清待处理 | 不变 | 不变 | running |
| clear_chat | +1，清待处理 | +1 | 不变，歌曲继续 | 原模式 |
| estop | +1，清待处理 | +1 | +1 | estopped，静音锁存 |
| reset | +1，清待处理 | 不变 | 不变 | paused，仍静音 |

重复 pause/resume 幂等；急停只能 reset 后另行 resume。核心无论配置保存为何状态均
从暂停启动。游戏接管另有递增 game_generation，同一 chat epoch 内接管再恢复也不能
复活旧帧动作。Python 在入队、实际输入和返回时重新校验；等待 RPC 不阻挡核心急停。

宿主只监听环回 HTTP；限制 Host / Origin、64KiB header/body、64 个请求头和读取时限。
原路径 `/send`、`/llm`、`/tts`、`/runtime/*`、`/music/*`、`/game/*` 与音频完成回调
继续可用；未知方法、控制或工具字段拒绝。舞台浏览器仅放行已保存的本机端口。
显示名不是身份：手工公开事件用稳定会话，私有 `/llm` 预览使用不可由 `/send` 指定的
保留前缀，不进入公开主动话题。真实平台尚需提供可信稳定用户 ID。

能力 RPC 为自有子进程 JSONL 管道，不监听外部端口。boot、epoch、单调 command ID 和
actor 不由模型选择；worker 默认暂停，拒绝重放。请求和帧均有界，错误为固定代号。
异常、EOF、超时关闭所拥有的 worker；控制同步失败也关闭 worker，不能只显示静音。
Go 仍核对 PID、启动时间和进程组，只停止自己的能力链，不杀 Steam 或外部进程。

`provider.complete` 接受 Rust 已选上下文；Python 从私有配置取 Key、URL、模型 ID，
不重建人设或历史。每次最多一个 HTTP，SDK max_retries=0。思考协议按
[供应商说明](../../docs/DEEPSEEK_PROVIDER.md)；原始 reasoning_content 只活在当前私有轮次，
不进字幕、语音、日志和长期事实。

原 Audio / Pygame、TTS、音乐与 Linux 口型链继续复用。语音和音乐有独立取消域；
/llm 只返回文字，不额外播报；/tts 为操作员试听，不自动入队。资产重放仅接受注册过的
root/out 常规音频并核对文件身份。没有跨崩溃 durable outbox 或恰好一次播放保证。

## 记忆与可见性

MemoryScope 精确匹配 character/channel/session；拒绝空白和控制字符，不归一化身份。
已有数据库 NO_CREATE / NOFOLLOW、500ms 锁等待，兼容七列原问答 schema。
完整 Q/A 事务成功才产生最终 SpeechCommand；失败/取消不写半轮，不残留到下轮上下文。
两角色分别启用/禁用和设置窗口；persist=false 使用有界 RAM，全局存储关闭也不得写库。

| 模块 | 契约 |
| --- | --- |
| knowledge | 类型化事实、偏好、事件、摘要、目标；来源 ID、候选/确认/替代/遗忘；同 key 单一当前版本 |
| extraction | 成功 Comment/Talk 后重读原始问答，提炼明确偏好；幂等验证来源，模型草稿仅 Candidate |
| history_search | FTS5 trigram literal 查询与触发器维护；精确 scope、短查询有界扫描，不用跨范围排序统计 |
| vector_store | 真实 f32LE + cosine，scope/model/dimension 隔离，有限候选；无 embedding 模型或 ANN 声明 |
| recall_visibility | 遗忘/替代来源统一从短期、全文、向量召回排除；损坏/半安装失败关闭 |

派生记忆是数据，不产生工具权限。派生失败不撤销原问答；宿主 memory_degraded 标志
提示本轮以外的记忆维护异常。原档案保留不等于物理删除；向量生成、模型通用摘要与长期
记忆确认/纠错面板仍未接入。详见[记忆架构](../../docs/MEMORY_ARCHITECTURE.md)。

迁移必须显式 `--migrate-memory`：先在私有配置目录创建一致性 0600 备份，再安装派生
schema，双向 EXCEPT 核对七列原问答。普通启动遇到缺库或未安装 schema 明确失败。

## 可复验检查

```sh
CARGO_BUILD_JOBS=2 cargo fmt --manifest-path rust/broadcaster-core/Cargo.toml --check
CARGO_BUILD_JOBS=2 cargo clippy --offline --locked --manifest-path rust/broadcaster-core/Cargo.toml --all-targets -- -D warnings
CARGO_BUILD_JOBS=2 cargo test --release --offline --locked --manifest-path rust/broadcaster-core/Cargo.toml --all-targets
cargo run --release --offline --locked --manifest-path rust/broadcaster-core/Cargo.toml --example mock_conversation
```

状态机和 SQLite 回归使用合成私有数据；真实 CLI/HTTP 测试启动 Rust 可执行程序和
Python Mock 管道，覆盖暂停/急停、预算、角色/身份/私有预览隔离、旧成功与旧失败回包、
阻塞语音时急停、worker 控制失败退出及原数据保护。另有原媒体、配置与 Go/TS 回归。

实际 Rust → 原 Audio → 字幕/口型 → OBS 的缓存回放已通过，0 新模型/TTS、无外放，
18.033 秒 1920×1080 H.264/AAC。本轮不宣称真实模型多轮、完整游戏经营、真实观众或
长稳整场通过；这些仍是公开开播前的验收。无 unsafe、新向量服务或整套可选依赖安装。
源码沿用项目 GPL-3.0-only，第三方和角色素材仍按各自许可。
