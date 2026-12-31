(function() {
  if (window._zxGoogleAuthRulesLoaded) return;
  window._zxGoogleAuthRulesLoaded = true;

  const pLow = (location.pathname || "").toLowerCase();
  if (pLow.startsWith("/admin")) return;

  function ensureStyles() {
    if (document.getElementById("zx-ga-style")) return;
    const st = document.createElement("style");
    st.id = "zx-ga-style";
    st.textContent = [
      ".zx-ga-backdrop{position:fixed;inset:0;z-index:9999999;background:rgba(2,6,23,0.72);backdrop-filter:blur(8px);-webkit-backdrop-filter:blur(8px);display:flex;align-items:center;justify-content:center;padding:18px;box-sizing:border-box;animation:zxGaFade 0.18s ease-out;}",
      ".zx-ga-card{width:min(94vw,390px);border-radius:20px;padding:22px 20px 18px;background:linear-gradient(160deg,#111827 0%,#1e1b4b 60%,#2e1065 100%);border:1px solid rgba(168,85,247,0.42);box-shadow:0 22px 52px rgba(0,0,0,0.55);color:#f8fafc;box-sizing:border-box;text-align:center;animation:zxGaPop 0.22s cubic-bezier(0.22,1,0.36,1);}",
      ".zx-ga-icon{width:52px;height:52px;margin:0 auto 12px;border-radius:16px;display:flex;align-items:center;justify-content:center;background:rgba(168,85,247,0.18);border:1px solid rgba(192,132,252,0.45);color:#e9d5ff;}",
      ".zx-ga-icon.is-warn{background:rgba(244,63,94,0.16);border-color:rgba(251,113,133,0.48);color:#fda4af;}",
      ".zx-ga-icon svg{width:26px;height:26px;stroke:currentColor;fill:none;}",
      ".zx-ga-title{margin:0 0 6px;font-size:19px;font-weight:800;letter-spacing:0.2px;color:#ffffff;}",
      ".zx-ga-sub{margin:0 0 16px;font-size:13px;line-height:1.45;color:#cbd5e1;}",
      ".zx-ga-input-wrap{margin-bottom:10px;text-align:left;}",
      ".zx-ga-label{display:block;font-size:11.5px;font-weight:700;color:#cbd5e1;margin-bottom:6px;letter-spacing:0.3px;}",
      ".zx-ga-input{width:100%;height:46px;padding:0 14px;border-radius:12px;border:1.5px solid #4c1d95;background:#0b1220;color:#ffffff;font-size:14px;font-weight:700;letter-spacing:1.2px;text-transform:uppercase;outline:none;box-sizing:border-box;text-align:center;}",
      ".zx-ga-input::placeholder{letter-spacing:0.6px;font-weight:600;color:#64748b;font-size:12px;}",
      ".zx-ga-input:focus{border-color:#ec4899;box-shadow:0 0 0 3px rgba(236,72,153,0.22);}",
      ".zx-ga-msg{min-height:18px;margin:6px 0 12px;font-size:12px;font-weight:600;line-height:1.35;}",
      ".zx-ga-msg.is-err{color:#fb7185;}",
      ".zx-ga-msg.is-ok{color:#34d399;}",
      ".zx-ga-actions{display:flex;gap:10px;width:100%;}",
      ".zx-ga-btn{flex:1;height:44px;border-radius:12px;font-size:13.5px;font-weight:700;cursor:pointer;border:none;display:inline-flex;align-items:center;justify-content:center;text-decoration:none;box-sizing:border-box;padding:0 12px;}",
      ".zx-ga-btn:disabled{opacity:0.6;cursor:not-allowed;}",
      ".zx-ga-btn-skip{background:rgba(15,23,42,0.75);color:#cbd5e1;border:1px solid #475569;}",
      ".zx-ga-btn-primary{background:linear-gradient(135deg,#a855f7 0%,#ec4899 100%);color:#ffffff;box-shadow:0 6px 18px rgba(236,72,153,0.32);}",
      ":is(html[data-theme='light'],body[data-theme='light'],html.light-theme,body.light-theme,html.light,body.light) .zx-ga-card{background:#ffffff;color:#0f172a;border-color:#e2e8f0;box-shadow:0 20px 46px rgba(15,23,42,0.22);}",
      ":is(html[data-theme='light'],body[data-theme='light'],html.light-theme,body.light-theme,html.light,body.light) .zx-ga-title{color:#0f172a;}",
      ":is(html[data-theme='light'],body[data-theme='light'],html.light-theme,body.light-theme,html.light,body.light) .zx-ga-sub,:is(html[data-theme='light'],body[data-theme='light'],html.light-theme,body.light-theme,html.light,body.light) .zx-ga-label{color:#475569;}",
      ":is(html[data-theme='light'],body[data-theme='light'],html.light-theme,body.light-theme,html.light,body.light) .zx-ga-input{background:#f8fafc;color:#0f172a;border-color:#cbd5e1;}",
      ":is(html[data-theme='light'],body[data-theme='light'],html.light-theme,body.light-theme,html.light,body.light) .zx-ga-btn-skip{background:#f1f5f9;color:#334155;border-color:#cbd5e1;}",
      "@keyframes zxGaFade{from{opacity:0;}to{opacity:1;}}",
      "@keyframes zxGaPop{from{opacity:0;transform:scale(0.92) translateY(8px);}to{opacity:1;transform:scale(1) translateY(0);}}"
    ].join("");
    (document.head || document.documentElement).appendChild(st);
  }

  function detectAuthIntent() {
    const p = (location.pathname || "").toLowerCase();
    if (/\/(login|signin)(\/|$)/.test(p)) return "login";
    if (/\/(register|signup|create-account)(\/|$)/.test(p)) return "register";
    const btns = document.querySelectorAll("button, input[type='submit']");
    for (const b of btns) {
      const t = ((b.tagName === "INPUT" ? b.value : b.textContent) || "").trim();
      if (/^create\s+account$/i.test(t)) return "register";
    }
    for (const b of btns) {
      const t = ((b.tagName === "INPUT" ? b.value : b.textContent) || "").trim();
      if (/^(login|sign\s*in)$/i.test(t)) return "login";
    }
    return "";
  }

  function tryFirebaseClientSignOut() {
    try {
      if (window.firebase && typeof window.firebase.auth === "function") {
        window.firebase.auth().signOut().catch(function() {});
      }
      if (window.zxFirebaseAuth && typeof window.zxFirebaseAuth.signOut === "function") {
        window.zxFirebaseAuth.signOut().catch(function() {});
      }
    } catch (e) {}
  }

  function showAccountNotFoundModal(msg, redirectUrl) {
    if (document.getElementById("zx-ga-notfound-modal")) return;
    ensureStyles();
    const wrap = document.createElement("div");
    wrap.id = "zx-ga-notfound-modal";
    wrap.className = "zx-ga-backdrop";
    wrap.innerHTML = [
      '<div class="zx-ga-card" role="dialog" aria-modal="true">',
      '  <div class="zx-ga-icon is-warn">',
      '    <svg viewBox="0 0 24 24" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><line x1="12" y1="8" x2="12" y2="12"/><line x1="12" y1="16" x2="12.01" y2="16"/></svg>',
      '  </div>',
      '  <h3 class="zx-ga-title">Account Not Found</h3>',
      '  <p class="zx-ga-sub" id="zx-ga-nf-msg"></p>',
      '  <div class="zx-ga-actions">',
      '    <button type="button" class="zx-ga-btn zx-ga-btn-skip" id="zx-ga-nf-close">Close</button>',
      '    <a class="zx-ga-btn zx-ga-btn-primary" id="zx-ga-nf-reg">Create Account</a>',
      '  </div>',
      '</div>'
    ].join("");
    wrap.querySelector("#zx-ga-nf-msg").textContent = msg || "Ei Google account diye kono account create kora hoyni. Age Register page-e giye Continue to Google diye account create korun.";
    wrap.querySelector("#zx-ga-nf-reg").setAttribute("href", redirectUrl || "/register");
    wrap.querySelector("#zx-ga-nf-close").addEventListener("click", function() {
      wrap.remove();
    });
    wrap.addEventListener("click", function(e) {
      if (e.target === wrap) wrap.remove();
    });
    document.body.appendChild(wrap);
  }

  function showReferralPopup(bonusCoins) {
    if (document.getElementById("zx-ga-ref-modal")) return;
    ensureStyles();
    const bonusText = bonusCoins > 0 ? ("Optional — Get " + bonusCoins + " Coins") : "Optional";
    const wrap = document.createElement("div");
    wrap.id = "zx-ga-ref-modal";
    wrap.className = "zx-ga-backdrop";
    wrap.innerHTML = [
      '<div class="zx-ga-card" role="dialog" aria-modal="true">',
      '  <div class="zx-ga-icon">',
      '    <svg viewBox="0 0 24 24" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="8" width="18" height="4" rx="1"/><path d="M12 8v13"/><path d="M19 12v7a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2v-7"/><path d="M7.5 8a2.5 2.5 0 0 1 0-5A4.8 8 0 0 1 12 8a4.8 8 0 0 1 4.5-5 2.5 2.5 0 0 1 0 5"/></svg>',
      '  </div>',
      '  <h3 class="zx-ga-title">Referral Code</h3>',
      '  <p class="zx-ga-sub">Bondhur referral code thakle niche likhun (' + bonusText + ').</p>',
      '  <div class="zx-ga-input-wrap">',
      '    <label class="zx-ga-label" for="zx-ga-ref-input">Referral Code</label>',
      '    <input id="zx-ga-ref-input" class="zx-ga-input" type="text" maxlength="32" autocomplete="off" placeholder="ENTER REFERRAL CODE (E.G. ZXAB12CD)">',
      '  </div>',
      '  <div id="zx-ga-ref-msg" class="zx-ga-msg"></div>',
      '  <div class="zx-ga-actions">',
      '    <button type="button" class="zx-ga-btn zx-ga-btn-skip" id="zx-ga-ref-skip">Skip</button>',
      '    <button type="button" class="zx-ga-btn zx-ga-btn-primary" id="zx-ga-ref-continue">Continue</button>',
      '  </div>',
      '</div>'
    ].join("");
    document.body.appendChild(wrap);

    const inp = wrap.querySelector("#zx-ga-ref-input");
    const msgEl = wrap.querySelector("#zx-ga-ref-msg");
    const skipBtn = wrap.querySelector("#zx-ga-ref-skip");
    const contBtn = wrap.querySelector("#zx-ga-ref-continue");

    function setMsg(cls, txt) {
      msgEl.className = "zx-ga-msg" + (cls ? " " + cls : "");
      msgEl.textContent = txt;
    }

    inp.addEventListener("input", function() {
      const start = inp.selectionStart;
      inp.value = inp.value.toUpperCase().replace(/\s+/g, "");
      if (start !== null) {
        try { inp.setSelectionRange(start, start); } catch (e) {}
      }
      if (msgEl.textContent) setMsg("", "");
    });

    skipBtn.addEventListener("click", function() {
      skipBtn.disabled = true;
      contBtn.disabled = true;
      fetch("/api/zx-referral-prompt/skip", {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" }
      })
      .then(function() { wrap.remove(); })
      .catch(function() { wrap.remove(); });
    });

    function submitReferral() {
      const code = (inp.value || "").trim().toUpperCase();
      if (!code) {
        setMsg("is-err", "Referral code likhun, ba code na thakle Skip chapun.");
        inp.focus();
        return;
      }
      skipBtn.disabled = true;
      contBtn.disabled = true;
      contBtn.textContent = "Checking...";
      fetch("/api/zx-referral-prompt/apply", {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ referral_code: code })
      })
      .then(function(r) {
        return r.json().catch(function() { return { ok: false, error: "Server error." }; }).then(function(d) {
          return { ok: r.ok && d.ok, data: d };
        });
      })
      .then(function(res) {
        if (res.ok) {
          setMsg("is-ok", res.data.message || "Referral code applied!");
          if (navigator.vibrate) {
            try { navigator.vibrate([15, 25, 15]); } catch (e) {}
          }
          setTimeout(function() {
            wrap.remove();
            if (res.data.reload_coins) {
              location.reload();
            }
          }, 950);
        } else {
          setMsg("is-err", (res.data && (res.data.error || res.data.message)) || "Invalid referral code.");
          skipBtn.disabled = false;
          contBtn.disabled = false;
          contBtn.textContent = "Continue";
          inp.focus();
        }
      })
      .catch(function() {
        setMsg("is-err", "Network error. Abar chesta korun ba Skip chapun.");
        skipBtn.disabled = false;
        contBtn.disabled = false;
        contBtn.textContent = "Continue";
      });
    }

    contBtn.addEventListener("click", submitReferral);
    inp.addEventListener("keydown", function(e) {
      if (e.key === "Enter") {
        e.preventDefault();
        submitReferral();
      }
    });
  }

  if (window.fetch && !window._zxGaFetchWrapped) {
    window._zxGaFetchWrapped = true;
    const origFetch = window.fetch.bind(window);
    window.fetch = function() {
      const args = Array.prototype.slice.call(arguments);
      let req0 = args[0];
      let urlRaw = "";
      if (typeof req0 === "string") urlRaw = req0;
      else if (req0 && typeof req0.url === "string") urlRaw = req0.url;
      else if (req0 && typeof req0.href === "string") urlRaw = req0.href;

      const opts = Object.assign({}, args[1] || {});
      const method = String(opts.method || (req0 && req0.method) || "GET").toUpperCase();
      const uLow = urlRaw.toLowerCase();
      const isGoogleAuthPost = (
        method === "POST" &&
        /(firebase|google)/.test(uLow) &&
        !/(admin|logout|backup|reset|verify|password|zx-)/.test(uLow)
      );

      let intent = "";
      if (isGoogleAuthPost) {
        intent = detectAuthIntent();
        try {
          if (intent) {
            const headers = new Headers(opts.headers || (req0 && req0.headers) || undefined);
            headers.set("X-ZX-Auth-Intent", intent);
            opts.headers = headers;
            if (typeof opts.body === "string" && opts.body.trim().startsWith("{")) {
              try {
                const bodyObj = JSON.parse(opts.body);
                if (bodyObj && typeof bodyObj === "object") {
                  bodyObj.auth_intent = intent;
                  opts.body = JSON.stringify(bodyObj);
                }
              } catch (e) {}
            } else if (opts.body && typeof FormData !== "undefined" && opts.body instanceof FormData) {
              opts.body.set("auth_intent", intent);
            }
            if (typeof req0 === "string" || (req0 && req0.href)) {
              args[1] = opts;
            } else if (typeof Request !== "undefined" && req0 instanceof Request) {
              args[0] = new Request(req0, { headers: headers });
            }
          }
        } catch (e) {}
      }

      const promise = origFetch.apply(window, args);
      if (isGoogleAuthPost) {
        promise.then(function(res) {
          if (!res) return;
          res.clone().json().then(function(data) {
            if (!data || typeof data !== "object") return;
            if (data.code === "account_not_found") {
              tryFirebaseClientSignOut();
              showAccountNotFoundModal(data.error || data.message, data.redirect || "/register");
            }
          }).catch(function() {});
        }).catch(function() {});
      }
      return promise;
    };
  }

  function checkReferralPromptStatus() {
    const p = (location.pathname || "").toLowerCase();
    if (/\/(login|register|signin|signup|logout|admin|create-account)(\/|$)/.test(p)) return;
    fetch("/api/zx-referral-prompt/status", {
      method: "GET",
      cache: "no-store",
      credentials: "same-origin"
    })
    .then(function(r) { return r.ok ? r.json() : null; })
    .then(function(data) {
      if (data && data.ok && data.show) {
        showReferralPopup(Number(data.bonus_coins || 20));
      }
    })
    .catch(function() {});
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", checkReferralPromptStatus);
  } else {
    checkReferralPromptStatus();
  }
})();
