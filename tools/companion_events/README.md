# 官方伴侣公开事件适配（当前13.2.4公开界面）

> 当前运行的是原厂13.2.4，使用本机公开界面读取器，原厂文件未修改。11月4日实际公开试播已收到评论并生成回复；冷发现、礼物富文本及价格分支现已修复，新的真实礼物与独立进场条目仍待验收。离线为`source_state=waiting_live`。见[当前接入说明](../../docs/DOUYIN_OFFICIAL_EVENTS.md)。下文13.2.3的安装、hash与attached收据全部为历史记录，不作为当前安装步骤。

## 当前入口：公开界面读取

11月6日公开试播后的投影修复：昵称普通span在AX树里被折叠、冒号span仍保留时，
原扫描会把昵称混入正文，导致点歌不再从命令开头开始。现只恢复同一NICK父容器内的
文本；若父容器已是整条消息则保留未知边界，不按正文猜昵称或稳定身份。
原厂13.2.4的活跃折叠区只消费Like与普通ACTION_ENTER，完整「发送者 来了」系统模板
可恢复被折叠的昵称；普通评论与其他尾文仍不会升级为进场。新礼物容器仅由Gift分支
渲染，在已验证gift行中，完整「发送者 送出 目录精确礼物名 xN」可恢复被AX省略的数量span。
价格仍只读受保护且新鲜的本机目录；歧义、未知礼物、额外尾文或普通评论中的同文均不计价。
对应本机原厂资源为`18806.5bd4571e.js`的Gift渲染分支，以及`5914.926131e7.js`的fold消费者；
未复制或修改原厂资源。实际C扫描、原序列化、Python投影与poll/ACK合成重放已覆盖这三条链路，
真实公开收据仍须重新验收，不回填已结束场次。UID诊断只记录固定失败分类计数，绝不以昵称补造ID。

本地压力审计还覆盖了2048条混合事件、延迟ACK与短暂读取缺口：礼物元数据丢失不重复感谢；
不同已证明UID在匿名修订后静默出现时建立独立连击基线，不追认旧匿名互动。同一已证明观众
改展示名不重开连击。该回放不运行Wine、不连接平台、不写正式统计，不能证明真实UID或UI高负载接收已通过。

11月6日本地修复：点歌和语音确认不再同步阻塞Rust观众轮询；只有一个有界点歌工作线程，
忙时歌曲保留原队列与期限，弹幕、礼物和欢迎继续派发。原生读取减少重复控制证明和无用
容器role查询；身份只读公开发送者锚点，并在正文完成后复核。Wine缺少的SimpleDOM标准
封送依赖可在独立前缀内构建、安装和卸载；本机公开栏接口实际从0/2恢复2/2，不修改原厂文件。
可选`viewer_key`立即哈希后沿原poll/ACK进入Rust稳定观众记忆；身份元数据波动不重放旧事件。
安装与范围见[观众身份说明](../../docs/COMPANION_VIEWER_IDENTITY.md)。这些本地验证不能代替
Live高负载下新弹幕、礼物、进场、点歌和真实用户身份的验收。

11月5日下午公开试播未通过：伴侣已有真实评论，但读取器只得到19节点的未完整主树，未验证Live，也未交付任何新观众事件；不能把本地模拟通过当成已接通。本轮新增同一精确主窗口的 `OBJID_CLIENT` 备用发现，仅在原renderer树缺少固定锚点时尝试；两次发现共用原512节点与7秒预算，仍只接受原公开栏类和前后相同Live控制。真实离线对照中原树47节点、备用主树55节点；人为令renderer入口不可用的本地对照可由备用树恢复START/offline证明，全程0次Name读取。149项入口相关检查及Wine严格编译通过；这证明备用路径可用，不证明当时Live19节点的根因或新的真实弹幕、礼物、进场已验收。

- `visible_native.c` / `visible_native.py`：核验当前用户、Wine前缀、官方映像、进程代际与公开容器，仅读取其中完整可见行。
- `visible_reader.py`：建立观察基线、识别新增或变化的行，生成明确标记的本地ID。
- `visible_feed.py`：后台读取、有限队列和原poll/ACK；已知数量的礼物按组合增量投影，未知数量只感谢，不补造价格。
- `gift_catalog.py`：只读本人伴侣的新鲜本机礼物目录；完整同名价格一致才提供钻石单价，目录失效不阻断普通聊天。
- `build_visible_native.py`：在本机私有目录构建并保存部署哈希；受保护配置选择`backend=visible_ui`及该部署清单。

