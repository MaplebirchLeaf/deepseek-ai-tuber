# deepseek-ai-tuber

大鲸鱼与小鲸鱼的 Linux AI 虚拟主播项目，面向《深空当铺》游戏与聊天，输出横屏
1920×1080。复用大肥鱼项目的语音播放、Live2D、音乐和游戏后端，业务核心已由 Rust 接管。
本机及 GitHub 私有仓库保留开发历史、原许可和来源；没有公开推流的自动步骤。

## 当前状态

2026-11-06：Rust 负责调度、模型上下文、受限工具、内容防护、记忆与游戏规划；Python
保留原供应商单次请求和音频/音乐/游戏能力，Go 管理进程，TypeScript 呈现舞台与控制台。
大鲸鱼主玩游戏，小鲸鱼优先回应观众；人设、音色及私人记忆分别保存。

- 原播放链贯通真实播放标识，字幕与同一段语音的结束同步；PCM间隙和暂停不当作结束。
- 游戏使用实时只读状态与本轮截图规划，经验有来源、分代际保存；保留人工接管、暂停和急停。
- 点歌优先插播，空闲播放网易云选定曲单；歌曲、语音、游戏独立混音，当前100%/10%/45%。
- 点歌回执在有界 Rust 工作线程等待，音乐或语音响应慢时，观众轮询与其他回应继续运行。
- 直播舞台显示真实当日Token用量、当前歌名、`点歌 『歌曲名』`、鱼干与进场；未确认数据不补造。
- Rust自动保存明确偏好与带来源的经历原话；通用摘要、语义向量和可靠跨场观众识别尚未完成。
  经核验的平台观众ID现已支持跨读取会话记忆；缺ID继续隔离。本机补齐Wine标准COM兼容层，
  公开栏接口已通过2/2验证，真实观众消息中的身份仍待后续实场验收。

**公开互动尚未验收通过**：原厂伴侣在Live高负载下仍可能读取延迟/断连，真实新礼物、
独立进场、观众点歌及正常自动下播仍需逐项核对。Wine伴侣约8GiB的历史占用不等于已优化。
本地模型/缓存重放、Mock或离线界面读取不代替平台实测。11月6日完成约10分钟公开
试播，手机确认声画可见、可听；入口将部分进场/礼物降成评论，点歌文字混入昵称前缀，
鱼干和进场仍为0。自动正常下播未获确认，本机停推流后由手机确认直播结束，不能算验收通过。

原517条历史问答与后续新增对话保留；两角色语音、口型与字幕收尾已有本地证据。
完整证据与未验收事项见[本地验收](docs/BROADCAST_PILOT.md)、[公开互动入口](docs/DOUYIN_OFFICIAL_EVENTS.md)、
[记忆架构](docs/MEMORY_ARCHITECTURE.md)及[实时游戏状态](docs/GAME_STATE_ACCESS.md)。

## 启动

已有 Python 环境、私有配置、记忆库和本机素材时：

```bash
bash tools/build_core.sh
bash tools/build_control.sh
bash start.sh
```

构建复用现有工具链，不安装全部依赖。Rust 缺失时明确失败，不回退到已退休的旧核心。
打开 <http://127.0.0.1:8081/>，在面板启用能力链后默认暂停，再按需要恢复。
先暂停生成，再清队列或急停；停止能力链后退出主控。

“能力链运行中”只表示程序已启动；顶栏显示“AI已暂停”时不会说话，须点“恢复生成”。
当前混音固定为人声100%、游戏45%、音乐10%，自动压低/恢复已关闭；音乐参数保存后重启能力链生效。
观众点歌优先插播，切歌只作用于歌曲通道。当前按用户要求停播，本地验收不自动打开平台直播。

| 入口 | 用途 |
| --- | --- |
| `start.sh` | Go 主控与 TS 面板，从面板管理 Rust 核心和舞台 |
| `rust/broadcaster-core` | 核心可执行程序及业务、记忆、RPC 模块，默认端口 8082 |
| `rust/game-state-reader` | 固定游戏当前进程的Rust只读状态工具；不读旧存档补值 |
| `main.py` | 兼容门面，只 exec Rust，无常驻 Python 父进程 |
| `tools/serve_linux_live2d.py` | 生成模型元数据后 exec Rust 统一舞台，端口 12345 / 5500 |
| `tools/start_obs_local.sh` | 原 OBS 本地采集 |
| `tools/companion_local/bridge.py` | OBS 到官方伴侣的环回声画传输，见[说明](tools/companion_local/README.md) |

