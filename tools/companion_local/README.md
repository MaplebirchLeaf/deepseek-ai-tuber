# 伴侣本地声画验收

源码沿用仓库的 [GPL-3.0](../../LICENSE)。本机 MainIPC 客户端最初针对官方伴侣 **13.2.3.536865543** 核实；2026-11-04 已在原厂 **13.2.4.542841385** 完成固定环回源的1080p有声录制。这里只证明媒体调用，不含评论、礼物或进场接入；内部接口可能随版本变化。客户端不提供公开开播方法，不调用 LLM/TTS，不修改伴侣文件或登录数据。OBS 的专用本地方法只能向固定环回 SRT 目标发送，普通推流请求仍被拒绝。

仅收录 Python 与 Winelib C 源码。接口客户端只依赖 Python 标准库；OBS 桥接复用仓库已有的 `tools.obs_local` 和声卡管理，不增加依赖。编译产物、运行环境和账号数据均留在仓库外；历史伴侣短片在忽略的 `.local/companion-repair/`，OBS录制在 `~/.local/share/deepseek-ai-tuber/recordings/`，实际伴侣输出目录以本次SDK读回为准。必须使用与当前伴侣一致的 Wine 前缀和运行时；未运行伴侣时客户端拒绝启动传输层。

客户端与事件连接器的显示环境取自当前唯一、同用户、同prefix的伴侣主进程，不复用环境快照中可能过期的 `DISPLAY`；只传递必要的显示与Wine变量，不向辅助进程继承API密钥、代理或预加载配置。这解决已复现的环境不一致，不能据此断言所有Wine启动失败均已消除。

## 日常接入画面

本机素材「主播画面与声音」已保存在伴侣原场景中，不要反复添加。先打开原项目、OBS和「直播伴侣（Linux兼容模式）」；OBS选择「伴侣本地采集」配置。在仓库根目录运行：

```bash
.venv/bin/python tools/companion_local/bridge.py start
.venv/bin/python tools/companion_local/bridge.py status
.venv/bin/python tools/companion_local/bridge.py stop
```

分别启动、查看、停止本机声画传输；不会点击伴侣的开播按钮，也不开始伴侣文件录制。`local_picture_output=true` 表示受限的 OBS 编码输出已启动且本机中继仍就绪；`public_stream_active=false` 只在固定本地目标核实后返回。它不是像素或音量检测结果，接收效果仍以伴侣成品录制为准。

冷启动时先让 OBS 开始发送，再用 `updateSource` 对已有 UUID 素材重载同一固定环回预设；该原生更新会请求重新播放，不必重复添加素材。

伴侣恢复场景时会为 `onlineMedia` 重新生成素材 UUID；不要沿用上一次的 ID。先从本人运行实例的 `WBStore/sourceStore.json` 只读发现当前源：

```bash
.venv/bin/python tools/companion_local/source.py \
  --store /实际私有前缀/AppData/Roaming/webcast_mate/WBStore/sourceStore.json
```

成功时只打印一个 UUID。脚本要求绝对路径、当前用户所有的普通文件、路径各层均非符号链接、大小不超过 2 MiB；只匹配当前场景主画布上的唯一固定 OBS 环回源。缺失、歧义、读取期间文件变化或格式错误均拒绝，不启动 Wine、不读登录数据、不调用 SDK。该文件是本地快照，后续仍需用 `getSourceData` 确认此 UUID 对应同一固定环回源，再进行音频设置或录制；失败时不要猜测旧 ID。

当前路径是 **原 OBS 场景 → OBS 原生 x264/AAC 编码输出 → 本机 SRT 17533 → 已有 FFmpeg 复制码流 → 原 UDP 17532 → 伴侣原素材**。中继不解码、不重编码，不新增依赖。只绑定 `127.0.0.1`；输入显式限制探测时间与缓存，输出保留原 12Mbps 发送节奏上限和 64 包突发窗口，编码目标仍为 4500kbps。只按端口绑定检查中继进程就绪，不连接或冒充 SRT peer。

脚本要求当前配置名、`rtmp_custom` 类型、固定 SRT 地址完全匹配，Key/用户名/密码均为空且认证关闭，OBS 未录制，启动前实体输出已静音。OBS「开始直播」在这个专用配置中仅表示本地 SRT 输出；实际平台开播仍由官方伴侣负责。该配置的「开始录制」已恢复为标准 MKV，目录是 `~/.local/share/deepseek-ai-tuber/recordings`，不再驱动有崩溃风险的自定义原始帧输出。

