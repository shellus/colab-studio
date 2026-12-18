const DEFAULTS = {
  enabled: true,
  autoDeleteDowngraded: true,
  autoOpenTab: true,
  enableNotifications: true,
  maxAttemptsPerHour: 6,
  tierSwitchMinS: 180,
  tierSwitchMaxS: 240,
  roundIntervalMinS: 300,
  actionDelayMinMs: 2000,
  actionDelayMaxMs: 5000,
};

const els = {
  currentServerDisplay: document.getElementById("currentServerDisplay"),
  autoReconnectPolicyBadge: document.getElementById("autoReconnectPolicyBadge"),
  enabled: document.getElementById("enabled"),
  autoDeleteDowngraded: document.getElementById("autoDeleteDowngraded"),
  autoOpenTab: document.getElementById("autoOpenTab"),
  enableNotifications: document.getElementById("enableNotifications"),
  maxAttemptsPerHour: document.getElementById("maxAttemptsPerHour"),
  tierSwitchMinS: document.getElementById("tierSwitchMinS"),
  tierSwitchMaxS: document.getElementById("tierSwitchMaxS"),
  roundIntervalMinS: document.getElementById("roundIntervalMinS"),
  actionDelayMinMs: document.getElementById("actionDelayMinMs"),
  actionDelayMaxMs: document.getElementById("actionDelayMaxMs"),
  serverUrl: document.getElementById("serverUrl"),
  token: document.getElementById("token"),
  notebookUrl: document.getElementById("notebookUrl"),
  status: document.getElementById("status"),
  toggleToken: document.getElementById("toggleToken"),
  resetDefaults: document.getElementById("resetDefaults"),
};

async function load() {
  const data = await chrome.storage.local.get([...Object.keys(DEFAULTS), "serverUrl", "token", "notebookUrl", "__runtimeState"]);
  els.enabled.checked = data.enabled !== undefined ? Boolean(data.enabled) : DEFAULTS.enabled;
  els.autoDeleteDowngraded.checked =
    data.autoDeleteDowngraded !== undefined ? Boolean(data.autoDeleteDowngraded) : DEFAULTS.autoDeleteDowngraded;
  els.autoOpenTab.checked = data.autoOpenTab !== undefined ? Boolean(data.autoOpenTab) : DEFAULTS.autoOpenTab;
  els.enableNotifications.checked =
    data.enableNotifications !== undefined ? Boolean(data.enableNotifications) : DEFAULTS.enableNotifications;
  els.maxAttemptsPerHour.value = data.maxAttemptsPerHour ?? DEFAULTS.maxAttemptsPerHour;
  els.tierSwitchMinS.value = data.tierSwitchMinS ?? DEFAULTS.tierSwitchMinS;
  els.tierSwitchMaxS.value = data.tierSwitchMaxS ?? DEFAULTS.tierSwitchMaxS;
  els.roundIntervalMinS.value = data.roundIntervalMinS ?? DEFAULTS.roundIntervalMinS;
  els.actionDelayMinMs.value = data.actionDelayMinMs ?? DEFAULTS.actionDelayMinMs;
  els.actionDelayMaxMs.value = data.actionDelayMaxMs ?? DEFAULTS.actionDelayMaxMs;
  els.serverUrl.value = data.serverUrl || "";
  els.token.value = data.token || "";
  els.notebookUrl.value = data.notebookUrl || "";
  els.currentServerDisplay.textContent = data.serverUrl || "未配置";
  const pol = data.__runtimeState?.serverPolicy;
  if (els.autoReconnectPolicyBadge) {
    if (!pol) {
      els.autoReconnectPolicyBadge.textContent = "等待服务端下发";
    } else if (pol.auto_reconnect_on_inactivity) {
      els.autoReconnectPolicyBadge.textContent = pol.managed_active
        ? `已开启（托管中 ${pol.managed_gpu || ""}）`
        : "已开启（当前无托管会话）";
    } else {
      els.autoReconnectPolicyBadge.textContent = "已关闭（服务端默认）";
    }
  }
}

els.toggleToken.addEventListener("click", () => {
  els.token.type = els.token.type === "password" ? "text" : "password";
});

els.resetDefaults.addEventListener("click", () => {
  els.enabled.checked = DEFAULTS.enabled;
  els.autoDeleteDowngraded.checked = DEFAULTS.autoDeleteDowngraded;
  els.autoOpenTab.checked = DEFAULTS.autoOpenTab;
  els.enableNotifications.checked = DEFAULTS.enableNotifications;
  els.maxAttemptsPerHour.value = DEFAULTS.maxAttemptsPerHour;
  els.tierSwitchMinS.value = DEFAULTS.tierSwitchMinS;
  els.tierSwitchMaxS.value = DEFAULTS.tierSwitchMaxS;
  els.roundIntervalMinS.value = DEFAULTS.roundIntervalMinS;
  els.actionDelayMinMs.value = DEFAULTS.actionDelayMinMs;
  els.actionDelayMaxMs.value = DEFAULTS.actionDelayMaxMs;
  els.status.className = "ok";
  els.status.textContent = "已填回默认值，请点“保存设置”生效";
});

document.getElementById("verText").textContent = `v${chrome.runtime.getManifest().version}`;

document.getElementById("form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const serverUrl = els.serverUrl.value.trim();
  const token = els.token.value.trim();
  const notebookUrl = els.notebookUrl.value.trim();

  if (serverUrl && !/^wss?:\/\//i.test(serverUrl)) {
    els.status.className = "err";
    els.status.textContent = "WebSocket URL 必须以 ws:// 或 wss:// 开头";
    return;
  }
  if (notebookUrl && !notebookUrl.startsWith("https://colab.research.google.com/")) {
    els.status.className = "err";
    els.status.textContent = "Notebook URL 必须以 https://colab.research.google.com/ 开头";
    return;
  }

  const tierSwitchMinS = Math.max(60, Number(els.tierSwitchMinS.value || DEFAULTS.tierSwitchMinS));
  const tierSwitchMaxS = Math.max(tierSwitchMinS, Number(els.tierSwitchMaxS.value || DEFAULTS.tierSwitchMaxS));
  const actionDelayMinMs = Math.max(1000, Number(els.actionDelayMinMs.value || DEFAULTS.actionDelayMinMs));
  const actionDelayMaxMs = Math.max(actionDelayMinMs, Number(els.actionDelayMaxMs.value || DEFAULTS.actionDelayMaxMs));

  await chrome.storage.local.set({
    serverUrl,
    token,
    notebookUrl,
    enabled: els.enabled.checked,
    autoDeleteDowngraded: els.autoDeleteDowngraded.checked,
    autoOpenTab: els.autoOpenTab.checked,
    enableNotifications: els.enableNotifications.checked,
    maxAttemptsPerHour: Math.max(1, Math.min(30, Number(els.maxAttemptsPerHour.value || DEFAULTS.maxAttemptsPerHour))),
    tierSwitchMinS,
    tierSwitchMaxS,
    roundIntervalMinS: Math.max(60, Number(els.roundIntervalMinS.value || DEFAULTS.roundIntervalMinS)),
    actionDelayMinMs,
    actionDelayMaxMs,
  });

  els.currentServerDisplay.textContent = serverUrl || "未配置";
  els.status.className = "ok";
  els.status.textContent = "已保存并生效";
  setTimeout(() => {
    els.status.textContent = "";
  }, 3000);
});

load();
