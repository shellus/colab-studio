// Colab Studio GPU Grabber - MV3 Service Worker (background.js)
// Transparent, configurable, human-paced Colab GPU grabber implementing grabber-protocol.md.

const EXT_VERSION = chrome.runtime.getManifest().version;
const HEARTBEAT_TIMEOUT_MS = 75000;
const KEEPALIVE_ALARM = "imgen_keepalive";
const RECONNECT_ALARM = "imgen_ws_reconnect";
const NEXT_STEP_ALARM = "imgen_grab_next_step";
const MAX_LOGS = 200;
const MAX_PENDING_EVENTS = 100;
const MAX_PENDING_SCREENSHOTS = 15;
const SCREENSHOT_COOLDOWN_MS = 10000;
const HOUR_MS = 3600 * 1000;

const DEFAULT_SETTINGS = {
  serverUrl: "",
  token: "",
  notebookUrl: "",
  detectedAccount: "",
  enabled: true,
  autoDeleteDowngraded: true,
  maxAttemptsPerHour: 6,
  tierSwitchMinS: 180,
  tierSwitchMaxS: 240,
  roundIntervalMinS: 300,
  actionDelayMinMs: 2000,
  actionDelayMaxMs: 5000,
  autoOpenTab: true,
  enableNotifications: true,
};

let ws = null;
let wsState = "disconnected"; // disconnected | connecting | connected | authenticated
let wsError = "";
let serverVersion = "";
let lastMessageAt = 0;
let reconnectAttempt = 0;

let config = { ...DEFAULT_SETTINGS };
let activeJob = null;
let stepRunning = false;
let lastResult = null;
let logs = [];
let attemptTimestamps = [];
let pendingEvents = [];
let lastScreenshotAt = 0;
let serverPolicy = {
  auto_reconnect_on_inactivity: false,
  managed_active: false,
  managed_endpoint: null,
  managed_gpu: null,
  accept: ["H100", "A100", "G4"],
  max_attempts_per_hour: 6,
};
let autoReconnectTimestamps = [];
let autoReconnectInFlight = false;
let lastAutoReconnectAt = 0;

function hhmmNow() {
  return new Date().toTimeString().slice(0, 5);
}

function addLog(text, level = "info") {
  const entry = {
    ts: Date.now(),
    time: hhmmNow(),
    level, // info | warn | destructive | success
    text,
  };
  logs.unshift(entry);
  if (logs.length > MAX_LOGS) logs.length = MAX_LOGS;
  console.log(`[imgen-grabber][${level}]`, text);
  try {
    chrome.storage.local.set({ __logs: logs });
  } catch {}
  persistRuntimeState();
}

function maybeNotify(title, message) {
  if (!config.enableNotifications) return;
  try {
    chrome.notifications.create(`imgen-${Date.now()}`, {
      type: "basic",
      iconUrl: "icons/icon128.png",
      title,
      message,
    });
  } catch {}
}

function withJitter(baseSec, maxExtraSec = 60) {
  const jitter = Math.floor(Math.random() * Math.max(1, maxExtraSec));
  return Math.max(15, Math.round(baseSec) + jitter);
}

function randomBetween(minSec, maxSec) {
  const lo = Math.max(10, Math.round(minSec));
  const hi = Math.max(lo, Math.round(maxSec));
  return Math.floor(lo + Math.random() * Math.max(1, hi - lo));
}

function pruneAttemptHistory(now = Date.now()) {
  attemptTimestamps = attemptTimestamps.filter((ts) => now - ts < HOUR_MS);
}

async function loadStateFromStorage() {
  const data = await chrome.storage.local.get([
    ...Object.keys(DEFAULT_SETTINGS),
    "__attemptTimestamps",
    "__logs",
    "__pendingEvents",
  ]);
  config = {
    ...DEFAULT_SETTINGS,
    serverUrl: String(data.serverUrl || "").trim(),
    token: String(data.token || "").trim(),
    notebookUrl: String(data.notebookUrl || "").trim(),
    detectedAccount: String(data.detectedAccount || "").trim(),
    enabled: data.enabled !== undefined ? Boolean(data.enabled) : DEFAULT_SETTINGS.enabled,
    autoDeleteDowngraded:
      data.autoDeleteDowngraded !== undefined ? Boolean(data.autoDeleteDowngraded) : DEFAULT_SETTINGS.autoDeleteDowngraded,
    maxAttemptsPerHour: Math.max(1, Math.min(30, Number(data.maxAttemptsPerHour || DEFAULT_SETTINGS.maxAttemptsPerHour))),
    tierSwitchMinS: Math.max(60, Number(data.tierSwitchMinS || DEFAULT_SETTINGS.tierSwitchMinS)),
    tierSwitchMaxS: Math.max(60, Number(data.tierSwitchMaxS || DEFAULT_SETTINGS.tierSwitchMaxS)),
    roundIntervalMinS: Math.max(60, Number(data.roundIntervalMinS || DEFAULT_SETTINGS.roundIntervalMinS)),
    actionDelayMinMs: Math.max(1000, Number(data.actionDelayMinMs || DEFAULT_SETTINGS.actionDelayMinMs)),
    actionDelayMaxMs: Math.max(1000, Number(data.actionDelayMaxMs || DEFAULT_SETTINGS.actionDelayMaxMs)),
    autoOpenTab: data.autoOpenTab !== undefined ? Boolean(data.autoOpenTab) : DEFAULT_SETTINGS.autoOpenTab,
    enableNotifications:
      data.enableNotifications !== undefined ? Boolean(data.enableNotifications) : DEFAULT_SETTINGS.enableNotifications,
  };
  if (config.tierSwitchMaxS < config.tierSwitchMinS) config.tierSwitchMaxS = config.tierSwitchMinS;
  if (config.actionDelayMaxMs < config.actionDelayMinMs) config.actionDelayMaxMs = config.actionDelayMinMs;

  attemptTimestamps = Array.isArray(data.__attemptTimestamps) ? data.__attemptTimestamps : [];
  pruneAttemptHistory();
  if (Array.isArray(data.__logs) && logs.length === 0) {
    logs = data.__logs.slice(0, MAX_LOGS);
  }
  if (Array.isArray(data.__pendingEvents) && pendingEvents.length === 0) {
    pendingEvents = data.__pendingEvents.slice(-MAX_PENDING_EVENTS);
  }
}

async function recordAttemptTimestamp() {
  pruneAttemptHistory();
  attemptTimestamps.push(Date.now());
  await chrome.storage.local.set({ __attemptTimestamps: attemptTimestamps });
}

function msUntilHourlySlot(now = Date.now()) {
  pruneAttemptHistory(now);
  if (attemptTimestamps.length < config.maxAttemptsPerHour) return 0;
  const oldest = Math.min(...attemptTimestamps);
  return Math.max(30000, oldest + HOUR_MS - now + 15000);
}

function persistRuntimeState() {
  try {
    pruneAttemptHistory();
    chrome.storage.local.set({
      __runtimeState: {
        version: EXT_VERSION,
        wsState,
        wsError,
        serverVersion,
        serverPolicy,
        lastMessageAt,
        detectedAccount: config.detectedAccount,
        attemptsLastHour: attemptTimestamps.length,
        settings: {
          serverUrl: config.serverUrl,
          hasToken: Boolean(config.token),
          notebookUrl: config.notebookUrl,
          enabled: config.enabled,
          autoDeleteDowngraded: config.autoDeleteDowngraded,
          maxAttemptsPerHour: config.maxAttemptsPerHour,
          tierSwitchMinS: config.tierSwitchMinS,
          tierSwitchMaxS: config.tierSwitchMaxS,
          roundIntervalMinS: config.roundIntervalMinS,
          actionDelayMinMs: config.actionDelayMinMs,
          actionDelayMaxMs: config.actionDelayMaxMs,
          autoOpenTab: config.autoOpenTab,
          enableNotifications: config.enableNotifications,
        },
        activeJob: activeJob
          ? {
              request_id: activeJob.request_id,
              manual: activeJob.manual,
              state: activeJob.state,
              gpu: activeJob.gpu,
              attempt: activeJob.attempt,
              round: activeJob.round,
              tierIndex: activeJob.tierIndex,
              currentTier: activeJob.currentTier,
              nextTier: activeJob.nextTier,
              detail: activeJob.detail,
              targets: activeJob.targets,
              accept: activeJob.accept,
              select_order: activeJob.select_order,
              interval_s: activeJob.interval_s,
              max_minutes: activeJob.max_minutes,
              notebook_url: activeJob.notebook_url,
              serverPlan: activeJob.serverPlan,
              effectivePlan: activeJob.effectivePlan,
              waitingAdopt: activeJob.waitingAdopt,
              pausedForCaptcha: activeJob.pausedForCaptcha,
              pausedForDowngradeDecision: activeJob.pausedForDowngradeDecision,
              pauseReason: activeJob.pauseReason,
              pauseUserAction: activeJob.pauseUserAction,
              stepStartedAt: activeJob.stepStartedAt,
              nextStepAt: activeJob.nextStepAt,
              started_at: activeJob.started_at,
            }
          : null,
        lastResult,
        logs: logs.slice(0, MAX_LOGS),
        updatedAt: Date.now(),
      },
    });
  } catch {}
}

