# Live2D · Linux 本地舞台

沿用原 CyberWaifu Server / AI-Vtuber 的 Cubism 渲染器与版权声明。

先从根目录启动 WebUI，并点击“一键运行”，再打开：

- [竖屏](http://127.0.0.1:12345/Live2D/stage-portrait.html)
- [横屏](http://127.0.0.1:12345/Live2D/stage-landscape.html)
- [模型控制](http://127.0.0.1:12345/Live2D/index.html?model=DeepSeekChan)

`index.html` 加载 `js/bundle.songroom-lipsync.js`；旧未使用的 `bundle.js`、Electron preload 和页面备份已清理。模型清单由本地画面服务生成，不能只用普通静态服务器替代；模型文件放在被 Git 忽略的 `live2d-model/`。

舞台源码在 `../src/stage/`，生成 JS 由 `bun ../tools/build_stage.mjs` 更新，普通启动不需要 Bun。现役横竖背景各保留一份，提示词及来源记录与图片同目录。模型及 Cubism 的许可独立适用，见[素材记录](../docs/ASSET_LICENSES.md)和[Linux 手册](../docs/Linux新手操作手册.md)。

原参考：[Live2D Cubism SDK](https://www.live2d.com/en/download/cubism-sdk/download-web/)、[官方样例](https://www.live2d.com/en/download/sample-data/)。

*I am because we are.*
