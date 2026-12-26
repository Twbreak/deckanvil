"use strict";

const $ = (sel) => document.querySelector(sel);
const LABELS = ["我方", "對手"];
const HUMAN_LABEL = "我自己"; // 我方駕駛是真人（server.pilot_label）
// 駕駛名稱是不是 Forge AI，不管哪個難度和風格（跟 runs.is_forge_pilot 一樣；LLM 的名稱一定以「（模型）」結尾）
const isForgePilot = (label) => /^Forge AI(・[^（）]+)?$/.test(label);
// 這個 Forge AI 會先試算（難度不是快速），同一個種子重跑不一定一樣
const forgePilotSearches = (label) => isForgePilot(label) && label !== "Forge AI" && !label.startsWith("Forge AI・快速");

function el(tag, attrs = {}, ...children) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") e.className = v;
    else if (k === "text") e.textContent = v;
    else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else e.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children.flat()) if (c !== null && c !== undefined && c !== false) e.append(c);
  return e;
}

async function api(path, opts = {}) {
  const res = await fetch(path, {
    headers: opts.body ? { "Content-Type": "application/json" } : {},
    ...opts,
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(typeof data.detail === "string" ? data.detail : `${res.status} ${res.statusText}`);
  return data;
}

// 這個瀏覽器的設定。存不進去時（擋住網站資料、空間滿了）先記在這一頁，照樣生效，並在設定頁說明
const unsaved = new Map();
function store(key, value) {
  if (value === undefined) {
    if (unsaved.has(key)) return unsaved.get(key);
    try {
      return localStorage.getItem(key);
    } catch {
      return null;
    }
  }
  try {
    localStorage.setItem(key, value);
    unsaved.delete(key);
  } catch {
    unsaved.set(key, String(value));
  }
  $("#store-warn").hidden = !unsaved.size;
}

async function copyText(text, button) {
  try {
    await navigator.clipboard.writeText(text);
  } catch {
    const ta = el("textarea", { style: "position:absolute;left:-9999px" });
    ta.value = text;
    document.body.append(ta);
    ta.select();
    document.execCommand("copy");
    ta.remove();
  }
  const label = button.textContent;
  button.textContent = "已複製";
  setTimeout(() => (button.textContent = label), 1500);
}

// ------------------------------------------------------------------ 分頁

// sub：設定頁的子分頁（display／language／pilot），沒給就用上次看的那個
function showTab(name, sub) {
  document.querySelectorAll(".tabs button").forEach((b) => b.setAttribute("aria-selected", b.dataset.tab === name));
  document.querySelectorAll(".tab").forEach((s) => s.classList.toggle("active", s.id === `tab-${name}`));
  if (["battle", "room", "decks"].includes(name)) loadDecks();
  if (name === "battle") (battleOptions = loadPilotOptions()).finally(resumeBattle);
  if (name === "room") resumeRoom();
  if (name === "settings") showSettings(sub || store("deckanvil.settingsTab") || "display");
  if (name === "replay") {
    leaveNestedRun();
    loadRuns();
  }
  if (name === "tournament") showTournament();
  if (["battle", "room", "tournament"].includes(name)) loadForgeSetup();
}
document.querySelectorAll(".tabs button").forEach((b) => b.addEventListener("click", () => showTab(b.dataset.tab)));

function showSettings(sub) {
  if (!document.getElementById(`sub-${sub}`)) sub = "display";
  store("deckanvil.settingsTab", sub);
  document.querySelectorAll("#tab-settings .subtabs button").forEach((b) => b.setAttribute("aria-selected", b.dataset.sub === sub));
  document.querySelectorAll(".settings-pane").forEach((p) => p.classList.toggle("active", p.id === `sub-${sub}`));
  if (sub === "pilot") (pilotLoaded && !pilotLoading ? loadCatalog().then(renderPilot) : loadPilotSettings());
  if (sub === "language") {
    loadGlossary();
    Translate.availability().then(() => renderTrStatus());
  }
  if (sub === "cache") loadCaches();
  if (sub === "updates") loadUpdates();
  if (sub === "display") pollPrefetch();
  if (sub === "battle") {
    loadForgeSetup();
    renderBulkSettings();
    renderLlmSlots();
  }
}
document.querySelectorAll("#tab-settings .subtabs button").forEach((b) => b.addEventListener("click", () => showSettings(b.dataset.sub)));

// ------------------------------------------------------------------ 設定

const opts = {
  hands: $("#opt-hands"),
  images: $("#opt-images"),
  tableArt: $("#opt-table-art"),
  skipPhase: $("#opt-skip-phase"),
};
for (const [key, box] of Object.entries(opts)) {
  const saved = store(`deckanvil.${key}`);
  if (saved !== null) box.checked = saved === "1";
  box.addEventListener("change", () => {
    store(`deckanvil.${key}`, box.checked ? "1" : "0");
    if (key === "skipPhase") renderLog();
    syncImageOpts();
    renderBoard();
    if (selected) showDetail(selected);
    if (key === "images") {
      renderGallery(); // 結果封面、牌組頁跟著換成卡圖／文字
      if (runId) renderRunHead();
      renderDeckList();
      renderDeckView();
    }
  });
}

// ------------------------------------------------------------------ 卡片語言與機翻

const cardLang = () => (store("deckanvil.cardLang") === "zht" ? "zht" : "en");
Translate.state.official = cardLang() === "zht";
Translate.state.mt = store("deckanvil.autoTranslate") === "1"; // 機翻按鈕一開始的狀態

document.querySelectorAll('input[name="card-lang"]').forEach((r) => {
  r.checked = r.value === cardLang();
  r.addEventListener("change", () => {
    if (!r.checked) return;
    store("deckanvil.cardLang", r.value);
    Translate.state.official = r.value === "zht";
    reloadCardInfo();
  });
});

const autoTranslate = $("#opt-auto-translate");
autoTranslate.checked = Translate.state.mt;
autoTranslate.addEventListener("change", () => store("deckanvil.autoTranslate", autoTranslate.checked ? "1" : "0"));

// 換了卡片語言：重新讀所有已經讀過的牌（帶 lang），再重畫用到卡名和卡圖的地方
async function reloadCardInfo() {
  const names = Object.keys(cardInfo).filter((n) => !isToken(n)); // 衍生物只有英文資料，不用重讀
  for (const n of names) delete cardInfo[n];
  await loadCardInfo(names).catch(() => {});
  refreshCards();
  if (typeof renderDeckList === "function") renderDeckList();
  if (typeof renderDeckView === "function") renderDeckView();
}

// 翻譯好了或語言換了：重畫牌桌、詳細資料、結果列表
function refreshCards() {
  renderBoard();
  if (typeof Play !== "undefined") Play.refresh(); // play.js 比這個檔案晚載入
  refreshDetail();
  renderGallery();
  if (runId) renderRunHead();
}
let refreshTimer = null;
Translate.onUpdate = () => {
  clearTimeout(refreshTimer);
  refreshTimer = setTimeout(() => {
    refreshCards();
    renderTrStatus();
  }, 150);
};

// 牌桌、清單上顯示的牌名：中文（官方或機翻）或英文
function shownName(name, info = cardInfo[name]) {
  return (info && Translate.name(info, name)) || name;
}

function toggleTranslate() {
  Translate.state.mt = !Translate.state.mt;
  const a = Translate.state.availability;
  // 還沒下載翻譯模型：Chrome 規定要在點擊時開始下載，所以由這個按鈕直接觸發
  if (Translate.state.mt && (a === "downloadable" || a === "downloading")) startTranslatorDownload();
  refreshCards();
}

function startTranslatorDownload() {
  Translate.download(() => {
    renderTrStatus();
    refreshDetail();
  })
    .then(() => refreshCards())
    .catch((e) => {
      Translate.state.availability = "unavailable";
      renderTrStatus(`下載翻譯模型失敗：${e.message}`);
    })
    .finally(renderTrStatus);
}

const TR_STATUS = {
  unknown: "檢查瀏覽器翻譯…",
  unsupported: "這個瀏覽器沒有內建翻譯（需要 Chrome 138 以上的桌面版）。繁中模式仍會顯示有官方繁中版的牌。",
  unavailable: "這個瀏覽器不能用內建的英翻繁中（或沒有回應，例如 Claude 的內建瀏覽器）。要機翻請用 Chrome 138 以上的桌面版打開這個網址；繁中模式仍會顯示有官方繁中版的牌。",
  downloadable: "要先下載翻譯模型（只要下載一次，之後離線也能用）。也可以直接在回放頁按「機翻」開始下載。",
  downloading: "翻譯模型下載中…",
  available: "✓ 瀏覽器翻譯可以用。",
};

function renderTrStatus(error) {
  const a = Translate.state.availability;
  let text = error || TR_STATUS[a] || a;
  if (!error && a === "downloading" && Translate.state.progress) text = `翻譯模型下載中… ${Math.round(Translate.state.progress * 100)}%`;
  if (!error && a === "available") text += ` 這個瀏覽器存了 ${Translate.cacheSize()} 筆翻譯。`;
  $("#tr-status").textContent = text;
  $("#tr-download").hidden = a !== "downloadable";
}
$("#tr-download").addEventListener("click", startTranslatorDownload);

// 詞彙表：機翻前後用來固定譯法，存在伺服器（data/glossary-zht.txt），沒改過就用內建預設
const glText = $("#gl-text");
let glSaved = "";

async function loadGlossary() {
  const before = glSaved;
  try {
    const g = await api("/api/glossary");
    if (glSaved !== before) return; // 等回應時已經儲存、還原或載入過：這份可能是舊的
    $("#gl-path").textContent = g.path;
    if (glText.value === glSaved) glText.value = g.text; // 編輯中還沒存的內容不蓋掉
    glSaved = g.text;
    Translate.setGlossary(g.text);
    if (glText.value !== glSaved) $("#gl-msg").textContent = "尚未儲存"; // 提示也不蓋掉
    else $("#gl-msg").textContent = !g.default
      ? "讀不到內建的預設詞彙表：viewer 可能是更新前就開著的舊程式，請關掉再重新啟動。"
      : g.custom ? "目前用的是你改過的詞彙表" : "目前用的是內建的預設詞彙表";
  } catch (e) {
    $("#gl-msg").textContent = "讀不到詞彙表：" + e.message;
  }
}
glText.addEventListener("input", () => {
  $("#gl-msg").textContent = glText.value === glSaved ? "" : "尚未儲存";
});
$("#gl-save").addEventListener("click", async () => {
  try {
    const g = await api("/api/glossary", { method: "PUT", body: { text: glText.value } });
    glSaved = glText.value = g.text;
    Translate.setGlossary(g.text);
    $("#gl-msg").textContent = g.custom ? `已儲存到 ${g.path}` : "跟預設一樣，改用內建的預設詞彙表";
  } catch (e) {
    $("#gl-msg").textContent = "儲存失敗：" + e.message;
  }
});
$("#gl-reset").addEventListener("click", async () => {
  if (!confirm("改回內建的預設詞彙表？你改過的詞彙表會被刪掉。")) return;
  try {
    const g = await api("/api/glossary", { method: "DELETE" });
    glSaved = glText.value = g.text;
    Translate.setGlossary(g.text);
    $("#gl-msg").textContent = "已改回預設詞彙表";
  } catch (e) {
    $("#gl-msg").textContent = "還原失敗：" + e.message;
  }
});

// ------------------------------------------------------------------ 快取（設定頁）

const fmtBytes = (n) =>
  n < 1024 ? `${n} B` : n < 1024 * 1024 ? `${Math.round(n / 1024)} KB` : `${(n / 1024 / 1024).toFixed(1)} MB`;

// 伺服器上的快取（/api/cache 的 items[id]）：說明、細項和能做的清除
const CACHE_UI = [
  {
    id: "images",
    name: "卡圖",
    desc: "從 Scryfall 下載的卡圖：完整卡圖用在滑鼠停留預覽和詳細資料，插畫用在牌桌格子；卡片語言選繁體中文時另外存官方繁中版。",
    detail: (s) => [
      `完整卡圖 ${s.normal} 張、牌桌插畫 ${s.art_crop} 張` + (s.printed ? `（其中官方繁中 ${s.printed} 張）` : ""),
      s.missing ? `Scryfall 沒有卡圖的 ${s.missing} 張（記下來避免重複查詢）` : "",
    ],
    actions: (s) => [
      { scope: "missing", label: "重試找不到的卡圖", disabled: !s.missing, title: "清掉「Scryfall 沒有這張卡圖」的紀錄，下次顯示時重新下載" },
      { scope: "all", label: "全部清除", disabled: !s.bytes, confirm: `刪除全部 ${s.files} 張卡圖（${fmtBytes(s.bytes)}）？之後看到哪張牌才會重新下載。` },
    ],
  },
  {
    id: "printed-zht",
    name: "官方繁中卡牌資料",
    desc: "查過的牌有沒有官方繁中印刷，以及繁中卡名、類別行和規則敘述。卡片語言選繁體中文時才會用到。",
    detail: (s) => [s.entries ? `查過 ${s.entries} 張：有繁中版 ${s.found} 張、沒有 ${s.none} 張` : "還沒查過任何牌"],
    actions: (s) => [
      { scope: "missing", label: "重查沒有繁中版的牌", disabled: !s.none, title: "Scryfall 的繁中印刷停在 2022 年 6 月，通常不需要重查" },
      { scope: "all", label: "全部清除", disabled: !s.entries, confirm: `清除 ${s.entries} 張牌的繁中資料？之後用到時會重新向 Scryfall 查詢。` },
    ],
  },
  {
    id: "scryfall",
    name: "Scryfall 卡牌資料",
    desc: "英文卡牌資料（費用、類別、規則敘述）。抽牌模擬、牌組檢查、回放和分析都靠它對卡名，遇到新牌會自動下載。",
    detail: (s) => [`${s.entries} 張牌`],
    note: "不提供清除：清掉後舊回放會暫時看不到卡牌資料，要等重新檢查牌組才會補回來。",
    actions: () => [],
  },
  {
    id: "forge-index",
    name: "Forge 卡牌索引",
    desc: "從 Forge 的卡片腳本整理出 AI 不會用的牌，牌組檢查會提醒。每個 Forge 版本各存一份，第一次建立要幾秒。",
    detail: (s) => [
      s.current ? `目前版本：${s.current}` : "目前的 Forge 版本還沒建立（或找不到 Forge）",
      s.old ? `舊版本 ${s.old} 份（${fmtBytes(s.old_bytes)}）` : "沒有舊版本",
    ],
    actions: (s) => [{ scope: "old", label: "清除舊版本", disabled: !s.old }],
  },
  {
    id: "recorder",
    name: "對打錄製器",
    desc: "對打頁錄回放用的 Java 錄製器編譯檔。原始碼或 Forge 版本變了就會重新編譯一份，舊的會留著。",
    detail: (s) => [
      s.current ? `目前版本：${s.current}` : "目前版本還沒編譯（下次對打時編譯）",
      s.old ? `舊版本 ${s.old} 份（${fmtBytes(s.old_bytes)}）` : "沒有舊版本",
    ],
    actions: (s) => [
      { scope: "old", label: "清除舊版本", disabled: !s.old || s.busy, title: s.busy ? "對打進行中，等打完再清" : "" },
    ],
  },
];

function cacheCard({ name, desc, path, size, detail, note, buttons }) {
  return el(
    "section",
    { class: "cache-item" },
    el("div", { class: "cache-head" }, el("h3", { text: name }), el("span", { class: "cache-size", text: size })),
    el("p", { class: "muted small", text: desc }),
    el("div", { class: "cache-meta small" }, el("code", { text: path }), detail.filter(Boolean).map((t) => el("span", { text: t }))),
    note ? el("p", { class: "muted small", text: note }) : null,
    buttons.length ? el("div", { class: "row-buttons" }, buttons) : null,
  );
}

async function clearCacheItem(id, a) {
  if (a.confirm && !confirm(a.confirm)) return;
  try {
    const r = await api(`/api/cache/${encodeURIComponent(id)}?scope=${a.scope}`, { method: "DELETE" });
    renderCaches(r);
    $("#cache-msg").textContent = `${a.label}：清掉 ${r.removed} 項`;
  } catch (e) {
    $("#cache-msg").textContent = `${a.label}失敗：${e.message}`;
  }
}

// 這個瀏覽器存的機翻結果（localStorage），不在伺服器上
function translationCacheCard() {
  const n = Translate.cacheSize();
  const clear = el("button", {
    text: "清除",
    disabled: !n,
    title: "刪掉這個瀏覽器存的機翻結果，下次顯示時重新翻譯",
    onclick: () => {
      Translate.clearCache();
      $("#cache-list").lastChild.replaceWith(translationCacheCard());
      $("#cache-msg").textContent = `已清除 ${n} 筆機翻結果`;
      refreshCards();
    },
  });
  return cacheCard({
    name: "機翻結果（這個瀏覽器）",
    desc: "機翻過的卡名和規則敘述存在這個瀏覽器裡，每個瀏覽器各自一份。改了詞彙表的「=」規則，受影響的句子會自動重翻，不用清。",
    path: "localStorage",
    size: fmtBytes(n ? Translate.cacheBytes() : 0),
    detail: [`${n} 筆`],
    buttons: [clear],
  });
}

function renderCaches(r) {
  $("#cache-root").textContent = r.root;
  $("#cache-total").textContent = `伺服器快取共 ${fmtBytes(r.total)}`;
  const cards = CACHE_UI.filter((u) => r.items[u.id]).map((u) => {
    const s = r.items[u.id];
    const buttons = u.actions(s).map((a) =>
      el("button", { text: a.label, title: a.title || null, disabled: a.disabled, onclick: () => clearCacheItem(u.id, a) }),
    );
    return cacheCard({ name: u.name, desc: u.desc, path: s.path, size: fmtBytes(s.bytes), detail: u.detail(s), note: u.note, buttons });
  });
  $("#cache-list").replaceChildren(...cards, translationCacheCard());
}

async function loadCaches() {
  $("#cache-msg").textContent = "";
  try {
    renderCaches(await api("/api/cache"));
  } catch (e) {
    $("#cache-msg").textContent = "讀不到快取資訊：" + e.message;
  }
}
$("#cache-refresh").addEventListener("click", loadCaches);

// ------------------------------------------------------------------ 下載牌組卡圖（設定 → 顯示）

let prefetchTimer = null;

function prefetchText(j) {
  if (j.status === "running") {
    if (j.stage === "cards") return "準備卡牌資料…";
    if (j.stage === "printed") return "查官方繁中印刷…";
    return `下載卡圖 ${j.done}／${j.total} 張…`;
  }
  if (j.status === "idle") return "";
  const parts = [
    j.status === "error" ? `下載失敗：${j.error}` :
    j.status === "cancelled" ? `已停止，處理了 ${j.done}／${j.total} 張` : `完成：${j.total} 張卡圖`,
  ];
  if (j.done) parts.push(`新下載 ${j.downloaded} 張、原本就有 ${j.existing} 張`);
  if (j.missing) parts.push(`Scryfall 沒有卡圖的 ${j.missing} 張`);
  if (j.failed) parts.push(`${j.failed} 張暫時下載不到，再按一次會重試`);
  if (j.unknown.length) {
    const more = j.unknown.length > 5 ? ` 等 ${j.unknown.length} 張` : "";
    parts.push(`Scryfall 找不到的牌：${j.unknown.slice(0, 5).join("、")}${more}`);
  }
  return parts.join("；");
}

function renderPrefetch(job) {
  const running = job.status === "running";
  $("#prefetch-start").disabled = running;
  $("#prefetch-cancel").hidden = !running;
  $("#prefetch-cancel").disabled = false;
  const bar = $("#prefetch-bar");
  bar.hidden = !running || job.stage !== "images" || !job.total;
  bar.value = job.total ? job.done / job.total : 0;
  $("#prefetch-msg").textContent = prefetchText(job);
}

async function pollPrefetch() {
  clearTimeout(prefetchTimer);
  try {
    const job = await api("/api/card-images/prefetch");
    renderPrefetch(job);
    if (job.status === "running") prefetchTimer = setTimeout(pollPrefetch, 800);
  } catch (e) {
    $("#prefetch-msg").textContent = "讀不到下載進度：" + e.message;
  }
}

$("#prefetch-start").addEventListener("click", async () => {
  $("#prefetch-start").disabled = true;
  try {
    renderPrefetch(await api(`/api/card-images/prefetch?lang=${cardLang()}`, { method: "POST" }));
    clearTimeout(prefetchTimer);
    prefetchTimer = setTimeout(pollPrefetch, 400);
  } catch (e) {
    $("#prefetch-start").disabled = false;
    $("#prefetch-msg").textContent = "沒辦法開始下載：" + e.message;
  }
});

$("#prefetch-cancel").addEventListener("click", async () => {
  $("#prefetch-cancel").disabled = true;
  $("#prefetch-msg").textContent = "停止中…";
  try {
    await api("/api/card-images/prefetch/cancel", { method: "POST" });
  } finally {
    pollPrefetch();
  }
});
loadGlossary();
Translate.availability().then(() => {
  renderTrStatus();
  refreshDetail(); // 機翻按鈕依結果啟用或停用
});

// ------------------------------------------------------------------ 卡牌資料

const cardInfo = {};

// 衍生物：Forge 給的名字是「Hero Token」。同名的常有好幾種，伺服器用這一局出現過的牌來挑，所以換一局要重新問
const isToken = (n) => / Token$/.test(n);
async function loadTokens(tokens, names) {
  if (!tokens.length) return;
  const cards = [...new Set(names)].filter((n) => n && !isToken(n)).slice(0, 2000);
  Object.assign(cardInfo, await api("/api/tokens", { method: "POST", body: { tokens: tokens.slice(0, 200), cards } }));
}
function forgetTokens() {
  for (const n of Object.keys(cardInfo)) if (isToken(n)) delete cardInfo[n];
}

async function loadCardInfo(names) {
  const missing = [...new Set(names)].filter((n) => n && !(n in cardInfo));
  const need = missing.filter((n) => !isToken(n));
  await loadTokens(missing.filter(isToken), names);
  if (!need.length) return;
  const lang = cardLang();
  // 伺服器一次最多回 500 張：換卡片語言時會一次重讀所有看過的牌，要分批送
  for (let i = 0; i < need.length; i += 500) {
    const data = await api(`/api/cards${lang === "en" ? "" : `?lang=${lang}`}`, { method: "POST", body: need.slice(i, i + 500) });
    if (lang !== cardLang()) return; // 讀的途中換了語言就丟掉，換語言時會重新讀
    Object.assign(cardInfo, data);
  }
}

function colorClass(info, card) {
  if (!info) return card.token ? "c-token" : "c-none";
  if (info.token_id) return colorsClass(info.colors);
  const t = info.type_line || "";
  if (/\bLand\b/.test(t) && !/Creature/.test(t)) return info.land_colors ? colorsClass(info.land_colors) : "c-land";
  const colors = new Set((info.mana_cost || "").match(/[WUBRG]/g) || []);
  if (colors.size > 1) return "c-multi";
  if (colors.size === 1) return "c-" + [...colors][0].toLowerCase();
  return "c-colorless";
}

function manaCost(cost) {
  const span = el("span", { class: "cost" });
  for (const m of (cost || "").matchAll(/\{([^}]+)\}/g)) {
    const sym = m[1];
    const cls = /^[WUBRGC]$/.test(sym) ? `pip pip-${sym.toLowerCase()}` : sym.includes("/") ? "pip pip-hybrid" : "pip";
    span.append(el("span", { class: cls, text: sym }));
  }
  return span;
}

function shortType(t) {
  return (t || "").replace(/^Legendary /, "傳奇 ").split(" // ")[0];
}

// ------------------------------------------------------------------ 回放狀態

let runs = [];
let runId = null; // 回放畫面目前看的結果
let pairingIdx = 0; // 這個結果裡的第幾組對戰（forge-sim 一批可以有好幾組）
let replay = null;
let step = 0;
let visible = []; // 目前篩選下看得到的步驟索引
let playing = null;
let selected = null; // {card, seat, zone}
let shownDetail = null; // 詳細資料目前顯示的：{ card: showDetail 的參數 } 或 { pile: showPile 的參數 }
let current = null; // {run, game, number}

const replayTab = $("#tab-replay");
const browsing = () => replayTab.classList.contains("browsing");

let runsAsked = 0; // 讀過幾次結果清單
let runsShown = 0; // 畫面上的是第幾次讀的

// 讀結果清單。selectId：直接進入那個結果（對打頁跳過來時用）；view：進去看回放還是分析，局由呼叫的人開
async function loadRuns(selectId, view) {
  const asked = ++runsAsked;
  const seq = selectId ? ++viewSeq : 0;
  let data;
  try {
    data = await api("/api/runs");
  } catch (e) {
    $("#rg-list").replaceChildren(el("p", { class: "empty", text: "讀不到結果：" + e.message }));
    return;
  }
  // 之後才送出的那次已經先回來了：這份是舊的（剛刪掉的結果可能還在裡面），用畫面上那份
  if (asked > runsShown) {
    runsShown = asked;
    // 依建立時間排序（資料夾名稱 replay-／forge- 開頭不同，照名稱排會把兩種分開）
    const old = new Map(runs.map((r) => [r.id, r]));
    runs = data.sort((a, b) => (b.created || "").localeCompare(a.created || ""));
    if (old.get(runId)?.nested) runs.push(old.get(runId)); // 正在看店家賽的比賽：不在清單裡，留著
    for (const r of runs) {
      // 清單只有摘要；已經讀過每一局、局數也沒變（不是錄製中）的結果直接沿用，不用重讀
      const prev = old.get(r.id);
      if (prev?.games && prev.games.length === r.game_count) r.games = prev.games;
    }
  }
  await loadCardInfo(runs.flatMap((r) => r.pairings.flatMap((p) => p.decks.map((d) => d.cover)))).catch(() => {});
  // 等清單的時候使用者已經自己進了別的結果：留在那裡
  if (selectId && seq === viewSeq && runs.some((r) => r.id === selectId)) return enterRun(selectId, null, false, view);
  if (runId && !runs.some((r) => r.id === runId)) {
    runId = null; // 結果資料夾被刪掉了
    replayTab.classList.add("browsing");
  }
  renderGallery();
  if (!browsing()) renderRun();
}

// ---------- 結果列表

const rgFilter = { q: "", kind: "" };

// 排序：照時間排時分「今天／昨天」；其他排法會打散日期，就排成一整片。
// 清單本來就是新的在前，sort 是穩定排序，同分的維持新的在前
const RG_SORTS = [
  { id: "new", label: "最新的在前", days: true },
  { id: "old", label: "最舊的在前", days: true, cmp: (a, b) => (a.run.created || "").localeCompare(b.run.created || "") },
  { id: "win-desc", label: "勝率高到低", cmp: (a, b) => byWinRate(a, b, -1) },
  { id: "win-asc", label: "勝率低到高", cmp: (a, b) => byWinRate(a, b, 1) },
  { id: "games", label: "局數多到少", cmp: (a, b) => b.p.games - a.p.games },
  { id: "name", label: "牌組名稱", cmp: (a, b) => byName(a.p.players[0], b.p.players[0]) || byName(a.p.players[1], b.p.players[1]) },
];
let rgSort = RG_SORTS.find((s) => s.id === store("deckanvil.rgSort")) || RG_SORTS[0];

// 我方勝率：平手不算；沒有分出勝負的（例如中途停止）不管哪個方向都排最後
function winRate(p) {
  const n = p.wins + p.losses;
  return n ? p.wins / n : null;
}
function byWinRate(a, b, dir) {
  const x = winRate(a.p);
  const y = winRate(b.p);
  if (x === null || y === null) return (x === null) - (y === null);
  return (x - y) * dir;
}
const byName = (a, b) => (a || "").localeCompare(b || "", "zh-Hant", { numeric: true, sensitivity: "base" });

function renderSortMenu() {
  $("#rg-sort-menu").replaceChildren(
    ...RG_SORTS.map((s) =>
      el(
        "button",
        {
          type: "button",
          role: "menuitemradio",
          "aria-checked": String(s === rgSort),
          onclick: () => {
            rgSort = s;
            store("deckanvil.rgSort", s.id);
            closeMenus();
            renderSortMenu();
            renderGallery();
          },
        },
        el("span", { class: "rg-check", "aria-hidden": "true", text: s === rgSort ? "✓" : "" }),
        s.label,
      ),
    ),
  );
  // 不是預設排法時，按鈕旁邊寫出目前的排法，才不會以為清單是照時間排
  $("#rg-sort-label").textContent = rgSort === RG_SORTS[0] ? "" : rgSort.label;
  $("#rg-sort").title = `排序：${rgSort.label}`;
  $("#rg-sort").setAttribute("aria-label", `排序：${rgSort.label}`);
}

// 工具列的下拉選單（排序、⋯）：點按鈕開關，點外面、按 Esc 或選了項目就關
function closeMenus() {
  document.querySelectorAll(".rg-menu").forEach((m) => (m.hidden = true));
  document.querySelectorAll(".rg-icon[aria-expanded]").forEach((b) => b.setAttribute("aria-expanded", "false"));
}
function setupMenu(btn, menu) {
  btn.addEventListener("click", (e) => {
    e.stopPropagation();
    const open = menu.hidden;
    closeMenus();
    if (!open) return;
    menu.hidden = false;
    btn.setAttribute("aria-expanded", "true");
    (menu.querySelector('[aria-checked="true"]') || menu.querySelector("button"))?.focus();
  });
  menu.addEventListener("keydown", (e) => {
    const items = [...menu.querySelectorAll("button")];
    const i = items.indexOf(document.activeElement);
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      items[(i + (e.key === "ArrowDown" ? 1 : -1) + items.length) % items.length].focus();
    } else if (e.key === "Escape") {
      e.stopPropagation();
      closeMenus();
      btn.focus();
    } else if (e.key === "Tab") closeMenus();
  });
}
setupMenu($("#rg-sort"), $("#rg-sort-menu"));
setupMenu($("#rg-more"), $("#rg-more-menu"));
document.addEventListener("click", (e) => {
  if (!e.target.closest(".rg-pop")) closeMenus();
});
renderSortMenu();

// 選取模式：⋯ 選單選了匯出或刪除之後，點卡片改成勾選（不會打開回放）。
// 匯出和刪除都是整個結果資料夾，所以單位是「批」：forge-sim 一批有好幾組對戰時，勾一張會連同這批的其他卡一起勾
const rgSel = { mode: null, ids: new Set(), anchor: null };
const RG_MODES = {
  export: { hint: "點卡片選擇要匯出的結果", go: (n) => `匯出 ${n} 批`, cls: "primary", run: exportSelected },
  delete: { hint: "點卡片選擇要刪除的結果", go: (n) => `刪除 ${n} 批`, cls: "danger solid", run: confirmDelete },
};

document.querySelectorAll("#rg-more-menu [data-mode]").forEach((b) =>
  b.addEventListener("click", () => {
    closeMenus();
    startSelect(b.dataset.mode);
  }),
);

function startSelect(mode) {
  rgSel.mode = mode;
  rgSel.ids.clear();
  rgSel.anchor = null;
  const g = $("#run-gallery");
  g.classList.add("selecting");
  g.classList.toggle("selecting-delete", mode === "delete");
  $("#rg-select").hidden = false;
  renderGallery();
}

function endSelect() {
  rgSel.mode = null;
  rgSel.ids.clear();
  $("#run-gallery").classList.remove("selecting", "selecting-delete");
  $("#rg-select").hidden = true;
  renderGallery();
}

// 目前畫面上的結果（照顯示順序，同一批只算一次）
// 批次指令的每一組（.rc-batch）不能勾：匯出、刪除只能整批（刪 results/ 裡的批次資料夾）
const visibleRunIds = () => [...new Set([...document.querySelectorAll("#rg-list .rc:not(.rc-batch)")].map((c) => c.dataset.run))];

// range：按住 Shift 點，從上一次點的那張到這張整段一起勾（或一起取消）
function toggleRun(id, range = false) {
  const on = !rgSel.ids.has(id);
  let ids = [id];
  if (range && rgSel.anchor) {
    const order = visibleRunIds();
    const a = order.indexOf(rgSel.anchor);
    const b = order.indexOf(id);
    if (a >= 0 && b >= 0) ids = order.slice(Math.min(a, b), Math.max(a, b) + 1);
  }
  for (const x of ids) on ? rgSel.ids.add(x) : rgSel.ids.delete(x);
  rgSel.anchor = id;
  syncSelection();
}

function syncSelection() {
  const m = RG_MODES[rgSel.mode];
  if (!m) return;
  for (const id of rgSel.ids) if (!runs.some((r) => r.id === id)) rgSel.ids.delete(id); // 已經不在了（被刪掉）
  for (const c of document.querySelectorAll("#rg-list .rc")) {
    const on = rgSel.ids.has(c.dataset.run);
    c.classList.toggle("picked", on);
    c.setAttribute("aria-pressed", String(on));
  }
  const n = rgSel.ids.size;
  const visible = visibleRunIds();
  const pairs = runs.filter((r) => rgSel.ids.has(r.id)).reduce((k, r) => k + r.pairings.length, 0);
  const hidden = n - visible.filter((id) => rgSel.ids.has(id)).length;
  const notes = [pairs > n ? `${pairs} 組對戰` : "", hidden ? `${hidden} 批不在目前顯示的結果裡` : ""].filter(Boolean);
  $("#rg-sel-text").textContent = n ? `已選 ${n} 批${notes.length ? `（${notes.join("，")}）` : ""}` : m.hint;
  const all = visible.length > 0 && visible.every((id) => rgSel.ids.has(id));
  const selAll = $("#rg-sel-all");
  selAll.hidden = !visible.length;
  selAll.textContent = all ? "取消全選" : "全選目前顯示的";
  const go = $("#rg-sel-go");
  go.className = m.cls;
  go.textContent = m.go(n);
  go.disabled = !n;
}