function normalizeModel(raw) {
  if (!raw) return "";
  const s = String(raw).trim();
  if (/H100/i.test(s)) return "H100";
  if (/\bG4\b|RTX\s*PRO\s*6000/i.test(s)) return "G4";
  if (/A100/i.test(s)) return "A100";
  if (/\bL4\b/i.test(s)) return "L4";
  if (/\bT4\b/i.test(s)) return "T4";
  if (/V100/i.test(s)) return "V100";
  if (/P100/i.test(s)) return "P100";
  if (/CPU/i.test(s)) return "CPU";
  return s.toUpperCase();
}

function isAcceptedGpu(gpu, acceptList) {
  const norm = normalizeModel(gpu);
  if (!norm || norm === "UNKNOWN" || norm === "GPU_UNKNOWN") return false;
  return acceptList.some((a) => normalizeModel(a) === norm);
}

// ---------------- WebSocket Management ----------------

function sendWs(obj) {
  if (!ws || ws.readyState !== WebSocket.OPEN) return false;
  try {
    ws.send(JSON.stringify(obj));
    return true;
  } catch (e) {
    addLog(`向服务端发送消息失败（${e?.message || e}）`, "warn");
    return false;
  }
}

function reportStatus(job, state, detail = "", gpu = undefined) {
  if (!job) return;
  if (job.state !== state) {
    job.stepStartedAt = Date.now();
  }
  job.state = state;
  job.detail = detail;
  if (gpu !== undefined) job.gpu = gpu;
  persistRuntimeState();
  if (!job.manual) {
    sendWs({
      type: "status",
      request_id: job.request_id,
      state,
      gpu: job.gpu || null,
      attempt: job.attempt,
      detail,
    });
  }
}

function reportError(requestId, detail) {
  addLog(`发生内部错误：${detail}`, "warn");
  sendWs({
    type: "error",
    request_id: requestId || null,
    detail,
  });
}

function scheduleReconnect(minDelayMs = 0) {
  chrome.alarms.clear(RECONNECT_ALARM);
  if (!config.serverUrl || !config.token) return;
  const exp = Math.min(60000, 1000 * Math.pow(2, Math.min(reconnectAttempt, 6)));
  const jitter = Math.floor(Math.random() * 1000);
  const delayMs = Math.max(minDelayMs, exp + jitter);
  reconnectAttempt += 1;
  addLog(`与 Colab Studio 断开，将在 ${Math.round(delayMs / 1000)} 秒后重试连接`, "warn");
  chrome.alarms.create(RECONNECT_ALARM, { when: Date.now() + delayMs });
}

function disconnectWs(reason = "manual") {
  chrome.alarms.clear(RECONNECT_ALARM);
  if (ws) {
    const old = ws;
    ws = null;
    try {
      old.onopen = null;
      old.onmessage = null;
      old.onerror = null;
      old.onclose = null;
      old.close(1000, reason);
    } catch {}
  }
  wsState = "disconnected";
  serverVersion = "";
  persistRuntimeState();
}

async function connectWs() {
  await loadStateFromStorage();
  if (!config.serverUrl || !config.token) {
    wsState = "disconnected";
    wsError = "尚未配置服务端地址或共享令牌（请在选项页填写）";
    persistRuntimeState();
    return;
  }
  if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) {
    return;
  }

  wsState = "connecting";
  wsError = "";
  persistRuntimeState();
  addLog(`正在连接 Colab Studio 服务端（${config.serverUrl}）`, "info");

  try {
    const sock = new WebSocket(config.serverUrl);
    ws = sock;

    sock.onopen = () => {
      if (ws !== sock) return;
      wsState = "connected";
      wsError = "";
      reconnectAttempt = 0;
      lastMessageAt = Date.now();
      sendWs({
        type: "hello",
        token: config.token,
        version: EXT_VERSION,
        account: config.detectedAccount || "",
        notebook_url: config.notebookUrl || "",
      });
      persistRuntimeState();
    };

    sock.onmessage = (ev) => {
      if (ws !== sock) return;
      lastMessageAt = Date.now();
      let msg = null;
      try {
        msg = JSON.parse(String(ev.data || ""));
      } catch {
        return;
      }
      if (!msg || typeof msg.type !== "string") return;
      handleServerMessage(msg);
    };

    sock.onerror = () => {
      if (ws !== sock) return;
      wsError = "WebSocket 连接异常";
      persistRuntimeState();
    };

    sock.onclose = (ev) => {
      if (ws !== sock) return;
      ws = null;
      wsState = "disconnected";
      serverVersion = "";
      if (ev.code === 4401) {
        wsError = "鉴权失败 (4401)，请检查选项页中的共享令牌";
        addLog("连接 Colab Studio 被拒：共享令牌无效 (4401)", "warn");
        persistRuntimeState();
        scheduleReconnect(30000);
        return;
      }
      if (ev.code === 4409) {
        wsError = "被新的扩展连接顶替 (4409)";
        addLog("旧连接被新连接顶替 (4409)", "warn");
        persistRuntimeState();
        scheduleReconnect(10000);
        return;
      }
      wsError = `连接已断开 (code=${ev.code})`;
      persistRuntimeState();
      scheduleReconnect();
    };
  } catch (e) {
    ws = null;
    wsState = "disconnected";
    wsError = e?.message || String(e);
    addLog(`无法建立连接：${wsError}`, "warn");
    persistRuntimeState();
    scheduleReconnect();
  }
}

function handleServerMessage(msg) {
  switch (msg.type) {
    case "hello_ok":
      wsState = "authenticated";
      serverVersion = String(msg.server_version || "");
      wsError = "";
      if (msg.session_policy && typeof msg.session_policy === "object") {
        handleSessionPolicy(msg.session_policy);
      }
      addLog(`已连上 Colab Studio 服务端（版本 ${serverVersion || "未知"}），进入待命`, "success");
      persistRuntimeState();
      flushPendingEvents();
      break;
    case "ping":
      sendWs({ type: "pong", ts: msg.ts });
      break;
    case "event_ack":
      handleEventAck(msg);
      break;
    case "session_policy":
      handleSessionPolicy(msg);
      break;
    case "grab":
      handleGrabCommand(msg);
      break;
    case "adopted":
      handleAdopted(msg);
      break;
    case "adopt_failed":
      handleAdoptFailed(msg);
      break;
    case "cancel":
      handleCancel(msg);
      break;
    default:
      addLog(`收到未识别的服务端指令：${msg.type}`, "warn");
  }
}

// ---------------- Dedicated Notebook Tab Helpers ----------------

function extractDriveId(url) {
  if (!url) return "";
  const m = String(url).match(/\/drive\/([a-zA-Z0-9_-]+)/);
  return m ? m[1] : "";
}

function stripHashAndQuery(url) {
  try {
    const u = new URL(url);
    return `${u.origin}${u.pathname}`;
  } catch {
    return String(url || "").split("#")[0].split("?")[0];
  }
}

