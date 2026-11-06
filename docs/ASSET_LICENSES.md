# 素材、声音与运行库许可记录

更新：2026-11-04。本机及 GitHub 私有仓库保留代码、许可与开发历史；模型和 Cubism Core 是 Git 忽略的本机文件，不随源码分发，私有仓库不等于已上传这些素材。代码来源、GPL 与上游额外声明见 [UPSTREAM_LICENSES.md](UPSTREAM_LICENSES.md)。以下记录不修改当前运行配置，也不代表已完成正式开播准备。

## 当前使用范围

| 内容 | 已核实范围 | 仍需区分或补齐 |
| --- | --- | --- |
| 大鲸鱼主公皮（本地目录 `DeepSeekChan`） | 用户提供的包内须知允许个人直播、视频及平台礼物、会员等个人内容收益；须公开注明模型名、来源和两位作者 | 广告、代言、产品推广、企业宣传另问作者；完整角色基础权利链未独立在线核实；禁止擅自再分发模型 |
| 小鲸鱼（本地目录 `DSWhale`） | `CC BY-NC-SA 4.0` 允许满足条件的非商业公开展示、二创；用户又提供已购买的原始模型包，随包明示“商用直播√” | 新包与既有鼠控模型主体相同，仍保留基础角色 NC 条件，未附单独解除文件；不把用户已购买推定为三方权利范围已扩大，详见新包记录 |
| Fish「蓝色大肥鱼」 | 公开上传者已按服务条款授予其他用户在服务功能范围内使用的许可；平台默认允许个人非商业使用 | 原声来源及其权利未核实，不把“公开可调用”写成全链条已清权，也不据此推断侵权；商业使用另看账号及条款 |
| 《深空当铺：有可能是偷的》 | 发行商 tinyBuild 的官方政策允许含原创内容的游戏直播/视频及变现，附规定版权声明 | 不含游戏文件再分发、任意账号自动化或平台开播许可 |
| 网易云会员点歌 | 账号会员及本地播放功能不等于歌曲公开传播授权 | 尚未取得覆盖本场直播、歌曲及使用方式的授权证据；逐曲/平台授权另核，不以关闭打赏代替音乐授权 |
| 自制直播背景 | 有无参考图输入的生成记录、提示词与 SHA-256 | 不扩大模型、声音、游戏或第三方商标的权利 |

