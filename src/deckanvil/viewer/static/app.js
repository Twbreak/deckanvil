"use strict";

const $ = (sel) => document.querySelector(sel);
const LABELS = ["我方", "對手"];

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

function store(key, value) {
  try {
    if (value === undefined) return localStorage.getItem(key);
    localStorage.setItem(key, value);
  } catch {
    return null;
  }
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
  if (name === "battle" || name === "decks") loadDecks();
  if (name === "battle") loadPilotOptions().finally(resumeBattle);
  if (name === "settings") showSettings(sub || store("deckanvil.settingsTab") || "display");
  if (name === "replay") loadRuns();
}
document.querySelectorAll(".tabs button").forEach((b) => b.addEventListener("click", () => showTab(b.dataset.tab)));

function showSettings(sub) {
  if (!document.getElementById(`sub-${sub}`)) sub = "display";
  store("deckanvil.settingsTab", sub);
  document.querySelectorAll("#tab-settings .subtabs button").forEach((b) => b.setAttribute("aria-selected", b.dataset.sub === sub));
  document.querySelectorAll(".settings-pane").forEach((p) => p.classList.toggle("active", p.id === `sub-${sub}`));
  if (sub === "pilot") (pilotLoaded ? loadCatalog().then(renderPilot) : loadPilotSettings());
  if (sub === "language") {
    loadGlossary();
    Translate.availability().then(() => renderTrStatus());
  }
  if (sub === "cache") loadCaches();
  if (sub === "battle") renderBulkSettings();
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
  const names = Object.keys(cardInfo);
  for (const n of names) delete cardInfo[n];
  await loadCardInfo(names).catch(() => {});
  refreshCards();
  if (typeof renderDeckList === "function") renderDeckList();
  if (typeof renderDeckView === "function") renderDeckView();
}