function isSameNotebookUrl(tabUrl, targetUrl) {
  if (!tabUrl || !targetUrl) return false;
  const idA = extractDriveId(tabUrl);
  const idB = extractDriveId(targetUrl);
  if (idA && idB) return idA === idB;
  return stripHashAndQuery(tabUrl) === stripHashAndQuery(targetUrl);
}

function sendTabMessage(tabId, action, payload = {}) {
  return new Promise((resolve) => {
    try {
      chrome.tabs.sendMessage(tabId, { target: "imgen-grabber-content", action, ...payload }, (resp) => {
        if (chrome.runtime.lastError) {
          resolve({ ok: false, error: chrome.runtime.lastError.message });
        } else {
          resolve(resp || { ok: false, error: "empty_tab_response" });
        }
      });
    } catch (e) {
      resolve({ ok: false, error: e?.message || String(e) });
    }
  });
}

async function waitForTabReady(tabId, timeoutMs = 45000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    const ping = await sendTabMessage(tabId, "ping");
    if (ping && ping.ok) {
      if (ping.account && ping.account !== config.detectedAccount) {
        config.detectedAccount = ping.account;
        chrome.storage.local.set({ detectedAccount: ping.account });
      }
      if (ping.loggedOut) return { ok: false, kind: "blocked", detail: "Colab 登录已失效，请重新登录 Google 账号" };
      if (ping.blocker?.kind === "captcha" || ping.blocker?.kind === "inactivity") {
        return { ok: false, kind: "captcha", detail: ping.blocker.text };
      }
      if (ping.ready) return { ok: true, ping };
    }
    await new Promise((r) => setTimeout(r, 1500));
  }
  return { ok: false, kind: "blocked", detail: "等待专用 Notebook 页面就绪超时（若刚重载扩展，请刷新一次专用标签页）" };
}

async function ensureDedicatedTab(notebookUrl, { allowAutoOpen = config.autoOpenTab } = {}) {
  if (!notebookUrl) {
    return { ok: false, kind: "blocked", detail: "未配置专用 Notebook URL，请先在选项页设置" };
  }
  const tabs = await chrome.tabs.query({ url: "https://colab.research.google.com/*" });
  let targetTab = tabs.find((t) => isSameNotebookUrl(t.url, notebookUrl));

  if (!targetTab) {
    if (!allowAutoOpen) {
      return {
        ok: false,
        kind: "tab_not_open",
        detail: "专用 Notebook 标签页未打开，且你已关闭“允许自动打开标签页”",
      };
    }
    addLog("自动打开专用 Notebook 标签页", "info");
    targetTab = await chrome.tabs.create({ url: notebookUrl, active: true });
  } else {
    try {
      await chrome.tabs.update(targetTab.id, { active: true });
    } catch {}
  }

  const ready = await waitForTabReady(targetTab.id, 45000);
  if (!ready.ok) return ready;
  return { ok: true, tabId: targetTab.id, ping: ready.ping };
}

// ---------------- Grab State Machine ----------------

function scheduleNextStep(job, delaySec, reason = "") {
  chrome.alarms.clear(NEXT_STEP_ALARM);
  if (!job || job.cancelled || job.pausedForCaptcha || job.pausedForDowngradeDecision || job.waitingAdopt) return;
  const ms = Math.max(15, Math.round(delaySec)) * 1000;
  job.nextStepAt = Date.now() + ms;
  addLog(`${reason ? reason + "，" : ""}等待 ${Math.round(ms / 1000)} 秒后继续`, "info");
  persistRuntimeState();
  chrome.alarms.create(NEXT_STEP_ALARM, { when: job.nextStepAt });
}

function pauseForCaptcha(job, detail) {
  chrome.alarms.clear(NEXT_STEP_ALARM);
  job.pausedForCaptcha = true;
  job.pauseReason = "captcha";
  job.pauseUserAction = "请切到专用 Notebook 标签页手动完成人机验证，完成后点击下方“我已完成验证，继续”按钮。";
  job.nextStepAt = 0;
  addLog(`遇到人机验证，已立即暂停全部操作（${detail}）`, "warn");
  maybeNotify("Colab Studio 抢卡已暂停：需要人机验证", "Colab 出现人机验证，请手动处理后再继续。");
  reportStatus(job, "captcha", detail, job.gpu);
}

async function resumeFromCaptcha(source = "manual") {
  const job = activeJob;
  if (!job || !job.pausedForCaptcha) return { ok: false, error: "当前没有因验证码暂停的任务" };

  if (job.tabId) {
    const ping = await sendTabMessage(job.tabId, "ping");
    if (ping?.ok && (ping.blocker?.kind === "captcha" || ping.blocker?.kind === "inactivity")) {
      addLog(`复检发现页面仍有人机验证，继续保持暂停`, "warn");
      reportStatus(job, "captcha", ping.blocker.text, job.gpu);
      return { ok: false, error: "页面上仍有验证码未完成，请先在 Colab 页面完成验证" };
    }
  }

  job.pausedForCaptcha = false;
  job.pauseReason = "";
  job.pauseUserAction = "";
  addLog(`确认人机验证已处理（来源：${source === "popup" ? "手动恢复" : "服务端重发"}），即将继续`, "info");
  reportStatus(job, "waiting", "验证码已处理，准备继续", job.gpu);
  scheduleNextStep(job, randomBetween(10, 20), "验证后缓冲");
  return { ok: true };
}

async function handleGrabCommand(msg) {
  await loadStateFromStorage();
  const reqId = String(msg.request_id || "");
  if (!reqId) {
    reportError(null, "grab 指令缺少 request_id");
    return;
  }

  // Respect master switch for server-initiated grab requests
  if (!msg.manual && !config.enabled) {
    addLog(`收到 Colab Studio 抢卡指令（${reqId}），但总开关已关闭，已忽略`, "warn");
    sendWs({
      type: "status",
      request_id: reqId,
      state: "cancelled",
      gpu: null,
      attempt: 0,
      detail: "用户已关闭扩展总开关，忽略本次抢卡指令",
    });
    return;
  }

  // Idempotent if same request_id is already active
  if (activeJob && !activeJob.cancelled && activeJob.request_id === reqId) {
    if (activeJob.pausedForCaptcha) {
      addLog(`收到同一抢卡指令（${reqId}），检查验证码是否已人工完成`, "info");
      await resumeFromCaptcha("server_grab");
      return;
    }
    if (activeJob.waitingAdopt && activeJob.gpu) {
      sendWs({ type: "acquired", request_id: reqId, gpu: activeJob.gpu });
    } else {
      reportStatus(activeJob, activeJob.state, activeJob.detail, activeJob.gpu);
    }
    return;
  }

  if (activeJob) {
    activeJob.cancelled = true;
    chrome.alarms.clear(NEXT_STEP_ALARM);
  }

  const targets = Array.isArray(msg.targets) && msg.targets.length ? msg.targets.map(normalizeModel) : ["H100", "A100"];
  const accept = Array.isArray(msg.accept) && msg.accept.length ? msg.accept.map(normalizeModel) : targets;
  const selectOrder =
    Array.isArray(msg.select_order) && msg.select_order.length ? msg.select_order.map(normalizeModel) : targets;
  const serverIntervalS = Number(msg.interval_s || config.roundIntervalMinS);
  const effectiveIntervalS = Math.max(config.roundIntervalMinS, serverIntervalS);
  const policyAdjusted = serverIntervalS < config.roundIntervalMinS;
  const maxMinutes = Math.max(5, Number(msg.max_minutes || 40));
  const notebookUrl = (msg.notebook_url || config.notebookUrl || "").trim();

  activeJob = {
    request_id: reqId,
    manual: Boolean(msg.manual),
    targets,
    accept,
    select_order: selectOrder,
    interval_s: effectiveIntervalS,
    max_minutes: maxMinutes,
    max_rounds: Number(msg.max_rounds || 0),
    notebook_url: notebookUrl,
    serverPlan: {
      targets,
      accept,
      select_order: selectOrder,
      interval_s: serverIntervalS,
      max_minutes: maxMinutes,
    },
    effectivePlan: {
      interval_s: effectiveIntervalS,
      tierSwitchMinS: config.tierSwitchMinS,
      tierSwitchMaxS: config.tierSwitchMaxS,
      maxAttemptsPerHour: config.maxAttemptsPerHour,
      actionDelayMinMs: config.actionDelayMinMs,
      actionDelayMaxMs: config.actionDelayMaxMs,
      autoDeleteDowngraded: config.autoDeleteDowngraded,
      policyAdjusted,
      adjustmentNote: policyAdjusted
        ? `Colab Studio 要求轮间间隔 ${serverIntervalS} 秒，按扩展限制 ${effectiveIntervalS} 秒执行`
        : "",
    },
    started_at: Date.now(),
    stepStartedAt: Date.now(),
    attempt: 0,
    round: 1,
    tierIndex: 0,
    currentTier: selectOrder[0] || targets[0] || "H100",
    nextTier: selectOrder[1] || "",
    state: "opening",
    gpu: null,
    detail: "收到抢卡计划，准备定位专用 Notebook",
    tabId: null,
    cancelled: false,
    waitingAdopt: false,
    pausedForCaptcha: false,
    pausedForDowngradeDecision: false,
    pauseReason: "",
    pauseUserAction: "",
    nextStepAt: 0,
  };

  addLog(
    `${activeJob.manual ? "手动发起抢卡测试" : "收到 Colab Studio 抢卡指令"}：按 ${selectOrder.join(" → ")} 点选，可接受 ${accept.join("/")}，最长 ${maxMinutes} 分钟${
      policyAdjusted ? `（轮间间隔按扩展限制 ${effectiveIntervalS}s 执行）` : ""
    }`,
    "info"
  );
  persistRuntimeState();
  runGrabStep();
}