$("#rg-sel-all").addEventListener("click", () => {
  const visible = visibleRunIds();
  const all = visible.every((id) => rgSel.ids.has(id));
  for (const id of visible) all ? rgSel.ids.delete(id) : rgSel.ids.add(id);
  syncSelection();
});
$("#rg-sel-cancel").addEventListener("click", endSelect);
$("#rg-sel-go").addEventListener("click", () => RG_MODES[rgSel.mode]?.run());
document.addEventListener("keydown", (e) => {
  if (e.key !== "Escape" || !rgSel.mode || !browsing() || document.querySelector("dialog[open]")) return;
  if (!$("#rg-sort-menu").hidden || !$("#rg-more-menu").hidden) return closeMenus();
  endSelect();
});

let rgNoticeTimer = null;
// ms：幾毫秒後自動收起；0 表示一直顯示（例如「匯入中…」）
function rgNotice(text, warn = false, ms = warn ? 15000 : 6000) {
  const n = $("#rg-notice");
  n.textContent = text;
  n.classList.toggle("warn", warn);
  n.hidden = false;
  clearTimeout(rgNoticeTimer);
  if (ms) rgNoticeTimer = setTimeout(() => (n.hidden = true), ms);
}

async function exportSelected() {
  const ids = [...rgSel.ids];
  const go = $("#rg-sel-go");
  go.disabled = true;
  go.textContent = "打包中…";
  try {
    const res = await fetch("/api/runs/export", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ ids }) });
    if (!res.ok) {
      const d = await res.json().catch(() => ({}));
      throw new Error(typeof d.detail === "string" ? d.detail : `${res.status} ${res.statusText}`);
    }
    const blob = await res.blob();
    const quoted = (res.headers.get("Content-Disposition") || "").match(/filename\*=UTF-8''([^;]+)/)?.[1];
    const name = quoted ? decodeURIComponent(quoted) : "deckanvil-results.zip";
    const url = URL.createObjectURL(blob);
    const a = el("a", { href: url, download: name });
    document.body.append(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 30000);
    const missing = Number(res.headers.get("X-Missing-Runs") || 0); // 選的結果有幾批已經不在（例如別的分頁刪掉了）
    endSelect();
    rgNotice(`已匯出 ${ids.length - missing} 批：${name}` + (missing ? `（有 ${missing} 批已經不在了，沒有打包）` : ""), missing > 0);
    if (missing) loadRuns();
  } catch (e) {
    rgNotice("匯出失敗：" + e.message, true);
    syncSelection();
    loadRuns(); // 清單可能已經過時（例如別的分頁刪掉了）
  }
}

// 匯入：別人在回放頁匯出的 zip，解開放進 results/。可以一次選好幾個，也可以直接拖到結果列表上
$("#rg-import").addEventListener("click", () => {
  closeMenus();
  $("#rg-import-file").click();
});
$("#rg-import-file").addEventListener("change", (e) => {
  const files = [...e.target.files];
  e.target.value = ""; // 同一個檔案再選一次也要觸發 change
  importZips(files);
});

const gallery = $("#run-gallery");
const draggingFiles = (e) => [...(e.dataTransfer?.types || [])].includes("Files");
gallery.addEventListener("dragover", (e) => {
  if (!draggingFiles(e)) return;
  e.preventDefault(); // 不然瀏覽器會直接打開（下載）拖進來的檔案
  e.dataTransfer.dropEffect = "copy";
  gallery.classList.add("dropping");
});
gallery.addEventListener("dragleave", (e) => {
  if (!gallery.contains(e.relatedTarget)) gallery.classList.remove("dropping");
});
gallery.addEventListener("drop", (e) => {
  if (!draggingFiles(e)) return;
  e.preventDefault();
  gallery.classList.remove("dropping");
  const zips = [...e.dataTransfer.files].filter((f) => /\.zip$/i.test(f.name));
  if (!zips.length) return rgNotice("只能匯入 zip 檔（別台電腦在回放頁用「匯出」打包的）", true);
  importZips(zips);
});

let importing = false;
async function importZips(files) {
  if (importing || !files.length) return;
  importing = true;
  const imported = [];
  const problems = [];
  try {
    for (const [i, f] of files.entries()) {
      rgNotice(`匯入中…${files.length > 1 ? `（${i + 1}／${files.length}）` : ""}${f.name}`, false, 0);
      try {
        const res = await fetch(`/api/runs/import?name=${encodeURIComponent(f.name)}`, {
          method: "POST",
          headers: { "Content-Type": "application/zip" },
          body: f,
        });
        const d = await res.json().catch(() => ({}));
        if (!res.ok) throw new Error(typeof d.detail === "string" ? d.detail : `${res.status} ${res.statusText}`);
        imported.push(...d.imported);
        problems.push(...d.skipped.map((s) => `${s.id}：${s.reason}`));
      } catch (e) {
        problems.push(`${f.name}：${e.message}`);
      }
    }
  } finally {
    importing = false;
  }
  if (imported.length) await loadRuns();
  // 匯入的結果保留原本的時間，可能排在很下面：捲過去並閃一下
  const visible = new Set(visibleRunIds());
  const cards = imported.flatMap((id) => [...document.querySelectorAll(`#rg-list .rc[data-run="${CSS.escape(id)}"]`)]);
  cards.forEach((c) => c.classList.add("fresh"));
  cards[0]?.scrollIntoView({ block: "nearest", behavior: "smooth" });
  const hidden = imported.filter((id) => !visible.has(id)).length;
  let text = imported.length ? `已匯入 ${imported.length} 批` + (hidden ? `（${hidden} 批不在目前顯示的結果裡）` : "") : "沒有匯入任何結果";
  if (problems.length) text += `。${problems.length} 個沒有匯入：${problems.join("；")}`;
  rgNotice(text, problems.length > 0);
}

function confirmDelete() {
  const chosen = runs.filter((r) => rgSel.ids.has(r.id));
  $("#rgc-title").textContent = `刪除 ${chosen.length} 批結果？`;
  $("#rgc-list").replaceChildren(
    ...chosen.map((r) =>
      el(
        "li",
        {},
        el("span", { class: "rgc-name", text: r.pairings.map(pairingTitle).join("、") || r.id }),
        el("span", { class: "muted small", text: [`${dayLabel(r.created)} ${timeLabel(r.created)}`.trim(), `${r.game_count} 局`, r.id].join("・") }),
      ),
    ),
  );
  $("#rg-confirm").showModal();
  $("#rgc-cancel").focus(); // 預設停在「取消」，不小心按 Enter 不會刪掉
}

$("#rgc-cancel").addEventListener("click", () => $("#rg-confirm").close());
$("#rgc-ok").addEventListener("click", async () => {
  const ok = $("#rgc-ok");
  ok.disabled = true;
  ok.textContent = "刪除中…";
  try {
    const r = await api("/api/runs/delete", { method: "POST", body: { ids: [...rgSel.ids] } });
    $("#rg-confirm").close();
    endSelect();
    await loadRuns();
    const msg = [r.deleted.length ? `已把 ${r.deleted.length} 批移到資源回收筒` : "", ...r.skipped.map((s) => `${s.id} 沒有刪：${s.reason}`)];
    rgNotice(msg.filter(Boolean).join("；"), r.skipped.length > 0);
  } catch (e) {
    $("#rg-confirm").close();
    rgNotice("刪除失敗：" + e.message, true);
    loadRuns(); // 可能刪到一半，清單要跟著更新
  } finally {
    ok.disabled = false;
    ok.textContent = "移到資源回收筒";
  }
});

$("#rg-search").addEventListener("input", (e) => {
  rgFilter.q = e.target.value;
  renderGallery();
});
document.querySelectorAll(".rg-filter button").forEach((b) =>
  b.addEventListener("click", () => {
    rgFilter.kind = b.dataset.kind;
    document.querySelectorAll(".rg-filter button").forEach((x) => x.setAttribute("aria-pressed", x === b));
    renderGallery();
  }),
);

function parseTime(iso) {
  const d = iso ? new Date(iso) : null; // 沒有時區的 ISO 時間會當成本地時間
  return d && !isNaN(d) ? d : null;
}

function dayLabel(iso) {
  const d = parseTime(iso);
  if (!d) return "時間不明";
  const today = new Date();
  const yesterday = new Date(today.getFullYear(), today.getMonth(), today.getDate() - 1);
  if (d.toDateString() === today.toDateString()) return "今天";
  if (d.toDateString() === yesterday.toDateString()) return "昨天";
  const md = `${d.getMonth() + 1} 月 ${d.getDate()} 日`;
  return d.getFullYear() === today.getFullYear() ? md : `${d.getFullYear()} 年 ${md}`;
}

function timeLabel(iso, withDate = false) {
  const d = parseTime(iso);
  if (!d) return "";
  const hm = `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
  return withDate ? `${d.getMonth() + 1}/${d.getDate()} ${hm}` : hm;
}

const pairingTitle = (p) => p.players.map((n) => n || "?").join(" vs ");

function recordText(p) {
  const decided = p.wins + p.losses;
  const pct = p.games > 1 && decided ? `・勝率 ${Math.round((p.wins / decided) * 100)}%` : "";
  return `${p.wins} 勝 ${p.losses} 敗${p.draws ? ` ${p.draws} 平` : ""}${pct}`;
}

function colorsClass(colors) {
  if (!colors) return "c-colorless";
  return colors.length > 1 ? "c-multi" : `c-${colors.toLowerCase()}`;
}

// ---------- 插畫的畫家和版權
// 封面、圓餅圖只用卡圖的插畫部分，看不到卡圖上印的畫家和版權。Scryfall 的圖片規定要求這時在同一個畫面另外列出來。

const artists = {}; // 「語言|牌名」→ [正面, 背面]；null 是查不到，undefined 是正在問
const artistQueue = new Set();
let artistTimer = null;
let creditTimer = null;

// 封面、圓餅圖的每張插畫都要經過這裡：記下是哪張牌，圖載入後去問畫家（伺服器看實際給的是繁中圖還是英文圖）
function trackArt(img, info, cardName) {
  const key = `${cardLang()}|${info.name}`;
  img.dataset.art = key;
  img.dataset.artFace = faceOf(info, cardName);
  img.dataset.artCard = cardName;
  img.addEventListener("load", () => {
    if (key in artists) return updateCredits();
    artists[key] = undefined;
    artistQueue.add(key);
    artistTimer ??= setTimeout(loadArtists, 50);
  });
  img.addEventListener("error", updateCredits); // 載不到的圖會拿掉，標示也跟著拿掉
}

async function loadArtists() {
  artistTimer = null;
  const keys = [...artistQueue];
  artistQueue.clear();
  for (const lang of new Set(keys.map((k) => k.split("|")[0]))) {
    const names = keys.filter((k) => k.startsWith(`${lang}|`)).map((k) => k.slice(lang.length + 1));
    for (let i = 0; i < names.length; i += 500) {
      const part = names.slice(i, i + 500);
      const data = await api(`/api/card-artists${lang === "en" ? "" : `?lang=${lang}`}`, { method: "POST", body: part }).catch(() => ({}));
      for (const n of part) artists[`${lang}|${n}`] = data[n] ?? null;
    }
  }
  updateCredits();
}

// 畫家標示：列出 of 這個範圍裡（往上找最近的，沒有就找整頁的）每張插畫的畫家。
// names：圖很多時用，每個畫家前面寫是哪張牌；except：同一個畫面別處已經標過的範圍，不重複列
function artCredit(of, { names = false, except = null } = {}) {
  if (!opts.images.checked) return null;
  updateCredits();
  return el("div", { class: "art-credit", "data-of": of, "data-names": names, "data-except": except });
}

const artKey = (img) => `${img.dataset.art}|${img.dataset.artFace}`;

function creditText(node) {
  const { of, names, except } = node.dataset;
  const scope = node.closest(of) || $(of);
  const done = new Set(except ? [...document.querySelectorAll(`${except} [data-art]`)].map(artKey) : []);
  const items = new Set();
  for (const img of scope?.querySelectorAll("[data-art]") || []) {
    const found = artists[img.dataset.art];
    if (found === undefined || done.has(artKey(img))) continue;
    const artist = found?.[img.dataset.artFace === "back" ? 1 : 0] || "查不到畫家";
    items.add(names === undefined ? artist : `${shownName(img.dataset.artCard)}（${artist}）`);
  }
  return items.size ? `插畫：${[...items].join("、")} © Wizards of the Coast` : "";
}

// 重畫所有標示；封面一次會畫很多張，集中到這一輪畫完再做一次
function updateCredits() {
  creditTimer ??= setTimeout(() => {
    creditTimer = null;
    for (const node of document.querySelectorAll(".art-credit")) {
      const text = creditText(node);
      if (node.textContent !== text) node.textContent = text;
    }
  }, 0);
}

// 一副牌的封面：代表牌的插畫（沒開卡圖時用顏色底＋牌名和費用）；滑鼠停留顯示完整卡圖（preview: false 就不顯示）
function coverTile(deck, seat, { preview = true } = {}) {
  const name = deck?.cover;
  const info = name ? cardInfo[name] : null;
  const tile = el("div", { class: `rc-art seat-${seat ? "opp" : "me"} ${info ? colorClass(info, {}) : colorsClass(deck?.colors)}` });
  if (info && opts.images.checked) {
    const img = el("img", { alt: "", loading: "lazy", src: imageUrl(info.name, "art_crop", faceOf(info, name)) });
    img.addEventListener("error", () => {
      img.remove();
      tile.classList.remove("has-img");
    });
    trackArt(img, info, name);
    tile.classList.add("has-img");
    tile.append(img);
  } else if (info) {
    tile.append(manaCost(info.mana_cost));
  }
  tile.append(el("span", { class: "rc-art-name", text: name ? shownName(name, info) : deck?.path ? "還沒下載卡牌資料" : "找不到牌表" }));
  if (info && preview) attachPreview(tile, info, name);
  return tile;
}

function deckLabel(p, seat) {
  const colors = p.decks[seat]?.colors || "";
  return el(
    "div",
    { class: `rc-deck seat-${seat ? "opp" : "me"}` },
    el("span", { class: "rc-deck-name", text: p.players[seat] || "?", title: p.players[seat] || "" }),
    colors ? manaCost([...colors].map((c) => `{${c}}`).join("")) : null,
  );
}

function wlBar(p) {
  return el(
    "div",
    { class: "rc-wl", "aria-hidden": "true" },
    el("span", { class: "w", style: `flex-grow:${p.wins}` }),
    el("span", { class: "d", style: `flex-grow:${p.draws}` }),
    el("span", { class: "l", style: `flex-grow:${p.losses}` }),
  );
}

function runTags(run) {
  const tags = [
    run.kind === "replay"
      ? el("span", { class: "rc-tag ok", text: "完整回放", title: "對打頁錄的回放，含手牌的完整盤面" })
      : el("span", { class: "rc-tag warn", text: "文字 log", title: "deckanvil forge-sim 的文字 log，盤面是近似重建" }),
  ];
  const pilots = run.pilots || [];
  if (pilots.some((x) => x && x !== "Forge AI")) {
    const short = pilots.map((x) => (isForgePilot(x) ? x : x === HUMAN_LABEL ? "自己打" : "LLM")).join(" 對 ");
    tags.push(el("span", { class: pilots.every(isForgePilot) ? "rc-tag" : "rc-tag llm", text: short, title: `我方駕駛：${pilots[0]}\n對手駕駛：${pilots[1]}` }));
  }
  if (run.pairings.length > 1) tags.push(el("span", { class: "rc-tag", text: `同一批 ${run.pairings.length} 組對戰` }));
  if (run.batch) tags.push(el("span", { class: "rc-tag", text: "批次", title: `deckanvil rollout 的結果：results/${run.batch}/` }));
  if (run.cancelled) tags.push(el("span", { class: "rc-tag", text: "中途停止" }));
  return el("div", { class: "rc-tags" }, ...tags);
}

function runCard({ run, p, i }) {
  // 選取模式時點卡片是勾選，按住 Shift 可以一次勾一段；批次指令的組不能勾（只能整批刪）
  const open = (e) => (rgSel.mode ? run.batch || toggleRun(run.id, e.shiftKey) : enterRun(run.id, i, true));
  return el(
    "div",
    {
      class: `rc${run.id === store("deckanvil.run") ? " last" : ""}${run.batch ? " rc-batch" : ""}`,
      title: run.batch ? `批次指令的結果（results/${run.batch}/）：只能回放；要刪除或匯出請整批處理那個資料夾` : null,
      role: "button",
      tabindex: 0,
      "data-run": run.id,
      "data-pairing": i,
      "aria-label": `${pairingTitle(p)}，${recordText(p)}，${dayLabel(run.created)} ${timeLabel(run.created)}`,
      onclick: open,
      onkeydown: (e) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          open(e);
        }
      },
    },
    // 結果卡片整張是按鈕，封面不跳卡圖預覽（滑過清單時一直跳出來會干擾）
    el(
      "div",
      { class: "rc-cover" },
      coverTile(p.decks[0], 0, { preview: false }),
      coverTile(p.decks[1], 1, { preview: false }),
      el("span", { class: "rc-vs", text: "vs" }),
      el("span", { class: "rc-check", "aria-hidden": "true" }),
    ),
    el(
      "div",
      { class: "rc-body" },
      el("div", { class: "rc-names" }, deckLabel(p, 0), deckLabel(p, 1)),
      wlBar(p),
      el(
        "div",
        { class: "rc-meta" },
        el("span", { class: "rc-record", text: recordText(p) }),
        el("span", { class: "muted", text: [timeLabel(run.created), `${p.games} 局`].filter(Boolean).join("・"), title: run.id }),
      ),
      runTags(run),
      artCredit(".rc"),
    ),
  );
}

function renderGallery(scrollToLast = false) {
  const list = $("#rg-list");
  const total = runs.reduce((n, r) => n + (r.nested ? 0 : r.pairings.length), 0);
  if (!total) {
    $("#rg-count").textContent = "";
    list.replaceChildren(
      el(
        "div",
        { class: "rg-empty" },
        el("p", { text: "results/ 裡還沒有對局結果。" }),
        el("button", { type: "button", class: "primary", text: "到「對打」頁跑幾局", onclick: () => showTab("battle") }),
        el("button", { type: "button", class: "link", text: "或匯入別人匯出的結果（zip）", onclick: () => $("#rg-import-file").click() }),
      ),
    );
    return;
  }
  const q = rgFilter.q.trim().toLowerCase();
  const items = [];
  for (const run of runs) {
    if (run.nested || (rgFilter.kind && run.kind !== rgFilter.kind)) continue;
    run.pairings.forEach((p, i) => {
      if (!q || `${p.players.join(" ")} ${run.id}`.toLowerCase().includes(q)) items.push({ run, p, i });
    });
  }
  $("#rg-count").textContent = items.length === total ? `${total} 組對戰` : `${items.length}／${total} 組對戰`;
  if (!items.length) {
    list.replaceChildren(el("p", { class: "empty", text: "沒有符合的結果。" }));
    syncSelection();
    return;
  }
  const focused = document.activeElement?.closest("#rg-list .rc")?.dataset;
  if (rgSort.cmp) items.sort(rgSort.cmp);
  if (rgSort.days) {
    const days = [];
    for (const it of items) {
      const day = dayLabel(it.run.created);
      if (days.at(-1)?.day !== day) days.push({ day, items: [] });
      days.at(-1).items.push(it);
    }
    list.replaceChildren(
      ...days.map((d) =>
        el("section", { class: "rg-day" }, el("h3", { class: "rg-day-title", text: d.day }), el("div", { class: "rg-grid" }, ...d.items.map(runCard))),
      ),
    );
  } else {
    list.replaceChildren(el("div", { class: "rg-grid rg-flat" }, ...items.map(runCard)));
  }
  syncSelection();
  // 卡片整批換掉了：鍵盤選到哪張就還給哪張，不然剛回到列表就按 Enter 會沒反應（清單會在背景重讀一次）
  if (focused) list.querySelector(`.rc[data-run="${CSS.escape(focused.run)}"][data-pairing="${focused.pairing}"]`)?.focus({ preventScroll: true });
  if (scrollToLast) list.querySelector(".rc.last")?.scrollIntoView({ block: "nearest" });
}

// ---------- 進入／離開一個結果

function clearReplay() {
  stop();
  replay = null;
  current = null;
  selected = null;
  $("#export-game").disabled = true;
  $("#approx-banner").hidden = true;
  $("#board").replaceChildren(el("p", { class: "empty", text: "從左邊選一局開始回放。" }));
  $("#log").replaceChildren();
  $("#slider").max = 0;
  $("#step-label").textContent = "0 / 0";
  shownDetail = null;
  $("#detail").replaceChildren(el("p", { class: "muted small", text: "點一張牌看詳細資料。" }));
}

// 每一局的清單：/api/runs 只有摘要（大量對局累積多了，全部的局一起送會很慢），進結果時才讀這一個結果的
function loadRunGames(run) {
  if (run.games) return Promise.resolve(run);
  run.loading ??= api(`/api/runs/${encodeURIComponent(run.id)}`)
    .then((d) => {
      run.games = d.games;
      run.game_count = d.game_count;
      run.pairings = d.pairings; // 錄製中的結果，局數可能比清單新；標頭的勝負要跟左邊的局對得上
      return run;
    })
    .finally(() => delete run.loading);
  return run.loading;
}

function gameInPairing(run, p, gameId) {
  const g = run.games?.find((x) => x.id === gameId);
  return !!g && (g.players || run.players || []).join("\n") === p.players.join("\n");
}

// 結果裡的兩個畫面：回放（逐局）和分析（整批統計，雙方各一份視角）。進結果時沿用上次看的畫面
const RUN_VIEWS = ["replay", "analysis"];
let runView = RUN_VIEWS.includes(store("deckanvil.runView")) ? store("deckanvil.runView") : "replay";
const inAnalysis = () => runView === "analysis";
let viewSeq = 0; // 進結果、切畫面各加一：等回應的時候變了，表示使用者已經自己選了別的，晚到的回應不能再改畫面

// 沒有在看這組對戰的局就開第一局（回放畫面才開；分析畫面等切回回放時再開）
function openPairingGame(run) {
  const p = run?.pairings[pairingIdx];
  if (p?.first && !(current?.run === run.id && gameInPairing(run, p, current.game))) openGame(run.id, p.first);
}

function setRunView(view, { openFirst = true } = {}) {
  viewSeq++;
  runView = RUN_VIEWS.includes(view) ? view : "replay";
  const r = runs.find((x) => x.id === runId);
  if (!r?.nested && !r?.batch) store("deckanvil.runView", runView); // 店家賽的比賽、批次的組只看回放，不改記住的畫面
  replayTab.classList.toggle("view-analysis", inAnalysis());
  document.querySelectorAll("#run-view [data-view]").forEach((b) => b.setAttribute("aria-selected", String(b.dataset.view === runView)));
  hidePreview();
  const run = runs.find((r) => r.id === runId);
  if (!run) return;
  if (inAnalysis()) {
    stop();
    // 預設視角是目前這組對戰的第一副牌；同一組對戰切回來時保留上次選的視角
    showAnalysis(run.id, run.pairings[pairingIdx]?.players[0], `${run.id}#${pairingIdx}`);
  } else if (openFirst) {
    openPairingGame(run);
  }
}
document.querySelectorAll("#run-view [data-view]").forEach((b) => b.addEventListener("click", () => setRunView(b.dataset.view)));

// idx：從結果列表點的是第幾組對戰；openFirst：回放畫面沒有在看這組的局就開第一局；view：沒給就用上次看的畫面
async function enterRun(id, idx = null, openFirst = false, view = runView) {
  const run = runs.find((r) => r.id === id);
  if (!run) return;
  const seq = ++viewSeq;
  if (run.nested || run.batch) view = "replay"; // 店家賽的比賽、批次的組沒有分析畫面
  const same = runId === id;
  if (!same) clearReplay();
  runId = id;
  // 換了結果就從第一組開始；以前會沿用上一個結果的組別，標頭顯示成別組的牌組
  pairingIdx = idx ?? (same && pairingIdx < run.pairings.length ? pairingIdx : 0);
  if (!run.nested) store("deckanvil.run", id); // 結果列表標出「上次看的」；店家賽的比賽不在列表裡
  hidePreview();
  replayTab.classList.remove("browsing");
  renderRun();
  try {
    await loadRunGames(run);
  } catch {
    return; // renderRun 已經在局的清單顯示讀不到
  }
  if (runId !== id || browsing()) return; // 讀的時候已經換到別的結果或回到列表
  renderRun();
  if (seq === viewSeq) setRunView(view, { openFirst }); // 讀的時候已經切過「回放｜分析」：照使用者選的
  const p = run.pairings[pairingIdx];
  if (p && !inAnalysis()) scrollToPairing(p);
}

function scrollToPairing(p) {
  if (!p?.first) return;
  const li = document.querySelector(`#game-list .game[data-id="${CSS.escape(p.first)}"]`);
  (li?.previousElementSibling?.classList.contains("matchup") ? li.previousElementSibling : li)?.scrollIntoView({ block: "start" });
}

// 店家賽的比賽不在結果列表裡：離開它時結果頁回到列表（不然之後點「結果」分頁還是那場比賽）
function leaveNestedRun() {
  if (!runs.find((r) => r.id === runId)?.nested) return false;
  stop();
  hidePreview();
  replayTab.classList.add("browsing");
  return true;
}

function backToRuns() {
  if (leaveNestedRun()) return showTab("tournament");
  stop();
  hidePreview();
  replayTab.classList.add("browsing");
  renderGallery(true);
  loadRuns(); // 順便讀新的結果（例如對打頁剛跑完的）
}
$("#back-to-runs").addEventListener("click", backToRuns);

// 回放畫面左欄上方：這個結果的封面、牌組、勝負
function renderRunHead() {
  const run = runs.find((r) => r.id === runId);
  if (!run) return;
  const p = run.pairings[pairingIdx] || run.pairings[0];
  const head = $("#run-head");
  if (!p) {
    head.replaceChildren(el("div", { class: "muted small", text: run.id }));
    return;
  }
  // replaceChildren 收到 null 會印出 "null"，沒有的項目要先濾掉
  head.replaceChildren(...[
    run.label ? el("div", { class: "rh-label", text: run.label }) : null,
    el("div", { class: "rh-cover" }, coverTile(p.decks[0], 0, { preview: false }), coverTile(p.decks[1], 1, { preview: false })),
    artCredit("#run-head"),
    el("div", { class: "rh-names" }, deckLabel(p, 0), el("span", { class: "rh-vs muted", text: "vs" }), deckLabel(p, 1)),
    wlBar(p),
    el("div", { class: "rh-record", text: recordText(p) }),
    el("div", { class: "muted small", text: [timeLabel(run.created, true), `${p.games} 局`].filter(Boolean).join("・") }),
    runTags(run),
    el("div", { class: "rh-id muted small", text: run.id, title: "結果資料夾（results/ 底下）" }),
  ].filter(Boolean));
}

function renderRun() {
  const run = runs.find((r) => r.id === runId);
  if (!run) return;
  replayTab.classList.toggle("nested-run", !!(run.nested || run.batch)); // 只看回放：沒有分析、匯出
  $("#back-to-runs").textContent = run.nested ? "← 回到店家賽" : "← 所有結果";
  renderRunHead();
  const sum = $("#run-summary");
  sum.replaceChildren();
  if (run.pairings.length > 1) {
    sum.append(el("div", { class: "rh-pairs-title", text: `這一批有 ${run.pairings.length} 組對戰` }));
    run.pairings.forEach((q, i) =>
      sum.append(
        el(
          "button",
          {
            type: "button",
            class: `rh-pair${i === pairingIdx ? " active" : ""}`,
            onclick: () => enterRun(run.id, i, true),
          },
          el("span", { text: pairingTitle(q) }),
          el("span", { class: "muted", text: recordText(q) }),
        ),
      ),
    );
  }
  if (run.approximate) sum.append(el("div", { class: "warn", text: "文字 log：盤面為近似重建" }));
  const list = $("#game-list");
  if (!run.games) {
    list.replaceChildren(el("li", { class: "muted small", text: "讀取中…" }));
    loadRunGames(run).then(
      () => runId === run.id && renderRun(),
      (e) => runId === run.id && list.replaceChildren(el("li", { class: "empty", text: "讀不到這個結果的對局：" + e.message })),
    );
    return;
  }
  const multi = run.pairings.length > 1; // 只有一組對戰時，上面的標頭已經寫了雙方牌組
  let lastPlayers = "";
  list.replaceChildren(
    ...run.games.flatMap((g, i) => {
      const players = (g.players || run.players || []).join(" vs ");
      const header = multi && players && players !== lastPlayers ? el("li", { class: "matchup", text: players }) : null;
      lastPlayers = players;
      const res = g.winner === null || g.winner === undefined ? "平手／未知" : g.winner === 0 ? "我方勝" : "對手勝";
      const li = el(
        "li",
        { class: `game${current?.run === run.id && current.game === g.id ? " active" : ""}`, tabindex: 0, "data-id": g.id },
        el("span", { class: "g-no", text: `#${i + 1}` }),
        el("span", { class: `g-res ${g.winner === 0 ? "win" : g.winner === 1 ? "loss" : ""}`, text: res }),
        el("span", { class: "g-meta muted", text: [g.turns ? `${g.turns} 回合` : "", g.steps ? `${g.steps} 步` : ""].filter(Boolean).join("・") }),
      );
      const open = () => openGame(run.id, g.id);
      li.addEventListener("click", open);
      li.addEventListener("keydown", (e) => e.key === "Enter" && open());
      return header ? [header, li] : [li];
    }),
  );
}

function downloadExport(id, gameId = null) {
  const q = gameId ? `?game=${encodeURIComponent(gameId)}` : "";
  const a = el("a", { href: `/api/export/${encodeURIComponent(id)}${q}`, download: "" });
  document.body.append(a);
  a.click();
  a.remove();
}

$("#export-run").addEventListener("click", () => {
  if (runId) downloadExport(runId);
});
$("#export-game").addEventListener("click", () => {
  if (current) downloadExport(current.run, current.game);
});

let openSeq = 0; // 快速切換局時，比較晚回來的舊請求不能蓋掉新的畫面

async function openGame(runId, gameId) {
  stop();
  const seq = ++openSeq;
  const run = runs.find((r) => r.id === runId);
  if (run && !run.games) {
    await loadRunGames(run).catch(() => {});
    if (seq !== openSeq) return;
  }
  current = { run: runId, game: gameId, number: (run?.games?.findIndex((g) => g.id === gameId) ?? -1) + 1 };
  // 開的局屬於另一組對戰時（例如從分析畫面跳過來、在列表點別組的局），標頭跟著換成那一組
  const pi = run ? run.pairings.findIndex((p) => gameInPairing(run, p, gameId)) : -1;
  if (pi >= 0 && pi !== pairingIdx) {
    pairingIdx = pi;
    renderRunHead();
    document.querySelectorAll("#run-summary .rh-pair").forEach((b, i) => b.classList.toggle("active", i === pi));
  }
  $("#export-game").disabled = false;
  document.querySelectorAll(".game").forEach((li) => li.classList.toggle("active", li.dataset.id === gameId));
  $("#board").replaceChildren(el("p", { class: "empty", text: "讀取中…" }));
  try {
    const data = await api(`/api/replay/${encodeURIComponent(runId)}/${encodeURIComponent(gameId)}`);
    if (seq !== openSeq) return;
    replay = data;
  } catch (e) {
    if (seq === openSeq) $("#board").replaceChildren(el("p", { class: "empty", text: "讀不到這一局：" + e.message }));
    return;
  }
  const names = [];
  for (const s of replay.steps)
    for (const p of s.state.players)
      for (const z of Object.values(p.zones)) for (const c of z || []) names.push(c.name);
  forgetTokens();
  await loadCardInfo(names).catch(() => {});
  if (seq !== openSeq) return;
  $("#approx-banner").hidden = !replay.approximate;
  selected = null;
  shownDetail = null;
  $("#detail").replaceChildren(el("p", { class: "muted small", text: "點一張牌看詳細資料。" }));
  step = 0;
  renderLog();
  goto(visible[0] ?? 0);
}

// ------------------------------------------------------------------ log

function isVisible(s) {
  return !(opts.skipPhase.checked && s.kind === "PHASE");
}

const seatClass = (seat) => (seat === 0 ? "seat-me" : seat === 1 ? "seat-opp" : "");

function renderLog() {
  if (!replay) return;
  visible = replay.steps.filter(isVisible).map((s) => s.i);
  const ol = $("#log");
  ol.replaceChildren(
    ...replay.steps.filter(isVisible).map((s) =>
      el(
        "li",
        {
          class: `log-${s.kind.toLowerCase()} ${seatClass(LogText.stepActor(s, replay.steps[s.i - 1], replay.players))}`,
          "data-i": s.i, title: s.text, onclick: () => goto(s.i),
        },
        el("span", { class: "kind", text: LogText.KIND_ZH[s.kind] || s.kind }),
        el("span", { text: LogText.translateLog(s.kind, s.text, replay.players) }),
      ),
    ),
  );
  const slider = $("#slider");
  slider.max = Math.max(0, visible.length - 1);
  if (!isVisible(replay.steps[step])) goto(visible.find((i) => i >= step) ?? visible[visible.length - 1] ?? 0);
  else syncControls();
}