桥接使用非阻塞跨进程所有权锁；中继先绑定，再启动 OBS，本地输出停止完成后才回收中继。OBS 没有原子的“检查目标并启动”接口，操作期间须由同一操作者独占这个配置。等待的是本次新 `STARTED/STOPPED` 事件及状态读回，超时或断线不报告成功、不自动重试。取消时等真实启动线程返回回执，只清理由本次创建且 PID/启动代际仍匹配的中继。

中继状态和日志放在私有的 `~/.local/state/deepseek-ai-tuber/companion-relay`（目录0700、文件0600）。启动失败保留固定错误码，不打印凭据或原日志；停止不会按名称批量终止 FFmpeg。当前机器已有的 FFmpeg 必须支持 SRT 输入/输出。

## 编译一次

在仓库根目录执行，使用本机已有的私有 Wine 11 开发工具，不安装额外依赖：

```bash
install -d -m 700 ~/.local/share/dafeiyu/companion-control
~/.local/share/dafeiyu/wine11-class61-patch/runtime/bin/winegcc \
  -m64 -O2 -Wall -Wextra \
  -o ~/.local/share/dafeiyu/companion-control/pipe_client.exe \
  tools/companion_local/pipe_client.c
```

`winegcc` 同时产生 `.exe` 启动器和相邻的 `.exe.so`，两者必须保留。路径不同时使用实际 Wine 的 `winegcc`；不要把回归测试前缀当成已登录的伴侣前缀。

## 校验与调用

离线校验不读取环境文件、不启动 Wine，也不发送请求：

```bash
printf '%s' '{"method":"getVideoFormats","args":[]}' | \
  python3 tools/companion_local/client.py --validate-only
```

真实本地调用显式指定私有传输层和当前实例的环境文件；环境中的 `WINEPREFIX`、`WINELOADER`、`WINESERVER` 必须匹配正在运行的伴侣：

```bash
printf '%s' '{"method":"getVideoFormats","args":[]}' | \
  python3 tools/companion_local/client.py \
    --transport ~/.local/share/dafeiyu/companion-control/pipe_client.exe \
    --runtime-env ~/.local/share/dafeiyu/wine11-wayland-trial/runtime-env.json \
    --timeout-ms 15000
```

未指定 `--transport` 时默认查找脚本旁的 `pipe_client.exe`。每次只发一个请求，无自动重试；输入最多 16 KiB，单帧响应最多 256 KiB，超时 0.5–30 秒。只接受固定管道 `\\.\pipe\mate-mediasdk-pipe` 的同 UUID 完整响应。操作白名单位于 Python，日常通过 `client.py` 调用。

## 保留的白名单

| 方法 | 范围 |
| --- | --- |
| `getVideoFormats` | SDK 实际就绪后返回格式列表；超时即停止验收 |
| `CANVAS_CALL` | 画布 0 的 `getSettings`、`getVideoEncoders(true)`、`getStreamId(DEFAULT/RECORD)`、`getStreamInfo(RECORD)` |
| `addSource` | 仅下方固定 OBS 环回 UDP 预设 |
| `updateSource` | 仅 `onlineMedia`、已有素材 UUID 和同一固定环回 payload；无其他 URL 或额外字段 |
| `getSourceData`、`setCurrentActiveSource` | UUID 对应素材；只允许主画布 0，查询结果过滤敏感字段 |
| `getAudioData` | 一个素材 UUID；仅返回音量、左右平衡、监听模式、同步偏移和单声道标志 |
| `updateSourceAudio` | 仅 `[UUID,{"monitorType":1},true]` 或 `[UUID,{"syncOffset":0..900},true]`；独立补丁，不能混合或改设备、音量 |
| `updateSettings` | 仅 1080p 横/竖画布、30 fps、MKV、已存在的本地 C:/Z: 录制目录 |
| `startRecord`、`stopRecord` | 本地文件录制；编码器须用实际枚举结果，`params:{}`、`vpaasConfig:"{}"` |

固定添加素材请求如下。先启动已验证的 OBS 环回输出；首次添加由 SDK 生成 ID、变换和音轨，不重复添加已有素材：

```json
{"method":"addSource","args":[{"name":"在线视频","type":"onlineMedia","viewIndex":0,"secondSource":false,"liveScene":"","payload":{"url":"udp://127.0.0.1:17532?localaddr=127.0.0.1&fifo_size=65536&overrun_nonfatal=1","hardwareDecode":false,"bufferSize":2,"timeout":10,"activeRestartPlay":false,"playEndNoDisplay":false,"linearAlpha":false,"ffmpegOptions":"","colorRange":3}}]}
```