function handleAdopted(msg) {
  const reqId = String(msg.request_id || "");
  if (!activeJob || activeJob.request_id !== reqId) return;
  const gpu = msg.gpu || activeJob.gpu;
  addLog(`Colab Studio 已接管成功（${gpu}，会话 ${msg.endpoint || "已确认"}），扩展保持标签页不断开`, "success");
  chrome.alarms.clear(NEXT_STEP_ALARM);
  lastResult = {
    request_id: reqId,
    outcome: "adopted",
    gpu,
    endpoint: msg.endpoint || "",
    at: Date.now(),
  };
  activeJob = null;
  persistRuntimeState();
}

function handleAdoptFailed(msg) {
  const reqId = String(msg.request_id || "");
  if (!activeJob || activeJob.request_id !== reqId) return;
  addLog(`Colab Studio 暂未接管到会话（${msg.detail || "重试中"}），冷却后继续检查`, "warn");
  activeJob.waitingAdopt = false;
  reportStatus(activeJob, "waiting", `接管未成功：${msg.detail || "等待重试"}`, activeJob.gpu);
  scheduleNextStep(activeJob, withJitter(Math.max(60, activeJob.interval_s / 2), 30), "接管失败冷却");
}

async function handleCancel(msg) {
  const reqId = String(msg.request_id || "");
  if (!activeJob) return;
  if (reqId && activeJob.request_id !== reqId) return;
  await stopActiveJob({ reason: "收到 Colab Studio 取消指令", releaseIfConnected: true });
}

async function stopActiveJob({ reason = "已手动停止", releaseIfConnected = true } = {}) {
  const job = activeJob;
  chrome.alarms.clear(NEXT_STEP_ALARM);
  if (!job) return { ok: true };

  job.cancelled = true;
  job.nextStepAt = 0;

  if (job.tabId) {
    try {
      await sendTabMessage(job.tabId, "abort_connecting");
    } catch {}
  }

  if (releaseIfConnected && job.tabId) {
    try {
      const ping = await sendTabMessage(job.tabId, "ping");
      if (ping?.ok && ping.connState === "connected") {
        const curGpu = normalizeModel(ping.gpu || job.gpu || "未知卡");
        const rel = await sendTabMessage(job.tabId, "disconnect_and_delete", { force: true });
        if (rel?.ok) {
          addLog(`删除了运行时（${reason}，释放尚未接管的 ${curGpu}）`, "destructive");
          maybeNotify("Colab Studio 已删除运行时", `因${reason}，已断开并删除未接管的 ${curGpu} 运行时。`);
        } else {
          addLog(`尝试释放未接管运行时失败：${rel?.detail || rel?.error || "未知原因"}`, "warn");
        }
      }
    } catch (e) {
      addLog(`取消释放时出错：${e?.message || e}`, "warn");
    }
  } else {
    addLog(`已停止抢卡（${reason}）`, "info");
  }

  reportStatus(job, "cancelled", reason, null);
  lastResult = {
    request_id: job.request_id,
    outcome: "cancelled",
    detail: reason,
    at: Date.now(),
  };
  activeJob = null;
  persistRuntimeState();
  return { ok: true };
}

function advanceTierAndSchedule(job, reasonPrefix = "") {
  job.tierIndex += 1;
  if (job.tierIndex < job.select_order.length) {
    const cooldownS = randomBetween(config.tierSwitchMinS, config.tierSwitchMaxS);
    const nextTier = job.select_order[job.tierIndex];
    job.currentTier = nextTier;
    job.nextTier = job.select_order[job.tierIndex + 1] || "";
    reportStatus(
      job,
      "waiting",
      `${reasonPrefix}，按扩展冷却限制等待 ${Math.round(cooldownS / 60 * 10) / 10} 分钟后改选 ${nextTier}`,
      null
    );
    scheduleNextStep(job, cooldownS, `切档冷却（下一档 ${nextTier}）`);
    return;
  }

  if (job.max_rounds > 0 && job.round >= job.max_rounds) {
    addLog(`已完成设定的 ${job.max_rounds} 轮手动测试，自动停止`, "info");
    reportStatus(job, "waiting", `已完成 ${job.max_rounds} 轮测试，未获得可接受的卡`, null);
    lastResult = {
      request_id: job.request_id,
      outcome: "manual_rounds_done",
      rounds: job.round,
      at: Date.now(),
    };
    activeJob = null;
    persistRuntimeState();
    return;
  }

  job.round += 1;
  job.tierIndex = 0;
  job.currentTier = job.select_order[0] || "H100";
  job.nextTier = job.select_order[1] || "";
  const roundDelayS = withJitter(job.interval_s, 60);
  reportStatus(
    job,
    "waiting",
    `第 ${job.round - 1} 轮未抢到可接受的卡，冷却约 ${Math.round(roundDelayS / 60)} 分钟后进入第 ${job.round} 轮`,
    null
  );
  scheduleNextStep(job, roundDelayS, `轮间冷却（第 ${job.round} 轮）`);
}