免费小鲸鱼的非商业公开试播，须有真实的非商业目的，保留三位作者署名、来源、许可链接和改动说明；角色改编部分按同协议共享。关闭打赏收益、广告、带货、付费会员等变现，可明确试播范围，但是否为非商业仍取决于目的和事实，不能仅看账号是个人或收入暂为零。SA 不自动把独立游戏内容或本项目全部代码变成 CC 许可。[CC 法律文本](https://creativecommons.org/licenses/by-nc-sa/4.0/legalcode.en)、[官方 NC 解释](https://creativecommons.org/faq/#does-my-use-violate-the-noncommercial-clause-of-the-licenses)

本次补查到上善无形 [2026-08-02 原始动态](https://www.bilibili.com/opus/1231977657712771073)，明确使用 CC BY-NC-SA 4.0。ZipZipPipe 的 [原始声明链接](https://t.bilibili.com/1231980045693616162)本轮返回 412，其 [本人视频简介](https://www.bilibili.com/video/BV18Cto67EVN/)公开检索结果重复非商业、同协议二创声明。模型作者氵六青随包须知明示“商用直播√”，但其绑定许可不能解除基础角色的 NC；包内授权说明也明确允许非商业直播展示。未找到三位作者在抖音可核验的礼物收益特别许可；他人的使用视频不作为授权证明。相关包内声明保留于下文路径。

用户已说明购买完成、提供 `DS鲸鱼娘.zip` 并授权直接使用；无需再次确认购买。该包已经安全提取供本机适配，交易截图和订单信息不写入 Git。直播范围依据实际包内条款分别记录，不把付款本身当作基础角色 NC 解除证明，也不因此阻断已许可的非商业本地/公开使用。

## Live2D：主播使用与软件分发分开

本机 Core 文件头将其标为 Live2D Inc. 的专有 Redistributable Code，适用 [Core EULA](https://www.live2d.com/eula/live2d-proprietary-software-license-agreement_en.html)，不是项目 GPL。当前新仓库 `.gitignore` 排除 `Live2D/js/live2dcubismcore.js` 和整个 `Live2D/live2d-model/`，只保留用户本机已有文件；许可来源、作者与本机哈希仍须保留。

[现行 VTuber 指引](https://www.live2d.com/en/sdk/license/vtuber-license/)对相关直播业务年收入超过 2,000 万日元的主播/机构另有 SDK Publication License 要求，不能套用旧页面数字。公开发布可更换模型的主播软件则另按 [SDK 发布许可](https://www.live2d.com/en/sdk/license/)核对 Expandable Application 等分类；主播收入门槛不能当成软件或 Core 可任意再分发的证明。当前仅本机迁移，不宣称已完成整包公开发布许可审查。

下文保留既有来源、依赖及历史本地验证记录；其中“本轮”指对应日期的测试，不是本机服务的实时状态。当前授权边界以本节及具体许可原文为准。

## Linux 游戏技能

隔离会话复用本机已有 npm `@trycua/cua-driver@0.28.0`，包内 `package.json` 声明 MIT，并核对 [对应标签的 LICENSE.md](https://github.com/trycua/cua/blob/cua-driver-rs-v0.28.0/LICENSE.md)（© 2025 Cua AI, Inc.）。该 npm 包未附 LICENSE 文件，本轮不复制其源码、原生二进制或依赖进仓库；未来捆绑分发须补齐该声明与传递组件许可。新写的隔离会话、输入桥和 Steam 包装器沿用 GPL-3.0-only，由 maplebirchleaf 维护；没有安装新的 Cua SDK、游戏 Mod 或 DSH Agent。私有 libei 菜单 proof 为 6/6；原 Agent 随后完成真实菜单闭环、语音口型和 OBS 场景验证，动态独立光标、经营和长稳仍待验，详见[历史游戏接入记录](archive/游戏技能.md)。

原生输入使用系统**已有** `libei1 1.3.901-1`，本轮未安装或捆绑该库；本地 `/usr/share/doc/libei1/copyright` 保留 Red Hat、Canonical 等作者与 Expat（MIT 风格）许可。客户端只连接经身份核验的本次 Gamescope 私有 EIS socket，不连接宿主 portal 或默认 `LIBEI_SOCKET`。测试截图与完整采样只留在用户私有状态目录；运行库许可不替代游戏素材或公播权利。

Gamescope 运行库来自 Debian trixie / trixie-backports 的已签名索引，共 **8 包、1,880,048 bytes**，只用 `dpkg-deb --extract` 解包到 `~/.local/lib/dafeiyu-toolchains/gamescope/`；没有管理员安装、执行 maintainer scripts、升级系统或新增常驻服务。[版本、来源 URL、SHA-256 及索引哈希清单](../requirements/linux-game-runtime.json)与该前缀 `SOURCE.json` 的 8 项记录一致。每包原版权文件保留在前缀 `usr/share/doc/<包名>/copyright`，依赖二进制和 deb 缓存不入仓库；现有系统 Xwayland 等组件仍分别适用其原许可。

| 包 | 固定版本 | 包内版权记录摘要（以完整原文为准） |
| --- | --- | --- |
| gamescope | `3.16.22+ds-1~bpo13+1` | 主体 BSD-2-Clause；另含 Expat、BSD-3-Clause、Apache-2.0、Zlib、HPND 等组件声明 |
| libliftoff0 | `0.5.0-1.1` | MIT |
| libluajit-5.1-2 | `2.1.0+openresty20250117-2` | MIT/X 与公有领域声明 |
| libluajit-5.1-common | `2.1.0+openresty20250117-2` | MIT/X 与公有领域声明 |
| libwlroots-0.18 | `0.18.2-3` | 主体 Expat；协议含 LGPL-2.1+、CC0-1.0，Debian 打包文件 GPL-2+ |
| libseat1 | `0.9.1-1` | Expat，部分组件 LGPL-2.1+ |
| libxcb-composite0 | `1.17.0-2+b1` | MIT/X11 风格许可，另保留作者名称用于推广的限制 |
| libxcb-errors0 | `1.0.1-4` | Expat |

直接视频捕获采用 [nowrep/obs-vkcapture](https://github.com/nowrep/obs-vkcapture) **v1.5.6**，固定提交 `a9ea91fe1994708067e95d4159852b11b4209a16`，源码文件头声明 **GPL-2.0-or-later**。用户级 Flatpak 插件 `com.obsproject.Studio.Plugin.OBSVkCapture//stable` 固定 commit `f1df504bb849a81d8bf2c3f7d79218a44a1581a180338068b7016490217a9778`，下载约 51.8 kB，安装使用 `--no-deps --no-related`；原生客户端以 `BUILD_PLUGIN=OFF` 构建到 `~/.local/lib/dafeiyu-toolchains/obs-vkcapture/`，没有另装 OBS 或整套 SDK。源码与构建缓存留在用户目录，前缀 `share/doc/obs-vkcapture/` 保留 LICENSE、README 和原始版权头。

为构建只解包 `cmake 3.31.6-2`、`cmake-data 3.31.6-2`、`libvulkan-dev 1.4.309.0-1` 及 ldd 确缺的 `librhash1 1.4.5-1`、`libjsoncpp26 1.9.6-3`，共 **16,007,608 bytes**；Debian InRelease 签名、Packages 索引、各包大小与 SHA-256 均已核验。各包完整版权保留在前缀 `build-tools/usr/share/doc/<包名>/copyright`，没有执行 maintainer scripts 或更改系统包。[脱敏捕获清单](../requirements/linux-game-capture.json)记录来源、版本、SHA、构建参数、产物及许可位置；不捆绑上游二进制或源码进仓库。

实测有效捕获层仅启用在原 Steam/Proton **游戏子环境**，SDK 与 Gamescope compositor 不挂钩，不改宿主授权或用屏幕共享。OBS `vkcapture-source` 直接接收游戏帧，`show_cursor=false` 排除主人桌面光标；不据此宣称已验证游戏独立鼠标可见性。捕获软件的许可不覆盖游戏图像、声音或角色的公开传播权利。

历史 Xephyr 验证保留其来源记录：系统包 `xserver-xephyr 2:21.1.16-1.3+deb13u4`，版权位于 `/usr/share/doc/xserver-xephyr/copyright`（MIT/X11 及各组件声明）。另解包 Debian `twm 1:1.0.10-1+b1 amd64` 到 `~/.local/lib/dafeiyu-toolchains/twm/`，123376 bytes、SHA-256 `0fee84bfee0c434e9e76c49abb69d2d5d9b0caa079f409cefcdefe04c0343eee`，与 apt 元数据核对；保留包内 `usr/share/doc/twm/copyright` 的 X11/MIT 风格许可及作者声明。它们不是当前默认 Gamescope 游戏后端；旧自制测试窗口的 OBS 光标捕获不等于真实游戏采集已通过。

当前目标为《深空当铺：有可能是偷的》（Steam AppID `4348910`，历史本机 Build `26337366`）。2026-11-02 核对 [Steam 官方页](https://store.steampowered.com/app/4348910/Probably_Stolen__Cyberpunk_Shopkeeper_Sim/)：开发商 Questing Goose Studio、发行商 tinyBuild。[tinyBuild 官方 Influencer Policy](https://www.tinybuild.com/influencer-policy)允许含原创内容的游戏视频/直播并允许收益，要求在视频中或紧邻视频的位置附 `Copyright © tinyBuild, LLC. All Rights Reserved. www.tinybuild.com`；不授权单独转载原声带或原封重传发行商视频。政策举例含 TikTok 等平台，未单独点名抖音；适用于抖音同类游戏直播的判断是按其开放式平台表述作出的解释，不替代抖音自身规则。游戏文件不分发，实测截图只留本机。账号自动化条件仍未单独核实。作者 [模组文档@2022d2b1](https://github.com/dragonpan2/probably-stolen-modding/tree/2022d2b1a79bc1809e933878f66d1adef3b967b7)未见 LICENSE，仅用于接口调查，未复制示例源码或 DLL。

先前编写的 Codex 辅助 `skills/dafeiyu-game-assistant/` 已于仓库瘦身时移除，历史见提交 ee46f99（GPL-3.0-only，附 LICENSE）；当时只用 Python 标准库，未复制游戏图像、声音、攻略数据库或第三方 skill 代码。MAA/maa-cli、Mindcraft、neuro-sdk 等仅调查接口，没有安装或捆绑。maa-cli 的 AGPL-3.0-only、MaaCore 的 GPL-3.0 与游戏及内容权利分别适用；企鹅物流技能的 MIT 代码不能覆盖其 CC BY-NC 4.0 数据限制。
这些旧调查不属于当前游戏运行依赖。最新生产菜单闭环经授权沿原链路新增 3 次模型请求、2 次有效原生点击、1 次现有 Fish 音色合成；原有效解说、记忆、播放和口型链路保留。OBS 场景另用缓存音频验证，没有因此新增模型/TTS 请求。私有实测记录与媒体不入仓库；音色、游戏和模型的公开使用权仍分别适用下文限制。未进行商城购买或正式推流；本地采集输出可能活动，本轮未启停输出。

## 本轮真实语音与附加依赖

复用 [rany2/edge-tts](https://github.com/rany2/edge-tts) 7.3.1 访问微软在线 TTS，选用服务现成的 `zh-CN-XiaoyiNeural`，未复制、训练或克隆真人/大肥鱼专属声音。本机已合成并播放真实中文语音；不需要付费 API Key，但需要联网并发送合成文本。
已检查安装包内 LICENSE：edge-tts 主体 LGPLv3、`srt_composer.py` 为 MIT；新增传递依赖 tabulate 0.10.0 为 MIT。未改动上述依赖源码，许可文件保留在虚拟环境；安装来源及版本由 `requirements/linux-speech.lock.txt` 固定。
软件包许可不等于微软服务/音色或输出音频的完整商用授权。本轮仅记录本地功能测试可运行，正式直播、广告及分发前仍需单独核实服务与音色条款，状态为 `UNVERIFIED_FOR_PUBLICATION`，不把免费访问推定为永久服务承诺或任意再授权。
FFmpeg 已由用户安装：`/usr/bin/ffmpeg`，Debian 包 `7:7.1.5-0+deb13u1`，`dpkg-query` 为 `install ok installed`。安装来源为 Debian 系统包，版权记录位于 `/usr/share/doc/ffmpeg/copyright`，本机编译选项包含 `--enable-gpl`。这是带独立组件许可的系统工具，不能仅凭本项目 GPL 标签替代其许可记录；本轮仅调用本机工具转码，不复制二进制进仓库或发布包。

## OpenFilm 可选素材工具

来源：[openfilm/openfilm](https://github.com/openfilm/openfilm)。Codex 技能固定到提交 `b7673b585e3e9c3b434fe663e68619cc1984ae8b`，安装目录保留 LICENSE 和 SOURCE.json。项目内 CLI 为 npm `openfilm@0.2.7`（MIT），依赖 `playwright-core@1.61.1`（Apache-2.0）；精确下载地址、版本与完整性值位于 `requirements/openfilm/package-lock.json`。包内 LICENSE、THIRD_PARTY_NOTICES 及 Playwright LICENSE 保留在本地安装目录，未修改依赖源码。
Playwright 官方 CDN 缓存 Chrome Headless Shell 149.0.7827.55（v1228）与 FFmpeg v1011，独立组件许可仍适用；未复制浏览器或媒体二进制进仓库或发布包。实际导出使用系统 FFmpeg。新增自制片头为本项目 HTML/CSS 代码，无角色/美术/配音/配乐素材；字体引用系统 Noto Sans CJK SC，不复制字库，Debian 包版权记录为 SIL-1.1，见 `/usr/share/doc/fonts-noto-cjk/copyright`。
OpenFilm 软件的 MIT 许可不替代在线供应商、声音、音乐、图像或视频的使用权。当前仅做本机自制素材编辑及导出，未配置或调用付费生成服务。以后加入外部素材时，仍逐项登记来源与权利范围。运行状态、用户作品、启动凭据、导出 MP4 和依赖均不提交仓库。

## 用户提供的 DeepSeek-chan 免费公皮（当前使用）

来源：用户明确提供的本机 `/home/maplebirch-leaf/下载/DeepSeek免费公皮.zip`。包内《DeepSeek免费 Live2D 模型使用须知》明确署名为：神宫凉子（原画及拆分）、霓虹猫_NeonNeko（Live2D 建模），来源为神宫凉子免费配布模型。
归档 SHA-256：`3a786f7d75a93295e821ca7dba3fa53143b00dcfa2afac8bc060992dabe9328f`。本轮基于用户所提供归档及包内许可核验，没有将其他同名模型的许可套用过来，也没有独立在线核验下载渠道及完整角色基础版权链。

| 权利/内容 | 包内许可和本轮处理 |
|---|---|
| 本地使用、个人直播、录播、短视频 | 使用须知明确允许；本轮只做本机测试，没有开播 |
| 个人内容平台收益 | 明确允许打赏、礼物、会员、创作激励、视频收益；不能扩大解释成企业广告或转售许可 |
| 模型参数、追踪、表情、物理设置 | 允许按个人习惯调整；未发现禁止 AI 参数驱动的条款，但不据此推定平台允许无人值守直播 |
| 广告、代言、产品推广、企业宣传 | 需事先联系作者确认，不视作已授权 |
| 模型/PSD 再分发、出售 | 禁止擅自重新分发及销售；不提交仓库、不附进安装包，不提供直接下载链接 |
| 署名 | 公开内容须注明模型名、来源及上述原画/建模作者；后台素材说明保留完整署名；公开发布时按包内要求放入直播间简介等合适位置 |
| PSD | 另有学习、建模练习及作品展示规范；本轮未提取 PSD，不自动扩大成任意美术再许可 |
| 其他角色权利、商标 | `UNVERIFIED`，未获得品牌背书或上游角色完整权利链证明 |

本地路径为 Git 忽略的 `Live2D/live2d-model/DeepSeekChan/`。保留原 `大肥鱼.model3.json` 等文件名与全部运行文件结构，复制包内使用须知，`SOURCE.json` 保存每个文件的 SHA-256；未改动原始模型/贴图，也未复制 PSD。渲染器把本地目录选择 `DeepSeekChan` 映射到原始文件名，避免改名或重新打包素材。
2026-11-05直播渲染增加运行时图集缩放及上传后解码引用释放；仅改变显存中的展示像素，
不写回、另存或再分发原PNG/模型。原尺寸预览仍保留，作者、许可与原文件校验记录不变。
随包具有 5 张贴图、`.moc3`、物理配置、8 个动作文件和 23 个表情文件；原 `model3.json` 没有引用这些动作/表情，由下述运行时清单补全，原始文件保持不变。

后续动作表情适配（同日）：画面服务器在内存中生成含 23 个表情、8 个动作的模型清单，供原 Cubism 管理器加载；不写回素材，全部 45 个导入文件仍与归档校验值一致。手动动作仅在运行时改为单次播放，待机保留循环。已实测脸红、爱心眼、举手、恢复默认和播放口型并行；不是全部表情组合的审美或物理质量验收。Hiyori 已取消本地检出，仅保留以下历史来源记录。

渲染兼容改动仍在原 `bundle.songroom-lipsync.js`：复杂模型使用更大的遮罩纹理，按使用中的遮罩划分互不重叠的 RGBA 网格；读取 Core 的 mesh multiply/screen colors，用于普通、遮罩和反向遮罩着色。未更换 Core 或引入第二套渲染器。实现核对参考 [Live2D 官方 WebGL 渲染源码](https://github.com/Live2D/CubismWebFramework/blob/develop/src/rendering/cubismrenderer_webgl.ts)，没有复制新的 SDK 整包。
历史证据：旧仓库 `docs/linux-evidence/` 中的 `public-model-browser.json`、`public-model-active.png`、`public-model-mask-check.txt` 及 `README.md`；这些实测媒体和摘要未迁入新仓库，不作为可点击的新仓库交付链接。截图展示按包内个人作品展示许可保留署名；截图不是模型素材再分发，不将其标为代码 GPL。

## 其他候选及先前测试模型

| 资源 | 来源与版本 | 本地测试结论 | 公开/商用/再分发 |
|---|---|---|---|
| 上游说明书的「大肥鱼」Mao 版本 | [xkk6663/dsh-live2d-mao](https://github.com/xkk6663/dsh-live2d-mao)，`52ef4746fa690c46e2596ea84b872b7af8a5e10c`，`澪Agent应用/dist/live2d-pet/models/da-feiyu/mio-model.json` | `UNVERIFIED`。元数据自标授权未核实、未发现许可文件；本轮不下载或加载 | 缺原作者可核验的本地使用、修改、直播与商业范围，不凭转载方一句「本机使用」推定授权 |
| DS 鲸鱼娘 / 社区大肥鱼，氵六青版本 | [A8Chann/dsh-pet-live2d](https://github.com/A8Chann/dsh-pet-live2d/tree/053f0837284c4997634842e77906c083b060f9d1/dsh-live2d-pet/pets/ds-whale-girl)，固定提交 `053f0837284c4997634842e77906c083b060f9d1` | 随附明确 `CC BY-NC-SA 4.0`、作者使用须知和授权说明；历史实测为本机非商业验证，未独立联系权利人 | 满足 NC/BY/SA 条件的非商业公开展示可用，见本页当前范围。未取得共同商业授权；不把绑定作者的许可扩大到基础角色 |
| Hiyori Momose | 本项目上游 `fa93c083cae4b08af0f7e11bd9cad9c36e182414` 的 `Live2D/live2d-model/Hiyori/`；Live2D 官方原角色 | 按官方 Free Material License / Sample Model Terms 做本地渲染测试；不改角色设计 | 必须保留规定署名；不能改设计。本轮不审批正式发布或商用 |
| Cubism Core | 上游原有 `Live2D/js/live2dcubismcore.js`，文件头 © Live2D Inc.，未更换二进制 | 按独立专有软件许可用于本机开发验证 | 不能因为项目 GPL 就视为 GPL；可扩展应用发布另查 Live2D Publication License 条款 |
| Linux 测试音 | 本项目程序生成正弦波，无第三方录音 | 可用于当前自测 | 不含真人音色、训练模型、配乐 |

## DS 鲸鱼娘文件与署名

模型包含 `.moc3`、两张贴图、物理配置、8 个动作与 44 个表情，是可运行模型，不是只有 PSD。没有为此安装原来源桌宠或渲染器。
本地放在 Git 忽略的 `Live2D/live2d-model/DSWhale/`；保留 `LICENSE`、`source-notices/NOTICE.md`、`source-notices/model-packs/授权说明.md`、`使用须知.txt`。
`SOURCE.json` 记录版本和每个源文件 SHA-256；下载时同时核对固定 Git tree 的 blob 哈希。
仅把 `c_0120.model3.json` 内容原样复制为 `DSWhale.model3.json` 以满足原渲染器目录名约定，没有修改模型设计、贴图、动作、表情或移除水印。素材不提交到 GPL 仓库；截图仍遵循素材署名及 CC BY-NC-SA 4.0，不能按代码 GPL 处理。

署名：上善无形（原创 OC「溟月」与角色原作）、ZipZipPipe（女仆鲸鱼娘二次设计）、氵六青（Live2D 模型）。
许可：[CC BY-NC-SA 4.0](https://creativecommons.org/licenses/by-nc-sa/4.0/deed.zh)。
模型作者发布页：[大肥鱼！丨免费Live2d模型](https://www.bilibili.com/video/BV16yYi69EQT/)。本轮工具访问 B 站遭 412，不能声称已从原发布页验证下载或所有上游角色版权；使用范围依据包内原始须知、基础角色非商业许可及本页新增的一手声明。
原作者须知允许无偿分享及直播；来源仓库解释角色基础版权仍有 NC/SA 限制。因此不把绑定作者的直播许可扩大成三位作者共同商用授权。

Mao 免费公皮的原始线索为 [BV1yep465EQz](https://www.bilibili.com/video/BV1yep465EQz/)，本轮未能取得可验证的原作者许可正文，继续标记 `UNVERIFIED`。不能把两种模型或作者的许可混在一起。

## 用户新提供的小鲸鱼包（2026-11-02）

用户表示已购买并授权使用本机 `DS鲸鱼娘.zip`；归档 **6,362,197 bytes**，SHA-256 `937fe1eef62a22cd32417700e9b073373878d74b6f617ea518a97a5d29035b38`。没有将付款截图、金额、账号或订单号写进仓库。

| 内容 | 核验结果 |
| --- | --- |
| 外层包 | 仅 `DS鼠控版.zip`、`DS面捕版.zip`、`使用须知.txt`、`按键表.txt` |
| 鼠控内层 SHA-256 | `ffde1a63a68206e34ed9707a6d29f5a3bd802e88478c319793e103b9d3a3506f` |
| 面捕内层 SHA-256 | `f99b55ebd477b12c7af14bccf90a403c2a4ac67408b4a3bfc24e90c785ba8f52` |
| 运行资产 | 每版有 1 个 `.moc3`、2 张纹理、物理/参数说明、8 个动作、44 个表情和 `c_0120.model3.json`；所有模型清单引用的文件齐全，不是仅 PSD |
| 与旧模型比较 | 鼠控版提取的 58 个模型资产中 57 个与现有 DSWhale 逐字节一致，唯一差异是原始 `model3.json`；面捕版为 56/58 一致，另有吐舌表情差异。主体 moc3、纹理、物理与鼠控版动作/表情未变，不记作全新美术版本 |
| 适配差异 | 原始 `model3.json` 未注册动作和表情，LipSync 参数列表为空；仍需复用原项目已有目录映射、动作/表情清单和口型参数适配，不能直接覆盖后就宣称全部功能通过 |
| 提取边界 | 校验了外层/内层路径、CRC、文件格式、引用及落盘 SHA；只提取模型资产和两份说明，没有运行程序或脚本，也未导入 VTube Studio 配置、桌面贴物配置及图标 |
| 本机部署 | 新包鼠控资产已叠入新仓库被忽略的 `Live2D/live2d-model/DSWhale/`；保留原项目已验证的 44 表情、8 动作注册和 `ParamMouthOpenY` 口型组，57 个清单引用均存在。只补运行清单，moc3、两张贴图、物理、动作、表情内容未改 |
| 原始 model3 SHA-256 | `e14082741e6523706b2233ad2b16fd7decbe1237969d018962107ea60398f38d` |
| 部署 model3 SHA-256 | `4287c10e45dca571861a06e0cd7f7325e5eecff3532bd2aa8c70b464cd2d5dca`，`DSWhale.model3.json` 与 `c_0120.model3.json` 两个入口相同 |

临时本机资产位置为 Git 忽略的 `.local/incoming-purchased/ds-whale-937fe1eef62a/`，下分 `mouse/`、`face/`；逐文件哈希和旧版比对在其中的 `SOURCE.json`。部署前完整备份位于 `.local/model-backups/DSWhale-before-user-pack-20261102-164718-600612/original/`。当前文件系统不支持 `RENAME_EXCHANGE`，实际使用带失败回滚的两次同盘目录重命名完成切换；切后 129 项文件哈希通过，不将其描述为单次原子交换。

活动模型 `SOURCE.json` 记录原始与部署清单哈希；`source-notices/user-provided-2026-11-02/` 原样保留本次须知、按键表、原始 model3 与旧来源清单。此次仅完成资产/引用/哈希验收，浏览器视觉与动作验证由运行验收另记；没有更改 `pet/DSWhale` 角色 ID、人设或记忆。

新包原始《使用须知》同时写明“商用直播√”“自印物料√”“此模型为无偿分享”，禁止盗用及出售，并写明形象版权归上善无形与 ZipZipPin、采用 CC BY-NC-SA 4.0；原文中的 `ZipZipPin` 拼写不擅自改写，已知来源链署名仍按上文 `ZipZipPipe` 核对。包内没有另附三位权利人解除基础 NC 的文件。记录为：**模型绑定作者明示允许直播；角色基础 NC/BY/SA 条件仍在；非商业公开试播可按条件使用；商业收益范围存在需要单独澄清的重叠条款**。不能将该包记录成“仅因付费即已获得无条件商业授权”，也不能抹掉其中已有的直播许可。

## 官方条款与核验值

- [Free Material License](https://www.live2d.com/eula/live2d-free-material-license-agreement_en.html)：原角色许可第 2.1.3 节；声音另有限制，本轮不使用样例人声。
- [Sample Model Terms](https://www.live2d.com/eula/live2d-sample-model-terms_en.html)：Hiyori 属官方原角色，不得改设计，作品附规定版权声明。
- [Core 专有许可](https://www.live2d.com/eula/live2d-proprietary-software-license-agreement_en.html)：代码使用、再分发和可扩展应用发布的条件独立核查。
- Hiyori.model3.json SHA-256：`973cb3392f7b01f5f73e9d3fedc495a81a0f3ee8014e5df72ef943311c56ee12`。
- Hiyori.moc3 SHA-256：`0323f5f377b9afef54318be09e9b4eea2a8cb266190ff9d2f843f95ecb77716c`。

程序原 LICENSE 保留不变。GPL-3.0 本身允许商业活动并规定分发义务；上游另称「商用联系授权」是另一项声明，不能据此把 GPL 解释成禁止商用。本轮没有解决原代码与各第三方组件的整包正式发布兼容性，因此不提供整体商业授权结论。

## 双角色本地场景

2026-10-31：沿用本机现有 DeepSeekChan、DSWhale 文件和原 Cubism 渲染页面，在原横/竖场景中用两个独立视图显示主角色与右下角小肥鱼。未新增模型下载、插件安装或修改素材，两套作者署名及 DSWhale 许可链接保留在后台素材说明，按用户要求不叠加进直播画面，公开使用时需复制到直播间简介等合理位置。历史验证仅在本机；这不构成共同商业授权，也不否定满足前述 NC/BY/SA 条件的非商业公开试播。2026-11-02 用户提供的新小鲸鱼包及其提取记录见上节，购买和部署分别记录。

## 生成的直播间背景

历史 `stream-room-v1.png` 于 2026-10-31 通过内置 image_gen 生成，无第三方图片输入；本次已被 v2 替代并从工作树清理，原图、提示词及 SHA-256 记录保留在 Git 历史 `efc1be3` 的 `Live2D/assets/`。未使用的旧 aquarium 两张背景一并清理。此记录不扩大模型或游戏画面的权利。

2026-11-01：新增原创横屏 [stream-room-v2.png](../Live2D/assets/stream-room-v2.png) 与竖屏 [stream-room-v2-portrait.png](../Live2D/assets/stream-room-v2-portrait.png)，使用内置 image_gen / imagegen 生成，无输入参考图，没有导入外部角色、商标、游戏截图或字体。未改图，当前仅保留两张现役背景。各自的 `.prompt.txt` 保存完整生成提示词，`.source.json` 保存日期、方式及 SHA-256；当前舞台按横/竖布局选择对应图片。背景不含烘焙文字、角色或交互界面，公告和字幕继续由本项目 HTML/CSS 动态显示。生成图片记录不扩大 Live2D、音色、音乐或平台的权利范围。

2026-11-03：新增 [stream-room-v3.png](../Live2D/assets/stream-room-v3.png)，使用内置 image_gen 生成的原创奶油色海边鲸鱼小屋背景，无第三方参考图、文字、角色、商标或烘焙界面。原图 1672×941、1,898,937 字节，按现有舞台布局适配 1080p；没有将它记作原生 1920×1080 素材。图片逐字节复制，保留 `caBX` 来源元数据；完整提示词及 SHA-256 见同名 `.prompt.txt`、`.source.json`。横竖舞台与本机 OBS 使用本仓库新图，v2 原图仍保留供回退，不扩大其他素材的权利范围。

## 可复制到直播间简介的模型署名

以下是素材署名文本，不是开播或商业化许可证明。只有使用相应模型时才保留该项：

> DeepSeek-chan（大肥鱼）：神宫凉子（原画及拆分）、霓虹猫_NeonNeko（Live2D 建模）；来源：神宫凉子免费配布模型。
>
> 小肥鱼 / DS 鲸鱼娘：上善无形（角色原作「溟月」）、ZipZipPipe（二次设计）、氵六青（Live2D）；来源：https://github.com/A8Chann/dsh-pet-live2d/tree/053f0837284c4997634842e77906c083b060f9d1/dsh-live2d-pet/pets/ds-whale-girl ；许可：CC BY-NC-SA 4.0 https://creativecommons.org/licenses/by-nc-sa/4.0/ 。模型内容未改动，仅调整显示布局与入口别名。

公皮使用须知明确建议可放在视频简介、直播间简介、作品说明等合适位置。CC BY-NC-SA 4.0 允许以合理方式提供署名、许可链接与修改说明，仍保留非商业条件（[官方许可说明](https://creativecommons.org/licenses/by-nc-sa/4.0/)）。没有移除素材本身的水印、作者声明或许可文件。

## 本地 OBS 工具

2026-10-31：从 [OBS 官方下载入口](https://obsproject.com/download) 指向的 Flatpak 安装 `com.obsproject.Studio` 33.0.1，运行时 `org.freedesktop.Platform/x86_64/26.08`。OBS 程序为 GPL-2.0-or-later，作为独立应用运行，未把其源码并入项目；模型及 Cubism 仍适用各自许可。控制使用 OBS 自带的 obs-websocket v5 已认证接口，没有新增第三方插件；代码参考 [官方协议](https://github.com/obsproject/obs-websocket/blob/master/docs/generated/protocol.md)。本轮只本机录制，不连接直播平台。

## 新增研究来源（2026-11-01，未导入资产或源码）

- `VedalAI/neuro-sdk`，提交 `0cad33ac692f6cc90d36747fea9bbc53ca34b97a`：实际核验根 `LICENSE.md` 为 MIT，NativeWebSocket 第三方声明为 Apache-2.0；仅参考动作窗口和接口设计，未导入 SDK。
- `Open-LLM-VTuber/Open-LLM-VTuber`：检查后端会话处理文件及当前根 LICENSE（MIT，© 2025 Yi-Ting Chiu）。前端及 Live2D 分别检查，不能由后端许可推定。当前没有导入其代码或模型。
- [TreapGoGo/deepseek-whale-girl](https://github.com/TreapGoGo/deepseek-whale-girl)：核对网站和根 README，网站代码 MIT，原创说明与提示词 CC BY-SA 4.0；图片和外链素材按各作者许可，不能统一视为 MIT。本轮保留现有两套模型，不下载或替换该库资产；其未逐项审核的素材状态为 `UNVERIFIED`，仅作创作参考。

## 网络“大肥鱼”音色与候选（2026-11-01，本地验证及授权调查）

- 原 [zbsdsb/dafeiyu-ai-vtuber 配置](https://github.com/zbsdsb/dafeiyu-ai-vtuber/blob/fa93c083cae4b08af0f7e11bd9cad9c36e182414/config.json#L301) 固定提交 `fa93c083cae4b08af0f7e11bd9cad9c36e182414`：Fish `reference_id=fe50cdf3040449298470d58ff0991e1d`，配置模型名 `s2.1-pro-free`；配套说明称“蓝色大肥鱼”。2026-11-01 核对公开页标题和作者“大大大肥鱼”；用户已选定并保存独立 Key。本轮经授权完成 1 次免费 Fish 合成、无重试，7.627708 秒本地缓存与收据见[历史音色方案](archive/音色方案.md)，不代表原声来源权利已核清。
- [Fish 服务条款](https://fish.audio/terms/)（生效 2024-08-18，2026-11-02 复核）默认允许个人非商业使用；Paid Services 另允许商业使用，仍受协议及第三方权利约束。第 151–153 段规定公开上传者向其他用户授予服务功能范围内的使用许可，因此不是“完全没有使用授权”。账号使用 `s2.1-pro-free` 不足以判断其是否属于 Paid Services，本次未查询账号套餐。
- 2026-11-02 无登录读取该 [Fish 公开详情页](https://fish.audio/m/fe50cdf3040449298470d58ff0991e1d/)：作者“大大大肥鱼”，创建 2026-10-05，提供 Use Voice、Clone Model 和下载等功能，描述为活泼稚气的 AI 声音；公开页数据为 `visibility=public`、`source=web_preflight`、`licensed=false`、`dmca_taken_down=false`。未取得 `licensed` 字段的完整官方语义，不将其解释为侵权结论。状态分记为 `PLATFORM_USE_ALLOWED_NONCOMMERCIAL` 与 `SOURCE_RIGHTS_UNVERIFIED`：页面没有原声来源、真人同意或单独许可声明；若源自可识别他人声音，非商业不自动免除相关权利，若是原创合成声也不能凭空认定盗声。[Fish 官方声音争议说明](https://fish.audio/fr/blog/voice-ownership-dispute-fish-audio/?articleLocale=en)明确平台使用与实际声音权利仍需区分。没有将搜索到的同名抖音用户认作该上传者。
- [Esmerubphire/astrbot_plugin_feiyu_voice](https://github.com/Esmerubphire/astrbot_plugin_feiyu_voice/tree/76774b499f7d306454562d56348dd63399b6d7e8)，固定提交 `76774b499f7d306454562d56348dd63399b6d7e8`：实际核查 COPYRIGHT 与 NOTICE，发布者声明星落落_oi 同意用于该项目声库训练，但未附可独立核验的完整授权原文；本地原创代码无统一复用许可，不能把其上游库许可扩大到整套服务。
- [FeiyuVoice-CosyVoice3 NOTICE](https://huggingface.co/Esmerubphire/FeiyuVoice-CosyVoice3/blob/f37e9d1dda26e8b45b4e9f1b4c347c0a07b797e2/NOTICE.md)，固定提交 `f37e9d1dda26e8b45b4e9f1b4c347c0a07b797e2`：cute/gentle 两条声线；本地贡献、参考音及角色资产未选定统一复用许可。上游 CosyVoice Apache-2.0 不能替代这些素材的使用范围。
- [FeiyuVoice-RVC NOTICE](https://huggingface.co/Esmerubphire/FeiyuVoice-RVC/blob/04e5011b72341a742ef17a718d5da0435343f893/NOTICE.md)，固定提交 `04e5011b72341a742ef17a718d5da0435343f893`：明确未授予模型、索引、角色、源录音等通用开源或商用许可。

上述本地声库的训练同意与 README 个人推理示例，不扩大解释成公开直播、打赏或广告授权。本地声库候选仅作记录，没有安装、复制其代码、下载模型/录音或进行合成。人设草案使用本项目原创表述，不复制来源未明的社区标签组；详见 `configs/characters/SOURCES.json`。

## SimpleDOM COM 接口声明（2026-11-06）

`tools/companion_events/vendor/isimpledom/ISimpleDOMNode.idl` 固定为 Chromium 136.0.7103.59 内 Mozilla/Netscape 的原始接口声明，保留完整作者及 MPL-1.1 / GPL-2.0-or-later / LGPL-2.1-or-later 可选许可文本；本项目选择 GPL-2.0-or-later 选项，与 GPL-3.0 分发兼容。来源、版本和 SHA 见同目录 `SOURCE.json`。声明可随源码保留，现有 Wine 工具链生成的兼容代理只在本机私有目录构建；不含原厂伴侣、模型、美术或账号资料。本项目原创的有界读取器和前缀兼容管理代码继续为 GPL-3.0-only。

## 网易云会员与点歌

用户已有会员和已保存登录态，仅说明账号可以按服务提供的范围收听；本项目没有取得会员能覆盖本场直播歌曲公开传播的授权证明。`MUSIC_U`、歌曲缓存及会员订单不入 Git，也不作为作品公开传播许可。是否可播由歌曲权利、平台已获授权、具体使用方式及 [网易云音乐服务条款](https://st.music.163.com/official-terms/service)分别核对；该官方条款页本轮未成功读取，不伪称已逐条复核。当前记录为 `PUBLIC_STREAM_SCOPE_UNVERIFIED`，不声称所有个人直播音乐都被禁止，也不把非商业或付费会员自动当作公播许可。