录制前查询 DEFAULT/RECORD，确认没有现存输出；由调用方限定录制时间并在 `finally` 中停止录制。响应成功不代替成品验收：停止后用 `ffprobe` 检查实际文件的时长、分辨率与音轨，再核画面与音量。保持物理输出静音，伴侣预览使用独立空设备，避免返听回 OBS 总线。

## 来源锚点

官方安装包 `resources/app/app.content/main.js` 的字符偏移（非行号）：`801294/803419` 为管道服务与名字，`903808/904465` 为 SDK 就绪门禁及异步调用，`856891/2146743` 为素材创建，`853056` 为素材查询，`853406/2108035` 为差量设置，`846523/847011/741833` 为本地录制及文件输出。默认在线视频参数见包内 `resource/js/15755.a8bb3a5c.js`。本机 MainIPC JSON 管道与 SDK 底层原生 IPC 属于不同层。

固定源重载见 `main.js` 字符偏移 `879598/2228415`：`updateSource('onlineMedia', id, payload)` 转到 `setOnlineMediaProps`，含 URL 的更新调用 `fav.UpdateSetting` 并设 `replay:true`。客户端不开放底层任意 SDK 调用。


## 素材有画面但录制无声

官方 UI 明确区分“监听”与“输出”：监听控制本地播放，输出控制直播流。SDK 的 `monitorType` 是位标志：

| 值 | 官方选项 |
| --- | --- |
| 0 | 禁止监听和输出 |
| 1 | 仅输出（不监听） |
| 2 | 仅监听（输出静音） |
| 3 | 监听且输出 |

本地验收曾发现环回素材设为 2，素材录制音轨为零；桌面采集能听到 Fish，但它是另一条采集路径，不能据此认定素材音轨正常。先用 `getSourceData` 核实 UUID 对应已有固定环回素材，再以 `getAudioData` 查询实际原生属性；需要修正时仅发送下列补丁，然后重新查询并做有时限的本地录制：

```json
{"method":"updateSourceAudio","args":["SOURCE_UUID",{"monitorType":1},true]}
```

`SOURCE_UUID` 是占位符，须替换为本次发现并核实的 UUID，否则客户端会拒绝。这只修改素材的监听/输出路由；不设置音频设备、音量或同步延迟。保持桌面与麦克风采集静音、实体输出静音，避免重复声音和外放。`true` 是 SDK 的“素材”分支，不是开启直播。客户端不会自动执行此操作。静态源码证明模式含义；是否已消除当前无声/声画错位，仍以补丁后的成品录制为准，不能用请求成功替代验收。

以上证据来自已安装本机 artifact 的 `main.js`（SHA-256 `726ddddbfc9e5572abeea74b4968120f473767c34b4d5c4364fefdcd8bd27ede`，含既有本机探针，不冒充原厂包哈希）：字符偏移约 `1155134` 定义监听位，`882478` 的 `updateSourceAudio` 调用 `2225569` 的 `setAudioData`，后者将补丁送入 `audioinput.SetAllProperty` 并保存素材 audio.setting。`resource/js/57538.5470f530.js` 字符偏移约 `16771–17332`、`29916–30477` 展示上述中文选项。`main.js` 约 `740092` 的录制音轨选择默认第 1 轨，不会自动把“仅监听”改为“输出”。这些偏移均为 UTF-8 解码后的字符位置，不是字节偏移。


## 本地声画同步校准

先确认素材 UUID 对应上述固定 OBS 环回源，并用不规则闪光/音脉冲录制测量差值。官方音频输入框的单位为 `ms`，提示明确写着“正数让声音变慢，负数让声音变快”。若视频稳定落后音频，可给该素材添加正的音频延时；客户端仅接受 **0–900 毫秒整数**，`0` 用于撤销偏移，不接受负数、浮点数、布尔值、设备字段或组合补丁。例如本轮原生编码链路测得需延后约 310 毫秒：

```json
{"method":"updateSourceAudio","args":["SOURCE_UUID",{"syncOffset":310},true]}
```

每次修改后读取 `getAudioData`，再录制并重新测量。请求成功与读回一致只证明设置送达；成品中差值减小才证明校准有效。不会更改聊天语音生成、OBS 全局同步、桌面或麦克风设置，也不会自动定时重写。