启用时不导入旧历史，断线和公开容器变化后重新建立基线；共享富文本提示作为普通对话，未经确认不算进场。锁屏或身份核验失败停止读取。没有新增平台插件、平台网络接口或浏览器真实事件注入入口。

11月5日本地补验：在私有隔离库运行生产Rust二进制，重放一条已接收的真实评论，加入明确标记的合成小心心和进场；暂停时保存事实，恢复后均路由小鲸鱼，重复批次不重复计数。观众格式 `点歌 let me go` 经原Rust解析后接到本机真实音乐播放，插播《Let Me Go(共创版)》并在切歌后恢复每日推荐，音乐保持20%、实体输出静音。此轮模型与语音派发为Mock，未写正式记忆或统计、未公开开播；不能替代新真实礼物、进场及真实观众点歌的实播验收。私有收据为 `~/.local/state/deepseek-ai-tuber/interaction-validation-20261105/receipt.json`。

11月5日进一步修复：原厂13.2.4将普通`ACTION_ENTER`放在公开评论栏的折叠提示区，固定正文映射为“来了”。读取器仅将该区当前`appear`条目中一个独立`nick-name`、完整正文精确为“来了”的系统富文本识别为进场；普通评论里的同文字仍是评论，其余富文本提示仍不推定进场。`fold-area`的透明测量副本和`disapear`退场副本不读取，避免重复欢迎和计数。该结构来自本机原厂包静态核对，仍须以新收到的真实进场验收。

礼物组合使用已验证富文本片段的内部结构身份，独立`x1 → x2`数量及装饰尾文变化不再误开一个新组合；赠送者或礼物片段变化仍建立新组合。完整原文继续原样送入内容过滤，内部身份不进入公开事件。未知数量首次变成已知时建立基线，不回填旧数量。上述变化已有原生逻辑、投影和poll/ACK离线回归；模拟结果不写入真实鱼干、进场统计。

本次公开试播用户已从手机确认实际在播，不能因只读控制探针超时就宣称平台未开播。后续核对发现，控件短暂waiting/disabled会令旧投影的`control_group`消失，进而错误改变公开栏身份、清空未ACK和基线。身份现只绑定实际进程、主窗口、程序版本和公开栏代际；开关播控件仍单独严格核验。对于同一公开栏的短暂`unknown`，最多45秒暂停交付并保留原基线、组合累计和未ACK批次，不刷新Live心跳，也不允许派发；恢复已核验Live后再处理新增条目。明确offline、真正换代、锁屏、配置/映像/进程变化、坏协议和不确定超过45秒时仍清理并重建基线。读取异常只记录固定分类代码和次数，禁止日志输出例外正文、昵称、路径或凭据。

同样的有限保留只扩展到两种已认证的瞬时读取缺口：原生调用超时，或新helper明确返回“目标窗口已核验但暂缺公开栏”的退出码3。同一缺栏回执若已完整证明START/offline，仍优先硬清，不能因缺栏而覆盖明确的下播边界。异常前须有近期完整读取证明，异常后还要复核未锁屏、清单和运行环境摘要、映像/helper哈希及进程代际；不满足时仍硬清。下一次完整快照必须是同一公开栏身份才续传。普通异常、旧helper的笼统退出码2、坏JSON及不匹配的窗口均不因此取得软保留资格；瞬时缺口始终保持disconnected/attached，不借旧心跳变成Live。

## 13.2.3 历史适配记录

沿用本项目 GPL-3.0。这里只包含原创适配代码，不分发官方程序或账号数据。目标是已登录官方伴侣 **13.2.3.536865543** 正常收到的公开聊天、礼物与进场消息。没有平台抓取、Cookie、私聊、调试端口、登录绕过或开播方法；没有新服务、监听端口和依赖。

**本机已安装受审适配并正常冷启，owner 认证成功，生产轮询稳定为 `source_state=attached`；公开连接仍为 `connection=disconnected`，真实平台聊天、礼物和进场尚未验收。** 共享 IMHub 也接收 secretChatChannel，因此适配没有总线订阅，公开事件只取正常公开 looper 内的成功响应点。新安装的默认配置仍关闭，本机私有 profile 已单独启用。

2026-11-03 本机集成收据 `.local/pre-live/events-integration/receipt.json` 记录了三次稳定 `attached`、Rust 核心暂停、0模型请求和0待处理；39份日志/journal 的 owner token 命中计数为0，未输出凭据或原日志。收据不随源码上传。`attached`只确认本地适配加载和认证，不能代替公开消息接收或真实计数通过。

