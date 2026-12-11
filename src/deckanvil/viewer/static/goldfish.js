"use strict";

// 牌組頁「抽牌模擬」分頁：呼叫 /api/goldfish（跟 deckanvil goldfish 同一套計算），結果畫成表格。
// 模擬的是存好的牌表（deckSaved），不是編輯中還沒存的內容。

const GF_KEY = "deckanvil.goldfish"; // 局數、回合數等設定，所有牌組共用
const gfNeedsKey = () => `deckanvil.gfNeeds.${deckPath}`; // 湊齊條件跟著牌組記
let gfJob = 0; // 換了牌組或重按就作廢上一次的結果

const gfPct = (x) => (x === null || x === undefined ? "—" : `${(x * 100).toFixed(1)}%`);

(() => {
  try {
    const s = JSON.parse(store(GF_KEY) || "{}");
    if (["5000", "20000", "50000"].includes(String(s.games))) $("#gf-games").value = String(s.games);
    if (["play", "draw", "both"].includes(s.on)) $("#gf-on").value = s.on;
    for (const [id, key] of [["#gf-turns", "turns"], ["#gf-keep-min", "keep_min"], ["#gf-keep-max", "keep_max"]]) {
      if (Number.isInteger(s[key])) $(id).value = s[key];
    }
  } catch {
    /* 設定壞了就用預設值 */
  }
})();

function gfReset() {
  gfJob++;
  $("#gf-result").replaceChildren();
  $("#gf-status").textContent = "";
  $("#gf-run").disabled = false;
  $("#gf-needs").value = (deckPath && store(gfNeedsKey())) || "";
}

function gfSettings() {
  const int = (id) => parseInt($(id).value, 10);
  return { games: int("#gf-games"), turns: int("#gf-turns"), on: $("#gf-on").value, keep_min: int("#gf-keep-min"), keep_max: int("#gf-keep-max") };
}

async function gfRun() {
  const s = gfSettings();
  const problem =
    !(s.turns >= 1 && s.turns <= 12) ? "回合數要在 1～12 之間"
    : !(s.keep_min >= 0 && s.keep_max <= 7 && s.keep_min <= s.keep_max) ? "起手留地的範圍要在 0～7 之間，而且最少不能比最多大"
    : null;
  if (problem) {
    $("#gf-status").textContent = problem;
    return;
  }
  const needs = $("#gf-needs").value.split("\n").map((x) => x.trim()).filter(Boolean);
  store(GF_KEY, JSON.stringify(s));
  if (deckPath) store(gfNeedsKey(), $("#gf-needs").value);
  const job = ++gfJob;
  $("#gf-run").disabled = true;
  $("#gf-status").textContent = `模擬中…（${s.games.toLocaleString()} 局${s.on === "both" ? "，先手後手各一次" : ""}，大約要幾秒）`;
  try {
    const r = await api("/api/goldfish", { method: "POST", body: { text: deckSaved, ...s, needs } });
    if (job !== gfJob) return;
    await loadCardInfo(r.colors.rows.map((c) => c.name)).catch(() => {});
    if (job !== gfJob) return;
    $("#gf-status").textContent = `完成，耗時 ${r.seconds} 秒`;
    renderGoldfish(r);
  } catch (e) {
    if (job !== gfJob) return;
    $("#gf-status").textContent = "";
    $("#gf-result").replaceChildren(el("p", { class: "err", text: e.message }));
  } finally {
    if (job === gfJob) $("#gf-run").disabled = false;
  }
}
$("#gf-run").addEventListener("click", gfRun);

function gfTable(headers, rows, { numericFrom = 1, cls = "" } = {}) {
  const td = (v, i, tag) => el(tag, { class: i >= numericFrom ? "num" : "" }, v === null || v === undefined ? "—" : v);
  return el(
    "div",
    { class: "ana-table-wrap" },
    el(
      "table",
      { class: `ana-table gf-table ${cls}` },
      el("thead", {}, el("tr", {}, ...headers.map((h, i) => td(h, i, "th")))),
      el("tbody", {}, ...rows.map((row) => el("tr", { class: row.cls || "" }, ...row.cells.map((v, i) => td(v, i, "td"))))),
    ),
  );
}