来源：同版本 `57538.5470f530.js`（SHA-256 `abfe72a575c1b46a4b3895f92891c169f7f67892fd4effcdd66e6bb66c599d9d`）字符偏移 `29500` 为正负方向说明，`29735` 的新增音轨输入限制 `-900..900`。其混音表 `16649` 实际限制 `-3000..9999`，但 placeholder 仍显示旧范围，故不能将提示文字当作所有 UI 的一致边界。客户端采用更窄的非负范围；`main.js@2225563` 将 `syncOffset` 取整后原样送入原生 `audioinput.SetAllProperty`，不反转符号或换算单位。

## 本机声画回归

2026-11-03 的本地验收使用原 OBS → 环回 UDP → 伴侣录制链路，关闭伴侣额外麦克风与桌面采集，保持实体输出静音。把现有视频源改为 `monitorType=1` 后，其音轨正常进入录制；原来的 `2` 会使该源输出静音，桌面采集则形成另一条时序不同的声音路径。

旧自定义输出阶段的 390/350ms 测量保留在历史收据中。当前原生编码链路已重新校准并保存 **310ms**；本轮六组不规则标记的最大绝对偏差为 **10ms**，成品为 1920×1080、30fps。**这是本机本轮实测值，不是通用推荐值或长期同步保证**；更换设备、编码器、帧率、输入缓冲或采集路径后应重新测量。已有缓存语音也已录到伴侣成品，字幕与新鲜口型同时存在，没有为该检查新增模型或合成请求。

本机验收文件在仓库忽略目录 `.local/companion-repair/`：`native-sync-proof.json` 为当前原生编码链路的标记测量，`native-encoded-stress.json` 保留20轮实际输出快速启停；`cold-persistence.json` 是正常重启前后1080p与音轨读回。旧 `sync-proof.json`、`cold-sync-proof.json` 和语音样片保留历史结果。这些私有录制与角色素材不随源码发布；本地通过不等同于公开平台已经开播或完成长时间推流验收。

旧自定义 FFmpeg 原始帧输出在快速启停中反复以139退出。私有 core 显示主线程处于 `avcodec_free_context`，视频线程仍处于 `avcodec_send_frame/X264_frame`；官方停止路径也先启动异步回调断开，再释放编码数据，因此改用已有的原生编码包输出。原始输出源码未被打补丁；专用配置已停用该路径，20轮实际启停中OBS保持同一进程。正常路径仍使用 X11。[OBS 33.0.1 输出停止源码](https://github.com/obsproject/obs-studio/blob/33.0.1/plugins/obs-ffmpeg/obs-ffmpeg-output.c#L1023)、[异步断开源码](https://github.com/obsproject/obs-studio/blob/33.0.1/libobs/obs-output.c#L2678)。

伴侣冷启动的另一项已确认故障是 Wine 缺失可选 GPU 优先级接口，造成原生 SDK 崩溃重建；已有[显式兼容处理](../compat/companion/README.md)及本机冷启检查。它与 OBS 的那一次退出是不同进程的证据，不把两者归为同一原因。

## 1080p 冷启动手调记录

官方自动推荐在启动校验时可能重设分辨率。`updateSettings` 现在允许附带官方的 `smartRecommendTuningPatchJson` 手调记录，但同一个补丁必须同时包含合法的横屏或竖屏 1080p `resolution` 和整数 `fps:30`；该字符串解码后只能含与外层完全相同的这两项。重复键、额外字段、类型错误和不匹配值均拒绝，不开放 `level` 或其他推荐策略设置。例如：

```json
{"method":"updateSettings","args":[{"resolution":[1920,1080],"fps":30,"smartRecommendTuningPatchJson":"{\"resolution\":[1920,1080],\"fps\":30}"}]}
```

来源是本机 **13.2.3.536865543** 已安装 artifact：`home.92b2f7d9.js` 的 module7195 在字符偏移 `64699` 定义该键和 `hasOwnProperty` 检查；`73124.bdf09aed.js` 的 module90010 在 `117596–117829` 将 `preserve_smart_recommend` 的手调补丁按 `JSON.stringify(patch)` 保存，启动校验在 `1190204–1190403` 对已有手调记录的 `fps`、`resolution` 跳过自动覆盖。两个文件 SHA-256 分别为 `4814d74a42c1a5c973265dec56a223110b2345810718afd61f375968c9f3bd0d` 和 `7652274089ea7102cd2a0d8458e5506ce4d0da949e93b30f724d80cc002c0661`；它们是本机 artifact 哈希，不冒充原厂包哈希。2026-11-03 已正常停止并重新启动伴侣，SDK 与两层保存配置均保留 1080p/30fps，随后成品录制也确认 1920×1080；离线测试本身不能代替这些检查。
