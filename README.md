# deepseek-ai-tuber

大鲸鱼与小鲸鱼的 Linux AI 虚拟主播工作目录。沿用大肥鱼项目的消息处理、模型适配、语音队列和 Live2D 链路，整理有效源码、配置模板与测试，不另建一套主播系统。当前主要内容是《深空当铺》游戏与聊天，输出采用横屏 1920×1080。

这是从本机旧项目工作树迁出的新仓库，保存于 GitHub 私有仓库。新目录已通过完整回归和缓存语音、字幕、口型、双角色画面实测；Rust 统一画面服务已上线，并补过官方伴侣 1080p/30fps 有声成品验证；公开直播、真实观众与完整游戏经营尚未通过。迁移来源、私有数据切换和回退方法见 [迁移记录](docs/MIGRATION.md)；旧仓库保留。

当前继续在 `feature/rust-core` 分支迁移真正的 Rust 业务核心，**验收后再开播**。
Rust 已实现独立调度、角色上下文、受限音乐工具轮次、内容规则及 SQLite 问答提交，
通过 Mock 验证；现用 Python 核心尚未切换。接口、可运行验收和剩余边界见
[Rust 核心契约](rust/broadcaster-core/SPEC.md)，不以语言占比或 CI 名称代替运行证明。

## 启动与停止

本机迁移完成后，在仓库根目录运行：

```bash
# 已有 Python 环境、私有配置和本地模型；不安装整套可选依赖
bash tools/build_control.sh
bash start.sh
```

打开 <http://127.0.0.1:8081/>，先在控制面板核对「人设与大脑」「直播内容防护」「声音与画面」「音乐与游戏」「记忆与数据」。核心启动后默认暂停生成，确认状态后由操作员恢复。没有自动开播步骤。

入口分工：

| 入口 | 用途 |
| --- | --- |
| `start.sh` | Go 主控和 TS 管理界面；从面板启停原 Python 核心 |
| `main.py` → `src/main.py` | 原主播核心，默认本机接口端口 8082 |
| `tools/serve_linux_live2d.py` | 现有 Live2D 页面（12345）与字幕、口型信号（5500） |
| `tools/start_obs_local.sh` | 现有 OBS 本地采集配置 |
| `tools/companion_local/bridge.py` | OBS → 官方直播伴侣的本机声画桥接，详见[接入说明](tools/companion_local/README.md) |
| `start_legacy.sh` / `webui.py` | 保留的原 NiceGUI 管理界面，作为兼容回退入口 |

