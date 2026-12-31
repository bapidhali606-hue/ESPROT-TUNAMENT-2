(function() {
  if (window._zxUpiClaimsLoaded) return;
  window._zxUpiClaimsLoaded = true;

  if (!document.getElementById("zx-upi-claims-style")) {
    const st = document.createElement("style");
    st.id = "zx-upi-claims-style";
    st.textContent = [
      ".zx-upi-wrap{margin:10px 0 10px;width:100%;box-sizing:border-box;}",
      ".zx-upi-label{display:block;font-size:12px;font-weight:600;color:#cbd5e1;margin-bottom:5px;letter-spacing:0.2px;}",
      ".zx-upi-select{width:100%;height:42px;padding:0 12px;border-radius:10px;border:1px solid #4c1d95;background:#0f172a;color:#f8fafc;font-size:13.5px;font-weight:600;outline:none;box-sizing:border-box;}",
      ".zx-upi-select.is-upi{border-color:#06b6d4;box-shadow:0 0 0 2px rgba(6,182,212,0.22);}",
      ".zx-upi-hint{display:none;margin-top:5px;font-size:11.5px;font-weight:600;color:#67e8f9;line-height:1.35;}",
      ".zx-upi-hint.is-upi{display:block;}",
      ".zx-btn-upi-mode{background:linear-gradient(135deg,#0284c7 0%,#06b6d4 100%) !important;color:#ffffff !important;border:none !important;box-shadow:0 4px 14px rgba(6,182,212,0.32) !important;}",
      ".zx-upi-done-badge{display:inline-flex;align-items:center;padding:3px 8px;margin-left:6px;border-radius:999px;font-size:10.5px;font-weight:700;letter-spacing:0.3px;background:rgba(6,182,212,0.16);color:#67e8f9;border:1px solid rgba(6,182,212,0.45);vertical-align:middle;}"
    ].join("");
    (document.head || document.documentElement).appendChild(st);
  }

  let pendingUpiUntil = 0;

  if (window.fetch && !window._zxUpiFetchWrapped) {
    window._zxUpiFetchWrapped = true;
    const origFetch = window.fetch.bind(window);
    window.fetch = function() {
      let args = Array.prototype.slice.call(arguments);
      try {
        const req0 = args[0];
        const urlRaw = typeof req0 === "string" ? req0 : (req0 && req0.url ? req0.url : "");
        const opts = Object.assign({}, args[1] || {});
        const method = String(opts.method || (req0 && req0.method) || "GET").toUpperCase();
        if (method === "POST" && Date.now() < pendingUpiUntil && /(claim|prize|payout|screenshot)/i.test(urlRaw) && !/reject/i.test(urlRaw)) {
          pendingUpiUntil = 0;
          const headers = new Headers(opts.headers || (req0 && req0.headers) || undefined);
          headers.set("X-ZX-Payout-Mode", "upi");
          opts.headers = headers;
          if (opts.body && typeof FormData !== "undefined" && opts.body instanceof FormData) {
            opts.body.set("payout_mode", "upi");
          } else if (typeof opts.body === "string") {
            const t = opts.body.trim();
            if (t.startsWith("{")) {
              try {
                const obj = JSON.parse(t);
                if (obj && typeof obj === "object") { obj.payout_mode = "upi"; opts.body = JSON.stringify(obj); }
              } catch (e) {}
            } else if (t.includes("=") && !t.includes("payout_mode=")) {
              opts.body = t + "&payout_mode=upi";
            }
          }
          args[1] = opts;
        }
      } catch (e) {}
      return origFetch.apply(window, args);
    };
  }

  function findCardRoot(btn) {
    let cur = btn.parentElement;
    for (let i = 0; i < 6 && cur && cur !== document.body; i++) {
      const txt = (cur.textContent || "");
      if (/reject/i.test(txt) && (/uid/i.test(txt) || /rank/i.test(txt) || /suggested/i.test(txt) || /prize/i.test(txt))) return cur;
      cur = cur.parentElement;
    }
    return btn.closest("form") || btn.parentElement;
  }

  function setHiddenMode(form, mode) {
    if (!form) return;
    let hid = form.querySelector('input[name="payout_mode"]');
    if (!hid) { hid = document.createElement("input"); hid.type = "hidden"; hid.name = "payout_mode"; form.appendChild(hid); }
    hid.value = mode;
  }

  let busy = false;
  function enhanceClaims() {
    if (busy || !document.body) return;
    busy = true;
    try {
      document.querySelectorAll("button, a[role='button'], input[type='submit']").forEach(btn => {
        if (btn.dataset.zxUpiInit === "1") return;
        const labelText = ((btn.tagName === "INPUT" ? btn.value : btn.textContent) || "").replace(/\s+/g, " ").trim();
        const card = findCardRoot(btn);
        const isApproveBtn = /approve\s*&\s*credit/i.test(labelText)
          || (/^approve\b/i.test(labelText) && card && /reject/i.test(card.textContent || "") && /prize|suggested/i.test(card.textContent || ""));
        if (!isApproveBtn) return;

        btn.dataset.zxUpiInit = "1";
        const form = btn.closest("form");
        const btnRow = btn.parentElement;
        if (!btnRow || !btnRow.parentElement) return;

        const wrap = document.createElement("div");
        wrap.className = "zx-upi-wrap";
        wrap.innerHTML = '<label class="zx-upi-label">Payment Method</label><select class="zx-upi-select" aria-label="Payment Method"><option value="wallet">App Wallet (Credit ₹)</option><option value="upi">UPI Pay (No ₹ in Wallet)</option></select><div class="zx-upi-hint">UPI Pay selected: Player-er app wallet-e ₹ jabe na, sudhu "Payment Done" dekhabe.</div>';
        const sel = wrap.querySelector("select");
        const hint = wrap.querySelector(".zx-upi-hint");

        if (form && form.contains(btnRow) && btnRow !== form) btnRow.parentElement.insertBefore(wrap, btnRow);
        else if (form) form.insertBefore(wrap, btn);
        else btnRow.parentElement.insertBefore(wrap, btnRow);

        const origHtml = btn.tagName === "INPUT" ? btn.value : btn.innerHTML;
        function applyMode() {
          const isUpi = sel.value === "upi";
          sel.classList.toggle("is-upi", isUpi);
          hint.classList.toggle("is-upi", isUpi);
          btn.classList.toggle("zx-btn-upi-mode", isUpi);
          if (btn.tagName === "INPUT") btn.value = isUpi ? "Payment Done (UPI)" : origHtml;
          else if (isUpi) btn.textContent = "Payment Done (UPI)";
          else btn.innerHTML = origHtml;
          setHiddenMode(form, isUpi ? "upi" : "wallet");
        }
        sel.addEventListener("change", applyMode);
        btn.addEventListener("click", function() {
          setHiddenMode(form, sel.value === "upi" ? "upi" : "wallet");
          pendingUpiUntil = sel.value === "upi" ? (Date.now() + 2500) : 0;
        }, true);
        if (card) {
          card.querySelectorAll("button, input[type='submit']").forEach(other => {
            if (other === btn || other.dataset.zxUpiRejectBind === "1") return;
            const ot = ((other.tagName === "INPUT" ? other.value : other.textContent) || "").trim();
            if (/reject/i.test(ot)) {
              other.dataset.zxUpiRejectBind = "1";
              other.addEventListener("click", function() { setHiddenMode(form, "wallet"); pendingUpiUntil = 0; }, true);
            }
          });
        }
        if (form && form.dataset.zxUpiSubmitBind !== "1") {
          form.dataset.zxUpiSubmitBind = "1";
          form.addEventListener("submit", function(e) {
            const sub = e.submitter;
            if (sub && /reject/i.test(((sub.tagName === "INPUT" ? sub.value : sub.textContent) || "").trim())) {
              setHiddenMode(form, "wallet"); pendingUpiUntil = 0; return;
            }
            setHiddenMode(form, sel.value === "upi" ? "upi" : "wallet");
            pendingUpiUntil = sel.value === "upi" ? (Date.now() + 2500) : 0;
          }, true);
        }
        applyMode();
      });

      document.querySelectorAll("span, div").forEach(el => {
        if (el.children.length !== 0 || el.dataset.zxUpiBadged === "1") return;
        if ((el.textContent || "").trim().toUpperCase() !== "APPROVED") return;
        const card = el.closest("article, .card, [class*='card'], .claim-item, li") || (el.parentElement && el.parentElement.parentElement);
        if (!card || card.querySelector(".zx-upi-done-badge")) return;
        if (/payment done\s*\(upi\)|upi payment done|paid via upi/i.test(card.textContent || "")) {
          el.dataset.zxUpiBadged = "1";
          const b = document.createElement("span");
          b.className = "zx-upi-done-badge";
          b.textContent = "UPI · PAYMENT DONE";
          el.insertAdjacentElement("afterend", b);
        }
      });
    } finally { busy = false; }
  }

  function boot() {
    enhanceClaims();
    setTimeout(enhanceClaims, 300);
    new MutationObserver(() => { if (!busy) enhanceClaims(); }).observe(document.body, { childList: true, subtree: true });
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", boot);
  else boot();
})();