async function runGrabStep() {
  if (stepRunning) return;
  const job = activeJob;
  if (!job || job.cancelled || job.waitingAdopt || job.pausedForCaptcha || job.pausedForDowngradeDecision) return;

  await loadStateFromStorage();

  const elapsedMin = (Date.now() - job.started_at) / 60000;
  if (elapsedMin >= job.max_minutes) {
    await stopActiveJob({ reason: `达到本次最长等待时间（${job.max_minutes} 分钟）`, releaseIfConnected: true });
    return;
  }

  const rateWaitMs = msUntilHourlySlot();
  if (rateWaitMs > 0) {
    const waitS = Math.ceil(rateWaitMs / 1000);
    job.pauseReason = "rate_limit";
    job.pauseUserAction = `近 1 小时已尝试 ${config.maxAttemptsPerHour} 次（达到扩展安全上限），将自动等待冷却结束，无需操作。`;
    reportStatus(
      job,
      "waiting",
      `已达每小时上限（${config.maxAttemptsPerHour} 次/小时），等待 ${Math.ceil(waitS / 60)} 分钟后再试`,
      null
    );
    scheduleNextStep(job, waitS, "每小时上限冷却");
    return;
  }
  job.pauseReason = "";
  job.pauseUserAction = "";

  stepRunning = true;
  job.nextStepAt = 0;
  try {
    const tier = job.select_order[job.tierIndex] || job.select_order[0];
    job.currentTier = tier;
    job.nextTier = job.select_order[job.tierIndex + 1] || "";

    reportStatus(job, "opening", `定位专用 Notebook 标签页（第 ${job.round} 轮 · 准备选 ${tier}）`, null);
    const tabRes = await ensureDedicatedTab(job.notebook_url);
    if (job.cancelled) return;
    if (!tabRes.ok) {
      if (tabRes.kind === "captcha") {
        pauseForCaptcha(job, tabRes.detail || "检测到人机验证");
        return;
      }
      if (tabRes.kind === "tab_not_open") {
        job.pauseReason = "tab_not_open";
        job.pauseUserAction = "你关闭了“自动打开专用标签页”，请手动打开专用 Notebook 后再重新开始，或在选项页开启自动打开。";
      }
      addLog(`无法继续：${tabRes.detail}`, "warn");
      reportStatus(job, "blocked", tabRes.detail || "无法定位专用 Notebook", null);
      return;
    }
    job.tabId = tabRes.tabId;

    if (tabRes.ping?.blocker?.kind === "captcha" || tabRes.ping?.blocker?.kind === "inactivity") {
      pauseForCaptcha(job, tabRes.ping.blocker.text);
      return;
    }

    if (tabRes.ping?.connState === "connected") {
      const existingGpu = normalizeModel(tabRes.ping.gpu || "");
      // 只要已连接且不是明确的 CPU（包含在 accept 内，或暂时读不到型号但已连接），绝不执行更改运行时类型
      if (!existingGpu || existingGpu === "CPU" ? false : isAcceptedGpu(existingGpu, job.accept)) {
        job.gpu = existingGpu;
        job.waitingAdopt = true;
        job.state = "already_connected";
        job.detail = `专用标签页已连接 ${existingGpu}，保持连接交给 Colab Studio 复用/接管`;
        addLog(`检测到专用标签页已连接 ${existingGpu}，跳过选卡并上报 already_connected`, "success");
        maybeNotify("Colab Studio 已检测到在线 GPU", `专用 Notebook 已连接 ${existingGpu}，交给 Colab Studio 复用/接管。`);
        persistRuntimeState();
        if (!job.manual) {
          sendWs({
            type: "status",
            request_id: job.request_id,
            state: "already_connected",
            gpu: existingGpu,
            attempt: job.attempt,
            detail: job.detail,
          });
        }
        return;
      }
      if (!existingGpu) {
        // 已连接但暂未识别到具体卡型：宁可上报 already_connected 交由服务端复核，也绝不点“更改运行时类型”误断正在用的卡
        job.gpu = null;
        job.waitingAdopt = true;
        job.state = "already_connected";
        job.detail = "专用标签页已连接运行时（未读到具体型号），禁止改卡，交给 Colab Studio 复核/复用";
        addLog("检测到专用标签页已连接运行时但未识别型号，跳过选卡并上报 already_connected", "warn");
        persistRuntimeState();
        if (!job.manual) {
          sendWs({
            type: "status",
            request_id: job.request_id,
            state: "already_connected",
            gpu: null,
            attempt: job.attempt,
            detail: job.detail,
          });
        }
        return;
      }
      if (existingGpu && existingGpu !== "CPU" && !config.autoDeleteDowngraded) {
        job.gpu = existingGpu;
        job.waitingAdopt = true;
        job.state = "already_connected";
        job.detail = `专用标签页已连接 ${existingGpu}（未开启自动删除降级卡），上报 already_connected`;
        addLog(`检测到专用标签页已连接 ${existingGpu}，未开启自动删除，上报 already_connected`, "warn");
        persistRuntimeState();
        if (!job.manual) {
          sendWs({
            type: "status",
            request_id: job.request_id,
            state: "already_connected",
            gpu: existingGpu,
            attempt: job.attempt,
            detail: job.detail,
          });
        }
        return;
      }
      if (existingGpu && config.autoDeleteDowngraded) {
        reportStatus(job, "downgraded", `专用标签页已有不可接受的 ${existingGpu}，正在断开并删除`, existingGpu);
        const rel = await sendTabMessage(job.tabId, "disconnect_and_delete", {
          force: false,
          protectedModels: job.accept,
        });
        if (rel?.ok) {
          addLog(`删除了运行时（已有 ${existingGpu}，不在可接受列表 ${job.accept.join("/")}）`, "destructive");
        }
        if (job.cancelled) return;
      }
    }

    // One tier attempt per step
    job.attempt += 1;
    await recordAttemptTimestamp();

    reportStatus(job, "selecting", `在专用 Notebook 中选择 ${tier}`, null);
    const sel = await sendTabMessage(job.tabId, "select_runtime", {
      gpuType: tier,
      desiredShape: "hm",
    });
    if (job.cancelled) return;

    if (!sel || !sel.ok) {
      const kind = sel?.kind || "unavailable";
      const detail = sel?.detail || sel?.error || `选择 ${tier} 未成功`;
      if (kind === "already_connected") {
        const curGpu = normalizeModel(sel?.gpu || "") || null;
        job.gpu = curGpu;
        job.waitingAdopt = true;
        job.state = "already_connected";
        job.detail = detail;
        addLog(`已连接保护触发：${detail}`, "success");
        persistRuntimeState();
        if (!job.manual) {
          sendWs({
            type: "status",
            request_id: job.request_id,
            state: "already_connected",
            gpu: curGpu,
            attempt: job.attempt,
            detail,
          });
        }
        return;
      }
      if (kind === "captcha") {
        pauseForCaptcha(job, detail);
        return;
      }
      if (kind === "waiting_visible") {
        reportStatus(job, "waiting", detail, null);
        scheduleNextStep(job, 60, "等待专用标签页回到前台");
        return;
      }
      if (kind === "blocked") {
        addLog(`操作受阻：${detail}`, "warn");
        reportStatus(job, "blocked", detail, null);
        return;
      }
      addLog(`当前账号未提供 ${tier}（${detail}）`, "warn");
      advanceTierAndSchedule(job, `${tier} 不可用`);
      return;
    }

    reportStatus(job, "connecting", `已点击连接，等待 Colab 分配 ${tier}`, null);
    const remainingMs = Math.max(60000, job.started_at + job.max_minutes * 60000 - Date.now());
    const conn = await sendTabMessage(job.tabId, "connect_and_wait", { timeoutMs: remainingMs });
    if (job.cancelled) return;

    if (!conn || !conn.ok) {
      const kind = conn?.kind || "unavailable";
      const detail = conn?.detail || conn?.error || `等待分配 ${tier} 未成功`;
      if (kind === "captcha") {
        pauseForCaptcha(job, detail);
        return;
      }
      if (kind === "waiting_visible") {
        reportStatus(job, "waiting", detail, null);
        scheduleNextStep(job, 60, "等待专用标签页回到前台");
        return;
      }
      if (kind === "blocked" || kind === "quota" || kind === "too_many_sessions") {
        addLog(`分配受阻：${detail}`, "warn");
        reportStatus(job, "blocked", detail, null);
        return;
      }
      addLog(`点选 ${tier} 未分到资源（${detail}）`, "info");
      await sendTabMessage(job.tabId, "abort_connecting");
      advanceTierAndSchedule(job, `${tier} 暂未分到资源`);
      return;
    }

    const gotGpu = normalizeModel(conn.gpu || "");
    addLog(`Colab 分配完成，识别到实际 GPU：${gotGpu}`, "info");

    if (isAcceptedGpu(gotGpu, job.accept)) {
      job.gpu = gotGpu;
      job.waitingAdopt = true;
      job.state = "acquired";
      job.stepStartedAt = Date.now();
      job.detail = `${gotGpu} 可接受，${job.manual ? "手动模式保持连接不断开" : "已上报给 Colab Studio 接管"}`;
      addLog(`抢到可接受的卡 ${gotGpu}，保持连接交给 Colab Studio 接管`, "success");
      maybeNotify("Colab Studio 已抢到目标 GPU", `分到 ${gotGpu}（在可接受列表内），已保持连接交给 Colab Studio 接管。`);
      persistRuntimeState();
      if (!job.manual) {
        sendWs({ type: "acquired", request_id: job.request_id, gpu: gotGpu });
      }
      return;
    }

    // Downgraded to non-accepted GPU
    if (!config.autoDeleteDowngraded) {
      job.pausedForDowngradeDecision = true;
      job.pauseReason = "downgrade_decision";
      job.pauseUserAction = `分到 ${gotGpu}（不在可接受列表 ${job.accept.join("/")}），因你关闭了“自动删除不可接受的卡”，已暂停。请在下方决定保留或删除。`;
      addLog(`分到不可接受的卡 ${gotGpu}，按设置不自动删除，暂停等待你决定`, "warn");
      maybeNotify("Colab Studio 抢卡已暂停：分到降级卡", `分到 ${gotGpu}（不在可接受列表），请在 Popup 决定是否删除运行时。`);
      reportStatus(job, "downgraded", `分到 ${gotGpu}，按设置暂停等待人工决定`, gotGpu);
      return;
    }

    reportStatus(job, "downgraded", `分到 ${gotGpu}（不在可接受列表 ${job.accept.join("/")}），正在断开并删除这个运行时`, gotGpu);
    const rel = await sendTabMessage(job.tabId, "disconnect_and_delete", {
      force: false,
      protectedModels: job.accept,
    });
    if (!rel?.ok) {
      addLog(`尝试删除 ${gotGpu} 运行时失败：${rel?.detail || rel?.error || "未知原因"}`, "warn");
      reportStatus(job, "blocked", `删除降级卡 ${gotGpu} 失败：${rel?.detail || rel?.error || ""}`, gotGpu);
      return;
    }
    addLog(`删除了运行时（分到 ${gotGpu}，不在可接受列表 ${job.accept.join("/")}）`, "destructive");
    maybeNotify("Colab Studio 已删除降级运行时", `分到 ${gotGpu}（不在 ${job.accept.join("/")}），已断开并删除以节省算力点。`);
    if (job.cancelled) return;

    advanceTierAndSchedule(job, `已删除降级卡 ${gotGpu}`);
  } catch (e) {
    const errMsg = e?.message || String(e);
    addLog(`执行过程出现异常：${errMsg}`, "warn");
    if (!job.manual) reportError(job.request_id, errMsg);
    reportStatus(job, "waiting", `异常：${errMsg}`, null);
    scheduleNextStep(job, withJitter(config.roundIntervalMinS, 60), "异常后冷却");
  } finally {
    stepRunning = false;
  }
}

