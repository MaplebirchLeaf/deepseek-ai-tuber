> 历史归档：这是迁移前的阶段记录，其中的配置、路径和状态不代表当前结果。当前入口见[项目首页](../../README.md)，新目录实测见[迁移记录](../MIGRATION.md)。未迁入的证据留在旧仓库。

# Linux 本地运行：大肥鱼现有项目

2026-10-31 更新：当前使用用户提供的 DeepSeek-chan 公皮和原 Edge TTS；FFmpeg 已安装，30 分钟本地连续运行已完成，见 测试报告（原位置：`docs/Linux连续运行测试.md`；未随迁移复制）。Hiyori 已取消本地检出。
请优先按 Linux 新手操作手册（原位置：`docs/Linux新手操作手册.md`；未随迁移复制） 启动；模型版本及使用范围见 [素材记录](../ASSET_LICENSES.md)。下文保留首轮仅后台/播放验证的记录。

验证日期：2026-10-30，Debian 13.7 / Wayland / Python 3.13.5 / Edge。
基础：`zbsdsb/dafeiyu-ai-vtuber` 的 `dafeiyu` 分支，提交 `fa93c083cae4b08af0f7e11bd9cad9c36e182414`。
当前开发分支 `linux-adaptation`，本轮只做原项目适配，没有另建 WebUI、调度器或播放系统。

## 现在可以运行什么

已实际跑通：原 NiceGUI WebUI → 原“一键运行” → `main.py` / HTTP `/send` → `My_handle` 的“复读机”模式 → `Audio` 原合成与播放队列 → Pygame 播放 → 原完成回调 → 原聊天回显和字幕文件。
验证使用程序生成的短 WAV 测试音，不是语音合成，也不代表真实 LLM 已接入。

本地配置关闭抖音/其他平台监听、云 TTS、闲时任务、BGM/点歌、翻译、录音热键、直接拾音、Live2D 与外部协同程序。
原 `config.json` 未修改；本地配置与数据库在 Git 忽略的 `.local/`，生成时清除凭据，权限 0600。
只监听 `127.0.0.1:8081`（WebUI）、`127.0.0.1:8082`（核心）。不用于公网部署或正式开播。

原 WebUI 真实回显（原位置：`docs/linux-evidence/webui-chat.png`；未随迁移复制）

## 本机启动

安装环境已经位于项目 `.venv` 中，不修改系统 Python。

```bash
# 仅首次准备；若配置已存在会拒绝覆盖
python3 tools/prepare_linux_local.py

# 每次启动，必须指定这份离线配置
LUNA_CONFIG_PATH="$PWD/.local/config.json" .venv/bin/python webui.py
```

打开 <http://127.0.0.1:8081/>：右下角“操作”→“一键运行”，然后进入“聊天”发送消息。
大模型选择是原有“复读机”，TTS 选择是新增“本地测试音（非语音、无网络）”。
“直接复读”也沿用原输入路径。测试音振幅较低，每段 1–3 秒，可用系统音量控制。
“停止运行”需要原确认框确认，只停止受管核心，WebUI 保持运行。退出 WebUI 前先停止核心，再在终端 Ctrl+C。
不要直接使用上游默认配置启动；它默认选择抖音、Fish、音乐与闲时任务。

`.local/config.json` 可以在原 WebUI 中保存；重新生成工具不会覆盖已有配置。生成工具为第一次离线启动服务，不是配置迁移器。

## 干净环境的最小安装

新增 `requirements/linux-local.txt`：只保留原 WebUI/文本处理/Pygame 播放的直接依赖，使用 `core.txt` 约束共享版本。
未安装 PyAudio、keyboard、SpeechRecognition、百度 ASR、Edge TTS、pygtrans、直播平台 SDK、模型权重或 FFmpeg。
OpenAI SDK 是原初始化链路需要的库，安装 SDK 不会发起模型调用；离线配置不选择该 provider。
`audioop-lts` 补足 Python 3.13 删除的 audioop，供原 pydub 使用。pytest 仅用于运行已有单元测试。
包括 NiceGUI 的传递依赖和测试工具，本机锁定安装共 74 个包；不是“74 个新增业务功能”。

本机安装器为项目内官方 uv 0.13.6：

- 来源：<https://github.com/astral-sh/uv/releases/tag/0.13.6>
- 文件：`uv-x86_64-unknown-linux-gnu.tar.gz`
- SHA-256：`f29c3e94ffabd7e6f3ba521dba169a9b7ec12100bf3257087f0f24f6123f3645`
- 下载后已与同一发布的校验文件核对；`.tools/` 不提交。

已准备 uv 后：

