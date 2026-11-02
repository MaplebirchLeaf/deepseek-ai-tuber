# 上游代码与第三方许可

记录日期：2026-11-02。`deepseek-ai-tuber` 是现有 Linux 适配代码的本机整理，不是从零重写；已保存至 GitHub 私有仓库。本文件记录来源和分发边界，不替上游作者、素材作者或服务商授予权利。模型、音色、音乐及游戏见 [ASSET_LICENSES.md](ASSET_LICENSES.md)。

## 代码来源基线

| 层级 | 来源与固定点 | 本仓库对应内容 |
| --- | --- | --- |
| 直接参考上游 | [zbsdsb/dafeiyu-ai-vtuber](https://github.com/zbsdsb/dafeiyu-ai-vtuber)，分支 `dafeiyu`；本机参考 ref 为 `fa93c083cae4b08af0f7e11bd9cad9c36e182414` | 原 `main.py`、`webui.py`、`utils/`、`webui_app/`、`Live2D/` 等；不是宣称该提交是线上最新版本 |
| 本次迁移前的本机开发基线 | `../dafeiyu-ai-vtuber` 的已提交 HEAD `2a1816fe1c54f2acf047b50f48a4ca9dabf3dc4c`；本机来源仓库 remote 为 [MaplebirchLeaf/dafeiyu-ai-vtuber](https://github.com/MaplebirchLeaf/dafeiyu-ai-vtuber) | Linux 播放/口型、管理后台、游戏输入与 OBS 接入等现有实现；迁移时尚未提交的有效变更由新仓库首个提交另行记录 |
| 更早上游 | [Ikaros-521/AI-Vtuber（Luna AI）](https://github.com/Ikaros-521/AI-Vtuber)；直接上游说明来自其 `v2` 分支 | 保留原作者与来源；本次没有独立核对其历史基线 SHA，不虚构固定版本 |

整理后的 `src/utils/`、`src/webui_app/` 等沿用对应原模块；入口和目录重排不改变上游版权。各文件中的作者、许可头和第三方声明必须保留；后续修改按 Git 提交记录，不把继承代码宣称为全新原创。

## GPL 与作者额外商业说明

| 依据 | 实际内容 | 本项目处理 |
| --- | --- | --- |
| 原 [GPL-3.0 LICENSE](../LICENSE) | 保留完整 GNU GPL Version 3，2007-06-29 文本；SHA-256 `3972dc9744f6499f0f9b2dbf76696f2ae7ad8af9b23dde66d6af86c9dfb36986` | 代码继续遵循 GPL 及各文件有效声明；GPL 本身允许商业活动，分发时保留版权/许可证并满足对应源码义务 |
| 直接上游 [README 来源与许可](https://github.com/zbsdsb/dafeiyu-ai-vtuber/blob/fa93c083cae4b08af0f7e11bd9cad9c36e182414/README.md#来源与许可) | 原文：“上游作者声明：个人使用免费，商用需联系作者授权。”另行写明代码 GPL-3.0 | 分列保留该额外声明，不把它混写成 GPL 禁止商用；本次未解决其具体适用范围或与代码许可的冲突，不据此承诺素材或整包商业许可 |
| 同一上游 README 中的 Mao 模型说明 | “非商业使用，禁止盗用与出售” | 仅对应其介绍的 Mao 素材，不能套到用户另提供的主公皮，也不能用代码 GPL 解除模型条件 |

GPL 的程序分发义务与直播输出是两件事：观众只接收渲染画面/音频，不自动收到程序副本；一旦公开发布代码、安装包或二进制，仍应按实际分发方式履行 GPL。第三方服务、模型和专有运行时不会因并排存放就变成 GPL。GPL 官方原文：[GNU GPL v3](https://www.gnu.org/licenses/gpl-3.0.html)。

## 已保留的第三方声明

| 内容 | 来源/版本证据 | 许可与保留位置 |
| --- | --- | --- |
| blivedm 内置副本 | [xfgryujk/blivedm](https://github.com/xfgryujk/blivedm)，本机 `vendor/blivedm/README.md` 记录 1.1.2 及 gitee 分叉 `ikaros-521/blivedm` rev `8c5f6a910d9f755ef01a6b099b7da2e2d4453fa6`；经直接上游继承 | MIT，© 2018 xfgryujk；保留 [LICENSE](../vendor/blivedm/LICENSE)及 README，不删除代码内声明 |
| SenseVoice 保留文件 | [FunAudioLLM/SenseVoice](https://github.com/FunAudioLLM/SenseVoice)，保留 `vendor/sensevoice/model.py` 与原 README；本次未单独确认更早导入提交 | MIT，© 2024 FunAudioLLM；保留 [LICENSE](../vendor/sensevoice/LICENSE)。代码许可不代替下载模型/训练语料许可 |
| edge-tts、tabulate、FFmpeg、OBS、Gamescope、obs-vkcapture 等 | 现有锁文件、运行库来源 JSON、系统/独立工具前缀中的原版权记录 | 不捆绑这些本机依赖二进制；具体版本、SHA 与许可位置保留在 [ASSET_LICENSES.md](ASSET_LICENSES.md)及 `requirements/` |
| OpenFilm 等可选工具 | 现有 `requirements/openfilm/package-lock.json` 及本机包内声明 | 独立许可适用；其软件许可不代替生成内容、配乐或声音权利 |

## 本机外部文件，不进入 Git

`.gitignore` 已排除 `Live2D/live2d-model/` 和 `Live2D/js/live2dcubismcore.js`。本机保留它们供既有链路运行，不等于新仓库取得再分发权：

- **主模型**：`Live2D/live2d-model/DeepSeekChan/`；用户提供 ZIP SHA-256 `3a786f7d75a93295e821ca7dba3fa53143b00dcfa2afac8bc060992dabe9328f`。原使用须知和 `SOURCE.json` 留在本机，禁止擅自把完整模型加入源码仓库/安装包。
- **小模型**：`Live2D/live2d-model/DSWhale/` 的旧来源固定到 A8Chann 的 `053f0837284c4997634842e77906c083b060f9d1`。保留 `LICENSE`、`SOURCE.json`、`source-notices/NOTICE.md`、`source-notices/model-packs/使用须知.txt` 与 `授权说明.md`；素材单独 CC BY-NC-SA，不是代码 GPL。2026-11-02 用户又提供已购买的 `DS鲸鱼娘.zip`（SHA-256 `937fe1eef62a22cd32417700e9b073373878d74b6f617ea518a97a5d29035b38`），安全提取到忽略的 `.local/incoming-purchased/ds-whale-937fe1eef62a/`，附原须知及逐文件比对，不覆盖旧来源、也不写入购买凭证。新包主体与旧鼠控模型相同，实际条款与范围单列于 [素材记录](ASSET_LICENSES.md#用户新提供的小鲸鱼包2026-11-02)。
- **Cubism Core**：本机文件 SHA-256 `25ae938cb4fe282ce189b357bcc97e603d1e1f7ec78bf04150d401c23cdc792f`，与直接上游 `fa93c083…` 的同名文件一致，文件头 © 2019 Live2D Inc.。按 [Core EULA](https://www.live2d.com/eula/live2d-proprietary-software-license-agreement_en.html)的专有 Redistributable Code 条件使用；未修改 Core，不以 GPL 再许可。SDK/Framework 束中的各自许可头仍须保留，不能因外置 Core 就宣称其余 bundle 已完成全部发布审查。
- **账号和运行数据**：API Key、Cookie、QQ 私聊、记忆库、用户音频、录屏、游戏截图及商店订单不作为公开源码内容。外部依赖的 `LICENSE`/NOTICE 与不含凭据的来源记录应保留。

目前在本机和 GitHub 私有仓库保存；日后公开或打包时检查实际文件清单，保留上述版权和来源声明，按 GPL 提供所分发程序的对应源码，并另行核对 Live2D 软件发布分类。不得把未随 Git 的模型或 Core 打进 Release 后仍宣称“仓库不分发”。


## Rust 核心宿主依赖

2026-11-02 用 `cargo metadata --offline --locked` 核对：本轮宿主新增
`httparse 1.10.1`（`MIT OR Apache-2.0`）；既有 `rusqlite 0.41.1` 为 `MIT`，
本轮仅启用其 `backup` 功能以生成一致性迁移备份。固定版本和 registry 来源保存在
[rust/broadcaster-core/Cargo.lock](../rust/broadcaster-core/Cargo.lock)，各包原始许可
保留在本机 Cargo registry 下载内容中，未删除/改写第三方声明。核心使用系统 SQLite，
没有新增随仓库分发的数据库、模型或外部服务二进制。
