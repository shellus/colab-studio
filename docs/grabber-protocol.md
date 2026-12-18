# 浏览器抢卡扩展协议（Colab Studio ⇄ grabber 扩展）

Colab Studio 需要 GPU 时，由运行在 Colab 账号浏览器 Profile 里的扩展在 Colab 网页端申请运行时（“网页抢”），抢到后 Colab Studio 按现有 `adopt_best_web_gpu_session()` 接管会话（“程序用”）。

## 角色

- **Colab Studio 服务端**：WebSocket 端点 `/api/grabber/ws`，决定何时抢、要什么卡、何时停；抢到后负责接管与之后的整个生命周期（空闲停卡等）。
- **grabber 扩展**（Chrome MV3）：常驻连接 Colab Studio，收到指令后在指定 Notebook 标签页里操作“更改运行时类型 → 连接”，识别分配到的卡，降级时断开释放并重试，结果上报。扩展只负责“拿到卡”，不执行任何任务代码。
- 连接方向：扩展主动连 Colab Studio（`wss://<your-domain>/api/grabber/ws`）。Colab 运行时本身仍不回连 Colab Studio。

## 鉴权

浏览器 WebSocket 不能自定义请求头，连接建立后第一条消息必须是 `hello`，携带共享令牌（Colab Studio `config.yaml` 的 `grabber.token`，扩展在选项页保存，不写进源码）。令牌错误或 5 秒内未收到 `hello`，服务端关闭连接（close code 4401）。同一时刻只保留一个扩展连接，新连接到来时踢掉旧连接（close code 4409）。

## 消息（JSON，每条一个对象，`type` 必填）

扩展 → 服务端：

| type | 字段 | 说明 |
|---|---|---|
| `hello` | `token`, `version`, `account`（扩展所在 Google 账号邮箱，能读到就填）, `notebook_url`（当前配置） | 首条消息 |
| `status` | `request_id`, `state`, `gpu`（可空）, `attempt`, `detail` | 过程状态，`state` 取值见下 |
| `acquired` | `request_id`, `gpu` | 已连上目标档位的卡，等待服务端接管确认 |
| `error` | `request_id`（可空）, `detail` | 扩展内部错误 |
| `pong` | `ts` | 回应 `ping` |
| `page_event` | `event_id`, `event_type`, `severity`, `occurred_at`, `gpu`（可空）, `endpoint`（可空）, `conn_state`（可空）, `tab_visible`（可空）, `tab_active`（可空）, `summary`, `detail_text`, `screenshot_b64`（可选）, `screenshot_note`（可空）, `meta` | v1.3+ 常态被动观测单条上报 |
| `page_events_batch` | `events`（`page_event` 对象数组，单批最多 50 条） | v1.3+ 离线缓冲上线补传 |

`state`：`opening`（打开/定位 Notebook 标签页）、`selecting`（选择运行时类型）、`connecting`、`already_connected`（专用 Notebook 已连接 GPU 运行时，严禁执行“更改运行时类型”，直接上报由服务端走同名会话复用或网页接管）、`downgraded`（分到非目标卡，正在断开释放）、`waiting`（本轮未抢到，等待下一轮）、`captcha`（出现验证码/人机确认，已暂停，需人工处理）、`blocked`（登录失效、页面结构变化等无法继续；属于终止态，服务端立即结束本次 grab 等待并回到可重试路径）、`cancelled`。

服务端 → 扩展：

| type | 字段 | 说明 |
|---|---|---|
| `hello_ok` | `server_version` | 鉴权通过 |
| `grab` | `request_id`, `targets`（按优先级，如 `["H100","A100"]`）, `accept`（可接受的卡，如 `["H100","A100","G4"]`）, `select_order`（网页端实际点选的档位顺序，可用“高一档诱导降级”策略，如 `["H100","G4"]`）, `interval_s`（两轮之间间隔）, `max_minutes`, `notebook_url` | 开始抢卡；重复下发同一 `request_id` 视为幂等 |
| `adopted` | `request_id`, `gpu`, `endpoint` | 服务端已接管成功，扩展结束本次请求，保持标签页（不要断开运行时） |
| `adopt_failed` | `request_id`, `detail` | 服务端没找到可接管会话，扩展继续抢 |
| `cancel` | `request_id` | 停止抢卡；若已连上但服务端尚未接管，断开释放 |
| `ping` | `ts` | 心跳，30 秒一次；扩展 75 秒收不到任何消息即重连 |
| `event_ack` | `event_ids`（字符串数组） | 确认服务端已落盘的观测事件 ID，扩展据此清理本地离线缓冲 |
| `session_policy` | `auto_reconnect_on_inactivity`, `managed_active`, `managed_endpoint`, `managed_gpu`, `accept`, `max_attempts_per_hour` | v1.4+ 下发无活动断开自动重连策略与当前服务端托管会话状态（`hello_ok` 后及状态变更时主动推送） |

### 常态观测事件类型（只观测，不干预）

扩展 v1.3+ 常驻观测专用 Notebook 标签页（不限于抢卡期间），绝不自动点击“是否仍在使用 / 重新连接”等按钮或模拟用户活动：

- 扩展事件（`source="extension"`）：`ext_connected`、`ext_disconnected`、`tab_loaded`、`tab_visibility`、`conn_state_changed`、`inactivity_prompt`（断开前的“是否仍在使用”提示）、`inactivity_disconnect`（已因长时间无活动/空闲超时断开连接的对话框）、`auto_reconnect_attempt`、`auto_reconnect_result`、`captcha_prompt`、`dialog_shown`、`dialog_dismissed`。
- 服务端事件（`source="server"`）：`session_adopted`、`session_started`、`session_stopped`、`session_lost`、`kernel_disconnected`、`keepalive_failed`。
- 无活动断开自动重连（`grabber.auto_reconnect_on_inactivity`，默认关闭）：仅当服务端开启开关且 `managed_active=true`（服务端未主动停机）时，扩展在检测到 `inactivity_disconnect` 对话框后经短暂随机延迟单次点击“重新连接”，并核对是否回到原 `managed_endpoint`（失败最多退避重试 1 次，每小时上限 6 次，遇验证码立即停止）。此行为可能违反 Google Colab 服务条款，默认关闭、风险由使用者自担。
- 异常事件在标签页处于激活可见状态时通过 `captureVisibleTab` 附带 JPEG 截图；若不在前台，不强切焦点，降级为无截图并在 `screenshot_note` 记录原因。
- 旧版扩展（不发送 `page_event`、忽略 `event_ack`）完全向后兼容。

## 关键约定

- 分到 `accept` 以外的卡（如 L4/T4）必须立即“断开连接并删除运行时”，避免白扣算力，并上报 `downgraded`。
- 扩展只操作 `notebook_url` 指向的专用 Notebook 标签页，不触碰用户其它标签页与运行时。
- 抢卡节奏低频（默认 `interval_s` ≥ 60），遇到验证码立即暂停上报 `captcha`，不自动绕过。
- 扩展断线重连后重新 `hello`，服务端若有进行中的抢卡请求会重新下发 `grab`。
- 扩展离线时，Colab Studio 回退到现有 CLI 申请卡流程。
