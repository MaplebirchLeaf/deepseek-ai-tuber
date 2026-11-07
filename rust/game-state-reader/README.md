# 实时只读游戏状态

仅支持本机已核验的《深空当铺》100-REV12、Steam AppID 4348910、Unity Mono managed 发行物。读取当前游戏进程；不读取存档，不注入、不暂停目标、不调用 Mono 或游戏函数，不提供写入、任意地址或任意进程工具。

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

2026-11-07 随官方更新适配的唯一当前版本：`Assembly-CSharp.dll` 为 4,752,136 字节，SHA-256 `d9abc029f6b390619c31175df5735901aec6dc071c35c50ce5b3fdf92e3ede46`；Mono运行库仍为原固定SHA。静态元数据确认 PlayerStore=`0x0200017b`/234字段、StoreStation=`0x02000186`/11字段、TutorialUIManager=`0x02000296`/42字段、StoreClientInstance=`0x020001b0`。字段偏移继续取经类型和所属类验证的MonoField，未新增猜测偏移或放宽读取限制。独立候选一次只读实机双读确认第三天现金418；这不等于新版本全部玩法或输入行为已验收。核心经验使用新版本桶，REV6旧记录保留且不混入当前规划。

同版只读经营累计值：从当前 `PlayerStore.runStats` 引用读取 `RunStats`（`0x0200017c`，68字段）的 `stockSpent`、`itemsSold`、`totalSales`，在 `store` 中分别输出 `stock_spent`、`items_sold`、`total_sales`。三项均为非负实例 `Int32`，与原九项一起双读；对象及vtable、当前图像和前后引用都须验证。空引用或不匹配时整份快照不可用，不创建对象、不补零、不返回部分统计。缓存必须包含四个已认证类型；原三类型缓存失效后按原预算重新发现。

语义来自同版 `RunStats.OnItemBought(0x0600188d)` / `OnItemSold(0x0600188c)`：`stock_spent` 为普通正价进货累计支出（不含 Dr. Jackson 专用支路）；`total_sales` 为计入统计的正价销售收入，`items_sold` 每次该销售调用加一（不是堆叠商品数量）。零价或特殊许可交易不一定计入。这些是整场经营累计值，其变化不能单独证明某次鼠标输入或某件商品成交；必须结合下一轮新画面和现金、所有权变化核对。

当前顾客的最小原始投影：`client_intent` 为 `0..16` 的 `StoreClient.ClientIntent` 枚举整数，`client_dismissable` 为该顾客的 `dismissable` 布尔标记；没有当前顾客时两项同时为 `null`，不补零或假值。`1=BUY` 指顾客买、玩家卖，`2=SELL` 指顾客卖、玩家买，`3=SELLNBUY`，`4=INSPECTION`，`5=DIALOGUE`；其余名称来自同版枚举常量表。对话意图不要求商品交易，但意图本身不识别具体NPC、剩余库存或任务完成。可遣散标记也不豁免店铃锁定、逮捕或枪战等限制。

该路径新增认证 `StoreClientInstance`（`0x020001b0`/2字段）和 `StoreClient`（`0x020001ae`/127字段）：`currentClientInstance → storeClient → clientIntent/dismissable`。类型名及新增字段名使用当前固定SHA的精确 `#Strings` 元数据行文件锚，实例字段偏移仍取经所属类与类型验证的 MonoField；不读标识字符串或业务完成字段。两层对象及vtable、同图像类型、全部14项双读与前后引用检查共同通过才返回。缓存由四类改为六类，旧缓存重新发现；主程序、读取预算及权限未改。