真实配置：`~/.config/deepseek-ai-tuber/config.json`；记忆库：
`~/.local/share/deepseek-ai-tuber/events.db`。API 地址、Key、音色与人设在面板保存，
凭据不进入 Git。用 `LUNA_CONFIG_PATH` 可指定另一份受保护配置。不要安装全部可选组；
依赖及现有环境见 [requirements](requirements/) 与[迁移记录](docs/MIGRATION.md)。

## 目录职责

| 目录 | 职责 |
| --- | --- |
| [rust/broadcaster-core](rust/broadcaster-core/) | Rust 主播核心、结构化记忆、全文/向量存储与能力 RPC |
| [rust/stage-signal](rust/stage-signal/) | Rust 静态舞台、字幕、口型和互动信号 |
| [src/capabilities](src/capabilities/) | Python 能力 worker；无独立模型历史或自主循环 |
| [src/control_worker](src/control_worker/) | 配置、备份、存储和本机工具管理 |
| [src/utils](src/utils/) | 仍被媒体、游戏与管理链调用的上游兼容模块 |
| [src/stage](src/stage/) / [ui/admin](ui/admin/) | 严格 TS 舞台与面板，Bun 生成浏览器 JS |
| [control](control/) | Go 主控、受管进程身份核验及本机 API 代理 |
| [Live2D](Live2D/) | 角色渲染与素材路径；模型/SDK 按各自许可提供 |
| [configs](configs/) / [data](data/) | 可跟踪配置、人设、游戏知识及必要静态表；无真实密钥 |
| [tools](tools/) / [tests](tests/) | 构建、备份、采集与离线回归 |
| [docs](docs/) / [vendor](vendor/) | 当前文档、上游许可与第三方来源 |
| `.local/` / `out/` / `log/` | 忽略的本机构建、缓存、合成及验证证据 |

旧 NiceGUI、Python 大脑及其不再使用的平台注册已退役；原目录和 Git 历史保留来源。
仓库中少量尚未合并的旧界面改动单独保留，不是生产入口。没有删除用户模型、数据库、
声音、录像、凭据或版权声明。浏览器 JS 生成物和 Cubism SDK 保留其正常文件格式，
不会为语言占比手工重写 SDK。

## 设计与验收

- [运行架构](docs/ARCHITECTURE.md)、[Rust 核心契约](rust/broadcaster-core/SPEC.md)。
- [记忆架构](docs/MEMORY_ARCHITECTURE.md)：原始档案、偏好提炼、全文检索、记忆图和向量边界。
- [DeepSeek 协议与 DeepInfer 评估](docs/DEEPSEEK_PROVIDER.md)。
- [人设与来源](configs/characters/README.md)、[角色音乐参考](docs/角色音乐参考.md)。
- [迁移与本机证据](docs/MIGRATION.md)、[内容防护与彩排](docs/直播内容防护与整场彩排.md)。
- [素材许可](docs/ASSET_LICENSES.md)、[伴侣声画接入](tools/companion_local/README.md)。
- [历史文档](docs/archive/README.md)记录旧实现，不作当前操作手册。

## 来源与许可

基于 [zbsdsb/dafeiyu-ai-vtuber](https://github.com/zbsdsb/dafeiyu-ai-vtuber)，其上游为 [Ikaros-521/AI-Vtuber（Luna AI）](https://github.com/Ikaros-521/AI-Vtuber)。保留原作者版权、[GPL-3.0 LICENSE](LICENSE) 和第三方声明。GPL 的代码权利与上游另列的商业授权声明分别记录，不把程序许可证套用到模型、声音或外部服务。

迁移前 README（含原有来源与许可说明）完整保留在[来源快照](docs/upstream/README.source-snapshot.md)，文件清单及哈希见 [SOURCE_SNAPSHOT.json](docs/upstream/SOURCE_SNAPSHOT.json)。本仓库没有随附账号凭据、私有记忆、商业素材授权或可直接公开直播的承诺。
