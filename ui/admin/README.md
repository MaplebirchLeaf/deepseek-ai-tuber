# TS 管理界面

浏览器仅调用同源 Go `/api`；Python 管理能力和原主播核心通过 Go 接入，前端不直接读取配置文件、创建模型或播放语音。

- `src/state.ts`：版本化配置草稿、未知字段保留、独立的新密钥草稿。
- `src/api.ts`：同源请求、操作员头、错误与超时，不自动重试写请求。
- `src/forms.ts`、`src/dom.ts`：可访问的控件与有限状态。
- `src/views/`：总览/聊天、人设与配置、声音与画面、音乐游戏、记忆、运维。
- `src/app.ts`：导航、保存、冲突与未保存保护、可见页面的状态刷新。
- `assets/`：已生成的运行文件，Go 运行时不要求 Bun；不要直接修改。

入口 `index.html` 明确加载 `assets/admin.js` 和 `admin.css`，Go 仅托管这个入口及其 `assets/`。源码与生成文件各保留一份：它们承担编辑和浏览器运行两种职责，不是两套后台。TS 检查同时拒绝未使用的局部声明、参数和导入，页面只获取实际需要的 Context 接口。

```bash
~/.bun/bin/bun tools/build_admin.mjs
~/.bun/bin/bun tools/build_admin.mjs --check
tsc --project ui/admin/tsconfig.json --noEmit
node --test tests/js/admin*.test.cjs
```

Node 22.18+ 的类型擦除用于状态与 DOM 辅助函数回归；API 和构建回归复用项目已有 Bun。没有增加 npm 运行依赖。

保存使用服务器修订号，409 时保留本地草稿。切换页面保留配置草稿；无效高级 JSON 会阻止离开编辑页，快捷回答 JSON 的无效文本按角色暂存并阻止保存。新输入的 Key 单独留在内存，只在保存请求中合并，不会因进入高级配置而自动明文出现；保存后清除这份临时值。页面不使用 localStorage 保存人设、密钥或聊天。

高风险清理必须先取得服务端预览令牌，再由用户确认。记忆包恢复只写全新目录，不替换运行配置。OpenFilm 启动地址只用于新窗口，不写进结果面板或日志。

语音试听走原复读/播放队列。角色画面默认以链接打开，只有主动点击“在此显示横屏预览”才增加嵌入模型视图，关闭预览会销毁 iframe。DSH、真实游戏、QQ 和社区自主活动不显示为已经接入。