// 機率格子：越接近 100% 底色越深，一眼看出哪裡掉下來
function gfCell(x) {
  if (x === null || x === undefined) return "—";
  return el("span", { class: "gf-p", style: `--p:${Math.max(0, Math.min(1, x)).toFixed(3)}`, text: gfPct(x) });
}

function gfSection(title, note, ...body) {
  return el("section", { class: "gf-sec" }, el("h3", { text: title }), note ? el("p", { class: "muted small", text: note }) : null, ...body);
}

// 起手 7 張的地數分布：小長條圖
function gfBars(values) {
  const peak = Math.max(0.0001, ...values);
  return el(
    "div",
    { class: "dv-bars gf-bars", role: "img", "aria-label": values.map((v, i) => `${i} 張地 ${gfPct(v)}`).join("，") },
    ...values.map((v, i) =>
      el(
        "div",
        { class: "dv-bar" },
        el("span", { class: "dv-bar-n", text: v >= 0.0005 ? `${Math.round(v * 100)}%` : "" }),
        el("span", { class: "dv-track" }, el("span", { class: "dv-bar-fill", style: `height:${Math.round((v / peak) * 100)}%` })),
        el("span", { class: "dv-bar-x", text: String(i) }),
      ),
    ),
  );
}

function renderGoldfish(r) {
  const labels = r.labels;
  const turns = Array.from({ length: r.turns }, (_, i) => `T${i + 1}`);
  const deck = r.deck;
  const sym = (c) => manaCost(`{${c}}`);
  const out = [];

  out.push(
    el(
      "div",
      { class: "gf-summary" },
      el("p", { text: `模擬 ${r.games.toLocaleString()} 局 × ${labels.length}（${labels.join("／")}），到第 ${r.turns} 回合，7 張起手留 ${r.keep[0]}～${r.keep[1]} 張地` }),
      ...r.notes.map((n) => el("p", { class: "warn small", text: `注意：${n}` })),
      deck.size_warning ? el("p", { class: "warn small", text: `注意：主牌 ${deck.size} 張，請確認牌表格式` }) : null,
      el(
        "div",
        { class: "gf-facts" },
        el("span", { text: `主牌 ${deck.size} 張・地 ${deck.lands} 張` + (deck.mdfc_lands ? `（另有 ${deck.mdfc_lands} 張背面是地的雙面牌）` : "") }),
        deck.sources.length
          ? el("span", { class: "gf-sources", title: "能產該色的地，含雙面地" }, "顏色來源 ", ...deck.sources.map((s) => el("span", { class: "gf-src" }, sym(s.color), ` ${s.count}`)))
          : null,
        deck.rocks.length ? el("span", { text: "非地法術力來源：" + deck.rocks.map((x) => `${x.count}× ${shownName(x.name)}`).join("、") }) : null,
      ),
    ),
  );

  out.push(
    gfSection(
      "調度",
      "最後留下幾張手牌。7 張起手的地數不在範圍內就調度（倫敦調度，6 張以下一律留）。",
      el(
        "div",
        { class: "gf-split" },
        gfTable(["", ...labels], r.mulligan.map((m) => ({ cells: [m.label, ...m.rates.map(gfCell)] }))),
        el("figure", { class: "gf-fig" }, el("figcaption", { class: "muted small", text: "起手 7 張的地數分布（調度前）" }), gfBars(r.opening_lands)),
      ),
    ),
  );

  const landRows = r.land_drop.map((rates, i) => ({ cells: [labels[i], ...rates.map(gfCell)] }));
  const sideRows = [];
  if (r.screw) sideRows.push({ cells: [`卡地：第 ${r.screw.turn} 回合地只有 2 張以下`, ...r.screw.rates.map(gfPct)] });
  if (r.flood) sideRows.push({ cells: [`爆地：第 ${r.flood.turn} 回合手上多 2 張以上用不到的地`, ...r.flood.rates.map(gfPct)] });
  out.push(
    gfSection(
      "上地",
      "第 t 回合時場上有 t 張地的機率。",
      gfTable(["", ...turns], landRows),
      sideRows.length ? gfTable(["", ...labels], sideRows) : null,
    ),
  );

  out.push(
    gfSection(
      "法術力使用",
      "每回合用法術力值高的先放（貪婪法），看法術力有沒有浪費。",
      ...r.mana.map((m, i) =>
        el(
          "div",
          { class: "gf-sub" },
          labels.length > 1 ? el("h4", { text: labels[i] }) : null,
          gfTable(["", ...turns], [
            { cells: ["平均用掉法術力", ...m.spent.map((x) => x.toFixed(2))] },
            { cells: ["有施放咒語", ...m.cast_any.map(gfCell)] },
            { cells: ["法術力全用光", ...m.used_all.map(gfCell)] },
          ]),
        ),
      ),
      el("p", { class: "small", text: `前 ${r.spent_upto.turns} 回合累計用掉的法術力：` + r.spent_upto.values.map((v, i) => `${labels[i]} ${v.toFixed(2)}`).join("　") }),
    ),
  );

  const colorRows = r.colors.rows.map((c) => ({
    cls: c.low ? "gf-low" : "",
    cells: [
      c.low ? el("span", { class: "gf-flag", title: "低於 90%", text: "⚠" }) : "",
      el("span", { title: c.name, text: shownName(c.name) }),
      c.mv,
      el("span", {}, ...c.cost.split(" // ").flatMap((part, i) => (i ? [" // ", manaCost(part)] : [manaCost(part)]))),
      ...c.rates.map(gfCell),
    ],
  }));
  out.push(
    gfSection(
      "顏色到位率",
      "地數夠的前提下，第 MV 回合只靠地能不能付出這張牌的顏色。低於 90% 標 ⚠。",
      colorRows.length ? gfTable(["", "卡名", "MV", "費用", ...labels], colorRows, { numericFrom: 4 }) : null,
      r.colors.perfect ? el("p", { class: "small", text: colorRows.length ? `其餘 ${r.colors.perfect} 張牌顏色 100% 到位` : `全部 ${r.colors.perfect} 張牌顏色都 100% 到位` }) : null,
    ),
  );

  if (r.needs.length) {
    out.push(
      gfSection(
        "湊齊條件",
        "到第 t 回合為止（含起手）已經抓到的機率。",
        ...r.needs.map((n) =>
          el("div", { class: "gf-sub" }, el("h4", { text: n.label }), gfTable(["", ...turns], n.rates.map((rates, i) => ({ cells: [labels[i], ...rates.map(gfCell)] })))),
        ),
      ),
    );
  }

  out.push(
    el(
      "details",
      { class: "gf-notes small" },
      el("summary", { text: "模擬的簡化假設" }),
      el(
        "ul",
        {},
        ...[
          "地都不橫置進場；擷取地等不直接產法術力的地，當作能產牌組裡任何顏色。",
          "不模擬抽牌咒語、尋找、儀式；X 當作 0；非瑞克西亞法術力當作付生命。",
          "非地的法術力來源（法術力生物、法術力神器）施放後，下一回合才算進可用法術力。",
          "每回合用「法術力值由高到低」的貪婪法施放，不保證是最佳組合；瞬間也在自己的回合施放。",
          "調度用倫敦調度；指揮官牌組第一次調度免費。",
        ].map((t) => el("li", { text: t })),
      ),
    ),
  );
  $("#gf-result").replaceChildren(...out.filter(Boolean));
}