本轮消息 ID 命名空间修复已通过独立复审并更新本机模块，保留原件与更新后 hash，再按原启动器冷启。23项 Node 合成回归覆盖同原始ID跨消息类型、官方补V2前后、重试及礼物累计幂等；10项 Python 回归通过。应用和源码中的 `projection.cjs` SHA256 同为 `a907211220a57e41bfa8acd0d917b5774eaad144d4f00d57687cb0229058e9dd`；不能据此推定尚未收到的真实事件已经验收。

## 当前版本与价格分档边界（2026-11-03）

以上安装与 `attached` 收据仅对应 **13.2.3**。本机现运行原厂 **13.2.4.542841385**；旧版插入点不再加载，当前真实事件来源为 `disconnected`。新版完整性提示后已还原原厂文件，不能套用旧补丁或绕过校验来接入。媒体 SDK 管道可用、公开推流成功均不证明公开 IM 已接通；因此「今日鱼干」「今日进场」继续显示待接入。新版无损事件订阅接口尚未核实，真实聊天、礼物与进场必须另做验收。

礼物分档仅为展示分类：投影从收到的 `gift.diamondCount` 读取**每份平台钻石数**，不按礼物名称猜价、不换算人民币、没有金额字段时显示「未标价」。可选 `gift_unit_price` 随公开事件进入 Rust；必须为 1–1,000,000,000 的整数，非礼物不得携带。价格附表随原事件在同一事务写入，组合礼物只按新增长数量计总值，旧历史和手动模拟不回填价格。鱼干按实际平台价值累计：**1钻=1鱼干，单价×新增长数量**。未知价、旧历史无价格记录以及无价格的手动模拟只记 `unpriced_gifts`（待确认份数），不计鱼干；不以名称猜测小心心等礼物单价。旧 `points` 列保留原数量事实，新的统计只对价格附表做价值聚合，不把历史数量积分冒充钻石价值。

默认分档为「泡泡心意」1–9钻、「星光心意」10–99钻、「海潮心意」100–999钻、「鲸跃心意」1000钻起；这些是本站展示阈值，并非平台官方价档。私有 profile 可设置 `broadcast_interactions.gift_tier_thresholds: [10,100,1000]`，三项必须是严格递增整数且首项大于1。核心下次读取配置（重启核心）后生效，不修改已有事件事实。`/broadcast/status` 的 `gift_tiers` 给出本次展示阈值，`fish_food_basis: "platform_diamond"` 标识鱼干价值口径，`today/simulation.unpriced_gifts` 为各自未标价礼物份数；`recent[].gift` 给出 `unit/unit_price/quantity/total/tier/tier_label`；无价格的 `unit_price/total` 为 null。模拟与真实计数保持隔离。

本轮上述字段投影、组合去重、持久价格、配置边界和 HUD 展示仅通过**离线合成回归**，不能替代真实平台价值字段及实时事件验收。没有重启或修改正在运行的官方客户端。

升级已有数据库前先停止主播核心，再用新编译的 `deepseek-broadcaster --root <仓库绝对路径> --config <本机私有配置> --python <仓库虚拟环境Python> --migrate-memory` 执行显式迁移。该命令先创建仅本人可读的一致性备份，再添加价格附表并核对原对话未变；成功后才能启动新版核心。普通启动不会隐式修改记忆库，不能跳过迁移直接重启旧库。

观众画面的 `/broadcast/status` 只返回官方公开入口的真实事件及计数，查询在选取最近条数前排除控制台、QQ、模拟和未知来源，输出规范化 `source: official_companion`、`channel: public_live`，不泄露原房间键。内部数据与记忆保留，不能用昵称判断是否观众。旧 5500 信号流没有可信来源，因此默认不渲染其中的留言和进场/礼物提示；模型表情、动作、语音和口型链路不受影响。仅独立显式演练视图 `hud_demo=1` 可展示标明演练的测试数据；公开 API 不提供控制台聊天来填充空态。

## 静态核实的事实

本机包目录为 `resources/app/app.content`。以下为 UTF-8 解码后字符偏移，不是行号；采用普通本地文件静态检查，未伪称新的 REA 运行证据。

