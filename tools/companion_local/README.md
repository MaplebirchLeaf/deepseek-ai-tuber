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
