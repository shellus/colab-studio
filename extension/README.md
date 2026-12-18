# Colab Studio GPU Grabber

Chrome MV3 浏览器扩展（版本以 manifest.json 为准），用于常驻 WebSocket 连接 Colab Studio 服务端（`/api/grabber/ws`），在收到 `grab` 指令后按低频、透明可配置的规则在专用 Google Colab Notebook 标签页获取目标 GPU。

## 行为说明（与代码实际行为一致）

### 它会做
- 只操作配置指定的**专用 Notebook 标签页**。
- 收到 Colab Studio 指令后，按设定的操作间隔（默认 2–5 秒）选择档位并点击连接，等待 Colab 分配。
- 分到不可接受的卡（如 L4/T4）时，按用户设置**自动断开并删除该运行时**以节省算力点（若关闭自动删除，则只上报并暂停，在 Popup 等待用户决定保留或删除）。
- 抢到可接受的卡后**保持连接**并上报 `acquired`，交给 Colab Studio 接管。
- 遇到人机验证（reCAPTCHA 对话框/勾选框/挑战框或 Colab 确认弹窗）立刻暂停全部操作、发桌面通知并上报 `captcha`，等待人工处理后由用户或服务端触发恢复。

### 它不会做
- **不碰其它标签页**，也不碰账号下的其它运行时。
- **不主动调用 Colab 识别接口**，只被动读取页面自身状态与页面自己收到的网络响应来识别卡型。
- **不自动点击或绕过验证码**。
- **不在 Notebook 里执行任何代码**。
- 抢到可接受的卡并交给 Colab Studio 后**不会主动断开**（后续生命周期与停卡由 Colab Studio 管理）。
- 专用标签页已连接 GPU 运行时时，**不会执行「更改运行时类型」**（该操作会替换掉当前运行时），只上报 `already_connected`。

### 标签页与运行时的关系
- Colab 运行时独立存在于 Colab 服务端，**刷新或关闭专用 Notebook 标签页不会释放运行时**；只有在页面显式「断开并删除运行时」、调用停止接口或 Colab 空闲回收时才会释放。
- 因此重载扩展后可随时刷新专用标签页以注入新版 content script，即使 Colab Studio 正在使用该运行时也不受影响。

### 服务端指令边界与安全限制
- Colab Studio 仅能下达 `grab`（开始抢卡）、`cancel`（取消并在未接管时释放）、`adopted` / `adopt_failed`（接管结果确认）指令。
- 扩展本地安全限制（均可在选项页配置）与服务端下发参数冲突时，**以更保守者为准**，并在 Popup 中明确标出“按扩展限制执行”：
  - 总开关（默认开启，关闭后忽略 Colab Studio 抢卡指令）
  - 不可接受卡自动删除运行时（默认开启）
  - 允许自动打开专用标签页（默认开启）
  - 浏览器系统通知（默认开启：验证码 / 抢到卡 / 删除运行时）
  - 每小时尝试上限（默认 6 次）
  - 切档冷却范围（默认 180–240 秒，即 3–4 分钟）
  - 轮间最小间隔（默认 300 秒，即 5 分钟，附加 0–60 秒抖动）
  - 页面操作间隔范围（默认 2000–5000 毫秒，即 2–5 秒）

## 目录结构

```text
extension/
├── manifest.json      # Chrome MV3 清单（版本号唯一来源）
├── background.js      # Service Worker：WS 连接、指数退避、75s 无消息重连、alarms 保活、可配置限流与 200 条人话日志
├── page-bridge.js     # MAIN world：纯被动观测 Colab RPC、直读 kernel/endpoint 状态、显式指令下安全释放 VM
├── content.js         # ISOLATED world：仅响应专用 Notebook 标签页指令，操作间隔与验证码检测
├── options.html/js    # 选项页：「它会做 / 不会做」说明、关键行为配置、服务端与专用 Notebook 配置
├── popup.html/js      # Popup：「现在在做什么」步骤时间线、本次计划与限制对照、二次确认手动测试、200 条醒目日志
└── icons/             # 16 / 48 / 128 图标
```

协议规范见 [grabber-protocol.md](../docs/grabber-protocol.md)。

## 常态被动观测与取证（v1.3+）

除按需抢卡外，扩展还会常驻被动观测专用 Notebook 标签页的状态变化，并将事件经 `/api/grabber/ws` 回传服务端存档（管理员可在 `/admin?tab=timeline` 查看）：

- **只观测，不干预（默认）**：默认配置下绝不为保活模拟用户活动，绝不自动点击任何对话框按钮，也绝不强切浏览器窗口焦点。
- **可选：无活动断开自动重连（v1.4+，默认关闭，自担风险）**：仅当服务端 `config.yaml` 显式开启 `grabber.auto_reconnect_on_inactivity: true`、扩展总开关开启、且服务端仍处于托管运行态（`managed_active=true`，未停机）时，检测到 `inactivity_disconnect` 对话框后才会经短暂随机延迟点击“重新连接”，并核对是否回到原 VM（遇验证码立即停止、每小时次数上限、全程记录 `auto_reconnect_attempt` / `auto_reconnect_result`）。该选项可能违反 Google Colab 服务条款，默认关闭。
- **观测内容**：页面加载/重载、前后台可见性变化、运行时连接态变化（已连接/分配中/断开）、对话框出现与消失及其文本（将“无活动/仍在使用”提示独立识别为 `inactivity_prompt`，与 `captcha_prompt` 区分）。
- **取证与离线缓冲**：异常事件在标签页处于前台激活状态时附带 JPEG 截图（`captureVisibleTab`，Chrome MV3 要求在 `host_permissions` 中声明 `<all_urls>`，扩展脚本仍严格仅注入 `https://colab.research.google.com/*` 且只观测专用 Notebook 标签页），若处于后台则自动降级为无截图并记录原因；扩展离线期间事件暂存在 `chrome.storage.local`（最多 100 条），重连后批量补传并在收到服务端 `event_ack` 后清理。

## 参考来源与许可证

Colab 页面 Shadow DOM 交互、RPC 旁路观测（`GetUserInfo` / `CreateAssignment` / `GetAssignment` / `/api/colab/resources`）与安全释放思路参考并改写自开源项目：

- **liraelcelebrate-beep/colab-gpu-grabber**（https://github.com/liraelcelebrate-beep/colab-gpu-grabber）
- 原项目许可证：**MIT License**（Copyright (c) 2026 liraelcelebrate-beep）
