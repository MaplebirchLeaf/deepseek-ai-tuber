# DeepSeek 接入与思考模式

核对日期：2026-11-02。以当前官方文档与 2026-10-17 发布记录为准，
不沿用 R1 独立模型名或早期 `deepseek-reasoner` 的接法。

- 官方当前推荐 `deepseek-flash`，由 DeepSeek-V4.1-Flash-1017 提供服务；
  旧 `deepseek-v4-flash` 在官方接口是兼容别名。本机使用第三方自定义网关，
  不能据此推定该网关同名模型一定已升级，不擅自覆盖面板保存的模型 ID。
- Chat Completions 使用 `thinking.type=enabled/disabled`，强度为
  `reasoning_effort=low/high/max`。分任务选择：聊天优先响应速度，游戏规划和
  复杂记忆提炼可提高强度；不能只把 max_tokens 拉满来保证智能。
- 带工具的思考回合必须按官方协议保留 `reasoning_content`，普通最终正文与
  内部推理分离。推理不得进入语音、字幕、观众消息、普通运行日志或长期事实库。
  协议需要的临时回传不等于把推理当事实或向观众展示。
- 配置支持不等于网关实测支持。真实 provider 切换前须在明确预算内核实参数和
  工具回合，不自动重试，也不因 400 错误偷偷换模型或重新发送。

## 本机网关兼容记录（2026-11-06）

本次真实探针核对到非流式单工具调用额外带整数`index: 0`，没有执行该探针工具。
Rust DeepSeek适配层允许唯一调用上的这个字段，并在交给原泛用codec前去除；不接受
非零/字符串序号、多个调用或其他额外调用字段。原工具权限、参数、ID、重复调用和推理
隔离继续校验。该行为只说明本机网关的兼容需求，不推定官方接口或其他供应商同样返回。

## DeepInfer 评估

核对官方 README、支持硬件及 prerequisites，当前 DeepInfer 是
DeepSeek-V4.1-Flash 的离线推理引擎，支持 NVIDIA SM100 / Huawei Ascend 950，
需要 CUDA 13 或 CANN 9.2；不包含完整在线服务层。

本机 PCI 设备为 Intel Iris Xe + NVIDIA RTX 3060 Mobile，约 30 GiB 系统内存，
不符合其公开支持的硬件路径。当前使用远程模型 API，安装本地引擎不能替远端
加速。因此本机不安装 DeepInfer、不下载大模型或 CUDA 工具链；只保留未来独立
推理服务的 provider 边界。

## 官方来源

- [2026-10-17 发布记录](https://api-docs.deepseek.com/news/news261017/)
- [当前 API 模型名称](https://api-docs.deepseek.com/)
- [思考模式及工具回传](https://api-docs.deepseek.com/guides/thinking_mode/)
- [DeepInfer 官方仓库](https://github.com/deepseek-ai/DeepInfer)

以上为源码与官方文档核查；本轮没有实际模型或合成请求。
