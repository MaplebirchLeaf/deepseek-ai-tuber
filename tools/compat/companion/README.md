# Wine 下的可选 GPU 自检兼容

本工具只准备本机官方伴侣 `13.2.3.536865543` 的版本限定补丁，不分发原程序、转储、登录资料或候选包。源码沿用项目 GPL-3.0。

冷启动时，原界面在判断 Intel/Windows 版本之前无条件查询 GPU 优先级。四份本机崩溃转储的固定异常记录均为 Wine `0x80000100`，缺失符号是 `GDI32.dll.D3DKMTGetProcessSchedulingPriorityClass`。Wine 11 的 `include/winternl.h`、`dlls/ntdll/loader.c` 定义了这种不可继续的缺失导入异常；不能把它当成普通 JavaScript 可捕获错误。证据仅投影异常码和模块/函数名，完整转储保持私有。

补丁只在隔离运行环境显式设置 `DFY_WINE_DISABLE_GPU_PRIORITY_PROBE=1` 时，跳过这项可选查询，记录固定 `unsupported` 状态和日志。没有标志或值不是字符串 `1` 时，仍走原始代码；不构造原生成功结果，不修改账号校验、开播资格或其他 GPU 设置。原界面没有独立的该探针状态标签，因此这里的“不支持”是内部状态与日志，不冒称 UI 已显示。后续原生优先级设置仍沿用原项目行为，不据此保证所有 Windows API 都兼容。

```bash
.venv/bin/python tools/compat/companion/prepare_gpu_priority_patch.py \
  --app-root /实际版本/resources/app/app.content \
  --output /私有目录/新的审阅目录
```

父目录须已存在。脚本核对 package 版本、完整文件 SHA-256 和唯一锚点；只创建 0700 审阅目录及 0600 原件、候选和计划。不会应用、设置环境或重启。测试使用合成脚本验证守卫与原分支，不读取转储或调用 Wine。

应用前正常停止原伴侣并重新核对 hash，保留原件和运行环境备份，只安装计划中的候选，并在原隔离启动器环境显式启用标志。冷启动后仍需检查跳过日志、SDK 崩溃回调和实际声画。升级版本或 hash 不符时停止，不做模糊替换。恢复时正常停止伴侣，仅还原匹配备份的脚本与原环境，再由原启动器打开；不触碰用户数据或登录文件。

2026-11-03 本机已按备份/hash 流程应用并正常冷启。194 秒时按本轮日志时间筛选，SDK 初始化一次、不支持的查询零次、崩溃回调零次、新转储零份；固定“不支持”日志出现一次。原环回素材、1080p/30fps、仅输出音轨和 350ms 本机延时均读回正确。私有收据为 `.local/companion-repair/gpu-cold-proof.json`，没有新增模型/TTS请求或公开开播。这证明本轮冷启动故障被避开，不等于整个 Windows 程序已获得完整 Linux 兼容保证。