// ---------------- Alarms & Lifecycle ----------------

function ensureKeepaliveAlarm() {
  chrome.alarms.create(KEEPALIVE_ALARM, { periodInMinutes: 0.4 });
}

chrome.alarms.onAlarm.addListener(async (alarm) => {
  if (alarm.name === KEEPALIVE_ALARM) {
    await loadStateFromStorage();
    if (config.serverUrl && config.token) {
      if (!ws || ws.readyState === WebSocket.CLOSED) {
        const pending = await chrome.alarms.get(RECONNECT_ALARM);
        if (!pending) connectWs();
      } else if (ws.readyState === WebSocket.OPEN && lastMessageAt > 0) {
        const silentMs = Date.now() - lastMessageAt;
        if (silentMs > HEARTBEAT_TIMEOUT_MS) {
          addLog(`超过 75 秒未收到 Colab Studio 心跳，主动重连`, "warn");
          try {
            ws.close(4000, "heartbeat timeout");
          } catch {}
        }
      }
    }
  } else if (alarm.name === RECONNECT_ALARM) {
    connectWs();
  } else if (alarm.name === NEXT_STEP_ALARM) {
    runGrabStep();
  }
});

chrome.runtime.onInstalled.addListener(() => {
  ensureKeepaliveAlarm();
  loadStateFromStorage().then(() => connectWs());
});

chrome.runtime.onStartup.addListener(() => {
  ensureKeepaliveAlarm();
  loadStateFromStorage().then(() => connectWs());
});

chrome.storage.onChanged.addListener((changes, area) => {
  if (area !== "local") return;
  const relevantKeys = Object.keys(DEFAULT_SETTINGS);
  if (relevantKeys.some((k) => Boolean(changes[k]))) {
    loadStateFromStorage().then(() => {
      persistRuntimeState();
      if (changes.serverUrl || changes.token) {
        addLog("检测到服务端连接配置变更，正在重新连接", "info");
        disconnectWs("config changed");
        reconnectAttempt = 0;
        connectWs();
      }
      if (changes.enabled && changes.enabled.newValue === false) {
        addLog("已关闭总开关：后续将忽略 Colab Studio 下发的抢卡指令", "warn");
      } else if (changes.enabled && changes.enabled.newValue === true) {
        addLog("已开启总开关：恢复响应 Colab Studio 抢卡指令", "info");
      }
    });
  }
});

// ---------------- Passive Page Event Observer & Offline Buffer ----------------

function makeEventId() {
  try {
    if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
      return crypto.randomUUID().replace(/-/g, "");
    }
  } catch {}
  return `${Date.now().toString(16)}${Math.random().toString(16).slice(2, 14)}`;
}

function isDedicatedNotebookUrl(url) {
  const target = (config.notebookUrl || "").trim();
  if (!url || !url.includes("colab.research.google.com")) return false;
  if (!target) return true;
  const wantId = extractDriveId(target);
  const gotId = extractDriveId(url);
  if (wantId && gotId) return wantId === gotId;
  return url.split("#")[0].split("?")[0] === target.split("#")[0].split("?")[0];
}

function persistPendingEvents() {
  try {
    // 限制截图缓冲数量，防止 chrome.storage.local 体积过大
    let shotCount = 0;
    for (let i = pendingEvents.length - 1; i >= 0; i--) {
      if (pendingEvents[i].screenshot_b64) {
        shotCount += 1;
        if (shotCount > MAX_PENDING_SCREENSHOTS) {
          pendingEvents[i] = {
            ...pendingEvents[i],
            screenshot_b64: null,
            screenshot_note: pendingEvents[i].screenshot_note || "dropped_offline_buffer_limit",
          };
        }
      }
    }
    if (pendingEvents.length > MAX_PENDING_EVENTS) {
      pendingEvents = pendingEvents.slice(-MAX_PENDING_EVENTS);
    }
    chrome.storage.local.set({ __pendingEvents: pendingEvents });
  } catch {}
}

function handleEventAck(msg) {
  const ids = Array.isArray(msg.event_ids) ? new Set(msg.event_ids.map(String)) : null;
  if (!ids || ids.size === 0) return;
  const before = pendingEvents.length;
  pendingEvents = pendingEvents.filter((ev) => !ids.has(String(ev.event_id)));
  if (pendingEvents.length !== before) {
    persistPendingEvents();
    if (pendingEvents.length > 0 && wsState === "authenticated") {
      flushPendingEvents();
    }
  }
}

function flushPendingEvents() {
  if (wsState !== "authenticated" || pendingEvents.length === 0) return;
  const batch = pendingEvents.slice(0, 20).map((ev) => ({
    ...ev,
    meta: { ...(ev.meta || {}), buffered: true },
  }));
  sendWs({ type: "page_events_batch", events: batch });
}

async function captureTabScreenshotSafe(tab) {
  if (!tab || tab.id == null || tab.windowId == null) {
    return { b64: null, note: "no_tab_context" };
  }
  const now = Date.now();
  if (now - lastScreenshotAt < SCREENSHOT_COOLDOWN_MS) {
    return { b64: null, note: "screenshot_rate_limited" };
  }
  if (!tab.active) {
    return { b64: null, note: "tab_not_active" };
  }
  try {
    const win = await chrome.windows.get(tab.windowId);
    if (win && win.state === "minimized") {
      return { b64: null, note: "window_minimized" };
    }
  } catch {}
  try {
    const dataUrl = await chrome.tabs.captureVisibleTab(tab.windowId, { format: "jpeg", quality: 65 });
    if (dataUrl && typeof dataUrl === "string") {
      lastScreenshotAt = Date.now();
      return { b64: dataUrl, note: null };
    }
    return { b64: null, note: "empty_capture" };
  } catch (e) {
    return { b64: null, note: `capture_failed:${String(e?.message || e).slice(0, 80)}` };
  }
}

