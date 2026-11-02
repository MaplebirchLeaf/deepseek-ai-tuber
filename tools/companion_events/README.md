# 官方伴侣公开事件适配（本机已安装，真实事件待验）

沿用本项目 GPL-3.0。这里只包含原创适配代码，不分发官方程序或账号数据。目标是已登录官方伴侣 **13.2.3.536865543** 正常收到的公开聊天、礼物与进场消息。没有平台抓取、Cookie、私聊、调试端口、登录绕过或开播方法；没有新服务、监听端口和依赖。

**本机已安装受审适配并正常冷启，owner 认证成功，生产轮询稳定为 `source_state=attached`；公开连接仍为 `connection=disconnected`，真实平台聊天、礼物和进场尚未验收。** 共享 IMHub 也接收 secretChatChannel，因此适配没有总线订阅，公开事件只取正常公开 looper 内的成功响应点。新安装的默认配置仍关闭，本机私有 profile 已单独启用。

2026-11-03 本机集成收据 `.local/pre-live/events-integration/receipt.json` 记录了三次稳定 `attached`、Rust 核心暂停、0模型请求和0待处理；39份日志/journal 的 owner token 命中计数为0，未输出凭据或原日志。收据不随源码上传。`attached`只确认本地适配加载和认证，不能代替公开消息接收或真实计数通过。

本轮消息 ID 命名空间修复已通过独立复审并更新本机模块，保留原件与更新后 hash，再按原启动器冷启。23项 Node 合成回归覆盖同原始ID跨消息类型、官方补V2前后、重试及礼物累计幂等；10项 Python 回归通过。应用和源码中的 `projection.cjs` SHA256 同为 `a907211220a57e41bfa8acd0d917b5774eaad144d4f00d57687cb0229058e9dd`；不能据此推定尚未收到的真实事件已经验收。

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
.venv/bin/python -m unittest discover -s tools/companion_events/tests -p 'test_*.py'
```

这些测试覆盖字段与身份隔离、礼物累计/结束重复、两种正常公开 looper 来源、共享私密频道拒绝、跨房间与停止后的晚回调、长文/短文分包、来源/owner限制、peek/ACK、队列溢出、旧 app 无 token probe、禁用时无进程、超时与关闭；不能替代安装后正常公开房间的真消息验收。
