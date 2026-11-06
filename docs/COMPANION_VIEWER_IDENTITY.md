# 公开观众身份来源与记忆边界

更新：2026-11-06。仅描述本机原厂直播伴侣 13.2.4.542841385 的公开互动区；不读取私聊、登录态或任意进程内存，不修改官方程序。

## 字段来源

已对照本机原厂包的公开消息 React 组件：普通评论、进场富文本和礼物的昵称节点，其直接父节点为带 `data-uid` 的 `a` 元素；该字段取自消息的 `user.id`，不由昵称或评论正文推导。普通评论同一个发送者锚点可以含两个 `nick-name` span，因而不能把“昵称 span 必须恰好一个”用于所有消息；进场类型的原有严格识别条件不变。

本地静态证据如下。偏移为 UTF-8 解码后的字符位置，不是字节位置，不分发原厂代码：

| 原厂文件 | SHA-256 | 评论组件 / Member 分支 / Gift 分支起点 |
| --- | --- | --- |
| `resource/js/18806.5bd4571e.js` | `72f680646336dbc20a14289bff6ae02f3b9e16195e04081a0cc6115358fcc7bd` | 49664 / 59502 / 66595 |
| `resource/js/73074.a2ad8b76.js` | `7f8b1c7e97c31a666694f0f90a93ed102fe0220834fe32cbf6b6548c5706def7` | 13738 / 23576 / 30669 |

