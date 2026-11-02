# 回归测试

这些测试使用临时数据、Mock 服务和本机隔离端口；不使用真实 API Key，不修改正式角色记忆，不启动正式直播。

| 位置 | 职责 |
| --- | --- |
| `unit/memory/` | 角色及渠道隔离、历史恢复、完整数据库快照、便携包和换机恢复 |
| `unit/agents/` | 聊天分流、游戏 Mock 工具、音乐工具及取消/额度边界 |
| `unit/` 其余文件 | 原有播放、供应商协议、WebUI、控制 API、OBS 与运行维护回归 |
| `unit/conftest.py`、`unit/fakes.py` | 共用临时环境与离线替身，保留原位供子目录复用 |
| `unit/webui_render_baseline.json` | 原后台结构指纹；只在确认 UI 有意变化后更新 |
| `js/` | 舞台、口型、动作、事件及绘制预算的 Node 回归 |

在仓库根目录运行：

```bash
.venv/bin/python -m pytest -q
.venv/bin/python -m pytest -q tests/unit/memory tests/unit/agents
node --test tests/js/*.test.cjs
```

Rust 信号服务的测试保留在其源码工程：

```bash
cargo test --offline --manifest-path rust/stage-signal/Cargo.toml
```

2026-11-01 清理核对：当前目录已没有旧供应商手工联调脚本，也没有完全相同内容的重复测试。按职责移动上述 8 个文件，保留所有测试与断言；移动前后比较测试标识，确认未丢失用例。未将兼容启动入口或 TS 生成的运行脚本当作重复文件删除。
