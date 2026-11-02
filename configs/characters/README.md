# 两个角色的人设配置

这是给本项目主播运行时使用的纯文本系统人设，不是 Codex 技能，也不是已安装的 DSH 插件。

| 文件 | 角色与定位 | 活动配置字段 |
|---|---|---|
| [dafeiyu.txt](dafeiyu.txt) | 大鲸鱼／大肥鱼：机灵、有主意、嘴硬心软，爱白米饭，负责主持接话；记忆 ID 仍为 `main` | 「人设与大脑 → 大鲸鱼人设」，`chatgpt.preset` |
| [xiaofeiyu.txt](xiaofeiyu.txt) | 小鲸鱼／小肥鱼：轻快直率的细节观察者，偏爱海苔饭团；记忆 ID 仍为 `pet` | 「人设与大脑 → 小鲸鱼人设」，`small_character.preset` |

两份正文为本项目原创指令与示例，遵循项目根目录 LICENSE。白米饭、善意嘴硬、偶尔摸鱼属于参考的社区趣味，不是每轮必须触发的关键词。“我才不是什么大肥鱼”只用于合适的逗弄场景；普通聊天不强扯米饭、不固定反问或总结。两角色独立，不代写对方台词、不共享私有经历；小鲸鱼不是缩小版主角。

## 默认值与实际生效路径

公共 [default.json](../default.json) 的 `chatgpt.preset`、`small_character.preset` 与两份正文同步；[personality.txt](../personality.txt) 与大鲸鱼正文相同，供现有配置准备工具读取。只同步人设，没有启用小角色自主调度、QQ 或新权限。

[主角色适配器](../../src/utils/gpt_model/chatgpt.py)直接读取当前配置的 `chatgpt.preset`；[小角色创建器](../../src/utils/secondary_brain.py)读取 `small_character.preset`，缺省时才退回简短 `SMALL_PERSONA`。保存过的非空字段优先，**修改本目录不会自动覆盖现有私有人设，也不会热更新已初始化的核心**。

部署到现有面板时，把两个 txt 各自的完整正文写入对应字段，保存后停止并重新运行核心。不要改 `character_id`、记忆库、供应商或声音字段；不要把一张卡同时写进两个人设。[prepare_api_test.py](../../tools/prepare_api_test.py)新建配置时读取 `personality.txt` 设置主角色，并读取 `characters/xiaofeiyu.txt` 设置小角色，均使用完整正文；已保存的配置仍需在面板明确更新。

启动配置以 `LUNA_CONFIG_PATH` 为准。新仓库启动脚本及主控默认使用 `~/.config/deepseek-ai-tuber/config.json`，运行数据默认位于 `~/.local/share/deepseek-ai-tuber/`；与旧仓库路径分开。手动指定配置时也不要让新旧核心同时共用同一配置和运行数据。本文只说明读取方式，没有修改私有配置，也不因更换人设改动 `main`／`pet` 的记忆隔离。

## 来源与验证

参考 [TreapGoGo 社区资产库](https://github.com/TreapGoGo/deepseek-whale-girl)及 [OMGLogic 作者的人设插件说明](https://github.com/OMGLogic/dsh-whale-persona)，于 2026-11-02 复核。前者明确不设唯一标准人设；后者说明其标签组来自 QQ 群，未复制该组或“无条件服从”等指令。这里是本项目的社区二创风格角色，不是 DeepSeek 官方人格；人设文字也不构成模型、美术或音色授权。来源、旧调查范围与正文 SHA-256 见 [SOURCES.json](SOURCES.json)。

离线验证覆盖默认值/正文哈希、适配器实际取值、两角色记忆 ID 分离、示例台词通过现有公开内容过滤，以及内部资源名继续被拦截。未调用真实 LLM/TTS，不能把这些检查当成直播语气效果测评；示例只示范节奏，不作为快捷回答库循环播放。