```bash
.tools/uv-x86_64-unknown-linux-gnu/uv --cache-dir .tools/cache venv --python /usr/bin/python3 .venv
.tools/uv-x86_64-unknown-linux-gnu/uv --cache-dir .tools/cache pip sync --python .venv/bin/python --require-hashes --only-binary :all: --no-binary jieba,langid,profanity requirements/linux-local.lock.txt
```

jieba/langid/profanity 是上游已有旧包，缺少 wheel；本次先核对 PyPI 源码包哈希和 setup.py（profanity 的版本导入也已查看），只允许这三者构建，其余仅使用 wheel。
其源包 SHA-256 分别为：

- jieba 0.42.1：`055ca12f62674fafed09427f176506079bc135638a14e23e25be909131928db2`
- langid 1.1.6：`044bcae1912dab85c33d8e98f2811b8f4ff1213e5e9a9e9510137b84da2cb293`
- profanity 1.1：`384d7a9d59567ec64196705838f79fdc64da943e52b2b33fe6d66fb0a417a951`

哈希锁文件覆盖安装来源，依赖清单与许可元数据见 installed-packages.json（原位置：`docs/linux-evidence/installed-packages.json`；未随迁移复制）。元数据标签不等于完整分发许可审计，正式发布前仍需核对组件 LICENSE/NOTICE 与素材权利。

当前克隆是稀疏检出。原 WebUI 需要 `ui/` 及以下文本配置；如缺失，只补这些，不必重下仓库或模型：

```bash
git sparse-checkout add '/ui/' '/data/edge-tts-voice-list.txt' '/data/keyboard.txt' '/data/本地问答库.json'
```

选项表只是界面元数据，未启用相应语音服务。运行模型目录不存在时现在可以正常启动后台。

## 本轮改动与原因

- main/Common 的录音、全局按键、云 ASR 和翻译库改为按功能导入；文字模式不再无条件注册键盘钩子，也无需 root。
- main 沿用 `LUNA_CONFIG_PATH`，避免 WebUI 用离线配置而核心仍读默认配置。
- 核心 API 改为遵守 `api_ip`，不再硬编码所有网卡。
- WebUI 的 Linux 受管子进程建立独立会话；停止时核查进程组，只对隔离子进程组发信号。先 TERM 等待 2 秒，仍未退出再 KILL；不向 WebUI 自身进程组发送信号。原核心未实现完整协作式退出，本次实测用到了这条有界强制退出路径。
- 未安装模型时返回空目录列表；未安装录音组件时设备选择为空，复用现有的合法选项值处理，不阻断原后台。
- `test_tone` 接入 `MY_TTS` / `Audio` 原分发和试听路径，复用原 Pygame 通道。
- 原聊天运行状态改为绑定真实运行标志；头像改为本机相对路径/默认头像，避免离线聊天再请求 robohash 或写死端口。

保留根 LICENSE、原版权声明与原 WebUI 布局；没有改成另一套应用。

## 实测结果与边界

- 历史单元测试摘要（原位置：`docs/linux-evidence/README.md`；未随迁移复制）：**667 passed，2 skipped**。跳过的是原有 protobuf 平台测试和需要 FFmpeg 的转码测试；没有为本轮删除、放宽或新增跳过断言。原 UI 结构基线保持不变。
- 原冒烟检查摘要（原位置：`docs/linux-evidence/README.md`；未随迁移复制）：SMOKE OK，含原 WebUI 真实首页，约 2.3 秒就绪。
- Edge 中实际操作原“一键运行”“聊天发送”“停止运行”及确认框；停止核心后 WebUI 仍存活，再次启动成功。最终聊天页显示“服务运行中”，控制台 warn/error 为零。
- 原链路证据（原位置：`docs/linux-evidence/pipeline.json`；未随迁移复制）：真实 `/get_sys_info` 返回，测试 WAV、字幕和播放完成回调。最终测试音为单声道 16 kHz / 3 秒，完成后合成/播放队列均为 0。
- 本机 `ss` 确认两个服务均只监听回环。测试音是在真实桌面环境通过原 Pygame 通道运行，没有给服务设置 SDL dummy 驱动；没有独立录音或测量扬声器听感。

仍有上游的 pydub/FFmpeg 提示、UTC/Pydantic 弃用警告；未屏蔽警告，也未为 WAV 验证而额外安装 FFmpeg。
未验证的范围：真实 LLM/TTS、录音、真实弹幕、OBS、Linux Live2D 口型、最终大肥鱼模型及其商业授权、30 分钟连续运行。
这是早期本地链路记录。旧 Windows 采集工具已清理；当前 Linux PCM 口型和后续实测见 Linux 新手操作手册（原位置：`docs/Linux新手操作手册.md`；未随迁移复制） 与 直播前准备（原位置：`docs/直播前准备.md`；未随迁移复制）。
