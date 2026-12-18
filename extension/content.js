// imgen Colab GPU Grabber - Content Script (ISOLATED world)
// Adapted from liraelcelebrate-beep/colab-gpu-grabber (MIT License).
// Strictly passive & human-paced: only acts when explicitly commanded by background.js on the dedicated notebook tab.
(() => {
  "use strict";
  if (window.__imgenGrabberContentLoaded) return;
  window.__imgenGrabberContentLoaded = true;

  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  let delayRange = { minMs: 2000, maxMs: 5000 };

  function loadDelayRange() {
    try {
      chrome.storage.local.get(["actionDelayMinMs", "actionDelayMaxMs"], (d) => {
        const minMs = Math.max(1000, Number(d?.actionDelayMinMs || 2000));
        const maxMs = Math.max(minMs, Number(d?.actionDelayMaxMs || 5000));
        delayRange = { minMs, maxMs };
      });
    } catch {}
  }
  loadDelayRange();
  try {
    chrome.storage.onChanged.addListener((changes, area) => {
      if (area === "local" && (changes.actionDelayMinMs || changes.actionDelayMaxMs)) {
        loadDelayRange();
      }
    });
  } catch {}

  const humanDelay = (minMs = null, maxMs = null) => {
    const lo = Math.max(800, minMs != null ? minMs : delayRange.minMs);
    const hi = Math.max(lo, maxMs != null ? maxMs : delayRange.maxMs);
    const ms = Math.floor(lo + Math.random() * (hi - lo));
    return sleep(ms);
  };

  function deepAll(sel, root = document, out = []) {
    if (!root) return out;
    if (root.nodeType === 1 && root.shadowRoot) deepAll(sel, root.shadowRoot, out);
    root.querySelectorAll(sel).forEach((e) => out.push(e));
    root.querySelectorAll("*").forEach((e) => e.shadowRoot && deepAll(sel, e.shadowRoot, out));
    return out;
  }

  const parentOf = (el) => el.parentElement || (el.getRootNode && el.getRootNode().host) || null;

  function onScreen(el, minW = 4, minH = 4) {
    if (!el || !el.getBoundingClientRect) return false;
    const r = el.getBoundingClientRect();
    if (r.width < minW || r.height < minH) return false;
    if (r.bottom <= 0 || r.right <= 0 || r.top >= innerHeight || r.left >= innerWidth) return false;
    for (let p = el; p && p.nodeType === 1; p = parentOf(p)) {
      const cs = getComputedStyle(p);
      if (cs.display === "none" || cs.visibility === "hidden" || Number(cs.opacity) < 0.05) return false;
    }
    return true;
  }

  function ownText(el) {
    let t = "";
    for (const n of el.childNodes) if (n.nodeType === 3) t += n.textContent;
    return t.replace(/\s+/g, " ").trim();
  }

  function deepText(root, maxLen = 4000) {
    if (!root) return "";
    let out = "";
    const visited = new Set();
    const walk = (n) => {
      if (!n || out.length >= maxLen || visited.has(n)) return;
      visited.add(n);
      if (n.nodeType === 3) {
        const s = n.textContent.replace(/\s+/g, " ").trim();
        if (s) out += (out ? " " : "") + s;
        return;
      }
      if (n.nodeType !== 1 && n.nodeType !== 11) return;
      if (n.tagName === "STYLE" || n.tagName === "SCRIPT") return;
      if (n.tagName === "SLOT" && typeof n.assignedNodes === "function") {
        for (const a of n.assignedNodes({ flatten: true })) walk(a);
        return;
      }
      if (n.shadowRoot) walk(n.shadowRoot);
      for (const c of n.childNodes) walk(c);
    };
    walk(root);
    return out;
  }

  const textOf = (el) => deepText(el);
  const BTN_SEL =
    "button, md-text-button, md-filled-button, md-outlined-button, md-icon-button, mwc-button, [role=button], [role=menuitem]";

  function matchControlText(el, re) {
    if (re.test(ownText(el))) return true;
    if (el.matches?.(BTN_SEL)) {
      const t = textOf(el);
      if (t && t.length <= 50 && re.test(t)) return true;
    }
    return false;
  }

  function findIn(root, re) {
    const hits = deepAll("*", root).filter((e) => matchControlText(e, re) && onScreen(e));
    return hits.length ? hits[hits.length - 1] : null;
  }

  function findFirstIn(root, re) {
    const hits = deepAll("*", root).filter((e) => matchControlText(e, re) && onScreen(e));
    return hits.length ? hits[0] : null;
  }

  const find = (re) => findIn(document, re);

  async function waitFind(re, ms = 6000, root = document) {
    for (const end = Date.now() + ms; Date.now() < end; await sleep(600)) {
      const el = findIn(root, re);
      if (el) return el;
    }
    return null;
  }

  function fire(el) {
    if (!el) return;
    const r = el.getBoundingClientRect();
    const o = {
      bubbles: true,
      composed: true,
      cancelable: true,
      view: window,
      clientX: r.left + r.width / 2,
      clientY: r.top + r.height / 2,
    };
    for (const t of ["pointerdown", "mousedown", "pointerup", "mouseup", "click"]) {
      el.dispatchEvent(new (t.startsWith("pointer") ? PointerEvent : MouseEvent)(t, o));
    }
  }

  const clickable = (el) => (el?.closest && el.closest(BTN_SEL)) || el;
  const pressEscape = () =>
    document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true, composed: true }));

  function dialogOf(el) {
    for (let p = el, i = 0; p && i < 40; i++, p = parentOf(p)) {
      if (
        p.matches &&
        p.matches(
          "md-dialog, mwc-dialog, paper-dialog, colab-dialog, colab-sessions-dialog, colab-recaptcha-dialog, dialog, [role=dialog], [role=alertdialog]"
        )
      ) {
        return p;
      }
    }
    return null;
  }

  function isInsideRecaptchaBadge(el) {
    for (let p = el, i = 0; p && i < 15; i++, p = parentOf(p)) {
      if (p.classList?.contains("grecaptcha-badge")) return true;
    }
    return false;
  }

  function inspectBridge() {
    try {
      document.dispatchEvent(new CustomEvent("imgen-grabber:inspect"));
      const raw = document.documentElement.getAttribute("data-imgen-grabber-state");
      return raw ? JSON.parse(raw) : null;
    } catch {
      return null;
    }
  }

  function bridgeAction(cmd, params = {}, timeoutMs = 8000) {
    return new Promise((resolve) => {
      let done = false;
      const finish = (val) => {
        if (done) return;
        done = true;
        clearTimeout(timer);
        document.removeEventListener("imgen-grabber:action-done", onDone);
        resolve(val);
      };
      const onDone = () => {
        try {
          const raw = document.documentElement.getAttribute("data-imgen-grabber-action-res");
          finish(raw ? JSON.parse(raw) : { ok: false, error: "empty_response" });
        } catch (e) {
          finish({ ok: false, error: String(e) });
        }
      };
      const timer = setTimeout(() => finish({ ok: false, error: "bridge_timeout" }), timeoutMs);
      document.addEventListener("imgen-grabber:action-done", onDone, { once: true });
      try {
        document.documentElement.setAttribute("data-imgen-grabber-action", JSON.stringify({ cmd, ...params }));
        document.dispatchEvent(new CustomEvent("imgen-grabber:action"));
      } catch (e) {
        finish({ ok: false, error: String(e) });
      }
    });
  }

  function detectAccountEmail() {
    try {
      const candidates = deepAll('a[aria-label*="@"], button[aria-label*="@"], [title*="@"]');
      for (const el of candidates) {
        const txt = (el.getAttribute("aria-label") || "") + " " + (el.getAttribute("title") || "");
        const m = txt.match(/[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}/);
        if (m) return m[0];
      }
    } catch {}
    return "";
  }

  function isLoggedOut() {
    if (location.hostname.includes("accounts.google.com")) return true;
    const signInBtn = find(/^(登录|Sign in)$/i);
    if (signInBtn && !document.querySelector("colab-connect-button")) return true;
    return false;
  }

  function connText() {
    const b = document.querySelector("colab-connect-button");
    if (!b) return "";
    const aria = deepAll("[aria-label], [title], [tooltiptext], [message]", b)
      .map(
        (e) =>
          (e.getAttribute("aria-label") || "") +
          " " +
          (e.getAttribute("title") || "") +
          " " +
          (e.getAttribute("tooltiptext") || "") +
          " " +
          (e.getAttribute("message") || "")
      )
      .join(" ");
    return (deepText(b) + " " + aria).replace(/\s+/g, " ").trim();
  }

  function connBtnVisibleText() {
    const b = document.querySelector("colab-connect-button");
    return b ? deepText(b) : "";
  }

  let lastDisconnectAt = 0;

  function connState() {
    const br = inspectBridge();
    if (br?.connectState) {
      if (br.connectState === "connected") return "connected";
      if (br.connectState === "connecting" || br.connectState === "restarting") return "connecting";
      if (br.connectState === "disconnected") return "disconnected";
    }
    const vis = connBtnVisibleText();
    const full = connText();
    if (!vis && !full) return "unknown";
    if (
      /重新连接|Reconnect|点击即可连接|Click to connect|连接到新的运行时|Connect to a new runtime/i.test(full) &&
      !/磁盘|Disk|RAM.*磁盘|RAM.*Disk/i.test(vis)
    ) {
      return "disconnected";
    }
    if (/正在|连接中|Connecting|Allocating|分配|初始化|Initializing/i.test(vis)) return "connecting";
    if (/磁盘|Disk|已连接到|Connected to/i.test(full) && !/^(连接|Connect)\b/i.test(vis)) return "connected";
    if (/连接|Connect/i.test(vis)) return "disconnected";
    return "unknown";
  }

  const KNOWN_GPU_RE = /\b(H100|RTX\s*PRO\s*6000|G4|A100|L4|T4|V100|P100|v6e-\d+|v5e-\d+)\b/i;

  function normalizeModel(raw) {
    if (!raw) return "";
    const s = String(raw).trim();
    if (/H100|^gpu-h100-/i.test(s)) return "H100";
    if (/\bG4\b|RTX\s*PRO\s*6000|^gpu-g4-/i.test(s)) return "G4";
    if (/A100|^gpu-a100-/i.test(s)) return "A100";
    if (/\bL4\b|^gpu-l4-/i.test(s)) return "L4";
    if (/\bT4\b|^gpu-t4-/i.test(s)) return "T4";
    if (/V100|^gpu-v100-/i.test(s)) return "V100";
    if (/P100|^gpu-p100-/i.test(s)) return "P100";
    if (/v6e/i.test(s)) return "v6e TPU";
    if (/v5e/i.test(s)) return "v5e TPU";
    if (/^CPU$|^cpu-/i.test(s)) return "CPU";
    const idM = s.match(/^(?:gpu|tpu)-([a-z0-9]+)-/i);
    if (idM) return normalizeModel(idM[1]);
    return s;
  }

  function assignedGpu(allowCpuFallback = false) {
    if (connState() !== "connected") return "";
    const bridge = inspectBridge();
    if (bridge?.current) {
      if (bridge.current.model) return normalizeModel(bridge.current.model);
      const idMatch = (bridge.current.managedId || "").match(/^(?:gpu|tpu)-([a-z0-9]+)-/i);
      if (idMatch) return normalizeModel(idMatch[1].toUpperCase());
      if (/^cpu-/i.test(bridge.current.managedId || "") || /^CPU$/i.test(bridge.current.accel || "")) return "CPU";
    }

    const ct = connText();
    const mTop = ct.match(KNOWN_GPU_RE);
    if (mTop) return normalizeModel(mTop[1]);

    for (const el of deepAll("button, [role=button], md-text-button, colab-status-bar *")) {
      const t = textOf(el);
      const m = t.match(/^(.+?)\s*[（(]Python\s*3[）)]$/i);
      if (m) {
        const norm = normalizeModel(m[1]);
        if (norm && norm !== m[1]) return norm;
        const mSub = m[1].match(KNOWN_GPU_RE);
        if (mSub) return normalizeModel(mSub[1]);
      }
      const mGpu = t.match(KNOWN_GPU_RE);
      if (mGpu && /RAM|Python|GPU|TPU/i.test(t)) return normalizeModel(mGpu[1]);
    }

    const usage = document.querySelector("colab-usage-display");
    if (usage) {
      const mUsage = textOf(usage).match(KNOWN_GPU_RE);
      if (mUsage) return normalizeModel(mUsage[1]);
    }

    const lr = bridge?.net?.lastResources;
    if (lr && lr.at >= lastDisconnectAt && Date.now() - lr.at < 30000) {
      if (Array.isArray(lr.gpuNames) && lr.gpuNames.length) {
        const mRes = normalizeModel(lr.gpuNames[0]);
        if (mRes) return mRes;
      }
    }

    const la = bridge?.net?.lastAssignOk;
    if (la && la.at >= lastDisconnectAt && Date.now() - la.at < 180000) {
      if (la.model) return normalizeModel(la.model);
      const idM = (la.managedId || "").match(/^(?:gpu|tpu)-([a-z0-9]+)-/i);
      if (idM) return normalizeModel(idM[1].toUpperCase());
    }

    if (allowCpuFallback) {
      if (/\(\s*GPU\s*\)|\bGPU\b/i.test(ct)) return "GPU_UNKNOWN";
      if (/\(\s*TPU\s*\)|\bTPU\b/i.test(ct)) return "TPU_UNKNOWN";
      if (lr && lr.at >= lastDisconnectAt && Array.isArray(lr.gpuNames) && lr.gpuNames.length === 0) return "CPU";
      if (/Google Compute Engine|Python\s*3/i.test(ct)) return "CPU";
    }
    return "";
  }

  async function waitAssignedGpu(ms = 9000) {
    for (const end = Date.now() + ms; Date.now() < end; await sleep(1500)) {
      const g = assignedGpu(false);
      if (g) return g;
    }
    return "";
  }

  // Passive-only GPU confirmation (never initiates Colab RPCs)
  async function confirmAssignedGpu(ms = 12000) {
    const confirmed = await waitAssignedGpu(ms);
    if (confirmed) return confirmed;
    return assignedGpu(true);
  }

  function isShadowDescendant(ancestor, node) {
    for (let p = node, i = 0; p && i < 40; i++, p = parentOf(p)) {
      if (p === ancestor) return true;
    }
    return false;
  }

  function dialogOnScreen(el, minW = 80, minH = 40) {
    if (!el) return false;
    if (onScreen(el, minW, minH)) return true;
    // Material Web 3 的 <md-dialog> 默认使用 display: contents，宿主自身 getBoundingClientRect() 为 0x0，
    // 需检查其 shadowRoot 内部 <dialog> 或可见子容器。
    try {
      const cs = getComputedStyle(el);
      if (cs.display === "none" || cs.visibility === "hidden" || Number(cs.opacity) < 0.05) {
        return false;
      }
      if (cs.display === "contents") {
        if (el.shadowRoot) {
          for (const inner of el.shadowRoot.querySelectorAll("dialog, [role=dialog], [role=alertdialog], .container, .scroller, div")) {
            if (onScreen(inner, minW, minH)) return true;
          }
        }
        for (const child of el.children || []) {
          if (onScreen(child, minW, minH)) return true;
        }
      }
    } catch {}
    return false;
  }

  function activeDialogs() {
    const candidates = deepAll(
      "mwc-dialog, md-dialog, paper-dialog, colab-dialog, colab-recaptcha-dialog, dialog, [role=dialog], [role=alertdialog]"
    );
    const uniq = [];
    for (const el of candidates) {
      const isOpen =
        el.open === true ||
        el.hasAttribute?.("open") ||
        el.getAttribute?.("aria-hidden") === "false" ||
        el.getAttribute?.("role") === "alertdialog" ||
        el.getAttribute?.("role") === "dialog" ||
        el.tagName === "COLAB-RECAPTCHA-DIALOG";
      if (!isOpen || !dialogOnScreen(el, 80, 40)) continue;
      if (!uniq.some((u) => isShadowDescendant(u, el) || isShadowDescendant(el, u))) uniq.push(el);
    }
    return uniq;
  }

  // 断开前的无活动确认提示（尚未断开）
  const INACTIVITY_PROMPT_RE =
    /是否仍在使用|您还在吗|are you still there|still there\?/i;

  // 已因无活动/空闲超时而断开连接（中英文 Colab 对话框）
  const INACTIVITY_DISCONNECT_RE =
    /(?:因长时间(?:没有|未)活动|长时间(?:没有|未)活动|因不活动|由于不活动|空闲超时).*(?:已断开|断开连接|已终止|已回收)|(?:已断开|断开连接|已终止).*(?:没有活动|未活动|不活动|空闲超时)|due to inactivity|disconnected.*inactiv|inactiv.*disconnect|idle timeout.*disconnect|runtime.*disconnected.*inactiv/i;

  const CAPTCHA_TEXT_RE =
    /captcha|recaptcha|机器人|robot|人机验证|请证明您不是|证明你不是|verify you are human|verify it'?s you|not a robot|异常流量|unusual traffic|security check|安全验证/i;

  const DISCONNECT_DIALOG_RE =
    /代码执行程序已断开连接|运行时已断开|已断开连接|会话已终止|会话已崩溃|runtime disconnected|session crashed|your session crashed|disconnected from runtime|runtime recycled|后端已终止/i;

  function classifyDialog(d) {
    const text = textOf(d).slice(0, 600);
    if (!text) return null;
    if (/^(更改运行时类型|Change runtime type|正在进行的会话|Active sessions)/i.test(text)) return null;
    if (INACTIVITY_DISCONNECT_RE.test(text)) return { kind: "inactivity_disconnect", text };
    if (INACTIVITY_PROMPT_RE.test(text)) return { kind: "inactivity", text };
    if (CAPTCHA_TEXT_RE.test(text)) return { kind: "captcha", text };
    if (/启用浏览器通知|browser notifications|在“设置”中启用/i.test(text)) return { kind: "benign_notice", text };
    if (
      d.classList?.contains("dismiss-runtime-warning") ||
      /更改运行时属性可能会终止当前会话|Changing runtime attributes may terminate/i.test(text)
    ) {
      return { kind: "runtime_warning", text };
    }
    if (/太多有效会话|有效会话过多|too many active sessions|terminate other sessions|管理有效会话/i.test(text)) {
      return { kind: "too_many_sessions", text };
    }
    if (/计算单元不足|没有计算单元|out of compute units|insufficient compute units|购买更多计算单元/i.test(text)) {
      return { kind: "quota", text };
    }
    if (
      /无法连接到\s*GPU|无法连接.*后端|无法分配后端|cannot connect to gpu|can't connect to gpu|不可用|unavailable|not available|没有可用的|out of capacity|暂缺/i.test(
        text
      )
    ) {
      return { kind: "unavailable", text };
    }
    if (/使用限制|用量限制|usage limit|配额|quota exceeded/i.test(text)) {
      return { kind: "quota", text };
    }
    if (DISCONNECT_DIALOG_RE.test(text)) {
      return { kind: "disconnect_reason", text };
    }
    if (/登录|sign in|session expired|会话已过期/i.test(text)) {
      return { kind: "blocked", text };
    }
    return { kind: "unknown", text };
  }

  function detectBlocker() {
    // 1. Dedicated Colab reCAPTCHA dialog component
    const colabRecaptcha = deepAll("colab-recaptcha-dialog").find((el) => onScreen(el, 80, 40));
    if (colabRecaptcha) {
      return { kind: "captcha", text: "检测到 Colab reCAPTCHA 对话框，已暂停等待人工处理", el: colabRecaptcha };
    }

    // 2. Visible reCAPTCHA challenge iframe (bframe / enterprise / challenge)
    if (
      deepAll(
        'iframe[src*="recaptcha"][src*="bframe"], iframe[src*="recaptcha/enterprise"], iframe[title*="challenge" i], iframe[title*="验证"]'
      ).some((f) => onScreen(f, 100, 100))
    ) {
      return { kind: "captcha", text: "检测到人机验证挑战框（reCAPTCHA bframe），已暂停等待人工处理" };
    }

    // 3. Visible reCAPTCHA v2 checkbox iframe ("I'm not a robot", ~304x78) outside the passive corner badge
    if (
      deepAll('iframe[src*="recaptcha"][src*="anchor"], iframe[title="reCAPTCHA"]').some(
        (f) => !isInsideRecaptchaBadge(f) && onScreen(f, 120, 45)
      )
    ) {
      return { kind: "captcha", text: "检测到人机验证勾选框（reCAPTCHA checkbox），已暂停等待人工处理" };
    }

    // 4. Active modal dialogs
    const dialogs = activeDialogs();
    for (const d of dialogs) {
      const classified = classifyDialog(d);
      if (!classified) continue;
      return { kind: classified.kind, text: classified.text.slice(0, 160), el: d };
    }
    return null;
  }

  function closeMdDialog(dlg, action = "cancel") {
    if (!dlg) return;
    try {
      if (typeof dlg.close === "function") dlg.close(action);
    } catch {}
  }

  function dismissSafe(dlg) {
    if (!dlg) return false;
    const cancelBtn =
      findFirstIn(dlg, /^(取消|关闭|不|否|Cancel|Close|Dismiss|No)$/i) ||
      findIn(dlg, /^(取消|关闭|Cancel|Close|Dismiss)$/i);
    if (cancelBtn) {
      const target = clickable(cancelBtn);
      fire(target);
      setTimeout(() => {
        if (dlg.open !== false) closeMdDialog(dlg, "cancel");
      }, 400);
      return true;
    }
    const dlgText = textOf(dlg);
    if (/没有\s*GPU|不带\s*GPU|不使用\s*GPU|without\s+(a\s+)?gpu/i.test(dlgText)) {
      closeMdDialog(dlg, "cancel");
      pressEscape();
      return true;
    }
    const okBtn = findIn(dlg, /^(知道了|确定|好|OK|Got it)$/i);
    if (okBtn) {
      const target = clickable(okBtn);
      fire(target);
      setTimeout(() => {
        if (dlg.open !== false) closeMdDialog(dlg, "ok");
      }, 400);
      return true;
    }
    closeMdDialog(dlg, "cancel");
    pressEscape();
    return false;
  }

  function confirmWarningDialog(dlg) {
    if (!dlg) return false;
    const okBtn =
      dlg.querySelector?.('md-filled-button[value="ok"], [dialogaction="ok"], [value="ok"]') ||
      findIn(dlg, /^(确定|是|好|OK|Yes)$/i);
    if (okBtn) {
      const target = clickable(okBtn);
      fire(target);
      setTimeout(() => {
        if (dlg.open !== false) closeMdDialog(dlg, "ok");
      }, 400);
      return true;
    }
    return false;
  }

  async function openRuntimeMenuItem(re) {
    if (document.visibilityState === "hidden") {
      return "页面在后台不可见，跳过 UI 操作";
    }
    const menu = find(/^(代码执行程序|Runtime|运行时)$/);
    if (!menu) return "未找到顶部「代码执行程序 / Runtime」菜单";
    await humanDelay();
    fire(menu);
    await humanDelay();
    const item = await waitFind(re, 5000);
    if (!item) {
      pressEscape();
      return "菜单中未找到目标项";
    }
    const target = clickable(item);
    if (target.disabled || target.getAttribute?.("aria-disabled") === "true") {
      pressEscape();
      return "菜单项当前不可用(disabled)";
    }
    await humanDelay();
    fire(target);
    return "ok";
  }

  const TYPE_OPT_RE = {
    H100: /^H100(\s*GPU)?$/i,
    G4: /^(G4(\s*GPU)?|RTX\s*PRO\s*6000.*)$/i,
    A100: /^A100(\s*GPU)?$/i,
    L4: /^L4(\s*GPU)?$/i,
    T4: /^T4(\s*GPU)?$/i,
  };

  async function selectRuntimeType(gpuType, desiredShape = "hm") {
    if (isLoggedOut()) {
      return { ok: false, kind: "blocked", detail: "Colab 登录已失效" };
    }
    if (document.visibilityState === "hidden") {
      return { ok: false, kind: "waiting_visible", detail: "专用 Notebook 标签页处于后台隐藏状态，等待前台可见" };
    }
    const preBlk = detectBlocker();
    if (preBlk) {
      if (preBlk.kind === "captcha") return { ok: false, kind: "captcha", detail: preBlk.text };
      if (preBlk.kind === "benign_notice" || preBlk.kind === "unavailable") {
        await humanDelay(1500, 3000);
        dismissSafe(preBlk.el);
        await humanDelay(1500, 3000);
      }
    }

    const type = normalizeModel(gpuType).toUpperCase();
    const re = TYPE_OPT_RE[type];
    if (!re) {
      return { ok: false, kind: "blocked", detail: `不支持的目标 GPU 类型: ${gpuType}` };
    }

    // 硬保护：若专用 Notebook 已连接 GPU 运行时，绝不允许执行“更改运行时类型”（会断掉正在用的卡）
    if (connState() === "connected") {
      const curGpu = assignedGpu(false) || "";
      if (!curGpu || curGpu.toUpperCase() !== "CPU") {
        return {
          ok: false,
          kind: "already_connected",
          gpu: curGpu || null,
          detail: `专用 Notebook 已连接运行时${curGpu ? ` (${curGpu})` : ""}，禁止更改运行时类型`,
        };
      }
    }

    if (connState() === "disconnected") {
      const btnVis = connBtnVisibleText();
      const hasHighRam = /\b高\s*RAM\b|High-RAM/i.test(btnVis);
      if (
        (type === "H100" && /\bH100\b/i.test(btnVis)) ||
        (type === "G4" && /\bG4\b/i.test(btnVis)) ||
        (type === "A100" && /\bA100\b/i.test(btnVis) && hasHighRam === (desiredShape === "hm")) ||
        (type === "L4" && /\bL4\b/i.test(btnVis)) ||
        (type === "T4" && /\bT4\b/i.test(btnVis))
      ) {
        await humanDelay(1800, 3500);
        return { ok: true, skippedDialog: true, selected: type };
      }
    }

    const r = await openRuntimeMenuItem(/^(更改运行时类型|Change runtime type)$/i);
    if (r !== "ok") return { ok: false, kind: "blocked", detail: r };

    await humanDelay(1500, 3000);
    const opt = await waitFind(re, 6000);
    if (!opt) {
      pressEscape();
      await humanDelay(1200, 2200);
      return { ok: false, kind: "unavailable", detail: `当前账号未显示「${type}」选项` };
    }

    const dlg = dialogOf(opt) || document;
    let radio = null;
    for (let p = opt, i = 0; p && i < 6; i++, p = parentOf(p)) {
      const cand = p.matches?.("md-radio, mwc-radio, [role=radio], input[type=radio]")
        ? p
        : p.querySelector?.("md-radio, mwc-radio, [role=radio], input[type=radio]");
      if (cand) {
        radio = cand;
        break;
      }
    }

    if (radio && (radio.disabled || radio.getAttribute("aria-disabled") === "true")) {
      await humanDelay(1200, 2500);
      dismissSafe(dlg);
      await humanDelay(1200, 2500);
      return { ok: false, kind: "unavailable", detail: `当前账号未解锁「${type}」选项` };
    }

    await humanDelay();
    fire(opt);
    if (radio && !radio.checked && radio.getAttribute("aria-checked") !== "true") {
      await humanDelay();
      fire(radio);
    }
    await humanDelay();

    if (type === "A100" || type === "L4" || type === "T4") {
      const sw =
        deepAll("md-switch, [role=switch]", dlg)[0] ||
        (() => {
          const hrLabel = findIn(dlg, /^(高\s*RAM|High-RAM)$/i);
          return hrLabel ? parentOf(hrLabel)?.querySelector?.("md-switch, [role=switch], input[type=checkbox]") : null;
        })();
      if (sw && !sw.disabled && sw.getAttribute?.("aria-disabled") !== "true") {
        const isOn = Boolean(
          sw.selected === true ||
            sw.checked === true ||
            sw.hasAttribute?.("selected") ||
            sw.getAttribute?.("aria-checked") === "true"
        );
        const wantOn = desiredShape === "hm";
        if (isOn !== wantOn) {
          fire(sw);
          await humanDelay(1500, 3000);
        }
      }
    }

    const saveBtn =
      dlg.querySelector?.('md-filled-button[value="ok"], [dialogaction="ok"]') || findIn(dlg, /^(保存|Save)$/i);
    if (!saveBtn) {
      dismissSafe(dlg);
      return { ok: false, kind: "blocked", detail: "弹窗中未找到「保存 / Save」按钮" };
    }
    await humanDelay();
    fire(clickable(saveBtn));
    await humanDelay();

    for (let k = 0; k < 2; k++) {
      const warn = activeDialogs().find(
        (d) =>
          d.classList?.contains("dismiss-runtime-warning") ||
          /更改运行时属性可能会终止当前会话|Changing runtime attributes/i.test(textOf(d))
      );
      if (!warn) break;
      if (connState() === "disconnected" && !inspectBridge()?.current?.managedId) {
        await humanDelay(1500, 3000);
        confirmWarningDialog(warn);
        await humanDelay(1800, 3200);
      } else {
        break;
      }
    }
    await humanDelay(2000, 4000);
    return { ok: true, selected: type };
  }

  function clickConnect() {
    if (document.visibilityState === "hidden") return false;
    const b = document.querySelector("colab-connect-button");
    if (!b) return false;
    const inner = b.shadowRoot && b.shadowRoot.querySelector("#connect, colab-toolbar-button, button, [role=button]");
    const target = inner || b;
    fire(target);
    try {
      target.click?.();
    } catch {}
    return true;
  }

  let abortWaitRequested = false;

  async function connectAndWait(timeoutMs = 300000) {
    if (isLoggedOut()) {
      return { ok: false, kind: "blocked", detail: "Colab 登录已失效" };
    }
    const preBlk = detectBlocker();
    if (preBlk?.kind === "captcha") {
      return { ok: false, kind: "captcha", detail: preBlk.text };
    }

    abortWaitRequested = false;
    const startAt = Date.now();
    let sawConnecting = connState() === "connecting";
    let retriedClick = false;
    // Human-paced retry threshold: wait >= 60s (60-75s with jitter) before at most one retry click
    const retryAfterMs = 60000 + Math.floor(Math.random() * 15000);

    if (connState() === "disconnected") {
      if (document.visibilityState === "hidden") {
        return { ok: false, kind: "waiting_visible", detail: "标签页在后台隐藏，暂不点击连接" };
      }
      await humanDelay();
      const clicked = clickConnect();
      if (!clicked) return { ok: false, kind: "blocked", detail: "未找到 Colab 连接按钮" };
    }

    const deadline = Date.now() + Math.max(60000, timeoutMs);
    while (Date.now() < deadline) {
      if (abortWaitRequested) {
        return { ok: false, kind: "cancelled", detail: "等待连接被取消" };
      }

      const isHidden = document.visibilityState === "hidden";

      // Always detect captcha / blockers even if tab became hidden
      const blk = detectBlocker();
      if (blk) {
        if (blk.kind === "captcha") {
          return { ok: false, kind: "captcha", detail: blk.text };
        }
        if (!isHidden) {
          if (blk.kind === "benign_notice") {
            await humanDelay(1500, 3000);
            dismissSafe(blk.el);
            await humanDelay(1500, 3000);
            continue;
          }
          if (blk.kind === "runtime_warning") {
            await humanDelay(1500, 3000);
            confirmWarningDialog(blk.el);
            await humanDelay(1500, 3000);
            continue;
          }
          if (blk.kind === "unavailable") {
            await humanDelay(1500, 3000);
            dismissSafe(blk.el);
            await humanDelay(1500, 3000);
            return { ok: false, kind: "unavailable", detail: blk.text };
          }
          if (blk.kind === "quota" || blk.kind === "too_many_sessions" || blk.kind === "blocked") {
            await humanDelay(1500, 3000);
            dismissSafe(blk.el);
            return { ok: false, kind: blk.kind, detail: blk.text };
          }
        }
      }

      const st = connState();
      const br = inspectBridge();
      const recentFail = br?.net?.lastAssignFail && br.net.lastAssignFail.at >= startAt ? br.net.lastAssignFail : null;

      if (st === "connected") {
        const gpu = await confirmAssignedGpu(12000);
        return { ok: true, gpu: gpu || "UNKNOWN", connState: "connected" };
      }

      if (st === "connecting") {
        sawConnecting = true;
      } else if (st === "disconnected") {
        const elapsed = Date.now() - startAt;
        // Colab explicitly gave up and returned to disconnected after AssignFailure
        if (sawConnecting && recentFail) {
          return {
            ok: false,
            kind: "unavailable",
            detail: `Colab 分配失败后退回未连接 (HTTP ${recentFail.status}, code=${recentFail.code ?? "?"})`,
          };
        }
        // Only retry click once after >= 60s if still disconnected and page is visible
        if (!isHidden && !sawConnecting && !recentFail && !retriedClick && elapsed >= retryAfterMs) {
          retriedClick = true;
          await humanDelay(1500, 3000);
          clickConnect();
        } else if (!sawConnecting && !recentFail && retriedClick && elapsed >= retryAfterMs + 60000) {
          return { ok: false, kind: "blocked", detail: "点击连接并补点后仍未进入连接中状态" };
        }
      }

      // Low-frequency polling: 2.5-3.5s when visible, 6s when hidden
      if (isHidden) {
        await sleep(6000);
      } else {
        await humanDelay(2500, 3500);
      }
    }

    const br = inspectBridge();
    const recentFail = br?.net?.lastAssignFail && br.net.lastAssignFail.at >= startAt ? br.net.lastAssignFail : null;
    if (recentFail) {
      return {
        ok: false,
        kind: "unavailable",
        detail: `分配等待达上限且存在 AssignFailure (HTTP ${recentFail.status}, code=${recentFail.code ?? "?"})`,
      };
    }
    return { ok: false, kind: "timeout", detail: `连接分配等待超时 (${Math.round(timeoutMs / 1000)}s)` };
  }

  async function disconnectAndDelete({ force = false, protectedModels = [] } = {}) {
    if (connState() === "disconnected") {
      lastDisconnectAt = Date.now();
      return { ok: true, alreadyDisconnected: true };
    }

    // Human-paced pause before releasing downgraded runtime
    await humanDelay(3000, 6000);

    const direct = await bridgeAction("unassignCurrent", { force, protectedModels }, 10000);
    if (direct.blocked) {
      return {
        ok: false,
        blocked: true,
        actualModel: direct.actualModel || "",
        detail: direct.reason || "受保护卡型拒绝释放",
      };
    }
    if (direct.ok) {
      for (let i = 0; i < 12; i++) {
        if (connState() === "disconnected") {
          lastDisconnectAt = Date.now();
          return { ok: true, via: "kernel", releasedModel: direct.releasedModel || "" };
        }
        await sleep(1000);
      }
      lastDisconnectAt = Date.now();
      return { ok: connState() === "disconnected", via: "kernel", releasedModel: direct.releasedModel || "" };
    }

    // Fallback to Runtime menu
    const r = await openRuntimeMenuItem(/^(断开连接并删除运行时|Disconnect and delete runtime)$/i);
    if (r !== "ok") {
      return { ok: false, detail: r };
    }
    await humanDelay(1500, 3000);
    const yes = await waitFind(/^(是|确定|Yes|OK)$/i, 5000);
    if (yes) {
      await humanDelay(1000, 2200);
      fire(clickable(yes));
    }
    for (let i = 0; i < 12; i++) {
      if (connState() === "disconnected") {
        lastDisconnectAt = Date.now();
        return { ok: true, via: "menu" };
      }
      await sleep(1000);
    }
    return { ok: connState() === "disconnected", via: "menu", detail: "等待断开确认超时" };
  }

  // ---------------- Passive Always-On Page Observer (Read-Only, Never Intervenes) ----------------

  function currentEndpointId() {
    try {
      const br = inspectBridge();
      const id = br?.current?.managedId || br?.net?.lastAssignOk?.managedId || "";
      return typeof id === "string" ? id.trim() : "";
    } catch {
      return "";
    }
  }

  function collectVisibleDialogsForObserver() {
    const out = [];
    const colabRecaptcha = deepAll("colab-recaptcha-dialog").find((el) => onScreen(el, 80, 40));
    if (colabRecaptcha) {
      out.push({ kind: "captcha", text: textOf(colabRecaptcha).slice(0, 500) || "Colab reCAPTCHA dialog" });
    }
    if (
      deepAll(
        'iframe[src*="recaptcha"][src*="bframe"], iframe[src*="recaptcha/enterprise"], iframe[title*="challenge" i], iframe[title*="验证"]'
      ).some((f) => onScreen(f, 100, 100))
    ) {
      out.push({ kind: "captcha", text: "reCAPTCHA challenge iframe" });
    }
    for (const d of activeDialogs()) {
      const c = classifyDialog(d);
      if (!c) continue;
      if (!out.some((x) => x.kind === c.kind && x.text.slice(0, 80) === c.text.slice(0, 80))) {
        out.push({ kind: c.kind, text: c.text.slice(0, 600) });
      }
    }
    return out;
  }

  function emitObserverEvent(payload) {
    try {
      chrome.runtime.sendMessage({
        target: "imgen-grabber-bg",
        action: "page_observer_event",
        url: location.href,
        occurred_at: new Date().toISOString().replace(/\.\d{3}Z$/, "+00:00"),
        ...payload,
      });
    } catch {}
  }

  function startPassiveObserver() {
    let lastConn = null;
    let lastGpu = "";
    let lastEndpoint = "";
    let lastVis = document.visibilityState === "visible";
    let activeDialogMap = new Map(); // sig -> { kind, text, shownAt }
    let visDebounceTimer = null;
    let scanDebounceTimer = null;
    let initialReported = false;

    const buildContext = () => {
      const st = connState();
      const gpu = st === "connected" ? assignedGpu(false) : lastGpu;
      const ep = currentEndpointId() || lastEndpoint;
      return {
        conn_state: st,
        gpu: gpu || null,
        endpoint: ep || null,
        tab_visible: document.visibilityState === "visible",
      };
    };

    const runScan = () => {
      const ctx = buildContext();
      const st = ctx.conn_state;
      const curGpu = st === "connected" ? assignedGpu(false) : "";
      const curEp = currentEndpointId();
      if (curGpu) lastGpu = curGpu;
      if (curEp) lastEndpoint = curEp;

      // 1. 首次就绪上报 tab_loaded
      if (!initialReported) {
        initialReported = true;
        lastConn = st;
        emitObserverEvent({
          event_type: "tab_loaded",
          severity: "info",
          conn_state: st,
          gpu: curGpu || null,
          endpoint: curEp || null,
          tab_visible: ctx.tab_visible,
          summary: `专用 Notebook 页面已加载（连接态: ${st}${curGpu ? `, GPU: ${curGpu}` : ""}）`,
          detail_text: connBtnVisibleText().slice(0, 300),
          capture_screenshot: true,
          meta: { account: detectAccountEmail() || null, ready: Boolean(document.querySelector("colab-connect-button")) },
        });
      } else if (lastConn !== null && st !== lastConn) {
        // 2. 连接状态变化
        const prev = lastConn;
        lastConn = st;
        const dropped = prev === "connected" && st === "disconnected";
        emitObserverEvent({
          event_type: "conn_state_changed",
          severity: dropped ? "warning" : "info",
          conn_state: st,
          gpu: (st === "connected" ? curGpu : lastGpu) || null,
          endpoint: (curEp || lastEndpoint) || null,
          tab_visible: ctx.tab_visible,
          summary: dropped
            ? `Colab 网页连接断开（${lastGpu || "GPU"}: ${prev} → ${st}）`
            : `Colab 连接状态变更：${prev} → ${st}${curGpu ? `（${curGpu}）` : ""}`,
          detail_text: connText().slice(0, 500),
          capture_screenshot: dropped,
          meta: { prev_state: prev, next_state: st },
        });
      }

      // 3. 对话框出现与消失观测（只读，绝不点击关闭或确认）
      const visibleDialogs = collectVisibleDialogsForObserver();
      const nextMap = new Map();
      const nowMs = Date.now();

      for (const dlg of visibleDialogs) {
        const sig = `${dlg.kind}:${dlg.text.slice(0, 80)}`;
        nextMap.set(sig, dlg);
        if (!activeDialogMap.has(sig)) {
          activeDialogMap.set(sig, { ...dlg, shownAt: nowMs });
          let etype = "dialog_shown";
          let sev = "warning";
          let summary = `出现对话框（${dlg.kind}）`;
          if (dlg.kind === "inactivity_disconnect") {
            etype = "inactivity_disconnect";
            sev = "error";
            summary = "检测到 Colab 因长时间无活动已断开对话框（仅观测，未干预）";
          } else if (dlg.kind === "inactivity") {
            etype = "inactivity_prompt";
            sev = "warning";
            summary = "检测到 Colab 无活动/仍在使用提示（仅观测，未干预）";
          } else if (dlg.kind === "captcha") {
            etype = "captcha_prompt";
            sev = "warning";
            summary = "检测到 Colab 人机验证弹窗";
          } else if (dlg.kind === "benign_notice") {
            sev = "info";
            summary = "出现通知提示对话框";
          } else if (dlg.kind === "disconnect_reason") {
            sev = "error";
            summary = "检测到 Colab 断开/终止提示对话框";
          }
          emitObserverEvent({
            event_type: etype,
            severity: sev,
            conn_state: st,
            gpu: (curGpu || lastGpu) || null,
            endpoint: (curEp || lastEndpoint) || null,
            tab_visible: ctx.tab_visible,
            summary,
            detail_text: dlg.text,
            capture_screenshot: true,
            meta: { dialog_kind: dlg.kind },
          });
        }
      }

      for (const [sig, prevDlg] of Array.from(activeDialogMap.entries())) {
        if (!nextMap.has(sig)) {
          activeDialogMap.delete(sig);
          const durS = Math.max(0, Math.round((nowMs - prevDlg.shownAt) / 1000));
          emitObserverEvent({
            event_type: "dialog_dismissed",
            severity: "info",
            conn_state: st,
            gpu: (curGpu || lastGpu) || null,
            endpoint: (curEp || lastEndpoint) || null,
            tab_visible: ctx.tab_visible,
            summary: `对话框已消失（${prevDlg.kind}，持续 ${durS}s）`,
            detail_text: prevDlg.text.slice(0, 300),
            capture_screenshot: false,
            meta: { dialog_kind: prevDlg.kind, duration_s: durS },
          });
        }
      }
    };

    const scheduleScan = () => {
      if (scanDebounceTimer) return;
      scanDebounceTimer = setTimeout(() => {
        scanDebounceTimer = null;
        try {
          runScan();
        } catch {}
      }, 600);
    };

    document.addEventListener("visibilitychange", () => {
      const vis = document.visibilityState === "visible";
      if (vis === lastVis) return;
      if (visDebounceTimer) clearTimeout(visDebounceTimer);
      visDebounceTimer = setTimeout(() => {
        visDebounceTimer = null;
        const curVis = document.visibilityState === "visible";
        if (curVis === lastVis) return;
        lastVis = curVis;
        const ctx = buildContext();
        emitObserverEvent({
          event_type: "tab_visibility",
          severity: "info",
          conn_state: ctx.conn_state,
          gpu: ctx.gpu,
          endpoint: ctx.endpoint,
          tab_visible: curVis,
          summary: curVis ? "专用 Notebook 标签页切回前台可见" : "专用 Notebook 标签页进入后台隐藏",
          detail_text: "",
          capture_screenshot: false,
          meta: { visibility_state: document.visibilityState },
        });
      }, 2000);
    });

    try {
      const mo = new MutationObserver(() => scheduleScan());
      if (document.body) {
        mo.observe(document.body, { childList: true, subtree: true, attributes: true, attributeFilter: ["open", "aria-hidden", "class"] });
      }
    } catch {}

    // 初次延迟 3s 等待 Colab DOM 渲染完毕后上报，之后每 5s 轻量轮询状态
    setTimeout(() => {
      try {
        runScan();
      } catch {}
    }, 3000);
    setInterval(() => {
      try {
        runScan();
      } catch {}
    }, 5000);
  }

  startPassiveObserver();

  chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
    if (!msg || msg.target !== "imgen-grabber-content") return false;
    (async () => {
      try {
        switch (msg.action) {
          case "ping": {
            const st = connState();
            const blk = detectBlocker();
            sendResponse({
              ok: true,
              url: location.href,
              visible: document.visibilityState === "visible",
              ready: Boolean(document.querySelector("colab-connect-button")),
              loggedOut: isLoggedOut(),
              account: detectAccountEmail(),
              connState: st,
              gpu: st === "connected" ? assignedGpu(false) : "",
              blocker: blk ? { kind: blk.kind, text: blk.text } : null,
            });
            break;
          }
          case "select_runtime": {
            const res = await selectRuntimeType(msg.gpuType, msg.desiredShape || "hm");
            sendResponse(res);
            break;
          }
          case "connect_and_wait": {
            const res = await connectAndWait(msg.timeoutMs || 300000);
            sendResponse(res);
            break;
          }
          case "disconnect_and_delete": {
            const res = await disconnectAndDelete({
              force: Boolean(msg.force),
              protectedModels: Array.isArray(msg.protectedModels) ? msg.protectedModels : [],
            });
            sendResponse(res);
            break;
          }
          case "abort_connecting": {
            abortWaitRequested = true;
            const res = await bridgeAction("abortConnecting", {}, 4000);
            sendResponse(res);
            break;
          }
          case "click_inactivity_reconnect": {
            const t0 = Date.now();
            const blk0 = detectBlocker();
            if (blk0?.kind === "captcha") {
              sendResponse({ ok: false, reason: "captcha", detail: blk0.text, elapsed_ms: Date.now() - t0 });
              break;
            }
            const dlgs = activeDialogs();
            let targetDlg = null;
            for (const d of dlgs) {
              const c = classifyDialog(d);
              if (c?.kind === "inactivity_disconnect") {
                targetDlg = d;
                break;
              }
            }
            if (!targetDlg) {
              const stNow = connState();
              if (stNow === "connected") {
                sendResponse({
                  ok: true,
                  already_connected: true,
                  gpu: assignedGpu(false) || "",
                  endpoint: currentEndpointId() || "",
                  elapsed_ms: Date.now() - t0,
                });
              } else {
                sendResponse({ ok: false, reason: "dialog_not_found", conn_state: stNow, elapsed_ms: Date.now() - t0 });
              }
              break;
            }
            const btn =
              findIn(targetDlg, /^(重新连接|Reconnect)$/i) ||
              Array.from(targetDlg.querySelectorAll("md-text-button, md-filled-button, button, [role=button]")).find((b) =>
                /重新连接|Reconnect/i.test((b.textContent || "").trim())
              );
            if (!btn) {
              sendResponse({ ok: false, reason: "reconnect_button_not_found", elapsed_ms: Date.now() - t0 });
              break;
            }
            const clickTarget = clickable(btn);
            if (typeof clickTarget.click === "function") clickTarget.click();
            else fire(clickTarget);

            // 等待重连结果（最多 20 秒），遇验证码立即终止
            let connected = false;
            let gotGpu = "";
            let gotEndpoint = "";
            let stopReason = "timeout";
            for (const end = Date.now() + 20000; Date.now() < end; await sleep(800)) {
              const blk = detectBlocker();
              if (blk?.kind === "captcha") {
                stopReason = "captcha";
                break;
              }
              if (connState() === "connected") {
                connected = true;
                gotGpu = assignedGpu(false) || "";
                gotEndpoint = currentEndpointId() || "";
                if (gotEndpoint || Date.now() - t0 >= 4000) break;
              }
            }
            sendResponse({
              ok: connected,
              connected,
              gpu: gotGpu,
              endpoint: gotEndpoint,
              reason: connected ? "reconnected" : stopReason,
              elapsed_ms: Date.now() - t0,
            });
            break;
          }
          default:
            sendResponse({ ok: false, error: `unknown action: ${msg.action}` });
        }
      } catch (e) {
        sendResponse({ ok: false, error: e?.message || String(e) });
      }
    })();
    return true;
  });
})();
