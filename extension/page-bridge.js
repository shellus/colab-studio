// imgen Colab GPU Grabber - MAIN world bridge (page-bridge.js)
// Adapted from liraelcelebrate-beep/colab-gpu-grabber (MIT License).
// Strictly passive RPC observer: never initiates or replays Colab RPCs for GPU detection.
// Only invokes kernel.unassignCurrentVm / disconnect when explicitly commanded to delete a runtime.
(() => {
  "use strict";
  // 仅防同一页面重复注入；版本号以 manifest.json 为唯一来源
  if (window.__imgenGrabberBridgeLoaded) return;
  window.__imgenGrabberBridgeLoaded = true;

  const net = (window.__imgenGrabberNet = window.__imgenGrabberNet || {
    userInfo: null,
    assignments: null,
    lastAssignFail: null,
    lastAssignOk: null,
    lastResources: null,
  });

  const KNOWN_GPU_RE = /\b(H100|RTX\s*PRO\s*6000|G4|A100|L4|T4|V100|P100|v6e-\d+|v5e-\d+)\b/i;

  function normModel(raw) {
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
    if (idM) return normModel(idM[1]);
    return s;
  }

  function safeParseColabJson(text) {
    if (!text) return null;
    const cleaned = text.replace(/^\)\]\}'\s*\n?/, "").trim();
    if (!cleaned.startsWith("[") && !cleaned.startsWith("{")) return null;
    try {
      return JSON.parse(cleaned);
    } catch {
      return null;
    }
  }

  function observeRpc(url, status, bodyText) {
    if (!url || typeof url !== "string") return;
    try {
      if (url.includes("UserInfoService/GetUserInfo") && status === 200) {
        const d = safeParseColabJson(bodyText);
        if (Array.isArray(d)) {
          const gpuGroup = Array.isArray(d[2])
            ? d[2].find((g) => Array.isArray(g) && g[0] === 1 && Array.isArray(g[1]))
            : null;
          net.userInfo = {
            cu: typeof d[1] === "number" ? d[1] : null,
            unlockedGpus: gpuGroup ? gpuGroup[1].map(String) : [],
            burnRate: typeof d[4] === "number" ? d[4] : 0,
            activeCount: typeof d[5] === "number" ? d[5] : 0,
            at: Date.now(),
          };
        }
      } else if (url.includes("RuntimeService/ListAssignments") && status === 200) {
        const d = safeParseColabJson(bodyText);
        const list = Array.isArray(d) && Array.isArray(d[0]) ? d[0] : [];
        net.assignments = list
          .filter((a) => Array.isArray(a) && typeof a[0] === "string")
          .map((a) => {
            const managedId = String(a[0]);
            const model = normModel(String(a[3] || "")) || normModel(managedId);
            return {
              managedId,
              model,
              shape: /-hm-/i.test(managedId) || a[2] === 2 ? "hm" : "s",
            };
          });
      } else if (/RuntimeService\/(?:CreateAssignment|GetAssignment)/.test(url)) {
        if (url.includes("CreateAssignment") && status >= 400) {
          const codeMatch = bodyText && bodyText.match(/AssignFailure[^\d]*(\d+)/i);
          net.lastAssignFail = {
            status,
            code: codeMatch ? Number(codeMatch[1]) : null,
            snippet: String(bodyText || "").slice(0, 160),
            at: Date.now(),
          };
        } else if (status === 200) {
          const d = safeParseColabJson(bodyText);
          let entry = null;
          const row = Array.isArray(d) ? (Array.isArray(d[0]) ? d[0] : d) : null;
          if (row && typeof row[0] === "string") {
            const managedId = String(row[0]);
            const model = normModel(String(row[3] || "")) || normModel(managedId);
            entry = {
              managedId,
              variant: Number(row[1] || 0),
              shape: /-hm-/i.test(managedId) || Number(row[2] || 0) === 2 ? "hm" : "s",
              model,
              at: Date.now(),
            };
          } else {
            const idMatch = bodyText && bodyText.match(/(?:gpu|tpu)-[a-z0-9-]+/i);
            if (idMatch) {
              entry = {
                managedId: idMatch[0],
                model: normModel(idMatch[0]),
                shape: /-hm-/i.test(idMatch[0]) ? "hm" : "s",
                at: Date.now(),
              };
            }
          }
          if (entry) {
            net.lastAssignOk = entry;
          }
        }
      } else if (url.includes("/api/colab/resources") && status === 200) {
        const d = safeParseColabJson(bodyText);
        if (d && Array.isArray(d.gpus)) {
          net.lastResources = {
            gpuNames: d.gpus.map((g) => String(g?.name || "")).filter(Boolean),
            at: Date.now(),
          };
        }
      }
    } catch {}
  }

  const OBSERVE_RE =
    /UserInfoService\/GetUserInfo|RuntimeService\/(?:ListAssignments|CreateAssignment|GetAssignment)|\/api\/colab\/resources/;

  if (!window.__imgenOrigFetch && typeof window.fetch === "function") {
    window.__imgenOrigFetch = window.fetch;
    const origFetch = window.__imgenOrigFetch;
    window.fetch = function (...args) {
      const req = args[0];
      const url = typeof req === "string" ? req : req?.url || "";
      const p = origFetch.apply(this, args);
      if (url && OBSERVE_RE.test(url)) {
        p.then((res) => {
          try {
            res.clone().text().then((txt) => observeRpc(url, res.status, txt)).catch(() => {});
          } catch {}
        }).catch(() => {});
      }
      return p;
    };
  }

  if (!window.__imgenOrigXhrOpen) {
    window.__imgenOrigXhrOpen = XMLHttpRequest.prototype.open;
    window.__imgenOrigXhrSend = XMLHttpRequest.prototype.send;
    const origOpen = window.__imgenOrigXhrOpen;
    const origSend = window.__imgenOrigXhrSend;
    XMLHttpRequest.prototype.open = function (method, url, ...rest) {
      this.__imgenUrl = typeof url === "string" ? url : "";
      return origOpen.call(this, method, url, ...rest);
    };
    XMLHttpRequest.prototype.send = function (body, ...rest) {
      if (this.__imgenUrl && OBSERVE_RE.test(this.__imgenUrl)) {
        this.addEventListener("load", () => {
          try {
            observeRpc(this.__imgenUrl, this.status, typeof this.responseText === "string" ? this.responseText : "");
          } catch {}
        });
      }
      return origSend.call(this, body, ...rest);
    };
  }

  function extractModelFromObj(root, maxDepth = 4, seen = new WeakSet()) {
    if (!root || typeof root !== "object" || seen.has(root) || maxDepth < 0) return null;
    seen.add(root);

    const tun = root.tunnelEndpoint && typeof root.tunnelEndpoint === "object" ? root.tunnelEndpoint : root;
    if (
      tun &&
      typeof tun === "object" &&
      (tun.acceleratorModel ||
        tun.managedId ||
        (typeof tun.accelerator === "string" && /^(CPU|GPU|TPU)$/i.test(tun.accelerator)))
    ) {
      return {
        model: String(tun.acceleratorModel || ""),
        accel: String(tun.accelerator || ""),
        shape: String(tun.shape || ""),
        managedId: String(tun.managedId || ""),
      };
    }

    if (typeof root.tunnelUrl === "string" && /\/tun\/m\/([a-z0-9-]+)/i.test(root.tunnelUrl)) {
      const mId = root.tunnelUrl.match(/\/tun\/m\/([a-z0-9-]+)/i)[1];
      return {
        model: String(root.acceleratorModel || ""),
        accel: String(root.accelerator || ""),
        shape: "",
        managedId: mId,
      };
    }

    for (const key of ["endpoint", "session", "currentSession", "kernel", "assignment", "runtime", "notebookSettings"]) {
      try {
        if (root[key] && typeof root[key] === "object") {
          const hit = extractModelFromObj(root[key], maxDepth - 1, seen);
          if (hit) return hit;
        }
      } catch {}
    }
    return null;
  }

  function getKernel() {
    const btn = document.querySelector("colab-connect-button");
    return btn?.notebook?.getKernel?.() || null;
  }

  function inspectColabState() {
    const btn = document.querySelector("colab-connect-button");
    const k = getKernel();
    let current = null;

    try {
      const ep = k?.getEndpoint?.();
      if (ep) current = extractModelFromObj(ep, 1);
      if (!current || (!current.model && !current.managedId)) {
        const curSess = k?.getCurrentSession?.();
        if (curSess) current = extractModelFromObj(curSess, 2);
      }
      if ((!current || (!current.model && !current.managedId)) && k?.runtime) {
        current = extractModelFromObj(k.runtime, 2);
      }
      if ((!current || (!current.model && !current.managedId)) && btn?.runtime) {
        current = extractModelFromObj(btn.runtime, 2);
      }
    } catch {}

    if (!current || (!current.model && !current.managedId)) {
      for (const sel of ["colab-connect-button", "colab-usage-display", "colab-status-bar"]) {
        const el = document.querySelector(sel);
        if (el) {
          current = extractModelFromObj(el, 4);
          if (current && (current.model || current.managedId)) break;
        }
      }
    }

    let kernelState = "";
    try {
      if (k?.getState) kernelState = String(k.getState() || "");
    } catch {}

    return {
      current,
      connectState: btn?.connectState ? String(btn.connectState) : "",
      kernelState,
      net,
    };
  }

  // Passive-only hardware signal collection (zero RPC calls)
  function collectPassiveHardwareSignals(k) {
    const signals = [];
    let curManagedId = "";
    try {
      const ep = k?.getEndpoint?.() || null;
      const epParsed = ep ? extractModelFromObj(ep, 1) : null;
      if (epParsed) {
        if (epParsed.managedId) curManagedId = epParsed.managedId;
        const m = normModel(epParsed.model || epParsed.managedId);
        if (m) signals.push({ src: "endpoint", model: m, id: epParsed.managedId });
      }
    } catch {}

    if (net.lastResources && Date.now() - net.lastResources.at < 25000 && net.lastResources.gpuNames?.length) {
      signals.push({ src: "resources", model: normModel(net.lastResources.gpuNames[0]), id: curManagedId });
    }

    if (net.lastAssignOk && Date.now() - net.lastAssignOk.at < 60000) {
      if (!curManagedId || !net.lastAssignOk.managedId || curManagedId === net.lastAssignOk.managedId) {
        const m = normModel(net.lastAssignOk.model || net.lastAssignOk.managedId);
        if (m) signals.push({ src: "lastAssignOk", model: m, id: net.lastAssignOk.managedId || "" });
      }
    }

    try {
      const barTxt = document.querySelector("colab-status-bar")?.innerText || "";
      const bm = barTxt.match(KNOWN_GPU_RE);
      if (bm) signals.push({ src: "statusBar", model: normModel(bm[1]), id: curManagedId });
    } catch {}

    return { signals, managedId: curManagedId };
  }

  document.addEventListener("imgen-grabber:inspect", () => {
    try {
      document.documentElement.setAttribute("data-imgen-grabber-state", JSON.stringify(inspectColabState()));
    } catch {}
  });

  document.addEventListener("imgen-grabber:action", async () => {
    let out = { ok: false, error: "unknown" };
    try {
      const req = JSON.parse(document.documentElement.getAttribute("data-imgen-grabber-action") || "{}");
      const k = getKernel();

      if (req.cmd === "unassignCurrent") {
        if (!k || typeof k.unassignCurrentVm !== "function") {
          out = { ok: false, error: "no_kernel_api" };
        } else {
          const force = Boolean(req.force);
          const protectedSet = new Set(
            (Array.isArray(req.protectedModels) ? req.protectedModels : []).map((m) => normModel(m)).filter(Boolean)
          );
          const hw = collectPassiveHardwareSignals(k);
          if (!force && protectedSet.size > 0) {
            const hit = hw.signals.find((s) => s.model && protectedSet.has(normModel(s.model)));
            if (hit) {
              out = {
                ok: false,
                blocked: true,
                actualModel: hit.model,
                managedId: hw.managedId || hit.id || "",
                reason: `Protected model ${hit.model} detected via ${hit.src}; refusing downgrade delete`,
              };
            }
          }
          if (!out.blocked) {
            await k.unassignCurrentVm({ skipConfirm: true });
            try { k.disconnect?.(true); } catch {}
            try { k.setState?.("connect"); } catch {}
            out = {
              ok: true,
              releasedModel: hw.signals[0]?.model || "",
              managedId: hw.managedId || "",
            };
          }
        }
      } else if (req.cmd === "abortConnecting") {
        if (k) {
          try { k.disconnect?.(true); } catch {}
          try { k.setState?.("connect"); } catch {}
        }
        out = { ok: true, kernelState: k?.getState ? String(k.getState()) : "" };
      }
    } catch (e) {
      out = { ok: false, error: e?.message || String(e) };
    }
    try {
      document.documentElement.setAttribute("data-imgen-grabber-action-res", JSON.stringify(out));
      document.dispatchEvent(new CustomEvent("imgen-grabber:action-done"));
    } catch {}
  });
})();