- `resource/js/13232.bb3bbcee.js` @341781，module23221：IMHub 仅在 renderer 内发布/订阅，`ensureDispatchModeReady()` 后分 legacy filter 与 message-loop 方法列表两种模式。
- `resource/js/73124.bdf09aed.js` @1131528/1131921：`WebcastChatMessage` 正常消费者读取 `payload.content` 和 `payload.user`。
- 同文件 @218453：`WebcastGiftMessage` 的 `giftId/groupId/groupCount/comboCount/repeatEnd`；@218656 附近官方消费者使用 `groupCount * comboCount` 累计量。结束回执不能重新当一份礼物。
- `13232` @291426：`ACTION_ENTER:1`，其余 Member 行为不是进场；@1265637 的 `ROOM_STATUS` 为 PREPARE1/LIVING2/PAUSE3/FINISH4。
- `main.js` @3787784、@3788448 与 @4952127：`SEND_REGISTERED_IM_MESSAGES`/`SEND_IM_MESSAGE_TO_MATEX` 只转发至内部 MateX/已注册视图，不是可从现有 SDK 管道直接读取的接口。
- `main.js` @797433 的 MainIPC 同时注册 Electron 和本地 pipe；@904465 的 SDK 通用派发有日志，因此本适配的固定方法必须在原派发和日志之前截获。
- `main.js` @3147688 的既有 `GET_LIVE_RUNTIME_SNAPSHOT` 只用于内部投影 status/roomId。适配不输出原 roomId、backtrackingRuntime、完整 store 或账号资料。

基线 main SHA256 `726ddddbfc9e5572abeea74b4968120f473767c34b4d5c4364fefdcd8bd27ede`，公开 looper42303 SHA256 `2f4db45c654fcf9f60228ed8136986ac9aaaf4722f6e256e168243c491c9f06f`。这些是安装前基线备份的文件身份，含历史兼容标记；当前运行文件已加入受审适配，不能用基线 SHA 误判为尚未安装，也不代替原厂签名或官方兼容承诺。

## 公开来源与心跳锚点

`resource/js/42303.3878a87e.js` module86182 legacy 使用正常 `/webcast/im/fetch/`；@6565 的 `c.cursor&&(this.cursorRef=c.cursor),this.internalExtRef=c.internalExt;` 后只在 `c.messages` 为数组时调用。此前已正常 fetch、解码且 alive 检查通过，空数组成功响应也可更新心跳。module47095 next 在 @15638 的 `for(const e of R)M=e.now,I=I.concat(e.messages);` 后仅在有成功解码 frame 时调用；同样覆盖零消息，不依赖 `E.length` 的 publish 分支。异常/停止/旧实例没有新心跳，5秒后降级；没有额外请求平台。

两类默认 config 由 module77702 的 `aP` 提供 `identity:'anchor'`；audience/guest 复用类时被明确拒绝。34759 的 secretChatChannel 不在这两个插入点内，即使使用相同roomId或伪装同方法，也不能走此来源。当前 helper 对公开全局实例做对象身份比较，不信任调用方自行给出房间字符串。

Node能力静态依据：同一next公开module47095 @约11590 已直接 `window.require("crypto")`，main WindowSimpleManager 的默认 webPreferences @5827579 为 nodeIntegration true/contextIsolation false；新增 hook 沿现有 Node能力读取本地原创模块，没有打开CDP/调试端口或改变webPreferences。主进程适配已通过冷启后的无凭据probe与认证poll核验；公开looper实际回调仍需在后续获准的平台测试中验证。

## 文件职责

- `projection.cjs`：三种公开消息的字段投影，原始 64 位 ID 不转为不精确的数字，公开事件 ID 规范为带域 SHA256；完整原文至多4000字符、昵称80字符，超限拒绝而非先截断。内容过滤由 Rust 在公开/入库前执行。
- `renderer.cjs`：仅由正常公开 legacy/next looper 的成功解码响应调用；不订阅共享 IMHub、不自建计时心跳。只接受 anchor、非 guest、当前全局公开 looper 实例；每条消息的 common.roomId、looper.roomId、当前公开 roomId 必须一致。每个 IPC 包最多128条且UTF-8≤64KiB，不截短正文。
- `queue.cjs` / `app-main.cjs`：只接受 home webContents 的主 frame，队列最多512条，每批最多32条且完整UTF-8回执小于192KiB；poll 不删除，只有匹配 ACK 才移除。满队列或带未确认事件换房间时明确 degraded，不能继续宣称 live。
- `connector.py`：能力 worker 使用的同步 Python接口，只调用已有固定本地 pipe。默认 disabled，不启动伴侣。每次先发无凭据 PROBE，确认适配层存在后才发送 owner token；总 deadline1s，无重试；close 只终止自己那次传输 PID。
- `prepare_patch.py`：仅生成可审阅候选、备份和 hash 清单，**没有 apply/restart 入口**。

