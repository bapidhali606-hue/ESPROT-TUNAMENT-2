(function() {
  if (window._zxProMakeoverLoaded) return;
  if (location.pathname.toLowerCase().startsWith("/admin")) return;
  window._zxProMakeoverLoaded = true;

  const SVG_PATHS = {
    gamepad: '<line x1="6" x2="10" y1="11" y2="11"/><line x1="8" x2="8" y1="9" y2="13"/><line x1="15" x2="15.01" y1="12" y2="12"/><line x1="18" x2="18.01" y1="10" y2="10"/><rect width="20" height="12" x="2" y="6" rx="6"/>',
    check: '<path d="M22 11.08V12a10 10 0 1 1-5.93-9.14"/><polyline points="22 4 12 14.01 9 11.01"/>',
    crosshair: '<circle cx="12" cy="12" r="10"/><line x1="22" x2="18" y1="12" y2="12"/><line x1="6" x2="2" y1="12" y2="12"/><line x1="12" x2="12" y1="6" y2="2"/><line x1="12" x2="12" y1="22" y2="18"/>',
    trophy: '<path d="M6 9H4.5a2.5 2.5 0 0 1 0-5H6"/><path d="M18 9h1.5a2.5 2.5 0 0 0 0-5H18"/><path d="M4 22h16"/><path d="M10 14.66V17c0 .55-.47.98-.97 1.21C7.85 18.75 7 20.24 7 22"/><path d="M14 14.66V17c0 .55.47.98.97 1.21C16.15 18.75 17 20.24 17 22"/><path d="M18 2H6v7a6 6 0 0 0 12 0V2Z"/>',
    flame: '<path d="M8.5 14.5A2.5 2.5 0 0 0 11 12c0-1.38-.5-2-1-3-1.072-2.143-.224-4.054 2-6 .5 2.5 2 4.9 4 6.5 2 1.6 3 3.5 3 5.5a7 7 0 1 1-14 0c0-1.153.433-2.294 1-3a2.5 2.5 0 0 0 2.5 2.5z"/>',
    zap: '<polygon points="13 2 3 14 12 14 11 22 21 10 12 10 13 2"/>',
    wallet: '<path d="M19 7V4a1 1 0 0 0-1-1H5a2 2 0 0 0 0 4h15a1 1 0 0 1 1 1v4h-3a2 2 0 0 0 0 4h3a1 1 0 0 0 1-1v-2a1 1 0 0 0-1-1"/><path d="M3 5v14a2 2 0 0 0 2 2h15a1 1 0 0 0 1-1v-4"/>',
    shield: '<path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/>',
    bell: '<path d="M6 8a6 6 0 0 1 12 0c0 7 3 9 3 9H3s3-2 3-9"/><path d="M10.3 21a1.94 1.94 0 0 0 3.4 0"/>',
    coin: '<circle cx="12" cy="12" r="9"/><path d="M14.5 9.5a2.5 2.5 0 0 0-5 0c0 2.5 5 1.5 5 4.5a2.5 2.5 0 0 1-5 0"/><path d="M12 6v12"/>'
  };

  function makeSvg(name, cls) {
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("fill", "none");
    svg.setAttribute("stroke", "currentColor");
    svg.setAttribute("stroke-width", "1.9");
    svg.setAttribute("stroke-linecap", "round");
    svg.setAttribute("stroke-linejoin", "round");
    svg.setAttribute("aria-hidden", "true");
    if (cls) svg.setAttribute("class", cls);
    svg.innerHTML = SVG_PATHS[name] || "";
    return svg;
  }

  function addWatermark(card, iconName, badgeText) {
    if (!card.querySelector(".zx-fx-watermark")) card.appendChild(makeSvg(iconName, "zx-fx-watermark"));
    if (badgeText && !card.querySelector(".zx-fx-badge")) {
      const b = document.createElement("span");
      b.className = "zx-fx-badge";
      b.textContent = badgeText;
      card.appendChild(b);
    }
  }

  function animateValue(el) {
    if (!el || el.dataset.zxCounted === "1") return;
    if (el.closest("header, nav, .navbar, .topbar, .bottom-nav, .mobile-nav, table")) return;
    const raw = (el.textContent || "").trim();
    const m = raw.match(/^(₹\s*)?(\d+(?:\.\d+)?)$/);
    if (!m) return;
    const prefix = m[1] ? "₹" : "";
    const numStr = m[2];
    const target = parseFloat(numStr);
    if (!Number.isFinite(target) || target <= 0) return;
    el.dataset.zxCounted = "1";
    const dec = numStr.includes(".") ? (numStr.split(".")[1] || "").length : 0;
    const dur = 500;
    const start = performance.now();
    function tick(now) {
      const t = Math.min(1, (now - start) / dur);
      const ease = 1 - Math.pow(1 - t, 3);
      const cur = target * ease;
      el.textContent = prefix + (dec ? cur.toFixed(dec) : Math.round(cur));
      if (t < 1) requestAnimationFrame(tick);
      else el.textContent = prefix + numStr;
    }
    requestAnimationFrame(tick);
  }

  function enhanceHero() {
    let hero = document.querySelector(".hero, .hero-card, .hero-banner, .banner-card, section.hero");
    if (!hero) {
      const cands = document.querySelectorAll("main section, main div, .container > div");
      for (const el of cands) {
        const txt = (el.textContent || "");
        if (/browse matches/i.test(txt) && /competitive|tournaments/i.test(txt) && txt.length < 480) {
          hero = el;
          break;
        }
      }
    }
    if (!hero || hero.dataset.zxHeroDone === "1") return hero;
    hero.dataset.zxHeroDone = "1";
    hero.classList.add("zx-fx-hero", "zx-fx-enter");

    if (!hero.querySelector(".zx-fx-live-pill")) {
      const pill = document.createElement("div");
      pill.className = "zx-fx-live-pill";
      pill.innerHTML = '<span class="zx-fx-live-dot"></span><span>LIVE ARENA</span>';
      hero.insertBefore(pill, hero.firstChild);
    }

    const heading = hero.querySelector("h1, h2");
    if (heading) {
      const walker = document.createTreeWalker(heading, NodeFilter.SHOW_TEXT);
      let n;
      const targets = [];
      while ((n = walker.nextNode())) {
        if (/PRO\s*\+/i.test(n.nodeValue || "")) targets.push(n);
      }
      targets.forEach(node => {
        const val = node.nodeValue || "";
        const m = val.match(/(PRO\s*\+)/i);
        if (!m) return;
        const frag = document.createDocumentFragment();
        if (m.index > 0) frag.appendChild(document.createTextNode(val.slice(0, m.index)));
        const sp = document.createElement("span");
        sp.className = "zx-fx-nowrap";
        sp.textContent = m[1].replace(/\s+/g, " ");
        frag.appendChild(sp);
        const tail = val.slice(m.index + m[0].length);
        if (tail) frag.appendChild(document.createTextNode(tail));
        node.parentNode.replaceChild(frag, node);
      });
    }

    hero.querySelectorAll("a, button").forEach(btn => {
      if (/browse matches/i.test(btn.textContent || "")) btn.classList.add("zx-fx-cta");
    });

    if (!hero.querySelector(".zx-fx-chips")) {
      const row = document.createElement("div");
      row.className = "zx-fx-chips";
      [["bell", "Instant Room ID"], ["shield", "Verified INR"], ["coin", "Daily Rewards"]].forEach(([ico, text]) => {
        const chip = document.createElement("span");
        chip.className = "zx-fx-chip";
        chip.appendChild(makeSvg(ico, ""));
        const t = document.createElement("span");
        t.textContent = text;
        chip.appendChild(t);
        row.appendChild(chip);
      });
      hero.appendChild(row);
    }
    return hero;
  }

  function findProfileCard() {
    const root = document.querySelector("main") || document.body;
    for (const btn of root.querySelectorAll("a, button")) {
      if (/claim prize/i.test((btn.textContent || "").trim())) {
        let cur = btn.parentElement;
        for (let i = 0; i < 4 && cur && cur !== document.body; i++) {
          const txt = (cur.textContent || "");
          if (/uid\s*\d{6,}/i.test(txt) && txt.length < 240) return cur;
          cur = cur.parentElement;
        }
      }
    }
    return null;
  }

  function buildTicker() {
    const wrap = document.createElement("div");
    wrap.className = "zx-fx-ticker zx-fx-enter";
    const tag = document.createElement("div");
    tag.className = "zx-fx-ticker-tag";
    tag.innerHTML = '<span class="zx-fx-live-dot" style="width:6px;height:6px;background:#fff;"></span><span>LIVE</span>';
    const vp = document.createElement("div");
    vp.className = "zx-fx-ticker-viewport";
    const track = document.createElement("div");
    track.className = "zx-fx-ticker-track";
    const items = [
      ["flame", "Free Fire & CODM Daily Squad Rooms Open"],
      ["bell", "Instant Room ID & Password Alerts"],
      ["trophy", "Per-Kill INR Rewards & Fast Payouts"],
      ["zap", "Complete Daily Tasks to Earn Free Coins"]
    ];
    for (let r = 0; r < 2; r++) {
      items.forEach(([ico, text]) => {
        const sp = document.createElement("span");
        sp.className = "zx-fx-titem";
        sp.appendChild(makeSvg(ico, ""));
        const tx = document.createElement("span");
        tx.textContent = text;
        sp.appendChild(tx);
        track.appendChild(sp);
      });
    }
    vp.appendChild(track);
    wrap.appendChild(tag);
    wrap.appendChild(vp);
    return wrap;
  }

  function maybeInsertTicker(hero, profileCard) {
    const p = location.pathname.toLowerCase().replace(/\/+$/, "") || "/";
    if (!(p === "/" || p === "/home" || p === "/dashboard")) return;
    if (document.querySelector(".zx-fx-ticker")) return;
    const anchor = hero || profileCard;
    if (anchor && anchor.parentElement) anchor.insertAdjacentElement("afterend", buildTicker());
  }

  function findTileCard(el, rejectRegex) {
    let cur = el;
    for (let i = 0; i < 4 && cur && cur !== document.body; i++) {
      if (cur.closest("header, nav, .navbar, .topbar, .bottom-nav, .mobile-nav, table, .zx-fx-hero")) return null;
      const txt = (cur.textContent || "").replace(/\s+/g, " ").trim();
      if (txt.length > 55) break;
      if (rejectRegex && rejectRegex.test(txt)) break;
      const cls = String(cur.className || "").toLowerCase();
      if (cur.tagName === "A" || cls.includes("card") || cls.includes("tile") || cls.includes("stat") || cls.includes("box")) return cur;
      const par = cur.parentElement;
      if (par) {
        const ps = getComputedStyle(par);
        if ((ps.display === "grid" || ps.display === "flex") && par.children.length >= 2) return cur;
      }
      cur = par;
    }
    return null;
  }

  function enhanceTiles() {
    const root = document.querySelector("main") || document.body;
    const specs = [
      { test: /^MY MATCHES$/i, cls: ["zx-fx-stat", "zx-fx-blue"], ico: "gamepad", badge: "", reject: /COMPLETED|MY KILLS|PRIZE WON/i },
      { test: /^COMPLETED$/i, cls: ["zx-fx-stat", "zx-fx-teal"], ico: "check", badge: "", reject: /MY MATCHES|MY KILLS|PRIZE WON/i },
      { test: /^MY KILLS$/i, cls: ["zx-fx-stat", "zx-fx-rose"], ico: "crosshair", badge: "", reject: /MY MATCHES|COMPLETED|PRIZE WON/i },
      { test: /^PRIZE WON$/i, cls: ["zx-fx-stat", "zx-fx-gold"], ico: "trophy", badge: "", reject: /MY MATCHES|COMPLETED|MY KILLS/i },
      { test: /^FREE FIRE$/i, cls: ["zx-fx-tile", "zx-fx-ff"], ico: "flame", badge: "HOT", reject: /CODM|TASKS|WALLET/i },
      { test: /^CODM$/i, cls: ["zx-fx-tile", "zx-fx-codm"], ico: "crosshair", badge: "PRO", reject: /FREE FIRE|TASKS|WALLET/i },
      { test: /^TASKS$/i, cls: ["zx-fx-tile", "zx-fx-tasks"], ico: "zap", badge: "FREE", reject: /FREE FIRE|CODM|WALLET/i },
      { test: /^WALLET$/i, cls: ["zx-fx-tile", "zx-fx-wallet"], ico: "wallet", badge: "INR", reject: /FREE FIRE|CODM|TASKS|AVAILABLE WALLET/i }
    ];
    let delayIdx = 0;
    root.querySelectorAll("div, span, p, strong, b, h3, h4").forEach(el => {
      if (el.children.length > 0) return;
      const t = (el.textContent || "").trim();
      if (!t || t.length > 18) return;
      for (const spec of specs) {
        if (!spec.test.test(t)) continue;
        const card = findTileCard(el, spec.reject);
        if (!card || card.dataset.zxTileDone === "1") break;
        if (spec.test.source.includes("WALLET") && !/₹\s*\d/.test(card.textContent || "")) break;
        card.dataset.zxTileDone = "1";
        spec.cls.forEach(c => card.classList.add(c));
        card.classList.add("zx-fx-enter");
        card.style.animationDelay = Math.min(delayIdx * 45, 280) + "ms";
        delayIdx++;
        addWatermark(card, spec.ico, spec.badge);
        if (spec.cls.includes("zx-fx-stat")) {
          card.querySelectorAll("div, span, p, strong, b, h2, h3").forEach(ch => {
            if (ch.children.length === 0 && /^(?:₹\s*)?\d+(?:\.\d+)?$/.test((ch.textContent || "").trim())) {
              ch.classList.add("zx-fx-num");
              animateValue(ch);
            }
          });
        }
        setTimeout(() => { card.style.animationDelay = ""; }, 700);
        break;
      }
    });
  }

  function enhanceReferBanner() {
    const root = document.querySelector("main") || document.body;
    root.querySelectorAll("a, div").forEach(el => {
      if (el.dataset.zxReferDone === "1") return;
      if (el.children.length === 0 && /refer\s*&\s*earn/i.test(el.textContent || "")) {
        let cur = el.parentElement;
        for (let i = 0; i < 4 && cur && cur !== document.body; i++) {
          const txt = (cur.textContent || "");
          if (/share your link|per friend|coins/i.test(txt) && txt.length < 160) {
            cur.dataset.zxReferDone = "1";
            cur.classList.add("zx-fx-refer");
            break;
          }
          cur = cur.parentElement;
        }
      }
    });
  }

  function bindRipple() {
    if (window._zxRippleBound) return;
    window._zxRippleBound = true;
    document.addEventListener("pointerdown", function(e) {
      const target = e.target.closest(".zx-fx-tile, .zx-fx-stat, .zx-fx-cta");
      if (!target) return;
      const rect = target.getBoundingClientRect();
      const size = Math.max(rect.width, rect.height);
      const rip = document.createElement("span");
      rip.className = "zx-fx-ripple";
      rip.style.width = rip.style.height = size + "px";
      rip.style.left = (e.clientX - rect.left - size / 2) + "px";
      rip.style.top = (e.clientY - rect.top - size / 2) + "px";
      target.appendChild(rip);
      setTimeout(() => rip.remove(), 500);
    }, { passive: true });
  }

  function boot() {
    const hero = enhanceHero();
    const profileCard = findProfileCard();
    if (profileCard) {
      profileCard.classList.add("zx-fx-profile-card", "zx-fx-enter");
      profileCard.querySelectorAll("a, button").forEach(b => {
        if (/add/i.test(b.textContent || "") && /₹/.test(b.textContent || "")) b.classList.add("zx-fx-cta");
      });
    }
    maybeInsertTicker(hero, profileCard);
    enhanceTiles();
    enhanceReferBanner();
    bindRipple();
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", boot);
  else boot();
  setTimeout(boot, 260);
})();
