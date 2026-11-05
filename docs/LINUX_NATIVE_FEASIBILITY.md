# 官方伴侣原生 Linux 可行性

2026-11-05：只读核验，原厂包未修改，没有创建替代登录、私有开播协议或新客户端。

## 已核实

- [官方下载页](https://streamingtool.douyin.com/anonymous)目前列出Windows 10及以上、macOS 13及以上，没有Linux桌面安装包。
- [官方开播SDK说明](https://developer.open-douyin.com/docs/resource/zh-CN/dop/ability/douyin-live-sdk/douyin-live-sdk/android)公开的是Android接入方式；[SDK接入说明](https://developer.open-douyin.com/docs/resource/zh-CN/dop/ability/douyin-live-sdk/douyin-live-sdk/)要求通过技术支持获得正式SDK。本轮未找到个人账号可直接使用的Linux开播SDK，不能推断未公开的合作SDK不存在。
- 本机13.2.4包的`electron.dll`、`effect.dll`、`capture_service_client.dll`是Windows PE。实际捕获客户端的导入包括KERNEL32、USER32、ole32、ADVAPI32、WS2_32等；网页界面以外仍有Windows原生依赖。OBS已经可以原生完成本项目的画面、混音和编码，这不等于替代了官方登录和开播业务。
- 已实际运行REA CLI 6.8.0静态分析，明确只选择官方包`main.js`，限制384MiB分析堆、20秒单文件预算、200语义节点。Evidence ID为`ev_8e92a3f4ea0092dcb107b1f083c795ddf6f43a1ae98f86298c2e096dee57842d`。完整私有Evidence在`~/.local/state/deepseek-ai-tuber/native-linux-feasibility-20261105/`，没有随源码分发官方程序。

## 边界与结论

REA能辅助理解依赖和调用关系，不能自动生成缺失的Linux媒体库或完整源代码。本轮只分析了选定JavaScript源，其余1394份已清点文件不在源码语义分析范围；没有安装Ghidra、Hopper或其他原生反编译引擎，没有反编译完整媒体SDK。不能把本轮分析称为完成了原生移植。

技术上可以另行实现Linux客户端，但需要替换原生媒体/采集、窗口与IPC部分，同时取得并验证正常的登录、账号权限和开播接入；工作量相当于一个独立客户端工程。当前不能承诺用重打包、替换Electron或增加Rust占比就得到可靠的Linux直播伴侣。

近期保留本项目原生Linux的Rust核心、舞台和OBS，把平台接入隔离在适配器。原生平台适配的进入条件是取得可用的正式Linux开播接口/SDK或账号可用的官方推流方式；有了接口后再以最小原型验证登录、推流、真实互动与正常关播。现有Wine路线的资源占用单独记录，不能用本项目Rust核心约15MiB的结果掩盖伴侣约8GiB的工作集。

游戏内存/存档的只读状态与平台移植无关，另见[游戏状态调查](GAME_STATE_ACCESS.md)。
