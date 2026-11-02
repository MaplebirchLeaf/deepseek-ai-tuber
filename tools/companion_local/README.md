# 伴侣本地声画验收

源码沿用仓库的 [GPL-3.0](../../LICENSE)。这是针对官方伴侣 **13.2.3.536865543** 已核实的本机 MainIPC 客户端；内部接口可能随版本变化。没有开播或外部推流方法，不调用 LLM/TTS，不修改伴侣文件或登录数据。

仅收录 Python 与 Winelib C 源码。接口客户端只依赖 Python 标准库；OBS 桥接复用仓库已有的 `tools.obs_local` 和声卡管理，不增加依赖。编译产物、运行环境和账号数据均留在仓库外；录制文件位于忽略的 `.local/`。必须使用与当前伴侣一致的 Wine 前缀和运行时；未运行伴侣时客户端拒绝启动传输层。

## 日常接入画面

本机素材「主播画面与声音」已保存在伴侣原场景中，不要反复添加。先打开原项目、OBS和「直播伴侣（Linux兼容模式）」；OBS选择「伴侣本地采集」配置。在仓库根目录运行：

```bash
.venv/bin/python tools/companion_local/bridge.py start
.venv/bin/python tools/companion_local/bridge.py status
.venv/bin/python tools/companion_local/bridge.py stop
```

分别启动、查看、停止本机声画传输；不会点击伴侣的开播按钮，也不开始伴侣文件录制。状态中的 `local_picture_output=true` 表示OBS正在本机发送，`public_stream_active=false` 表示没有OBS公开推流。仍需用伴侣实际预览或录制验证接收结果。

冷启动时先让 OBS 开始发送，再用 `updateSource` 对已有 UUID 素材重载同一固定环回预设；该原生更新会请求重新播放，不必重复添加素材。

桥接借用OBS自定义FFmpeg录制输出，所以该配置下OBS「开始录制」按钮实际负责本机传输。输出是 `udp://127.0.0.1:17532?pkt_size=1316&bitrate=12000000&burst_bits=673792`，只发环回地址。12Mbps是发送节奏上限，编码目标仍为4500kbps；64包突发窗口用于避免关键帧冲击接收缓冲，同时给发送线程留出调度余量。曾用的一包突发窗口会使发送FIFO积压，不能恢复该参数。当前参数已通过超过120秒连续输出、0新增接收丢包及停止/重启对照。

脚本要求当前配置和输出地址完全匹配、OBS未开播，启动前实体输出已静音；不改变其他录制配置。不要在另一个任务同时修改同一OBS输出。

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
{"method":"updateSourceAudio","args":["5eca679b-ec78-462a-9186-17d2fa119c90",{"monitorType":1},true]}
```

这只修改素材的监听/输出路由；不设置音频设备、音量或同步延迟。保持桌面与麦克风采集静音、实体输出静音，避免重复声音和外放。`true` 是 SDK 的“素材”分支，不是开启直播。客户端不会自动执行此操作。静态源码证明模式含义；是否已消除当前无声/声画错位，仍以补丁后的成品录制为准，不能用请求成功替代验收。

以上证据来自已安装本机 artifact 的 `main.js`（SHA-256 `726ddddbfc9e5572abeea74b4968120f473767c34b4d5c4364fefdcd8bd27ede`，含既有本机探针，不冒充原厂包哈希）：字符偏移约 `1155134` 定义监听位，`882478` 的 `updateSourceAudio` 调用 `2225569` 的 `setAudioData`，后者将补丁送入 `audioinput.SetAllProperty` 并保存素材 audio.setting。`resource/js/57538.5470f530.js` 字符偏移约 `16771–17332`、`29916–30477` 展示上述中文选项。`main.js` 约 `740092` 的录制音轨选择默认第 1 轨，不会自动把“仅监听”改为“输出”。这些偏移均为 UTF-8 解码后的字符位置，不是字节偏移。


## 本地声画同步校准

先确认素材 UUID 对应上述固定 OBS 环回源，并用不规则闪光/音脉冲录制测量差值。官方音频输入框的单位为 `ms`，提示明确写着“正数让声音变慢，负数让声音变快”。若视频稳定落后音频，可给该素材添加正的音频延时；客户端仅接受 **0–900 毫秒整数**，`0` 用于撤销偏移，不接受负数、浮点数、布尔值、设备字段或组合补丁。例如已测得需要延后约 390 毫秒时：

```json
{"method":"updateSourceAudio","args":["5eca679b-ec78-462a-9186-17d2fa119c90",{"syncOffset":390},true]}
```

每次修改后读取 `getAudioData`，再录制并重新测量。请求成功与读回一致只证明设置送达；成品中差值减小才证明校准有效。不会更改聊天语音生成、OBS 全局同步、桌面或麦克风设置，也不会自动定时重写。

来源：同版本 `57538.5470f530.js`（SHA-256 `abfe72a575c1b46a4b3895f92891c169f7f67892fd4effcdd66e6bb66c599d9d`）字符偏移 `29500` 为正负方向说明，`29735` 的新增音轨输入限制 `-900..900`。其混音表 `16649` 实际限制 `-3000..9999`，但 placeholder 仍显示旧范围，故不能将提示文字当作所有 UI 的一致边界。客户端采用更窄的非负范围；`main.js@2225563` 将 `syncOffset` 取整后原样送入原生 `audioinput.SetAllProperty`，不反转符号或换算单位。