async function handlePageObserverEvent(msg, sender) {
  await loadStateFromStorage();
  const tab = sender?.tab || null;
  const url = String(msg.url || tab?.url || "");
  if (!isDedicatedNotebookUrl(url)) return;

  let screenshotB64 = null;
  let screenshotNote = null;
  if (msg.capture_screenshot) {
    const cap = await captureTabScreenshotSafe(tab);
    screenshotB64 = cap.b64;
    screenshotNote = cap.note;
  }

  const ev = {
    event_id: makeEventId(),
    event_type: String(msg.event_type || "unknown"),
    severity: String(msg.severity || "info"),
    occurred_at: String(msg.occurred_at || new Date().toISOString().replace(/\.\d{3}Z$/, "+00:00")),
    gpu: msg.gpu || null,
    endpoint: msg.endpoint || null,
    conn_state: msg.conn_state || null,
    tab_visible: typeof msg.tab_visible === "boolean" ? msg.tab_visible : null,
    tab_active: tab ? Boolean(tab.active) : null,
    summary: String(msg.summary || msg.event_type || ""),
    detail_text: String(msg.detail_text || ""),
    screenshot_b64: screenshotB64,
    screenshot_note: screenshotNote,
    meta: {
      ...(msg.meta && typeof msg.meta === "object" ? msg.meta : {}),
      version: EXT_VERSION,
      account: config.detectedAccount || (msg.meta?.account ?? null),
    },
  };

  pendingEvents.push(ev);
  persistPendingEvents();

  if (wsState === "authenticated") {
    sendWs({ type: "page_event", ...ev });
  }

  // 仅针对专用 Notebook 的无活动断开对话框，按服务端下发策略与护栏决定是否自动点击“重新连接”
  if (ev.event_type === "inactivity_disconnect") {
    void maybeAutoReconnectOnInactivity(ev, tab);
  }
}

function handleSessionPolicy(msg) {
  serverPolicy = {
    auto_reconnect_on_inactivity: Boolean(msg.auto_reconnect_on_inactivity),
    managed_active: Boolean(msg.managed_active),
    managed_endpoint: msg.managed_endpoint ? String(msg.managed_endpoint).trim() : null,
    managed_gpu: msg.managed_gpu ? String(msg.managed_gpu).trim() : null,
    accept: Array.isArray(msg.accept) && msg.accept.length ? msg.accept.map(String) : ["H100", "A100", "G4"],
    max_attempts_per_hour: Math.max(1, Math.min(20, Number(msg.max_attempts_per_hour || 6))),
  };
  persistRuntimeState();
}

function emitBgTimelineEvent(payload) {
  const ev = {
    event_id: makeEventId(),
    event_type: String(payload.event_type || "unknown"),
    severity: String(payload.severity || "info"),
    occurred_at: new Date().toISOString().replace(/\.\d{3}Z$/, "+00:00"),
    gpu: payload.gpu || null,
    endpoint: payload.endpoint || null,
    conn_state: payload.conn_state || null,
    tab_visible: typeof payload.tab_visible === "boolean" ? payload.tab_visible : null,
    tab_active: typeof payload.tab_active === "boolean" ? payload.tab_active : null,
    summary: String(payload.summary || ""),
    detail_text: String(payload.detail_text || ""),
    screenshot_b64: payload.screenshot_b64 || null,
    screenshot_note: payload.screenshot_note || null,
    meta: {
      ...(payload.meta || {}),
      version: EXT_VERSION,
      account: config.detectedAccount || null,
    },
  };
  pendingEvents.push(ev);
  persistPendingEvents();
  if (wsState === "authenticated") {
    sendWs({ type: "page_event", ...ev });
  }
}

async function maybeAutoReconnectOnInactivity(triggerEv, tab) {
  if (!tab || tab.id == null) return;
  if (!serverPolicy.auto_reconnect_on_inactivity) return;
  if (!config.enabled) {
    addLog("检测到无活动断开，但扩展总开关已关闭，跳过自动重连", "info");
    return;
  }
  if (!serverPolicy.managed_active || !serverPolicy.managed_endpoint) {
    addLog("检测到无活动断开，但服务端当前无托管运行中会话，禁止自动重连", "info");
    return;
  }
  if (activeJob) {
    addLog("检测到无活动断开，但正在执行抢卡流程，跳过自动重连", "info");
    return;
  }
  const expectedEp = serverPolicy.managed_endpoint;
  if (triggerEv.endpoint && triggerEv.endpoint !== expectedEp) {
    addLog(`检测到无活动断开，但页面 endpoint(${triggerEv.endpoint}) 与服务端托管会话(${expectedEp})不一致，跳过自动重连`, "warn");
    return;
  }
  const now = Date.now();
  if (autoReconnectInFlight || now - lastAutoReconnectAt < 30000) return;

  autoReconnectTimestamps = autoReconnectTimestamps.filter((ts) => now - ts < HOUR_MS);
  const limitPerHour = serverPolicy.max_attempts_per_hour || 6;
  if (autoReconnectTimestamps.length >= limitPerHour) {
    emitBgTimelineEvent({
      event_type: "auto_reconnect_result",
      severity: "error",
      gpu: serverPolicy.managed_gpu,
      endpoint: expectedEp,
      conn_state: "disconnected",
      summary: `已达每小时自动重连上限（${limitPerHour} 次），停止自动重连`,
      meta: { before_endpoint: expectedEp, after_endpoint: null, same_vm: false, reason: "rate_limited" },
    });
    return;
  }

  autoReconnectInFlight = true;
  lastAutoReconnectAt = now;
  const maxAttempts = 2;

  try {
    for (let attempt = 1; attempt <= maxAttempts; attempt++) {
      const delayMs = attempt === 1 ? 3000 + Math.floor(Math.random() * 5000) : 15000 + Math.floor(Math.random() * 10000);
      await new Promise((r) => setTimeout(r, delayMs));

      // 二次确认：延迟期间服务端未主动停机且开关仍开启
      await loadStateFromStorage();
      if (!config.enabled || !serverPolicy.auto_reconnect_on_inactivity || !serverPolicy.managed_active || serverPolicy.managed_endpoint !== expectedEp) {
        addLog("自动重连前二次确认未通过（服务已停机或开关变更），取消重连", "info");
        return;
      }

      autoReconnectTimestamps.push(Date.now());
      emitBgTimelineEvent({
        event_type: "auto_reconnect_attempt",
        severity: "info",
        gpu: serverPolicy.managed_gpu,
        endpoint: expectedEp,
        conn_state: "disconnected",
        tab_active: Boolean(tab.active),
        summary: `无活动断开自动重连第 ${attempt}/${maxAttempts} 次尝试（延迟 ${(delayMs / 1000).toFixed(1)}s）`,
        meta: { attempt, max_attempts: maxAttempts, delay_ms: delayMs, before_endpoint: expectedEp },
      });

      const t0 = Date.now();
      const res = await sendTabMessage(tab.id, "click_inactivity_reconnect");
      const durationMs = Number(res?.elapsed_ms || Date.now() - t0);

      if (res?.reason === "captcha") {
        const cap = await captureTabScreenshotSafe(tab);
        emitBgTimelineEvent({
          event_type: "auto_reconnect_result",
          severity: "error",
          gpu: serverPolicy.managed_gpu,
          endpoint: expectedEp,
          conn_state: "disconnected",
          summary: "自动重连遇到人机验证，已立即停止",
          detail_text: String(res?.detail || ""),
          screenshot_b64: cap.b64,
          screenshot_note: cap.note,
          meta: { attempt, before_endpoint: expectedEp, after_endpoint: null, same_vm: false, duration_ms: durationMs, reason: "captcha" },
        });
        addLog("自动重连遇到人机验证，已立即停止", "warn");
        return;
      }

      if (res?.ok) {
        const afterEp = String(res.endpoint || "").trim() || null;
        const gotGpu = normalizeModel(res.gpu || serverPolicy.managed_gpu || "");
        const sameVm = Boolean(afterEp && afterEp === expectedEp);

        if (sameVm) {
          emitBgTimelineEvent({
            event_type: "auto_reconnect_result",
            severity: "info",
            gpu: gotGpu || serverPolicy.managed_gpu,
            endpoint: afterEp,
            conn_state: "connected",
            tab_active: Boolean(tab.active),
            summary: `自动重连成功，回到同一 VM（${gotGpu || "GPU"}，耗时 ${(durationMs / 1000).toFixed(1)}s）`,
            meta: { attempt, before_endpoint: expectedEp, after_endpoint: afterEp, same_vm: true, duration_ms: durationMs, reason: "reconnected" },
          });
          addLog(`无活动断开自动重连成功，回到同一 VM（${afterEp}，耗时 ${(durationMs / 1000).toFixed(1)}s）`, "success");
          return;
        }

        // 连上了不同的 VM（或未读到 endpoint）：检查卡型，不可接受卡型立即释放避免留下游离小卡
        let releasedDowngraded = false;
        if (gotGpu && !isAcceptedGpu(gotGpu, serverPolicy.accept)) {
          await sendTabMessage(tab.id, "disconnect_and_delete", {
            force: true,
            protectedModels: serverPolicy.accept,
          });
          releasedDowngraded = true;
        }
        const cap = await captureTabScreenshotSafe(tab);
        emitBgTimelineEvent({
          event_type: "auto_reconnect_result",
          severity: "warning",
          gpu: gotGpu || null,
          endpoint: afterEp,
          conn_state: releasedDowngraded ? "disconnected" : "connected",
          summary: releasedDowngraded
            ? `自动重连变成新 VM 且为不可接受卡型（${gotGpu}），已自动释放`
            : `自动重连变成新 VM（${expectedEp} → ${afterEp || "未知"}，GPU=${gotGpu || "未知"}）`,
          screenshot_b64: cap.b64,
          screenshot_note: cap.note,
          meta: {
            attempt,
            before_endpoint: expectedEp,
            after_endpoint: afterEp,
            same_vm: false,
            duration_ms: durationMs,
            released_downgraded: releasedDowngraded,
            reason: "new_vm",
          },
        });
        addLog(`自动重连未回到原 VM（原 ${expectedEp} → 新 ${afterEp || "未知"}）`, "warn");
        return;
      }

      // 失败：若还有重试机会则继续下一轮退避，否则上报 error
      if (attempt >= maxAttempts) {
        const cap = await captureTabScreenshotSafe(tab);
        emitBgTimelineEvent({
          event_type: "auto_reconnect_result",
          severity: "error",
          gpu: serverPolicy.managed_gpu,
          endpoint: expectedEp,
          conn_state: "disconnected",
          summary: `自动重连连续 ${maxAttempts} 次失败（${res?.reason || res?.error || "未知原因"}）`,
          detail_text: String(res?.detail || res?.error || ""),
          screenshot_b64: cap.b64,
          screenshot_note: cap.note,
          meta: { attempt, before_endpoint: expectedEp, after_endpoint: null, same_vm: false, duration_ms: durationMs, reason: res?.reason || "failed" },
        });
        addLog(`无活动断开自动重连连续 ${maxAttempts} 次失败`, "warn");
      }
    }
  } finally {
    autoReconnectInFlight = false;
  }
}

