# 两个角色的人设配置

这是给本项目主播运行时使用的纯文本系统人设，不是 Codex 技能，也不是已安装的 DSH 插件。

| 文件 | 角色与定位 | 活动配置字段 |
|---|---|---|
| [dafeiyu.txt](dafeiyu.txt) | 大鲸鱼／大肥鱼：机灵、有主意，爱白米饭，主玩游戏，也认真接住观众和搭档的话；记忆 ID 仍为 `main` | 「人设与大脑 → 大鲸鱼人设」，`chatgpt.preset` |
| [xiaofeiyu.txt](xiaofeiyu.txt) | 小鲸鱼／小肥鱼：轻快直率，偏爱海苔饭团，主观众聊天、欢迎、礼物和点歌互动；记忆 ID 仍为 `pet` | 「人设与大脑 → 小鲸鱼人设」，`small_character.preset` |

两份正文为本项目原创指令与示例，遵循项目根目录 LICENSE。白米饭、善意嘴硬、偶尔摸鱼属于参考的社区趣味，不是每轮必须触发的关键词。“我才不是什么大肥鱼”只用于合适的逗弄场景；普通聊天不强扯米饭，不用“认不认”等固定句尾索要认同。两角色都要认真听、记住真实互动、自然接话；情绪体现在回应里，不表演内心旁白。两角色独立，不代写对方台词、不共享私有经历；小鲸鱼不是缩小版主角。

## 默认值与实际生效路径

两份 `characters/*.txt` 是人设的审阅来源。公共 [default.json](../default.json) 的 `chatgpt.preset`、`small_character.preset` 镜像两份正文；[personality.txt](../personality.txt) 镜像大鲸鱼正文，仍由现有 [prepare_api_test.py](../../tools/prepare_api_test.py) 读取。修改正文时同时同步这三处镜像与 [SOURCES.json](SOURCES.json) 的正文哈希。只同步人设，不启用小角色自主调度、QQ 或新权限。

[Rust 主机配置](../../rust/broadcaster-core/src/host/config.rs)直接读取当前配置的 `chatgpt.preset`、`small_character.preset`。Python 兼容适配器也读取这些已保存字段。保存过的非空字段优先，**修改本目录不会自动覆盖现有私有人设，也不会热更新已初始化的核心**。

部署到现有面板时，把两个 txt 各自的完整正文写入对应字段，保存后停止并重新运行核心。不要改 `character_id`、记忆库、供应商或声音字段；不要把一张卡同时写进两个人设。[prepare_api_test.py](../../tools/prepare_api_test.py)新建配置时读取 `personality.txt` 设置主角色，并读取 `characters/xiaofeiyu.txt` 设置小角色，均使用完整正文；已保存的配置仍需在面板明确更新。

启动配置以 `LUNA_CONFIG_PATH` 为准。新仓库启动脚本及主控默认使用 `~/.config/deepseek-ai-tuber/config.json`，运行数据默认位于 `~/.local/share/deepseek-ai-tuber/`；与旧仓库路径分开。手动指定配置时也不要让新旧核心同时共用同一配置和运行数据。本文只说明读取方式，没有修改私有配置，也不因更换人设改动 `main`／`pet` 的记忆隔离。

## 来源与验证

参考 [TreapGoGo 社区资产库](https://github.com/TreapGoGo/deepseek-whale-girl)及 [OMGLogic 作者的人设插件说明](https://github.com/OMGLogic/dsh-whale-persona)，于 2026-11-02 复核。前者明确不设唯一标准人设；后者说明其标签组来自 QQ 群，未复制该组或“无条件服从”等指令。这里是本项目的社区二创风格角色，不是 DeepSeek 官方人格；人设文字也不构成模型、美术或音色授权。来源、旧调查范围与正文 SHA-256 见 [SOURCES.json](SOURCES.json)。

离线验证核对镜像/正文哈希，并运行现有配置准备、角色控制与记忆导出回归。未调用真实 LLM/TTS，不能把这些检查当成直播语气效果测评；示例只示范节奏，不作为快捷回答库循环播放。生产部署应先备份并审阅仅两个人设字段的候选，保留原有私人补充、记忆和其余配置，不把整张新卡反复追加到旧卡末尾。
