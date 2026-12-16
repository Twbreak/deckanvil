"use strict";

// 還沒有 Forge 時，對打和店家賽頁最上面的安裝引導（見 viewer/forgesetup.py）。裝好了就不顯示。

const FS_JDK_URL = "https://adoptium.net/temurin/releases/?version=17";
let fsTimer = null;
let fsWatched = false; // 這個網頁按的安裝，或看著它裝的：裝完留一句「裝好了」，不然使用者不知道有沒有成功

function fsJob(job) {
  const pct = job.percent;
  return [
    el("p", { role: "status", text: pct === null ? job.lines.at(-1) || "準備中…" : `下載 Forge… ${pct}%` }),
    el("div", { class: "progress" }, el("div", { style: `width:${pct === null ? 100 : pct}%` })),
    el("p", { class: "muted small", text: "約要幾分鐘：下載約 290 MB，接著解壓縮並試打幾局。可以先去用牌組頁，不要關掉 DeckAnvil。" }),
  ];
}

function fsContent(s) {
  if (s.installed) return fsWatched ? [el("p", { class: "fs-done", role: "status", text: `Forge ${s.version} 裝好了，可以開始對打。` })] : null;
  const head = [
    el("h3", { text: "先安裝 Forge 才能對打" }),
    el("p", { class: "muted small", text: "對打由開源引擎 Forge 執行。牌組和抽牌模擬不需要它，現在就能用。" }),
  ];
  if (s.job.status === "running") return [...head, ...fsJob(s.job)];
  const failed = s.job.status === "error" ? el("p", { class: "err fs-error", role: "alert", text: `安裝沒有完成：${s.job.error}` }) : null;
  if (!s.java.ok) {
    return [
      ...head,
      failed,
      el("p", { class: "warn", text: s.java.problem }),
      el(
        "p",
        {},
        "到 ",
        el("a", { href: FS_JDK_URL, target: "_blank", rel: "noopener", text: "Adoptium" }),
        " 下載並安裝 JDK，再按「重新檢查」。還是找不到的話，關掉 DeckAnvil 和終端機再重新開啟。",
      ),
      el("div", { class: "row-buttons" }, el("button", { type: "button", text: "重新檢查", onclick: loadForgeSetup })),
    ];
  }
  return [
    ...head,
    failed,
    el("p", { class: "small", text: `會從 Forge 在 GitHub 的官方發行版下載約 290 MB，放在 ${s.folder}。` }),
    el("div", { class: "row-buttons" }, el("button", { type: "button", class: "primary", text: failed ? "再試一次" : "安裝 Forge", onclick: installForge })),
  ];
}

function renderForgeSetup(s) {
  document.querySelectorAll("[data-forge-setup]").forEach((host) => {
    const content = fsContent(s);
    host.hidden = !content;
    host.replaceChildren(...(content || []).filter(Boolean));
  });
  clearTimeout(fsTimer);
  if (s.job.status === "running") {
    fsWatched = true;
    fsTimer = setTimeout(loadForgeSetup, 1000);
  }
}

async function loadForgeSetup() {
  try {
    renderForgeSetup(await api("/api/forge/setup"));
  } catch {
    if (fsWatched) fsTimer = setTimeout(loadForgeSetup, 3000); // 安裝中一時連不上：等一下再問
  }
}

async function installForge(ev) {
  ev.target.disabled = true;
  try {
    await api("/api/forge/install", { method: "POST", body: { channel: "release" } });
    fsWatched = true;
    await loadForgeSetup();
  } catch (e) {
    await loadForgeSetup();
    document.querySelectorAll("[data-forge-setup]").forEach((h) => h.append(el("p", { class: "err", role: "alert", text: e.message })));
  }
}