// 翻譯好了或語言換了：重畫牌桌、詳細資料、結果列表
function refreshCards() {
  renderBoard();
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
  try {
    const g = await api("/api/glossary");
    $("#gl-path").textContent = g.path;
    if (glText.value === glSaved) glText.value = g.text; // 編輯中還沒存的內容不蓋掉
    glSaved = g.text;
    Translate.setGlossary(g.text);
    $("#gl-msg").textContent = !g.default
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
loadGlossary();
Translate.availability().then(() => {
  renderTrStatus();
  refreshDetail(); // 機翻按鈕依結果啟用或停用
});

// ------------------------------------------------------------------ 卡牌資料

const cardInfo = {};

async function loadCardInfo(names) {
  const need = [...new Set(names)].filter((n) => n && !(n in cardInfo));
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
  const t = info.type_line || "";
  if (/\bLand\b/.test(t) && !/Creature/.test(t)) return "c-land";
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

// 讀結果清單。selectId：直接進入那個結果（對打頁跳過來時用）；view：進去看回放還是分析，局由呼叫的人開
async function loadRuns(selectId, view) {
  let data;
  try {
    data = await api("/api/runs");
  } catch (e) {
    $("#rg-list").replaceChildren(el("p", { class: "empty", text: "讀不到結果：" + e.message }));
    return;
  }
  // 依建立時間排序（資料夾名稱 replay-／forge- 開頭不同，照名稱排會把兩種分開）
  const old = new Map(runs.map((r) => [r.id, r]));
  runs = data.sort((a, b) => (b.created || "").localeCompare(a.created || ""));
  for (const r of runs) {
    // 清單只有摘要；已經讀過每一局、局數也沒變（不是錄製中）的結果直接沿用，不用重讀
    const prev = old.get(r.id);
    if (prev?.games && prev.games.length === r.game_count) r.games = prev.games;
  }
  await loadCardInfo(runs.flatMap((r) => r.pairings.flatMap((p) => p.decks.map((d) => d.cover)))).catch(() => {});
  if (selectId && runs.some((r) => r.id === selectId)) return enterRun(selectId, null, false, view);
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
const visibleRunIds = () => [...new Set([...document.querySelectorAll("#rg-list .rc")].map((c) => c.dataset.run))];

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
    tile.classList.add("has-img");
    tile.append(img);
  } else if (info) {
    tile.append(manaCost(info.mana_cost));
  }
  tile.append(el("span", { class: "rc-art-name", text: name ? shownName(name, info) : "找不到牌表" }));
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
    const short = pilots.map((x) => (x === "Forge AI" ? "Forge AI" : "LLM")).join(" 對 ");
    tags.push(el("span", { class: "rc-tag llm", text: short, title: `我方駕駛：${pilots[0]}\n對手駕駛：${pilots[1]}` }));
  }
  if (run.pairings.length > 1) tags.push(el("span", { class: "rc-tag", text: `同一批 ${run.pairings.length} 組對戰` }));
  if (run.cancelled) tags.push(el("span", { class: "rc-tag", text: "中途停止" }));
  return el("div", { class: "rc-tags" }, ...tags);
}

function runCard({ run, p, i }) {
  // 選取模式時點卡片是勾選，按住 Shift 可以一次勾一段
  const open = (e) => (rgSel.mode ? toggleRun(run.id, e.shiftKey) : enterRun(run.id, i, true));
  return el(
    "div",
    {
      class: `rc${run.id === store("deckanvil.run") ? " last" : ""}`,
      role: "button",
      tabindex: 0,
      "data-run": run.id,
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
    ),
  );
}

function renderGallery(scrollToLast = false) {
  const list = $("#rg-list");
  const total = runs.reduce((n, r) => n + r.pairings.length, 0);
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
    if (rgFilter.kind && run.kind !== rgFilter.kind) continue;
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

// 沒有在看這組對戰的局就開第一局（回放畫面才開；分析畫面等切回回放時再開）
function openPairingGame(run) {
  const p = run?.pairings[pairingIdx];
  if (p?.first && !(current?.run === run.id && gameInPairing(run, p, current.game))) openGame(run.id, p.first);
}

function setRunView(view, { openFirst = true } = {}) {
  runView = RUN_VIEWS.includes(view) ? view : "replay";
  store("deckanvil.runView", runView);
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
  const same = runId === id;
  if (!same) clearReplay();
  runId = id;
  // 換了結果就從第一組開始；以前會沿用上一個結果的組別，標頭顯示成別組的牌組
  pairingIdx = idx ?? (same && pairingIdx < run.pairings.length ? pairingIdx : 0);
  store("deckanvil.run", id);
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
  setRunView(view, { openFirst });
  const p = run.pairings[pairingIdx];
  if (p && !inAnalysis()) scrollToPairing(p);
}

function scrollToPairing(p) {
  if (!p?.first) return;
  const li = document.querySelector(`#game-list .game[data-id="${CSS.escape(p.first)}"]`);
  (li?.previousElementSibling?.classList.contains("matchup") ? li.previousElementSibling : li)?.scrollIntoView({ block: "start" });
}

function backToRuns() {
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
  head.replaceChildren(
    el("div", { class: "rh-cover" }, coverTile(p.decks[0], 0, { preview: false }), coverTile(p.decks[1], 1, { preview: false })),
    el("div", { class: "rh-names" }, deckLabel(p, 0), el("span", { class: "rh-vs muted", text: "vs" }), deckLabel(p, 1)),
    wlBar(p),
    el("div", { class: "rh-record", text: recordText(p) }),
    el("div", { class: "muted small", text: [timeLabel(run.created, true), `${p.games} 局`].filter(Boolean).join("・") }),
    runTags(run),
    el("div", { class: "rh-id muted small", text: run.id, title: "結果資料夾（results/ 底下）" }),
  );
}

function renderRun() {
  const run = runs.find((r) => r.id === runId);
  if (!run) return;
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
  const cur = document.querySelector(`#log li[data-i="${step}"]`);
  if (cur) cur.scrollIntoView({ block: "nearest" });
}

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
  return [c.name, !!c.tapped, !!c.sick, !!c.token, !!c.faceDown, c.power, c.toughness, c.damage || 0,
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
  if (selected && selected.card.id === c.id) cls.push("selected");
  const art = opts.images.checked && opts.tableArt.checked && info && !c.faceDown && !c.token;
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
      title: [name !== c.name && !c.faceDown ? `${name}（${c.name}）` : c.name, c.tapped ? "橫置" : "", ...flags].filter(Boolean).join("・"),
      style: art ? `--art: url("${imageUrl(info.name, "art_crop", faceOf(info, c.name))}")` : null,
      onclick: () => {
        hidePreview();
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
  if (info && !c.faceDown && !c.token) attachPreview(node, info, c.name);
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
  if (shownDetail?.card) showDetail(shownDetail.card);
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

function showDetail(arg) {
  shownDetail = { card: arg };
  const { card, zone } = arg;
  const info = cardInfo[card.name];
  const d = $("#detail");
  const zh = info && card.name ? Translate.detail(info) : null;
  const name = card.name ? shownName(card.name, info) : "（牌面朝下）";
  const zhType = info ? Translate.type(info, card.name) : null;
  const body = [el("div", { class: "d-head" }, el("h3", { text: name }), info ? manaCost(info.mana_cost) : null)];
  if (card.name && name !== card.name) body.push(el("div", { class: "d-en muted small", text: card.name }));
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
  if (opts.images.checked && card.name && !card.token && info) {
    const faces = info.dfc ? ["front", "back"] : ["front"];
    const up = faceOf(info, card.name);
    const frames = faces.map((face, i) => {
      const frame = newFrame(info.dfc && face === up ? "face-up" : "");
      loadIntoFrame(frame, info.name, face, frameLabel(info, i));
      return frame;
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
            if (cardInfo[c.name] && !c.token) attachPreview(li, cardInfo[c.name], c.name);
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
const DECK_MIME = "application/x-deckanvil-deck"; // 拖曳牌組卡片時帶的資料
const collapsedGroups = new Set((() => {
  try {
    return JSON.parse(store("deckanvil.collapsedGroups") || "[]");
  } catch {
    return [];
  }
})());

async function loadDecks() {
  await groupSaving; // 分組還在存就先等：不然讀回來的是舊的，畫面會跳回去
  try {
    [decks, deckGroups] = await Promise.all([
      api("/api/decks"),
      api("/api/deck-groups").then((r) => r.groups).catch(() => deckGroups), // 分組讀不到不擋住牌組
    ]);
    groupsConfirmed = deckGroups;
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
  await loadCardInfo(decks.map((d) => d.cover)).catch(() => {});
  renderDeckList();
  if (deckMode !== "library") renderDeckHead();
}

// 一副牌的小卡片：代表牌當封面，加上名稱、顏色、張數、檔名。牌組庫和對打頁的選牌視窗共用；
// seat 決定封面底線的顏色（選對手牌組時是紅色），onPick 沒給就是不能選（例如張數不合法，不能拿來對打）；
// draggable：牌組庫裡可以拖到別的分組
function deckCard(d, { active = false, onPick = null, tag = null, preview = true, seat = 0, draggable = false } = {}) {
  const pick = onPick
    ? {
        role: "button",
        tabindex: 0,
        "aria-label": `${d.name}，${d.path}${tag ? `，${tag}` : ""}`,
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
    { class: `dk${active ? " active" : ""}${onPick ? "" : " blocked"}`, ...pick, ...drag },
    el("div", { class: "dk-cover" }, coverTile(d, seat, { preview })),
    el(
      "div",
      { class: "dk-body" },
      el("div", { class: "dk-name" }, el("span", { text: d.name }), d.colors ? manaCost([...d.colors].map((c) => `{${c}}`).join("")) : null),
      el("div", { class: "muted small", text: d.error ? "讀不到檔案" : `主牌 ${d.main ?? "?"}${d.side ? `・備牌 ${d.side}` : ""}${d.manual ? "・手動代表牌" : ""}` }),
      el("div", { class: "dk-path muted small", text: d.path.replace(/^decks\//, ""), title: d.path }),
      tag ? el("div", { class: "dk-tag small", text: tag }) : null,
      d.problem ? el("div", { class: "err small", text: `⚠ ${d.problem}，不能用來對打` }) : null,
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
  if (!decks.length && !deckGroups.length) {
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

function saveGroups(next) {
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

function addGroup() {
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

function showDeckMode(mode) {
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
  let d;
  try {
    d = await api(`/api/decks/${encodeDeckPath(path)}`);
  } catch (e) {
    libMessage(`讀不到 ${path}：${e.message}`, "err");
    return;
  }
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
        r.forge_checked ? resultList("Forge 沒有這些牌（對打會失真）：", r.forge_missing, "err") : el("p", { class: "muted", text: "找不到 Forge，略過 Forge 卡牌檢查" }),
        resultList("Forge 標記 AI 不會用（勝率會偏低）：", r.ai_weak, "warn"),
      ].filter(Boolean),
    );
    await loadCardInfo(r.cards.map((c) => c.name)).catch(() => {});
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
async function afterSave(path, text, message, groupId) {
  deckPath = path;
  deckAsFrom = null;
  deckSaved = text;
  await loadDecks();
  if (groupId) await setDeckGroup(path, groupId);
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
  const body = editing ? { text, path: deckPath } : { text, filename: $("#deck-filename").value || null, overwrite };
  try {
    const r = await api("/api/decks", { method: "POST", body });
    await afterSave(r.path, text, editing ? "已儲存修改" : `已${deckAsFrom ? "另存" : "儲存"}到 ${r.path}`, editing ? null : newDeckGroup);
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
window.addEventListener("beforeunload", (e) => {
  if (deckDirty()) {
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
let pilotProfiles = [];

// ---------- 雙方牌組：代表牌卡片，點一下開選牌視窗（這頁只是選牌組，不顯示卡圖預覽）

const BT_SIDES = {
  mine: { input: "#battle-mine", button: "#bt-mine-deck", seat: 0, key: "deckanvil.mine" },
  opp: { input: "#battle-opp", button: "#bt-opp-deck", seat: 1, key: "deckanvil.opp" },
};

function renderBattleDecks() {
  for (const s of Object.values(BT_SIDES)) {
    const d = decks.find((x) => x.path === $(s.input).value);
    const btn = $(s.button);
    btn.classList.toggle("empty", !d);
    btn.setAttribute("aria-label", d ? `${LABELS[s.seat]}牌組：${d.name}，按一下更換` : `選擇${LABELS[s.seat]}牌組`);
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
      ),
      el("span", { class: "bt-change", "aria-hidden": "true", text: "更換" }),
    );
  }
}

function openDeckPicker(side) {
  if (!decks.length) return showTab("decks");
  pickerSide = side;
  $("#dp-title").textContent = `選擇${LABELS[BT_SIDES[side].seat]}牌組`;
  $("#dp-search").value = "";
  renderPicker();
  $("#deck-picker").showModal();
  ($("#dp-list .dk.active[role=button]") || $("#dp-list .dk[role=button]"))?.focus();
}

// 選牌視窗：跟牌組頁一樣依分組列出（兩邊都從 decks/ 的全部牌組挑，鏡像對戰也可以），上面可以搜尋
function renderPicker() {
  const side = pickerSide;
  const s = BT_SIDES[side];
  const current = $(s.input).value;
  const other = $(BT_SIDES[side === "mine" ? "opp" : "mine"].input).value;
  const q = $("#dp-search").value.trim().toLowerCase();
  const card = (d) =>
    deckCard(d, {
      active: d.path === current,
      onPick: d.problem || d.error ? null : () => pickDeck(side, d.path),
      tag: d.path === current ? "目前選的" : d.path === other ? `${LABELS[1 - s.seat]}正在用` : null,
      preview: false,
      seat: s.seat,
    });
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
}
$("#dp-search").addEventListener("input", renderPicker);

function pickDeck(side, path) {
  const s = BT_SIDES[side];
  $(s.input).value = path;
  store(s.key, path);
  $("#deck-picker").close();
  renderBattleDecks();
}

$("#bt-mine-deck").addEventListener("click", () => openDeckPicker("mine"));
$("#bt-opp-deck").addEventListener("click", () => openDeckPicker("opp"));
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

$("#bt-swap").addEventListener("click", () => {
  const [a, b] = [$("#battle-mine"), $("#battle-opp")];
  [a.value, b.value] = [b.value, a.value];
  const [pa, pb] = [$("#battle-mine-pilot"), $("#battle-opp-pilot")];
  [pa.value, pb.value] = [pb.value, pa.value];
  store("deckanvil.mine", a.value);
  store("deckanvil.opp", b.value);
  store("deckanvil.minePilot", pa.value);
  store("deckanvil.oppPilot", pb.value);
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
  sel.disabled = $("#sys-detect").disabled = !on;
  $("#bulk-opts").classList.toggle("off", !on);
}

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
  $("#sys-consent").showModal();
  $("#sysc-cancel").focus();
});
$("#sysc-cancel").addEventListener("click", () => $("#sys-consent").close());
$("#sysc-ok").addEventListener("click", async () => {
  $("#sys-consent").close();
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
      el("div", { class: "muted", text: `CPU ${r.cpus} 個邏輯處理器・記憶體 ${gb(r.memory_total)}（目前可用 ${gb(r.memory_available)}）・每個 Forge 最多用 ${gb(r.forge_xmx)}` }),
      el("ul", {}, ...r.reasons.map((t) => el("li", { text: t }))),
      el("div", { class: "muted", text: "可用記憶體會隨開著的程式變動：要邊跑邊做別的事，可以自己再調低。" }),
    );
  } catch (e) {
    box.classList.add("err");
    box.textContent = "讀取失敗：" + e.message;
  }
});
renderBulkSettings();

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
  const llm = [$("#battle-mine-pilot").value, $("#battle-opp-pilot").value].some((v) => v && v !== "forge");
  const k = Math.max(1, n || 0);
  let text = `${k} 局，Forge AI 每局約 1～3 秒`;
  if (llm) text = `${k} 局，預估 ${k * 10}～${k * 20} 分鐘`;
  else if (k > 20) {
    // 每局 1～3 秒，加上每個 Forge 載入卡牌資料的時間
    const procs = forgeProcesses(k);
    const lo = Math.max(1, Math.round((k / procs + 15) / 60));
    const hi = Math.max(lo, Math.ceil((k * 3 / procs + 20) / 60));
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

async function loadPilotOptions() {
  try {
    pilotProfiles = (await api("/api/pilot/profiles")).profiles;
  } catch {
    pilotProfiles = [];
  }
  for (const [id, key] of [["#battle-mine-pilot", "deckanvil.minePilot"], ["#battle-opp-pilot", "deckanvil.oppPilot"]]) {
    const sel = $(id);
    const keep = sel.value || store(key) || "forge";
    sel.replaceChildren(
      el("option", { value: "forge", text: "Forge AI" }),
      ...pilotProfiles.map((p) => el("option", { value: p.id, text: `LLM：${p.name}（${p.model}）` })),
    );
    sel.value = [...sel.options].some((o) => o.value === keep) ? keep : "forge";
  }
  updatePilotNote();
}

function updatePilotNote() {
  const llm = [$("#battle-mine-pilot").value, $("#battle-opp-pilot").value].filter((v) => v && v !== "forge");
  const note = $("#battle-pilot-note");
  const games = $("#battle-games");
  games.max = llm.length ? 10 : bulkOn() ? 1000 : 50;
  if (Number(games.value) > Number(games.max)) games.value = games.max;
  if (llm.length && Number(games.value) > 3 && !games.dataset.touched) games.value = 1;
  syncGames();
  if (!llm.length) {
    // 還沒有任何 LLM 駕駛時提示去哪裡新增
    note.hidden = pilotProfiles.length > 0;
    note.replaceChildren("想讓 LLM 來打？先到",
      el("button", { type: "button", class: "link", text: "設定 → LLM 駕駛", onclick: () => showTab("settings", "pilot") }),
      "新增駕駛，之後就能在「駕駛」選單選它。");
    return;
  }
  note.hidden = false;
  const profs = llm.map((id) => pilotProfiles.find((p) => p.id === id)).filter(Boolean);
  const claude = profs.some((p) => p.backend === "claude");
  const localBoth = profs.length === 2 && profs.every((p) => p.backend !== "claude");
  note.textContent =
    "LLM 駕駛一局大約 10～20 分鐘（每次決策幾秒到一分鐘），一次最多 10 局，可以隨時按「停止」。" +
    (claude ? "Claude API 按用量計費，Sonnet 5.5 一局約 $1。" : "") +
    (localBoth ? "兩邊都用本機模型，會輪流使用顯示卡，速度再慢一倍。" : "") +
    (profs.some((p) => p.stops === "full") ? "停點設成「完整」，決策次數約為精簡的 2.5～3 倍，時間和費用也一樣。"
      : profs.some((p) => p.stops === "standard") ? "停點設成「加強」，決策次數約為精簡的 1.5 倍。" : "");
}

["#battle-mine-pilot", "#battle-opp-pilot"].forEach((id) => $(id).addEventListener("change", updatePilotNote));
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

const KIND_LABELS = { priority: "動作", mulligan: "調度", tuck: "放牌庫底", attack: "攻擊", block: "阻擋" };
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
  $("#battle-start").disabled = true;
  let job;
  try {
    const mine_pilot = $("#battle-mine-pilot").value || "forge";
    const opp_pilot = $("#battle-opp-pilot").value || "forge";
    store("deckanvil.minePilot", mine_pilot);
    store("deckanvil.oppPilot", opp_pilot);
    job = await api("/api/battles", {
      method: "POST",
      body: { mine, opponent, games, seed: seedText ? Number(seedText) : null, mine_pilot, opp_pilot,
              bulk: bulkOn(), parallel: parallelSetting() },
    });
  } catch (e) {
    $("#battle-msg").textContent = "失敗：" + e.message;
    $("#battle-start").disabled = false;
    return;
  }
  await followBattle(job);
});

// 重新整理頁面後，接回伺服器上還在跑的對打：不然 LLM 對局停不掉，再開新的也會被擋
async function resumeBattle() {
  if (battleJob) return;
  let running;
  try {
    running = (await api("/api/jobs")).filter((j) => j.status === "running");
  } catch {
    return; // 更新前啟動的伺服器沒有這個 API
  }
  if (!running.length || battleJob) return;
  $("#battle-msg").classList.remove("muted");
  $("#battle-msg").textContent = "接回進行中的對打…";
  $("#battle-view").hidden = true;
  $("#battle-analysis").hidden = true;
  battleOutput = [];
  try {
    await followBattle(await api(`/api/jobs/${running[0].id}`));
  } catch (e) {
    $("#battle-msg").textContent = "接不回進行中的對打：" + e.message;
  }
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
      $("#battle-msg").textContent = `${job.done} / ${job.total} 局　我方 ${w} 勝、對手 ${l} 勝${d ? `、平手 ${d}` : ""}　${job.message}`;
      $("#battle-bar").style.width = `${(100 * job.done) / job.total}%`;
      battleOutput = job.output;
      renderBattleOutput();
      if (job.llm) renderDecisions(job.decisions, job.pilots);
      await new Promise((r) => setTimeout(r, job.llm ? 2000 : 1000));
      job = await api(`/api/jobs/${job.id}`);
    }
    if (job.llm) renderDecisions(job.decisions, job.pilots);
    $("#battle-bar").style.width = "100%";
    const [w, l, d] = job.wins;
    // 按了停止：伺服器的訊息是「已停止，保留 N 局」，不能寫成「完成」；一局都還沒打完就沒有結果可以看
    const stopped = job.message.startsWith("已停止");
    $("#battle-msg").textContent =
      job.status !== "done" ? `失敗：${job.message}`
      : !job.run_id ? job.message
      : `${stopped ? job.message : "完成"}：我方 ${w} 勝、對手 ${l} 勝${d ? `、平手 ${d}` : ""}（${job.run_id}，亂數種子 ${job.seed}；填同一個種子可重跑出相同結果）${job.warning ? `　⚠ ${job.warning}` : ""}`;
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
  if (run?.games?.length) openGame(run.id, run.games[0].id);
});

// ------------------------------------------------------------------ 設定 → LLM 駕駛

let pilotSaved = []; // 伺服器上存好的設定
let pilotEdit = []; // 畫面上的設定（含還沒存的改動）；_new／_dirty／_autoName 是只在畫面上用的標記
let pilotCurrent = null; // 選中的 id
let pilotPicking = false; // 正在選「要用哪一種 LLM」
let pilotCatalog = null;
let pilotLoaded = false; // 第一次打開分頁才讀檔，之後切回來只更新模型清單，不蓋掉編輯中的內容

const BACKEND_LABELS = { ollama: "本機模型（Ollama）", openai: "OpenAI 相容伺服器", claude: "Claude API" };
const BACKEND_SHORT = { ollama: "Ollama", openai: "OpenAI 相容", claude: "Claude API" };
const DEFAULT_TIMEOUT = { ollama: 300, openai: 300, claude: 120 };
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

async function loadPilotSettings() {
  pilotError(null);
  try {
    const data = await api("/api/pilot/profiles");
    pilotSaved = data.profiles;
    pilotEdit = data.profiles.map((p) => ({ ...p }));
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

async function loadCatalog() {
  const cur = currentPilot();
  const pick = (backend, key, fallback) => (cur?.backend === backend ? cur[key] : pilotEdit.find((p) => p.backend === backend)?.[key]) || fallback;
  const host = pick("ollama", "ollama_host", DEFAULT_HOST);
  const baseUrl = pick("openai", "base_url", DEFAULT_BASE_URL);
  try {
    pilotCatalog = await api(`/api/pilot/models?host=${encodeURIComponent(host)}&base_url=${encodeURIComponent(baseUrl)}`);
  } catch (e) {
    pilotCatalog = { ollama: { ok: false, error: e.message, models: [] }, openai: { ok: false, error: e.message, models: [], base_url: baseUrl },
      claude: { models: [], credentials: { ok: false, hint: e.message } }, efforts: [] };
  }
  pilotCatalog.openai ||= { ok: false, error: "這個 viewer 是更新前啟動的，重新啟動 viewer 後才能用 OpenAI 相容伺服器", models: [], base_url: baseUrl };
  const o = pilotCatalog.ollama;
  const oa = pilotCatalog.openai;
  const c = pilotCatalog.claude.credentials;
  const set = (key, ok, text) => Object.assign(document.querySelector(`[data-status="${key}"]`), { className: `type-status${ok ? " ok" : ""}`, textContent: text });
  set("ollama", o.ok && o.models.length, !o.ok ? "✗ 連不到 Ollama，要先安裝並打開它" : o.models.length ? `✓ 找到 ${o.models.length} 個模型` : "✗ Ollama 裡還沒有模型");
  set("openai", oa.ok && oa.models.length, oa.ollama ? `✗ ${oa.base_url} 是 Ollama` : !oa.ok ? `✗ 連不到 ${oa.base_url}` : oa.models.length ? `✓ ${oa.base_url} 有 ${oa.models.length} 個模型` : "✗ 伺服器上還沒有模型");
  set("claude", c.ok, c.ok ? `✓ 已偵測到憑證（${c.source}）` : "✗ 還沒有 API 憑證");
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
  if (p.backend === "claude") return (pilotCatalog?.claude.models.find((m) => m.id === p.model)?.label || p.model).replace(/（.*$/, "");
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
  if (p.backend === "claude") {
    for (const m of pilotCatalog?.claude.models || []) opts.push(el("option", { value: m.id, text: m.label }));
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
  if (p.backend === "openai") return [["low", "low（最快）"], ["medium", "medium（建議）"], ["high", "high（最慢）"]];
  const m = ollamaModel(p.model);
  if (!m?.thinking) return null;
  if (p.model.startsWith("gpt-oss")) return [["low", "low（最快）"], ["medium", "medium（建議）"], ["high", "high（最慢）"]];
  return [["low", "不思考（最快）"], ["medium", "思考（建議）"]];
}

function fillPilotForm() {
  const p = currentPilot();
  const form = $("#pilot-form");
  $("#pf-test-result").hidden = true;
  $("#pf-kind").textContent = BACKEND_LABELS[p.backend];
  for (const b of Object.keys(BACKEND_LABELS)) form.classList.toggle(`is-${b}`, p.backend === b);

  // 這個後端現在能不能用
  const o = pilotCatalog?.ollama;
  const oa = pilotCatalog?.openai;
  const c = pilotCatalog?.claude.credentials;
  let warn = null;
  if (p.backend === "ollama" && o && !o.ok)
    warn = [`連不到 Ollama（${p.ollama_host}）。先安裝並打開 Ollama，再重新整理這頁；如果 Ollama 在別台電腦，到「進階設定」改位址。`];
  else if (p.backend === "ollama" && o && !o.models.length)
    warn = ["Ollama 裡還沒有模型。在終端機執行 ", el("code", { text: "ollama pull gemma4:26b" }), "（或其他模型）下載後，重新整理這頁。"];
  else if (p.backend === "openai" && oa && !oa.ok)
    warn = [oa.ollama ? oa.error : `連不到 ${p.base_url}：先打開 LM Studio 的伺服器（Developer → Start Server）或 llama-server，再重新整理這頁；位址要包含 /v1。`];
  else if (p.backend === "openai" && oa && !oa.models.length) warn = ["伺服器上還沒有模型：先在 LM Studio 下載並載入模型（或用 llama-server 的 -m 指定），再重新整理這頁。"];
  else if (p.backend === "claude" && c && !c.ok) warn = [c.hint || "沒有偵測到 Claude API 憑證。"];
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
    $("#pf-effort-hint").textContent = p.backend === "claude" ? "想得越多越慢、越貴，通常也打得越好。"
      : p.backend === "openai" ? "會思考的模型（例如 gpt-oss）才有差別；不會思考的模型自動略過這個設定。" : "思考會慢一些，通常打得比較好。";
  }
  showStops(p.stops || "minimal");
  $("#pf-name").value = p.name;
  $("#pf-instructions").value = p.instructions || "";
  $("#pf-host").value = p.ollama_host;
  $("#pf-base-url").value = p.base_url || DEFAULT_BASE_URL;
  $("#pf-ctx").value = p.num_ctx;
  $("#pf-ctx-hint").textContent = p.backend === "openai"
    ? "填伺服器載入模型時設定的 context 長度（LM Studio 的 Context Length、llama-server 的 -c），至少 16384。只用來決定 AI 報告能送多少資料；這裡改了不會改到伺服器。"
    : "一次決策約 4,000～7,000 token，16384 就夠；調大會多用顯示卡記憶體。";
  $("#pf-timeout").value = p.timeout;
  updateModelHint();
  updateDirty();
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
  if (p._autoName) p.name = uniqueName(autoName(p), p);
  if (JSON.stringify(p) !== before) p._dirty = true;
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
    await loadCatalog();
    fillPilotForm();
  });
}

function addPilot(backend) {
  const first = { ollama: pilotCatalog?.ollama.models[0]?.id, openai: pilotCatalog?.openai?.models[0]?.id, claude: "claude-sonnet-5-5" };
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

// 只存目前這一組；其他還沒存的改動留在畫面上
async function putPilots(profiles) {
  const data = await api("/api/pilot/profiles", { method: "PUT", body: { profiles: profiles.map(stripPilot) } });
  pilotSaved = data.profiles;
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
  try {
    const saved = await putPilots(next);
    Object.assign(p, saved.find((x) => x.id === p.id), { _new: false, _dirty: false });
    $("#pf-msg").textContent = "已儲存，可以到「對打」頁選這個駕駛了。";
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
  if (pilotEdit.some((p) => p._dirty)) e.preventDefault();
});

$("#pf-test").addEventListener("click", async (e) => {
  readPilotForm();
  updateDirty();
  const p = currentPilot();
  if (!p) return;
  const btn = e.currentTarget;
  const box = $("#pf-test-result");
  btn.disabled = true;
  box.hidden = false;
  box.replaceChildren(el("span", { class: "muted", text: p.backend === "claude" ? "試問中…" : "試問中…第一次要把模型載入顯示卡，可能要 30 秒到 1 分鐘。" }));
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
