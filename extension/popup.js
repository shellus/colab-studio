const els = {
  verText: document.getElementById("verText"),
  wsPill: document.getElementById("wsPill"),
  standbySection: document.getElementById("standbySection"),
  standbyBox: document.getElementById("standbyBox"),
  timelineSection: document.getElementById("timelineSection"),
  timeline: document.getElementById("timeline"),
  pauseBanner: document.getElementById("pauseBanner"),
  pauseHead: document.getElementById("pauseHead"),
  pauseText: document.getElementById("pauseText"),
  pauseActions: document.getElementById("pauseActions"),
  btnStopActive: document.getElementById("btnStopActive"),
  accountText: document.getElementById("accountText"),
  rateText: document.getElementById("rateText"),
  planCard: document.getElementById("planCard"),
  planBadge: document.getElementById("planBadge"),
  serverPlanText: document.getElementById("serverPlanText"),
  localLimitText: document.getElementById("localLimitText"),
  policyAdjustedNote: document.getElementById("policyAdjustedNote"),
  selectTier: document.getElementById("selectTier"),
  acceptList: document.getElementById("acceptList"),
  maxRounds: document.getElementById("maxRounds"),
  intervalS: document.getElementById("intervalS"),
  btnManualStart: document.getElementById("btnManualStart"),
  btnManualRelease: document.getElementById("btnManualRelease"),
  confirmBox: document.getElementById("confirmBox"),
  confirmText: document.getElementById("confirmText"),
  btnConfirmYes: document.getElementById("btnConfirmYes"),
  btnConfirmNo: document.getElementById("btnConfirmNo"),
  logCount: document.getElementById("logCount"),
  logsList: document.getElementById("logsList"),
  btnClearLogs: document.getElementById("btnClearLogs"),
  btnAbout: document.getElementById("btnAbout"),
  btnOptions: document.getElementById("btnOptions"),
  btnReconnect: document.getElementById("btnReconnect"),
};

let pendingConfirmAction = null;
const previewMode = new URLSearchParams(location.search).get("preview") || "";

function sendBg(action, payload = {}) {
  return new Promise((resolve) => {
    chrome.runtime.sendMessage({ target: "imgen-grabber-bg", action, ...payload }, (resp) => {
      resolve(resp || { ok: false });
    });
  });
}

function fmtMMSS(ms) {
  const sec = Math.max(0, Math.floor(ms / 1000));
  const m = Math.floor(sec / 60);
  const s = sec % 60;
  return `${m}:${String(s).padStart(2, "0")}`;
}

