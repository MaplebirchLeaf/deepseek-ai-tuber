# Wine 11 本机兼容补丁

`class61.patch` 给 Wine 11.0 增加 `FileReplaceCompletionInformation` 的真实 IOCP 解绑/替换，保留原有信息类30语义。未修改官方直播伴侣，也没有伪造 SDK 就绪或绕过账号校验。补丁遵循 Wine 的 LGPL-2.1-or-later；原源码的 LICENSE、AUTHORS 保留在私有源目录。

来源为 [Wine 11.0 官方源码](https://dl.winehq.org/wine/source/11.0/wine-11.0.tar.xz)，SHA-256 `c07a6857933c1fc60dff5448d79f39c92481c1e9db5aa628db9d0358446e0701`。同目录 `.sign` 已验证为 Alexandre Julliard 的签名，指纹 `DA23579A74D4AD9AF9D3F945CEFAC8EAAF17519D`。

在解包后的 Wine 11.0 源目录执行：

```bash
patch --fuzz=0 -p1 < /绝对路径/tools/compat/wine11/class61.patch
perl tools/make_requests
```

在独立构建目录配置 `--enable-win64 --without-mingw --without-x --without-freetype`，然后 `make -j2 server/wineserver dlls/ntdll/ntdll.so`。缺少的 Flex/Bison/M4 仅从官方 Debian 包下载并解包到用户私有目录，没有安装整套 Wine 依赖。生成后的协议为931；必须成对使用 ntdll Unix 模块与 wineserver，不能混用旧服务。

本机完整来源、签名、依赖摘要、编译日志与运行时备份在 `~/.local/share/dafeiyu/wine11-class61-patch/`。私有运行时仅替换上述两个文件，原运行时哈希未改变。不要把本机账号前缀、二进制或日志加入仓库。

`iocp_class61_regression.c` 只使用进程自己创建的唯一管道：验证异步传输、无效端口保持旧关联、真实解绑后继续读写、重绑后完成消息进入新端口。原 Wine 11 在解绑步骤返回 `0xc0000002`；补丁环境四项实际通过。它不连接伴侣，也不证明 Windows 上所有在途 I/O 语义均已一致。实际伴侣录制验收另见 [接口调查](../../../docs/直播伴侣接口调查.md)。

回滚时先正常停止伴侣，确认其私有前缀无进程，再恢复私有目录内 `runtime-env.json.before-integration` 和 `companion_session.py.before-integration` 到原启动器目录。不要在服务运行中混换模块；回滚运行时不需要删除账号或素材配置。
