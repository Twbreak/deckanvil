"use strict";
// 結果頁的分析畫面：讀 /api/analysis/{結果}（deckanvil analyze 的 analysis.json），畫成表格和圖表。
// 每副牌各一份視角（data.decks[i]，「我方」是那副牌），左欄的封面按鈕切換。
// 依賴 app.js 的 $、el、api、runs、setRunView、openGame、coverTile、cardInfo、loadCardInfo、attachPreview。

// run：目前的結果；deck：看 data.decks 的第幾份；key、hint：見 showAnalysis
const Ana = { run: null, data: null, deck: 0, key: null, hint: null, sort: { key: "games_used", dir: -1 }, gameFilter: "losses" };
const SVG_NS = "http://www.w3.org/2000/svg";

// ------------------------------------------------------------------ 小工具

const fmtPct = (x, digits = 0) => (x === null || x === undefined ? "—" : `${(x * 100).toFixed(digits)}%`);
const fmtNum = (x, digits = 1) => (x === null || x === undefined ? "—" : Number(x).toFixed(digits).replace(/\.0+$/, ""));

// 卡名：滑鼠停留顯示完整卡圖（跟回放一樣，要開「顯示 Scryfall 卡圖」）；卡牌快取裡沒有的（例如衍生物）維持一般文字
function cardRef(name) {
  const info = cardInfo[name];
  if (!info) return name;
  const span = el("span", { class: "card-ref", text: name });
  attachPreview(span, info, name);
  return span;
}

// 一串節點用「、」接起來
function joinNodes(items, sep = "、") {
  return items.flatMap((x, i) => (i ? [sep, x] : [x]));
}

// 這次分析裡出現的所有卡名：先一次讀好卡牌資料，畫表格時才能加預覽
function analysisCardNames(data) {
  const names = [];
  for (const d of data?.decks || []) {
    const ls = d.losses || {};
    names.push(
      ...(d.cards || []).map((c) => c.card),
      ...(d.opponent_cards || []).map((c) => c.card),
      ...(d.ai_weak_cards || []),
      ...(d.never_used || []),
      ...(d.damage_dealt || []).map((x) => x.source),
      ...(ls.damage_sources || []).map((x) => x.source),
      ...["countered", "counter_spells", "opp_targeting_spells", "my_cards_targeted", "my_cards_left_battlefield"].flatMap((k) => (ls[k] || []).map(([n]) => n)),
    );
  }
  return [...new Set(names.filter(Boolean))];
}

// AI 報告裡提到的卡名也加預覽：只認這次分析出現過的牌，要整個字相符、大小寫一樣；程式碼區塊不動
function linkCards(root) {
  const names = analysisCardNames(Ana.data).filter((n) => cardInfo[n]).sort((a, b) => b.length - a.length);
  if (!names.length) return root;
  // LLM 常把卡名包在 `反引號` 裡：整段剛好是卡名的行內程式碼也加預覽
  for (const code of root.querySelectorAll("code")) {
    const name = code.textContent.trim();
    if (!code.closest("pre") && cardInfo[name] && names.includes(name)) {
      code.classList.add("card-ref");
      attachPreview(code, cardInfo[name], name);
    }
  }
  const esc = (x) => x.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const re = new RegExp(`(?<![A-Za-z0-9])(?:${names.map(esc).join("|")})(?![A-Za-z0-9])`, "g");
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, {
    acceptNode: (n) => (n.parentElement?.closest("code, pre, .card-ref") ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT),
  });
  const texts = [];
  while (walker.nextNode()) texts.push(walker.currentNode);
  for (const t of texts) {
    const text = t.nodeValue;
    const matches = [...text.matchAll(re)];
    if (!matches.length) continue;
    const frag = document.createDocumentFragment();
    let last = 0;
    for (const m of matches) {
      frag.append(text.slice(last, m.index), cardRef(m[0]));
      last = m.index + m[0].length;
    }
    frag.append(text.slice(last));
    t.replaceWith(frag);
  }
  return root;
}

function wrText(r) {
  if (!r || !r.decided) return "—";
  return `${fmtPct(r.winrate)}（${fmtPct(r.ci[0])}–${fmtPct(r.ci[1])}，${r.wins}/${r.decided}）`;
}

function svg(tag, attrs = {}, ...children) {
  const e = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) if (v !== null && v !== undefined) e.setAttribute(k, v);
  for (const c of children.flat()) if (c) e.append(c);
  return e;
}

function svgText(x, y, text, attrs = {}) {
  const t = svg("text", { x, y, ...attrs });
  t.textContent = text;
  return t;
}

// 共用的提示框：數值在前、說明在後
const tip = el("div", { class: "ana-tip", role: "tooltip", hidden: true });
document.body.append(tip);

function showTip(evt, title, rows) {
  tip.replaceChildren(
    el("div", { class: "ana-tip-title", text: title }),
    ...rows.map(([cls, value, label]) =>
      el("div", { class: "ana-tip-row" }, cls ? el("span", { class: `ana-key ${cls}` }) : null,
        el("strong", { text: value }), el("span", { class: "muted", text: label })),
    ),
  );
  tip.hidden = false;
  const pad = 14;
  const { innerWidth: w, innerHeight: h } = window;
  const r = tip.getBoundingClientRect();
  tip.style.left = `${Math.min(evt.clientX + pad, w - r.width - 8)}px`;
  tip.style.top = `${Math.min(evt.clientY + pad, h - r.height - 8)}px`;
}
const hideTip = () => (tip.hidden = true);

function legend(items) {
  return el("div", { class: "ana-legend" },
    ...items.map(([cls, label, shape]) => el("span", {}, el("span", { class: `ana-key ${cls} ${shape || ""}` }), label)));
}

function table(headers, rows, { numeric = [], onSort = null, sortKey = null, sortDir = -1, keys = [] } = {}) {
  const head = el("tr", {}, ...headers.map((h, i) => {
    const th = el("th", { class: numeric.includes(i) ? "num" : "" }, h);
    if (onSort && keys[i]) {
      th.classList.add("sortable");
      th.tabIndex = 0;
      if (keys[i] === sortKey) th.append(el("span", { class: "sort-mark", text: sortDir < 0 ? " ▼" : " ▲" }));
      const go = () => onSort(keys[i]);
      th.addEventListener("click", go);
      th.addEventListener("keydown", (e) => e.key === "Enter" && go());
    }
    return th;
  }));
  return el("div", { class: "ana-table-wrap" },
    el("table", { class: "ana-table" }, el("thead", {}, head),
      el("tbody", {}, ...rows.map((r) => el("tr", {}, ...r.map((v, i) =>
        el("td", { class: numeric.includes(i) ? "num" : "" }, v === null || v === undefined ? "—" : v)))))));
}