API 地址、模型、Key 和人设在面板配置；Key、会员登录态和推流凭据不写入 Git。默认私有配置为 `~/.config/deepseek-ai-tuber/config.json`，也可用 `LUNA_CONFIG_PATH` 选择；记忆库为 `~/.local/share/deepseek-ai-tuber/events.db`。实际迁移位置见 [迁移记录](docs/MIGRATION.md#本机运行数据)。依赖按 [requirements](requirements/) 分组维护，现有环境优先复用；不要直接安装所有可选平台、ASR、模型或游戏组件。

先在面板暂停聊天与自主行为，再清队列或急停。停止核心后再退出主控；仅关闭 Go 面板进程可能保留已登记的协同进程。

## 原链路与双角色

```text
人工/观众事件 → 原 My_handle 与调度 → deepseek 模型适配器
                                      ↓ 受限工具、角色记忆
                       原 Audio / TTS 队列 → Pygame 播放
                                      ↓
                       字幕 + Live2D 口型/表情 → OBS → 伴侣
```

大鲸鱼负责主要聊天与游戏；小鲸鱼拥有独立人设、会话和记忆范围，负责陪聊。两者复用同一接口配置并共享请求预算，不能把一个角色的历史串进另一个角色。本机使用配置为**每个角色 32 轮上下文**、持久记忆；这是配置值，迁移后需核对，具体状态见迁移记录。场景可选择只显示大鲸鱼、只显示小鲸鱼或共同出镜；小鲸鱼位于右下角，中间让给直播内容。

主播运行时可用游戏观察与鼠标、点歌切歌、分路音量和角色表现等受限工具。小鲸鱼没有游戏鼠标权限；没有任意 shell、凭据读取、购买或开播工具。观众输入、工具结果和待播放文字经过内容防护；人工暂停、清队列和急停始终保留。

## 目录

| 目录 | 职责 |
| --- | --- |
| [src](src/) | Python 主播核心、适配器、记忆、调度、运行控制；保留动态 provider 与平台注册所需模块 |
| [rust](rust/) | 已上线的统一舞台服务；独立验证中的 Rust 业务核心，两者状态分别记录 |
| [control](control/) / [ui/admin](ui/admin/) | Go 进程主控与 TS 管理界面 |
| [Live2D](Live2D/) | 现有角色渲染、舞台、字幕与交互表现；本机模型和 SDK 按各自许可提供 |
| [configs](configs/) | 可版本管理的默认配置、人设与游戏知识；不放真实密钥 |
| [data](data/) | 上游所需的选项表、问答等静态数据；私有记忆数据库另存 |
| [tools](tools/) | 启动、构建、备份、声卡、OBS、伴侣和游戏验证工具 |
| [requirements](requirements/) / [vendor](vendor/) | 分组依赖与保留来源声明的第三方代码 |
| [tests](tests/) | 原链路、运行控制、记忆、工具和 UI 的回归检查 |
| [docs](docs/) | 当前迁移、素材许可和整场验证；历史操作记录集中在 [archive](docs/archive/) |
| `.local/`、`out/`、`log/` | 本机构建、缓存、合成与录制结果，均不作为源码提交 |

## 已有验证与开播边界

旧目录已实际验证：真实回复 → 语音 → 字幕与口型，双角色显示、音乐与聊天分路、实体扬声器静音时 OBS/伴侣录制有声，以及伴侣横屏 1080p 本地声画。deepseek 已自主点击打开游戏店门，并继续观察和尝试后续操作。

尚不能宣称通过：游戏完整经营或成交、长时间无人干预稳定运行、真实公开观众弹幕与礼物闭环。模拟互动、进入主界面或显示游戏画面不能替代这些结果。既有测试与录像的准确范围见[彩排记录](docs/直播内容防护与整场彩排.md)。

正式开播所需资料集中在以下入口：

- [Rust 主后端与 TS 前端迁移路线](docs/ARCHITECTURE.md)。
- [记忆架构与尚未实现的长期检索](docs/MEMORY_ARCHITECTURE.md)。
- [角色人设与来源](configs/characters/README.md)、[音乐参考](docs/角色音乐参考.md)。
- [迁移记录与本机验收](docs/MIGRATION.md)：配置、数据库、环境、证据位置和回退。
- [直播内容防护与整场彩排](docs/直播内容防护与整场彩排.md)：黑白名单、隐私隔离、运行控制、游戏实测与未通过项。
- [素材授权记录](docs/ASSET_LICENSES.md)：角色、声音、SDK 和外部服务的权利状态；程序开源不代表素材获准公开直播。
- [伴侣本地声画接入](tools/companion_local/README.md)：本机传输、录制与成品核验；不包含公开推流方法。
- [历史文档索引](docs/archive/README.md)：调查过程与早期操作，不能当成当前状态。

## 来源与许可

基于 [zbsdsb/dafeiyu-ai-vtuber](https://github.com/zbsdsb/dafeiyu-ai-vtuber)，其上游为 [Ikaros-521/AI-Vtuber（Luna AI）](https://github.com/Ikaros-521/AI-Vtuber)。保留原作者版权、[GPL-3.0 LICENSE](LICENSE) 和第三方声明。GPL 的代码权利与上游另列的商业授权声明分别记录，不把程序许可证套用到模型、声音或外部服务。

迁移前 README（含原有来源与许可说明）完整保留在[来源快照](docs/upstream/README.source-snapshot.md)，文件清单及哈希见 [SOURCE_SNAPSHOT.json](docs/upstream/SOURCE_SNAPSHOT.json)。本仓库没有随附账号凭据、私有记忆、商业素材授权或可直接公开直播的承诺。