function syncControls() {
  const pos = visible.indexOf(step);
  $("#slider").value = Math.max(0, pos);
  $("#step-label").textContent = `${pos + 1} / ${visible.length}`;
  document.querySelectorAll("#log li").forEach((li) => li.classList.toggle("current", Number(li.dataset.i) === step));
  scrollLogTo(document.querySelector("#log li.current"));
}

// 只捲 log 自己的框。不能用 scrollIntoView：它連外層的網頁一起捲，視窗小的時候牌桌會被捲走
function scrollLogTo(li) {
  if (!li) return;
  const ol = $("#log");
  const box = ol.getBoundingClientRect();
  const row = li.getBoundingClientRect();
  if (row.top < box.top) ol.scrollTop -= box.top - row.top;
  else if (row.bottom > box.bottom) ol.scrollTop += row.bottom - box.bottom;
}
// 詳細資料變長或視窗改大小時 log 會變矮，目前步驟要留在看得到的地方
new ResizeObserver(() => scrollLogTo(document.querySelector("#log li.current"))).observe($("#log"));

function goto(i) {
  if (!replay) return;
  step = Math.max(0, Math.min(replay.steps.length - 1, i));
  renderBoard();
  syncControls();
}

function move(delta) {
  const pos = visible.indexOf(step);
  const next = visible[Math.max(0, Math.min(visible.length - 1, pos + delta))];
  if (next !== undefined) goto(next);
}

function moveTurn(delta) {
  if (!replay) return;
  const turnStarts = replay.steps.filter((s) => s.kind === "TURN").map((s) => s.i);
  if (delta > 0) {
    const n = turnStarts.find((i) => i > step);
    goto(n ?? replay.steps.length - 1);
  } else {
    const before = turnStarts.filter((i) => i < step);
    goto(before.length >= 2 && step - before[before.length - 1] <= 1 ? before[before.length - 2] : before[before.length - 1] ?? 0);
  }
}

function play() {
  if (playing) return stop();
  $("#btn-play").textContent = "⏸";
  const tick = () => {
    const pos = visible.indexOf(step);
    if (pos >= visible.length - 1) return stop();
    goto(visible[pos + 1]);
    playing = setTimeout(tick, Number($("#speed").value));
  };
  playing = setTimeout(tick, 0);
}

function stop() {
  clearTimeout(playing);
  playing = null;
  $("#btn-play").textContent = "▶";
}

function replayText() {
  const res = replay.result || {};
  const outcome = res.winner === 0 ? "我方勝" : res.winner === 1 ? "對手勝" : "平手／未知";
  const decks = replay.players.map((p) => `${p.deck}（${LABELS[p.seat]}）`).join(" vs ");
  const lines = [
    `DeckAnvil 回放：${current?.run ?? "?"} 第 ${current?.number || "?"} 局（${current?.game ?? "?"}）`,
    `${decks}；結果：${outcome}，${res.turns ?? "?"} 回合${res.timedOut ? "（逾時）" : ""}${res.error ? `，錯誤：${res.error}` : ""}${replay.seed != null ? `；亂數種子 ${replay.seed}` : ""}`,
    `來源：${replay.approximate ? "文字 log（盤面為近似重建）" : "錄製器（完整盤面）"}；目前步驟 #${step}${opts.skipPhase.checked ? "；已略過階段行" : ""}`,
    "",
  ];
  for (const s of replay.steps.filter(isVisible)) {
    const zh = LogText.translateLog(s.kind, s.text, replay.players);
    const who = LABELS[LogText.stepActor(s, replay.steps[s.i - 1], replay.players)] ?? "";
    lines.push(`#${s.i}\t${who}\t${LogText.KIND_ZH[s.kind] || s.kind}\t${zh}${s.i === step ? "\t◀ 目前步驟" : ""}`);
  }
  return lines.join("\n");
}

$("#log-copy").addEventListener("click", (e) => {
  if (replay) copyText(replayText(), e.currentTarget);
});
$("#btn-prev").addEventListener("click", () => move(-1));
$("#btn-next").addEventListener("click", () => move(1));
$("#btn-prev-turn").addEventListener("click", () => moveTurn(-1));
$("#btn-next-turn").addEventListener("click", () => moveTurn(1));
$("#btn-play").addEventListener("click", play);
$("#slider").addEventListener("input", (e) => goto(visible[Number(e.target.value)]));
document.addEventListener("keydown", (e) => {
  if (!replayTab.classList.contains("active") || browsing() || inAnalysis() || /INPUT|TEXTAREA|SELECT/.test(e.target.tagName)) return;
  const keys = { ArrowLeft: () => move(-1), ArrowRight: () => move(1), PageUp: () => moveTurn(-1), PageDown: () => moveTurn(1), " ": play, Home: () => goto(visible[0]), End: () => goto(visible[visible.length - 1]) };
  if (keys[e.key]) {
    e.preventDefault();
    keys[e.key]();
  }
});

// ------------------------------------------------------------------ 牌桌

function cardKey(c) {
  return JSON.stringify([c.tapped, c.power, c.toughness, c.damage, c.counters, c.attachedTo, c.controller]);
}

// 跟上一步比，找出這一步新出現或變動的牌
function changes() {
  const changed = new Set();
  if (!replay || step === 0) return changed;
  const index = (state) => {
    const m = new Map();
    for (const p of state.players)
      for (const [zone, cards] of Object.entries(p.zones)) for (const c of cards || []) m.set(c.id, `${p.seat}|${zone}|${cardKey(c)}`);
    return m;
  };
  const prev = index(replay.steps[step - 1].state);
  for (const [id, v] of index(replay.steps[step].state)) if (prev.get(id) !== v) changed.add(id);
  return changed;
}

function renderBoard() {
  if (typeof hidePreview === "function") hidePreview(); // 牌可能已經不在畫面上
  const board = $("#board");
  board.classList.toggle("art-mode", opts.images.checked && opts.tableArt.checked);
  if (!replay) return;
  const st = replay.steps[step].state;
  const changed = changes();
  const combat = st.combat || [];
  const attackers = new Set(combat.map((a) => a.attacker));
  const blockers = new Set(combat.flatMap((a) => a.blockers));
  const ctx = { changed, attackers, blockers };
  const seats = st.players.map((p) => p.seat);
  const order = [...seats].sort((a, b) => b - a); // 對手（seat 1）在上
  const parts = [];
  order.forEach((seat, idx) => {
    const p = st.players.find((x) => x.seat === seat);
    parts.push(playerArea(p, idx === 0, st, ctx));
    if (idx === 0) parts.push(middleStrip(st));
  });
  board.replaceChildren(...parts);
}

function playerArea(p, top, st, ctx) {
  const info = replay.players.find((x) => x.seat === p.seat) || {};
  const label = LABELS[p.seat] || `玩家 ${p.seat + 1}`;
  const active = st.active === p.seat;
  const bf = p.zones.battlefield || [];
  const attached = new Map();
  for (const c of bf) if (c.attachedTo !== undefined) attached.set(c.attachedTo, [...(attached.get(c.attachedTo) || []), c]);
  const isLand = (c) => /\bLand\b/.test(cardInfo[c.name]?.type_line || "") && !/Creature/.test(cardInfo[c.name]?.type_line || "") && c.power === undefined;
  const roots = bf.filter((c) => c.attachedTo === undefined || !bf.some((h) => h.id === c.attachedTo));
  const lands = roots.filter(isLand);
  const others = roots.filter((c) => !isLand(c));

  const bar = el(
    "div",
    { class: `pbar ${active ? "active" : ""}` },
    el("span", { class: "pname" }, el("b", { text: label }), " ", info.deck || ""),
    el("span", { class: `life ${p.life <= 5 ? "low" : ""}`, title: "生命", text: `♥ ${p.life}` }),
    p.poison ? el("span", { class: "poison", text: `毒 ${p.poison}` }) : null,
    el("span", { class: "muted", text: `牌庫 ${p.library ?? "?"}` }),
    pileButton(p, "graveyard", "墳墓場"),
    pileButton(p, "exile", "放逐"),
    (p.zones.command || []).length ? pileButton(p, "command", "指揮區") : null,
  );

  const handRow = handZone(p);
  const othersRow = el("div", { class: "zone row-perm" }, groupCards(others, (c) => battlefieldKey(c, attached, ctx)).map((g) => pile(g, p.seat, "battlefield", ctx, attached)));
  const landsRow = el("div", { class: "zone row-lands" }, groupCards(lands, (c) => battlefieldKey(c, attached, ctx)).map((g) => pile(g, p.seat, "battlefield", ctx, attached)));
  const rows = top ? [bar, handRow, landsRow, othersRow] : [othersRow, landsRow, handRow, bar];
  // 注意：不要用 "top" 當 class，會跟頁首的 .top 樣式撞名
  return el("section", { class: `player ${top ? "side-opp" : "side-me"}` }, rows);
}

function handZone(p) {
  const hand = p.zones.hand;
  const row = el("div", { class: "zone row-hand" });
  if (hand === null || hand === undefined) {
    row.append(el("span", { class: "muted small", text: "手牌：文字 log 沒有資料" }));
    return row;
  }
  row.append(el("span", { class: "zone-label", text: `手牌 ${hand.length}` }));
  if (p.seat !== 0 && !opts.hands.checked) {
    hand.forEach(() => row.append(el("div", { class: "card back", "aria-label": "手牌（隱藏）" })));
    return row;
  }
  for (const g of groupCards(hand, (c) => c.name)) row.append(pile(g, p.seat, "hand", {}));
  return row;
}

function pileButton(p, zone, label) {
  const cards = p.zones[zone] || [];
  return el("button", {
    class: "pile",
    text: `${label} ${cards.length}`,
    onclick: () => showPile(p.seat, zone, label),
  });
}

// 一模一樣的牌疊成一疊：名稱、橫置、召喚失調、力量/防禦力、傷害、指示物、控制者都相同才疊；
// 有貼附、正在攻擊／阻擋的牌一律單獨放，才看得出是哪一張。key 回傳 null 表示不疊
function battlefieldKey(c, attached, ctx) {
  if (attached.has(c.id) || c.attachedTo !== undefined || ctx.attackers?.has(c.id) || ctx.blockers?.has(c.id)) return null;
  return [c.name, ctx.marks?.get(c.id) || "", !!c.tapped, !!c.sick, !!c.token, !!c.faceDown, c.power, c.toughness, c.damage || 0,
    JSON.stringify(c.counters || null), c.controller ?? "", !!ctx.changed?.has(c.id)].join("|");
}

function groupCards(cards, keyOf) {
  const groups = [];
  const byKey = new Map();
  for (const c of cards) {
    const key = keyOf(c);
    const g = key !== null && byKey.get(key);
    if (g) g.cards.push(c);
    else {
      const ng = { cards: [c] };
      groups.push(ng);
      if (key !== null) byKey.set(key, ng);
    }
  }
  return groups;
}

function pile(g, seat, zone, ctx, attached = new Map()) {
  if (g.cards.length === 1) return zone === "battlefield" ? cardStack(g.cards[0], attached, seat, ctx) : cardEl(g.cards[0], seat, zone, ctx);
  const n = g.cards.length;
  const depth = Math.min(n - 1, 3);
  const top = g.cards.find((c) => selected?.card.id === c.id) || g.cards[0];
  const node = cardEl(top, seat, zone, ctx, `stacked stacked-${depth}`);
  node.dataset.pileCards = g.cards.map((c) => c.id).join(" ");
  node.title += `（共 ${n} 張）`;
  return el("div", { class: `pile-stack depth-${depth} ${top.tapped ? "tapped-pile" : ""}` }, node, el("span", { class: "count", text: `×${n}` }));
}

function cardStack(c, attached, seat, ctx) {
  const kids = attached.get(c.id) || [];
  const main = cardEl(c, seat, "battlefield", ctx);
  if (!kids.length) return main;
  return el("div", { class: "stack-group" }, main, kids.map((k) => cardEl(k, seat, "battlefield", ctx, "attached")));
}

// ------------------------------------------------------------------ 卡圖

// 卡片語言選繁中時帶 lang：有繁中印刷就給繁中卡圖（牌桌插畫也用同一個印刷），沒有就是英文卡圖
function imageUrl(name, version = "normal", face = "front") {
  const token = cardInfo[name]?.token_id;
  if (token) return `/api/token-image?version=${version}&id=${encodeURIComponent(token)}`;
  const lang = cardLang() === "en" ? "" : `&lang=${cardLang()}`;
  return `/api/card-image?version=${version}&face=${face}${lang}&name=${encodeURIComponent(name)}`;
}

// 雙面牌現在朝上的是哪一面（戰場上轉化後，Forge 給的是背面的名字）
function faceOf(info, cardName) {
  if (!info?.dfc) return "front";
  const back = info.faces[1]?.name || "";
  return cardName && back.toLowerCase() === cardName.toLowerCase() ? "back" : "front";
}

function newFrame(extra = "") {
  return el(
    "div",
    { class: `card-frame ${extra}` },
    el("div", { class: "frame-msg" }, el("b", { class: "frame-name" }), el("span", { class: "frame-status" })),
    el("img", { alt: "" }),
  );
}

function syncImageOpts() {
  opts.tableArt.disabled = !opts.images.checked;
  opts.tableArt.parentElement.classList.toggle("disabled", !opts.images.checked);
}
syncImageOpts();

const preview = $("#card-preview");
let previewTimer = null;
let frameSeq = 0; // 每個框記住最後一次要的是哪張圖，晚到的舊圖不會蓋掉新的

// 卡圖框：先顯示卡牌大小的框、牌名和「載入中…」，圖下載完才換上去
function loadIntoFrame(frame, name, face = "front", label = name) {
  const img = frame.querySelector("img");
  frame.querySelector(".frame-name").textContent = label;
  frame.querySelector(".frame-status").textContent = "載入中…";
  frame.classList.remove("loaded", "failed");
  img.removeAttribute("src");
  img.alt = name;
  const token = String(++frameSeq);
  frame.dataset.token = token;
  const loader = new Image();
  loader.onload = () => {
    if (frame.dataset.token !== token) return;
    img.src = loader.src;
    frame.classList.add("loaded");
  };
  loader.onerror = () => {
    if (frame.dataset.token !== token) return;
    frame.querySelector(".frame-status").textContent = "找不到卡圖";
    frame.classList.add("failed");
  };
  loader.src = imageUrl(name, "normal", face);
}

function hidePreview() {
  clearTimeout(previewTimer);
  for (const f of preview.querySelectorAll(".card-frame")) f.dataset.token = "";
  preview.hidden = true;
}

// 滑鼠停在牌上 0.25 秒就在旁邊顯示完整卡圖（雙面牌兩面並排，朝上的那面加框）；靠近畫面邊緣時換到另一側
function attachPreview(node, info, cardName) {
  node.addEventListener("mouseenter", () => {
    if (!opts.images.checked) return;
    clearTimeout(previewTimer);
    previewTimer = setTimeout(() => {
      const faces = info.dfc ? ["front", "back"] : ["front"];
      const up = faceOf(info, cardName);
      preview.replaceChildren(
        ...faces.map((face, i) => {
          const frame = newFrame(info.dfc && face === up ? "face-up" : "");
          loadIntoFrame(frame, info.name, face, frameLabel(info, i));
          return frame;
        }),
      );
      const r = node.getBoundingClientRect();
      const w = faces.length * 244 + (faces.length - 1) * 8, h = 340, gap = 10;
      let left = r.right + gap;
      if (left + w > window.innerWidth - 8) left = r.left - w - gap;
      if (left < 8) left = Math.min(window.innerWidth - w - 8, Math.max(8, r.left));
      const top = Math.min(window.innerHeight - h - 8, Math.max(8, r.top + r.height / 2 - h / 2));
      preview.style.left = `${left}px`;
      preview.style.top = `${top}px`;
      preview.hidden = false;
    }, 250);
  });
  node.addEventListener("mouseleave", hidePreview);
}
window.addEventListener("scroll", hidePreview, true);

// 卡圖框載入中、找不到卡圖時顯示的牌名（雙面牌每一面各自的名字）
function frameLabel(info, i) {
  const en = info.dfc ? info.faces[i].name : info.name;
  return shownName(en, info);
}

function cardEl(c, seat, zone, ctx, extra = "") {
  const info = cardInfo[c.name];
  const name = c.faceDown ? "（牌面朝下）" : c.name ? shownName(c.name, info) : "?";
  const zhType = info && !c.faceDown ? Translate.type(info, c.name) : null;
  const cls = ["card", colorClass(info, c), extra];
  if (c.tapped) cls.push("tapped");
  if (c.sick) cls.push("sick");
  if (c.token) cls.push("token");
  if (ctx.changed?.has(c.id)) cls.push("changed");
  if (ctx.attackers?.has(c.id)) cls.push("attacking");
  if (ctx.blockers?.has(c.id)) cls.push("blocking");
  if (!ctx.onpick && selected && selected.card.id === c.id) cls.push("selected");
  if (ctx.marks?.has(c.id)) cls.push(ctx.marks.get(c.id)); // 打牌畫面：能用的、可以選的、已經選的
  const art = opts.images.checked && opts.tableArt.checked && info && !c.faceDown;
  if (art) cls.push("has-art");
  const pt = c.power !== undefined ? `${c.power}/${c.toughness}` : "";
  const flags = [];
  if (c.sick) flags.push("召喚失調");
  if (ctx.attackers?.has(c.id)) flags.push("攻擊中");
  if (ctx.blockers?.has(c.id)) flags.push("阻擋中");
  const node = el(
    "div",
    {
      class: cls.join(" "),
      tabindex: 0,
      "data-card": c.id,
      title: [name !== c.name && !c.faceDown ? `${name}（${c.name}）` : c.name, c.tapped ? "橫置" : "", ...flags].filter(Boolean).join("・"),
      style: art ? `--art: url("${imageUrl(info.name, "art_crop", faceOf(info, c.name))}")` : null,
      onclick: () => {
        hidePreview();
        if (ctx.onpick) return ctx.onpick(c);
        selected = { card: c, seat, zone };
        showDetail(selected);
        renderBoard();
      },
    },
    art ? el("div", { class: "c-strip", text: name }) : null,
    art ? el("div", { class: "c-art" }) : null,
    el("div", { class: "c-head" }, el("span", { class: "c-name", text: name }), info ? manaCost(info.mana_cost) : null),
    el("div", { class: "c-type", text: info ? shortType(zhType || info.type_line) : c.token ? "衍生物" : "" }),
    c.counters ? el("div", { class: "c-counters", text: Object.entries(c.counters).map(([k, v]) => `${k}×${v}`).join(" ") }) : null,
    flags.length ? el("div", { class: "c-flags", text: flags.join(" ") }) : null,
    c.damage ? el("span", { class: "c-damage", title: "已受傷害", text: `-${c.damage}` }) : null,
    pt ? el("span", { class: "c-pt", text: pt }) : null,
  );
  if (info && !c.faceDown) attachPreview(node, info, c.name);
  if (ctx.onhover) node.addEventListener("mouseenter", () => ctx.onhover(c, seat, zone));
  return node;
}

// 階段進度點：開始／戰鬥前主階段／戰鬥／戰鬥後主階段／結束，目前階段放大並用回合玩家的顏色
const PHASE_GROUPS = [
  ["UNTAP", "UPKEEP", "DRAW"],
  ["MAIN1"],
  ["COMBAT_BEGIN", "COMBAT_DECLARE_ATTACKERS", "COMBAT_DECLARE_BLOCKERS", "COMBAT_FIRST_STRIKE_DAMAGE", "COMBAT_DAMAGE", "COMBAT_END"],
  ["MAIN2"],
  ["END_OF_TURN", "CLEANUP"],
];
const PHASE_ORDER = PHASE_GROUPS.flat();

function phaseTrack(st) {
  const at = PHASE_ORDER.indexOf(st.phase);
  const seat = st.active === 0 ? "seat-me" : st.active === 1 ? "seat-opp" : "";
  return el(
    "span",
    { class: `phase-track ${seat}`, "aria-label": `階段：${LogText.PHASE_ZH[st.phase] || "無"}` },
    PHASE_GROUPS.map((group) =>
      el(
        "span",
        { class: "phase-group" },
        group.map((ph) => {
          const i = PHASE_ORDER.indexOf(ph);
          const state = at < 0 ? "" : i < at ? "past" : i === at ? "now" : "";
          const main = ph === "MAIN1" || ph === "MAIN2" ? "main" : "";
          return el("span", { class: `phase-dot ${main} ${state}`, title: LogText.PHASE_ZH[ph] });
        }),
      ),
    ),
  );
}

function middleStrip(st) {
  const phase = LogText.PHASE_ZH[st.phase] || st.phase || "";
  const who = st.active === null || st.active === undefined ? "" : LABELS[st.active];
  const cur = replay.steps[step];
  const stack = (st.stack || []).slice().reverse();
  return el(
    "div",
    { class: "middle" },
    el("div", { class: "turn" }, el("b", { text: st.turn ? `第 ${st.turn} 回合` : "開局" }), " " + [who, phase].filter(Boolean).join("・"), st.turn ? phaseTrack(st) : null),
    el(
      "div",
      { class: "stack" },
      el("span", { class: "zone-label", text: `堆疊 ${stack.length}` }),
      stack.map((s) =>
        el("div", { class: "stack-item", title: s.text }, el("b", { text: s.name ? shownName(s.name) : "?" }), el("span", { class: "muted", text: ` ${LABELS[s.controller] ?? ""}` })),
      ),
    ),
    el("div", { class: "now" }, el("span", { class: "kind", text: LogText.KIND_ZH[cur.kind] || cur.kind }), " ", LogText.translateLog(cur.kind, cur.text, replay.players)),
  );
}

// ------------------------------------------------------------------ 詳細資料

// 翻譯好了、換了語言時重畫詳細資料（不會把墳墓場清單換成別的牌）
function refreshDetail() {
  if (shownDetail?.card) showDetail(shownDetail.card, shownDetail.box, true);
  else if (shownDetail?.pile) showPile(...shownDetail.pile);
}

function translateButton() {
  const a = Translate.state.availability;
  const blocked = a === "unsupported" || a === "unavailable";
  return el("button", {
    type: "button",
    class: "small-btn tr-toggle",
    "aria-pressed": Translate.state.mt ? "true" : "false",
    disabled: blocked,
    title: blocked
      ? TR_STATUS[a]
      : Translate.state.mt
        ? "關閉機翻，改回英文（整個網頁）"
        : "用瀏覽器內建的翻譯把卡名和規則敘述翻成中文，詞彙表裡的用語用固定譯法（整個網頁）",
    text: "機翻",
    onclick: toggleTranslate,
  });
}

// 機翻開著但還沒翻好時的說明
function translateNote(zh) {
  if (!Translate.state.mt || !zh.hasEnglish) return null;
  const a = Translate.state.availability;
  if (a === "unsupported" || a === "unavailable") return el("p", { class: "muted small", text: TR_STATUS[a] });
  if (a === "downloading") {
    const pct = Translate.state.progress ? ` ${Math.round(Translate.state.progress * 100)}%` : "";
    return el("p", { class: "muted small", text: `下載翻譯模型中…${pct}` });
  }
  if (a === "downloadable")
    return el("p", { class: "muted small" }, "要先下載翻譯模型（只要一次）：", el("button", { type: "button", class: "link", text: "下載", onclick: startTranslatorDownload }));
  if (zh.pending) return el("p", { class: "muted small", text: "翻譯中…" });
  return null;
}

// 詳細資料的卡圖框：同一張圖已經在畫面上就沿用，只換牌名，不然翻譯時每重畫一次就閃一下。
// 找不到卡圖的，重畫（refresh）時也沿用；使用者再點一次牌才重試
function detailFrame(box, refresh, extra, name, face, label) {
  const src = imageUrl(name, "normal", face);
  const old = [...box.querySelectorAll(".detail-frames .card-frame")].find((f) => f.dataset.src === src);
  if (!old || (old.classList.contains("failed") && !refresh)) {
    const frame = newFrame(extra);
    frame.dataset.src = src;
    loadIntoFrame(frame, name, face, label);
    return frame;
  }
  old.classList.toggle("face-up", extra === "face-up");
  old.querySelector(".frame-name").textContent = label;
  return old;
}

function showDetail(arg, box = $("#detail"), refresh = false) {
  shownDetail = { card: arg, box };
  const { card, zone } = arg;
  const info = cardInfo[card.name];
  const d = box;
  const zh = info && card.name ? Translate.detail(info) : null;
  const name = card.name ? shownName(card.name, info) : "（牌面朝下）";
  const zhType = info ? Translate.type(info, card.name) : null;
  const body = [el("div", { class: "d-head" }, el("h3", { text: name }), info ? manaCost(info.mana_cost) : null)];
  if (card.name && name !== card.name) body.push(el("div", { class: "d-en muted small", text: card.name }));
  if (arg.why) body.push(el("p", { class: "why", text: arg.why() })); // 自己打：這張手牌為什麼現在不能用
  if (zh) {
    const tags = [];
    if (zh.sources.has("official"))
      tags.push(el("span", { class: "lang-tag", title: "Scryfall 上這張牌最新的繁中印刷；印刷文字的用詞可能跟現行的英文 Oracle 不同", text: `官方繁中（${zh.set}）` }));
    if (zh.sources.has("mt")) tags.push(el("span", { class: "lang-tag mt", text: "機器翻譯" }));
    if (zh.hasEnglish || Translate.state.mt) tags.push(translateButton());
    body.push(el("div", { class: "d-lang" }, tags), translateNote(zh));
  }
  body.push(el("div", { class: "muted", text: info ? zhType || info.type_line : card.token ? "衍生物" : "沒有卡牌資料" }));
  const faces = info?.faces?.length ? info.faces : info ? [info] : [];
  faces.forEach((f, i) => {
    const z = zh?.faces[i] || {};
    if (faces.length > 1) body.push(el("div", { class: "face-name" }, el("b", { text: z.name || f.name }), " ", manaCost(f.mana_cost), el("span", { class: "muted", text: ` ${z.type_line || f.type_line}` })));
    const text = z.text || f.oracle_text;
    if (text) body.push(el("p", { class: "oracle", text }));
  });
  if (zh && faces.some((f, i) => zh.faces[i]?.text && f.oracle_text)) {
    body.push(
      el(
        "details",
        { class: "oracle-en" },
        el("summary", { class: "small", text: "英文原文（Oracle）" }),
        faces.map((f) => el("p", { class: "oracle", text: (faces.length > 1 ? `${f.name}\n` : "") + (f.oracle_text || "") })),
      ),
    );
  }
  const facts = [];
  if (card.power !== undefined) facts.push(`力量/防禦力 ${card.power}/${card.toughness}`);
  if (card.damage) facts.push(`已受 ${card.damage} 點傷害`);
  if (card.tapped) facts.push("橫置");
  if (card.sick) facts.push("召喚失調");
  if (card.counters) facts.push("指示物：" + Object.entries(card.counters).map(([k, v]) => `${k} ×${v}`).join("、"));
  facts.push(`區域：${{ battlefield: "戰場", hand: "手牌", graveyard: "墳墓場", exile: "放逐區", command: "指揮區" }[zone] || zone}`);
  body.push(el("div", { class: "facts small", text: facts.join("・") }));
  if (opts.images.checked && card.name && info) {
    const faces = info.dfc ? ["front", "back"] : ["front"];
    const up = faceOf(info, card.name);
    const frames = faces.map((face, i) => {
      return detailFrame(d, refresh, info.dfc && face === up ? "face-up" : "", info.name, face, frameLabel(info, i));
    });
    body.push(
      el("div", { class: `detail-frames n${faces.length}` }, frames),
      el("p", { class: "muted small", text: "卡圖來自 Scryfall（存在本機快取），版權屬 Wizards of the Coast 與畫家。" }),
    );
  }
  d.replaceChildren(...body.filter(Boolean));
}

function showPile(seat, zone, label) {
  if (!replay) return;
  shownDetail = { pile: [seat, zone, label] };
  const p = replay.steps[step].state.players.find((x) => x.seat === seat);
  const cards = p.zones[zone] || [];
  $("#detail").replaceChildren(
    el("h3", { text: `${LABELS[seat]} ${label}（${cards.length}）` }),
    cards.length
      ? el(
          "ol",
          { class: "pile-list" },
          cards.map((c) => {
            const li = el("li", { onclick: () => showDetail({ card: c, seat, zone }) }, el("span", { text: shownName(c.name) }), cardInfo[c.name] ? manaCost(cardInfo[c.name].mana_cost) : null);
            if (cardInfo[c.name]) attachPreview(li, cardInfo[c.name], c.name);
            return li;
          }),
        )
      : el("p", { class: "muted", text: "沒有牌" }),
  );
}

// ------------------------------------------------------------------ 牌組

let decks = [];
let deckGroups = []; // 分組：[{id, name, decks: [path]}]，存在 data/deck-groups.json，不搬動檔案
let deckPath = null; // 單副牌頁面目前的牌組；新增時是 null
let deckMode = "library"; // library（牌組庫）／view（看一副）／edit（改牌表）／new（新增）
// 單副牌頁面的分頁（cards／goldfish）。不記住：打開一副牌、存完檔都回到「組成」，
// 不然用過一次抽牌模擬，之後每副牌都直接跳到模擬，組成圖和「設為代表牌」看起來就像不見了
let deckSub = "cards";
let deckSaved = ""; // 打開時（或上次儲存後）的牌表，用來判斷有沒有沒存的改動
let newDeckGroup = ""; // 新增牌組時選的分組，儲存後才放進去
let deckAsFrom = null; // 「另存新牌組」是從哪一副來的；取消時回到那一副
let deckView = null; // 最後一次「檢查」的結果，組成圖用
let renamingGroup = null; // 正在改名的分組
let pickerSide = null; // 對打頁選牌視窗正在選哪一邊
let pickerPicked = new Set(); // 店家賽選牌視窗裡勾了哪些牌組（依勾的順序）
const DECK_MIME = "application/x-deckanvil-deck"; // 拖曳牌組卡片時帶的資料
const collapsedGroups = new Set((() => {
  try {
    return JSON.parse(store("deckanvil.collapsedGroups") || "[]");
  } catch {
    return [];
  }
})());

let deckListing = Promise.resolve(); // 最近一次讀牌組清單；選牌視窗、新增分組等它，不用等後面的卡牌資料
let decksAsked = 0; // 讀過幾次牌組清單
let decksShown = 0; // 畫面上的是第幾次讀的
let groupsRead = false; // 分組讀回來過了沒

async function fetchDecks() {
  const asked = ++decksAsked;
  // 分組還在存就先等（等的時候又改了就再等）：不然讀回來的是舊的，畫面會跳回去
  let saving;
  do {
    saving = groupSaving;
    await saving;
  } while (saving !== groupSaving);
  const edits = groupEdits;
  const [list, groups] = await Promise.all([
    api("/api/decks"),
    api("/api/deck-groups").then((r) => r.groups).catch(() => null), // 分組讀不到不擋住牌組
  ]);
  if (asked < decksShown) return; // 之後才送出的那次已經先回來了：這份是舊的，剛存的牌組可能不在裡面
  decksShown = asked;
  decks = list;
  if (!groups || edits !== groupEdits) return; // 等回應時改過分組：讀回來的是改之前的，留著畫面上的
  deckGroups = groupsConfirmed = groups;
  groupsRead = true;
}

