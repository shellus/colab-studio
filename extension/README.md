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

## 参考来源与许可证

Colab 页面 Shadow DOM 交互、RPC 旁路观测（`GetUserInfo` / `CreateAssignment` / `GetAssignment` / `/api/colab/resources`）与安全释放思路参考并改写自开源项目：

- **liraelcelebrate-beep/colab-gpu-grabber**（https://github.com/liraelcelebrate-beep/colab-gpu-grabber）
- 原项目许可证：**MIT License**（Copyright (c) 2026 liraelcelebrate-beep）
