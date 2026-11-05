# 实时只读游戏状态

仅支持本机已核验的《深空当铺》100-REV6、Steam AppID 4348910、Unity Mono managed 发行物。读取当前游戏进程；不读取存档，不注入、不暂停目标、不调用 Mono 或游戏函数，不提供写入、任意地址或任意进程工具。

`tools/build_core.sh`构建并把二进制部署到当前用户的`~/.local/lib/deepseek-ai-tuber/game-state/deepseek-game-state`，目录/文件为0700。仓库所在挂载的777权限不能作为生产程序身份通过检查。

后端依据现有认证游戏会话的Steam启动进程树选择唯一游戏进程，传入PID和启动代际；这些参数不进入模型工具输入。只接收：

```
deepseek-game-state snapshot --pid <游戏PID> --start-ticks <内核启动代际>
```

成功返回`source=live_process`、毫秒观测时间、`consistency=double_read`及固定`store`字段。失败返回`status=unavailable`且不带任何旧值。后台再校验会话未替换并剥离诊断信息；模型只接收净化状态。

- `cash`、`day`、租金/贷款剩余日数来自当前单例字段。
- `store_state`是发行物枚举原始值，操作结果仍需新画面核对。
- `shutter_button_locked`仅表示卷帘**按钮受锁定标记限制**，不表示卷帘已关闭。
- `client_present`仅表示`currentClientInstance`持有经类型核验的顾客容器引用，不能单独证明顾客可见、接待或成交。
- 菜单也可能保留单例；每轮仍需原画面观测，不能仅凭非空单例判定已进入柜台。

固定SHA的游戏程序集/Mono运行库、同UID、Steam身份、游戏映射、PID/启动代际、类token/名称/字段数量、父类字段归属、字段类型、单例vtable及前后双读均须匹配。程序集的当前内存原始映像每次完整核对SHA。缓存只保存同代定位信息，0700/0600本机权限，重新核验后才使用，不缓存状态。

冷定位两次流式扫描，各最多512MiB；总读量最多1GiB、单块最多1MiB、内部2秒预算。后端硬超时3秒，前后socket状态各0.4秒；独立RPC线程可以取消等待，扫描不阻塞聊天/急停队列。

此布局来自本机相同SHA运行库的`mono_class_get_name/image/type_token/fields`、`mono_field_get_name/offset`、`mono_class_vtable`和`mono_vtable_get_static_field_data`只读反汇编。只读取这些函数所访问的结构，**不执行这些函数**。新版本或权限不符时关闭读取，不猜偏移。

验证：`cargo test --offline --locked --manifest-path rust/game-state-reader/Cargo.toml`，并运行项目原有后端/生命周期回归。实机证据保存在仓库外的本机状态目录；测试通过不代表完整游戏或公开直播验收完成。