// 勝率與 95% 區間的小圖：橫軸 0–100%，虛線是整體勝率
function ciBar(r, overall) {
  const W = 110, H = 14;
  const x = (p) => 4 + p * (W - 8);
  const g = svg("svg", { width: W, height: H, class: "ci-bar", "aria-hidden": "true" },
    svg("line", { x1: x(0), x2: x(1), y1: H / 2, y2: H / 2, class: "ci-axis" }));
  if (overall !== null && overall !== undefined)
    g.append(svg("line", { x1: x(overall), x2: x(overall), y1: 1, y2: H - 1, class: "ci-overall" }));
  if (r && r.decided) {
    g.append(svg("line", { x1: x(r.ci[0]), x2: x(r.ci[1]), y1: H / 2, y2: H / 2, class: "ci-range" }));
    g.append(svg("circle", { cx: x(r.winrate), cy: H / 2, r: 4, class: "ci-dot" }));
  }
  return g;
}

function wrCell(r, overall) {
  return el("span", { class: "wr-cell" }, ciBar(r, overall), el("span", { text: wrText(r) }));
}

// ------------------------------------------------------------------ 圖表

const CHART = { w: 560, h: 220, l: 40, r: 64, t: 12, b: 30 };

function axes(g, { xs, xLabel, yMax, yFmt, ticks = 4, xLabelGap = 4 }) {
  const { w, h, l, r, t, b } = CHART;
  const ih = h - t - b;
  for (let i = 0; i <= ticks; i++) {
    const v = (yMax * i) / ticks;
    const y = t + ih - (ih * i) / ticks;
    g.append(svg("line", { x1: l, x2: w - r, y1: y, y2: y, class: i ? "grid" : "baseline" }));
    g.append(svgText(l - 6, y + 4, yFmt(v), { class: "tick", "text-anchor": "end" }));
  }
  xs.forEach(({ x, label }) => g.append(svgText(x, h - b + 16, label, { class: "tick", "text-anchor": "middle" })));
  if (xLabel) g.append(svgText(w - r + xLabelGap, h - b + 16, xLabel, { class: "tick", "text-anchor": "start" }));
}

/** 分組長條圖。series: [{name, cls, values}]；每個類別一組。 */
function barChart({ title, categories, series, yFmt = (v) => fmtNum(v, 0), xLabel = "", yMax = null, tipTitle, tipValue }) {
  const { w, h, l, r, t, b } = CHART;
  const ih = h - t - b, iw = w - l - r;
  // 沒指定上限時是計數資料：取 4 的倍數，刻度才會是整數
  const max = yMax ?? Math.ceil(Math.max(1, ...series.flatMap((s) => s.values)) / 4) * 4;
  const band = iw / categories.length;
  const gap = 2;
  const bw = Math.max(3, Math.min(28, (band - 8) / series.length - gap));
  const root = svg("svg", { viewBox: `0 0 ${w} ${h}`, class: "ana-chart", role: "img", "aria-label": title });
  axes(root, { xs: categories.map((c, i) => ({ x: l + band * (i + 0.5), label: String(c) })), xLabel, yMax: max, yFmt });
  categories.forEach((c, i) => {
    const groupW = series.length * (bw + gap) - gap;
    const x0 = l + band * (i + 0.5) - groupW / 2;
    series.forEach((s, j) => {
      const v = s.values[i] || 0;
      const bh = (ih * v) / max;
      const x = x0 + j * (bw + gap), y = t + ih - bh;
      if (bh > 0) {
        const rr = Math.min(4, bw / 2, bh);
        // 只有頂端圓角，底部貼齊基線
        root.append(svg("path", {
          class: `bar ${s.cls}`,
          d: `M${x},${t + ih} V${y + rr} Q${x},${y} ${x + rr},${y} H${x + bw - rr} Q${x + bw},${y} ${x + bw},${y + rr} V${t + ih} Z`,
        }));
      }
    });
    // 整組的感應區比長條大
    const hit = svg("rect", { x: l + band * i, y: t, width: band, height: ih, class: "hit", tabindex: 0 });
    const show = (e) => showTip(e, tipTitle(c), series.map((s) => [s.cls, tipValue(s.values[i] || 0, s, i), s.name]));
    hit.addEventListener("pointermove", show);
    hit.addEventListener("focus", (e) => {
      const rc = hit.getBoundingClientRect();
      show({ clientX: rc.left + rc.width / 2, clientY: rc.top });
    });
    hit.addEventListener("pointerleave", hideTip);
    hit.addEventListener("blur", hideTip);
    root.append(hit);
  });
  return el("figure", { class: "ana-figure" }, el("figcaption", { text: title }),
    series.length > 1 ? legend(series.map((s) => [s.cls, s.name, "rect"])) : null, root);
}

