# Python 依赖

新的主播业务核心由 Rust 运行，Python 保留管理 worker、供应商 I/O 和媒体能力。优先复用现有环境；这次清理没有安装或卸载本机软件。

| 文件 | 用途 |
| --- | --- |
| `core.lock.txt` | CI 与完整 Python 兼容回归；包含尚未退休的旧核心兼容依赖 |
| `linux-local.lock.txt` | Linux 本机管理与媒体最小集，含开发检查 |
| `linux-speech.lock.txt` | 在最小集上增加已有免费 TTS 适配依赖 |
| `dev.txt` | Python 测试工具 |
| `core+*.lock.txt` | 旧可选 SDK 组合；不是 Rust 主播启动必需集，待旧适配器退休后一并收束 |

`.txt` 是直接依赖来源，锁文件保存实际版本；清理保留包版本时，以旧锁作约束重新解析，避免顺手升级。当前三个主要锁已移除 NiceGUI，Linux 最小集显式声明管理 API 所需依赖。受保护的旧 UI 改动只是源码保留件，不是运行入口。

Rust 构建使用 `bash tools/build_core.sh`，只读取 Cargo 锁与现有工具链缓存，不会调用 pip。API Key、会员登录态、模型、音色及推流配置不在本目录。