## Worker 契约

```python
from tools.companion_events.connector import CompanionEvents
source = CompanionEvents(root, config)  # config 为原 Config 或 dict
source.poll()                          # 下列七字段
source.ack(batch_id)                    # {"acknowledged": bool}
source.close()
```

公共默认 profile 节：`companion_events: {enabled: false}` 不接入。本机安装验证后的私有 profile 已设 `enabled:true`，`owner_file` 指向 HOME 的私有 ext4 文件。`owner.json` 需同 UID、0600、父目录0700；内容仅 protocol1、64位hex token、已有 `pipe_client.exe` 路径、原实例的 runtime-env 文件路径。token 不入源码、日志或回执。子进程环境按白名单构造，不继承 API Key。

poll 固定字段：

```text
{connection, source_instance, room_key, heartbeat_at, degraded, batch_id, events}
```

- connection：`disconnected|attached|waiting_live|live`。只有5秒内正常公开成功响应的新心跳、原 app snapshot status2、roomId匹配且无degraded才是 live；仅加载main适配无心跳为attached，曾有但过期则disconnected，管道可用不表示正在直播。
- source_instance：本次适配实例随机标识，只用于诊断，不作为持久去重命名空间。
- room_key：原平台 roomId 的带域 SHA256，未确认时可 null；不进入 HUD。
- heartbeat_at：Unix **整数**秒。
- batch_id：无事件空串；有事件时稳定重发至 ACK，最多96 ASCII字符。
- events：最多32条，字段为 `event_id, kind, username, text, quantity, received_at, viewer_key?, combo_key?`。kind 只有 comment/gift/entrance；received_at 是首次收到时 Unix整数秒，用于跨零点正确计日。
- viewer_key：平台稳定 userId 带域 SHA256；缺 ID 不用昵称代替，Rust 应隔离到单事件会话。
- event_id：有效 `msgIdStrV2` 保留完整含义；缺少 V2 时，按官方方式将原 ID 与 method 拼成 `原ID_method`。随后对 `[method,完整标识]` 做带域 SHA256，避免不同消息类型共用原 ID，也避免处理前后重复入账；不猜测或剥离 V2 后缀。
- gift 的 event_id 再使用上述规范 ID 与累计量的带域 SHA256，保证同一个原 ID 的进度更新能被分开接收，重复结束回执仍幂等。gift quantity：保留 `groupCount * comboCount` **累计值**；combo_key 为 room/gift/group/user 的带域 SHA256。Rust 必须在原 events DB 的同一事务持久去重及高水位，算新增量；不依赖 renderer 内存去重跨重启。普通非组合礼物为单次数量。

队列在应用崩溃前尚未落库的事件仍可能丢失；不宣称平台提供可补拉的完整历史。source断开或degraded必须保持可见状态，不能填假计数。

## 基线补丁与候选更新

```bash
.venv/bin/python tools/companion_events/prepare_patch.py \
  --app-root /实际安装版本/resources/app/app.content
```

该命令面向尚未安装的匹配基线；本机已安装版本的模块更新沿本轮单独审阅的备份/hash计划执行，保留原始备份。默认输出 `~/.local/share/deepseek-ai-tuber/companion-events/review-<UTC>/plan.json`，备份/候选仅 HOME 私有文件系统；不放在 Data 的777磁盘。脚本必须匹配上述两份文件 SHA，逐个精确锚点只能出现一次。计划列原/新 hash、完整备份、每条插入锚点及新增模块；不输出 token。应用前由主任务复核 diff、所有 hash 与 app 当前状态；恢复时只还原匹配的备份，不触及任何 userdata/登录/存档文件。

## 本地验证（零平台/模型/TTS请求）

```bash
node --test tools/companion_events/tests/events.test.cjs
.venv/bin/python -m pytest tools/companion_events/tests
```

这些测试覆盖字段与身份隔离、礼物累计/结束重复、两种正常公开 looper 来源、共享私密频道拒绝、跨房间与停止后的晚回调、长文/短文分包、来源/owner限制、peek/ACK、队列溢出、旧 app 无 token probe、禁用时无进程、超时与关闭；不能替代安装后正常公开房间的真消息验收。
