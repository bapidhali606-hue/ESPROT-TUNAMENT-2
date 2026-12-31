(function() {
  if (window._zxForgotYtLoaded) return;
  window._zxForgotYtLoaded = true;

  const pLow = (location.pathname || "").toLowerCase();
  if (pLow.startsWith("/admin")) return;

  const STORAGE_KEY = "zx_forgot_email";
  const YT_URL = "https://www.youtube.com/@EsProtTunaMent";

  function findEmailInput(preferRegistered) {
    const labelRe = preferRegistered
      ? /^(registered\s*gmail|registered\s*email|gmail|email)/i
      : /^(email|gmail|registered\s*gmail)/i;

    for (const lbl of document.querySelectorAll("label")) {
      const txt = (lbl.textContent || "").trim();
      if (!labelRe.test(txt)) continue;
      if (lbl.htmlFor) {
        const target = document.getElementById(lbl.htmlFor);
        if (target && target.tagName === "INPUT" && target.type !== "hidden" && target.type !== "password") {
          return target;
        }
      }
      const next = lbl.nextElementSibling;
      if (next && next.tagName === "INPUT" && next.type !== "hidden" && next.type !== "password") {
        return next;
      }
      const wrap = lbl.parentElement;
      if (wrap) {
        const inp = wrap.querySelector('input:not([type="hidden"]):not([type="password"]):not([type="checkbox"])');
        if (inp) return inp;
      }
    }

    return document.querySelector('input[type="email"]')
      || document.querySelector('input[name*="gmail" i], input[id*="gmail" i], input[placeholder*="gmail" i]')
      || document.querySelector('input[name*="email" i], input[id*="email" i], input[placeholder*="email" i], input[placeholder*="@" i]');
  }

  function isLoginPage() {
    if (/\/(login|signin)(\/|$)/.test(pLow)) return true;
    const h = document.querySelector("h1, h2, h3");
    if (h && /^sign\s*in$/i.test((h.textContent || "").trim())) return true;
    return false;
  }

  function isForgotOtpPage() {
    if (/forgot|reset|otp/.test(pLow)) return true;
    const txt = (document.body && document.body.textContent) || "";
    return /gmail\s+otp\s+login/i.test(txt) || /registered\s+gmail/i.test(txt);
  }

  function isRegisterPage() {
    return /\/(register|signup|create-account)(\/|$)/.test(pLow);
  }

  function setNativeValue(inp, val) {
    try {
      const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, "value").set;
      setter.call(inp, val);
    } catch (e) {
      inp.value = val;
    }
    inp.dispatchEvent(new Event("input", { bubbles: true }));
    inp.dispatchEvent(new Event("change", { bubbles: true }));
  }

  // === 1. LOGIN -> FORGOT PASSWORD GMAIL AUTO-CARRY ===
  function setupLoginForgotCapture() {
    if (!isLoginPage()) return;

    function captureEmail() {
      const inp = findEmailInput(false);
      if (!inp) return;
      const val = (inp.value || "").trim();
      try {
        if (val) sessionStorage.setItem(STORAGE_KEY, val);
        else sessionStorage.removeItem(STORAGE_KEY);
      } catch (e) {}
    }

    function bindLink(el) {
      if (!el || el.dataset.zxForgotBind === "1") return;
      el.dataset.zxForgotBind = "1";
      ["pointerdown", "touchstart", "click"].forEach(function(evt) {
        el.addEventListener(evt, captureEmail, { capture: true, passive: true });
      });
    }

    document.querySelectorAll("a, button").forEach(function(el) {
      const txt = (el.textContent || "").trim();
      const href = (el.getAttribute("href") || "").toLowerCase();
      if (/forgot\s*password/i.test(txt) || /forgot|otp-login|gmail-otp/.test(href)) {
        bindLink(el);
      }
    });
  }

  function setupOtpGmailPrefill() {
    if (!isForgotOtpPage()) return;
    const inp = findEmailInput(true);
    if (!inp) return;

    let saved = "";
    try {
      const sp = new URLSearchParams(location.search || "");
      saved = (sp.get("email") || sp.get("gmail") || "").trim();
      if (!saved) saved = (sessionStorage.getItem(STORAGE_KEY) || "").trim();
    } catch (e) {}

    if (saved && !(inp.value || "").trim()) {
      setNativeValue(inp, saved);
      inp.dataset.zxAutoFilled = "1";
      if (!document.getElementById("zx-otp-autofill-note")) {
        const note = document.createElement("div");
        note.id = "zx-otp-autofill-note";
        note.style.cssText = "margin-top:6px;font-size:11.5px;font-weight:600;color:#34d399;display:flex;align-items:center;gap:5px;";
        note.innerHTML = '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" style="flex-shrink:0"><path d="M22 11.08V12a10 10 0 1 1-5.93-9.14"/><polyline points="22 4 12 14.01 9 11.01"/></svg><span>Gmail auto-fill hoyeche</span>';
        if (inp.parentElement) inp.parentElement.appendChild(note);
      }
    }

    if (inp.dataset.zxOtpWatch !== "1") {
      inp.dataset.zxOtpWatch = "1";
      inp.addEventListener("input", function() {
        const cur = (inp.value || "").trim();
        try {
          if (cur) sessionStorage.setItem(STORAGE_KEY, cur);
          else sessionStorage.removeItem(STORAGE_KEY);
        } catch (e) {}
        const note = document.getElementById("zx-otp-autofill-note");
        if (note && !cur) note.remove();
      });
    }
  }

  function clearStoredEmailOutsideAuth() {
    if (!isLoginPage() && !isForgotOtpPage() && !isRegisterPage()) {
      try { sessionStorage.removeItem(STORAGE_KEY); } catch (e) {}
    }
  }

  // === 2. PREMIUM YOUTUBE CHANNEL CARD + SUBSCRIBE YT BUTTON ===
  function ensureYtStyles() {
    if (document.getElementById("zx-yt-community-style")) return;
    const st = document.createElement("style");
    st.id = "zx-yt-community-style";
    st.textContent = [
      "html body #zx-yt-community-card{position:relative !important;overflow:hidden !important;display:flex !important;align-items:center !important;justify-content:space-between !important;gap:12px !important;width:100% !important;box-sizing:border-box !important;padding:15px 15px !important;border-radius:16px !important;background:radial-gradient(circle at 90% 10%,rgba(239,68,68,0.24) 0%,transparent 52%),radial-gradient(circle at 8% 95%,rgba(225,29,72,0.16) 0%,transparent 55%),linear-gradient(135deg,#131124 0%,#1f1022 56%,#2b0c18 100%) !important;border:1px solid rgba(244,63,94,0.44) !important;box-shadow:0 10px 26px rgba(0,0,0,0.34),0 0 18px rgba(225,29,72,0.14),inset 0 1px 0 rgba(255,255,255,0.09) !important;text-decoration:none !important;transition:transform 0.14s ease,box-shadow 0.18s ease !important;}",
      "html body #zx-yt-community-card::before{content:'';position:absolute;top:0;left:0;right:0;height:2.5px;background:linear-gradient(90deg,#ef4444,#f43f5e,#fb7185);pointer-events:none;}",
      "html body #zx-yt-community-card .zx-yt-wm{position:absolute;right:-8px;bottom:-10px;width:68px;height:68px;opacity:0.06;pointer-events:none;fill:#f43f5e;z-index:0;}",
      "html body #zx-yt-community-card .zx-yt-left{position:relative;z-index:1;display:flex !important;align-items:center !important;gap:11px !important;min-width:0 !important;flex:1 !important;text-decoration:none !important;background:transparent !important;border:none !important;box-shadow:none !important;padding:0 !important;}",
      "html body #zx-yt-community-card .zx-yt-icon-box{width:42px !important;height:42px !important;min-width:42px !important;border-radius:12px !important;display:inline-flex !important;align-items:center !important;justify-content:center !important;background:linear-gradient(135deg,#ef4444 0%,#dc2626 55%,#be123c 100%) !important;box-shadow:0 6px 16px rgba(225,29,72,0.40),inset 0 1px 0 rgba(255,255,255,0.28) !important;flex-shrink:0 !important;}",
      "html body #zx-yt-community-card .zx-yt-icon-box svg{width:22px !important;height:22px !important;fill:#ffffff !important;stroke:none !important;display:block !important;}",
      "html body #zx-yt-community-card .zx-yt-meta{min-width:0 !important;flex:1 !important;display:flex !important;flex-direction:column !important;gap:2px !important;}",
      "html body #zx-yt-community-card .zx-yt-kicker{display:inline-flex !important;align-items:center !important;gap:5px !important;font-size:9.5px !important;font-weight:800 !important;letter-spacing:0.7px !important;text-transform:uppercase !important;color:#fda4af !important;line-height:1.1 !important;}",
      "html body #zx-yt-community-card .zx-yt-dot{width:6px !important;height:6px !important;border-radius:50% !important;background:#ef4444 !important;box-shadow:0 0 0 0 rgba(239,68,68,0.75);animation:zxYtPulse 1.7s ease-out infinite;}",
      "html body #zx-yt-community-card .zx-yt-title{font-size:15px !important;font-weight:800 !important;line-height:1.22 !important;color:#ffffff !important;white-space:nowrap !important;overflow:hidden !important;text-overflow:ellipsis !important;}",
      "html body #zx-yt-community-card .zx-yt-sub{font-size:11.5px !important;font-weight:500 !important;line-height:1.3 !important;color:#cbd5e1 !important;white-space:nowrap !important;overflow:hidden !important;text-overflow:ellipsis !important;}",
      "html body #zx-yt-community-card a.zx-yt-sub-btn{position:relative !important;z-index:2 !important;overflow:hidden !important;flex-shrink:0 !important;display:inline-flex !important;align-items:center !important;justify-content:center !important;gap:5px !important;height:36px !important;padding:0 13px !important;border-radius:999px !important;background:linear-gradient(135deg,#ef4444 0%,#dc2626 52%,#be123c 100%) !important;border:1px solid rgba(254,202,202,0.45) !important;color:#ffffff !important;font-size:12px !important;font-weight:800 !important;letter-spacing:0.2px !important;white-space:nowrap !important;text-decoration:none !important;box-shadow:0 6px 16px rgba(220,38,38,0.38) !important;transition:transform 0.12s ease,box-shadow 0.15s ease !important;}",
      "html body #zx-yt-community-card a.zx-yt-sub-btn::after{content:'';position:absolute;top:0;left:-85%;width:45%;height:100%;background:linear-gradient(105deg,transparent 0%,rgba(255,255,255,0.36) 50%,transparent 100%);transform:skewX(-22deg);pointer-events:none;animation:zxYtSheen 3.6s ease-in-out infinite;}",
      "html body #zx-yt-community-card a.zx-yt-sub-btn:active{transform:scale(0.94) !important;}",
      "html body #zx-yt-community-card a.zx-yt-sub-btn svg{width:13px !important;height:13px !important;stroke:#ffffff !important;fill:none !important;flex-shrink:0 !important;}",
      ":is(html[data-theme='light'],body[data-theme='light'],html.light-theme,body.light-theme,html.light,body.light) body #zx-yt-community-card,:is(html[data-theme='light'],body[data-theme='light'],html.light-theme,body.light-theme,html.light,body.light) #zx-yt-community-card{background:radial-gradient(circle at 95% 0%,rgba(244,63,94,0.10) 0%,transparent 55%),#ffffff !important;border:1px solid #fecdd3 !important;box-shadow:0 8px 22px rgba(225,29,72,0.10),0 1px 2px rgba(15,23,42,0.04) !important;}",
      ":is(html[data-theme='light'],body[data-theme='light'],html.light-theme,body.light-theme,html.light,body.light) #zx-yt-community-card .zx-yt-kicker{color:#e11d48 !important;}",
      ":is(html[data-theme='light'],body[data-theme='light'],html.light-theme,body.light-theme,html.light,body.light) #zx-yt-community-card .zx-yt-title{color:#0f172a !important;}",
      ":is(html[data-theme='light'],body[data-theme='light'],html.light-theme,body.light-theme,html.light,body.light) #zx-yt-community-card .zx-yt-sub{color:#475569 !important;}",
      ":is(html[data-theme='light'],body[data-theme='light'],html.light-theme,body.light-theme,html.light,body.light) #zx-yt-community-card a.zx-yt-sub-btn{background:linear-gradient(135deg,#ef4444 0%,#dc2626 52%,#be123c 100%) !important;color:#ffffff !important;border:none !important;}",
      "@media (max-width:340px){html body #zx-yt-community-card{flex-wrap:wrap !important;}html body #zx-yt-community-card a.zx-yt-sub-btn{width:100% !important;}}",
      "@keyframes zxYtPulse{0%{box-shadow:0 0 0 0 rgba(239,68,68,0.72);}70%{box-shadow:0 0 0 6px rgba(239,68,68,0);}100%{box-shadow:0 0 0 0 rgba(239,68,68,0);}}",
      "@keyframes zxYtSheen{0%,56%{left:-85%;}88%,100%{left:140%;}}"
    ].join("");
    (document.head || document.documentElement).appendChild(st);
  }

  function findTelegramCard() {
    const root = document.querySelector("main") || document.body;
    const nodes = root.querySelectorAll("a, div, h2, h3, h4, strong, b, span, p");
    for (const el of nodes) {
      if (el.closest("header, nav, .bottom-nav, .mobile-nav, #zx-yt-community-card")) continue;
      if (el.children.length > 0) continue;
      const t = (el.textContent || "").trim();
      if (!/^telegram\s+channel$/i.test(t)) continue;

      let cur = el.parentElement;
      let candidate = null;
      for (let i = 0; i < 5 && cur && cur !== document.body && cur !== root; i++) {
        const txt = (cur.textContent || "").replace(/\s+/g, " ").trim();
        if (/whatsapp/i.test(txt) || txt.length > 160) break;
        const cls = String(cur.className || "").toLowerCase();
        if (cur.tagName === "A") {
          candidate = cur;
          break;
        }
        if (cls.includes("card") || cls.includes("box") || cls.includes("panel") || cls.includes("community") || cls.includes("social")) {
          candidate = cur;
        }
        cur = cur.parentElement;
      }
      if (candidate) return candidate;
      const aWrap = el.closest("a");
      if (aWrap && !/whatsapp/i.test(aWrap.textContent || "")) return aWrap;
      if (el.parentElement && !/whatsapp/i.test(el.parentElement.textContent || "")) return el.parentElement;
    }
    return null;
  }

  function insertYouTubeCard() {
    if (document.getElementById("zx-yt-community-card")) return;
    const tgCard = findTelegramCard();
    if (!tgCard || !tgCard.parentElement) return;

    ensureYtStyles();

    const box = document.createElement("div");
    box.id = "zx-yt-community-card";
    box.className = "zx-yt-box";
    box.innerHTML = [
      '<svg class="zx-yt-wm" viewBox="0 0 24 24" aria-hidden="true"><path d="M23.5 6.2a3 3 0 0 0-2.1-2.1C19.5 3.6 12 3.6 12 3.6s-7.5 0-9.4.5A3 3 0 0 0 .5 6.2C0 8.1 0 12 0 12s0 3.9.5 5.8a3 3 0 0 0 2.1 2.1c1.9.5 9.4.5 9.4.5s7.5 0 9.4-.5a3 3 0 0 0 2.1-2.1c.5-1.9.5-5.8.5-5.8s0-3.9-.5-5.8ZM9.6 15.6V8.4l6.3 3.6-6.3 3.6Z"/></svg>',
      '<a class="zx-yt-left" href="' + YT_URL + '" target="_blank" rel="noopener noreferrer">',
      '  <span class="zx-yt-icon-box" aria-hidden="true">',
      '    <svg viewBox="0 0 24 24"><path d="M23.5 6.2a3 3 0 0 0-2.1-2.1C19.5 3.6 12 3.6 12 3.6s-7.5 0-9.4.5A3 3 0 0 0 .5 6.2C0 8.1 0 12 0 12s0 3.9.5 5.8a3 3 0 0 0 2.1 2.1c1.9.5 9.4.5 9.4.5s7.5 0 9.4-.5a3 3 0 0 0 2.1-2.1c.5-1.9.5-5.8.5-5.8s0-3.9-.5-5.8ZM9.6 15.6V8.4l6.3 3.6-6.3 3.6Z"/></svg>',
      '  </span>',
      '  <span class="zx-yt-meta">',
      '    <span class="zx-yt-kicker"><span class="zx-yt-dot"></span><span>OFFICIAL YT</span></span>',
      '    <span class="zx-yt-title">YouTube Channel</span>',
      '    <span class="zx-yt-sub">@EsProtTunaMent</span>',
      '  </span>',
      '</a>',
      '<a class="zx-yt-sub-btn" href="' + YT_URL + '" target="_blank" rel="noopener noreferrer" aria-label="Subscribe YT @EsProtTunaMent">',
      '  <svg viewBox="0 0 24 24" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M6 8a6 6 0 0 1 12 0c0 7 3 9 3 9H3s3-2 3-9"/><path d="M10.3 21a1.94 1.94 0 0 0 3.4 0"/></svg>',
      '  <span>Subscribe YT</span>',
      '</a>'
    ].join("");

    const subBtn = box.querySelector(".zx-yt-sub-btn");
    if (subBtn) {
      subBtn.addEventListener("click", function() {
        try {
          if (navigator.vibrate && localStorage.getItem("zx_vibrate_enabled") !== "0") {
            navigator.vibrate(12);
          }
        } catch (e) {}
      });
    }

    const parentStyle = getComputedStyle(tgCard.parentElement);
    const hasGap = (parentStyle.display.includes("flex") || parentStyle.display.includes("grid"))
      && parseFloat(parentStyle.rowGap || parentStyle.gap || "0") > 0;
    const tgMt = parseFloat(getComputedStyle(tgCard).marginTop || "0");
    if (!hasGap) {
      box.style.marginTop = (tgMt > 8 ? tgMt : 14) + "px";
    }
    const tgMb = parseFloat(getComputedStyle(tgCard).marginBottom || "0");
    if (tgMb > 0) {
      box.style.marginBottom = tgMb + "px";
    }

    tgCard.insertAdjacentElement("afterend", box);
  }

  function boot() {
    clearStoredEmailOutsideAuth();
    setupLoginForgotCapture();
    setupOtpGmailPrefill();
    insertYouTubeCard();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }
  window.addEventListener("pageshow", boot);
  setTimeout(boot, 200);
  setTimeout(boot, 600);
})();
