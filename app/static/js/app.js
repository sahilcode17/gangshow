/* GangShow: tiny progressive-enhancement JS. No build step. */
(function () {
  "use strict";
  const csrf = () => (document.querySelector('meta[name="csrf"]') || {}).content || "";
  const post = (url, data, opts) => {
    const fd = new FormData();
    Object.entries(data || {}).forEach(([k, v]) => fd.append(k, v));
    return fetch(url, Object.assign({ method: "POST", body: fd, headers: { "X-CSRF-Token": csrf() }, credentials: "same-origin" }, opts || {}));
  };

  document.addEventListener("click", async (ev) => {
    const copyBtn = ev.target.closest("[data-copy]");
    if (copyBtn) {
      const el = document.querySelector(copyBtn.dataset.copy);
      const text = el ? (el.value !== undefined ? el.value : el.textContent).trim() : "";
      try { await navigator.clipboard.writeText(text); }
      catch (e) { if (el && el.select) { el.select(); document.execCommand("copy"); } }
      const old = copyBtn.textContent; copyBtn.textContent = "Copied ✓"; setTimeout(() => (copyBtn.textContent = old), 1500);
      return;
    }
    const vt = ev.target.closest("[data-veto-toggle]");
    if (vt) { document.querySelector(vt.dataset.vetoToggle).classList.toggle("open"); return; }
    const sh = ev.target.closest("[data-share]");
    if (sh) { ev.preventDefault(); sharePanel(sh); }
  });

  // trait chips: max N checked
  document.addEventListener("change", (ev) => {
    const box = ev.target.closest(".chips[data-max]");
    if (!box || ev.target.type !== "checkbox") return;
    const max = +box.dataset.max;
    const checked = box.querySelectorAll("input:checked");
    if (checked.length > max) ev.target.checked = false;
  });

  // character counters
  document.querySelectorAll("[data-counter]").forEach((ta) => {
    const out = document.querySelector(ta.dataset.counter);
    const upd = () => out && (out.textContent = ta.value.length);
    ta.addEventListener("input", upd); upd();
  });

  // share a panel as PNG (only offered when everyone in it allowed sharing; server re-checks and logs)
  let h2i = null;
  function loadH2I() {
    if (h2i) return h2i;
    h2i = new Promise((res, rej) => {
      const s = document.createElement("script");
      s.src = "https://cdn.jsdelivr.net/npm/html-to-image@1.11.11/dist/html-to-image.js";
      s.onload = () => res(window.htmlToImage); s.onerror = rej; document.head.appendChild(s);
    });
    return h2i;
  }
  async function sharePanel(btn) {
    const pid = btn.dataset.share, gid = btn.dataset.group;
    const panel = document.getElementById("panel-" + pid);
    btn.disabled = true;
    try {
      const r = await post(`/g/${gid}/p/${pid}/share`);
      if (!r.ok) { alert((await r.text()).replace(/<[^>]+>/g, "") || "Can't share this panel."); return; }
      const lib = await loadH2I();
      panel.classList.add("exporting");
      const blob = await lib.toBlob(panel, { pixelRatio: 2, cacheBust: true, backgroundColor: "#ffffff" });
      panel.classList.remove("exporting");
      const file = new File([blob], `gangshow-panel-${pid}.png`, { type: "image/png" });
      if (navigator.canShare && navigator.canShare({ files: [file] })) {
        await navigator.share({ files: [file], title: "GangShow" });
      } else {
        const a = document.createElement("a"); a.href = URL.createObjectURL(blob); a.download = file.name; a.click();
        setTimeout(() => URL.revokeObjectURL(a.href), 4000);
      }
    } catch (e) { console.error(e); } finally { panel && panel.classList.remove("exporting"); btn.disabled = false; }
  }

  // episode analytics: finished (scrolled to the end) + visible read time
  const ep = document.getElementById("episode");
  if (ep && ep.dataset.track) {
    const base = `/g/${ep.dataset.group}/e/${ep.dataset.episode}`;
    const end = document.getElementById("episode-end");
    let done = false;
    if (end && "IntersectionObserver" in window) {
      new IntersectionObserver((entries, obs) => {
        if (!done && entries.some((e) => e.isIntersecting)) { done = true; post(base + "/finished"); obs.disconnect(); }
      }).observe(end);
    }
    let visibleMs = 0, since = document.visibilityState === "visible" ? Date.now() : null;
    const flush = () => {
      if (since) { visibleMs += Date.now() - since; since = document.visibilityState === "visible" ? Date.now() : null; }
      post(base + "/readtime", { seconds: Math.round(visibleMs / 1000) }, { keepalive: true });
    };
    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "hidden") flush(); else since = Date.now();
    });
    window.addEventListener("pagehide", flush);
    setInterval(() => { if (document.visibilityState === "visible") flush(); }, 30000);
  }
})();
