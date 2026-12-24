"use strict";

// 還沒有 Forge 時的安裝引導（見 viewer/forgesetup.py）：第一次打開時蓋住整頁的步驟，和對打、店家賽頁最上面的框。
// 裝好了就不顯示。

const FS_JDK_URL = "https://adoptium.net/temurin/releases/?version=17";
let fsTimer = null;
let fsInstalled = null; // 上次看到時裝好了沒
let fsFolder = null; // 使用者改過的安裝位置；沒改過就用伺服器給的
let fsWatched = false; // 這個網頁按的安裝，或看著它裝的：裝完留一句「裝好了」，不然使用者不知道有沒有成功

// 關掉「裝好了」的框（對打、店家賽頁同時消失）
function fsDismiss() {
  fsWatched = false;
  document.querySelectorAll("[data-forge-setup]").forEach((h) => (h.hidden = true));
}

function fsJob(job) {
  const pct = job.percent;
  return [
    el("p", { role: "status", text: pct === null ? job.lines.at(-1) || "準備中…" : `下載 Forge… ${pct}%` }),
    el("div", { class: "progress" }, el("div", { style: `width:${pct === null ? 100 : pct}%` })),
    el("p", { class: "muted small", text: "約要幾分鐘：下載約 290 MB，接著解壓縮並試打幾局。可以先去用牌組頁，不要關掉 DeckAnvil。" }),
  ];
}

const fsWhere = (s) => el("p", { class: "small" }, "安裝位置：", el("code", { class: "fs-path", text: s.forge_dir }));

function fsContent(s) {
  if (s.installed && !fsWatched) return null;
  if (s.installed)
    return [
      el("button", { type: "button", class: "fs-close", "aria-label": "關閉", title: "關閉", text: "×", onclick: fsDismiss }),
      el("p", { class: "fs-done", role: "status", text: `Forge ${s.version} 裝好了，可以開始對打。` }),
      fsWhere(s),
      forgeSize(s),
    ];
  const head = [
    el("h3", { text: "先安裝 Forge 才能對打" }),
    el("p", { class: "muted small", text: "對打由開源引擎 Forge 執行。牌組和抽牌模擬不需要它，現在就能用。" }),
  ];
  if (s.job.status === "running") return [...head, ...fsJob(s.job), fsWhere(s)];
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
    el("p", { class: "small", text: "會從 Forge 在 GitHub 的官方發行版下載約 290 MB，裝好後約佔 170 MB。" }),
    el(
      "label",
      { class: "field" },
      "安裝位置（新的或空的資料夾）",
      el("input", { type: "text", class: "fs-folder", spellcheck: "false", value: fsFolder ?? s.forge_dir, oninput: (ev) => (fsFolder = ev.target.value) }),
    ),
    el("div", { class: "row-buttons" }, el("button", { type: "button", class: "primary", text: failed ? "再試一次" : "安裝 Forge", onclick: installForge })),
  ];
}

function renderForgeSetup(s) {
  if (s.installed && fsInstalled === false) loadPilotOptions(); // 剛裝好：對打頁的程度選單要看 Forge 有哪些人格
  fsInstalled = s.installed;
  document.querySelectorAll("[data-forge-setup]").forEach((host) => {
    const content = fsContent(s);
    host.hidden = !content;
    host.replaceChildren(...(content || []).filter(Boolean));
  });
  $("#forge-where").replaceChildren(
    ...(s.installed
      ? [`Forge ${s.version}，安裝在 `, el("code", { class: "fs-path", text: s.forge_dir })]
      : ["還沒有安裝 Forge。", el("button", { type: "button", class: "link", text: "開啟安裝步驟", onclick: () => $("#welcome").showModal() })]),
  );
  $("#welcome-enter").textContent = s.installed ? "進入主畫面" : s.job.status === "running" ? "先進主畫面，在背景繼續安裝" : "先不安裝，直接進主畫面";
  $("#welcome-enter").classList.toggle("primary", s.installed);
  clearTimeout(fsTimer);
  renderForgeUpdate(s);
  if (s.job.status === "running") {
    if (s.job.kind === "install") fsWatched = true;
    fsTimer = setTimeout(loadForgeSetup, 1000);
  }
}

async function loadForgeSetup() {
  try {
    renderForgeSetup(await api("/api/forge/setup"));
  } catch {
    if (fsWatched || updating) fsTimer = setTimeout(loadForgeSetup, 3000); // 安裝中一時連不上：等一下再問
  }
}

async function installForge(ev) {
  ev.target.disabled = true;
  const folder = ev.target.closest("[data-forge-setup]").querySelector(".fs-folder").value;
  try {
    await api("/api/forge/install", { method: "POST", body: { channel: "release", folder } });
    fsWatched = true;
    await loadForgeSetup();
  } catch (e) {
    await loadForgeSetup();
    document.querySelectorAll("[data-forge-setup]").forEach((h) => h.append(el("p", { class: "err", role: "alert", text: e.message })));
  }
}

// 第一次打開、還沒有 Forge：先顯示安裝步驟，再進主畫面。按過「直接進主畫面」就不再自動出現（對打頁、設定頁還是可以裝）
// 按下就記，不等 close 事件：那個事件晚一點才來，馬上重新整理會漏記。按 Esc 是 cancel
$("#welcome-enter").addEventListener("click", () => {
  store("deckanvil.welcomeSeen", "1");
  $("#welcome").close();
  if ($("#welcome .fs-done")) fsDismiss(); // 在這裡看過「裝好了」，對打頁不用再說一次
});
$("#welcome").addEventListener("cancel", () => store("deckanvil.welcomeSeen", "1"));
async function showWelcome() {
  if (store("deckanvil.welcomeSeen") === "1") return;
  if ((await api("/api/status")).forge_jar) return;
  $("#welcome").showModal(); // 先打開再檢查 Java：檢查要一點時間，不要讓主畫面先閃出來
  await loadForgeSetup();
}
showWelcome().catch(() => {});
