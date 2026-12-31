(function() {
  if (window._zxAccIdWalletLoaded) return;
  window._zxAccIdWalletLoaded = true;

  if (!document.getElementById("zx-accid-wallet-style")) {
    const st = document.createElement("style");
    st.id = "zx-accid-wallet-style";
    st.textContent = [
      ".zx-aw-box{margin:0 0 14px;padding:11px 12px;border-radius:12px;background:rgba(15,23,42,0.72);border:1px solid #4c1d95;box-sizing:border-box;}",
      ".zx-aw-label{display:block;font-size:12px;font-weight:700;color:#e2e8f0;margin-bottom:6px;letter-spacing:0.2px;}",
      ".zx-aw-row{display:flex;gap:8px;align-items:center;}",
      ".zx-aw-input{flex:1;min-width:0;height:40px;padding:0 12px;border-radius:10px;border:1px solid #334155;background:#0b1220;color:#f8fafc;font-size:14px;font-weight:600;outline:none;box-sizing:border-box;}",
      ".zx-aw-input:focus{border-color:#a855f7;box-shadow:0 0 0 2px rgba(168,85,247,0.25);}",
      ".zx-aw-input.is-ok{border-color:#10b981;box-shadow:0 0 0 2px rgba(16,185,129,0.2);}",
      ".zx-aw-input.is-err{border-color:#f43f5e;box-shadow:0 0 0 2px rgba(244,63,94,0.22);}",
      ".zx-aw-find-btn{height:40px;padding:0 14px;border-radius:10px;border:1px solid #7c3aed;background:#2e1065;color:#f5f3ff;font-size:13px;font-weight:700;cursor:pointer;white-space:nowrap;}",
      ".zx-aw-status{margin-top:6px;font-size:12px;font-weight:600;line-height:1.35;color:#94a3b8;min-height:16px;}",
      ".zx-aw-status.is-ok{color:#34d399;}",
      ".zx-aw-status.is-err{color:#fb7185;}",
      ".zx-aw-status.is-warn{color:#fbbf24;}",
      ".zx-aw-mode-row{display:flex;gap:8px;margin:0 0 10px;width:100%;box-sizing:border-box;}",
      ".zx-aw-pill{flex:1;height:36px;border-radius:10px;border:1px solid #334155;background:#0f172a;color:#cbd5e1;font-size:12.5px;font-weight:700;cursor:pointer;transition:all 0.12s ease;}",
      ".zx-aw-pill.is-add-active{background:rgba(16,185,129,0.18);border-color:#10b981;color:#6ee7b7;}",
      ".zx-aw-pill.is-sub-active{background:rgba(244,63,94,0.18);border-color:#f43f5e;color:#fda4af;}",
      ".zx-aw-preview{margin:6px 0 10px;font-size:12px;font-weight:700;color:#67e8f9;min-height:16px;}",
      ".zx-aw-preview.is-warn{color:#fbbf24;}"
    ].join("");
    (document.head || document.documentElement).appendChild(st);
  }

  function cleanAccQuery(raw) {
    return String(raw || "")
      .trim()
      .replace(/^(?:account\s*id|acc(?:ount)?\s*no|acc\s*id|id)\s*[:#-]?\s*/i, "")
      .replace(/^#/, "")
      .trim();
  }

  function fmtMoney(v) {
    const n = Number(v);
    if (!Number.isFinite(n)) return "0";
    return Number.isInteger(n) ? String(n) : n.toFixed(2).replace(/\.00$/, ".0");
  }

  function findCreditForm() {
    const forms = Array.from(document.querySelectorAll("form"));
    for (const f of forms) {
      const txt = (f.textContent || "");
      const hasSelect = f.querySelectorAll("select").length >= 1;
      if (!hasSelect) continue;
      if (/apply points/i.test(txt) || (/select currency/i.test(txt) && /points/i.test(txt))) {
        return f;
      }
      const card = f.closest("section, article, .card, [class*='card'], div");
      if (card && /admin credit\s*\/\s*deduct/i.test(card.textContent || "") && (f.querySelector("select"))) {
        return f;
      }
    }
    const heads = Array.from(document.querySelectorAll("h1,h2,h3,h4,div,strong"));
    for (const h of heads) {
      if (h.children.length === 0 && /admin credit\s*\/\s*deduct/i.test(h.textContent || "")) {
        let cur = h.parentElement;
        for (let i = 0; i < 4 && cur; i++) {
          const f = cur.querySelector("form");
          if (f && f.querySelector("select")) return f;
          cur = cur.parentElement;
        }
      }
    }
    return null;
  }

  function classifyControls(form) {
    const selects = Array.from(form.querySelectorAll("select"));
    let currencySel = null;
    let playerSel = null;
    for (const s of selects) {
      const meta = (s.name || "") + " " + (s.id || "");
      const optTxt = Array.from(s.options).map(o => o.textContent || "").join(" ");
      if (!currencySel && (/currency|wallet_type|unit|kind|mode/i.test(meta) || (/coin/i.test(optTxt) && /wallet|₹|rupee/i.test(optTxt)))) {
        currencySel = s;
      } else if (!playerSel) {
        playerSel = s;
      }
    }
    if (!playerSel && selects.length) playerSel = selects[0];

    const inputs = Array.from(form.querySelectorAll("input")).filter(inp => {
      const t = (inp.type || "text").toLowerCase();
      return t !== "hidden" && t !== "submit" && t !== "button" && !inp.classList.contains("zx-aw-input");
    });
    let amountInp = inputs.find(inp => {
      const meta = (inp.placeholder || "") + " " + (inp.name || "") + " " + (inp.id || "");
      return /100\s*or\s*-25|point|amount|delta|credit/i.test(meta);
    }) || inputs.find(inp => (inp.type || "").toLowerCase() === "number") || inputs[0] || null;

    return { playerSel, currencySel, amountInp };
  }

  function setupForm(form, users) {
    if (!form || form.dataset.zxAwReady === "1") return;
    const { playerSel, currencySel, amountInp } = classifyControls(form);
    if (!playerSel) return;
    form.dataset.zxAwReady = "1";

    const byAcc = new Map();
    const byUid = new Map();
    const byPk = new Map();
    const byName = new Map();

    users.forEach(u => {
      if (u.id !== undefined && u.id !== null) byPk.set(String(u.id), u);
      if (u.account_id) byAcc.set(String(u.account_id).trim().toUpperCase(), u);
      if (u.uid) {
        const uk = String(u.uid).trim();
        if (!byUid.has(uk)) byUid.set(uk, []);
        byUid.get(uk).push(u);
      }
      if (u.name) {
        const nk = String(u.name).trim().toLowerCase();
        if (!byName.has(nk)) byName.set(nk, []);
        byName.get(nk).push(u);
      }
    });

    function findUserForOption(opt) {
      if (!opt) return null;
      const val = String(opt.value || "").trim();
      if (byPk.has(val)) return byPk.get(val);
      if (byAcc.has(val.toUpperCase())) return byAcc.get(val.toUpperCase());
      const txt = (opt.textContent || "").trim();
      const idM = txt.match(/\bID\s*:\s*([A-Za-z0-9_-]+)/i);
      if (idM && byAcc.has(idM[1].toUpperCase())) return byAcc.get(idM[1].toUpperCase());
      return null;
    }

    Array.from(playerSel.options).forEach(opt => {
      const u = findUserForOption(opt);
      if (!u || !u.account_id) return;
      const curTxt = opt.textContent || "";
      if (!curTxt.includes(u.account_id)) {
        opt.textContent = curTxt.trim() + " [ID: " + u.account_id + "]";
      }
    });

    const box = document.createElement("div");
    box.className = "zx-aw-box";
    const lbl = document.createElement("label");
    lbl.className = "zx-aw-label";
    lbl.textContent = "Find Player by Account ID";
    const row = document.createElement("div");
    row.className = "zx-aw-row";
    const accInp = document.createElement("input");
    accInp.type = "text";
    accInp.className = "zx-aw-input";
    accInp.autocomplete = "off";
    accInp.placeholder = "Account ID likhun (e.g. 25319194)";
    const findBtn = document.createElement("button");
    findBtn.type = "button";
    findBtn.className = "zx-aw-find-btn";
    findBtn.textContent = "Find";
    row.appendChild(accInp);
    row.appendChild(findBtn);
    const statusEl = document.createElement("div");
    statusEl.className = "zx-aw-status";
    statusEl.textContent = "Account ID dile player auto-select hobe.";
    box.appendChild(lbl);
    box.appendChild(row);
    box.appendChild(statusEl);
    form.insertBefore(box, form.firstChild);

    let mode = "add";
    let addBtn = null, subBtn = null, previewEl = null;
    if (amountInp) {
      const modeRow = document.createElement("div");
      modeRow.className = "zx-aw-mode-row";
      addBtn = document.createElement("button");
      addBtn.type = "button";
      addBtn.className = "zx-aw-pill is-add-active";
      addBtn.textContent = "+ Barano (Add)";
      subBtn = document.createElement("button");
      subBtn.type = "button";
      subBtn.className = "zx-aw-pill";
      subBtn.textContent = "- Komano (Deduct)";
      modeRow.appendChild(addBtn);
      modeRow.appendChild(subBtn);

      previewEl = document.createElement("div");
      previewEl.className = "zx-aw-preview";

      const anchor = amountInp.closest("div.form-group, div.field, label") || amountInp.parentElement;
      if (anchor && anchor.parentElement) {
        anchor.parentElement.insertBefore(modeRow, anchor);
        anchor.insertAdjacentElement("afterend", previewEl);
      }
      if (String(amountInp.value || "").trim().startsWith("-")) {
        mode = "deduct";
      }
    }

    function setStatus(cls, text) {
      statusEl.className = "zx-aw-status" + (cls ? " " + cls : "");
      statusEl.textContent = text;
      accInp.classList.toggle("is-ok", cls === "is-ok");
      accInp.classList.toggle("is-err", cls === "is-err");
    }

    function isWalletCurrency() {
      if (!currencySel) return true;
      const opt = currencySel.options[currencySel.selectedIndex];
      const txt = ((opt && opt.textContent) || "") + " " + (currencySel.value || "");
      if (/coin|point/i.test(txt) && !/wallet|₹|rupee|inr/i.test(txt)) return false;
      return true;
    }

    function currentSelectedUser() {
      const opt = playerSel.options[playerSel.selectedIndex];
      return findUserForOption(opt);
    }

    function refreshPillsAndPreview() {
      if (!addBtn || !subBtn || !previewEl || !amountInp) return;
      addBtn.classList.toggle("is-add-active", mode === "add");
      subBtn.classList.toggle("is-sub-active", mode === "deduct");

      const raw = String(amountInp.value || "").trim().replace(/[₹,\s]/g, "");
      const num = parseFloat(raw);
      const u = currentSelectedUser();
      if (!u || !Number.isFinite(num) || num === 0) {
        previewEl.className = "zx-aw-preview";
        previewEl.textContent = "";
        return;
      }
      const delta = mode === "deduct" ? -Math.abs(num) : Math.abs(num);
      const walletMode = isWalletCurrency();
      const curBal = walletMode ? Number(u.wallet || 0) : Number(u.coins || 0);
      const nextBal = Math.round((curBal + delta) * 100) / 100;
      const warn = nextBal < 0 ? " (Minus balance warning!)" : "";
      previewEl.className = "zx-aw-preview" + (nextBal < 0 ? " is-warn" : "");
      if (walletMode) {
        previewEl.textContent = "Preview: ₹" + fmtMoney(curBal) + " -> ₹" + fmtMoney(nextBal) + warn;
      } else {
        previewEl.textContent = "Preview: " + fmtMoney(curBal) + " -> " + fmtMoney(nextBal) + " Coins" + warn;
      }
    }

    function normalizeAmountSign() {
      if (!amountInp) return;
      const raw = String(amountInp.value || "").trim().replace(/[₹,\s]/g, "");
      if (!raw) return;
      const num = parseFloat(raw);
      if (!Number.isFinite(num) || num === 0) return;
      const signed = mode === "deduct" ? -Math.abs(num) : Math.abs(num);
      amountInp.value = Number.isInteger(signed) ? String(signed) : String(Math.round(signed * 100) / 100);
    }

    function findOptionForUser(u) {
      const opts = Array.from(playerSel.options);
      let opt = opts.find(o => String(o.value).trim() === String(u.id));
      if (opt) return opt;
      if (u.account_id) {
        opt = opts.find(o => String(o.value).trim().toUpperCase() === String(u.account_id).toUpperCase());
        if (opt) return opt;
        opt = opts.find(o => (o.textContent || "").includes(u.account_id));
        if (opt) return opt;
      }
      if (u.name) {
        const nk = String(u.name).trim().toLowerCase();
        const nameMatches = opts.filter(o => (o.textContent || "").trim().toLowerCase().startsWith(nk));
        if (nameMatches.length === 1) return nameMatches[0];
      }
      return null;
    }

    let matchState = "empty";
    let syncingFromSelect = false;

    function runLookup() {
      const q = cleanAccQuery(accInp.value);
      if (!q) {
        matchState = "empty";
        setStatus("", "Account ID dile player auto-select hobe.");
        refreshPillsAndPreview();
        return;
      }
      const user = byAcc.get(q.toUpperCase());
      if (!user) {
        matchState = "not_found";
        const uidMatches = byUid.get(q);
        if (uidMatches && uidMatches.length) {
          const hint = uidMatches[0];
          setStatus("is-err", "Eti Game UID (" + (hint.name || "Player") + "). Account ID: " + (hint.account_id || "N/A"));
        } else {
          setStatus("is-err", 'Account ID "' + q + '" khuje pawa jayni.');
        }
        refreshPillsAndPreview();
        return;
      }
      const opt = findOptionForUser(user);
      if (!opt) {
        matchState = "no_opt";
        setStatus("is-warn", "Found " + (user.name || "Player") + " (ID: " + user.account_id + "), kintu dropdown-e match hoyni.");
        refreshPillsAndPreview();
        return;
      }
      matchState = "ok";
      syncingFromSelect = true;
      playerSel.value = opt.value;
      playerSel.dispatchEvent(new Event("change", { bubbles: true }));
      syncingFromSelect = false;
      setStatus(
        "is-ok",
        "Selected: " + (user.name || "Player") + " · ID: " + user.account_id + " · ₹" + fmtMoney(user.wallet) + " · " + fmtMoney(user.coins) + " Coins"
      );
      refreshPillsAndPreview();
    }

    accInp.addEventListener("input", runLookup);
    accInp.addEventListener("change", runLookup);
    accInp.addEventListener("keydown", function(e) {
      if (e.key === "Enter") {
        e.preventDefault();
        runLookup();
        if (matchState === "ok" && amountInp) amountInp.focus();
      }
    });
    findBtn.addEventListener("click", function() {
      runLookup();
      if (matchState === "ok" && amountInp) amountInp.focus();
    });

    playerSel.addEventListener("change", function() {
      if (syncingFromSelect) return;
      const u = currentSelectedUser();
      if (u && u.account_id) {
        accInp.value = u.account_id;
        matchState = "ok";
        setStatus(
          "is-ok",
          "Selected: " + (u.name || "Player") + " · ID: " + u.account_id + " · ₹" + fmtMoney(u.wallet) + " · " + fmtMoney(u.coins) + " Coins"
        );
      }
      refreshPillsAndPreview();
    });

    if (currencySel) currencySel.addEventListener("change", refreshPillsAndPreview);

    if (addBtn && subBtn && amountInp) {
      addBtn.addEventListener("click", function() {
        mode = "add";
        normalizeAmountSign();
        refreshPillsAndPreview();
        amountInp.focus();
      });
      subBtn.addEventListener("click", function() {
        mode = "deduct";
        normalizeAmountSign();
        refreshPillsAndPreview();
        amountInp.focus();
      });
      amountInp.addEventListener("input", function() {
        const v = String(amountInp.value || "").trim();
        if (v.startsWith("-")) mode = "deduct";
        else if (v.startsWith("+")) mode = "add";
        refreshPillsAndPreview();
      });
      amountInp.addEventListener("blur", function() {
        normalizeAmountSign();
        refreshPillsAndPreview();
      });
    }

    form.addEventListener("submit", function(e) {
      if (cleanAccQuery(accInp.value)) {
        runLookup();
        if (matchState !== "ok") {
          e.preventDefault();
          e.stopPropagation();
          accInp.focus();
          return;
        }
      }
      normalizeAmountSign();
    }, true);

    const initUser = currentSelectedUser();
    if (initUser && initUser.account_id) {
      setStatus(
        "is-ok",
        "Current: " + (initUser.name || "Player") + " · ID: " + initUser.account_id + " · ₹" + fmtMoney(initUser.wallet) + " · " + fmtMoney(initUser.coins) + " Coins"
      );
    }
    refreshPillsAndPreview();
  }

  let loadedUsers = null;
  function boot() {
    const form = findCreditForm();
    if (!form || form.dataset.zxAwReady === "1") return;
    if (loadedUsers) {
      setupForm(form, loadedUsers);
      return;
    }
    fetch("/api/admin/zx-users-lookup", { cache: "no-store", credentials: "same-origin" })
      .then(r => r.ok ? r.json() : null)
      .then(data => {
        if (!data || !data.ok || !Array.isArray(data.users)) return;
        loadedUsers = data.users;
        setupForm(form, loadedUsers);
      })
      .catch(() => {});
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }
  setTimeout(boot, 350);
})();