// ---------------- Popup & Options Messages ----------------

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (!msg || msg.target !== "imgen-grabber-bg") return false;
  if (msg.action === "page_observer_event") {
    handlePageObserverEvent(msg, sender)
      .then(() => sendResponse({ ok: true }))
      .catch((e) => sendResponse({ ok: false, error: String(e?.message || e) }));
    return true;
  }
  (async () => {
    await loadStateFromStorage();
    switch (msg.action) {
      case "get_state":
        persistRuntimeState();
        sendResponse({
          ok: true,
          version: EXT_VERSION,
          wsState,
          wsError,
          serverVersion,
          lastMessageAt,
          attemptsLastHour: attemptTimestamps.length,
          settings: {
            serverUrl: config.serverUrl,
            hasToken: Boolean(config.token),
            notebookUrl: config.notebookUrl,
            detectedAccount: config.detectedAccount,
            enabled: config.enabled,
            autoDeleteDowngraded: config.autoDeleteDowngraded,
            maxAttemptsPerHour: config.maxAttemptsPerHour,
            tierSwitchMinS: config.tierSwitchMinS,
            tierSwitchMaxS: config.tierSwitchMaxS,
            roundIntervalMinS: config.roundIntervalMinS,
            actionDelayMinMs: config.actionDelayMinMs,
            actionDelayMaxMs: config.actionDelayMaxMs,
            autoOpenTab: config.autoOpenTab,
            enableNotifications: config.enableNotifications,
          },
          activeJob,
          lastResult,
          logs: logs.slice(0, MAX_LOGS),
        });
        break;
      case "reconnect_ws":
        disconnectWs("manual reconnect");
        reconnectAttempt = 0;
        await connectWs();
        sendResponse({ ok: true });
        break;
      case "clear_logs":
        logs = [];
        await chrome.storage.local.set({ __logs: [] });
        persistRuntimeState();
        sendResponse({ ok: true });
        break;
      case "manual_start": {
        const selectOrder = Array.isArray(msg.selectOrder) && msg.selectOrder.length ? msg.selectOrder : ["H100"];
        const accept = Array.isArray(msg.accept) && msg.accept.length ? msg.accept : ["H100", "A100", "G4"];
        const intervalS = Math.max(config.roundIntervalMinS, Number(msg.intervalS || config.roundIntervalMinS));
        const maxRounds = Math.max(0, Number(msg.maxRounds || 1));
        await handleGrabCommand({
          request_id: `manual-${Date.now()}`,
          manual: true,
          targets: accept,
          accept,
          select_order: selectOrder,
          interval_s: intervalS,
          max_minutes: 40,
          max_rounds: maxRounds,
          notebook_url: (msg.notebookUrl || config.notebookUrl || "").trim(),
        });
        sendResponse({ ok: true });
        break;
      }
      case "manual_stop":
        await stopActiveJob({
          reason: "你手动停止了抢卡",
          releaseIfConnected: Boolean(msg.releaseIfConnected),
        });
        sendResponse({ ok: true });
        break;
      case "resume_captcha": {
        const res = await resumeFromCaptcha("popup");
        sendResponse(res);
        break;
      }
      case "decision_keep_downgraded": {
        await stopActiveJob({ reason: "你选择保留当前降级运行时", releaseIfConnected: false });
        sendResponse({ ok: true });
        break;
      }
      case "decision_delete_downgraded": {
        const job = activeJob;
        if (!job || !job.pausedForDowngradeDecision || !job.tabId) {
          sendResponse({ ok: false, error: "当前没有待决定的降级运行时" });
          break;
        }
        const gotGpu = job.gpu || "降级卡";
        const rel = await sendTabMessage(job.tabId, "disconnect_and_delete", {
          force: true,
          protectedModels: job.accept,
        });
        if (!rel?.ok) {
          addLog(`手动确认删除 ${gotGpu} 失败：${rel?.detail || rel?.error || ""}`, "warn");
          sendResponse({ ok: false, error: rel?.detail || "删除失败" });
          break;
        }
        job.pausedForDowngradeDecision = false;
        job.pauseReason = "";
        job.pauseUserAction = "";
        addLog(`删除了运行时（你确认删除 ${gotGpu}，不在可接受列表 ${job.accept.join("/")}）`, "destructive");
        advanceTierAndSchedule(job, `已删除降级卡 ${gotGpu}`);
        sendResponse({ ok: true });
        break;
      }
      case "manual_release": {
        const nbUrl = (msg.notebookUrl || config.notebookUrl || "").trim();
        const tabRes = await ensureDedicatedTab(nbUrl, { allowAutoOpen: false });
        if (!tabRes.ok) {
          sendResponse({ ok: false, error: tabRes.detail });
          break;
        }
        const curGpu = normalizeModel(tabRes.ping?.gpu || "当前运行时");
        const rel = await sendTabMessage(tabRes.tabId, "disconnect_and_delete", { force: true });
        if (rel?.ok) {
          addLog(`删除了运行时（你手动点击断开并删除 ${curGpu}）`, "destructive");
        } else {
          addLog(`手动删除运行时失败：${rel?.detail || rel?.error || ""}`, "warn");
        }
        sendResponse(rel);
        break;
      }
      default:
        sendResponse({ ok: false, error: `unknown action: ${msg.action}` });
    }
  })();
  return true;
});

ensureKeepaliveAlarm();
loadStateFromStorage().then(() => {
  persistRuntimeState();
  if (config.serverUrl && config.token) {
    connectWs();
  }
});