/** 折線圖（附十字線提示）。series: [{name, cls, values}]，values 可有 null。 */
function lineChart({ title, xs, series, yMax, yFmt = (v) => fmtNum(v, 0), xLabel = "", note = "", ticks = 4 }) {
  const { w, h, l, r, t, b } = CHART;
  const ih = h - t - b, iw = w - l - r;
  const step = xs.length > 1 ? iw / (xs.length - 1) : 0;
  const X = (i) => l + i * step;
  const Y = (v) => t + ih - (ih * v) / yMax;
  const root = svg("svg", { viewBox: `0 0 ${w} ${h}`, class: "ana-chart", role: "img", "aria-label": title });
  axes(root, { xs: xs.map((x, i) => ({ x: X(i), label: String(x) })), xLabel, yMax, yFmt, ticks, xLabelGap: 16 });
  const ends = [];
  for (const s of series) {
    const pts = s.values.map((v, i) => (v === null || v === undefined ? null : [X(i), Y(v)]));
    const d = pts.reduce((acc, p, i) => (p ? acc + `${acc && pts[i - 1] ? "L" : "M"}${p[0]},${p[1]}` : acc), "");
    root.append(svg("path", { d, class: `line ${s.cls}` }));
    const last = pts.map((p, i) => [p, i]).filter(([p]) => p).pop();
    if (last) ends.push({ y: last[0][1], x: last[0][0], s });
  }
  // 線尾直接標名稱；太近就錯開
  ends.sort((a, b2) => a.y - b2.y);
  for (let i = 1; i < ends.length; i++) if (ends[i].y - ends[i - 1].y < 14) ends[i].y = ends[i - 1].y + 14;
  ends.forEach(({ x, y, s }) => root.append(svgText(x + 6, y + 4, s.name, { class: "end-label" })));

  const cross = svg("line", { y1: t, y2: t + ih, class: "crosshair", visibility: "hidden" });
  root.append(cross);
  const dots = series.map((s) => svg("circle", { r: 4, class: `dot ${s.cls}`, visibility: "hidden" }));
  root.append(...dots);
  const hit = svg("rect", { x: l - step / 2, y: t, width: iw + step, height: ih, class: "hit" });
  hit.addEventListener("pointermove", (e) => {
    const box = root.getBoundingClientRect();
    const px = ((e.clientX - box.left) / box.width) * w;
    const i = Math.max(0, Math.min(xs.length - 1, Math.round((px - l) / (step || 1))));
    cross.setAttribute("x1", X(i));
    cross.setAttribute("x2", X(i));
    cross.setAttribute("visibility", "visible");
    series.forEach((s, j) => {
      const v = s.values[i];
      dots[j].setAttribute("visibility", v === null || v === undefined ? "hidden" : "visible");
      if (v !== null && v !== undefined) {
        dots[j].setAttribute("cx", X(i));
        dots[j].setAttribute("cy", Y(v));
      }
    });
    showTip(e, `第 ${xs[i]} 輪`, series.map((s) => [s.cls, fmtNum(s.values[i]), s.name]));
  });
  hit.addEventListener("pointerleave", () => {
    hideTip();
    cross.setAttribute("visibility", "hidden");
    dots.forEach((d) => d.setAttribute("visibility", "hidden"));
  });
  root.append(hit);
  return el("figure", { class: "ana-figure" }, el("figcaption", { text: title }),
    legend(series.map((s) => [s.cls, s.name, "line"])), root, note ? el("p", { class: "muted small", text: note }) : null);
}

// ------------------------------------------------------------------ 簡易 Markdown（Claude 報告用；全部用 textContent）

function mdInline(text) {
  const out = [];
  const re = /(\*\*[^*]+\*\*|`[^`]+`|\[[^\]]+\]\([^)]+\))/g;
  let last = 0;
  for (const m of text.matchAll(re)) {
    if (m.index > last) out.push(document.createTextNode(text.slice(last, m.index)));
    const tok = m[0];
    if (tok.startsWith("**")) out.push(el("strong", { text: tok.slice(2, -2) }));
    else if (tok.startsWith("`")) out.push(el("code", { text: tok.slice(1, -1) }));
    else out.push(el("span", { class: "md-link", text: tok.slice(1, tok.indexOf("]")) }));
    last = m.index + tok.length;
  }
  if (last < text.length) out.push(document.createTextNode(text.slice(last)));
  return out;
}

