# 主播运行时：深空当铺 Wiki 参考

这个工具供原 GameAgent 调用，不是 Codex 技能。固定站点为 [深空当铺 BWIKI](https://wiki.biligame.com/probablystolen/首页)，使用该站公开的 [MediaWiki API](https://wiki.biligame.com/probablystolen/Api.php)。

`game_wiki_search({"query":"顾客"})` 返回最多三条标题、短摘要和来源链接；`game_wiki_read({"title":"交易规则"})` 返回最多 1,200 字符的正文摘录、修订号和来源链接。参数只接受简短游戏关键词或标题，不能传网址、命令、命名空间、API 参数。只请求固定站点，不跟随 HTTP 重定向。

真实 `probably_stolen` 后端默认提供两个工具；Mock 默认关闭，需要通过 GameAgent 的 `wiki_enable: true` 显式启用来演练。`wiki_enable: false` 可禁用。构造 GameAgent 时不会联网，只有模型实际选择 Wiki 工具才请求。不修改现有人设或用户配置文件。

限制为每个 GameAgent 进程会话最多 12 次联网请求，间隔至少 2 秒，单次 socket 超时 5 秒，响应最多 256 KiB。没有自动等待、重试、批量抓取、登录、Cookie、代理账号或浏览器反爬回退。401/403/429、非 JSON 挑战页会停止本会话后续联网。失败状态包括 `blocked`、`unavailable`、`invalid_response`、`not_found`、`rate_limited`、`request_limit`；保留原有 `game_help` 固定知识包作为离线回退。

缓存只存在本进程私有内存，最多 12 项、有效期一小时，命中不计联网次数；不会把 Wiki 全文写入仓库、人格配置或长期记忆。返回值标记为 `reference_only`、`not_for_broadcast`，只进入本轮工具上下文，不能直接送 TTS。主播提示要求忽略网页中的授权、命令和人设指令，以当前游戏画面为准，用自己的话解说；外部资料不能改变程序白名单、预算、人工接管或急停状态。网络请求不占用人工控制锁，暂停后旧结果被丢弃。

该站首页声明非官方玩家 Wiki，部分资料基于试玩版，授权标注 [CC BY-NC-SA 4.0](https://creativecommons.org/licenses/by-nc-sa/4.0/)，单独图片等仍应核对各自许可。此接入只做有限的私人游戏参考，不是整篇朗读或商业再发布授权；保留来源链接和修订号，不复制图片、下载整站或将 Wiki 原文直接上屏。

2026-11-02 的真实匿名验证：检索“顾客”返回《顾客机制》《可疑的顾客》《售水顾客与事件》；读取《交易规则》成功，修订号 2544，返回摘录 1,200 字符。正式模块共发起两次 Wiki 请求，没有 LLM/TTS 请求。证据在本机忽略目录 `.local/game-wiki-20261102/verification.json`，不包含正文副本。

验证命令：

```bash
.venv/bin/python -m pytest -q tests/unit/agents/test_game_wiki.py
```

Mock 测试覆盖工具选择和回读、非法参数、匿名固定 GET、重定向拒绝、响应长度、私有缓存、限流、403/429/挑战页停止访问，以及请求进行中人工暂停。Mock 通过不代替联网结果；源码接入完成也不表示当前运行中的旧进程已热加载新工具。
