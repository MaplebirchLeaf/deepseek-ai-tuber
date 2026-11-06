# 本轮实现与参考来源

2026-11-04调查；本项目仍复用原播放、Live2D和游戏链，没有安装另一套主播框架。

| 来源 | 实际参考范围 | 引入状态 |
| --- | --- | --- |
| [Open-LLM-VTuber transforms源码](https://github.com/Open-LLM-VTuber/Open-LLM-VTuber/blob/main/src/open_llm_vtuber/agent/transformers.py)、[表情配置](https://github.com/Open-LLM-VTuber/open-llm-vtuber.github.io/blob/main/i18n/en/docusaurus-plugin-content-docs/current/user-guide/live2d.md) | 读取`actions_extractor`，把表情动作与可朗读文本分开的思路 | 仅研究，未复制代码、提示词、SDK或模型；不能将其各部分许可统一视为MIT |
| [AIRI版本说明](https://github.com/moeru-ai/airi/releases) | 每角色独立动作设置、待机/说话状态、思考可见反馈 | 仅参考公开发布说明；源码树API本轮限流，未核验其内部实现，不声称已移植其情绪引擎 |
| [FeelUOwn网易云适配器](https://github.com/feeluown/feeluown-netease/blob/master/fuo_netease/api.py) | 会员每日推荐的正常账号请求格式 | 协议参考，未引入其包或复制源码；现有本机OpenSSL封装，未安装新依赖 |
| [网易云热歌榜](https://music.163.com/discover/toplist?id=3778678) | 2026-11-05从网易云固定官方元数据端点核验榜单3778678、创建者网易云音乐及歌曲列表 | 仅元数据，不向第三方发送登录态；歌曲播放沿用原账号权限检查，独立有界缓存，未新增播放器或依赖 |
| [DeepSeek Chat Completions](https://api-docs.deepseek.com/api/create-chat-completion/) | `usage.prompt_tokens/completion_tokens`；总量为两者之和，reasoning是输出明细 | Rust只保存数字，不保存原始推理；第三方兼容地址未返回usage时记未知，不推算账单 |
| 本人原厂直播伴侣13.2.4.542841385 | 当前公开DOM和本机`giftStore.giftList` | 程序包未改；读取受限于本人进程/窗口/前缀。确切同名小心心条目463、15012均为1钻；私有目录不随Git发布 |
| [REA](https://github.com/morluto/rea) CLI 6.8.0 | 本机选定`main.js`的有界静态分析与Evidence导出 | 包声明MIT；仅开发调查工具，使用npm私有缓存，没有安装原生反编译引擎或注册MCP，也未添加为主播运行依赖。分析范围与未知项见[原生Linux可行性](LINUX_NATIVE_FEASIBILITY.md) |

以上在线链接为当日阅读版本，未固定提交号的页面不作为可重现的第三方代码依赖。原仓库来源、GPL及素材/声音独立许可继续见[素材与依赖记录](ASSET_LICENSES.md)和`docs/upstream/`；没有因参考项目而增加素材授权范围。

2026-11-05新增`rust/game-state-reader`：本项目自编GPL-3.0-only代码，字段布局来自本机相同SHA发行物的只读反汇编和实时进程校验，不复制/发布游戏二进制或内存转储。复用本机Cargo缓存的`serde_json=1.0.151`、`memchr=2.8.3`，精确依赖锁定于独立Cargo.lock，无运行时下载；本地Cargo元数据核对`serde_json`为MIT OR Apache-2.0、`memchr`为Unlicense OR MIT。限定支持的发行物SHA、字段语义与验证见[实时状态](GAME_STATE_ACCESS.md)和读取器README。

## 2026-11-05低延迟方案核查

下列版本均读取了实际源码和对应仓库LICENSE；仅参考处理方式，没有安装这些框架或复制其源码、角色、提示词和素材。

| 固定版本与程序许可证 | 实际源码依据 | 对本项目的用途与边界 |
| --- | --- | --- |
| Open-LLM-VTuber `992309c0aa19845960228f880013d4685fde93b5`；[MIT](https://github.com/Open-LLM-VTuber/Open-LLM-VTuber/blob/992309c0aa19845960228f880013d4685fde93b5/LICENSE) | [sentence_divider.py第492–520行](https://github.com/Open-LLM-VTuber/Open-LLM-VTuber/blob/992309c0aa19845960228f880013d4685fde93b5/src/open_llm_vtuber/utils/sentence_divider.py#L492-L520)、[transformers.py](https://github.com/Open-LLM-VTuber/Open-LLM-VTuber/blob/992309c0aa19845960228f880013d4685fde93b5/src/open_llm_vtuber/agent/transformers.py#L13-L50) | 首段可在逗号处分段，后续按句子和动作标签处理。这里只借鉴低首音等待思路，不将其程序MIT推及所有素材。 |
| LiveTalking `c7269433a2b6ecebcd9342445d2ecc882c98b0da`；[Apache-2.0](https://github.com/lipku/LiveTalking/blob/c7269433a2b6ecebcd9342445d2ecc882c98b0da/LICENSE) | [llm.py第53–87行](https://github.com/lipku/LiveTalking/blob/c7269433a2b6ecebcd9342445d2ecc882c98b0da/llm.py#L53-L87) | 实际启用模型流式输出，标点且累计超过10字符时送原TTS队列，分别计首token和末token时间。本项目没有照搬未审核token直接播出的路径。 |
| Pipecat `de8998789d5690073ddd1dafcec7268839af8153`；[BSD-2-Clause](https://github.com/pipecat-ai/pipecat/blob/de8998789d5690073ddd1dafcec7268839af8153/LICENSE) | [simple_text_aggregator.py](https://github.com/pipecat-ai/pipecat/blob/de8998789d5690073ddd1dafcec7268839af8153/src/pipecat/utils/text/simple_text_aggregator.py#L68-L95)、[frame_processor.py第1161–1204行](https://github.com/pipecat-ai/pipecat/blob/de8998789d5690073ddd1dafcec7268839af8153/src/pipecat/processors/frame_processor.py#L1161-L1204) | 区分句子/token聚合，区分中断可取消处理与保留不可中断队列。参考取消边界和保留后续观众消息的处理方式，不引入其依赖树。 |

本轮实际落地的是较短的事件等待、模型客户端连接复用和原语音链上的有界PCM流播放。**模型仍整段返回并经Rust内容审核后才启动TTS**；没有将思维内容、工具参数或未审核token交给播放器。两供应商共用PCM队列及原角色/取消校验；每次流式合成不另存完整语音缓存，本地环回录音仍保留供试听和验收。

小鲸鱼保留原Edge音色。已安装`edge-tts=7.3.1`的单次流请求适配使用SDK私有方法和状态布局，版本或布局不匹配即拒绝，403直接失败，不退回带403自动重试的接口，也不偷偷改音色。升级SDK必须重新核对该私有边界并回归正常播放、取消和错误路径；这项程序适配不增加服务或音色授权。

实测数字、资源采样和未完成项见[本地低延迟验收](BROADCAST_PILOT.md#后续本地低延迟对照)，原始证据保留在本机`~/.local/state/deepseek-ai-tuber/latency-optimization-20261105/`，不上传凭据或账号数据。

## 同日直播纹理内存优化

依据现有Cubism TextureManager、模型清单与PNG头实测尺寸，继续使用原WebGL纹理接口；
参考[MDN texImage2D](https://developer.mozilla.org/en-US/docs/Web/API/WebGLRenderingContext/texImage2D)
中Canvas/Image像素上传及RGBA字节格式，以及[Live2D官方WebGL渲染器](https://github.com/Live2D/CubismWebFramework/blob/develop/src/rendering/cubismrenderer_webgl.ts)
的纹理绑定方式。只在直播视图等比缩小完整图集并释放本应用的解码引用，不复制新的SDK、
不修改/发布模型文件，不将理论纹理字节当作实际系统节省量。OBS原场景的PSS与画面验收
见[BROADCAST_PILOT](BROADCAST_PILOT.md#11月5日晚渲染内存与互动调度本地验收)。

## 2026-11-06 SimpleDOM 兼容依赖

为读取原厂公开昵称锚点的 `data-uid`，保留 [Chromium 136.0.7103.59 的 ISimpleDOMNode.idl](https://raw.githubusercontent.com/chromium/chromium/136.0.7103.59/third_party/isimpledom/ISimpleDOMNode.idl) 原始接口声明及完整版权/可选许可，SHA-256 为 `51db32e5706e9780c0a29458ec689c615c87dd590ba74ab275f9cb5fb8cc5acc`。源文件和来源记录位于 `tools/companion_events/vendor/isimpledom/`；依照文件内的 GPL-2.0-or-later 选项与本项目 GPL-3.0 使用。它是标准只读 DOM COM 接口声明，不含官方伴侣代码、角色、声音、账号或平台协议实现。

构建复用已安装 Wine 11 的 `widl` / `winegcc` 与其现有 RPC 库，生成物仅放在本机私有目录；不新增下载、系统包或第三方主播框架。原创 `simpledom_registry.c` 只管理编译时绑定的专用 Wine 前缀内两个固定 GUID 的 COM 兼容映射，不注册到 Linux 系统，不修改官方程序；保留所有权、内容/类型检查和卸载回滚。接口来源、为何需要前缀内 HKLM 映射，以及实测边界见[观众身份来源](COMPANION_VIEWER_IDENTITY.md)。