const MD_HEADING = /^(#{1,4})\s+(.*)$/;
const MD_LIST = /^(\s*)([-*]|\d+\.)\s+(.*)$/;
const MD_TABLE_RULE = /^\s*\|[\s:|-]+\|\s*$/;

/** 這一行會開始一個非段落的區塊（空行、程式碼、標題、表格、清單）。段落要在這裡斷開。 */
function mdStartsBlock(line) {
  return !line.trim() || line.startsWith("```") || MD_HEADING.test(line) || line.trim().startsWith("|") ||
    MD_LIST.test(line);
}

function renderMarkdown(src) {
  const root = el("div", { class: "md" });
  // 單獨的 \r 和 U+2028／U+2029 也當換行，不然 `.` 比對不到，清單或標題會掉進段落
  const lines = src.split(/\r\n?|\n|\u2028|\u2029/);
  let i = 0;
  // 每個分支都至少吃掉一行，所以迴圈一定會結束
  while (i < lines.length) {
    const line = lines[i];
    if (!line.trim()) { i++; continue; }
    if (line.startsWith("```")) {
      const buf = [];
      for (i++; i < lines.length && !lines[i].startsWith("```"); i++) buf.push(lines[i]);
      i++;
      root.append(el("pre", {}, el("code", { text: buf.join("\n") })));
      continue;
    }
    const h = line.match(MD_HEADING);
    if (h) {
      root.append(el(`h${Math.min(h[1].length + 2, 6)}`, {}, ...mdInline(h[2])));
      i++;
      continue;
    }
    if (line.trim().startsWith("|")) {
      const rows = [];
      for (; i < lines.length && lines[i].trim().startsWith("|"); i++) {
        if (MD_TABLE_RULE.test(lines[i])) continue;
        rows.push(lines[i].trim().replace(/^\||\|$/g, "").split("|").map((c) => c.trim()));
      }
      if (!rows.length) continue;  // 只有分隔線的表格
      const [head, ...body] = rows;
      root.append(el("div", { class: "ana-table-wrap" }, el("table", { class: "ana-table" },
        el("thead", {}, el("tr", {}, ...head.map((c) => el("th", {}, ...mdInline(c))))),
        el("tbody", {}, ...body.map((r) => el("tr", {}, ...r.map((c) => el("td", {}, ...mdInline(c)))))))));
      continue;
    }
    const li = line.match(MD_LIST);
    if (li) {
      const ordered = /\d/.test(li[2]);
      const list = el(ordered ? "ol" : "ul");
      for (; i < lines.length; i++) {
        const m = lines[i].match(MD_LIST);
        if (!m) break;
        list.append(el("li", { class: m[1].length ? "nested" : "" }, ...mdInline(m[3])));
      }
      root.append(list);
      continue;
    }
    // 段落：第一行一定收（`#1 …`、`#####` 這種不是標題的行也算），之後收到下一個區塊為止
    const buf = [line];
    for (i++; i < lines.length && !mdStartsBlock(lines[i]); i++) buf.push(lines[i]);
    root.append(el("p", {}, ...mdInline(buf.join(" "))));
  }
  return linkCards(root);
}

// ------------------------------------------------------------------ 載入
// 結果頁的分析畫面：app.js 進結果、切到「分析」時呼叫 showAnalysis。每副牌各一份視角（data.decks）。

let anaSeq = 0; // 快速切換結果時，比較晚回來的舊分析不能蓋掉新選的結果

/** run：結果 id；hint：預設看哪副牌（log 裡的名稱，通常是這組對戰的第一副）；
 *  key：跟上次一樣（同一個結果的同一組對戰）就保留上次選的視角，不套用 hint */
function showAnalysis(run, hint, key) {
  if (Ana.key !== key) {
    Ana.key = key;
    Ana.hint = hint;
  }
  Ana.run = run;
  anaLoad();
}

// 「Blue Wall（deckanvil_b）」「Mono Red（座位 2）」→ 結果列表裡的名稱
const stripLabel = (name) => (name || "").replace(/（[^（）]*）$/, "");

function anaPickDeck(decks, prevSlug) {
  const hint = Ana.hint;
  Ana.hint = null;
  if (hint) {
    let i = decks.findIndex((d) => d.log_name === hint || d.deck === hint);
    if (i < 0) i = decks.findIndex((d) => stripLabel(d.log_name) === hint);
    if (i >= 0) return i;
  }
  const prev = prevSlug ? decks.findIndex((d) => d.slug === prevSlug) : -1;
  return prev >= 0 ? prev : 0;
}

async function anaLoad(refresh = false) {
  const run = Ana.run;
  if (!run) return;
  const seq = ++anaSeq;
  const body = $("#ana-body");
  body.classList.add("loading");
  if (Ana.data?.run !== run) {
    body.replaceChildren(el("p", { class: "empty", text: "分析中…（第一次需要幾秒）" }));
    $("#ana-decks").replaceChildren();
    $("#ana-credit").replaceChildren();
    $("#ana-nav").replaceChildren();
  }
  $("#ana-refresh").disabled = true;
  try {
    const data = await api(`/api/analysis/${encodeURIComponent(run)}${refresh ? "?refresh=true" : ""}`);
    if (seq !== anaSeq) return;
    await loadCardInfo(analysisCardNames(data)).catch(() => {}); // 卡名預覽用；讀不到就只是沒有預覽
    if (seq !== anaSeq) return;
    const prev = Ana.data?.run === run ? Ana.data.decks[Ana.deck]?.slug : null;
    Ana.deck = anaPickDeck(data.decks, prev);
    Ana.data = data;
    renderAnalysis();
  } catch (e) {
    if (seq === anaSeq) {
      Ana.data = null;
      $("#ana-decks").replaceChildren();
      $("#ana-credit").replaceChildren();
      $("#ana-nav").replaceChildren();
      body.replaceChildren(el("p", { class: "empty", text: "分析失敗：" + e.message }));
    }
  } finally {
    if (seq === anaSeq) {
      body.classList.remove("loading");
      $("#ana-refresh").disabled = false;
    }
  }
}

$("#ana-refresh").addEventListener("click", () => anaLoad(true));

// 分析裡的「看回放」：同一個結果切到回放畫面，開那一局
async function openReplay(gameId) {
  const run = Ana.data.run;
  setRunView("replay", { openFirst: false });
  await openGame(run, gameId);
  document.querySelector(".game.active")?.scrollIntoView({ block: "center" }); // 左邊列表捲到這一局
}

function replayButton(gameId, label = "看回放") {
  if (!gameId) return el("span", { class: "muted small", text: "（沒有回放）" });
  return el("button", { class: "small-btn", onclick: () => openReplay(gameId), title: "切到回放畫面看這一局" }, label);
}

// ------------------------------------------------------------------ 視角

// 這副牌的封面：用 log 裡的名稱對到結果列表的對戰（結果列表的名稱沒有「（座位 N）」這類標示）
function deckCover(run, d) {
  const seats = d.seats?.length ? d.seats.map((s) => s - 1) : [0, 1];
  for (const name of [d.log_name, stripLabel(d.log_name), stripLabel(d.deck)])
    for (const p of run?.pairings || [])
      for (const s of seats) if (name && p.players[s] === name) return p.decks?.[s];
  return null;
}

// 對打頁的結果有 LLM 駕駛，或 Forge AI 選了難度、風格時，寫出這副牌是誰打的（鏡像對局時特別需要）
function pilotOf(run, d) {
  const pilots = run?.kind === "replay" ? run.pilots || [] : [];
  if (!pilots.some((x) => x && x !== "Forge AI") || d.seats?.length !== 1) return null;
  return `駕駛：${pilots[d.seats[0] - 1] || "Forge AI"}`;
}

function perspButtons(data) {
  const run = runs.find((r) => r.id === data.run);
  return data.decks.map((d, i) => {
    const o = d.overall;
    const draws = o.games - o.decided;
    const record = `${o.wins} 勝 ${o.decided - o.wins} 敗${draws ? ` ${draws} 平` : ""}`;
    const sub = [record, o.decided ? fmtPct(o.winrate) : null, pilotOf(run, d)].filter(Boolean).join("・");
    const seat = d.seats?.length === 1 ? d.seats[0] - 1 : 0;
    const go = () => {
      if (i === Ana.deck) return;
      Ana.deck = i;
      renderAnalysis();
      $("#ana-body").scrollTo(0, 0);
    };
    return el("button", {
      type: "button", role: "radio", class: "ana-persp", "aria-checked": String(i === Ana.deck),
      title: `從 ${d.deck} 的角度看：「我方」是這副牌（${record}）`, onclick: go,
    }, coverTile(deckCover(run, d), seat, { preview: false }),
      el("span", { class: "ap-text" }, el("span", { class: "ap-name", text: d.deck }), el("span", { class: "ap-sub", text: sub })));
  });
}

// ------------------------------------------------------------------ 畫面

function renderAnalysis() {
  const data = Ana.data;
  const deck = data.decks[Ana.deck];
  const nav = $("#ana-nav");
  nav.replaceChildren();
  $("#ana-decks").replaceChildren(...perspButtons(data));
  $("#ana-credit").replaceChildren(artCredit("#ana-decks", { names: true, except: "#run-head" }) || ""); // 上面的封面已經標過的不重複
  // 看坐座位 2 的牌組時，圖表的「我方／對手」顏色對調，跟左欄標頭的座位色一致（提示框在 body 底下，所以設在 body）
  document.body.classList.toggle("persp-seat2", deck.seats?.length === 1 && deck.seats[0] === 2);

  const sections = [];
  const section = (id, title, ...children) => {
    sections.push(el("section", { class: "ana-section", id: `ana-${id}` }, el("h2", { text: title }), ...children));
    nav.append(el("a", { href: `#ana-${id}`, text: title, onclick: (e) => {
      e.preventDefault();
      // 只捲動分析內容區，不捲整頁
      const box = $("#ana-body");
      box.scrollTo({ top: $(`#ana-${id}`).offsetTop - 8, behavior: "smooth" });
    } }));
  };

  section("overview", "總覽", ...overview(data, deck));
  section("tempo", "先後手、調度、對局長度", ...tempo(deck));
  section("mana", "法術力與節奏", ...mana(deck));
  section("cards", "每張牌", ...cards(data, deck));
  section("losses", "輸局模式", ...losses(deck));
  section("damage", "傷害來源", ...damage(deck));
  section("opponent", "對手的互動與威脅", ...opponent(deck));
  section("games", "關鍵局與對局列表", ...games(deck));
  section("ai", "AI 分析報告", ...aiReport(data, deck));

  $("#ana-body").replaceChildren(...sections);
}

function overview(data, deck) {
  const out = [el("p", { class: "muted small", text: `視角：${deck.deck}＝我方，對手是它的對手；左邊可以換成另一方的視角。資料：${data.run}/analysis/` })];
  out.push(el("div", { class: "ana-tiles" }, ...deck.matchups.map((m) =>
    el("div", { class: "ana-tile" },
      el("div", { class: "muted small", text: `對 ${m.opponent}` }),
      el("div", { class: "ana-hero", text: fmtPct(m.winrate) }),
      el("div", { class: "small", text: `95% 區間 ${fmtPct(m.ci[0])}–${fmtPct(m.ci[1])}` }),
      el("div", { class: "muted small", text: `${m.wins} 勝 ${m.decided - m.wins} 敗・平均 ${fmtNum(m.avg_rounds)} 輪・先手 ${fmtPct(m.on_play_rate)}` }),
    ))));
  const warn = [];
  if (deck.ai_weak_cards?.length)
    warn.push(el("li", {}, el("strong", { text: "Forge AI 不會用的牌（Forge 標記的，或效果沒有 AI 邏輯）：" }), ...joinNodes(deck.ai_weak_cards.map(cardRef)), "。這些牌的數據和整體勝率都會偏低。"));
  if (deck.never_used?.length)
    warn.push(el("li", {}, el("strong", { text: "整批對局從沒施放／打出過：" }), ...joinNodes(deck.never_used.map(cardRef)), "。"));
  if ((data.owner_mode || []).includes("evidence"))
    warn.push(el("li", { text: "有些 log 找不到對應的 .dck，牌的歸屬改用 log 內的線索推斷，鏡像對局時可能不準。" }));
  if (warn.length) out.push(el("ul", { class: "banner ana-warn" }, ...warn));
  out.push(el("details", { class: "ana-limits" }, el("summary", { text: "解讀限制（必讀）" }), el("ul", {},
    el("li", { text: "結果是「牌組＋Forge AI 駕駛能力」的表現；AI 打控制、組合技明顯偏弱。" }),
    el("li", { text: "樣本小時信賴區間很寬，區間重疊很多的差異不要當真。" }),
    el("li", { text: "log 沒有抽牌紀錄，看不到手牌。每張牌的勝率是「這局有施放／打出」，不是 17lands 的「在手上」；長局施放的牌較多，有偏誤。" }),
    el("li", { text: "卡地、爆地是從打出的地和施放紀錄推估的；「爆地跡象」和長局高度相關。" }),
    el("li", { text: "Forge 讓上一局的輸家選先手，先後手勝率有選擇偏誤。" }),
  )));
  return out;
}

function tempo(deck) {
  const t = deck.tempo, o = deck.overall.winrate;
  const rows = [["先手", t.play], ["後手", t.draw], ["留 7 張", t.hands["7"]], ["留 6 張", t.hands["6"]], ["留 5 張以下", t.hands["5-"]]];
  const out = [table(["", "局數", "勝率（95% 區間，虛線＝整體）"], rows.map(([k, r]) => [k, r.games, wrCell(r, o)]), { numeric: [1] })];
  if (t.loser_on_play !== null) out.push(el("p", { class: "muted small", text: `上一局輸家拿到先手的比例：${fmtPct(t.loser_on_play)}。` }));
  const rd = t.rounds;
  const keys = Object.keys(rd.all).map(Number).sort((a, b) => a - b);
  const cats = [];
  for (let k = keys[0]; k <= keys[keys.length - 1]; k++) cats.push(k);
  out.push(barChart({
    title: "對局在第幾輪結束（輪＝雙方各一個回合）",
    categories: cats,
    series: [{ name: "我方贏", cls: "s-me", values: cats.map((k) => rd.wins[k] || 0) },
             { name: "我方輸", cls: "s-opp", values: cats.map((k) => rd.losses[k] || 0) }],
    xLabel: "輪",
    tipTitle: (c) => `第 ${c} 輪結束`,
    tipValue: (v) => `${v} 局`,
  }));
  out.push(el("p", { class: "small", text: `贏局平均 ${fmtNum(rd.avg_win)} 輪（中位數 ${fmtNum(rd.median_win)}），輸局平均 ${fmtNum(rd.avg_loss)} 輪（中位數 ${fmtNum(rd.median_loss)}）。` }));
  return out;
}

function mana(deck) {
  const m = deck.mana;
  const bt = m.by_turn.filter((r) => r.games);
  return [
    barChart({
      title: "漏地比例：自己第 T 回合結束時，打出的地少於 T 張的局",
      categories: bt.map((r) => `T${r.turn}`),
      series: [{ name: "漏地比例", cls: "s-me", values: bt.map((r) => r.missed_drop || 0) }],
      yMax: 1, yFmt: (v) => fmtPct(v),
      tipTitle: (c) => `自己的第 ${c.slice(1)} 回合`,
      tipValue: (v, s, i) => `${fmtPct(v)}（平均 ${fmtNum(bt[i].avg_lands, 2)} 張地，${bt[i].games} 局）`,
    }),
    table(["自己的回合", ...bt.map((r) => `T${r.turn}`)], [
      ["還在進行的局數", ...bt.map((r) => r.games)],
      ["平均累計地數", ...bt.map((r) => fmtNum(r.avg_lands, 2))],
      ["漏地比例", ...bt.map((r) => fmtPct(r.missed_drop))],
      ["平均橫置法術力來源次數", ...bt.map((r) => fmtNum(r.avg_mana_tapped, 2))],
    ], { numeric: bt.map((_, i) => i + 1) }),
    el("ul", { class: "ana-facts" },
      el("li", {}, el("strong", { text: "卡地" }), `（${m.screw.definition}）：${fmtPct(m.screw.rate)} 的局。卡地時勝率 ${wrText(m.screw.with)}，沒卡地 ${wrText(m.screw.without)}。`),
      el("li", {}, el("strong", { text: "爆地跡象" }), `（${m.flood.definition}）：${fmtPct(m.flood.rate)} 的局。有跡象時勝率 ${wrText(m.flood.with)}，沒有 ${wrText(m.flood.without)}。`),
      m.cleanup_discards.games ? el("li", { text: `因手牌超過上限而棄牌：${m.cleanup_discards.games} 局，棄掉地 ${m.cleanup_discards.lands} 張、咒語 ${m.cleanup_discards.spells} 張。` }) : null,
    ),
  ];
}

function cards(data, deck) {
  const minGames = data.parameters?.min_games ?? 5;
  const o = deck.overall.winrate;
  const val = {
    card: (c) => c.card, copies: (c) => c.copies ?? -1, games_used: (c) => c.games_used, total: (c) => c.total,
    avg_first_turn: (c) => c.avg_first_turn ?? 99, activations: (c) => c.activations,
    wr: (c) => (enough(c) ? c.wr_used.winrate : -1), delta: (c) => (enough(c) && c.wr_delta !== null ? c.wr_delta : -9),
  };
  const enough = (c) => c.games_used >= minGames && c.wr_unused.decided >= minGames;
  const { key, dir } = Ana.sort;
  const list = [...deck.cards].sort((a, b) => {
    const va = val[key](a), vb = val[key](b);
    return (typeof va === "string" ? va.localeCompare(vb) : va - vb) * dir || a.card.localeCompare(b.card);
  });
  const onSort = (k) => {
    Ana.sort = { key: k, dir: Ana.sort.key === k ? -Ana.sort.dir : k === "card" ? 1 : -1 };
    const wrap = $("#ana-cards .ana-table-wrap");
    wrap.replaceWith(cards(data, deck)[1]);
  };
  const rows = list.map((c) => [
    el("span", {}, cardRef(c.card), c.in_deck ? null : el("span", { class: "muted small", text: "（牌表外）" }),
      c.in_deck && c.games_used === 0 ? el("span", { class: "tag-warn", text: "沒用過" }) : null),
    c.copies, `${c.games_used}（${fmtPct(c.used_rate)}）`, c.total, fmtNum(c.avg_first_turn), c.earliest_turn,
    c.activations || "", enough(c) ? wrCell(c.wr_used, o) : "—",
    enough(c) && c.wr_delta !== null ? `${c.wr_delta >= 0 ? "+" : ""}${(c.wr_delta * 100).toFixed(0)}%` : "—",
  ]);
  return [
    el("p", { class: "muted small", text: `「使用」＝施放（地則是打出）。勝率差＝使用局勝率減未使用局勝率；使用局數少於 ${minGames} 局的不列勝率。點欄位標題排序。` }),
    table(["牌", "張數", "使用局數", "總次數", "平均首次回合", "最早", "起動", "使用局勝率（虛線＝整體）", "勝率差"], rows, {
      numeric: [1, 2, 3, 4, 5, 6, 8], onSort, sortKey: key, sortDir: dir,
      keys: ["card", "copies", "games_used", "total", "avg_first_turn", null, "activations", "wr", "delta"],
    }),
  ];
}

function pairBar(a, b) {
  const W = 120;
  return el("span", { class: "pair-bar" },
    svg("svg", { width: W, height: 14, "aria-hidden": "true" },
      svg("rect", { x: 0, y: 1, width: Math.max(1, W * (a || 0)), height: 5, rx: 2, class: "s-opp-fill" }),
      svg("rect", { x: 0, y: 8, width: Math.max(1, W * (b || 0)), height: 5, rx: 2, class: "s-me-fill" })));
}

function losses(deck) {
  const ls = deck.losses;
  if (!ls.losses) return [el("p", { text: "沒有輸局。" })];
  const out = [
    el("p", { class: "small", text: `共 ${ls.losses} 場輸局。輸的原因：${ls.reasons_lost.map(([k, v]) => `${k}（${v}）`).join("、")}。下表比較各情況在輸局和贏局的出現比例；輸局比例明顯較高的，才是輸的常見模式。` }),
    legend([["s-opp", "輸局", "rect"], ["s-me", "贏局", "rect"]]),
    table(["情況", "輸局", "贏局", ""], ls.tags.map((x) => [x.tag, `${x.losses}（${fmtPct(x.loss_rate)}）`, `${x.wins}（${fmtPct(x.win_rate)}）`, pairBar(x.loss_rate, x.win_rate)]), { numeric: [1, 2] }),
    el("ul", { class: "ana-facts" },
      el("li", { text: `輸局時對手平均還剩 ${fmtNum(ls.opp_life_left_in_losses)} 點生命；贏局時我方平均還剩 ${fmtNum(ls.my_life_left_in_wins)} 點。` }),
      el("li", { text: `輸局中，生命從第 ${fmtNum(ls.fell_behind_for_good_round.avg)} 輪（中位數 ${fmtNum(ls.fell_behind_for_good_round.median)}）起落後對手並且再也沒追上。` })),
  ];
  const charts = el("div", { class: "ana-chart-row" });
  for (const [title, curve] of [["贏局的平均生命", ls.life_curve_wins], ["輸局的平均生命", ls.life_curve_losses]]) {
    if (!curve.length) continue;
    const max = Math.max(20, ...curve.flatMap((c) => [c.me, c.opp]));
    charts.append(lineChart({
      title, xs: curve.map((c) => c.round), yMax: Math.ceil(max / 5) * 5, ticks: Math.ceil(max / 5), xLabel: "輪",
      series: [{ name: "我方", cls: "s-me", values: curve.map((c) => c.me) }, { name: "對手", cls: "s-opp", values: curve.map((c) => c.opp) }],
      note: `只算還沒結束的局（第 ${curve[curve.length - 1].round} 輪還剩 ${curve[curve.length - 1].games} 局）。`,
    }));
  }
  out.push(charts);
  if (ls.damage_sources.length) {
    out.push(el("h3", { text: "輸局中對我方造成傷害的來源" }));
    out.push(table(["來源", "屬於", "總傷害", "占比", "出現局數"],
      ls.damage_sources.map((d) => [cardRef(d.source), d.owner, d.amount, fmtPct(d.share), d.games]), { numeric: [2, 3, 4] }));
  }
  return out;
}

function damage(deck) {
  if (!deck.damage_dealt?.length) return [el("p", { class: "muted", text: "沒有記錄到我方對對手造成的傷害。" })];
  return [
    el("p", { class: "muted small", text: "所有局中我方對對手造成的傷害。" }),
    table(["來源", "總傷害", "占比", "其中戰鬥傷害", "每局平均", "出現局數"],
      deck.damage_dealt.map((d) => [cardRef(d.source), d.amount, fmtPct(d.share), fmtPct(d.combat_share), fmtNum(d.per_game, 2), d.games]),
      { numeric: [1, 2, 3, 4, 5] }),
  ];
}

function opponent(deck) {
  const ls = deck.losses;
  const kv = (pairs) => (pairs.length ? joinNodes(pairs.map(([k, v]) => el("span", {}, cardRef(k), ` ×${v}`))) : "無");
  return [
    el("ul", { class: "ana-facts" },
      el("li", {}, el("strong", { text: "我方被反擊的牌：" }), kv(ls.countered)),
      el("li", {}, el("strong", { text: "對手用來反擊的牌：" }), kv(ls.counter_spells)),
      el("li", {}, el("strong", { text: "對手指定我方目標的咒語：" }), kv(ls.opp_targeting_spells)),
      el("li", {}, el("strong", { text: "最常被對手指定的我方牌：" }), kv(ls.my_cards_targeted)),
      el("li", {}, el("strong", { text: "我方離開戰場最多的牌：" }), kv(ls.my_cards_left_battlefield), el("span", { class: "muted", text: "（被移除、陣亡、被彈回都算）" }))),
    el("h3", { text: "對手施放的牌：在我方輸局和贏局的出現比例" }),
    el("p", { class: "muted small", text: "差距大的是對手的關鍵牌；但對手的貴牌只在長局出現，而我方輸局通常比較長，要一起考慮。" }),
    legend([["s-opp", "輸局出現", "rect"], ["s-me", "贏局出現", "rect"]]),
    table(["對手的牌", "輸局出現", "贏局出現", "", "差距", "平均首次回合"],
      deck.opponent_cards.map((c) => [cardRef(c.card), fmtPct(c.in_losses), fmtPct(c.in_wins), pairBar(c.in_losses, c.in_wins),
        `${c.gap >= 0 ? "+" : ""}${(c.gap * 100).toFixed(0)}%`, fmtNum(c.avg_first_turn)]), { numeric: [1, 2, 4, 5] }),
  ];
}

function games(deck) {
  const out = [];
  if (deck.key_games?.length) {
    out.push(el("ul", { class: "ana-key-games" }, ...deck.key_games.map((k) =>
      el("li", {}, replayButton(k.replay), el("strong", { text: k.tag }),
        el("span", { class: "muted small", text: `${k.rounds} 輪・${k.game}` })))));
  }
  const tags = [...new Set(deck.games.flatMap((g) => g.tags))];
  const filterSel = el("select", { "aria-label": "篩選對局" },
    el("option", { value: "losses", text: "只看輸局" }), el("option", { value: "wins", text: "只看贏局" }), el("option", { value: "all", text: "全部" }),
    ...tags.map((t) => el("option", { value: `tag:${t}`, text: `輸局：${t}` })));
  filterSel.value = Ana.gameFilter;
  const holder = el("div");
  const draw = () => {
    const f = Ana.gameFilter;
    const list = deck.games.filter((g) =>
      f === "all" ? true : f === "wins" ? g.winner === 1 : f === "losses" ? g.winner === 2 : g.winner === 2 && g.tags.includes(f.slice(4)));
    holder.replaceChildren(table(["", "結果", "對手", "輪數", "先後手", "留牌", "終局生命（我／對手）", "情況"],
      list.map((g) => [replayButton(g.replay, "回放"),
        el("span", { class: g.winner === 1 ? "g-res win" : g.winner === 2 ? "g-res loss" : "", text: g.winner === 1 ? "勝" : g.winner === 2 ? "敗" : "平" }),
        g.opponent, g.rounds, g.on_play === 1 ? "先手" : "後手", g.hand, `${g.my_life} / ${g.opp_life}`, g.tags.join("、")]),
      { numeric: [3, 5] }), el("p", { class: "muted small", text: `${list.length} 局` }));
  };
  filterSel.addEventListener("change", () => { Ana.gameFilter = filterSel.value; draw(); });
  draw();
  out.push(el("div", { class: "row" }, el("label", { class: "field inline" }, "篩選 ", filterSel)), holder);
  return out;
}

// ------------------------------------------------------------------ AI 分析報告
// 基本數據分析是程式自動算的；AI 報告要手動按，用「設定 → LLM 駕駛」裡的本機模型或付費平台的 API 寫。

// AI 報告每副牌的視角各一份（analysis/ai-report--<slug>.md），API 都帶 ?deck=<slug>。
// owner：目前畫面上那一份 AI 報告區塊。切視角、重新分析會重建畫面，舊區塊的輪詢回來時
// 要直接結束，不能去清新區塊的 timer（以前會清掉，畫面就卡在「已經 N 秒」）
// draft：還沒按「產生」的 prompt 和選的 LLM。切視角、重新分析會重建畫面，要接著用，不然改到一半的 prompt 會被蓋掉
const AiRep = { settings: null, timer: null, owner: null, draft: null };

async function aiSettings() {
  // 每次重畫都重新讀：在設定頁新增、刪除 LLM 駕駛後，這裡的清單才會跟著變（讀兩個小 JSON，很快）
  AiRep.settings = await api("/api/report/settings");
  return AiRep.settings;
}

function aiReport(data, deck) {
  const run = data.run;
  const slug = deck.slug;
  const url = `/api/analysis/${encodeURIComponent(run)}/ai-report?deck=${encodeURIComponent(slug)}`;
  const me = (AiRep.owner = {});
  clearTimeout(AiRep.timer); // 舊區塊排好的下一次輪詢不用再跑，新區塊會自己開始
  const status = el("p", { class: "muted small" });
  const body = el("div", { class: "ai-report" });
  const sel = el("select", { "aria-label": "用哪一組 LLM 寫報告" });
  const prompt = el("textarea", { rows: 14, spellcheck: "false", "aria-label": "AI 分析報告的 prompt" });
  const edited = el("span", { class: "muted small" });
  const startBtn = el("button", { text: "產生 AI 報告" });
  const resetBtn = el("button", { class: "small-btn", text: "還原預設 prompt" });

  const markEdited = () => {
    const def = AiRep.settings?.default_prompt?.trim();
    edited.textContent = prompt.value.trim() && prompt.value.trim() !== def ? "（已修改，產生報告時會一併存起來）" : "（預設）";
  };
  const keepDraft = () => (AiRep.draft = { prompt: prompt.value, profile: sel.value });
  prompt.addEventListener("input", () => { keepDraft(); markEdited(); });
  sel.addEventListener("change", keepDraft);
  resetBtn.addEventListener("click", () => { prompt.value = AiRep.settings.default_prompt; keepDraft(); markEdited(); });

  const showSaved = (rep) => {
    body.replaceChildren(
      rep.meta ? el("p", { class: "muted small", text: `${rep.meta}（analysis/ai-report--${slug}.md）` }) : "",
      renderMarkdown(rep.text));
  };

  // 畫面重建過、換了結果或換了視角就不再更新
  const current = () => AiRep.owner === me && Ana.data?.run === run && Ana.data.decks[Ana.deck]?.slug === slug;
  const poll = async () => {
    if (!current()) return;
    clearTimeout(AiRep.timer);
    let job;
    try {
      job = await api(url);
    } catch (e) {
      if (current()) status.textContent = "讀取失敗：" + e.message;
      return;
    }
    if (!current()) return;
    startBtn.disabled = job.status === "running";
    if (job.status === "running") {
      status.textContent = `${job.profile}（${job.model}）：${job.message}　已經 ${job.elapsed} 秒`;
      if (job.text) body.replaceChildren(renderMarkdown(job.text));
      AiRep.timer = setTimeout(poll, 1500);
    } else if (job.status === "done") {
      status.textContent = job.message + (job.result?.notes?.length ? "。資料太長有截斷：" + job.result.notes.join("；") : "");
      showSaved({ text: job.text, meta: `${job.profile}（${job.model}）` });
    } else if (job.status === "error") {
      status.textContent = "失敗：" + job.message;
    } else if (job.status === "saved") {
      status.textContent = "";
      showSaved(job);
    } else {
      status.textContent = `還沒有 ${deck.deck} 視角的 AI 報告。選好用哪一組 LLM，按「產生 AI 報告」。`;
    }
  };

  startBtn.addEventListener("click", async () => {
    if (!sel.value) return;
    startBtn.disabled = true;
    status.textContent = "送出中…";
    try {
      await api(url, {
        method: "POST", body: { profile: sel.value, prompt: prompt.value } });
      AiRep.settings.profile = sel.value;
      const def = AiRep.settings.default_prompt.trim();
      AiRep.settings.prompt = prompt.value.trim() && prompt.value.trim() !== def ? prompt.value : null;
      AiRep.draft = null; // 已經存起來了
      body.replaceChildren();
      poll();
    } catch (e) {
      status.textContent = "失敗：" + e.message;
      startBtn.disabled = false;
    }
  });

  aiSettings().then((st) => {
    const usable = st.profiles;
    sel.replaceChildren(...usable.map((p) =>
      el("option", { value: p.id, text: p.name + (p.name.includes(p.model) ? "" : `（${p.model}）`)
        + (CLOUD.includes(p.backend) ? `・${BACKEND_LABELS[p.backend]} 會計費` : "") })));
    if (!usable.length) {
      sel.append(el("option", { value: "", text: "（沒有可用的 LLM，請到「設定 → LLM 駕駛」新增本機模型，或 Claude、ChatGPT、Gemini 的 API）" }));
      startBtn.disabled = true;
    }
    const draft = AiRep.draft;
    if (draft && usable.some((p) => p.id === draft.profile)) sel.value = draft.profile;
    else if (usable.some((p) => p.id === st.profile)) sel.value = st.profile;
    else {
      const local = usable.find((p) => !CLOUD.includes(p.backend)); // 沒選過就先用本機模型（免費）
      if (local) sel.value = local.id;
    }
    prompt.value = draft ? draft.prompt : st.prompt || st.default_prompt;
    markEdited();
    poll();
  }).catch((e) => { status.textContent = "讀不到 LLM 駕駛設定：" + e.message; });

  const out = [
    el("p", { class: "muted small", text: `從 ${deck.deck} 的角度：把上面的統計、雙方牌表與卡牌內容、關鍵局紀錄交給 LLM，寫成輸贏原因、每張牌的評價和換牌建議。每個視角各一份，換視角看另一方的報告。用哪一組 LLM 在「設定 → LLM 駕駛」管理；本機模型免費但較慢，資料太長時會截斷關鍵局。` }),
    el("div", { class: "row-buttons" }, el("label", { class: "field inline" }, "用 ", sel), startBtn),
    el("details", { class: "ai-prompt" }, el("summary", {}, "Prompt ", edited),
      prompt, el("div", { class: "row-buttons" }, resetBtn,
        el("span", { class: "muted small", text: "統計和對局資料會自動接在 prompt 後面，不用自己貼。" }))),
    status, body,
  ];
  if (data.claude_report) {
    out.push(el("h3", { text: "Claude Code 寫的報告" }),
      el("p", { class: "muted small", text: "來自 analysis/claude-report.md（由 Claude Code 的 deck-analysis skill 產生；整批一份，每個視角都顯示同一份）。" }),
      renderMarkdown(data.claude_report));
  } else {
    out.push(el("p", { class: "muted small", text: "也可以在 Claude Code 裡輸入 /deck-analysis，讓 Claude 讀更多對局細節後寫報告（存成 analysis/claude-report.md，會顯示在這裡）。" }));
  }
  return out;
}