function escapeHtml(str) {
  return String(str || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;");
}

function buildTimelineSteps(job, settings) {
  const tier = job.currentTier || job.select_order?.[job.tierIndex] || "H100";
  const nextTier = job.nextTier || job.select_order?.[job.tierIndex + 1] || "";
  const now = Date.now();
  const elapsedMs = Math.max(0, now - (job.stepStartedAt || job.started_at || now));
  const remainCooldownMs = job.nextStepAt ? Math.max(0, job.nextStepAt - now) : 0;
  const acceptStr = (job.accept || []).join("/");

  const order = ["opening", "selecting", "connecting", "judge", "cooldown"];
  let curIdx = 0;
  if (job.state === "opening") curIdx = 0;
  else if (job.state === "selecting") curIdx = 1;
  else if (job.state === "connecting") curIdx = 2;
  else if (job.state === "acquired" || job.state === "already_connected" || job.state === "downgraded") curIdx = 3;
  else if (job.state === "waiting") curIdx = 4;
  else if (job.state === "captcha" || job.state === "blocked") curIdx = 2;

  const judgeText = (() => {
    if (job.state === "already_connected") {
      return `${job.gpu || "GPU"} 已在线：跳过选卡，交给 imgen 复用/接管`;
    }
    if (job.state === "acquired") {
      return `${job.gpu} 可接受：保持连接交给 imgen 接管`;
    }
    if (job.state === "downgraded") {
      if (job.pausedForDowngradeDecision) {
        return `${job.gpu} 不接受：按你的设置暂停，等你决定是否删除`;
      }
      return `${job.gpu} 不接受：断开并删除这个运行时`;
    }
    return `判断分到的卡（${acceptStr} 可接受交给 imgen，其余断开删除）`;
  })();

  const cooldownMin = Math.round((settings?.tierSwitchMinS || 180) / 60);
  const cooldownMax = Math.round((settings?.tierSwitchMaxS || 240) / 60);
  const cooldownTitle = nextTier
    ? `冷却 ${cooldownMin}–${cooldownMax} 分钟${remainCooldownMs > 0 ? `（剩 ${fmtMMSS(remainCooldownMs)}）` : ""} → 改选 ${nextTier}`
    : `本轮冷却${remainCooldownMs > 0 ? `（剩 ${fmtMMSS(remainCooldownMs)}）` : ""} → 等待下一轮`;

  const steps = [
    {
      key: "opening",
      label: "打开 / 定位专用 Notebook 标签页",
      sub: job.state === "opening" ? job.detail : "",
    },
    {
      key: "selecting",
      label: `选择 ${tier}`,
      sub: job.state === "selecting" ? job.detail : "",
    },
    {
      key: "connecting",
      label:
        job.state === "connecting"
          ? `点击连接 → 等 Colab 分配（已等 ${fmtMMSS(elapsedMs)} / 最长 ${job.max_minutes} 分钟）`
          : `点击连接 → 等 Colab 分配（最长 ${job.max_minutes} 分钟）`,
      sub: job.state === "connecting" ? "Colab 后台排队分配中，扩展只被动观察状态" : "",
    },
    {
      key: "judge",
      label: judgeText,
      sub: job.state === "acquired" || job.state === "already_connected" ? "等待 imgen 复用/接管确认，不会主动断开" : "",
    },
    {
      key: "cooldown",
      label: cooldownTitle,
      sub: job.state === "waiting" ? job.detail : "",
    },
  ];

  return steps.map((s, i) => {
    let cls = "";
    let mark = String(i + 1);
    if (i < curIdx) {
      cls = "done";
      mark = "✓";
    } else if (i === curIdx) {
      if (job.state === "captcha" || job.state === "blocked") {
        cls = "err";
        mark = "!";
      } else if (job.state === "downgraded" || job.state === "waiting") {
        cls = "warn";
        mark = "●";
      } else if (job.state === "acquired" || job.state === "already_connected") {
        cls = "done";
        mark = "✓";
      } else {
        cls = "active";
        mark = "●";
      }
    }
    return { ...s, cls, mark };
  });
}

function render(state) {
  if (!state || !state.ok) return;
  const settings = state.settings || {};
  els.verText.textContent = `v${state.version || chrome.runtime.getManifest().version}`;

  // WS badge
  if (state.wsState === "authenticated") {
    els.wsPill.textContent = settings.enabled === false ? "在线（总开关已关）" : "已连接 imgen";
    els.wsPill.className = settings.enabled === false ? "pill warn" : "pill ok";
  } else if (state.wsState === "connecting" || state.wsState === "connected") {
    els.wsPill.textContent = "连接中...";
    els.wsPill.className = "pill warn";
  } else {
    els.wsPill.textContent = "未连接";
    els.wsPill.className = "pill err";
  }

  els.accountText.textContent = settings.detectedAccount || state.detectedAccount || "-";
  els.rateText.textContent = `${state.attemptsLastHour ?? 0} / ${settings.maxAttemptsPerHour ?? 6}`;

  const job = state.activeJob;
  if (!job) {
    els.standbySection.style.display = "block";
    els.timelineSection.style.display = "none";
    els.planCard.style.display = "none";
    els.btnManualStart.disabled = false;

    if (settings.enabled === false) {
      els.standbyBox.className = "standby-box warn";
      els.standbyBox.innerHTML =
        "<strong>已暂停响应（总开关已关闭）</strong><br/>扩展保持连接状态，但会忽略 imgen 下发的抢卡指令。需要恢复时请去“设置”打开总开关。";
    } else if (state.wsState === "authenticated") {
      els.standbyBox.className = "standby-box";
      const last = state.lastResult;
      const lastHint = last
        ? `<div class="step-sub" style="margin-top:4px">上次记录：${
            last.outcome === "adopted"
              ? `已抢到 ${escapeHtml(last.gpu)} 并交给 imgen 接管`
              : escapeHtml(last.detail || last.outcome)
          }</div>`
        : "";
      els.standbyBox.innerHTML = `<strong>待命：已连接 imgen，等待指令</strong>${lastHint}`;
    } else {
      els.standbyBox.className = "standby-box err";
      els.standbyBox.innerHTML = `<strong>未连上 imgen</strong><div class="step-sub" style="margin-top:3px">${escapeHtml(
        state.wsError || "请检查设置中的服务端地址与共享令牌"
      )}</div>`;
    }
  } else {
    els.standbySection.style.display = "none";
    els.timelineSection.style.display = "block";
    els.planCard.style.display = "block";
    els.btnManualStart.disabled = true;

    // Timeline
    const steps = buildTimelineSteps(job, settings);
    els.timeline.innerHTML = steps
      .map(
        (s) => `
      <div class="step ${s.cls}">
        <div class="dot">${s.mark}</div>
        <div>
          <div>${escapeHtml(s.label)}</div>
          ${s.sub ? `<div class="step-sub">${escapeHtml(s.sub)}</div>` : ""}
        </div>
      </div>`
      )
      .join("");

    // Pause banner
    if (job.pausedForCaptcha || job.pausedForDowngradeDecision || job.state === "blocked" || job.pauseReason === "rate_limit") {
      els.pauseBanner.style.display = "block";
      els.pauseActions.innerHTML = "";
      if (job.pausedForCaptcha) {
        els.pauseHead.textContent = "已暂停：检测到人机验证";
        els.pauseText.textContent =
          job.pauseUserAction || "请切到专用 Notebook 标签页手动完成验证码，完成后点击下方按钮恢复。";
        const btn = document.createElement("button");
        btn.className = "primary";
        btn.textContent = "我已完成验证，继续";
        btn.onclick = async () => {
          btn.disabled = true;
          await sendBg("resume_captcha");
          setTimeout(refresh, 300);
        };
        els.pauseActions.appendChild(btn);
      } else if (job.pausedForDowngradeDecision) {
        els.pauseHead.textContent = `已暂停：分到不可接受的卡 (${job.gpu})`;
        els.pauseText.textContent = job.pauseUserAction || "请决定是保留当前卡还是删除运行时继续抢。";
        const btnKeep = document.createElement("button");
        btnKeep.textContent = "保留当前卡（停止抢卡）";
        btnKeep.onclick = async () => {
          await sendBg("decision_keep_downgraded");
          setTimeout(refresh, 300);
        };
        const btnDel = document.createElement("button");
        btnDel.className = "danger";
        btnDel.textContent = "断开并删除运行时（继续抢）";
        btnDel.onclick = async () => {
          btnDel.disabled = true;
          await sendBg("decision_delete_downgraded");
          setTimeout(refresh, 300);
        };
        els.pauseActions.appendChild(btnKeep);
        els.pauseActions.appendChild(btnDel);
      } else if (job.pauseReason === "rate_limit") {
        els.pauseHead.textContent = "冷却等待：达到每小时安全上限";
        els.pauseText.textContent = job.pauseUserAction || "将在冷却结束后自动继续，无需操作。";
      } else {
        els.pauseHead.textContent = "已暂停：无法继续执行";
        els.pauseText.textContent = job.pauseUserAction || job.detail || "请检查专用 Notebook 页面状态。";
      }
    } else {
      els.pauseBanner.style.display = "none";
    }

    // Plan comparison
    const sp = job.serverPlan || {};
    const ep = job.effectivePlan || {};
    els.planBadge.textContent = job.manual ? "手动测试" : "imgen 指令";
    els.planBadge.className = job.manual ? "pill warn" : "pill ok";
    els.serverPlanText.innerHTML = [
      `想要的卡：<strong>${escapeHtml((sp.targets || job.targets || []).join(" / "))}</strong>`,
      `可接受：<strong>${escapeHtml((sp.accept || job.accept || []).join(" / "))}</strong>`,
      `点选顺序：<strong>${escapeHtml((sp.select_order || job.select_order || []).join(" → "))}</strong>`,
      `最长等待：<strong>${sp.max_minutes || job.max_minutes} 分钟</strong>`,
    ].join(" ｜ ");

    const minS = Math.round((ep.actionDelayMinMs || settings.actionDelayMinMs || 2000) / 1000);
    const maxS = Math.round((ep.actionDelayMaxMs || settings.actionDelayMaxMs || 5000) / 1000);
    const swMin = Math.round((ep.tierSwitchMinS || settings.tierSwitchMinS || 180) / 60);
    const swMax = Math.round((ep.tierSwitchMaxS || settings.tierSwitchMaxS || 240) / 60);
    els.localLimitText.innerHTML = [
      `操作间隔：<strong>${minS}–${maxS} 秒</strong>`,
      `切档冷却：<strong>${swMin}–${swMax} 分钟</strong>`,
      `每小时上限：<strong>${ep.maxAttemptsPerHour || settings.maxAttemptsPerHour || 6} 次</strong>`,
    ].join(" ｜ ");

    if (ep.policyAdjusted) {
      els.policyAdjustedNote.style.display = "block";
      els.policyAdjustedNote.textContent = `按扩展限制执行：${ep.adjustmentNote}`;
    } else {
      els.policyAdjustedNote.style.display = "none";
    }
  }

  // Logs (up to 200)
  const list = Array.isArray(state.logs) ? state.logs : [];
  els.logCount.textContent = String(list.length);
  if (!list.length) {
    els.logsList.innerHTML = '<div class="empty-log">暂无操作记录</div>';
  } else {
    els.logsList.innerHTML = list
      .map((item) => {
        if (typeof item === "string") {
          return `<div class="log-item">${escapeHtml(item)}</div>`;
        }
        const cls = item.level || "info";
        return `<div class="log-item ${cls}"><span class="t">${escapeHtml(item.time || "")}</span>${escapeHtml(
          item.text || ""
        )}</div>`;
      })
      .join("");
  }
}

function getPreviewMockState() {
  const now = Date.now();
  return {
    ok: true,
    version: chrome.runtime.getManifest().version,
    wsState: "authenticated",
    wsError: "",
    attemptsLastHour: 2,
    settings: {
      detectedAccount: "user@example.com",
      enabled: true,
      autoDeleteDowngraded: true,
      maxAttemptsPerHour: 6,
      tierSwitchMinS: 180,
      tierSwitchMaxS: 240,
      roundIntervalMinS: 300,
      actionDelayMinMs: 2000,
      actionDelayMaxMs: 5000,
    },
    activeJob: {
      request_id: "demo-preview",
      manual: false,
      state: "connecting",
      gpu: null,
      attempt: 1,
      round: 1,
      tierIndex: 0,
      currentTier: "H100",
      nextTier: "G4",
      detail: "已点击连接，等待 Colab 分配 H100",
      targets: ["H100", "A100"],
      accept: ["H100", "A100", "G4"],
      select_order: ["H100", "G4"],
      interval_s: 300,
      max_minutes: 40,
      serverPlan: {
        targets: ["H100", "A100"],
        accept: ["H100", "A100", "G4"],
        select_order: ["H100", "G4"],
        interval_s: 60,
        max_minutes: 40,
      },
      effectivePlan: {
        interval_s: 300,
        tierSwitchMinS: 180,
        tierSwitchMaxS: 240,
        maxAttemptsPerHour: 6,
        actionDelayMinMs: 2000,
        actionDelayMaxMs: 5000,
        policyAdjusted: true,
        adjustmentNote: "imgen 要求轮间间隔 60 秒，按扩展限制 300 秒执行",
      },
      started_at: now - 133000,
      stepStartedAt: now - 133000,
      nextStepAt: 0,
      pausedForCaptcha: false,
      pausedForDowngradeDecision: false,
    },
    logs: [
      { time: "21:05", level: "info", text: "已点击连接，等待 Colab 分配 H100" },
      { time: "21:03", level: "destructive", text: "删除了运行时（分到 L4，不在可接受列表 H100/A100/G4）" },
      { time: "21:00", level: "info", text: "收到 imgen 抢卡指令：按 H100 → G4 点选，可接受 H100/A100/G4，最长 40 分钟（轮间间隔按扩展限制 300s 执行）" },
      { time: "20:58", level: "success", text: "已连上 imgen 服务端（版本 1.0.0），进入待命" },
    ],
  };
}

async function refresh() {
  if (previewMode === "grabbing") {
    render(getPreviewMockState());
    return;
  }
  const st = await sendBg("get_state");
  render(st);
}

function askConfirm(text, onYes) {
  pendingConfirmAction = onYes;
  els.confirmText.textContent = text;
  els.confirmBox.style.display = "block";
}

function hideConfirm() {
  pendingConfirmAction = null;
  els.confirmBox.style.display = "none";
}

els.btnConfirmNo.addEventListener("click", hideConfirm);
els.btnConfirmYes.addEventListener("click", async () => {
  const fn = pendingConfirmAction;
  hideConfirm();
  if (fn) await fn();
  setTimeout(refresh, 300);
});

els.btnAbout.addEventListener("click", () => {
  chrome.tabs.create({ url: chrome.runtime.getURL("options.html#about") });
});

els.btnOptions.addEventListener("click", () => {
  chrome.runtime.openOptionsPage();
});

els.btnReconnect.addEventListener("click", async () => {
  await sendBg("reconnect_ws");
  setTimeout(refresh, 300);
});

els.btnStopActive.addEventListener("click", async () => {
  await sendBg("manual_stop", { releaseIfConnected: true });
  setTimeout(refresh, 300);
});

els.btnClearLogs.addEventListener("click", async () => {
  await sendBg("clear_logs");
  setTimeout(refresh, 200);
});

els.btnManualStart.addEventListener("click", () => {
  const tier = els.selectTier.value;
  const accept = els.acceptList.value
    .split(",")
    .map((s) => s.trim().toUpperCase())
    .filter(Boolean);
  const maxRounds = Math.max(1, Number(els.maxRounds.value || 1));
  const intervalS = Math.max(60, Number(els.intervalS.value || 300));
  askConfirm(
    `确认发起手动测试？将在专用 Notebook 点选 ${tier} 并发起真实连接（会真实消耗 Colab 算力点）。`,
    async () => {
      await sendBg("manual_start", {
        selectOrder: [tier],
        accept: accept.length ? accept : [tier],
        maxRounds,
        intervalS,
      });
    }
  );
});

els.btnManualRelease.addEventListener("click", () => {
  askConfirm("确认断开并删除专用 Notebook 当前连接的运行时？（若该运行时正在被使用将会中断）", async () => {
    await sendBg("manual_release");
  });
});

refresh();
setInterval(refresh, 1000);