本机 `electron.dll` 的版本字符串为 Chrome 136.0.7103.59 / Electron 36.4.0-rs.18.release.webcast.93。对应 [Chromium 136 的 COM 实现](https://raw.githubusercontent.com/chromium/chromium/136.0.7103.59/ui/accessibility/platform/browser_accessibility_com_win.cc) 中，`ISimpleDOMNode::get_attributesForNames` 已返回 `S_FALSE`；`get_attributes` 仍提供节点的 HTML 属性，`QueryService` 接受 `IID_IAccessible` 服务及 `ISimpleDOMNode` 接口。[原始接口声明](https://raw.githubusercontent.com/chromium/chromium/136.0.7103.59/third_party/isimpledom/ISimpleDOMNode.idl) 定义了所用 ABI 前缀。

原创 helper 只在已经核验的公开消息行内，选择实际昵称节点的直接父对象；核对其 HTML tag 为 `a`、类型为 element，最多请求该节点 32 个属性。同一个发送者锚点里的多个昵称 span 共用初次查询；不同父对象保守地视为身份不明。完整正文读取完后，再核验锚点仍属于当前消息行、目标进程/窗口未变，并重新读取同一个 UID，防止 UI 行复用时把前后两个人拼在一起。其余属性立即清零释放，不输出属性列表、HTML、链接或 DOM 树。达到上限、接口不支持、字段缺失、重复属性、异常命名空间或前后 ID 不同时，整行身份保持未知；公开正文仍可独立处理。

## 传输与持久范围

1. 原生 helper 的可选 `viewer_uid` 只存在于本机受保护的输出管道中；仅接受 1–20 位非零十进制字符串，不通过浮点数转换。
2. Python 原生适配层立即转成 `SHA256("douyin-viewer\0" + canonical_uid)`，删除原始字段。下游只得到可选 64 位小写十六进制 `viewer_key`，域与旧公开 IM 投影一致。
3. 普通提示行不能附带观众身份。没有可靠 ID 时沿用单事件隔离，不用昵称、头像、文字相似性或 IA2 对象编号充当平台账号。
4. 元数据从缺失变成已知不会把旧评论、进场或礼物重新派发；短暂缺失也不会把上一人的 ID 填给新正文。同名、同正文但两个已证明不同账号复用 UI 行时，保持不同观众及礼物组合。
5. 只有通过现有可信入口接收的 `viewer_key` 可用于跨房间的观众记忆；角色和频道隔离仍保留。模型文本和人工 `/send` 参数不能自行领取平台身份。

哈希不是匿名化承诺：它仍是可关联的观众标识，只用于本机角色记忆与去重，不进入直播 HUD 或操作日志。删除/遗忘继续沿用现有记忆功能。

## 验证边界

纯本地测试覆盖数值精度、ABI 调用顺序、BSTR 清理、字段拒绝、身份元数据波动、礼物幂等以及同名不同账号隔离。这些合成输入不写入正式鱼干或观众记忆。

原厂静态组件提供 `data-uid` 不等于当前 Wine 能将该接口跨进程传出。空公开栏的 text-free `resolve-cache` 能力计数可单独验证 SimpleDOM 接口是否可查询；它不读取 DOM 属性，也不能证明真实消息行已提供 ID。

本机原厂客户端的离线实测已确认两个公开栏，`IServiceProvider` 查询成功，但 SimpleDOM `QueryService` 返回 `E_NOINTERFACE (0x80004002)`，本地 `CoGetPSClsid` 返回 `REGDB_E_IIDNOTREG (0x80040155)`。进一步采用完整的上述公开 IDL、现有 Wine 11 `widl` 生成私有客户端代理，按 [Microsoft 的进程内注册方法](https://learn.microsoft.com/en-us/windows/win32/api/combaseapi/nf-combaseapi-coregisterpsclsid) 使用 `CoRegisterClassObject` / `CoRegisterPSClsid`，全部注册成功、本地映射变成 `S_OK`，但两个公开栏仍返回 `E_NOINTERFACE`。该实验未安装 DLL、写全局注册表、修改原厂程序或配置；退出前撤销类工厂，候选仅在私人状态目录保留，不部署为观众来源。

随后核对实际 Wine 11 源码：`dlls/combase/combase.c` 的 `create_classes_root_hkey`（216–240 行）直接打开前缀内 `Registry/Machine/Software/Classes`；`CoGetPSClsid`（2310–2394 行）逐次查询该路径，未采用上述 HKCU 映射。因而 HKCU 试验没有为原厂服务端提供封送依赖，不能据此认定 Electron 不支持接口。

仅将同样两个固定 GUID 的映射临时写入**现有专用 Wine 前缀的 HKLM** 后，两个已核验公开栏的 SimpleDOM 查询与直接 QI 均为 `S_OK`、支持计数 **2/2**。试验结束已恢复两个原本不存在的键，并再次确认不存在。这里的 HKLM 是该前缀自己的 `system.reg`，不是 Linux 系统配置，也没有安装或修改原厂文件。这个对照证明缺少前缀内标准 COM 封送组件是接口不可用的原因；它仍不证明真实消息行中的 ID 已读取成功。

兼容依赖现可通过 `build_visible_native.py --with-simpledom --prefix <专用前缀>` 重复构建，构建本身不安装。生成的 `simpledom_registry.exe` 仅提供 `install`、`status`、`uninstall`，编译时绑定确切前缀、代理路径与文件哈希对应的所有权标记；拒绝默认 `.wine`、其他前缀、非私有构建目录、外来键与未知并发数据。只有完整的预期值、类型、子键及所有权同时匹配才报告 `installed: true`。新版本在新目录构建，保留旧代理与卸载器，升级前先通过旧卸载器恢复。

操作入口为以下三个命令，`/absolute/private-build/manifest.json` 必须换成实际私有清单的绝对路径。**先通过原启动器正常打开伴侣并解锁桌面**；管理工具只接受已运行的本人伴侣，不启动 Wine、不开播、不重启应用，也不发送模型请求。

```bash
.venv/bin/python tools/companion_events/manage_simpledom.py --manifest /absolute/private-build/manifest.json status
.venv/bin/python tools/companion_events/manage_simpledom.py --manifest /absolute/private-build/manifest.json install
.venv/bin/python tools/companion_events/manage_simpledom.py --manifest /absolute/private-build/manifest.json uninstall
```

管理入口每次都核验私有清单、原厂映像、三个依赖文件与原生读取器哈希、前缀及当前进程代际，并且在执行后复核；同一清单的操作使用本人可读写的文件锁串行执行。只有 `status` 的 `safe: true`、`present: [true,true]`、`installed: true` 同时成立才表示完整安装。`uninstall` 成功后再正常关闭/重开伴侣，使已加载的代理卸载；清单、旧 DLL 和旧卸载器先保留，不直接删除使用中的构建目录。若出现外来键、内容变化或不完整所有权，工具拒绝覆盖或删除，返回固定错误，而不会把未知状态报为安装成功。

稳定观众身份的源码路径已补齐，**真实公开消息归属仍待验收**。不能把昵称哈希、UI 对象编号或旧截图填成稳定账号，也不能把两个空公开栏的接口支持计数当作新弹幕、礼物和进场的身份回执。

私人收据位于 `~/.local/state/deepseek-ai-tuber/native-reader-20261106/` 的 `simpledom-proxy-probe.json`、`simpledom-client-local-probe.json`、`prefix-machine-trial-result.json`；仅含接口状态与结构计数，不含昵称、聊天正文或原始 ID。**未取得新真实公开消息的身份回执前，不宣称稳定观众身份或跨场观众回忆已经实播验收。**