async function loadDecks() {
  deckListing = fetchDecks();
  try {
    await deckListing;
  } catch (e) {
    $("#deck-groups").replaceChildren(el("p", { class: "err small", text: "讀不到牌組：" + e.message }));
    return;
  }
  // 對打頁的牌組：上次選的還在就沿用，不然挑能用的前兩副（只有一副就兩邊都用它）
  const mine = $("#battle-mine");
  const opp = $("#battle-opp");
  const moved = (path) => path?.replace(/^gauntlet\//, "decks/"); // 舊版記的 gauntlet/ 已經併進 decks/
  const keepMine = mine.value || moved(store("deckanvil.mine"));
  const keepOpp = opp.value || moved(store("deckanvil.opp"));
  const exists = (path) => decks.some((d) => d.path === path);
  const usable = decks.filter((d) => !d.problem && !d.error).map((d) => d.path);
  mine.value = exists(keepMine) ? keepMine : usable[0] || decks[0]?.path || "";
  opp.value = exists(keepOpp) ? keepOpp : usable.find((p) => p !== mine.value) || mine.value;
  // 跟朋友打的牌組另外記；還沒選過就先用對打頁我方的
  const friendly = $("#room-deck");
  const keepRoom = friendly.value || store(BT_SIDES.room.key);
  friendly.value = exists(keepRoom) ? keepRoom : mine.value;
  await loadCardInfo(decks.map((d) => d.cover)).catch(() => {});
  if (!renamingGroup) renderDeckList(); // 正在打分組名稱就先不重畫，不然打到一半的字會不見；改完名會重畫
  if (deckMode !== "library") renderDeckHead();
}

// 一副牌的小卡片：代表牌當封面，加上名稱、顏色、張數、檔名。牌組庫和對打頁的選牌視窗共用；
// seat 決定封面底線的顏色（選對手牌組時是紅色），onPick 沒給就是不能選（例如張數不合法，不能拿來對打）；
// draggable：牌組庫裡可以拖到別的分組；picked 不是 null 時是可以勾選的卡片（店家賽一次加入好幾副），true 是勾了
function deckCard(d, { active = false, onPick = null, tag = null, preview = true, seat = 0, draggable = false, picked = null } = {}) {
  const pick = onPick
    ? {
        role: "button",
        tabindex: 0,
        "aria-label": `${d.name}，${d.path}${tag ? `，${tag}` : ""}`,
        ...(picked === null ? {} : { "aria-pressed": String(picked) }),
        onclick: onPick,
        onkeydown: (e) => {
          if (e.key === "Enter" || e.key === " ") {
            e.preventDefault();
            onPick();
          }
        },
      }
    : {};
  const drag = draggable
    ? {
        draggable: "true",
        ondragstart: (e) => {
          e.dataTransfer.setData(DECK_MIME, d.path);
          e.dataTransfer.effectAllowed = "move";
          document.body.classList.add("dragging-deck");
        },
        ondragend: () => {
          document.body.classList.remove("dragging-deck");
          document.querySelectorAll(".dg.drop-target").forEach((s) => s.classList.remove("drop-target"));
        },
      }
    : {};
  return el(
    "div",
    { class: `dk${active ? " active" : ""}${picked ? " picked" : ""}${onPick ? "" : " blocked"}`, ...pick, ...drag },
    el("div", { class: "dk-cover" }, coverTile(d, seat, { preview })),
    el(
      "div",
      { class: "dk-body" },
      el("div", { class: "dk-name" }, el("span", { text: d.name }), d.colors ? manaCost([...d.colors].map((c) => `{${c}}`).join("")) : null),
      el("div", { class: "muted small", text: d.error ? "讀不到檔案" : `主牌 ${d.main ?? "?"}${d.side ? `・備牌 ${d.side}` : ""}${d.manual ? "・手動代表牌" : ""}` }),
      el("div", { class: "dk-path muted small", text: d.path.replace(/^decks\//, ""), title: d.path }),
      tag ? el("div", { class: "dk-tag small", text: tag }) : null,
      d.problem ? el("div", { class: "err small", text: `⚠ ${d.problem}，不能用來對打` }) : null,
      artCredit(".dk"),
    ),
  );
}

// ---------- 牌組庫：依分組列出，可以搜尋、收合、拖曳換分組

const groupOf = (path) => (path ? deckGroups.find((g) => g.decks.includes(path)) || null : null);
const deckMatches = (d, q) => !q || `${d.name}\n${d.path}`.toLowerCase().includes(q);

// 分組（照使用者排的順序）加上最後的「未分組」；每組裡的牌組依名稱排序
function groupedDecks(q = "") {
  const byPath = new Map(decks.map((d) => [d.path, d]));
  const placed = new Set();
  const sort = (list) => list.sort((a, b) => a.name.localeCompare(b.name, "zh-Hant"));
  const out = deckGroups.map((g) => {
    const list = g.decks.map((p) => byPath.get(p)).filter(Boolean);
    list.forEach((d) => placed.add(d.path));
    return { group: g, decks: sort(list.filter((d) => deckMatches(d, q))), total: list.length };
  });
  const rest = decks.filter((d) => !placed.has(d.path));
  out.push({ group: null, decks: sort(rest.filter((d) => deckMatches(d, q))), total: rest.length });
  return out;
}

function libMessage(text, cls = "ok") {
  const m = $("#lib-msg");
  m.className = `${cls} small`;
  m.textContent = text;
  m.hidden = !text;
}

function renderDeckList() {
  const q = $("#deck-search").value.trim().toLowerCase();
  const sections = groupedDecks(q);
  const found = sections.reduce((n, s) => n + s.decks.length, 0);
  $("#deck-count").textContent = decks.length ? `共 ${decks.length} 副` + (q ? `，符合 ${found} 副` : "") : "";
  $("#lib-hint").hidden = !decks.length;
  const root = $("#deck-groups");
  if (renamingGroup && document.activeElement?.matches("#deck-groups .dg-rename")) {
    // 正在打分組名稱：先不重畫，不然輸入框會被換掉，打到一半的字就不見了。打完（finish）一定會再畫一次
  } else if (!decks.length && !deckGroups.length) {
    root.replaceChildren(
      el(
        "div",
        { class: "lib-empty" },
        el("p", { text: "decks/ 裡還沒有牌組。" }),
        el("button", { type: "button", class: "primary", text: "＋ 新增牌組", onclick: () => newDeck() }),
      ),
    );
  } else {
    const shown = sections.filter((s) => (q ? s.decks.length : s.group || s.total || deckGroups.length));
    root.replaceChildren(...(shown.length ? shown.map((s, i) => groupSection(s, q, i, sections.length - 1)) : [el("p", { class: "muted", text: `沒有符合「${q}」的牌組` })]));
  }
  renderBattleDecks(); // 對打頁的牌組卡片用同一份資料，換卡圖設定、換語言時一起重畫
  if ($("#deck-picker").open) renderPicker();
}

function toolButton(text, title, onclick, disabled = false) {
  return el("button", { type: "button", class: "small-btn", text, title, "aria-label": title, onclick, disabled });
}

function groupSection({ group, decks: list, total }, q, index, groupCount) {
  const id = group?.id ?? "";
  const collapsed = !q && !!group && collapsedGroups.has(id);
  const title = group ? group.name : deckGroups.length ? "未分組" : "全部牌組";
  const sec = el("section", { class: `dg${collapsed ? " collapsed" : ""}${group ? "" : " dg-none"}`, "aria-label": title });
  const head = el("div", { class: "dg-head" });
  if (group && renamingGroup === id) {
    const input = el("input", { class: "dg-rename", value: group.name, maxlength: "40", "aria-label": "分組名稱" });
    let done = false;
    const finish = (ok) => {
      if (done) return;
      done = true;
      renamingGroup = null;
      const name = input.value.trim();
      if (ok && name && name !== group.name) saveGroups(deckGroups.map((g) => (g.id === id ? { ...g, name } : g)));
      else renderDeckList();
    };
    input.addEventListener("keydown", (e) => {
      if (e.key === "Enter") finish(true);
      if (e.key === "Escape") finish(false);
    });
    input.addEventListener("blur", () => finish(true));
    head.append(input);
    setTimeout(() => {
      input.focus();
      input.select();
    });
  } else {
    head.append(
      el(
        "button",
        {
          type: "button",
          class: "dg-toggle",
          "aria-expanded": group ? String(!collapsed) : null,
          disabled: !group || !!q,
          title: group ? (collapsed ? "展開" : "收合") : null,
          onclick: () => toggleGroup(id),
        },
        el("span", { class: "dg-caret", "aria-hidden": "true", text: group ? (collapsed ? "▸" : "▾") : "" }),
        el("span", { class: "dg-name", text: title }),
        el("span", { class: "dg-n muted", text: q ? `${list.length}／${total}` : String(total) }),
      ),
    );
    if (group) {
      head.append(
        el(
          "span",
          { class: "dg-tools" },
          toolButton("＋ 牌組", `在「${title}」新增牌組`, () => newDeck(id)),
          toolButton("改名", `把「${title}」改名`, () => {
            renamingGroup = id;
            renderDeckList();
          }),
          toolButton("↑", "往上移", () => moveGroup(id, -1), index === 0),
          toolButton("↓", "往下移", () => moveGroup(id, 1), index >= groupCount - 1),
          toolButton("刪除分組", `刪除分組「${title}」（牌組不會刪除）`, () => deleteGroup(id)),
        ),
      );
    }
  }
  sec.append(head);
  if (!collapsed) {
    const card = (d) => deckCard(d, { onPick: () => openDeck(d.path), draggable: true });
    sec.append(
      list.length
        ? el("div", { class: "dk-grid" }, ...list.map(card))
        : el("p", { class: "dg-empty muted small", text: group ? "還沒有牌組：把牌組卡片拖到這裡，或按「＋ 牌組」新增" : "全部的牌組都有分組了；拖到這裡可以移出分組" }),
    );
  }
  // 拖曳牌組卡片到這一區（收合時拖到標題列也可以）就換到這個分組
  sec.addEventListener("dragover", (e) => {
    if (!e.dataTransfer.types.includes(DECK_MIME)) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = "move";
    sec.classList.add("drop-target");
  });
  sec.addEventListener("dragleave", (e) => {
    if (!sec.contains(e.relatedTarget)) sec.classList.remove("drop-target");
  });
  sec.addEventListener("drop", (e) => {
    e.preventDefault();
    sec.classList.remove("drop-target");
    const path = e.dataTransfer.getData(DECK_MIME);
    if (path) setDeckGroup(path, group ? id : null);
  });
  return sec;
}

// 先畫上去再存；存不進去就還原成伺服器上最後存好的樣子並說明。
// 存檔排隊一個一個送，每次送最新的狀態：連續操作（改名後馬上往上移）時兩個請求同時送出，
// 伺服器可能先處理後面那個，檔案最後留下的就是舊的。
let groupsConfirmed = []; // 伺服器上確定存好的分組
let groupSaving = Promise.resolve();
let groupEdits = 0; // 改過幾次分組

function saveGroups(next) {
  groupEdits++;
  deckGroups = next;
  renderDeckList();
  if (deckMode !== "library") renderDeckHead();
  groupSaving = groupSaving.then(flushGroups);
  return groupSaving;
}

async function flushGroups() {
  const sending = deckGroups;
  if (sending === groupsConfirmed) return; // 前一次已經存到最新的了
  try {
    const saved = (await api("/api/deck-groups", { method: "PUT", body: { groups: sending } })).groups;
    libMessage("");
    if (deckGroups !== sending) return; // 存的途中又改了，排在後面的那次會存最新的
    // 伺服器存的跟畫面上一樣就不重畫：不然剛建好、正在打名稱的分組輸入框會被換掉，打到一半的字就不見了
    if (JSON.stringify(saved) === JSON.stringify(sending)) {
      groupsConfirmed = sending;
      return;
    }
    deckGroups = groupsConfirmed = saved;
  } catch (e) {
    deckGroups = groupsConfirmed;
    libMessage("分組沒有存成功：" + e.message, "err");
  }
  renderDeckList();
  if (deckMode !== "library") renderDeckHead();
}

function setDeckGroup(path, groupId) {
  if ((groupOf(path)?.id ?? null) === (groupId || null)) return Promise.resolve();
  return saveGroups(deckGroups.map((g) => ({ ...g, decks: [...g.decks.filter((p) => p !== path), ...(g.id === groupId ? [path] : [])] })));
}

async function addGroup() {
  if (!groupsRead) await deckListing.catch(() => {}); // 分組還沒讀回來就按了：先等，不然存的時候會把原本的分組蓋掉
  const names = new Set(deckGroups.map((g) => g.name));
  let name = "新分組";
  for (let i = 2; names.has(name); i++) name = `新分組 ${i}`;
  const id = `g-${Date.now().toString(36)}${Math.random().toString(36).slice(2, 6)}`;
  renamingGroup = id; // 建好就直接進入改名
  $("#deck-search").value = "";
  saveGroups([...deckGroups, { id, name, decks: [] }]);
}

function moveGroup(id, dir) {
  const i = deckGroups.findIndex((g) => g.id === id);
  const j = i + dir;
  if (i < 0 || j < 0 || j >= deckGroups.length) return;
  const next = [...deckGroups];
  [next[i], next[j]] = [next[j], next[i]];
  saveGroups(next);
}

function deleteGroup(id) {
  const g = deckGroups.find((x) => x.id === id);
  if (!g) return;
  const n = g.decks.filter((p) => decks.some((d) => d.path === p)).length;
  if (n && !confirm(`刪除分組「${g.name}」？\n裡面的 ${n} 副牌組會移到「未分組」，牌組檔案不會刪除。`)) return;
  collapsedGroups.delete(id);
  store("deckanvil.collapsedGroups", JSON.stringify([...collapsedGroups]));
  saveGroups(deckGroups.filter((x) => x.id !== id));
}

function toggleGroup(id) {
  if (collapsedGroups.has(id)) collapsedGroups.delete(id);
  else collapsedGroups.add(id);
  store("deckanvil.collapsedGroups", JSON.stringify([...collapsedGroups]));
  renderDeckList();
}

$("#deck-search").addEventListener("input", renderDeckList);
$("#group-add").addEventListener("click", addGroup);
$("#deck-new").addEventListener("click", () => newDeck());

// ---------- 單副牌頁面：看組成、抽牌模擬；按「編輯」才能改牌表

let deckTurn = 0; // 打開牌組、換畫面各加一：等回應的時候變了，表示使用者已經去看別的，晚到的回應不能再換畫面

function showDeckMode(mode) {
  deckTurn++;
  deckMode = mode;
  const lib = mode === "library";
  $("#deck-library").hidden = !lib;
  $("#deck-detail").hidden = lib;
  $("#deck-detail").dataset.mode = mode;
  $("#deck-detail").dataset.sub = deckSub;
  if (lib) renderDeckList();
  else renderDeckHead();
  window.scrollTo({ top: 0 });
}

function renderDeckHead() {
  const d = decks.find((x) => x.path === deckPath);
  const name = d?.name || deckView?.name || (deckPath || "").split("/").pop();
  $("#dd-title").textContent = deckMode === "new" ? (deckAsFrom ? "另存新牌組" : "新增牌組") : deckMode === "edit" ? `編輯：${name}` : name;
  $("#dd-path").textContent = deckPath ? deckPath.replace(/^decks\//, "") : "";
  $("#dd-path").title = deckPath || "";
  const sel = $("#dd-group");
  sel.replaceChildren(el("option", { value: "", text: "未分組" }), ...deckGroups.map((g) => el("option", { value: g.id, text: g.name })));
  sel.value = deckMode === "new" ? (deckGroups.some((g) => g.id === newDeckGroup) ? newDeckGroup : "") : groupOf(deckPath)?.id ?? "";
  $("#editor-title").textContent = deckMode === "new" && !deckAsFrom ? "貼上牌表" : "修改牌表";
  $("#deck-save").textContent = deckMode === "new" ? "儲存" : "儲存修改";
  document.querySelectorAll("#dd-tabs button").forEach((b) => b.setAttribute("aria-selected", String(b.dataset.dd === deckSub)));
}

function deckMessage(text, cls = "ok") {
  const m = $("#dd-msg");
  m.className = `${cls} small`;
  m.textContent = text;
  clearTimeout(deckMessage.timer);
  if (cls === "ok" && text) deckMessage.timer = setTimeout(() => (m.textContent = ""), 4000);
}

const encodeDeckPath = (path) => path.split("/").map(encodeURIComponent).join("/"); // 檔名有 # 或 % 時，沒編碼的網址會被截斷或解錯

async function openDeck(path) {
  const turn = ++deckTurn;
  let d;
  try {
    d = await api(`/api/decks/${encodeDeckPath(path)}`);
  } catch (e) {
    if (turn === deckTurn) libMessage(`讀不到 ${path}：${e.message}`, "err");
    return;
  }
  if (turn !== deckTurn) return; // 等的時候又點了另一副，或去新增牌組
  deckPath = path;
  deckAsFrom = null;
  deckSaved = d.text;
  $("#deck-text").value = d.text;
  $("#deck-result").replaceChildren();
  deckView = null;
  $("#dv-body").replaceChildren(el("p", { class: "muted small", text: "讀取中…" }));
  deckMessage("");
  libMessage("");
  if (typeof gfReset === "function") gfReset();
  deckSub = "cards";
  showDeckMode("view");
  checkDeck();
}

function newDeck(groupId = "") {
  if (deckMode !== "library" && !confirmDiscard()) return;
  deckPath = null;
  deckSaved = "";
  deckAsFrom = null;
  newDeckGroup = groupId || "";
  $("#deck-text").value = "";
  $("#deck-filename").value = "";
  $("#deck-result").replaceChildren();
  $("#dv-issues").replaceChildren();
  deckView = null;
  $("#dv-body").replaceChildren(el("p", { class: "muted small", text: "貼上牌表後按「檢查」，這裡會用卡圖列出牌組組成。" }));
  deckMessage("");
  showDeckMode("new");
  $("#deck-text").focus();
}

function editDeck() {
  $("#deck-result").replaceChildren();
  showDeckMode("edit");
  $("#deck-text").focus();
}

const deckDirty = () => (deckMode === "edit" || deckMode === "new") && $("#deck-text").value !== deckSaved;
const confirmDiscard = () => !deckDirty() || confirm("牌表有改動還沒儲存，要放棄這些改動嗎？");

function cancelEdit() {
  if (!confirmDiscard()) return;
  if (deckMode === "new") return deckAsFrom ? openDeck(deckAsFrom) : showDeckMode("library");
  $("#deck-text").value = deckSaved;
  $("#deck-result").replaceChildren();
  showDeckMode("view");
  checkDeck(); // 編輯時按過「檢查」的話，組成圖要換回存檔的版本
}

function backToLibrary() {
  if (!confirmDiscard()) return;
  if (deckMode === "edit") $("#deck-text").value = deckSaved;
  deckAsFrom = null;
  showDeckMode("library");
}

function resultList(title, items, cls) {
  return items.length ? el("div", { class: cls }, el("b", { text: title }), " ", items.join("、")) : null;
}

async function checkDeck() {
  const out = $("#dv-issues");
  out.replaceChildren(el("p", { class: "muted", text: "檢查中（第一次可能要向 Scryfall 下載卡牌資料）…" }));
  const text = $("#deck-text").value;
  if (!text.trim()) {
    out.replaceChildren(el("p", { class: "warn", text: "先貼上牌表" }));
    return;
  }
  try {
    // 帶上檔案路徑：牌表沒有 Name（例如 Arena 匯出只有 Deck）時，手動代表牌用檔名記錄
    const r = await api("/api/decks/check", { method: "POST", body: { text, path: deckPath } });
    if ($("#deck-text").value !== text) return; // 檢查途中又改了牌表（或換了一副），等下一次
    const ok = !r.problem && !r.unknown.length && !r.forge_missing.length;
    // replaceChildren 收到 null 會印出 "null"，沒有的項目要先濾掉
    out.replaceChildren(
      ...[
        el("p", { class: ok ? "ok" : "warn", text: `${r.name || "（沒有牌組名稱）"}：主牌 ${r.main} 張、備牌 ${r.side} 張` + (ok ? "，可以使用" : "") }),
        r.problem ? el("p", { class: "err", text: `${r.problem}，不能用來對打` }) : r.main !== 60 && r.main !== 40 ? el("p", { class: "warn", text: `注意：主牌 ${r.main} 張` }) : null,
        resultList("Scryfall 找不到：", r.unknown, "err"),
        r.tokens.length ? resultList("已略過衍生物（對局中會自己產生，不用放進牌表）：", r.tokens, "muted") : null,
        r.forge_checked ? resultList("Forge 沒有這些牌（對打會失真）：", r.forge_missing, "err") : el("p", { class: "muted", text: "找不到 Forge，略過 Forge 卡牌檢查" }),
        resultList("Forge 標記 AI 不會用（勝率會偏低）：", r.ai_weak.filter((n) => !r.ai_never_casts[n]), "warn"),
        // Forge 沒有這個效果的 AI 邏輯：不試算的 AI 整張都不會施放，等於牌組少了這幾張
        resultList("Forge 的 AI 不會施放（效果沒有 AI 邏輯，對打時等於少了這些牌）：", Object.entries(r.ai_never_casts).map(([n, apis]) => `${n}（${apis.join("、")}）`), "warn"),
      ].filter(Boolean),
    );
    await loadCardInfo(r.cards.map((c) => c.name)).catch(() => {});
    if ($("#deck-text").value !== text) return;
    deckView = r;
    renderDeckView();
  } catch (e) {
    out.replaceChildren(el("p", { class: "err", text: e.message }));
  }
}
$("#deck-check").addEventListener("click", checkDeck);
$("#deck-text").addEventListener("input", () => {
  $("#dv-stale").hidden = !deckView;
});

// 存好之後回到這副牌的頁面；groupId 有給就放進那個分組
// turn：按下儲存時的 deckTurn；等的時候已經回牌組庫或打開別副，就不要把人拉回來
async function afterSave(path, text, message, groupId, turn) {
  if (turn === deckTurn) {
    deckPath = path;
    deckAsFrom = null;
    deckSaved = text;
  }
  await loadDecks();
  if (groupId) await setDeckGroup(path, groupId);
  if (turn !== deckTurn) return libMessage(message);
  if (typeof gfReset === "function") gfReset();
  deckSub = "cards"; // 存完看改過的組成
  showDeckMode("view");
  deckMessage(message);
  checkDeck();
}

async function saveDeck(overwrite = false) {
  const out = $("#deck-result");
  const text = $("#deck-text").value;
  const editing = deckMode === "edit";
  const turn = deckTurn;
  const body = editing ? { text, path: deckPath } : { text, filename: $("#deck-filename").value || null, overwrite };
  try {
    const r = await api("/api/decks", { method: "POST", body });
    await afterSave(r.path, text, editing ? "已儲存修改" : `已${deckAsFrom ? "另存" : "儲存"}到 ${r.path}`, editing ? null : newDeckGroup, turn);
  } catch (e) {
    if (!editing && /已經存在/.test(e.message) && confirm(`${e.message}，要覆蓋嗎？`)) return saveDeck(true);
    out.replaceChildren(el("p", { class: "err", text: e.message }));
  }
}

// 另存新牌組：換到新增的畫面，牌表沿用、檔名先填好、分組跟原本一樣；原本的檔案不動
function saveDeckAs() {
  const from = deckPath;
  const nameOf = (t) => (t.match(/^\s*Name\s+(.+?)\s*$/im) || [])[1] || "";
  const text = $("#deck-text").value;
  deckAsFrom = from;
  newDeckGroup = groupOf(from)?.id ?? "";
  deckPath = null;
  $("#deck-filename").value = `${from.split("/").pop().replace(/\.[^.]+$/, "")} 改`;
  showDeckMode("new");
  $("#deck-result").replaceChildren(
    nameOf(text) && nameOf(text) === nameOf(deckSaved)
      ? el("p", { class: "warn small", text: "提醒：牌表的 Name 跟原本一樣，結果頁會分不出是哪一副，建議先把 About 裡的 Name 改掉。" })
      : "",
  );
  $("#deck-filename").focus();
  $("#deck-filename").select();
}

async function deleteDeck() {
  const d = decks.find((x) => x.path === deckPath);
  if (!d || !confirm(`把「${d.name}」（${d.path}）移到資源回收筒？\n刪錯可以從資源回收筒還原。`)) return;
  try {
    await api("/api/decks/delete", { method: "POST", body: { path: d.path } });
  } catch (e) {
    deckMessage(e.message, "err");
    return;
  }
  deckPath = null;
  showDeckMode("library");
  libMessage(`已把「${d.name}」移到資源回收筒`);
  loadDecks();
}

$("#deck-save").addEventListener("click", () => saveDeck());
$("#deck-save-as").addEventListener("click", saveDeckAs);
$("#deck-cancel").addEventListener("click", cancelEdit);
$("#dd-back").addEventListener("click", backToLibrary);
$("#dd-edit").addEventListener("click", editDeck);
$("#dd-delete").addEventListener("click", deleteDeck);
$("#dd-group").addEventListener("change", (e) => {
  if (deckMode === "new") newDeckGroup = e.target.value;
  else if (deckPath) setDeckGroup(deckPath, e.target.value || null);
});
document.querySelectorAll("#dd-tabs button").forEach((b) =>
  b.addEventListener("click", () => {
    deckSub = b.dataset.dd;
    $("#deck-detail").dataset.sub = deckSub;
    renderDeckHead();
  }),
);
// 有沒存的牌表就關分頁或重新整理：瀏覽器會先問
let appQuitting = false; // 按了「結束」而且問過了（appquit.js）：關視窗時不要再問一次
window.addEventListener("beforeunload", (e) => {
  if (deckDirty() && !appQuitting) {
    e.preventDefault();
    e.returnValue = "";
  }
});

// ---------- 牌組組成：依類別分組的卡圖，可以指定代表牌

const DECK_GROUPS = [
  ["commander", "指揮官"],
  ["creature", "生物"],
  ["planeswalker", "鵬洛客"],
  ["spell", "瞬間・巫術"],
  ["other", "結界・神器・其他"],
  ["land", "地"],
  ["unknown", "找不到的牌"],
  ["sideboard", "備牌"],
];
const FLAG_TEXT = { unknown: "Scryfall 找不到", missing: "Forge 沒有", weak: "AI 不會用" };

function deckCategory(c) {
  if (c.section === "commander" || c.section === "sideboard") return c.section;
  const info = cardInfo[c.name];
  if (!info) return "unknown";
  const t = (info.type_line || "").split(" // ")[0];
  if (/\bLand\b/.test(t) && !/Creature/.test(t)) return "land";
  if (/Creature/.test(t)) return "creature";
  if (/Planeswalker/.test(t)) return "planeswalker";
  if (/Instant|Sorcery/.test(t)) return "spell";
  return "other";
}

const frontName = (name) => (name || "").split(" // ")[0].toLowerCase();

async function setDeckCover(card) {
  const r = deckView;
  if (!r?.cover_key) return;
  try {
    await api("/api/deck-covers", { method: "PUT", body: { deck: r.cover_key, card } });
  } catch (e) {
    $("#dv-cover-msg").textContent = "沒有存成功：" + e.message;
    return;
  }
  r.manual = card;
  r.stale = false;
  r.cover = card || r.auto;
  renderDeckView();
  loadDecks(); // 右邊的封面跟著換；回放頁下次打開時也會換
}

function deckCardTile(c, canPick) {
  const info = cardInfo[c.name];
  const isCover = !!deckView.cover && c.section !== "sideboard" && frontName(c.name) === frontName(deckView.cover);
  const tile = el("div", { class: `dv-card${isCover ? " is-cover" : ""}${c.count > 1 ? ` stacked-${Math.min(c.count - 1, 3)}` : ""}` });
  if (info && opts.images.checked) {
    const frame = newFrame();
    loadIntoFrame(frame, info.name, faceOf(info, c.name), c.name);
    tile.append(frame);
  } else {
    tile.append(
      el(
        "div",
        { class: `dv-text ${colorClass(info, {})}` },
        // 格子窄，卡名、費用、類別各一行，卡名不截斷
        el("div", { class: "dv-name", text: c.name }),
        info?.mana_cost ? el("div", {}, manaCost(info.mana_cost)) : null,
        el("div", { class: "c-type", text: info ? shortType(info.type_line) : "" }),
      ),
    );
  }
  tile.append(el("span", { class: "dv-count", text: `×${c.count}` }));
  if (isCover) tile.append(el("span", { class: "dv-badge cover", text: "代表牌" }));
  if (c.flag) tile.append(el("span", { class: `dv-badge flag-${c.flag}`, text: FLAG_TEXT[c.flag] }));
  if (canPick && info && !isCover && c.section !== "sideboard") {
    tile.append(el("button", { type: "button", class: "dv-pick", text: "設為代表牌", onclick: () => setDeckCover(c.name) }));
  }
  if (info) attachPreview(tile, info, c.name);
  return tile;
}

function manaCurve(cards) {
  const bins = [0, 0, 0, 0, 0, 0, 0]; // 0～5、6 以上
  let total = 0;
  let mv = 0;
  for (const c of cards) {
    const info = cardInfo[c.name];
    const cat = deckCategory(c);
    if (!info || cat === "land" || cat === "sideboard") continue;
    const cmc = Math.round(info.cmc || 0);
    bins[Math.min(cmc, 6)] += c.count;
    total += c.count;
    mv += (info.cmc || 0) * c.count;
  }
  const peak = Math.max(1, ...bins);
  return el(
    "figure",
    { class: "dv-curve" },
    el("figcaption", { class: "muted small", text: total ? `法術力曲線（不含地）・平均 ${(mv / total).toFixed(2)}` : "法術力曲線" }),
    el(
      "div",
      { class: "dv-bars", role: "img", "aria-label": bins.map((n, i) => `${i === 6 ? "6+" : i} 費 ${n} 張`).join("，") },
      ...bins.map((n, i) =>
        el(
          "div",
          { class: "dv-bar" },
          el("span", { class: "dv-bar-n", text: n || "" }),
          el("span", { class: "dv-track" }, el("span", { class: "dv-bar-fill", style: `height:${Math.round((n / peak) * 100)}%` })),
          el("span", { class: "dv-bar-x", text: i === 6 ? "6+" : String(i) }),
        ),
      ),
    ),
  );
}

function renderDeckView() {
  const r = deckView;
  const body = $("#dv-body");
  $("#dv-stale").hidden = true;
  if (!r) return;
  const canPick = !!r.cover_key;
  const groups = new Map(DECK_GROUPS.map(([key]) => [key, []]));
  for (const c of r.cards) groups.get(deckCategory(c)).push(c);
  const byCost = (a, b) => (cardInfo[a.name]?.cmc ?? 99) - (cardInfo[b.name]?.cmc ?? 99) || a.name.localeCompare(b.name);
  const count = (list) => list.reduce((n, c) => n + c.count, 0);
  const coverInfo = r.cover ? cardInfo[r.cover] : null;
  const how = r.manual
    ? "手動指定"
    : r.cover
      ? "自動挑選：張數多、鵬洛客或生物、傳奇、費用高的優先"
      : "沒有可以當代表牌的非地牌";
  const summary = DECK_GROUPS.filter(([k]) => !["sideboard", "commander", "unknown"].includes(k) && groups.get(k).length)
    .map(([k, label]) => `${label} ${count(groups.get(k))}`)
    .join("・");
  body.replaceChildren(
    el(
      "div",
      { class: "dv-top" },
      el("div", { class: "dv-cover" }, coverTile({ cover: r.cover, colors: r.colors }, 0)),
      el(
        "div",
        { class: "dv-cover-info" },
        el("div", { class: "muted small", text: "代表牌" }),
        el("div", { class: "dv-cover-name" }, el("span", { text: r.cover || "（沒有）" }), coverInfo ? manaCost(coverInfo.mana_cost) : null),
        el("div", { class: "muted small", text: how }),
        artCredit(".dv-top"),
        r.stale ? el("div", { class: "warn small", text: "之前手動指定的牌已經不在牌表裡，改用自動挑選" }) : null,
        r.manual && r.auto !== r.manual
          ? el("button", { type: "button", class: "small-btn", text: `改回自動（${r.auto || "沒有"}）`, onclick: () => setDeckCover(null) })
          : null,
        el("div", {
          class: "muted small dv-hint",
          id: "dv-cover-msg",
          text: !canPick
            ? "牌表沒有 Name（About 段落），存檔之後才能指定代表牌。"
            : r.name
              ? "在下面的牌上按「設為代表牌」可以換。依牌組名稱記錄，回放頁用這副牌的結果也會換。"
              : "在下面的牌上按「設為代表牌」可以換。牌表沒有 Name，依檔名記錄：改了檔名或另存新檔要重新指定。",
        }),
      ),
      el("div", { class: "dv-stats" }, manaCurve(r.cards), el("div", { class: "small", text: `主牌 ${r.main}：${summary}` })),
    ),
    ...DECK_GROUPS.filter(([k]) => groups.get(k).length).map(([k, label]) =>
      el(
        "section",
        { class: `dv-group dv-${k}` },
        el("h3", {}, label, el("span", { class: "muted", text: ` ${count(groups.get(k))}` })),
        el("div", { class: "dv-grid" }, ...groups.get(k).sort(byCost).map((c) => deckCardTile(c, canPick))),
      ),
    ),
  );
}

// ------------------------------------------------------------------ 對打

let lastRun = null;
let battleOutput = [];
let battleJob = null;
let battleOptions = Promise.resolve(); // 最近一次讀駕駛、難度、風格的選單
let battleSending = Promise.resolve(); // 最近一次送出的「開始對打」

// 牌組和選單還沒讀回來就按了「開始對打」「交換」：先等，不然用的是預設值，還把記住的蓋掉
const battleReady = () => !!$("#battle-mine").value && !!$("#battle-mine-pilot").value;
const waitBattleReady = () => Promise.all([battleOptions, deckListing.catch(() => {})]);
let pilotProfiles = [];
let pilotServers = {}; // 伺服器 key → 同時跑幾局、用了幾個名額（/api/pilot/profiles 的 servers）
const MAX_LLM_GAMES = 10; // 每個同時名額最多 10 局（跟 server.MAX_LLM_GAMES 一樣）
const MAX_LLM_GAMES_CAP = 100;
// 選的 LLM 駕駛最多同時跑幾局：雙方用不同伺服器時取小的（見 pilot.slots）
function llmParallel(ids) {
  const profs = ids.map((id) => pilotProfiles.find((p) => p.id === id)).filter(Boolean);
  return profs.length ? Math.max(1, Math.min(...profs.map((p) => pilotServers[p.server]?.parallel || 1))) : 1;
}
const llmMaxGames = (ids) => Math.min(MAX_LLM_GAMES_CAP, MAX_LLM_GAMES * llmParallel(ids));
// 停點讓一局多久（決策次數跟精簡比）：docs/agent-pilot.md 第 6 節不呼叫 LLM 量的，每回合精簡 3.1、加強 4.5、完整 8.2 次。
// 一局 99% 以上的時間都在等 LLM，所以時間、費用都跟決策次數成正比。有好幾個 LLM 時照最多的那個算
const STOP_TIME_FACTOR = { minimal: [1, 1], standard: [1.5, 1.5], full: [2.5, 3] };
function stopFactor(profs) {
  let lo = 1, hi = 1;
  for (const p of profs) {
    const f = STOP_TIME_FACTOR[p?.stops] || [1, 1];
    lo = Math.max(lo, f[0]);
    hi = Math.max(hi, f[1]);
  }
  return [lo, hi];
}
// 預估時間：兩小時以內寫分鐘，再長寫小時
function minutesText(lo, hi) {
  lo = Math.round(lo);
  hi = Math.round(hi);
  if (hi <= 120) return `${lo}～${hi} 分鐘`;
  const h = (m) => Math.round(m / 6) / 10;
  return `${h(lo)}～${h(hi)} 小時`;
}
function stopNote(profs) {
  if (profs.some((p) => p?.stops === "full")) return "停點有「完整」，決策次數約為精簡的 2.5～3 倍，時間和費用也一樣（時間已經算進預估）";
  if (profs.some((p) => p?.stops === "standard")) return "停點有「加強」，決策次數約為精簡的 1.5 倍，時間和費用也一樣（時間已經算進預估）";
  return "";
}
const battleLlmProfiles = (ids) => ids.map((id) => pilotProfiles.find((p) => p.id === id)).filter(Boolean);
// Forge AI 的難度和風格（/api/forge-ai，見 forgeai.py），對打頁和店家賽共用。「快速」不試算，其他難度出手前先試算，
// seconds 是每有一方用這個難度，一局多花幾秒
const AI_FAST = "Fast";
const AI_STYLE = "Default";
let aiLevels = [{ id: AI_FAST, label: "快速", seconds: [0, 0] }];
let aiStyles = [{ id: AI_STYLE, label: "預設" }];
let aiRead = false; // 難度和風格讀回來過了沒
async function loadForgeAi() {
  try {
    const r = await api("/api/forge-ai");
    aiLevels = r.levels;
    aiStyles = r.styles;
    aiRead = true;
  } catch {
    // 讀不到就只有快速、預設
  }
}
const aiSeconds = (level) => aiLevels.find((x) => x.id === level)?.seconds || [0, 0];
// 以前難度和風格是同一個選單，值是 Forge 的設定檔名稱：換成對應的組合（以前試算一律用最強的量）
const splitOldAi = (file, searched) => ({
  level: !searched ? AI_FAST : file === "Hard" ? "Hard" : "Hardest",
  style: file === "Hard" || file === "Hardest" ? AI_STYLE : file,
});
const battlePilots = () => [$("#battle-mine-pilot").value, $("#battle-opp-pilot").value];
// 會試算的每一方，一局多花幾秒：[[少, 多], …]
const battleSearch = () => ["mine", "opp"]
  .filter((side) => $(`#battle-${side}-pilot`).value === "forge")
  .map((side) => aiSeconds($(`#battle-${side}-level`).value))
  .filter(([, hi]) => hi);
const battleLlmIds = () => battlePilots().filter((v) => v && v !== "forge" && v !== "human");
const battleHuman = () => $("#battle-mine-pilot").value === "human"; // 我方自己打

// ---------- 雙方牌組：代表牌卡片，點一下開選牌視窗（這頁只是選牌組，不顯示卡圖預覽）

const BT_SIDES = {
  mine: { input: "#battle-mine", button: "#bt-mine-deck", seat: 0, key: "deckanvil.mine", label: LABELS[0], tab: "#tab-battle" },
  opp: { input: "#battle-opp", button: "#bt-opp-deck", seat: 1, key: "deckanvil.opp", label: LABELS[1], tab: "#tab-battle" },
  room: { input: "#room-deck", button: "#rm-deck", seat: 0, key: "deckanvil.roomDeck", label: "你的", tab: "#tab-room" }, // 跟朋友打（room.js）
};

function renderBattleDecks() {
  for (const s of Object.values(BT_SIDES)) {
    const d = decks.find((x) => x.path === $(s.input).value);
    const btn = $(s.button);
    btn.classList.toggle("empty", !d);
    btn.setAttribute("aria-label", d ? `${s.label}牌組：${d.name}，按一下更換` : `選擇${s.label}牌組`);
    if (!d) {
      btn.replaceChildren(el("span", { class: "bt-empty", text: decks.length ? "＋ 選擇牌組" : "還沒有牌組，先到「牌組」頁新增" }));
      continue;
    }
    btn.replaceChildren(
      el("div", { class: "bt-cover" }, coverTile(d, s.seat, { preview: false })),
      el(
        "div",
        { class: "bt-info" },
        el("div", { class: "bt-name" }, el("span", { text: d.name }), d.colors ? manaCost([...d.colors].map((c) => `{${c}}`).join("")) : null),
        el("div", { class: "muted small", text: `主牌 ${d.main ?? "?"}${d.side ? `・備牌 ${d.side}` : ""}` }),
        el("div", { class: "bt-path muted small", text: d.path, title: d.path }), // 路徑太長只顯示一行，兩邊的框才會一樣高
        d.problem ? el("div", { class: "err small", text: `⚠ ${d.problem}，不能用來對打` }) : null,
        artCredit(".bt-deck"),
      ),
      el("span", { class: "bt-change", "aria-hidden": "true", text: "更換" }),
    );
  }
}

async function openDeckPicker(side) {
  if (!decks.length) {
    // 剛打開這一頁、清單還沒讀回來就按了：先等，不要當成沒有牌組
    await deckListing.catch(() => {});
    const tab = side === "tourney" ? "#tab-tournament" : BT_SIDES[side].tab;
    if (!$(tab).classList.contains("active") || $("#deck-picker").open) return; // 等的時候已經切走，或按了兩次
    if (!decks.length) return showTab("decks");
  }
  pickerSide = side;
  pickerPicked = new Set();
  $("#dp-title").textContent = side === "tourney" ? "加入牌組池" : `選擇${BT_SIDES[side].label}牌組`;
  $("#dp-search").value = "";
  $("#dp-batch").hidden = side !== "tourney";
  renderPicker();
  $("#deck-picker").showModal();
  ($("#dp-list .dk.active[role=button]") || $("#dp-list .dk[role=button]"))?.focus();
}

// 選牌視窗：跟牌組頁一樣依分組列出（兩邊都從 decks/ 的全部牌組挑，鏡像對戰也可以），上面可以搜尋
function renderPicker() {
  const side = pickerSide;
  const q = $("#dp-search").value.trim().toLowerCase();
  let card;
  if (side === "tourney") {
    // 店家賽：點一下是勾選，可以勾好幾副再按「加入」；已經在牌組池裡的標出來、不能勾
    const added = new Set(tnPool);
    card = (d) =>
      deckCard(d, {
        active: added.has(d.path),
        onPick: tnPickable(d) ? () => togglePickerDeck(d.path) : null,
        tag: added.has(d.path) ? "已經加入" : null,
        preview: false,
        picked: pickerPicked.has(d.path),
      });
  } else {
    const s = BT_SIDES[side];
    const current = $(s.input).value;
    const other = side === "room" ? null : $(BT_SIDES[side === "mine" ? "opp" : "mine"].input).value;
    card = (d) =>
      deckCard(d, {
        active: d.path === current,
        onPick: d.problem || d.error ? null : () => pickDeck(side, d.path),
        tag: d.path === current ? "目前選的" : d.path === other ? `${LABELS[1 - s.seat]}正在用` : null,
        preview: false,
        seat: s.seat,
      });
  }
  const sections = groupedDecks(q).filter((x) => x.decks.length);
  $("#dp-list").replaceChildren(
    ...(sections.length
      ? sections.map((x) =>
          el(
            "section",
            { class: "dp-group" },
            deckGroups.length ? el("h3", {}, x.group?.name ?? "未分組", el("span", { class: "muted", text: ` ${x.decks.length}` })) : null,
            el("div", { class: "dk-grid" }, ...x.decks.map(card)),
          ),
        )
      : [el("p", { class: "muted", text: `沒有符合「${q}」的牌組` })]),
  );
  if (side === "tourney") renderPickerBatch();
}
$("#dp-search").addEventListener("input", renderPicker);

// 店家賽選牌視窗下面那一列：勾了幾副、全選目前顯示的、加入
function tnPickable(d) {
  return !d.problem && !d.error && !tnPool.includes(d.path);
}

function pickerShown() {
  const q = $("#dp-search").value.trim().toLowerCase();
  return groupedDecks(q).flatMap((x) => x.decks).filter(tnPickable).map((d) => d.path);
}

function renderPickerBatch() {
  const n = pickerPicked.size;
  const shown = pickerShown();
  const all = shown.length > 0 && shown.every((x) => pickerPicked.has(x));
  $("#dp-count").textContent = n ? `勾了 ${n} 副` : "點牌組勾選，可以一次勾好幾副";
  $("#dp-all").textContent = all ? "取消勾選目前顯示的" : "全選目前顯示的";
  $("#dp-all").disabled = !shown.length;
  $("#dp-add").textContent = n ? `加入 ${n} 副` : "加入";
  $("#dp-add").disabled = !n;
}

function togglePickerDeck(path) {
  if (!pickerPicked.delete(path)) pickerPicked.add(path);
  const focused = document.activeElement?.closest?.("#dp-list .dk")?.getAttribute("aria-label");
  renderPicker();
  if (focused) [...document.querySelectorAll("#dp-list .dk[role=button]")].find((x) => x.getAttribute("aria-label") === focused)?.focus();
}

$("#dp-all").addEventListener("click", () => {
  const shown = pickerShown();
  if (shown.every((x) => pickerPicked.has(x))) shown.forEach((x) => pickerPicked.delete(x));
  else shown.forEach((x) => pickerPicked.add(x));
  renderPicker();
});
$("#dp-add").addEventListener("click", () => addTourneyDecks([...pickerPicked]));

function pickDeck(side, path) {
  const s = BT_SIDES[side];
  $(s.input).value = path;
  store(s.key, path);
  $("#deck-picker").close();
  renderBattleDecks();
}

$("#bt-mine-deck").addEventListener("click", () => openDeckPicker("mine"));
$("#bt-opp-deck").addEventListener("click", () => openDeckPicker("opp"));
$("#rm-deck").addEventListener("click", () => openDeckPicker("room"));
$("#dp-close").addEventListener("click", () => $("#deck-picker").close());
$("#dp-to-decks").addEventListener("click", () => {
  $("#deck-picker").close();
  showTab("decks");
  newDeck();
});
// 點視窗外面的陰影也關掉
$("#deck-picker").addEventListener("click", (e) => {
  const dlg = e.currentTarget;
  if (e.target !== dlg) return;
  const r = dlg.getBoundingClientRect();
  if (e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom) dlg.close();
});

$("#bt-swap").addEventListener("click", async () => {
  if (!battleReady()) await waitBattleReady();
  const [a, b] = [$("#battle-mine"), $("#battle-opp")];
  [a.value, b.value] = [b.value, a.value];
  if (!battleHuman()) { // 自己打的時候一定坐我方，只換牌組
    for (const what of ["pilot", "level", "style"]) {
      const [pa, pb] = [$(`#battle-mine-${what}`), $(`#battle-opp-${what}`)];
      [pa.value, pb.value] = [pb.value, pa.value];
    }
  }
  store("deckanvil.mine", a.value);
  store("deckanvil.opp", b.value);
  saveBattlePilots();
  renderBattleDecks();
  updatePilotNote();
});

// ---------- 設定 → 對打：大量對局（進階）。存在這個瀏覽器；伺服器照送來的 bulk／parallel 檢查上限

const MAX_PARALLEL = 8; // 跟 sysinfo.MAX_PARALLEL 一樣
const MIN_GAMES_PER_PROCESS = 10; // 跟 recorder.MIN_GAMES_PER_PROCESS 一樣
const bulkOn = () => store("deckanvil.bulk") === "1";
function parallelSetting() {
  const n = Number(store("deckanvil.parallel"));
  return Number.isInteger(n) && n >= 1 && n <= MAX_PARALLEL ? n : 3;
}
// 實際會開幾個 Forge：每個至少分到 10 局（見 recorder.split_games）
const forgeProcesses = (games) => (bulkOn() ? Math.max(1, Math.min(parallelSetting(), Math.floor(games / MIN_GAMES_PER_PROCESS))) : 1);

function renderBulkSettings() {
  const on = bulkOn();
  $("#opt-bulk").checked = on;
  const sel = $("#opt-parallel");
  if (!sel.options.length) {
    sel.replaceChildren(...Array.from({ length: MAX_PARALLEL }, (_, i) => el("option", { value: String(i + 1), text: `${i + 1} 個` })));
  }
  sel.value = String(parallelSetting());
  sel.disabled = !on;
  $("#sys-detect").disabled = !on || benchRunning;
  $("#bulk-opts").classList.toggle("off", !on);
  renderBenchLast();
}

// 上次實測的結果只記在這個瀏覽器（localStorage）
function renderBenchLast() {
  let last = null;
  try {
    last = JSON.parse(store("deckanvil.parallel.bench") || "null");
  } catch {
    last = null;
  }
  const p = $("#sys-bench-last");
  p.hidden = !(last && last.recommended && last.time);
  if (!p.hidden) p.textContent = `上次實測（${last.time.slice(0, 16).replace("T", " ")}）：同時 ${last.recommended} 個 Forge 最划算。`;
}

let benchJobId = null;
let benchRunning = false;
function benchRender(job) {
  const running = job.status === "running";
  $("#sys-bench").hidden = false;
  $("#sys-bench").classList.toggle("err", job.status === "error");
  $("#sys-bench-stop").hidden = !running;
  const base = job.levels[0];
  $("#sys-bench-levels").hidden = !job.levels.length;
  $("#sys-bench-levels tbody").replaceChildren(...job.levels.map((lv) => el("tr", {},
    el("td", { text: String(lv.n) }), el("td", { text: lv.games_s.toFixed(2) }),
    el("td", { text: `${(lv.steps_s / base.steps_s).toFixed(1)} 倍` }))));
  const reasons = $("#sys-bench-reasons");
  reasons.hidden = job.status !== "done";
  reasons.replaceChildren(...(job.reasons || []).map((t) => el("li", { text: t })));
  const msg = $("#sys-bench-msg");
  if (running) msg.textContent = `實測中：${job.message}（最多測到 ${job.cap} 個）`;
  else if (job.status === "done") msg.replaceChildren(el("b", { text: `已依實測設定成同時跑 ${job.recommended} 個 Forge` }));
  else if (job.status === "stopped") msg.textContent = "實測" + job.message;
  else msg.textContent = "實測失敗：" + job.message;
}

async function runBench() {
  benchRunning = true;
  renderBulkSettings();
  try {
    let job = await api("/api/system/benchmark", { method: "POST" });
    benchJobId = job.id;
    while (job.status === "running") {
      benchRender(job);
      await new Promise((r) => setTimeout(r, 700));
      job = await api(`/api/system/benchmark/${job.id}`);
    }
    if (job.status === "done") {
      store("deckanvil.parallel", String(job.recommended));
      store("deckanvil.parallel.bench", JSON.stringify({ time: job.time, recommended: job.recommended }));
      syncGames();
    }
    benchRender(job);
  } catch (e) {
    benchRender({ status: "error", message: e.message, levels: [], reasons: [] });
  } finally {
    benchJobId = null;
    benchRunning = false;
    renderBulkSettings();
  }
}
$("#sys-bench-stop").addEventListener("click", async (e) => {
  if (!benchJobId) return;
  e.currentTarget.hidden = true;
  await api(`/api/system/benchmark/${benchJobId}/cancel`, { method: "POST" }).catch(() => {});
});

$("#opt-bulk").addEventListener("change", (e) => {
  store("deckanvil.bulk", e.currentTarget.checked ? "1" : "0");
  renderBulkSettings();
  updatePilotNote();
});
$("#opt-parallel").addEventListener("change", (e) => {
  store("deckanvil.parallel", e.currentTarget.value);
  syncGames();
});
// 讀電腦配置前先問：按「同意並讀取」才呼叫 API
$("#sys-detect").addEventListener("click", () => {
  $("#sysc-bench").checked = false;
  $("#sys-consent").showModal();
  $("#sysc-cancel").focus();
});
$("#sysc-cancel").addEventListener("click", () => $("#sys-consent").close());
$("#sysc-ok").addEventListener("click", async () => {
  $("#sys-consent").close();
  const bench = $("#sysc-bench").checked;
  $("#sys-bench").hidden = true;
  const box = $("#sys-result");
  box.hidden = false;
  box.classList.remove("err");
  box.textContent = "讀取中…";
  try {
    const r = await api("/api/system/resources");
    store("deckanvil.parallel", String(r.recommended));
    renderBulkSettings();
    syncGames();
    const gb = (b) => (b === null || b === undefined ? "讀不到" : `${(b / 2 ** 30).toFixed(1)} GB`);
    box.replaceChildren(
      el("b", { text: `已設定成同時跑 ${r.recommended} 個 Forge` }),
      el("div", { class: "muted", text: `CPU ${r.physical_cores ? `${r.physical_cores} 個實體核心、` : ""}${r.cpus} 個邏輯處理器・記憶體 ${gb(r.memory_total)}（目前可用 ${gb(r.memory_available)}）・每個 Forge 的上限 ${gb(r.forge_xmx)}` }),
      el("ul", {}, ...r.reasons.map((t) => el("li", { text: t }))),
      el("div", { class: "muted", text: "可用記憶體會隨開著的程式變動：要邊跑邊做別的事，可以自己再調低。" }),
    );
    if (bench) runBench();
  } catch (e) {
    box.classList.add("err");
    box.textContent = "讀取失敗：" + e.message;
  }
});
renderBulkSettings();

// 設定 → 對打：每台 LLM 伺服器同時跑幾局、現在用了幾個名額（唯讀，改要到 LLM 駕駛分頁）
const holdersText = (holders) => Object.entries(holders || {}).map(([who, n]) => `${who} ${n} 個`).join("、");
async function renderLlmSlots() {
  const ul = $("#llm-slots");
  let list;
  try {
    list = await api("/api/pilot/servers");
  } catch (e) {
    ul.replaceChildren(el("li", { class: "empty", text: "讀不到：" + e.message }));
    return;
  }
  ul.replaceChildren(
    ...(list.length ? list.map((s) => el("li", { "data-key": s.key },
      el("span", { class: "label", text: s.label }),
      el("span", {}, `同時 ${s.parallel} 局`,
        s.used ? el("span", { class: "used", text: `，使用中 ${s.used}（${holdersText(s.holders)}）` }) : "，目前沒有在用"),
    )) : [el("li", { class: "empty", text: "還沒有 LLM 駕駛。" })]),
  );
}
$("#llm-slots-edit").addEventListener("click", () => showSettings("pilot"));

// ---------- 局數：常用的幾個按鈕＋自訂欄位；最多 50 局，打開大量對局 1000 局；LLM 駕駛最多 10 局

function syncGames() {
  const input = $("#battle-games");
  const n = Number(input.value);
  const max = Number(input.max);
  for (const b of document.querySelectorAll(".bt-chips button")) {
    const g = Number(b.dataset.games);
    b.setAttribute("aria-pressed", String(g === n));
    b.disabled = g > max;
    b.hidden = g > 50 && g > max; // 100／500／1000 只在大量對局時出現
  }
  const llm = battleLlmIds();
  const k = Math.max(1, n || 0);
  let text = `${k} 局，Forge AI 每局約 1～3 秒`;
  if (battleHuman()) text = "一次打一局";
  else if (llm.length) {
    // 同時跑 par 局，分成 rounds 輪，每輪 10～20 分鐘（一方 LLM、精簡停點；加強、完整照決策次數乘上去，
    // 兩邊都是 LLM 時決策多一倍、兩邊輪流問，時間再乘 2）
    const par = Math.min(llmParallel(llm), k);
    const rounds = Math.ceil(k / par);
    const [flo, fhi] = stopFactor(battleLlmProfiles(llm));
    const seats = llm.length;
    text = `${k} 局，預估 ${minutesText(rounds * 10 * flo * seats, rounds * 20 * fhi * seats)}` + (par > 1 ? `（同時跑 ${par} 局）` : "");
  }
  else if (k > 20 || battleSearch().length) {
    // 每局 1～3 秒（會試算的那方另外加），加上每個 Forge 載入卡牌資料的時間
    const procs = forgeProcesses(k);
    const [slo, shi] = battleSearch().reduce(([a, b], [lo, hi]) => [a + lo, b + hi], [0, 0]);
    const lo = Math.max(1, Math.round((k * (1 + slo) / procs + 15) / 60));
    const hi = Math.max(lo, Math.ceil((k * (3 + shi) / procs + 20) / 60));
    text = `${k} 局，預估 ${lo === hi ? lo : `${lo}～${hi}`} 分鐘` + (procs > 1 ? `（同時跑 ${procs} 個 Forge）` : "");
  }
  $("#bt-estimate").textContent = text;
}

$("#bt-adv-toggle").addEventListener("click", (e) => {
  const open = e.currentTarget.getAttribute("aria-expanded") !== "true";
  e.currentTarget.setAttribute("aria-expanded", String(open));
  $("#bt-adv").hidden = !open;
});

for (const b of document.querySelectorAll(".bt-chips button")) {
  b.addEventListener("click", () => {
    const input = $("#battle-games");
    input.value = b.dataset.games;
    input.dataset.touched = "1";
    syncGames();
  });
}

function saveBattlePilots() {
  for (const side of ["mine", "opp"]) {
    store(`deckanvil.${side}Pilot`, $(`#battle-${side}-pilot`).value || "forge");
    store(`deckanvil.${side}Level`, $(`#battle-${side}-level`).value || AI_FAST);
    store(`deckanvil.${side}Style`, $(`#battle-${side}-style`).value || AI_STYLE);
  }
}

// 重畫選單，保留選的；選的已經沒有了（例如換了 Forge 版本）就回到預設
function fillAiSelect(sel, items, keep, fallback) {
  sel.replaceChildren(...items.map((x) => el("option", { value: x.id, text: x.label })));
  sel.value = items.some((x) => x.id === keep) ? keep : fallback;
}

async function loadPilotOptions() {
  try {
    const [data] = await Promise.all([api("/api/pilot/profiles"), loadForgeAi()]);
    pilotProfiles = data.profiles;
    pilotServers = data.servers || {};
  } catch {
    pilotProfiles = [];
    pilotServers = {};
  }
  for (const side of ["mine", "opp"]) {
    const key = `deckanvil.${side}`;
    const old = store(`${key}Pilot`);
    if (old?.startsWith("forge:")) {
      const ai = splitOldAi(old.slice("forge:".length), true);
      store(`${key}Pilot`, "forge");
      store(`${key}Level`, ai.level);
      store(`${key}Style`, ai.style);
    }
    const [level, style] = [$(`#battle-${side}-level`), $(`#battle-${side}-style`)];
    fillAiSelect(level, aiLevels, level.value || store(`${key}Level`), AI_FAST);
    fillAiSelect(style, aiStyles, style.value || store(`${key}Style`), AI_STYLE);
    const sel = $(`#battle-${side}-pilot`);
    const keep = sel.value || store(`${key}Pilot`) || "forge";
    sel.replaceChildren(
      el("option", { value: "forge", text: "Forge AI" }),
      ...(side === "mine" ? [el("option", { value: "human", text: HUMAN_LABEL })] : []),
      ...(pilotProfiles.length ? [el("optgroup", { label: "LLM" },
        ...pilotProfiles.map((p) => el("option", { value: p.id, text: `LLM：${p.name}（${p.model}）` })))] : []),
    );
    sel.value = [...sel.options].some((o) => o.value === keep) ? keep : "forge";
  }
  updatePilotNote();
}

function updatePilotNote() {
  const human = battleHuman();
  const opp = $("#battle-opp-pilot");
  for (const o of opp.options) o.disabled = human && o.value !== "forge";
  if (human) opp.value = "forge";
  // 難度和風格只有 Forge AI 用得到；只藏起來，換回 Forge AI 時還是原本選的
  for (const side of ["mine", "opp"]) $(`#battle-${side}-ai`).hidden = $(`#battle-${side}-pilot`).value !== "forge";
  const search = battleSearch();
  const llm = battleLlmIds();
  const note = $("#battle-pilot-note");
  const games = $("#battle-games");
  if (human) {
    if (games.max !== "1") games.dataset.before = games.value; // 換回 AI 時還原原本的局數
    games.max = 1;
    games.value = 1;
    syncGames();
    note.hidden = false;
    note.textContent = "按「開始對打」就進牌桌，由你在網頁上打我方的牌，對手是 " +
      (search.length ? `Forge AI（難度：${$("#battle-opp-level").selectedOptions[0].text}），它試算的時候要等幾秒。` : "Forge AI。") +
      "打完一樣會存成回放。";
    return;
  }
  if (games.dataset.before) {
    games.value = games.dataset.before;
    delete games.dataset.before;
  }
  const llmMax = llmMaxGames(llm);
  games.max = llm.length ? llmMax : bulkOn() ? 1000 : 50;
  if (Number(games.value) > Number(games.max)) games.value = games.max;
  if (llm.length && Number(games.value) > 3 && !games.dataset.touched) games.value = 1;
  syncGames();
  const [slo, shi] = search.reduce(([a, b], [lo, hi]) => [a + lo, b + hi], [0, 0]);
  const levelNote = search.length
    ? `難度不是「快速」的 Forge AI 會先把幾種打法各試打幾次再決定，每局多花約 ${slo}～${shi} 秒；` +
      "試算有時間限制，所以同一個種子重跑不一定一樣。"
    : "";
  if (!llm.length && levelNote) {
    note.hidden = false;
    note.textContent = levelNote;
    return;
  }
  if (!llm.length) {
    // 還沒有任何 LLM 駕駛時提示去哪裡新增
    note.hidden = pilotProfiles.length > 0;
    note.replaceChildren("想讓 LLM 來打？先到",
      el("button", { type: "button", class: "link", text: "設定 → LLM 駕駛", onclick: () => showTab("settings", "pilot") }),
      "新增駕駛，之後就能在「駕駛」選單選它。");
    return;
  }
  note.hidden = false;
  const profs = battleLlmProfiles(llm);
  const [flo, fhi] = stopFactor(profs);
  const claude = profs.some((p) => p.backend === "claude");
  const seats = llm.length; // 兩邊都是 LLM：每局要問的決策多一倍，兩邊輪流問，時間加倍
  const par = llmParallel(llm);
  note.textContent =
    `LLM 駕駛一局大約 ${minutesText(10 * flo * seats, 20 * fhi * seats)}（每次決策幾秒到一分鐘），` +
    (par > 1 ? `同時跑 ${par} 局，一次最多 ${llmMax} 局（每個同時名額 ${MAX_LLM_GAMES} 局）` : `一次最多 ${llmMax} 局`) +
    "，可以隨時按「停止」。" +
    (par === 1 ? "要同時跑好幾局，到「設定 → LLM 駕駛」調「同時跑幾局」。" : "") +
    (claude ? "Claude API 按用量計費，Sonnet 5.5 每一方一局約 $1。" : "") + paidNote(profs) +
    (seats === 2 ? "兩邊都是 LLM，每局要問的決策多一倍、兩邊輪流問，時間加倍（已經算進預估）。" : "") +
    (stopNote(profs) ? stopNote(profs) + "。" : "") + levelNote;
}

for (const side of ["mine", "opp"])
  for (const what of ["pilot", "level"]) $(`#battle-${side}-${what}`).addEventListener("change", updatePilotNote);
$("#battle-games").addEventListener("input", (e) => {
  e.currentTarget.dataset.touched = "1";
  syncGames();
});

$("#battle-cancel").addEventListener("click", async () => {
  if (!battleJob) return;
  $("#battle-cancel").disabled = true;
  try {
    await api(`/api/jobs/${battleJob}/cancel`, { method: "POST" });
  } catch (e) {
    $("#battle-msg").textContent = "停止失敗：" + e.message;
  }
});

const KIND_LABELS = { priority: "動作", mulligan: "調度", tuck: "放牌庫底", attack: "攻擊", block: "阻擋", search: "檢索", discard: "棄牌", sacrifice: "犧牲", scry: "占卜", trigger: "可選效果", "surveil": "刺探", "trigger_choices": "觸發模式與目標", "effect": "效果選牌", "order": "排序", "effect_options": "效果選項", "trigger_order": "觸發排序", "combat_damage": "戰鬥傷害" };
const STATUS_LABELS = { retry: "引擎拒絕，重問", fallback: "兩次都不合法，交給 Forge AI", delegated: "交給 Forge AI" };

function renderDecisions(list, pilots = ["", ""]) {
  const box = $("#battle-decisions");
  box.hidden = !list.length;
  const ol = $("#battle-decision-list");
  const atBottom = ol.scrollTop + ol.clientHeight >= ol.scrollHeight - 4;
  ol.replaceChildren(
    ...list.map((d) => {
      const bad = d.status && d.status !== "ok";
      const meta = [`${d.seconds} 秒`, d.cost ? `$${d.cost.toFixed(4)}` : null, bad ? STATUS_LABELS[d.status] || d.status : null, d.error && bad ? d.error : null]
        .filter(Boolean)
        .join("・");
      return el(
        "li",
        { class: `${seatClass(d.seat)}${bad ? " bad" : ""}`, title: pilots[d.seat] || "" },
        el("span", { class: "when", text: `${LABELS[d.seat]}・第 ${d.game + 1} 局 T${d.turn ?? 0}・${KIND_LABELS[d.kind] || d.kind}` }),
        el("span", { class: "choice", text: d.choice }),
        el("span", { class: "meta", text: meta }),
        d.reason ? el("span", { class: "reason", text: d.reason }) : null,
      );
    }),
  );
  if (atBottom) ol.scrollTop = ol.scrollHeight;
}

// LLM 中途不能用（例如額度用完）、都由 Forge AI 代打時，進度下面一直寫著；打完改寫在完成訊息的 ⚠ 後面
function showAbsent(box, job) {
  const lines = job.status === "running" ? job.absent || [] : [];
  box.hidden = !lines.length;
  const text = lines.map((l) => "⚠ " + l).join("\n");
  if (box.textContent !== text) box.textContent = text;
}

function renderBattleOutput() {
  const showAll = $("#battle-show-all").checked;
  const shown = showAll ? battleOutput : battleOutput.filter((line) => !LogText.isForgeNoise(line));
  const hidden = battleOutput.length - shown.length;
  $("#battle-hidden").textContent = !showAll && hidden ? `（已隱藏 ${hidden} 行 Forge 啟動訊息）` : "";
  const pre = $("#battle-output");
  const atBottom = pre.scrollTop + pre.clientHeight >= pre.scrollHeight - 4;
  pre.textContent = shown.join("\n");
  if (atBottom) pre.scrollTop = pre.scrollHeight;
  return shown;
}

$("#battle-show-all").addEventListener("change", renderBattleOutput);
$("#battle-copy").addEventListener("click", (e) =>
  copyText([$("#battle-msg").textContent, "", ...renderBattleOutput()].join("\n"), e.currentTarget),
);

$("#battle-start").addEventListener("click", async () => {
  if (Play.active()) return battleSay("你正在「跟朋友打」頁打一局，打完再開始");
  $("#battle-start").disabled = true;
  if (!battleReady()) await waitBattleReady();
  const mine = $("#battle-mine").value;
  const opponent = $("#battle-opp").value;
  store("deckanvil.mine", mine);
  store("deckanvil.opp", opponent);
  const games = Number($("#battle-games").value) || 5;
  const seedText = $("#battle-seed").value.trim();
  $("#battle-msg").classList.remove("muted");
  $("#battle-msg").textContent = "送出中…";
  $("#battle-status").classList.remove("idle");
  $("#battle-view").hidden = true;
  $("#battle-analysis").hidden = true;
  battleOutput = [];
  renderBattleOutput();
  $("#battle-bar").style.width = "0%";
  let job;
  try {
    const side = (s) => ({
      [`${s}_pilot`]: $(`#battle-${s}-pilot`).value || "forge",
      [`${s}_level`]: $(`#battle-${s}-level`).value || AI_FAST,
      [`${s}_style`]: $(`#battle-${s}-style`).value || AI_STYLE,
    });
    saveBattlePilots();
    battleSending = api("/api/battles", {
      method: "POST",
      body: { mine, opponent, games, seed: seedText ? Number(seedText) : null, ...side("mine"), ...side("opp"),
              bulk: bulkOn(), parallel: parallelSetting() },
    });
    job = await battleSending;
  } catch (e) {
    $("#battle-msg").textContent = "失敗：" + e.message;
    $("#battle-start").disabled = false;
    return;
  }
  if (job.human) return Play.start(job);
  await followBattle(job);
});

function battleSay(text) {
  $("#battle-msg").classList.remove("muted");
  $("#battle-msg").textContent = text;
}

// 重新整理頁面後，接回伺服器上還在跑的對打：不然 LLM 對局停不掉，再開新的也會被擋。跟朋友打的在 resumeRoom 接
async function resumeBattle() {
  if (battleJob || Play.active()) return;
  let running;
  try {
    running = (await api("/api/jobs")).filter((j) => j.status === "running");
  } catch {
    return; // 更新前啟動的伺服器沒有這個 API
  }
  // 讀的時候剛好按了「開始對打」：清單裡可能就是那一場，等它送完、自己接手，不要跟兩次
  await battleSending.catch(() => {});
  if (battleJob || Play.active()) return;
  if (running.some((j) => j.friend)) return battleSay("你正在跟朋友打，到「跟朋友打」頁接回去");
  const mine = running.find((j) => j.human);
  if (mine) return Play.start(mine);
  if (!running.length) return;
  battleSay("接回進行中的對打…");
  $("#battle-view").hidden = true;
  $("#battle-analysis").hidden = true;
  battleOutput = [];
  try {
    await followBattle(await api(`/api/jobs/${running[0].id}`));
  } catch (e) {
    $("#battle-msg").textContent = "接不回進行中的對打：" + e.message;
  }
}

// 打開「跟朋友打」時：重新整理之前有一局就接回去。房主的在伺服器上，朋友的記在這個分頁
async function resumeRoom() {
  if (Room.active() || Play.active()) return;
  let jobs;
  try {
    jobs = await api("/api/jobs");
  } catch {
    return;
  }
  if (Room.active() || Play.active()) return; // 讀的時候按了開房間或加入
  const job = jobs.find((j) => j.friend && j.status === "running");
  if (job) Room.resume(job);
  else await Room.rejoin();
}

async function followBattle(job) {
  battleJob = job.id;
  $("#battle-status").classList.remove("idle"); // 開始過才顯示進度條和 log 工具
  $("#battle-start").disabled = true;
  $("#battle-cancel").hidden = false;
  $("#battle-cancel").disabled = false;
  renderDecisions([]);
  try {
    while (job.status === "running") {
      const [w, l, d] = job.wins;
      $("#battle-msg").textContent = `${job.done} / ${job.total} 局　我方 ${w} 勝、對手 ${l} 勝${d ? `、平手 ${d}` : ""}　${job.message}${job.note ? `（${job.note}）` : ""}`;
      $("#battle-bar").style.width = `${(100 * job.done) / job.total}%`;
      battleOutput = job.output;
      renderBattleOutput();
      if (job.llm) renderDecisions(job.decisions, job.pilots);
      showAbsent($("#battle-absent"), job);
      await new Promise((r) => setTimeout(r, job.llm ? 2000 : 1000));
      job = await api(`/api/jobs/${job.id}`);
    }
    if (job.llm) renderDecisions(job.decisions, job.pilots);
    showAbsent($("#battle-absent"), job);
    $("#battle-bar").style.width = "100%";
    const [w, l, d] = job.wins;
    // 按了停止：伺服器的訊息是「已停止，保留 N 局」，不能寫成「完成」；一局都還沒打完就沒有結果可以看
    const stopped = job.message.startsWith("已停止");
    $("#battle-msg").textContent =
      job.status !== "done" ? `失敗：${job.message}`
      : !job.run_id ? job.message
      : `${stopped ? job.message : "完成"}：我方 ${w} 勝、對手 ${l} 勝${d ? `、平手 ${d}` : ""}（${job.run_id}，亂數種子 ${job.seed}；${job.pilots.some(forgePilotSearches) ? "有 Forge AI 會試算，同一個種子重跑不一定一樣" : "填同一個種子可重跑出相同結果"}）${job.warning ? `　⚠ ${job.warning}` : ""}`;
    battleOutput = job.output;
    renderBattleOutput();
    if (job.status === "done" && job.run_id) {
      lastRun = job.run_id;
      $("#battle-view").hidden = false;
      // 打完伺服器已經自動跑好基本數據分析
      $("#battle-analysis").hidden = job.analysis !== "ready";
      if (job.analysis && job.analysis !== "ready") $("#battle-msg").textContent += `　（${job.analysis}）`;
    }
  } catch (e) {
    $("#battle-msg").textContent = "失敗：" + e.message;
  } finally {
    $("#battle-start").disabled = false;
    $("#battle-cancel").hidden = true;
    battleJob = null;
  }
}

// 到結果頁、進這次對打的結果；showTab 也會讀一次清單，這裡要等讀完才能進結果
function showBattleRun(view) {
  document.querySelectorAll(".tabs button").forEach((b) => b.setAttribute("aria-selected", b.dataset.tab === "replay"));
  document.querySelectorAll(".tab").forEach((s) => s.classList.toggle("active", s.id === "tab-replay"));
  return loadRuns(lastRun, view);
}

$("#battle-analysis").addEventListener("click", () => showBattleRun("analysis"));

$("#battle-view").addEventListener("click", async () => {
  await showBattleRun("replay");
  const run = runs.find((r) => r.id === lastRun);
  if (runId === lastRun && run?.games?.length) openGame(run.id, run.games[0].id);
});

// ------------------------------------------------------------------ 店家賽

// 跟 tournament.MTR_TABLE 一樣（到 64 人）：[人數上限, 瑞士輪數, 決賽圈人數]；0 輪＝全部人直接單淘汰
const TN_MTR = [[8, 0, 0], [16, 5, 4], [32, 5, 8], [64, 6, 8]];
const TN_MIN = 5;
const TN_MAX = 64;
const TN_MAX_EVENTS = 100;
const TN_DEFAULT_PLAYERS = 8;
// 結果裡的難度和風格名稱（跟 forgeai.py 一樣）：選單用的清單從伺服器讀，這裡給結果頁用。
// 以前的店家賽把困難、最難也當成風格存，所以留著
const TN_STYLE_LABELS = { Default: "預設", Cautious: "謹慎", Reckless: "莽撞", Experimental: "實驗", Hard: "困難", Hardest: "最難" };
const TN_LEVEL_LABELS = { Fast: "快速", Normal: "普通", Hard: "困難", Hardest: "最難" };
const tnAiLabel = (id) => TN_STYLE_LABELS[id] || id;
// LLM 駕駛（設定 → LLM 駕駛）：任何參賽者都可以選，跟 Forge AI 的風格放在同一個選單（值是 llm:<駕駛 id>）
let tnPilots = [];
let tnPilotServers = {};
const TN_LLM = "llm:";
const tnPilotOf = (p) => (p.pilot ? tnPilots.find((x) => x.id === p.pilot) || null : null);
// 結果頁的風格欄：有人會試算時每個人都寫出難度，LLM 參賽者寫駕駛名稱
const tnHasLevel = (d) => d.entrants.some((e) => e.level && e.level !== AI_FAST);
const tnWho = (d, e) => (e.pilot ? `LLM：${e.pilot.name}`
  : (tnHasLevel(d) ? `${TN_LEVEL_LABELS[e.level] || e.level}・` : "") + tnAiLabel(e.ai));

const tnClampCount = (n) => Math.max(1, Math.min(TN_MAX, Math.floor(Number(n)) || 1));

// 設定：牌組池（可能出現的牌組）和參賽者（每人一副牌、一種難度和風格，第一個是「我」），記在這個瀏覽器
const tnNewPlayer = (deck, level = AI_FAST) => ({ deck, ai: AI_STYLE, level, pilot: null });
function loadTnSetup() {
  const read = (key) => {
    try {
      return JSON.parse(store(key) || "null");
    } catch {
      return null;
    }
  };
  let pool = read("deckanvil.tourney.pool");
  let lineup = read("deckanvil.tourney.lineup");
  if (!Array.isArray(pool) || !Array.isArray(lineup)) {
    // 舊版的設定（每副牌組設人數、標出哪一副是我）：牌組進牌組池，人數展開成一個一個人，我用的那副排第一
    const old = read("deckanvil.tourney.entries");
    const entries = Array.isArray(old) ? old.filter((e) => e && typeof e.deck === "string") : [];
    const me = store("deckanvil.tourney.me") || entries[0]?.deck;
    pool = entries.map((e) => e.deck);
    const people = entries.flatMap((e) => Array.from({ length: tnClampCount(e.count) }, () => e.deck));
    const k = people.indexOf(me);
    if (k > 0) people.unshift(...people.splice(k, 1));
    lineup = people.slice(0, TN_MAX).map((deck) => tnNewPlayer(deck));
    if (!lineup.length) lineup = Array.from({ length: TN_DEFAULT_PLAYERS }, () => tnNewPlayer(null));
    if (old) {
      store("deckanvil.tourney.pool", JSON.stringify(pool));
      store("deckanvil.tourney.lineup", JSON.stringify(lineup));
      try {
        for (const k of ["deckanvil.tourney.entries", "deckanvil.tourney.me"]) localStorage.removeItem(k);
      } catch {
        // 存不了就算了，下次再搬一次
      }
    }
  }
  pool = [...new Set(pool.filter((x) => typeof x === "string"))];
  lineup = lineup
    .filter((p) => p && typeof p === "object")
    .slice(0, TN_MAX)
    .map((p) => {
      let ai = typeof p.ai === "string" && p.ai ? p.ai : AI_STYLE;
      let level = p.level;
      // 以前每個人只有風格（含困難、最難），試算是整場一個「先試算」開關
      if (typeof level !== "string" || !level) ({ level, style: ai } = splitOldAi(ai, store("deckanvil.tourney.search") === "1"));
      return {
        deck: typeof p.deck === "string" && pool.includes(p.deck) ? p.deck : null,
        ai,
        level,
        pilot: typeof p.pilot === "string" && p.pilot ? p.pilot : null,
      };
    });
  if (!lineup.length) lineup = [tnNewPlayer(null)];
  return [pool, lineup];
}
let [tnPool, tnLineup] = loadTnSetup();
let tnAuto = store("deckanvil.tourney.auto") !== "0"; // 輪數和決賽圈照 MTR 建議
let tnJob = null; // 正在跟的工作
let tnDetailId = null; // 正在看哪一次店家賽的結果
let tnDetail = null;
let tnEvent = 0; // 結果頁選的第幾屆
let tnRound = null; // 結果頁選的輪：s1…（瑞士）、p1…（決賽圈）
let tnRefresh = null; // 還在打的店家賽：結果頁定時重讀

const tnPct = (x) => (x === null || x === undefined ? "—" : `${Math.round(x * 100)}%`);
const tnPct1 = (x) => `${(x * 100).toFixed(1)}%`;
const tnPlayers = () => tnLineup.length;
const tnMatches = (n, rounds, cut) => rounds * Math.floor(n / 2) + Math.max(0, cut - 1); // 跟 tournament.expected_matches 一樣
const tnShape = (c) => (c.swiss_rounds ? `瑞士 ${c.swiss_rounds} 輪${c.top_cut ? `・前 ${c.top_cut} 名進決賽圈` : ""}` : "全部人單淘汰");

function tnRecommended(n) {
  for (const [limit, rounds, cut] of TN_MTR) if (n <= limit) return rounds ? [rounds, cut] : [0, n];
  return [6, 8];
}

// 跟 tournament.structure_problem 一樣（伺服器也會檢查）
function tnProblem(n, rounds, cut) {
  if (n < TN_MIN || n > TN_MAX) return `參賽人數要在 ${TN_MIN}～${TN_MAX} 人之間（現在 ${n} 人）`;
  if (!Number.isInteger(rounds) || rounds < 0 || rounds > 15) return "瑞士輪數要在 0～15 輪之間";
  if (rounds === 0) return n > 8 ? "不打瑞士輪（全部人單淘汰）最多 8 人" : null;
  if (cut > n) return `決賽圈 ${cut} 人比參賽人數多`;
  return null;
}

function saveTnSetup() {
  store("deckanvil.tourney.pool", JSON.stringify(tnPool));
  store("deckanvil.tourney.lineup", JSON.stringify(tnLineup));
  store("deckanvil.tourney.auto", tnAuto ? "1" : "0");
}

async function showTournament() {
  await loadDecks();
  await loadForgeAi();
  try {
    const r = await api("/api/pilot/profiles");
    tnPilots = r.profiles || [];
    tnPilotServers = r.servers || {};
  } catch {
    tnPilots = []; // 讀不到就只能選 Forge AI（選了駕駛的人會顯示「找不到的駕駛」）
  }
  renderTnSetup();
  if (tnDetailId) openTournament(tnDetailId, { keep: true });
  else if (!tnOpening) showTnHome(); // 已經點了歷史裡的一次、還在讀：不要回到列表
  resumeTourney();
}

function showTnHome() {
  tnOpening = null;
  tnDetailId = null;
  clearTimeout(tnRefresh);
  $("#tn-home").hidden = false;
  $("#tn-detail").hidden = true;
  loadTnHistory();
}

// ---------- 設定：牌組池、參賽者（牌組、風格、難度）、輪數、屆數、換備牌

const tnUsable = (path) => {
  const d = decks.find((x) => x.path === path);
  return d && !d.problem && !d.error;
};
const tnPick = (list) => list[Math.floor(Math.random() * list.length)];

function renderTnSetup() {
  const byPath = new Map(decks.map((d) => [d.path, d]));
  const used = new Map(tnPool.map((x) => [x, tnLineup.filter((p) => p.deck === x).length]));
  const rows = tnPool.map((path, i) => {
    const d = byPath.get(path);
    const name = d?.name || path;
    const note = !d ? "找不到這副牌組（被刪掉或改名了）" : d.problem ? `⚠ ${d.problem}，不能用` : path.replace(/^decks\//, "");
    return el(
      "tr",
      { "data-deck": path },
      el("td", {}, el("div", { class: "tn-deck" }, d ? coverTile(d, 0, { preview: false }) : null, el("div", {}, el("div", { class: "tn-deck-name", text: name }), el("div", { class: `small ${!d || d.problem ? "err" : "muted"}`, text: note })))),
      el("td", { class: "num tn-used", text: `${used.get(path)} 人` }),
      el("td", { class: "num" }, el("button", { type: "button", class: "small-btn", text: "移除", "aria-label": `移除 ${name}`, onclick: () => removeTourneyDeck(i) })),
    );
  });
  $("#tn-pool").replaceChildren(
    ...(rows.length ? rows : [el("tr", {}, el("td", { colspan: 3, class: "tn-empty", text: "牌組池是空的。按「＋ 加入牌組」挑這次店家可能出現的牌組。" }))]),
  );
  $("#tn-pool-credit").replaceChildren(artCredit("#tn-pool", { names: true }) || "");
  renderTnLineup();
}

function renderTnLineup() {
  const byPath = new Map(decks.map((d) => [d.path, d]));
  const deckOptions = tnPool.map((path) => [path, byPath.get(path)?.name || path]);
  const rows = tnLineup.map((p, k) => {
    const who = k === 0 ? "我" : `玩家 ${k + 1}`;
    const deck = el("select", { class: p.deck ? null : "missing", "aria-label": `${who}的牌組` },
      ...(p.deck ? [] : [el("option", { value: "", text: "（還沒選）" })]),
      ...deckOptions.map(([v, t]) => el("option", { value: v, text: t })));
    deck.value = p.deck || "";
    deck.addEventListener("change", () => {
      p.deck = deck.value || null;
      saveTnSetup();
      renderTnSetup();
    });
    // 風格／駕駛：Forge AI 的值是風格，LLM 駕駛的值是 llm:<駕駛 id>；選 LLM 時風格和難度留著（換回 Forge AI 時用）
    const known = aiStyles.some((a) => a.id === p.ai);
    const lost = p.pilot && !tnPilotOf(p);
    const ai = el("select", { "aria-label": `${who}的風格／駕駛`, class: lost ? "missing" : null },
      el("optgroup", { label: "Forge AI 的風格" },
        ...(known ? [] : [el("option", { value: p.ai, text: `${tnAiLabel(p.ai)}（Forge 沒有）` })]),
        ...aiStyles.map((a) => el("option", { value: a.id, text: a.label }))),
      tnPilots.length || lost
        ? el("optgroup", { label: "LLM 駕駛" },
          ...(lost ? [el("option", { value: TN_LLM + p.pilot, text: "找不到的駕駛" })] : []),
          ...tnPilots.map((x) => el("option", { value: TN_LLM + x.id, text: `${x.name}（${x.model}）` })))
        : null);
    ai.value = p.pilot ? TN_LLM + p.pilot : p.ai;
    const level = el("select", { "aria-label": `${who}的難度` });
    fillAiSelect(level, aiLevels, p.level, AI_FAST);
    const showLevel = () => {
      level.disabled = !!p.pilot;
      level.title = p.pilot ? "LLM 駕駛沒有難度" : "";
    };
    showLevel();
    level.addEventListener("change", () => {
      p.level = level.value;
      saveTnSetup();
      renderTnLevelAll();
      renderTnStructure();
    });
    ai.addEventListener("change", () => {
      if (ai.value.startsWith(TN_LLM)) p.pilot = ai.value.slice(TN_LLM.length);
      else {
        p.pilot = null;
        p.ai = ai.value;
      }
      ai.classList.toggle("missing", !!p.pilot && !tnPilotOf(p));
      showLevel();
      renderTnLevelAll();
      saveTnSetup();
      renderTnStructure();
    });
    return el("tr", { "data-player": k, class: k === 0 ? "me" : null },
      el("td", { class: "num", text: String(k + 1) }),
      el("td", { text: who }),
      el("td", {}, deck),
      el("td", {}, ai),
      el("td", {}, level));
  });
  $("#tn-lineup").replaceChildren(...rows);
  const count = $("#tn-count");
  if (document.activeElement !== count) count.value = tnLineup.length;
  $("#tn-random-decks").disabled = !tnPool.some(tnUsable);
  renderTnLevelAll();
  renderTnStructure();
}

// 所有人（LLM 駕駛不算）都一樣的難度；不一樣是 null
function tnCommonLevel() {
  const levels = new Set(tnLineup.filter((p) => !p.pilot).map((p) => p.level));
  return levels.size === 1 ? [...levels][0] : null;
}

// 「全部難度」：一次設定每個人；各自不同時顯示「各自選」
function renderTnLevelAll() {
  const common = tnCommonLevel();
  fillAiSelect($("#tn-level-all"), [...(common ? [] : [{ id: "", label: "各自選" }]), ...aiLevels], common || "", AI_FAST);
}

function addTourneyDecks(paths) {
  const fresh = paths.filter((x) => !tnPool.includes(x));
  if (!fresh.length) return;
  tnPool.push(...fresh);
  // 還沒選牌組的人先用新加入的牌組，加入好幾副時依序輪流給
  let k = 0;
  for (const p of tnLineup) if (!p.deck) p.deck = fresh[k++ % fresh.length];
  saveTnSetup();
  $("#deck-picker").close();
  renderTnSetup();
}

function removeTourneyDeck(i) {
  const [gone] = tnPool.splice(i, 1);
  for (const p of tnLineup) if (p.deck === gone) p.deck = null;
  saveTnSetup();
  renderTnSetup();
}

// 人數：多出來的人從牌組池隨機給一副、風格用預設、難度跟大家一樣（各自不同時用快速）；變少時從最後面刪（第一個「我」不會被刪）
function setTnCount(n) {
  const usable = tnPool.filter(tnUsable);
  const level = tnCommonLevel() || AI_FAST;
  while (tnLineup.length < n) tnLineup.push(tnNewPlayer(usable.length ? tnPick(usable) : null, level));
  tnLineup.length = Math.max(1, n);
  saveTnSetup();
  renderTnSetup();
}

$("#tn-count").addEventListener("input", () => {
  const raw = $("#tn-count").value.trim();
  const v = Number(raw);
  if (!raw || !Number.isInteger(v) || v < 1 || v > TN_MAX) return; // 清空重打時先不動
  setTnCount(v);
});
$("#tn-count").addEventListener("change", () => ($("#tn-count").value = tnLineup.length));
$("#tn-random-decks").addEventListener("click", () => {
  const usable = tnPool.filter(tnUsable);
  if (!usable.length) return;
  for (const p of tnLineup) p.deck = tnPick(usable); // 每個人（包括我）各抽一副，可以重複
  saveTnSetup();
  renderTnSetup();
});
$("#tn-random-ai").addEventListener("click", async () => {
  if (!aiRead) await loadForgeAi(); // 風格還沒讀回來就按了：先等，不然只有「預設」可以抽
  for (const p of tnLineup) if (!p.pilot) p.ai = tnPick(aiStyles).id; // 每個人（包括我）各抽一種，可以重複；選了 LLM 的不動
  saveTnSetup();
  renderTnLineup();
});
$("#tn-level-all").addEventListener("change", () => {
  const level = $("#tn-level-all").value;
  if (!level) return;
  for (const p of tnLineup) p.level = level; // 選了 LLM 的也記著，換回 Forge AI 時就是這個難度
  saveTnSetup();
  renderTnLineup();
});

// 目前的輪數和決賽圈：照 MTR 建議（tnAuto），或使用者自己改的
function tnStructure() {
  const n = tnPlayers();
  if (tnAuto) return tnRecommended(Math.min(TN_MAX, Math.max(TN_MIN, n)));
  const rounds = Number(store("deckanvil.tourney.rounds") ?? 0);
  let cut = Number(store("deckanvil.tourney.cut") ?? 0);
  if (rounds === 0) cut = n; // 不打瑞士就全部人單淘汰
  else if (![0, 4, 8].includes(cut)) cut = n >= 17 ? 8 : n >= 9 ? 4 : 0;
  return [rounds, cut];
}

function renderTnStructure() {
  const n = tnPlayers();
  const [rounds, cut] = tnStructure();
  $("#tn-rounds").value = rounds;
  const sel = $("#tn-cut");
  const options = rounds === 0 ? [[n, `全部 ${n} 人單淘汰`]] : [[0, "無"], [4, "前 4 名"], [8, "前 8 名"]];
  sel.replaceChildren(...options.map(([v, t]) => el("option", { value: v, text: t, disabled: rounds > 0 && v > n })));
  sel.value = String(cut);
  sel.disabled = rounds === 0;
  $("#tn-auto").hidden = tnAuto;
  const bad = tnPool.find((path) => tnLineup.some((p) => p.deck === path) && !tnUsable(path));
  const unpicked = tnLineup.filter((p) => !p.deck).length;
  const lostAt = tnLineup.findIndex((p) => p.pilot && !tnPilotOf(p));
  const problem = tnProblem(n, rounds, cut);
  const events = Number($("#tn-events").value);
  const eventsOk = Number.isInteger(events) && events >= 1 && events <= TN_MAX_EVENTS;
  const msg = $("#tn-structure");
  const say = (cls, text) => {
    msg.className = `small ${cls}`;
    msg.textContent = text;
  };
  if (!tnPool.length) say("muted", "先按「＋ 加入牌組」挑牌組池。");
  else if (bad) say("err", `${bad} 不能用（張數不合法或找不到），請移除或先到「牌組」頁修正`);
  else if (unpicked) say("err", `還有 ${unpicked} 個人沒選牌組`);
  else if (lostAt >= 0) say("err", `${lostAt === 0 ? "我" : `玩家 ${lostAt + 1}`}選的 LLM 駕駛找不到了（可能被刪掉了），請重新選`);
  else if (problem) say("err", problem);
  else if (!eventsOk) say("err", `屆數要在 1～${TN_MAX_EVENTS} 之間`);
  else say("muted", `${rounds === 0 ? `全部 ${n} 人直接單淘汰` : `瑞士 ${rounds} 輪，${cut ? `前 ${cut} 名進決賽圈（單淘汰）` : "不打決賽圈"}`}${tnAuto ? "（MTR 建議）" : ""}`);
  const per = tnMatches(n, rounds, cut);
  const ok = tnPool.length && !bad && !unpicked && lostAt < 0 && !problem && eventsOk;
  $("#tn-estimate").textContent = ok
    ? `每屆 ${per} 場比賽，${events} 屆共 ${per * events} 場；同時開 ${Math.min(parallelSetting(), per * events)} 個 Forge` +
      (tnLlmEstimate(n, rounds, cut, per, events) || tnSearchEstimate(per * events))
    : "";
  $("#tn-start").disabled = !!tnJob || !ok;
}

// 有人會先試算時的預估：每場 2～3 局，雙方各多花的秒數用所有人的平均。有 LLM 參賽時看 LLM 的就好，那個慢得多
function tnSearchEstimate(matches) {
  const [slo, shi] = [0, 1].map((i) => tnLineup.reduce((sum, p) => sum + aiSeconds(p.level)[i], 0) / tnLineup.length);
  if (!shi) return "";
  const procs = Math.min(parallelSetting(), matches);
  const [lo, hi] = [2 * (1 + 2 * slo), 3 * (3 + 2 * shi)].map((s) => Math.max(1, (matches * s) / procs / 60));
  return `；有人會先試算：預估 ${minutesText(lo, hi)}，同一個種子重跑不一定一樣`;
}

// 有 LLM 參賽者時的預估：每個 LLM 參賽者每輪最多一場，有 LLM 的比賽要等名額（設定 → LLM 駕駛的「同時跑幾局」）。
// 兩邊都是 LLM 的比賽只佔一個名額（輪流問），但要問兩倍的決策、時間加倍，所以時間照「LLM 座位」算：
// 每個 LLM 參賽者打一場算一份，兩邊都是 LLM 的比賽算兩份
function tnLlmEstimate(n, rounds, cut, per, events) {
  const pilots = tnLineup.map(tnPilotOf).filter(Boolean);
  if (!pilots.length) return "";
  const playoff = rounds === 0 ? Math.ceil(Math.log2(n)) : cut ? Math.log2(cut) : 0;
  const most = Math.min(per, pilots.length * (rounds + playoff)) * events;
  const seats = Math.min(2 * per, pilots.length * (rounds + playoff)) * events;
  const both = seats - most; // 最多幾場兩邊都是 LLM
  const servers = [...new Set(pilots.map((p) => p.server))];
  const slots = servers.reduce((sum, k) => sum + (tnPilotServers[k]?.parallel || 1), 0);
  const k = Math.max(1, Math.min(parallelSetting(), slots, most));
  const batches = Math.ceil(seats / k);
  const hours = (min) => Math.round((batches * min) / 6) / 10;
  // 每場三戰兩勝 30～60 分鐘是一方 LLM、精簡停點；加強、完整照決策次數乘上去
  const [flo, fhi] = stopFactor(pilots);
  return `。有 LLM 駕駛：最多約 ${most} 場有 LLM（每場三戰兩勝約 ${minutesText(30 * flo, 60 * fhi)}` +
    (both ? `；其中最多約 ${both} 場兩邊都是 LLM，要問兩倍的決策，時間加倍` : "") + "），" +
    `同時最多 ${k} 場 → 約 ${hours(30 * flo)}～${hours(60 * fhi)} 小時` +
    (stopNote(pilots) ? "；" + stopNote(pilots) : "") +
    (pilots.some((p) => p.backend === "claude") ? "；Claude API 按用量計費，Sonnet 5.5 每個 LLM 參賽者一場約 $2～3（精簡停點）" : "") +
    (paidNote(pilots) ? "；" + paidNote(pilots).replace(/。$/, "") : "") +
    (slots === servers.length ? "。要同時打好幾場，到「設定 → LLM 駕駛」調「同時跑幾局」" : "");
}

$("#tn-add").addEventListener("click", () => openDeckPicker("tourney"));
$("#tn-rounds").addEventListener("input", () => {
  const raw = $("#tn-rounds").value.trim();
  const v = Number(raw);
  if (!raw || !Number.isInteger(v) || v < 0 || v > 15) return; // 清空重打時先不動
  if (tnAuto) store("deckanvil.tourney.cut", String(tnStructure()[1]));
  tnAuto = false;
  store("deckanvil.tourney.rounds", String(v));
  saveTnSetup();
  renderTnStructure();
});
$("#tn-cut").addEventListener("change", () => {
  if (tnAuto) store("deckanvil.tourney.rounds", String(tnStructure()[0]));
  tnAuto = false;
  store("deckanvil.tourney.cut", $("#tn-cut").value);
  saveTnSetup();
  renderTnStructure();
});
$("#tn-auto").addEventListener("click", () => {
  tnAuto = true;
  saveTnSetup();
  renderTnStructure();
});
$("#tn-events").value = store("deckanvil.tourney.events") || "10";
$("#tn-events").addEventListener("input", () => {
  store("deckanvil.tourney.events", $("#tn-events").value);
  renderTnStructure();
});
$("#tn-sideboard").checked = store("deckanvil.tourney.sideboard") === "1";
$("#tn-sideboard").addEventListener("change", () => store("deckanvil.tourney.sideboard", $("#tn-sideboard").checked ? "1" : "0"));
$("#tn-adv-toggle").addEventListener("click", (e) => {
  const open = e.currentTarget.getAttribute("aria-expanded") !== "true";
  e.currentTarget.setAttribute("aria-expanded", String(open));
  $("#tn-adv").hidden = !open;
});

// ---------- 開始、進度、停止

$("#tn-start").addEventListener("click", async () => {
  const [rounds, cut] = tnStructure();
  const seed = $("#tn-seed").value.trim();
  const body = {
    players: tnLineup.map((p) => ({ deck: p.deck, ai: p.ai, level: p.pilot ? AI_FAST : p.level, pilot: p.pilot || "forge" })),
    swiss_rounds: rounds,
    top_cut: cut,
    events: Number($("#tn-events").value),
    sideboard: $("#tn-sideboard").checked,
    seed: seed ? Number(seed) : null,
    parallel: parallelSetting(),
  };
  $("#tn-start").disabled = true;
  let job;
  try {
    job = await api("/api/tournaments", { method: "POST", body });
  } catch (e) {
    $("#tn-status").classList.remove("idle");
    $("#tn-msg").className = "err";
    $("#tn-msg").textContent = "失敗：" + e.message;
    renderTnStructure();
    return;
  }
  followTourney(job);
});

$("#tn-cancel").addEventListener("click", async () => {
  if (!tnJob) return;
  $("#tn-cancel").disabled = true;
  try {
    renderTnJob(await api(`/api/tournament-jobs/${tnJob}/cancel`, { method: "POST" }));
  } catch (e) {
    $("#tn-msg").textContent = "停止失敗：" + e.message;
  } finally {
    $("#tn-cancel").disabled = false;
  }
});

let tnLastJob = null; // 最後一個工作（「看結果」開它的店家賽）
$("#tn-view").addEventListener("click", () => tnLastJob && openTournament(tnLastJob.tournament));

function renderTnJob(job) {
  tnLastJob = job;
  $("#tn-status").classList.remove("idle");
  $("#tn-bar").style.width = `${job.total ? Math.round((job.done / job.total) * 100) : 0}%`;
  const msg = $("#tn-msg");
  if (job.status === "running") {
    msg.className = "muted";
    msg.textContent = `${job.message}（${job.events_done}／${job.events} 屆）` + (job.waiting ? `；等 LLM 名額（${job.waiting}）` : "");
  } else if (job.status === "done") {
    msg.className = job.warning ? "warn" : "ok";
    msg.textContent = `${job.message}・亂數種子 ${job.seed}${job.warning ? `。注意：${job.warning}` : ""}`;
  } else {
    msg.className = "err";
    msg.textContent = "失敗：" + job.message;
  }
  // 只列每場比賽的結果；Forge 自己的輸出在 tournament.log
  $("#tn-output").textContent = job.output.filter((l) => l.startsWith("[deckanvil]")).slice(-12).map((l) => l.slice(12)).join("\n");
  showAbsent($("#tn-absent"), job);
  $("#tn-decision").hidden = !(job.status === "running" && job.decision);
  $("#tn-decision").textContent = job.decision || "";
  $("#tn-view").hidden = !job.events_done;
}

async function followTourney(job) {
  tnJob = job.id;
  $("#tn-cancel").hidden = false;
  renderTnStructure();
  let listed = -1; // 歷史上次列出時打完幾屆：還沒列出這次店家賽、或又打完一屆，就更新歷史
  while (job.status === "running") {
    renderTnJob(job);
    if (!tnDetailId && listed !== job.events_done) {
      await loadTnHistory();
      if ($(`#tn-list [data-id="${CSS.escape(job.tournament)}"]`)) listed = job.events_done;
    }
    await new Promise((r) => setTimeout(r, 1000));
    try {
      job = await api(`/api/tournament-jobs/${job.id}`);
    } catch (e) {
      $("#tn-msg").className = "err";
      $("#tn-msg").textContent = "讀不到進度：" + e.message;
      break;
    }
  }
  renderTnJob(job);
  tnJob = null;
  $("#tn-cancel").hidden = true;
  renderTnStructure();
  if (tnDetailId === job.tournament) openTournament(job.tournament, { keep: true });
  else if (!tnDetailId) loadTnHistory();
}

// 重新整理網頁後回到店家賽分頁：接著跟還在跑的店家賽
async function resumeTourney() {
  if (tnJob) return;
  try {
    const running = (await api("/api/tournament-jobs")).filter((j) => j.status === "running");
    if (running.length && !tnJob) followTourney(await api(`/api/tournament-jobs/${running[0].id}`));
  } catch {
    // 讀不到就算了，按開始時伺服器會說已經有一場在跑
  }
}

// ---------- 歷史

function tnStatusTag(x) {
  if (x.running) return el("span", { class: "rc-tag llm", text: "進行中" });
  if (x.interrupted) return el("span", { class: "rc-tag warn", text: "中斷", title: "沒打完 viewer 就被關掉了" });
  if (x.error) return el("span", { class: "rc-tag warn", text: "出錯停止", title: x.error });
  if (x.cancelled) return el("span", { class: "rc-tag", text: "中途停止" });
  return null;
}

async function loadTnHistory() {
  let items;
  try {
    items = await api("/api/tournaments");
  } catch (e) {
    $("#tn-list").replaceChildren(el("p", { class: "err small", text: "讀不到歷史：" + e.message }));
    return;
  }
  $("#tn-list").replaceChildren(
    items.length
      ? el(
          "div",
          { class: "tn-list" },
          ...items.map((x) =>
            el(
              "button",
              { type: "button", class: "tn-item", "data-id": x.id, onclick: () => openTournament(x.id) },
              el("div", { class: "tn-item-head" }, el("span", { text: `${dayLabel(x.created)} ${timeLabel(x.created)}` }), el("span", { class: "muted small", text: `${x.players} 人・${tnShape(x)}・打完 ${x.events_done}／${x.events} 屆${x.sideboard ? "・換備牌" : ""}${x.search ? "・先試算" : ""}` }), tnStatusTag(x)),
              el("div", { class: "muted small", text: x.decks.map((d) => `${d.name} ×${d.count}`).join("、") }),
              x.me ? el("div", { class: "small", text: `我用 ${x.me.deck_name}：平均第 ${x.me.avg_place.toFixed(1)} 名${x.me.top_cut !== null ? `・進決賽圈 ${tnPct(x.me.top_cut)}` : ""}・奪冠 ${tnPct(x.me.champion)}` }) : null,
            ),
          ),
        )
      : el("p", { class: "muted", text: "還沒有打過店家賽。" }),
  );
}

// ---------- 一次店家賽的結果

let tnOpening = null; // 正在讀的那一次；又點了別次或回到列表就換掉，晚到的回應不能再換畫面

async function openTournament(id, { keep = false } = {}) {
  clearTimeout(tnRefresh);
  const me = (tnOpening = {});
  let data;
  try {
    data = await api(`/api/tournaments/${encodeURIComponent(id)}`);
  } catch (e) {
    if (tnOpening !== me) return;
    tnOpening = null;
    if (keep) return showTnHome(); // 被刪掉了
    $("#tn-list").prepend(el("p", { class: "err small", text: "讀不到這次店家賽：" + e.message }));
    return;
  }
  if (tnOpening !== me) return;
  if (!keep || tnDetailId !== id) {
    tnEvent = 0;
    tnRound = null;
  }
  tnDetailId = id;
  tnDetail = data;
  await loadCardInfo(data.decks.map((d) => d.cover)).catch(() => {});
  if (tnOpening !== me) return;
  tnOpening = null;
  $("#tn-home").hidden = true;
  $("#tn-detail").hidden = false;
  renderTnDetail();
  if (data.running) {
    tnRefresh = setTimeout(() => {
      if (tnDetailId === id && $("#tab-tournament").classList.contains("active")) openTournament(id, { keep: true });
    }, 3000);
  }
}

const tnStat = (label, value) => el("div", { class: "tn-stat" }, el("b", { text: value }), label);

function tnTable(heads, rows, nums, rowClass = () => null) {
  return el(
    "div",
    { class: "ana-table-wrap" },
    el(
      "table",
      { class: "tn-table" },
      el("thead", {}, el("tr", {}, ...heads.map((h, i) => el("th", { class: nums[i] ? "num" : null, text: h })))),
      el("tbody", {}, ...rows.map((r, k) => el("tr", { class: rowClass(k) }, ...r.map((v, i) => el("td", { class: nums[i] ? "num" : null }, v))))),
    ),
  );
}

// 有風格的店家賽（以人為單位以後打的）：參賽者叫「玩家 N」，牌組和風格另外標
const tnHasAi = (d) => d.entrants.some((e) => e.ai);

function tnDeckCell(d, i) {
  const x = d.decks[i];
  return el("div", { class: "tn-deck" }, coverTile(x, 0, { preview: false }), el("span", { class: "tn-deck-name", text: x.name }));
}

function renderTnDetail() {
  const d = tnDetail;
  const c = d.config;
  const s = d.summary;
  $("#tn-detail").replaceChildren(...[
    el("button", { type: "button", class: "back-link", text: "← 店家賽", onclick: showTnHome }),
    el(
      "div",
      { class: "panel" },
      el(
        "div",
        { class: "tn-head" },
        el(
          "div",
          {},
          el("h2", { text: `店家賽 ${dayLabel(d.created)} ${timeLabel(d.created)}` }),
          el("div", { class: "muted small", text: `${c.players} 人・${tnShape(c)}・打完 ${s.events}／${c.events} 屆・${c.sideboard ? "換備牌" : "不換備牌"}${c.search ? "・先試算" : ""}・亂數種子 ${c.seed}` }),
          el("div", { class: "muted small", text: d.decks.map((x) => `${x.name} ×${x.count}`).join("、") }),
        ),
        d.running ? null : el("button", { type: "button", id: "tn-delete", class: "danger", text: "刪除", title: "整個店家賽（含每場的回放）移到資源回收筒", onclick: deleteTournament }),
      ),
      d.running ? el("p", { class: "muted small", text: `還在打（已打完 ${d.matches_done}／${d.matches_total} 場），這頁每 3 秒更新一次。` }) : null,
      d.interrupted ? el("p", { class: "warn small", text: "沒打完 viewer 就被關掉了，只算打完的屆。" }) : null,
      d.cancelled ? el("p", { class: "muted small", text: "中途停止，只算打完的屆。" }) : null,
      d.error ? el("p", { class: "err small", text: `出錯停止：${d.error}` }) : null,
      ...(d.warnings || []).map((w) => el("p", { class: "warn small", text: w })),
    ),
    s.me ? tnMeSection(d) : null,
    s.decks.length ? tnDeckSection(d) : null,
    d.events.some((e) => e.swiss.length || e.playoff.length) ? tnEventSection(d) : null,
  ].filter(Boolean));
}

function tnMeSection(d) {
  const me = d.summary.me;
  const most = Math.max(1, ...me.places.map((b) => b.count));
  const [w, l, dr] = me.record;
  return el(
    "div",
    { class: "panel", id: "tn-me" },
    el("h3", { text: `我的成績：${me.deck_name}` }),
    el(
      "div",
      { class: "tn-stats" },
      tnStat("平均名次", `第 ${me.avg_place.toFixed(1)} 名`),
      me.top_cut !== null ? tnStat("進決賽圈", tnPct(me.top_cut)) : null,
      tnStat("奪冠", tnPct(me.champion)),
      tnStat("平均瑞士戰績（勝-敗-平）", `${w.toFixed(1)}-${l.toFixed(1)}-${dr.toFixed(1)}`),
      tnStat("平均瑞士積分", me.points.toFixed(1)),
    ),
    el("h4", { text: `名次分布（${me.events} 屆）` }),
    el(
      "div",
      { class: "tn-places" },
      ...me.places.flatMap((b) => [
        el("span", { text: b.label }),
        el("div", { class: "tn-track" }, el("div", { class: "tn-fill", style: `width:${(b.count / most) * 100}%` })),
        el("span", { class: "muted small", text: `${b.count} 次` }),
      ]),
    ),
    el("h4", { text: "對每副牌組的戰績（含決賽圈）" }),
    tnTable(["對手牌組", "場數", "勝-敗-平", "勝率"], me.vs.map((r) => [tnDeckCell(d, r.deck), r.matches, `${r.wins}-${r.losses}-${r.draws}`, tnPct(r.rate)]), [false, true, true, true]),
  );
}

// ---------- 牌組分布的圓餅圖：參賽、進決賽圈、冠軍（扇形填代表牌的插畫，沒開卡圖時用顏色）

// svg()：analysis.js 的 SVG 元素小工具
const TN_PIE_DECKS = 6; // 主題超過 7 個時，參賽人數前 6 名以外的併成「其他」
// 半徑、標籤離圓多遠、標籤寬、每個標籤的高度、名字最多幾格；窄螢幕整張圖縮小，圓和標籤區也跟著縮，字才不會小到看不清楚
const TN_PIE = { r: 92, gap: 18, label: 150, line: 34, fit: 22 };
const TN_PIE_NARROW = { r: 62, gap: 14, label: 110, line: 34, fit: 16 };
let tnPieSeq = 0;

// 主題（伺服器依主牌相似度分好的，見 themes.py）：[{decks: [d.decks 的索引], rep: 代表的那副}]；沒有就一副一個主題
const tnThemes = (d) => (d.themes?.length ? d.themes : d.decks.map((_, i) => ({ decks: [i], rep: i })));

// 主題分布：每一塊是 {deck（代表牌組的索引；其他是 null）, decks（這塊有哪些牌組）, name, counts: {field, cut, champ}}，
// 依參賽人數排，三張圖同一個順序
function tnShares(d) {
  const done = d.events.filter((e) => e.finished);
  const per = d.decks.map((x) => ({ field: x.count, cut: 0, champ: 0 }));
  for (const e of done) {
    for (const r of e.rows) {
      if (r.cut) per[r.deck].cut += 1;
      if (r.place === 1) per[r.deck].champ += 1;
    }
  }
  const sum = (list) => Object.fromEntries(["field", "cut", "champ"].map((k) => [k, list.reduce((n, i) => n + per[i][k], 0)]));
  const shares = tnThemes(d).map((t) => ({
    deck: t.rep,
    decks: t.decks,
    name: t.decks.length > 1 ? `${d.decks[t.rep].name} 等 ${t.decks.length} 副` : d.decks[t.rep].name,
    counts: sum(t.decks),
  }));
  shares.sort((a, b) => b.counts.field - a.counts.field || a.deck - b.deck);
  if (shares.length <= TN_PIE_DECKS + 1) return { shares, per };
  const rest = shares.slice(TN_PIE_DECKS).flatMap((x) => x.decks);
  const other = { deck: null, decks: rest, name: `其他（${rest.length} 副）`, counts: sum(rest) };
  return { shares: [...shares.slice(0, TN_PIE_DECKS), other], per };
}

// 扇形的底：代表牌的插畫網址（有開卡圖時）和顏色（跟牌組卡片一樣）
function tnPieFill(deck) {
  if (!deck) return { color: "var(--border)", img: null, info: null };
  const info = deck.cover ? cardInfo[deck.cover] : null;
  const cls = info ? colorClass(info, {}) : colorsClass(deck.colors);
  const color = `var(--${{ "c-none": "colorless", "c-token": "colorless" }[cls] || cls.slice(2)})`;
  const img = info && opts.images.checked ? imageUrl(info.name, "art_crop", faceOf(info, deck.cover)) : null;
  return { color, img, info };
}

// 標籤寬度有限（max 格，中日韓字一個算兩格）：太長的名字截斷，留兩格給「…」（完整的在滑鼠停留的提示裡）
function tnFitLabel(text, max) {
  const width = (ch) => (/[⺀-￯]/.test(ch) ? 2 : 1.1);
  if ([...text].reduce((w, ch) => w + width(ch), 0) <= max) return text;
  let w = 0;
  let out = "";
  for (const ch of text) {
    if ((w += width(ch)) > max - 2) break;
    out += ch;
  }
  return out.trimEnd() + "…";
}

const tnPctText = (x) => (x > 0 && x < 0.01 ? "<1%" : `${Math.round(x * 100)}%`);

function tnPie(d, key, title, sub, unit, { shares, per }) {
  const parts = shares.filter((s) => s.counts[key] > 0);
  const total = parts.reduce((n, s) => n + s.counts[key], 0);
  const { r: R, gap, label: LW, line: LH, fit } = matchMedia("(max-width: 600px)").matches ? TN_PIE_NARROW : TN_PIE;
  const cx = LW + gap + R;
  const id = `tnpie${++tnPieSeq}`;
  const at = (a, rr) => [cx + rr * Math.sin(a), -rr * Math.cos(a)]; // 0 度在 12 點鐘方向，順時針
  const defs = svg("defs");
  const slices = svg("g", { class: "tn-pie-slices" });
  const edges = svg("g", { class: "tn-pie-edges", "aria-hidden": "true" });
  const labels = [];
  let a0 = 0;
  parts.forEach((s, k) => {
    const n = s.counts[key];
    const whole = parts.length === 1;
    const a1 = whole ? 2 * Math.PI : a0 + (n / total) * 2 * Math.PI;
    const [x0, y0] = at(a0, R);
    const [x1, y1] = at(a1, R);
    const shape = whole
      ? ["circle", { cx, cy: 0, r: R }]
      : ["path", { d: `M${cx},0 L${x0.toFixed(2)},${y0.toFixed(2)} A${R},${R} 0 ${a1 - a0 > Math.PI ? 1 : 0} 1 ${x1.toFixed(2)},${y1.toFixed(2)} Z` }];
    // 插畫蓋滿這一塊的外框（圓心、兩端、經過的上下左右四個端點）
    const pts = [[cx, 0], [x0, y0], [x1, y1]];
    for (let q = 0; q < 4; q++) if (whole || (q * Math.PI) / 2 > a0 && (q * Math.PI) / 2 < a1) pts.push(at((q * Math.PI) / 2, R));
    const xs = pts.map((p) => p[0]);
    const ys = pts.map((p) => p[1]);
    const box = { x: Math.min(...xs), y: Math.min(...ys), width: Math.max(...xs) - Math.min(...xs), height: Math.max(...ys) - Math.min(...ys) };
    const deck = s.deck === null ? null : d.decks[s.deck];
    const fill = tnPieFill(deck);
    const name = s.name;
    // 一塊裡有好幾副牌（同一個主題、或「其他」）時，提示裡列出每一副和各自的數字
    const detail = s.decks.length > 1 ? "\n" + s.decks.map((i) => `${d.decks[i].name} ${per[i][key]} ${unit}`).join("、") : "";
    const tip = `${name}：${n} ${unit}（${tnPctText(n / total)}）${detail}`;
    const g = svg("g", { class: "tn-pie-slice", "data-deck": deck ? deck.file : "", "data-decks": s.decks.map((i) => d.decks[i].file).join("|"), "data-count": n }, svg("title", {}, tip));
    g.append(svg(shape[0], { ...shape[1], fill: fill.color }));
    if (fill.img) {
      defs.append(svg("clipPath", { id: `${id}-${k}` }, svg(shape[0], shape[1])));
      const img = svg("image", { href: fill.img, ...box, preserveAspectRatio: "xMidYMid slice", "clip-path": `url(#${id}-${k})` });
      img.addEventListener("error", () => img.remove()); // 載不到圖就留顏色
      trackArt(img, fill.info, deck.cover);
      g.append(img);
    }
    slices.append(g);
    if (!whole) edges.append(svg("path", { d: shape[1].d }));
    const mid = whole ? Math.PI / 2 : (a0 + a1) / 2;
    const right = Math.sin(mid) >= 0;
    labels.push({ mid, right, y: -(R + gap * 0.6) * Math.cos(mid), name, pct: tnPctText(n / total), n });
    a0 = a1;
  });
  // 標籤分左右兩邊，由上往下排，擠在一起就往下推，再整串往回移到原本的中心
  for (const side of [true, false]) {
    const list = labels.filter((l) => l.right === side).sort((a, b) => a.y - b.y);
    const ideal = list.map((l) => l.y);
    for (let i = 1; i < list.length; i++) list[i].y = Math.max(list[i].y, list[i - 1].y + LH);
    const shift = list.reduce((t, l, i) => t + (l.y - ideal[i]), 0) / (list.length || 1);
    for (const l of list) l.y -= shift;
  }
  const texts = svg("g", { class: "tn-pie-labels" });
  for (const l of labels) {
    const tx = l.right ? cx + R + gap : cx - R - gap;
    const [ax, ay] = at(l.mid, R + 3);
    // 轉折點要在圓外面：標籤被推開時，橫線才不會穿過圓
    const ex = cx + (l.right ? 1 : -1) * Math.max(Math.abs(at(l.mid, R + gap * 0.6)[0] - cx), Math.sqrt(Math.max(0, (R + 8) ** 2 - l.y ** 2)));
    texts.append(svg("polyline", { class: "tn-pie-leader", points: `${ax.toFixed(1)},${ay.toFixed(1)} ${ex.toFixed(1)},${l.y.toFixed(1)} ${(tx + (l.right ? -4 : 4)).toFixed(1)},${l.y.toFixed(1)}` }));
    const anchor = l.right ? "start" : "end";
    texts.append(
      svg("text", { x: tx, y: l.y - 3, "text-anchor": anchor, class: "tn-pie-name" }, tnFitLabel(l.name, fit)),
      svg("text", { x: tx, y: l.y + 13, "text-anchor": anchor, class: "tn-pie-value" }, svg("tspan", { class: "pct" }, l.pct), `・${l.n} ${unit}`),
    );
  }
  const top = Math.min(-R, ...labels.map((l) => l.y - 17)) - 4;
  const bottom = Math.max(R, ...labels.map((l) => l.y + 18)) + 4;
  const chart = svg(
    "svg",
    { viewBox: `-4 ${top.toFixed(1)} ${2 * cx + 8} ${(bottom - top).toFixed(1)}`, role: "img", "aria-label": `${title}：${labels.map((l) => `${l.name} ${l.pct}`).join("、")}` },
    defs,
    slices,
    edges,
    texts,
  );
  return el("figure", { class: "tn-pie", "data-pie": key }, el("figcaption", {}, el("b", { text: title }), el("span", { class: "muted small", text: sub })), chart);
}

function tnPies(d) {
  const shares = tnShares(d);
  const n = d.summary.events;
  const c = d.config;
  const cut = d.summary.decks[0]?.top_cut !== null;
  return el(
    "div",
    { class: "tn-pies", id: "tn-pies" },
    tnPie(d, "field", "參賽", `共 ${c.players} 人`, "人", shares),
    cut ? tnPie(d, "cut", "進決賽圈", `${n} 屆共 ${n * c.top_cut} 個名額`, "人次", shares) : null,
    tnPie(d, "champ", "冠軍", `${n} 屆`, "次", shares),
  );
}

// 圓餅圖把幾副牌合成一個主題時，說明是怎麼歸類的、哪幾副合在一起
function tnThemeNote(d) {
  const merged = tnThemes(d).filter((t) => t.decks.length > 1);
  if (!merged.length) return null;
  const groups = merged.map((t) => t.decks.map((i) => d.decks[i].name).join("、"));
  return el("p", { class: "muted small tn-themes-note", id: "tn-themes", text: `圓餅圖依主牌相似度自動歸類（不算基本地，重疊一半以上算同一個主題）：${groups.map((g) => `${g} 算同一個主題`).join("；")}。` });
}

function tnDeckSection(d) {
  const rows = d.summary.decks;
  const cut = rows[0]?.top_cut !== null;
  return el(
    "div",
    { class: "panel", id: "tn-decks" },
    el("h3", { text: "每副牌組的表現" }),
    tnPies(d),
    artCredit("#tn-detail", { names: true }), // 圓餅圖、這頁每個表格的小圖一起列
    tnThemeNote(d),
    el("p", { class: "muted small", text: "表格是同一副牌的所有座位合起來算，依平均名次排；對戰勝率不算同一副牌互打。" }),
    tnTable(
      ["牌組", "人數", "平均名次", ...(cut ? ["進決賽圈"] : []), "冠軍", "對戰勝率", "勝-敗-平"],
      rows.map((r) => [tnDeckCell(d, r.deck), r.players, r.avg_place.toFixed(1), ...(cut ? [tnPct(r.top_cut)] : []), `${r.champions} 次`, tnPct(r.rate), `${r.wins}-${r.losses}-${r.draws}`]),
      [false, true, true, ...(cut ? [true] : []), true, true, true],
    ),
  );
}

// 決賽圈的籤表大小：進決賽圈的人數往上取 2 的次方（跟 Tournament.bracket_size 一樣）
function tnBracketSize(ev) {
  let size = 1;
  while (size < ev.top_cut) size *= 2;
  return size;
}

// 決賽圈第 r 輪的名稱（跟 tournament.stage_label 一樣）：看籤表，不看這一輪現在排了幾場（可能只排了一部分）
function tnStageLabel(ev, stage, r) {
  if (stage === "swiss") return `第 ${r} 輪`;
  return { 2: "決賽", 4: "四強", 8: "八強" }[tnBracketSize(ev) >> (r - 1)] || `決賽圈第 ${r} 輪`;
}

// 這一輪還有幾桌沒排（同一區的上一輪還沒打完）：瑞士輪每輪 ⌈人數/2⌉ 桌（含輪空），決賽圈第 r 輪是籤表/2^r 場
function tnUnscheduled(ev, stage, r, pairings) {
  const expected = stage === "swiss" ? Math.ceil(ev.players / 2) : tnBracketSize(ev) >> r;
  return Math.max(0, expected - pairings.length);
}

function tnEventSection(d) {
  if (tnEvent >= d.events.length) tnEvent = 0;
  const ev = d.events[tnEvent];
  const meIdx = d.entrants.findIndex((e) => e.me);
  const hasAi = tnHasAi(d);
  const eventChips = el(
    "div",
    { class: "tn-chips", role: "group", "aria-label": "第幾屆", id: "tn-events-chips" },
    ...d.events.map((e, i) => {
      const place = e.finished && meIdx >= 0 ? e.rows.find((r) => r.player === meIdx)?.place : null;
      return el("button", {
        type: "button",
        "aria-pressed": String(i === tnEvent),
        text: `第 ${i + 1} 屆${place ? `・我第 ${place} 名` : e.finished ? "" : "（沒打完）"}`,
        onclick: () => {
          tnEvent = i;
          tnRound = null;
          renderTnDetail();
        },
      });
    }),
  );
  const rounds = [...ev.swiss.map((_, i) => ["swiss", i + 1]), ...ev.playoff.map((_, i) => ["playoff", i + 1])];
  const keyOf = ([stage, r]) => `${stage === "swiss" ? "s" : "p"}${r}`;
  if (!rounds.some((x) => keyOf(x) === tnRound)) tnRound = rounds.length ? keyOf(rounds[rounds.length - 1]) : null;
  const picked = rounds.find((x) => keyOf(x) === tnRound);
  const roundChips = el(
    "div",
    { class: "tn-chips", role: "group", "aria-label": "第幾輪", id: "tn-round-chips" },
    ...rounds.map((x) =>
      el("button", {
        type: "button",
        "aria-pressed": String(keyOf(x) === tnRound),
        text: tnStageLabel(ev, ...x),
        onclick: () => {
          tnRound = keyOf(x);
          renderTnDetail();
        },
      }),
    ),
  );
  const pairings = picked ? (picked[0] === "swiss" ? ev.swiss : ev.playoff)[picked[1] - 1] : [];
  const label = picked ? tnStageLabel(ev, ...picked) : "";
  const missing = picked ? tnUnscheduled(ev, ...picked, pairings) : 0;
  const missingNote = !missing
    ? null
    : el("p", {
        class: "muted small",
        id: "tn-unscheduled",
        text: picked[0] === "swiss" ? `還有 ${missing} 桌要等同一區打完上一輪才排` : `還有 ${missing} 場等前一輪打完才排`,
      });
  return el(
    "div",
    { class: "panel", id: "tn-event" },
    el("h3", { text: "每一屆" }),
    eventChips,
    ev.rows.length ? el("h4", { text: ev.finished ? "最終名次" : "目前名次（還沒打完）" }) : null,
    ev.rows.length
      ? tnTable(
          ["名次", "選手", "牌組", ...(hasAi ? [tnHasLevel(d) ? "難度・風格" : "風格"] : []), "積分", "戰績", "OMW%", "GW%", "OGW%"],
          ev.rows.map((r) => [
            String(r.place),
            el("span", {}, r.name, r.cut && ev.swiss_rounds ? el("span", { class: "rc-tag", text: "決賽圈" }) : null),
            d.decks[r.deck].name,
            ...(hasAi ? [tnWho(d, d.entrants[r.player] || {})] : []),
            String(r.points),
            `${r.wins}-${r.losses}-${r.draws}`,
            tnPct1(r.omw),
            tnPct1(r.gwp),
            tnPct1(r.ogw),
          ]),
          [true, false, false, ...(hasAi ? [false] : []), true, true, true, true, true],
          (k) => [ev.rows[k].me ? "me" : null].filter(Boolean).join(" ") || null,
        )
      : null,
    el("h4", { text: "對戰" }),
    roundChips,
    el("ul", { class: "tn-pairings", id: "tn-pairings" }, ...pairings.map((p) => tnPairingRow(d, p, label))),
    missingNote,
  );
}

function tnPairingRow(d, p, label) {
  const [a, b] = p.players;
  const ea = d.entrants[a];
  const eb = b === null ? null : d.entrants[b];
  const r = p.result;
  const win = r && eb ? (r.wins[0] > r.wins[1] ? 0 : r.wins[1] > r.wins[0] ? 1 : p.stage === "playoff" ? 0 : null) : null;
  const side = (e, seat) =>
    el(
      "div",
      { class: `tn-side${seat ? " right" : ""}${win === seat ? " win" : ""}` },
      p.seeds?.[seat] ? el("span", { class: "muted small", text: `(${p.seeds[seat]}) ` }) : null,
      e.name,
      tnHasAi(d)
        ? el("span", { class: "muted small", text: `（${d.decks[e.deck].name}・${tnWho(d, e)}）` })
        : e.me
          ? el("span", { class: "muted", text: `（${d.decks[e.deck].name}）` })
          : null,
    );
  const me = ea.me || eb?.me;
  if (!eb) return el("li", { class: `tn-pairing${me ? " me" : ""}` }, side(ea, 0), el("span", { class: "tn-score muted", text: "輪空" }), el("span"), el("span"));
  const score = r ? `${r.wins[0]}-${r.wins[1]}${r.draws ? `-${r.draws}` : ""}` : "…";
  return el(
    "li",
    { class: `tn-pairing${me ? " me" : ""}`, title: r?.error ? `Forge 出錯：${r.error}` : null },
    side(ea, 0),
    el("span", { class: "tn-score", text: score }),
    side(eb, 1),
    p.run
      ? el("button", { type: "button", class: "small-btn", text: "回放", onclick: () => openTourneyMatch(p.run, `第 ${tnEvent + 1} 屆・${label}：${ea.name} vs ${eb.name}`) })
      : el("span"),
  );
}

async function deleteTournament() {
  if (!tnDetailId || !confirm("刪除這次店家賽（含每場的回放）？會移到資源回收筒。")) return;
  try {
    await api(`/api/tournaments/${encodeURIComponent(tnDetailId)}/delete`, { method: "POST" });
  } catch (e) {
    alert("刪除失敗：" + e.message);
    return;
  }
  showTnHome();
}

// 打開店家賽裡一場比賽的回放：到結果頁，用回放畫面看（這場不在結果列表裡，另外讀進來）
let tnMatch = null; // 正在讀的那一場
async function openTourneyMatch(id, label) {
  const me = (tnMatch = {});
  // 讀的時候又點了別場，或已經切到別頁：不要把畫面切走
  const left = () => tnMatch !== me || !$("#tab-tournament").classList.contains("active");
  let run = runs.find((r) => r.id === id);
  if (!run) {
    try {
      run = { ...(await api(`/api/runs/${encodeURIComponent(id)}`)), nested: true };
    } catch (e) {
      if (!left()) alert("讀不到這場比賽：" + e.message);
      return;
    }
  }
  await loadCardInfo(run.pairings.flatMap((p) => p.decks.map((x) => x.cover))).catch(() => {});
  if (left()) return;
  run.label = label;
  if (!runs.includes(run)) runs.push(run);
  document.querySelectorAll(".tabs button").forEach((b) => b.setAttribute("aria-selected", b.dataset.tab === "replay"));
  document.querySelectorAll(".tab").forEach((s) => s.classList.toggle("active", s.id === "tab-replay"));
  await enterRun(id, null, true, "replay");
}

// ------------------------------------------------------------------ 設定 → LLM 駕駛

let pilotSaved = []; // 伺服器上存好的設定
let pilotEdit = []; // 畫面上的設定（含還沒存的改動）；_new／_dirty／_autoName 是只在畫面上用的標記
let pilotCurrent = null; // 選中的 id
let pilotPicking = false; // 正在選「要用哪一種 LLM」
let pilotCatalog = null;
let pilotLoaded = false; // 第一次打開分頁才讀檔，之後切回來只更新模型清單，不蓋掉編輯中的內容
// 同時跑幾局跟著伺服器（同一台伺服器的駕駛共用，見 pilot.slots）
let pilotServerSaved = {}; // 伺服器 key → {parallel, checked, used, holders, label}（伺服器上存好的）
let pilotServerEdit = {}; // 伺服器 key → 畫面上改了、還沒存的同時局數
const MAX_LLM_PARALLEL = 16; // 跟 settings.MAX_LLM_PARALLEL 一樣

const CLOUD = ["claude", "chatgpt", "gemini"]; // 付費平台，用 API key；跟 platforms.CLOUD 一樣
const CLOUD_LABELS = { claude: "Claude API", chatgpt: "ChatGPT API", gemini: "Gemini API" };
const BACKEND_LABELS = { ollama: "本機模型（Ollama）", openai: "OpenAI 相容伺服器", ...CLOUD_LABELS };
const BACKEND_SHORT = { ollama: "Ollama", openai: "OpenAI 相容", ...CLOUD_LABELS };
const DEFAULT_TIMEOUT = { ollama: 300, openai: 300, claude: 120, chatgpt: 180, gemini: 180 };
const isCloud = (p) => CLOUD.includes(p?.backend);

// Claude 以外的付費平台：還沒有實際對局的費用可以估，只提醒會計費
function paidNote(profs) {
  const names = CLOUD.filter((b) => b !== "claude" && profs.some((p) => p.backend === b)).map((b) => CLOUD_LABELS[b]);
  return names.length ? `${names.join("、")} 按用量計費，一局會問很多次，建議先在平台設用量上限。` : "";
}
const DEFAULT_HOST = "http://127.0.0.1:11434";
const DEFAULT_BASE_URL = "http://127.0.0.1:1234/v1";
// 伺服器讀不到時的備用（正常會用 /api/pilot/models 回傳的 stop_levels，含說明和停點清單）
const FALLBACK_STOP_LEVELS = [
  { id: "minimal", label: "精簡", description: "", point_labels: [] },
  { id: "standard", label: "加強", description: "", point_labels: [] },
  { id: "full", label: "完整", description: "", point_labels: [] },
];
const stopLevels = () => (pilotCatalog?.stop_levels?.length ? pilotCatalog.stop_levels : FALLBACK_STOP_LEVELS);

function showStops(level) {
  const levels = stopLevels();
  const i = Math.max(0, levels.findIndex((x) => x.id === level));
  const lv = levels[i];
  const slider = $("#pf-stops");
  slider.max = levels.length - 1;
  slider.value = i;
  $("#pf-stops-scale").replaceChildren(
    ...levels.map((x, j) =>
      el("button", { type: "button", "aria-pressed": j === i ? "true" : "false", text: x.label + (x.id === "minimal" ? "（預設）" : ""),
        onclick: () => { slider.value = j; slider.dispatchEvent(new Event("input", { bubbles: true })); } }),
    ),
  );
  $("#pf-stops-desc").textContent = lv.description;
  $("#pf-stops-points").replaceChildren(...lv.point_labels.map((t) => el("li", { text: t })));
}

function pilotError(text) {
  const box = $("#pilot-error");
  box.hidden = !text;
  if (text) box.replaceChildren(...text);
}

let pilotTested = null; // 試問結果是哪一份設定的（stripPilot 的 JSON）；換了駕駛或改了內容就清掉
let pilotLoading = null; // 正在讀設定；讀完是 null。讀回來會換掉整份清單，新增駕駛要先等它

function loadPilotSettings() {
  return (pilotLoading ??= readPilotSettings().finally(() => (pilotLoading = null)));
}

async function readPilotSettings() {
  pilotError(null);
  try {
    const data = await api("/api/pilot/profiles");
    pilotSaved = data.profiles;
    pilotEdit = data.profiles.map((p) => ({ ...p }));
    pilotServerSaved = data.servers || {};
    pilotServerEdit = {};
    $("#pilot-path").textContent = data.path;
    pilotLoaded = true;
    // 設定檔裡壞掉的設定伺服器會先略過，在這裡說明（按「儲存」後就會從檔案移除）
    if (data.problems?.length) pilotError([`${data.path} 有些設定讀不進來：` + data.problems.join("；")]);
  } catch (e) {
    pilotSaved = pilotEdit = [];
    pilotError(
      /not found/i.test(e.message)
        ? ["這個 viewer 是更新前啟動的，還沒有 LLM 駕駛設定功能。到執行 viewer 的終端機按 Ctrl+C 停掉，再執行 ", el("code", { text: "uv run deckanvil viewer" }), "，然後重新整理這頁。"]
        : ["讀不到設定：" + e.message],
    );
  }
  if (!pilotEdit.some((p) => p.id === pilotCurrent)) pilotCurrent = pilotEdit[0]?.id ?? null;
  await loadCatalog();
  // 名稱跟預設名稱一樣的，換模型時名稱跟著換
  for (const p of pilotEdit) p._autoName = p.name === autoName(p);
  renderPilot();
}

let catalogSeq = 0; // 位址連改兩次時，比較晚回來的舊清單不能蓋掉新的

async function loadCatalog() {
  const seq = ++catalogSeq;
  const cur = currentPilot();
  const pick = (backend, key, fallback) => (cur?.backend === backend ? cur[key] : pilotEdit.find((p) => p.backend === backend)?.[key]) || fallback;
  const host = pick("ollama", "ollama_host", DEFAULT_HOST);
  const baseUrl = pick("openai", "base_url", DEFAULT_BASE_URL);
  let catalog;
  try {
    catalog = await api(`/api/pilot/models?host=${encodeURIComponent(host)}&base_url=${encodeURIComponent(baseUrl)}`);
  } catch (e) {
    catalog = { ollama: { ok: false, error: e.message, models: [] }, openai: { ok: false, error: e.message, models: [], base_url: baseUrl },
      ...Object.fromEntries(CLOUD.map((b) => [b, { models: [], credentials: { ok: false, hint: e.message } }])), efforts: [] };
  }
  if (seq !== catalogSeq) return;
  pilotCatalog = catalog;
  pilotCatalog.openai ||= { ok: false, error: "這個 viewer 是更新前啟動的，重新啟動 viewer 後才能用 OpenAI 相容伺服器", models: [], base_url: baseUrl };
  for (const b of CLOUD) pilotCatalog[b] ||= { models: [], credentials: { ok: false, hint: "這個 DeckAnvil 是更新前啟動的，重新啟動後才能用" } };
  const o = pilotCatalog.ollama;
  const oa = pilotCatalog.openai;
  const set = (key, ok, text) => Object.assign(document.querySelector(`[data-status="${key}"]`), { className: `type-status${ok ? " ok" : ""}`, textContent: text });
  set("ollama", o.ok && o.models.length, !o.ok ? "✗ 連不到 Ollama，要先安裝並打開它" : o.models.length ? `✓ 找到 ${o.models.length} 個模型` : "✗ Ollama 裡還沒有模型");
  set("openai", oa.ok && oa.models.length, oa.ollama ? `✗ ${oa.base_url} 是 Ollama` : !oa.ok ? `✗ 連不到 ${oa.base_url}` : oa.models.length ? `✓ ${oa.base_url} 有 ${oa.models.length} 個模型` : "✗ 伺服器上還沒有模型");
  for (const b of CLOUD) {
    const c = pilotCatalog[b].credentials;
    set(b, c.ok, c.ok ? `✓ 已偵測到憑證（${c.source}）` : "✗ 還沒有 API 憑證");
  }
}

function renderPilot() {
  renderPilotList();
  const p = currentPilot();
  const picking = pilotPicking || !pilotEdit.length;
  $("#pilot-picker").hidden = !picking;
  $("#pilot-picker-title").textContent = pilotEdit.length ? "要用哪一種 LLM？" : "還沒有駕駛。先選要用哪一種 LLM：";
  $("#pilot-picker-cancel").hidden = !pilotEdit.length;
  $("#pilot-new").hidden = picking;
  $("#pilot-form").hidden = picking || !p;
  fillKeyPanel(picking ? null : p);
  if (!picking && p) fillPilotForm();
}

function renderPilotList() {
  $("#pilot-list").replaceChildren(
    ...pilotEdit.map((p) =>
      el(
        "li",
        {},
        el(
          "button",
          { type: "button", "aria-current": p.id === pilotCurrent && !pilotPicking ? "true" : "false", onclick: () => selectPilot(p.id) },
          p.name || "（未命名）",
          p._dirty ? el("span", { class: "dirty", text: "●未儲存" }) : null,
          el("span", { class: "sub", text: `${BACKEND_SHORT[p.backend] || p.backend}・${p.model || "還沒選模型"}`
            + (p.stops && p.stops !== "minimal" ? `・停點${stopLevels().find((x) => x.id === p.stops)?.label || p.stops}` : "") }),
        ),
      ),
    ),
  );
}

function selectPilot(id) {
  pilotPicking = false;
  pilotCurrent = id;
  renderPilot();
}

function currentPilot() {
  return pilotEdit.find((p) => p.id === pilotCurrent) || null;
}

function ollamaModel(id) {
  return pilotCatalog?.ollama.models.find((m) => m.id === id) || null;
}

function autoName(p) {
  if (isCloud(p)) return (pilotCatalog?.[p.backend].models.find((m) => m.id === p.model)?.label || p.model || CLOUD_LABELS[p.backend]).replace(/（.*$/, "");
  if (p.backend === "openai") return p.model ? `${p.model}（OpenAI 相容）` : "OpenAI 相容伺服器";
  return p.model ? `本機 ${p.model}` : "本機模型";
}

function uniqueName(name, self) {
  let n = name;
  for (let i = 2; pilotEdit.some((x) => x !== self && x.name === n); i++) n = `${name} (${i})`;
  return n;
}

function modelOptions(p) {
  const opts = [];
  if (isCloud(p)) {
    for (const m of pilotCatalog?.[p.backend].models || []) opts.push(el("option", { value: m.id, text: m.label }));
  } else if (p.backend === "openai") {
    for (const m of pilotCatalog?.openai?.models || []) opts.push(el("option", { value: m.id, text: m.id }));
  } else {
    for (const m of pilotCatalog?.ollama.models || []) opts.push(el("option", { value: m.id, text: `${m.id}（${m.params || "?"}，${m.size_gb} GB）` }));
  }
  if (p.model && !opts.some((o) => o.value === p.model)) opts.unshift(el("option", { value: p.model, text: `${p.model}（目前找不到這個模型）` }));
  if (!p.model) opts.unshift(el("option", { value: "", text: "（請選擇）" }));
  return opts;
}

// 思考強度的選項依後端和模型而定：Ollama 的 gpt-oss 分 low／medium／high，其他會思考的模型只有開／關；
// OpenAI 相容伺服器看不出模型會不會思考，一律給 low／medium／high（模型不會思考時伺服器端會略過）
function effortOptions(p) {
  if (p.backend === "claude") return [["low", "low（最快、最便宜）"], ["medium", "medium（建議）"], ["high", "high"], ["xhigh", "xhigh"], ["max", "max（最慢、最貴）"]];
  if (isCloud(p)) return [["low", "low（最快、最便宜）"], ["medium", "medium（建議）"], ...(p.backend === "chatgpt" ? [["high", "high"], ["xhigh", "xhigh（最慢、最貴）"]] : [["high", "high（最慢、最貴）"]])];
  if (p.backend === "openai") return [["low", "low（最快）"], ["medium", "medium（建議）"], ["high", "high（最慢）"]];
  const m = ollamaModel(p.model);
  if (!m?.thinking) return null;
  if (p.model.startsWith("gpt-oss")) return [["low", "low（最快）"], ["medium", "medium（建議）"], ["high", "high（最慢）"]];
  return [["low", "不思考（最快）"], ["medium", "思考（建議）"]];
}

function fillPilotForm() {
  const p = currentPilot();
  const form = $("#pilot-form");
  // 試問的就是現在這一組、內容也沒改：結果留著，不然晚到的模型清單重畫時會把它藏起來
  if (pilotTested !== JSON.stringify(stripPilot(p))) pilotTested = null;
  $("#pf-test-result").hidden = !pilotTested;
  $("#pf-kind").textContent = BACKEND_LABELS[p.backend];
  for (const b of Object.keys(BACKEND_LABELS)) form.classList.toggle(`is-${b}`, p.backend === b);
  form.classList.toggle("is-cloud", isCloud(p));

  // 這個後端現在能不能用
  const o = pilotCatalog?.ollama;
  const oa = pilotCatalog?.openai;
  const c = isCloud(p) ? pilotCatalog?.[p.backend].credentials : null;
  let warn = null;
  if (p.backend === "ollama" && o && !o.ok)
    warn = [`連不到 Ollama（${p.ollama_host}）。先安裝並打開 Ollama，再重新整理這頁；如果 Ollama 在別台電腦，到「進階設定」改位址。`];
  else if (p.backend === "ollama" && o && !o.models.length)
    warn = ["Ollama 裡還沒有模型。在終端機執行 ", el("code", { text: "ollama pull gemma4:26b" }), "（或其他模型）下載後，重新整理這頁。"];
  else if (p.backend === "openai" && oa && !oa.ok)
    warn = [oa.ollama ? oa.error : `連不到 ${p.base_url}：先打開 LM Studio 的伺服器（Developer → Start Server）或 llama-server，再重新整理這頁；位址要包含 /v1。`];
  else if (p.backend === "openai" && oa && !oa.models.length) warn = ["伺服器上還沒有模型：先在 LM Studio 下載並載入模型（或用 llama-server 的 -m 指定），再重新整理這頁。"];
  else if (c && !c.ok) warn = [c.hint || `沒有偵測到 ${BACKEND_LABELS[p.backend]} 的憑證。`];
  $("#pf-warn").hidden = !warn;
  if (warn) $("#pf-warn").replaceChildren(...warn);

  $("#pf-model").replaceChildren(...modelOptions(p));
  $("#pf-model").value = p.model;
  const efforts = effortOptions(p);
  const effortField = $("#pf-effort").closest(".field");
  effortField.hidden = !efforts;
  if (efforts) {
    if (!efforts.some(([v]) => v === p.effort)) efforts.push([p.effort, p.effort]);
    $("#pf-effort").replaceChildren(...efforts.map(([v, t]) => el("option", { value: v, text: t })));
    $("#pf-effort").value = p.effort;
    $("#pf-effort-hint").textContent = isCloud(p) ? "想得越多越慢、越貴，通常也打得越好。"
      : p.backend === "openai" ? "會思考的模型（例如 gpt-oss）才有差別；不會思考的模型自動略過這個設定。" : "思考會慢一些，通常打得比較好。";
  }
  $("#pf-tactics").checked = !!p.tactics;
  showStops(p.stops || "minimal");
  // 模型清單可能在使用者打字的時候才回來：正在打的那一格不動，不然打到一半的字會被換掉
  const fill = (sel, value) => {
    if (document.activeElement !== $(sel)) $(sel).value = value;
  };
  fill("#pf-name", p.name);
  fill("#pf-instructions", p.instructions || "");
  fill("#pf-host", p.ollama_host);
  fill("#pf-base-url", p.base_url || DEFAULT_BASE_URL);
  fill("#pf-ctx", p.num_ctx);
  $("#pf-ctx-hint").textContent = p.backend === "openai"
    ? "填伺服器載入模型時設定的 context 長度（LM Studio 的 Context Length、llama-server 的 -c），至少 16384。用來決定 AI 報告和打牌指示能送多少；這裡改了不會改到伺服器。"
    : "一次決策約 4,000～7,000 token，16384 就夠；調大能放更長的打牌指示，但會多用顯示卡記憶體。";
  fill("#pf-timeout", p.timeout);
  fillParallel(p);
  updateModelHint();
  updateDirty();
}

// 跟 settings.server_key 一樣：OpenAI 相容伺服器和 Ollama 是位址（去掉結尾的 /），付費平台每個平台算一個
function serverKeyOf(p) {
  const strip = (u) => (u || "").trim().replace(/\/+$/, "");
  if (isCloud(p)) return p.backend;
  if (p.backend === "openai") return strip(p.base_url) || DEFAULT_BASE_URL;
  return strip(p.ollama_host) || DEFAULT_HOST;
}
const serverParallel = (key) => pilotServerEdit[key] ?? pilotServerSaved[key]?.parallel ?? 1;
const shortTime = (iso) => (iso ? iso.replace("T", " ").slice(5, 16).replace("-", "/") : "");

function fillParallel(p) {
  const key = serverKeyOf(p);
  const sel = $("#pf-parallel");
  if (!sel.options.length) sel.replaceChildren(...Array.from({ length: MAX_LLM_PARALLEL }, (_, i) => el("option", { value: String(i + 1), text: `${i + 1} 局` })));
  sel.value = String(serverParallel(key));
  sel.dataset.key = key;
  const s = pilotServerSaved[key];
  $("#pf-parallel-hint").textContent =
    (isCloud(p) ? `所有 ${CLOUD_LABELS[p.backend].replace(" API", "")} 駕駛共用` : `這台伺服器（${key}）的所有駕駛共用`) +
    "；對打和店家賽加起來最多同時這麼多局用到它，有 LLM 的對打一次最多「同時局數 × 10」局。" +
    "每局同時只有一個請求在等 LLM，所以這也是伺服器同時要處理幾個請求，跟停點無關（停點只影響一局打多久）。" +
    (isCloud(p) ? "上限看你的 API 用量等級；同時跑越多費用不變，只是比較快。" : "") +
    (p.backend === "ollama" ? "Ollama 預設同時處理的請求數有限，要同時跑好幾局時要調 OLLAMA_NUM_PARALLEL。" : "") +
    (s?.used ? `目前用了 ${s.used} 個（${holdersText(s.holders)}）。` : "");
  const box = $("#pf-parallel-check");
  const c = s?.checked;
  box.hidden = !c;
  if (c) {
    box.replaceChildren(el("details", {},
      el("summary", { text: `上次偵測 ${shortTime(c.time)}：建議 ${c.recommended} 局${c.probe ? "（有實測）" : "（只讀伺服器設定）"}` }),
      el("ul", {}, ...(c.reasons || []).map((t) => el("li", { text: t })))));
  }
}

function updateModelHint() {
  const p = currentPilot();
  const hint = $("#pf-model-hint");
  let text = "";
  if (p.backend === "ollama") {
    const m = ollamaModel(p.model);
    if (m) {
      text = `${m.params || "?"} 參數、${m.quant || "?"} 量化、${m.size_gb} GB${m.thinking ? "，會先思考再回答" : "，不會思考"}。`;
      if (m.size_gb > 15) text += "顯示卡記憶體比檔案小時，有一部分會改用 CPU 跑，速度會變慢。";
    } else if (!p.model) text = "選一個已下載的模型。";
  } else if (p.backend === "openai") {
    text = p.model ? "伺服器上的模型。context 長度要在伺服器那邊設成 16384 以上，不然長一點的盤面會被截斷。" : "選一個伺服器上的模型。";
  } else if (p.backend === "claude") {
    text = "Sonnet 是速度和品質的平衡點；Opus 打得最好但約貴一倍；Haiku 最便宜。";
  } else if (isCloud(p)) {
    const price = pilotCatalog?.prices?.[p.model.replace(/-\d{4}-\d{2}-\d{2}$/, "")];
    text = price ? `每百萬 token 約 $${price.input}（輸入）、$${price.output}（輸出，包含思考）；實際金額以平台的帳單為準。`
      : p.model ? "DeckAnvil 沒有這個模型的價格，不會算費用，請看平台的帳單。" : "";
    if (!pilotCatalog?.[p.backend].credentials.ok) text += "測試連線之後，會列出你的帳號能用的模型。";
  }
  hint.textContent = text;
}

function updateDirty() {
  const p = currentPilot();
  $("#pf-dirty").hidden = !p?._dirty;
  renderPilotList();
}

function readPilotForm() {
  const p = currentPilot();
  if (!p || $("#pilot-form").hidden) return;
  const before = JSON.stringify(p);
  const keyBefore = serverKeyOf(p);
  const model = $("#pf-model").value;
  const name = $("#pf-name").value.trim();
  if (name !== p.name) p._autoName = false;
  Object.assign(p, {
    name,
    model,
    effort: $("#pf-effort").closest(".field").hidden ? p.effort : $("#pf-effort").value,
    ollama_host: $("#pf-host").value.trim() || DEFAULT_HOST,
    base_url: $("#pf-base-url").value.trim() || DEFAULT_BASE_URL,
    num_ctx: Number($("#pf-ctx").value) || 16384,
    timeout: Number($("#pf-timeout").value) || DEFAULT_TIMEOUT[p.backend],
    instructions: $("#pf-instructions").value,
    stops: stopLevels()[Number($("#pf-stops").value)]?.id || "minimal",
  });
  if ($("#pf-tactics").checked) p.tactics = true;
  else delete p.tactics;
  if (p._autoName) p.name = uniqueName(autoName(p), p);
  if (JSON.stringify(p) !== before) p._dirty = true;
  // 同時跑幾局：換了伺服器位址時選單還是舊伺服器的值，等 fillPilotForm 重填，不要算到新伺服器上
  const key = serverKeyOf(p);
  if (key === keyBefore && $("#pf-parallel").dataset.key === key) {
    const n = Number($("#pf-parallel").value) || 1;
    if (n !== serverParallel(key)) p._dirty = true;
    if (n === (pilotServerSaved[key]?.parallel ?? 1)) delete pilotServerEdit[key];
    else pilotServerEdit[key] = n;
  }
}

$("#pilot-form").addEventListener("input", (e) => {
  if (["pf-model", "pf-host", "pf-base-url"].includes(e.target.id)) return; // change 事件處理
  readPilotForm();
  if (e.target.id === "pf-stops") showStops(currentPilot().stops);
  updateDirty();
});

$("#pf-model").addEventListener("change", () => {
  const p = currentPilot();
  readPilotForm();
  // 換了模型，思考強度的選項可能不同（例如從 gpt-oss 換到 gemma）
  const efforts = effortOptions(p);
  if (efforts && !efforts.some(([v]) => v === p.effort)) p.effort = "medium";
  fillPilotForm();
});

for (const id of ["#pf-host", "#pf-base-url"]) {
  $(id).addEventListener("change", async () => {
    readPilotForm();
    updateDirty();
    const p = currentPilot();
    if (p) $(id).value = id === "#pf-host" ? p.ollama_host : p.base_url; // 清空時填回預設的位址
    await loadCatalog();
    if (currentPilot()) fillPilotForm(); // 等的時候可能把駕駛刪光了
  });
}

async function addPilot(backend) {
  await pilotLoading; // 設定和模型清單還沒讀回來就按了：先等，不然新增的會被蓋掉，模型也是空的
  if ($("#pilot-picker").hidden) return; // 等的時候按了取消，或連按了兩下
  const first = { ollama: pilotCatalog?.ollama.models[0]?.id, openai: pilotCatalog?.openai?.models[0]?.id, claude: "claude-sonnet-5-5",
    chatgpt: pilotCatalog?.chatgpt.models[0]?.id, gemini: pilotCatalog?.gemini.models[0]?.id };
  const p = {
    id: Math.random().toString(36).slice(2, 10),
    backend,
    model: first[backend] || "",
    effort: "medium",
    num_ctx: 16384,
    timeout: DEFAULT_TIMEOUT[backend],
    ollama_host: DEFAULT_HOST,
    base_url: pilotCatalog?.openai?.base_url || DEFAULT_BASE_URL,
    instructions: "",
    stops: "minimal",
    _new: true,
    _dirty: true,
    _autoName: true,
  };
  p.name = uniqueName(autoName(p), p);
  pilotEdit.push(p);
  pilotCurrent = p.id;
  pilotPicking = false;
  renderPilot();
  $("#pf-msg").textContent = "確認設定後按「儲存」。";
}

// ---------- 付費平台的 API key。金鑰只往伺服器送，網頁問得到的只有「有沒有存」

let keyPlatform = null; // 面板現在顯示哪個平台
let keyReplacing = false; // 已經有金鑰，按了「更換」
let keyBusy = false;

function keyMessage(text, kind = "") {
  $("#key-msg").textContent = text;
  $("#key-msg").className = `small ${kind}`;
}

function fillKeyPanel(p) {
  const platform = isCloud(p) ? p.backend : null;
  if (platform !== keyPlatform) {
    // 換了平台：貼到一半的金鑰一定要清掉，不然會送到別的平台
    $("#key-input").value = "";
    keyReplacing = false;
    keyMessage("");
    keyPlatform = platform;
  }
  const info = platform && pilotCatalog?.[platform];
  const keys = pilotCatalog?.keys;
  $("#key-panel").hidden = !info || !keys;
  if (!info || !keys) return;
  const saved = keys.saved[platform];
  const state = $("#key-state");
  $("#key-title").textContent = `${info.label} 的 API key`;
  state.classList.toggle("ok", !!info.credentials.ok);
  state.textContent = saved ? `✓ 已存在 ${keys.vault}。這裡不會再顯示內容，只能更換或刪除。`
    : keys.problem ? keys.problem + "。"
    : info.credentials.ok ? `✓ 現在用的是：${info.credentials.source}。也可以在這裡貼上另一組，會優先使用。` : "還沒有貼上 API key。";
  $("#key-form").hidden = !!keys.problem || (saved && !keyReplacing);
  $("#key-label").textContent = saved ? "貼上新的 API key（測試成功才會換掉原本的）" : "貼上 API key";
  $("#key-cancel").hidden = !saved;
  $("#key-actions").hidden = !saved || keyReplacing;
  for (const id of ["#key-save", "#key-cancel", "#key-test", "#key-replace", "#key-delete", "#key-input"]) $(id).disabled = keyBusy;
  const link = (href, text) => el("a", { href, target: "_blank", rel: "noopener noreferrer", text });
  $("#key-notes").replaceChildren(
    el("li", {}, info.billing, "一局會問很多次，建議先", link(info.limits_url, "在平台設用量上限"), "。"),
    el("li", {}, "還沒有金鑰的話，", link(info.key_url, "到平台建立一組"), "。"),
    el("li", {}, `金鑰存在這台電腦的 ${keys.vault}，不會寫進設定檔、對局紀錄或匯出檔，而且只會送到 ${info.label} 的官方網址。`),
    ...(platform === "claude" ? [el("li", {}, "有好幾種憑證時，照這個順序用第一個找到的：這裡存的 API key → 環境變數 ANTHROPIC_API_KEY → ANTHROPIC_AUTH_TOKEN → ant auth login。")] : []),
  );
}

async function keyAction(waiting, done, path, opts) {
  const platform = keyPlatform;
  if (!platform || keyBusy) return;
  keyBusy = true;
  keyMessage(waiting, "muted");
  fillKeyPanel(currentPilot());
  let text, kind;
  try {
    const r = await api(`/api/pilot/keys/${platform}${path}`, opts);
    [text, kind] = r.ok ? [done(pilotCatalog[platform].label), "ok"] : [r.error, "err"];
    if (r.ok) keyReplacing = false;
    if (r.ok) await loadCatalog();
  } catch (e) {
    [text, kind] = ["失敗：" + e.message, "err"];
  } finally {
    keyBusy = false;
  }
  if (platform === keyPlatform) keyMessage(text, kind);
  readPilotForm(); // 等的時候改了表單：先收下來，重畫才不會蓋掉
  renderPilot();
}

const ASK_NEXT = "還沒有真的問過模型，請按下面的「試問一題」確認。"; // 測試連線只問模型清單，額度用完也會成功
$("#key-form").addEventListener("submit", (e) => {
  e.preventDefault();
  const key = $("#key-input").value.trim();
  $("#key-input").value = ""; // 不管成不成功都不留在畫面上
  if (!key) return keyMessage("還沒有貼上 API key。", "err");
  keyAction("連線測試中…", (name) => `✓ 連上 ${name} 了，金鑰已經存好。${ASK_NEXT}`, "", { method: "PUT", body: { key } });
});
$("#key-test").addEventListener("click", () => keyAction("連線測試中…", (name) => `✓ 連上 ${name} 了，這組金鑰可以用。${ASK_NEXT}`, "/test", { method: "POST", body: {} }));
$("#key-replace").addEventListener("click", () => {
  keyReplacing = true;
  keyMessage("");
  fillKeyPanel(currentPilot());
  $("#key-input").focus();
});
$("#key-cancel").addEventListener("click", () => {
  keyReplacing = false;
  $("#key-input").value = "";
  keyMessage("");
  fillKeyPanel(currentPilot());
});
$("#key-delete").addEventListener("click", () => {
  if (!confirm(`刪除存在這台電腦的 ${pilotCatalog[keyPlatform].label} 金鑰？平台上的那一組不會被停用，不用了要到平台刪除。`)) return;
  keyAction("刪除中…", () => "已經從這台電腦刪除。", "", { method: "DELETE" });
});

document.querySelectorAll(".pilot-type").forEach((b) => b.addEventListener("click", () => addPilot(b.dataset.backend)));
$("#pilot-new").addEventListener("click", () => {
  pilotPicking = true;
  $("#pf-msg").textContent = "";
  renderPilot();
});
$("#pilot-picker-cancel").addEventListener("click", () => {
  pilotPicking = false;
  renderPilot();
});

const stripPilot = (p) => Object.fromEntries(Object.entries(p).filter(([k]) => !k.startsWith("_")));

// 只存目前這一組；其他還沒存的改動留在畫面上。servers：{伺服器 key: {parallel}}，同時局數一起存
async function putPilots(profiles, servers = null) {
  const data = await api("/api/pilot/profiles", { method: "PUT", body: { profiles: profiles.map(stripPilot), servers } });
  pilotSaved = data.profiles;
  if (data.servers) pilotServerSaved = data.servers;
  return data.profiles;
}

$("#pilot-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  readPilotForm();
  const p = currentPilot();
  if (!p) return;
  if (!p.model) {
    $("#pf-msg").textContent = "還沒選模型。";
    return;
  }
  const next = pilotSaved.some((x) => x.id === p.id) ? pilotSaved.map((x) => (x.id === p.id ? p : x)) : [...pilotSaved, p];
  const key = serverKeyOf(p);
  const sent = JSON.stringify(stripPilot(p));
  const parallel = serverParallel(key);
  try {
    const saved = await putPilots(next, { [key]: { parallel } });
    // 存的時候又改了：存好的是按下去那時候的內容，之後改的留著，還是「沒儲存」
    const sel = $("#pf-parallel");
    const picked = sel.dataset.key === key ? Number(sel.value) : (pilotServerEdit[key] ?? parallel);
    if (picked === parallel) delete pilotServerEdit[key];
    else pilotServerEdit[key] = picked;
    p._new = false;
    p._dirty = picked !== parallel || JSON.stringify(stripPilot(p)) !== sent;
    if (!p._dirty) Object.assign(p, saved.find((x) => x.id === p.id));
    if (currentPilot()) fillParallel(currentPilot());
    $("#pf-msg").textContent = p._dirty ? "已儲存；存的時候又改的內容還沒儲存。" : "已儲存，可以到「對打」頁選這個駕駛了。";
    updateDirty();
  } catch (err) {
    $("#pf-msg").textContent = "沒有儲存：" + err.message;
  }
});

$("#pf-delete").addEventListener("click", async () => {
  const p = currentPilot();
  if (!p) return;
  if (!p._new) {
    if (!confirm(`刪除「${p.name}」這個駕駛？`)) return;
    try {
      await putPilots(pilotSaved.filter((x) => x.id !== p.id));
    } catch (err) {
      $("#pf-msg").textContent = "刪除失敗：" + err.message;
      return;
    }
  }
  pilotEdit = pilotEdit.filter((x) => x.id !== p.id);
  pilotCurrent = pilotEdit[0]?.id ?? null;
  $("#pf-msg").textContent = p._new ? "" : `已刪除「${p.name}」。`;
  renderPilot();
});

window.addEventListener("beforeunload", (e) => {
  if (pilotEdit.some((p) => p._dirty) && !appQuitting) e.preventDefault();
});

// ---------- 偵測可以同時跑幾局（pilot.capacity）。關掉對話框時偵測還在跑，再打開接著看

let capRunning = false;
let capKey = null; // 這次偵測的伺服器 key
let capRecommended = 0;

function capReset(p) {
  capKey = serverKeyOf(p);
  capRecommended = 0;
  $("#cap-server").textContent = isCloud(p) ? BACKEND_LABELS[p.backend] : capKey;
  $("#cap-intro").hidden = false;
  const paid = isCloud(p); // 實測會花錢，不提供
  $("#cap-probe-row").hidden = paid;
  $("#cap-probe").checked = !paid;
  for (const id of ["#cap-busy", "#cap-progress", "#cap-levels", "#cap-result", "#cap-force", "#cap-apply"]) $(id).hidden = true;
  $("#cap-start").hidden = false;
  $("#cap-levels tbody").replaceChildren();
}

$("#pf-detect").addEventListener("click", () => {
  readPilotForm();
  updateDirty();
  const p = currentPilot();
  if (!p) return;
  if (!capRunning) capReset(p);
  $("#cap-dialog").showModal();
});
$("#cap-cancel").addEventListener("click", () => $("#cap-dialog").close());
$("#cap-start").addEventListener("click", () => startCapacity(false));
$("#cap-force").addEventListener("click", () => startCapacity(true));
$("#cap-apply").addEventListener("click", () => {
  const p = currentPilot();
  $("#cap-dialog").close();
  if (!p || !capRecommended) return;
  if (serverKeyOf(p) !== capKey) {
    $("#pf-msg").textContent = "伺服器位址改過了，這次偵測的建議值沒有套用。";
    return;
  }
  $("#pf-parallel").value = String(capRecommended);
  readPilotForm();
  updateDirty();
  $("#pf-msg").textContent = `已套用建議值 ${capRecommended} 局，按「儲存」才會生效。`;
});

function capLevelRow(lv) {
  const notes = [];
  if (lv.errors?.length) notes.push(`${lv.errors.length} 題出錯`);
  if (lv.queue_avg > 0) notes.push(`排隊平均 ${lv.queue_avg} 題`);
  if (lv.preemptions) notes.push(`被搶占 ${lv.preemptions} 次`);
  if (lv.requests) notes.push(`${lv.requests} 題`);
  return el("tr", {}, el("td", { text: String(lv.n) }), el("td", { text: String(Math.round(lv.tok_s)) }),
    el("td", { text: String(Math.round(lv.per_req)) }), el("td", { text: lv.decide ? `${Math.round(lv.decide)} 秒` : "—" }),
    el("td", { text: notes.join("、") }));
}

function capRender(job) {
  $("#cap-progress").hidden = job.status !== "running";
  $("#cap-progress").textContent = job.message;
  $("#cap-levels").hidden = !job.levels.length;
  $("#cap-levels tbody").replaceChildren(...job.levels.map(capLevelRow));
  if (job.status === "running") return;
  const box = $("#cap-result");
  box.hidden = false;
  box.classList.toggle("err", job.status !== "done");
  if (job.status !== "done") {
    box.textContent = "偵測失敗：" + job.message;
    return;
  }
  capRecommended = job.recommended || 0;
  box.replaceChildren(
    el("b", { text: capRecommended ? `建議同時跑 ${capRecommended} 局` : "沒辦法建議" }),
    el("ul", {}, ...job.reasons.map((t) => el("li", { text: t }))),
    ...job.warnings.map((t) => el("div", { class: "warn", text: "⚠ " + t })),
  );
  $("#cap-apply").hidden = !capRecommended;
  $("#cap-apply").textContent = `套用 ${capRecommended} 局`;
  // 伺服器記下了這次的結果，畫面上的「上次偵測」也跟著更新
  pilotServerSaved[capKey] = { ...(pilotServerSaved[capKey] || { parallel: 1, used: 0, holders: {} }),
    checked: { time: job.time, recommended: job.recommended, probe: job.probe, reasons: job.reasons } };
  const p = currentPilot();
  if (p && serverKeyOf(p) === capKey && !$("#pilot-form").hidden) fillParallel(p);
}

async function startCapacity(force) {
  const p = currentPilot();
  if (!p || capRunning) return;
  $("#cap-start").hidden = $("#cap-force").hidden = $("#cap-busy").hidden = true;
  $("#cap-result").hidden = true;
  $("#cap-progress").hidden = false;
  $("#cap-progress").textContent = "讀伺服器設定…";
  capRunning = true;
  try {
    let job = await api("/api/pilot/capacity", { method: "POST", body: { profile: stripPilot(p), probe: $("#cap-probe").checked, force } });
    if (job.status === "busy") {
      $("#cap-progress").hidden = true;
      $("#cap-busy").hidden = false;
      $("#cap-busy").textContent = `伺服器上現在有 ${job.busy} 個請求在跑，可能是別人在用；這時候實測，測出來的數字會偏低。等它空下來再測比較準。`;
      $("#cap-force").hidden = false;
      return;
    }
    $("#cap-intro").hidden = true;
    while (job.status === "running") {
      capRender(job);
      await new Promise((r) => setTimeout(r, 700));
      job = await api(`/api/pilot/capacity/${job.id}`);
    }
    capRender(job);
  } catch (e) {
    $("#cap-progress").hidden = true;
    $("#cap-result").hidden = false;
    $("#cap-result").classList.add("err");
    $("#cap-result").textContent = "偵測失敗：" + e.message;
    $("#cap-start").hidden = false;
  } finally {
    capRunning = false;
  }
}

$("#pf-test").addEventListener("click", async (e) => {
  readPilotForm();
  updateDirty();
  const p = currentPilot();
  if (!p) return;
  const btn = e.currentTarget;
  const box = $("#pf-test-result");
  pilotTested = JSON.stringify(stripPilot(p));
  btn.disabled = true;
  box.hidden = false;
  box.replaceChildren(el("span", { class: "muted", text: isCloud(p) ? "試問中…" : "試問中…第一次要把模型載入顯示卡，可能要 30 秒到 1 分鐘。" }));
  try {
    const r = await api("/api/pilot/test", { method: "POST", body: stripPilot(p) });
    if (r.error && !r.choice) {
      box.replaceChildren(el("div", { class: "err", text: "失敗：" + r.error }));
      return;
    }
    const verdict = r.matches_expected ? "✓ 答對了" : r.ok ? "△ 合法，但跟預期不同" : "✗ 回答不合法";
    box.replaceChildren(...[
      el("div", { class: "muted small" }, "題目：對手剩 3 點生命，你手上有 Lightning Strike 和 4 張未橫置的山。預期：" + r.expected.text),
      el("div", {}, el("b", { text: verdict }), ` — ${r.seconds} 秒${r.cost ? `，$${r.cost.toFixed(4)}` : ""}${r.usage?.input_tokens ? `，輸入 ${r.usage.input_tokens} token、輸出 ${r.usage.output_tokens} token` : ""}`),
      el("div", {}, "選擇：", el("b", { text: r.choice })),
      el("div", { class: "muted" }, "理由：" + (r.reason || "（沒有）")),
      r.error ? el("div", { class: "err small", text: r.error }) : null,
      r.prompt ? el("details", {}, el("summary", { text: "看送給模型的 prompt" }), el("pre", { text: r.prompt })) : null,
    ].filter(Boolean));
  } catch (err) {
    box.replaceChildren(el("div", { class: "err", text: "失敗：" + err.message }));
  } finally {
    btn.disabled = false;
  }
});

loadRuns();
