# deepseek-ai-tuber 迁移记录

## 当前状态（2026-11-02）

生产主进程已由 Go 实际切换为 Rust，原 Python 大脑已停止并退役；Python 仅保留
管理及受限媒体/供应商能力。46 条原问答经备份和双向字段对比未变，缓存声画已完成
18.03 秒横屏 1080p 有声回放，实体扬声器静音，未增加真实模型或 TTS 请求。
最终 Python 回归为 **1052 passed / 1 skipped**，新的 29 项 Rust HTTP 防护、语音错误
和预算验证全部通过。正式观众、持续游戏经营与公开推流不由这些结果代替。

先看[实际接管与旧代码退休](#rust-实际接管与旧-python-大脑退休)。下方早期分支、
数据库原型和 Python 运行记录是迁移历史，不表示仍有 Python 主播核心常驻运行。

## 来源与范围

新仓库位于 `/home/maplebirch-leaf/Data/GitHub/deepseek-ai-tuber`，迁移分支为 `migration/linux`。来源为相邻旧仓库 `dafeiyu-ai-vtuber` 的本机工作树：

- 来源分支：`linux-live-test`。
- 来源 HEAD：`2a1816fe1c54f2acf047b50f48a4ca9dabf3dc4c`。
- 快照包含在该 HEAD 之上的未提交工作，**不是单独检出该提交即可复现的干净版本**。
- 最初复制的源码清单、大小与 SHA-256 在 [SOURCE_SNAPSHOT.json](upstream/SOURCE_SNAPSHOT.json)。后续迁移修复以新仓库 Git 记录为准，不回写来源快照。
- [旧 README 快照](upstream/README.source-snapshot.md)原样保留，包含当时的来源、版权和许可声明；其中状态和路径是历史记录。

初次迁移先保留原消息处理与适配链路，再按用户要求由 Rust 接管业务核心；原音频、Live2D 和游戏控制能力继续复用。只搬迁有效代码与必要测试。旧仓库源码、私有环境和原始录像保留，作为回退与历史证据；本轮不删除旧仓库。

## 本机运行数据

源码迁移和私有运行数据迁移分开完成。以下为 2026-11-02 的本机切换结果；旧配置与旧数据库保留，没有创建空库代替既有记忆。

| 项目 | 来源/约束 | 新位置与迁移结果 |
| --- | --- | --- |
| Python 环境 | 旧项目现有 `.venv`；必须核对解释器、激活路径与可执行脚本，不能只改目录名 | 原环境独立复制到 `~/.local/share/deepseek-ai-tuber/venv`，新 `.venv` 为其入口；38 个启动/激活脚本路径重定位，解释器与导入路径核验通过 |
| 受保护主配置 | 由 `LUNA_CONFIG_PATH` 选择；含 API/语音配置，权限应限制到本人 | `~/.config/deepseek-ai-tuber/config.json`，目录 0700、文件 0600；新启动脚本与 Go 默认值一致 |
| 人设、记忆设置 | 大鲸鱼与小鲸鱼分别保存；本机每角色 32 轮、启用持久化；核对角色与频道隔离 | 两角色卡显式写入各自 `preset`，保留 `character_id`、`channel`、`memory`；每角色 32 轮、持久化，未合并历史 |
| SQLite 记忆与事件 | 使用一致性备份，保留历史、角色、会话与事件；核验完整性和记录数 | 停旧核心后用 SQLite backup 至 `~/.local/share/deepseek-ai-tuber/events.db`（0600）；9 表、8,227 行迁移时逐表一致，含 46 条对话，逐条全部字段与源库一致，`integrity_check=ok`，并另建发布前校验备份 |
| 本地模型与 Cubism 运行时 | 实际文件本机迁移，许可单独记录；渲染服务限制可读取的资源路径 | 两模型与 Core 已复制到新目录且被 Git 忽略；购买包小鲸鱼保留 44 表情/8 动作/口型，实际 HTTP 与 OBS 合成核验通过 |
| Rust 可选信号服务 | 服务源码/二进制及实际选项须核对；失败时原 Python 信号服务可回退 | 新目录 offline release 构建与 5 项测试通过，当前舞台为 `--stage-backend rust`；二进制不提交 |
| 协同进程路径 | 配置中的 Python、舞台脚本等绝对路径必须逐项改为新目录 | `executable` 与 `parameters[0]` 均改新目录；核心、worker、舞台实际 cwd/配置路径已核验 |
| OBS、声卡与伴侣 | 保留已验证的 OBS 配置、虚拟声卡标识、Wine 前缀及登录态；不能整体重命名内部 ID | 原 OBS/Wine/账号环境保留；重新执行静音路由，实际物理输出静音、OBS 人声有电平。新目录没有公开输出 |
| 游戏运行环境 | Steam/Proton、Gamescope、输入与捕获组件在仓库外，不能用 Mock 结果替代实际游戏 | 保留原环境；实际游戏与两角色已出现在 OBS 新画面，本轮未新做游戏鼠标操作或经营验收 |
| 缓存与录像 | 历史证据留旧目录；新输出位置由当前运行配置决定 | 新 `out/`、`log/`、`.local/` 全部忽略；复制一条历史公开测试语音到 `out/migration-replay/`；历史录像留旧目录 |

源码盘实际为 `fuseblk`，本机上对其文件执行 `chmod 0600` 不生效。含密钥的主配置、迁移前配置副本、记忆库与发布前备份均放在 HOME 的 ext4 私有目录，实际权限已核验；`.gitignore` 只负责不上传，不能代替文件权限。不要把受保护配置复制到仓库的 `.local/`。

配置中保留 `dafeiyu_stream` 等兼容名称，是为了继续使用现有声卡与采集链路，不代表仍从旧源码运行。迁移验收应查实际进程工作目录、命令行和配置路径。

新旧核心不能同时争用 8081、8082、12345、5500 等端口，也不能同时写同一记忆库。切换时先暂停自动行为并停止旧受管核心，再从新目录启动；核对真实进程，不能只看页面是否打开。

## 本轮验收

旧仓库测试与录制只作为迁移基线，详细边界见[彩排记录](直播内容防护与整场彩排.md)。新目录结果另列，避免把“复制成功”写成“开播通过”。

| 验收项 | 新目录结果 |
| --- | --- |
| 源码/声明完整性、未带入凭据或运行产物 | 来源清单、原 README、LICENSE 与第三方声明保留；真实 API/Fish Key 源码扫描无匹配；模型/Core、数据库、截图、录制、虚拟环境不入 Git。既有源文件行尾空白保留，未整库格式重写 |
| Python 回归、TS/JS 检查、Go 构建及必要 Rust 检查 | `pytest tests/unit -q -ra`：1,658 passed / 1 skipped（可选 protobuf）；Rust offline release build/test：5 passed；Go race/vet/build、两套 TypeScript 6.0.3 strict、Bun `--check` 通过；Node：68 passed |
| 管理界面、原核心、双角色人设与既有记忆读取 | 新 `deepseek-ai-tuber.service` 管理新目录，旧 panel 服务已停止；`/api/status` 显示新配置。两份人设已同步并重启，启动暂停、游戏手动、模型请求 0 |
| 回复重放、语音、字幕、口型与角色表现 | 仅重放一次历史公开测试语音，0 新 LLM/TTS；口型峰值 0.4167、字幕精确匹配；主角 23 表情/8 动作，小角色 44/8，OBS 合成两者均可见 |
| 音乐/聊天分路、暂停、清队列、急停 | 原机制与相关回归保留；本轮真实执行恢复/重放/暂停，结束暂停。未新点歌或做带载急停/清队列、音乐并播实测 |
| 1920×1080 OBS → 伴侣本地画面与声音，实体输出静音 | 新目录 OBS 合成图与人声电平已核验（峰值 0.5896），物理输出静音、公开推流 false；本轮没有新编码录制，伴侣端重验待做，未借用旧录像宣称新验收 |
| deepseek 真实游戏操作、持续游玩及经营结果 | 保留已有开门证据；完整经营/成交尚未通过 |
| 正式观众、真实礼物、公开直播 | 未通过；本地模拟与录制不能替代 |

大鲸鱼与小鲸鱼的独立大脑已经在来源代码中接通；这不等于两个无限制代理。它们共享接口和请求预算，主角可调用游戏鼠标，小角色只陪聊；故障会熔断，操作员可以暂停和急停。正式测试前仍需确认实际配置和内容防护。

本轮还修复并回归验证了缺源误建空库、写库失败遗留半轮输入、备份失败保留损坏副本三类风险。记忆架构现状与后续 Rust/长期检索计划见 [记忆架构](MEMORY_ARCHITECTURE.md)。

本机证据（均忽略，不上传）：

- `.local/migration-verification/summary.json`：工具版本、13 项构建/检查命令与日志。
- `.local/migration-verification/private-data.json`：逐表数量与迁移收据，不含对话正文或密钥。
- `.local/migration-validation/verification.json`：单次回放、字幕、口型、OBS 电平采样。
- `.local/migration-validation/speaking.png`：1920×1080 实际合成画面。
- `.local/game-wiki-20261102/verification.json`：匿名 Wiki 检索、阅读的实际 HTTP 结果。

本机面板为 `http://127.0.0.1:8081/`，服务为 `systemctl --user status deepseek-ai-tuber.service`；没有启用开机自启动，也不会自动开播。

暂停态 8 秒短采样：Rust 信号服务 RSS 约 2.49 MiB、CPU 0.5%（一个逻辑核按 100%）；Python 主播核心约 162 MiB、1.12%。原始收据为 `.local/migration-verification/current-load.json`。这不是游戏/生成负载或长期峰值测试，不用它推断满载性能。后续优先按实际热点迁移 Rust，不因换语言重写数据存储语义。

## 清理边界

源码纳入 Git；`.venv/`、`.local/`、缓存、构建目录、合成音频、录制、日志、Cookie、数据库与本地模型不纳入 Git。默认配置和人设文本可以跟踪，但不能混入本人密钥、QQ 私聊、真实身份或其他私密资料。

本次先移除运行产物和无关历史材料；动态 provider、平台注册、原播放链路和兼容 WebUI 仍保留。它们存在动态导入与测试耦合，不能仅凭“本次没有选择”删除。后续按“查调用者 → 改入口/测试 → 回归 → 删除模块”的顺序分批裁剪；不通过减少测试、删除许可或关闭故障检查来瘦身。

历史操作文档集中在 [archive](archive/README.md)，不再作为首页使用说明。未随迁移复制的原始证据会标记原位置，留在旧仓库查阅，不为方便浏览复制全部录像和缓存。

## 回退

1. 在新面板暂停自主行为，停止本机声画桥接与受管核心；保留新生成的必要日志和数据库一致性备份。
2. 确认新目录进程已退出、端口释放，再恢复旧入口和旧受保护配置路径。不能让新旧控制面板同时管理一组核心。
3. 若新库写入了新记忆，先备份新库，再决定继续使用新库还是恢复迁移前快照。不要直接用旧库覆盖新数据。
4. 从旧仓库按原入口启动，核对配置、既有记忆和采集状态。回退不需要删除新仓库，也不需要重新下载已在本机的模型。

## 许可证与公开开播

保留根 [GPL-3.0 LICENSE](../LICENSE)、各第三方声明和原作者署名。大肥鱼项目与 Luna AI 的代码来源见[来源 README](upstream/README.source-snapshot.md)。GPL 条款与上游额外商业授权说明分别记录；程序、Live2D、音色、音乐和 SDK 的许可不能互相替代。

素材与外部服务的最新状态统一看 [ASSET_LICENSES.md](ASSET_LICENSES.md)。未确认的素材不因迁入新仓库而获得公开直播、商业化或再分发权。正式观众接入、游戏完整流程和公开开播仍须用相应的实际结果验收，不以静态检查或本地模拟宣称完成。

## 发布与正式开播交接

源码已推送至 [MaplebirchLeaf/deepseek-ai-tuber](https://github.com/MaplebirchLeaf/deepseek-ai-tuber)，远端核验为 Private，默认分支 main；本机仍在独立 migration/linux 分支。Key、数据库、本地模型/Core、购买材料和录制没有上传。GitHub CI 在上传后单独运行，本地回归通过不写成远端 CI 已通过。

最终服务已重启加载当前源码与两套人设：聊天暂停、队列为空、游戏手动，模型请求 0。官方伴侣 SDK 的 DEFAULT/RECORD 查询均成功且为空，OBS 本地传输与公开推流均关闭。现有本地接口不能证明账号登录、电脑开播权限、AI 标识、标题分类或收礼状态；旧临时窗口控制会话已经结束，不能沿用它来点击开播。正式开播仍需通过官方界面逐项核验这些真实状态，本轮未对外开播。

本轮继续将模型动作/表情控制器迁为严格 TS，保留原浏览器入口与 Cubism 调用契约；新增缺失模型目录/过期生成物检查，Node 全套 68 passed、strict TS/Bun 检查通过。实际浏览器显示小鲸鱼就绪并应用“脸红”，错误日志为空；不是以模拟测试代替浏览器加载验证，也没有据此宣称 CPU 已下降。

## 2026-11-02 Rust 统一画面服务与试播准备

- 本机已显式启用 `--renderer-backend rust`：同一 Rust 进程监听 12345/5500，原 Python 画面入口只做模型元数据准备后 exec，保留 Go 的 PID/启动标识/进程组监管。实际停止、重启已通过；角色问答库和人设未改。
- Rust 直接写已有 `runtime_records` 日志，拒绝缺库/坏库/缺表，不造空库或改 schema；真实回放的字幕事件入库已确认，46 条角色对话保持不变。
- 新增的实际 Cubism URL 回归修复了内部重复斜杠被拒导致模型不显示的问题；保留了失败录制证据，不把首次仅语音/字幕通过写成整场通过。修复后两角色在浏览器与官方伴侣成品中均确认可见。
- 新最终成品 `.local/rust-live-final-validation/2026-11-02-19-02-00.mkv`：16.6 秒、1920×1080、30fps、AAC 48kHz 双声道，整段解码通过，峰值 -1.7 dB；字幕精确匹配、口型峰值约 0.4099。使用缓存公开测试语音，0 新模型、0 新 TTS；物理输出静音。成品与截图均不上传 Git。
- Rust：29 项测试通过；Python 全套：1,673 passed / 1 skipped（可选 protobuf）；TS/JS 沿用此前严格检查与 68 项回归。统一舞台进程现场 RSS 约 6.7 MiB；此前 Python 静态服务与 Rust 信号服务 RSS 合计约 25 MiB。这是服务侧进程口径，不是整机或完整直播的收益对照。
- 游戏曾因截图 SDK 会话失效触发旧清理退出。本轮修复为撤销输入并进入 degraded，保留游戏；显式急停保持原权限。4 项回归、98 项相关测试通过。单个 Steam 入口已迁到新仓库，并正常载入已有存档到第 1 天 550 信用点的柜台；只有两次载入菜单点击，没有 AI 自主成交证明。
- 官方伴侣确认已登录、横屏，原素材存在；没有点击开始直播。20 分钟桌面控制已结束，锁屏抑制释放。窗口焦点不稳定，标题/分类、平台 AI 声明和正式电脑直播权限仍未完成核实；普通业务 JSB 与现有 MediaSDK pipe 分离，未假造权限、调用申请或提取登录凭据。

当前聊天暂停、游戏手动，OBS 本地传输和伴侣录制均已停止；不自动进行下一轮 API 调用或公开开播。统一模式运行故障会退出受管进程并显示失败；原 Python/信号兼容方式仍可显式选择回退，原数据不随切换删除。

## Rust 核心迁移与代码清理

用户已选择：Rust 主核心完成验证后再开播。本节初次记录时生产业务仍是 Python；
后续实际接管见文末。`rust/broadcaster-core` 在 `feature/rust-core` 分支验证，不以更改
CI 名称冒充切换。

首批删除五项已核对调用关系的过期文件，共 392,033 字节：未使用的 `utils/logger.py`、
被同名活跃 package 遮蔽的旧 `protobuf/douyin.py`、未加载的 `iconfont.js` 与
`iconfont.json`、未引用的 `favicon-256.ico`。保留真正使用的 protobuf package、
`.proto`、CSS/字体、64px 图标、原始许可证和来源快照，移除旧日志调用注释及失效的
Linguist 条目。清理后 Python 全套 1,705 passed / 1 skipped。

Python 主程序、Audio 和旧 LLM/平台注册在实际 Rust 宿主接管前继续保留。NiceGUI
兼容入口已在后续清理中退役，不能再使用 `start_legacy.sh` 或 `webui.py` 回退；回退
应选择独立旧仓库和既有受保护配置。生成的浏览器 JS 仍是运行产物，不能因有 TS
源文件就删掉。用户录像、数据库、音色、模型和配置不属于冗余代码。

## Rust 记忆和思考协议独立验收

在 `feature/rust-core` 实现调度、上下文、现存 SQLite 问答事务、内容防护、类型化音乐
工具轮次及能力执行边界后，继续加入结构化长期记忆、自动偏好提炼、历史 FTS5、本地
向量库和当前 DeepSeek 思考协议。共 161 项 Rust release 测试通过，严格 Clippy 无告警，
格式检查及独立 Mock 进程通过；最后一次 Python 全套为 1,728 passed / 1 skipped。

整体 SQLite 联测实际安装三套新 schema，验证重启、来源、角色/私聊隔离与跨层遗忘，
逐字段确认原问答未变。只使用临时合成库；没有在当前私有 events.db 安装新表，也未
使现用 Python 核心改用这套 Rust 记忆。通用模型提炼和语义 embedding 尚未实际接入。

当前官方最新思考接法按 2026-10-17 的 V4.1-Flash-1017 和现行文档核对；工具回合
推理只作有界私有回传，最终正文才交给记忆和媒体。第三方网关是否提供同代模型与
接受这些参数尚未消耗 API 实测。DeepInfer 本机不安装，详见 [供应商记录](DEEPSEEK_PROVIDER.md)。

本轮仍为 0 新模型 / 0 TTS / 0 公开开播，生产聊天暂停。下一片需接 Rust 受管宿主、
provider 与原能力 RPC，再验证真实声画、游戏和连续运行，之后才能宣布生产核心切换。
源码与测试会保存到既定私有仓库；未把用户模型、账号、原私聊或录制提交。


## Rust 宿主启动接线与旧界面退休

本节记录 2026-11-02 本轮源码与离线检查，不能替代现场生产切换结果。Go 已实际启动 Rust 主核心，旧 Python 大脑已停止并进入源码退休；正式开播仍需完成
全场互动和游戏验证。

Go 的新启动计划直接运行 `rust/broadcaster-core/target/release/deepseek-broadcaster`，
保留 `main` 进程名、独立进程组、PID/启动时间核验和停止规则。缺少可执行文件时
明确提示 `bash tools/build_core.sh`，不会自动降级到旧大脑。就绪检查必须返回
`code=200` 与 `data.brain_backend="rust"`。根 `main.py` 只提供 `exec` 兼容门面，
不再启动 `src/main.py` 或常驻 Python 父进程。Go 的 Python 管理 worker 仅负责配置、
数据管理与本机工具；Rust 持有业务循环，原媒体能力由受限 stdio worker 执行。

已退役 50 个旧 UI 源文件（661,224 字节）以及 21 份 NiceGUI 专属测试文件和基线。
进程记录读取模块移至 `src/utils/process_records.py`，继续核验真实 PID、进程组与
启动时间；管理 worker 已不依赖旧 UI。混合测试保留 provider、播放、权限、预算、
隐私、取消和队列部分，旧 UI 的组件布局检查随入口退休。全局 pytest fixture
不再预加载旧 UI 或旧大脑，所需旧大脑 fixture 使用局部导入。

三份已有用户改动 `src/webui_app/live2d_controls.py`、
`ui/admin/src/views/stage.ts`、`ui/admin/assets/admin.js` 保留原字节，未纳入删除。
前者仅为保留尚未合并的界面改动，同时保留其小型 `PageConfig` 定义；它不是新的
运行入口，不要求重新安装 NiceGUI。模型、声音、私有配置、数据库、原始许可和
来源快照均未删改。

本轮离线检查包括 Go race/vet/build、127 项相关 Python 测试、282 项静态与路径测试，
以及 17 项配置测试的 debug/release 验证。配置测试使用合成的私有临时 JSON 和 SQLite，
验证 2MiB 限制、0600/当前 UID、最终文件拒符号链接、缺库拒绝、不改原数据、人设与
轮数保持、角色 scope 碰撞拒绝、错误规则 fail closed；配置加载不保存供应商地址、
Key、Fish 凭据或 Cookie。后续联合测试总数以最终切换收据为准。

## Python 依赖收束

去除 NiceGUI 直接依赖，并把管理 worker 需要的 FastAPI、Starlette、Uvicorn、HTTPX、
aiohttp 和 Pydantic 显式列入 Linux 最小集，避免依靠旧 UI 的间接依赖。只为旧 UI
显式钉住且没有源码引用的 `docutils` 也已解除。保持既有版本约束，未升级保留的包。

| 当前安装锁 | 清理前包数 | 清理后包数 |
| --- | ---: | ---: |
| `requirements/core.lock.txt` | 82 | 58 |
| `requirements/linux-local.lock.txt` | 74 | 51 |
| `requirements/linux-speech.lock.txt` | 76 | 53 |

仅从官方 PyPI 读取解析所需数据，旧源码包的 metadata 使用临时隔离环境生成；
没有向本机 `.venv` 或系统安装、卸载、升级任何包，也没有编译音频扩展。
每个保留包的版本都与原锁逐项对比，未增加新运行包。生成用临时约束和收据位于
`.local/core-host-migration/dependency-probe/`，它们不进入 Git。

旧 `requirements/llm.txt`、`platform.txt` 及对应两个组合锁已随退休的 provider/平台注册
删除，Poetry 对应组也已移除；不保留可误装的入口。其余 ASR、visual、chat-with-file
及额外 TTS 组合仍是历史或按需适配依赖，不属于当前 Rust 启动必需安装集；下一片
按剩余媒体调用逐项核查，不为了启动主播安装全部可选组。固定 Gitee SDK 来源仅在
Git/上游快照保留，没有伪造为 PyPI 来源。

CI 在系统 SQLite/媒体开发依赖和 Python 能力依赖准备好后，才执行 Rust core 的
`cargo fetch --locked`、离线 `build_core.sh` 与 Host/Mock 测试；早期 Go 构建步骤
仅检查脚本语法和构建 Go。没有使用修改 CI 名称代替本机运行证明。


## Rust 实际接管与旧 Python 大脑退休

主控 `/api/process` 启动成功，已通过 `/proc/<main>/exe` 确认主进程是本仓库
`rust/broadcaster-core/target/release/deepseek-broadcaster`；其能力子进程仅为
`python -m capabilities`，状态返回 `brain_backend=rust`、暂停且就绪、模型请求为 0。
46 条原问答经过显式迁移前备份及双向 `EXCEPT` 对比保持不变。

缓存语音已走 Rust → 原 Audio → 舞台 → OBS：18.03 秒，1920×1080，AAC 48kHz 双声道，
口型峰值 0.4846、OBS 音频峰值 0.6854，实体扬声器保持静音；没有新增模型或 TTS 请求。
这些是本地回放结果，不能视为真实观众、长时间游戏经营或公开推流通过。

确认接管后删除 26 份旧核心/provider/平台源码及直连 SDK 的旧验证工具，共 520,117
字节：`src/main.py`、`utils/my_handle.py`、`secondary_brain.py`、全部旧 `gpt_model/`
与 `platforms/`，以及 `tools/verify_music_agent.py`。根 `main.py` 的 Rust exec 入口保留。
新的管理 worker、stdio 能力和媒体入口都没有这些导入，不保留 dummy 旧大脑。

跨媒体代码继续保留：`audio.py`、`audio_handle/`、`common.py`、`message.py`、
`broadcast_guard.py`、`runtime_control.py`、`song_requests.py`、网易云适配、
`ProbablyStolenBackend` 与 Gamescope/EIS 链，以及角色配置校验和记忆导出/恢复。
`RuntimeStore` 仍调用 `utils.db.SQLiteDB`，因此数据库包装器没有随旧 handler 删除。
protobuf/vendor 和上游许可来源没有在这批扩大删除。

旧 SDK、旧 handler 的实现测试随实现退休；适用于新链的规则由 Rust runtime、
conversation、memory、guard、thinking、Host/RPC 和 Python capability 测试保留。
两份真实导出/恢复测试改用 RuntimeStore 合成完整问答，继续检查角色、频道、用户、
原始七字段、权限、散列和错误回滚。旧 Python 路由 AST 测试已改成隔离 Rust Host 的
真实 HTTP 测试，覆盖三个公开入口的内容防护、来源拒绝、显示名隐私、TTS 错误脱敏
和跨暂停/恢复的全局预算；只使用 Mock 与临时私有库，不影响生产画面和数据。

当前不存在额外 `utils/gpt.py`，没有虚构该删除项。清理收据和验证日志位于
`.local/core-host-migration/retirement/`；最终全量测试数字以本轮最终收据为准。


### 最终清理计数与回归

| 清理项 | 数量 | 说明 |
| --- | ---: | --- |
| 旧 UI 源码删除 | 50 份，661,224 字节 | 不含保留的用户界面改动，也不把模块搬迁算成删除功能 |
| 旧业务核心与 SDK 直连工具删除 | 27 份，520,117 字节 | 两类源文件合计 1,181,341 字节 |
| Git 中被删除的原路径 | 126 条 | 包括退休测试/基线、四个废弃依赖入口，以及模块/测试重命名的旧路径；不是 126 个运行模块 |

最终完整 Python 回归实际结果为 **1052 passed / 1 skipped / 1 个既有 UTC 弃用警告**，
耗时 34.24 秒。新增真实 Rust HTTP 检查 29 项全部通过，包括耗尽全局请求预算后返回
429、经过暂停与恢复仍不增加请求或自动重试。首次回归正是这条检查发现预算错误被
取消提示覆盖；修正后重建宿主，再跑全套得到上述结果，未降低断言。

最终 smoke 校验 16 个管理/能力/媒体模块，不导入退休大脑，0 供应商请求、0 音频播放、
0 服务启动。受保护三份 UI 文件 SHA-256 逐项保持一致；这些检查在最终整合提交前执行，未卸载本机包或修改模型/声音/录像；
Git 提交与私有推送结果以本轮最终 Git 记录为准。


### 切换后收尾

舞台 Origin 单独授权，只能读取 `/music/status` 和 GET 预检；控制面板与核心 Origin
保持独立，拒绝端口角色碰撞。真实 HTTP 检查确认舞台不能调用控制、发送回复或读取
核心/游戏状态；服务端与 CORS 响应头都限制方法。Rust 完整回归增至 244 项。
主控同时修复 `/proc` 在子进程退出瞬间返回 ESRCH 的竞态，只将已退出进程认定为停止，
不放宽权限、UID、PID 启动时间或进程组检查；确定性错误注入和 20 轮定向 race 通过。
