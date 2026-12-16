// 自己打的牌桌動作：牌的移動、衝撞、數字、連線、停頓。規則和秒數見 docs/play-feel.md。
// 牌桌每次都整個重畫（play.js），這裡比對重畫前後每張牌的位置，讓它從舊的地方移到新的地方。
"use strict";

const Fx = (() => {
  const MOVE = 260, SLOW = 450, LEAVE = 320, STRIKE = 420; // SLOW：對手的動作，要讓人跟得上
  const EASE = "cubic-bezier(.2,.7,.2,1)"; // 自己的：一按就動
  const GLIDE = "cubic-bezier(.4,0,.2,1)"; // 對手的：慢慢起步、慢慢停
  const PACE = { normal: 1, fast: 0.5, off: 0 };
  const calm = matchMedia("(prefers-reduced-motion: reduce)"); // 系統設定「減少動態效果」：不移動，只留停頓和標示
  const layer = () => $("#play-fx");
  let rate = "normal";
  let hurry = false; // 玩家按了跳過，或排隊的太多
  let skipping = false;
  let reading = false; // 停著等玩家看完
  let travel = MOVE; // 這一次重畫，牌移動要多久
  let wake = null;
  let last = new Map(); // 牌的 id → 最後看到的位置（暫時不在畫面上的牌，之後從那裡出發）
  const flying = new Map(); // 牌的 id → 分身飛到什麼時候（這段時間本尊先藏著）

  const pace = () => (skipping || document.hidden ? 0 : PACE[rate] * (hurry ? 0.5 : 1));
  const moving = () => pace() > 0 && !calm.matches;
  const dur = (ms) => Math.max(1, ms * pace());

  function wait(ms) {
    if (!(ms * pace() > 0)) return Promise.resolve();
    return new Promise((done) => {
      const t = setTimeout(end, ms * pace());
      function end() {
        clearTimeout(t);
        wake = null;
        done();
      }
      wake = end;
    });
  }
  // 一直停到玩家按下去（點牌桌、空白鍵、「繼續」）。只放行這一次，後面照常播
  const canRead = () => rate === "normal" && !skipping && !document.hidden;
  async function read() {
    if (!canRead()) return;
    reading = true;
    await new Promise((done) => (wake = done));
    reading = false;
    wake = null;
  }
  function skip() {
    if (reading) return wake();
    skipping = true;
    wake?.();
    for (const a of layer().getAnimations({ subtree: true })) a.finish();
  }

  // ---------------------------------------------------------------- 位置

  const center = (r) => ({ x: r.left + r.width / 2, y: r.top + r.height / 2 });
  const ofEl = (e) => e && e.getBoundingClientRect();

  // 現在畫面上每張牌在哪裡。疊在一起的牌（×3）都算在那一疊的位置；堆疊上的咒語用來源牌的 id
  function survey(root) {
    const m = new Map();
    for (const node of root.querySelectorAll(".card[data-card], [data-spell]")) {
      const id = Number(node.dataset.card ?? node.dataset.spell);
      if (node.closest(".play-panel") || m.has(id)) continue;
      const spot = { node, rect: ofEl(node), w: node.offsetWidth, h: node.offsetHeight, tapped: node.classList.contains("tapped"), box: node.closest("[data-fxbox]") };
      m.set(id, spot);
      for (const x of node.dataset.pileCards?.split(" ") || []) if (!m.has(Number(x))) m.set(Number(x), { ...spot, under: true });
    }
    return m;
  }

  const turn = (tapped) => (tapped ? " rotate(90deg)" : "");

  function ghost(spot, from, to, { ms = MOVE, easing = EASE, shrink = 1, fade = false, grow = null } = {}) {
    if (!moving()) return;
    const g = spot.node.cloneNode(true);
    g.removeAttribute("id");
    for (const x of [g, ...g.querySelectorAll("*")]) for (const a of ["data-card", "data-spell", "data-stack", "tabindex", "title"]) x.removeAttribute(a);
    g.classList.remove("can", "target", "chosen", "changed", "stacked", "stacked-1", "stacked-2", "stacked-3"); // 飛的是一張，不是一疊
    g.classList.add("fx-ghost");
    const a = center(from), b = center(to);
    Object.assign(g.style, { width: `${spot.w}px`, height: `${spot.h}px`, left: `${a.x - spot.w / 2}px`, top: `${a.y - spot.h / 2}px` });
    layer().append(g);
    const t = turn(spot.tapped);
    const anim = g.animate(
      [{ transform: `translate(0,0)${t} scale(${grow ?? 1})`, opacity: 1 }, { transform: `translate(${b.x - a.x}px,${b.y - a.y}px)${t} scale(${shrink})`, opacity: fade ? 0 : 1 }],
      { duration: dur(ms), easing },
    );
    anim.onfinish = anim.oncancel = () => g.remove();
  }

  // slow＝這一步是對手做的，整個盤面用同一個慢的節奏動。
  // 重畫之後呼叫。before＝重畫前的 survey；origin(id)、exit(id) 告訴我們新出現的牌從哪來、不見的牌去哪（元素或 null）
  function settle(root, before, { origin, exit, slow = false }) {
    const now = survey(root);
    const easing = slow ? GLIDE : EASE;
    travel = slow ? SLOW : MOVE;
    if (before && moving()) {
      const t = performance.now();
      for (const [id, n] of now) {
        const o = before.get(id);
        if (n.under) { // 疊進同名的那一疊：飛過去疊上；本來就在同一區的不用動
          const from = o ? o.rect : origin(id) === "seen" ? last.get(id) : ofEl(origin(id));
          if (from && o?.box !== n.box) ghost(n, from, n.rect, { ms: travel, easing, grow: Math.min(1, from.width / n.w) });
          continue;
        }
        const from = o?.rect ?? (origin(id) === "seen" ? last.get(id) : ofEl(origin(id)));
        const left = (flying.get(id) || 0) - t;
        if (left > 0) n.node.animate([{ opacity: 0 }, { opacity: 0 }], { duration: left });
        if (!from) {
          n.node.animate([{ transform: `scale(.6)${turn(n.tapped)}`, opacity: 0 }, {}], { duration: dur(travel), easing });
          continue;
        }
        const a = center(from), b = center(n.rect);
        const dx = a.x - b.x, dy = a.y - b.y;
        const was = o ? o.tapped : n.tapped;
        if (Math.abs(dx) + Math.abs(dy) < 3 && was === n.tapped) continue;
        const scale = o ? o.w / n.w : Math.min(1, from.width / n.w);
        if (o ? o.box === n.box : false) {
          n.node.animate([{ transform: `translate(${dx}px,${dy}px)${turn(was)} scale(${scale})` }, {}], { duration: dur(travel), easing });
        } else { // 換到另一個會裁切的框（手牌 → 戰場）：用分身飛過去，不然半路會被框切掉
          ghost(n, from, n.rect, { ms: travel, easing, grow: scale });
          n.node.animate([{ opacity: 0 }, { opacity: 0 }], { duration: dur(travel) });
          flying.set(id, t + dur(travel));
        }
      }
      for (const [id, o] of before) {
        if (now.has(id)) continue;
        const to = exit(id);
        if (to === undefined) continue; // 不知道去哪：直接消失，等它再出現
        ghost(o, o.rect, to ? ofEl(to) : o.rect, { ms: LEAVE, shrink: 0.3, fade: true });
      }
    }
    for (const [id, n] of now) last.set(id, n.rect);
    return now;
  }

  // 異能放上堆疊：從來源牌上冒出來（來源牌還留在原地）
  function emerge(node, source) {
    if (!node || !source || !moving()) return;
    const a = center(ofEl(source)), b = center(ofEl(node));
    node.animate([{ transform: `translate(${a.x - b.x}px,${a.y - b.y}px) scale(.3)`, opacity: 0.3 }, {}], { duration: dur(travel), easing: travel === SLOW ? GLIDE : EASE });
  }

  // ---------------------------------------------------------------- 打擊

  // 數字留在 fx 層，牌桌重畫也不會斷
  function float(target, text, cls = "") {
    const r = ofEl(target);
    if (!r || pace() === 0) return;
    const c = center(r);
    if (target.matches(".avatar")) c.x = r.right + 30; // 放在頭像旁邊，不蓋住生命
    const n = el("div", { class: `fx-float ${cls}`, text, style: `left:${c.x}px;top:${c.y}px` });
    layer().append(n);
    const up = calm.matches ? 0 : -46;
    n.animate([{ transform: "translate(-50%,-50%) scale(.6)", opacity: 0 }, { transform: "translate(-50%,-60%) scale(1.25)", opacity: 1, offset: 0.15 },
      { transform: "translate(-50%,-70%) scale(1)", opacity: 1, offset: 0.6 }, { transform: `translate(-50%, ${up - 20}px)`, opacity: 0 }], { duration: 1100 }).onfinish = () => n.remove();
  }

  // 被打到：晃動加閃色。傷害越大晃得越多
  function hit(target, amount = 1) {
    if (!target || pace() === 0) return;
    const d = calm.matches ? 0 : Math.min(12, 3 + amount * 1.5);
    const t = turn(target.classList.contains("tapped"));
    target.animate([0, -d, d, -d / 2, d / 2, 0].map((x) => ({ transform: `translate(${x}px,0)${t}` })), { duration: 260 });
    const red = getComputedStyle(target).getPropertyValue("--err");
    target.animate([{ boxShadow: `0 0 0 5px ${red}, inset 0 0 0 40px color-mix(in srgb, ${red} 45%, transparent)` }, { boxShadow: `0 0 0 0 transparent, inset 0 0 0 40px transparent` }], { duration: 420 });
  }

  // 一次攻擊：後退蓄力 → 衝過去 → 彈回。碰到的那一刻呼叫 onHit；等到彈回才結束
  async function strike(node, target, amount, onHit) {
    if (!node || !target || !moving()) {
      onHit();
      return wait(STRIKE * 0.6);
    }
    const a = center(ofEl(node)), tr = ofEl(target), b = center(tr);
    const len = Math.hypot(b.x - a.x, b.y - a.y) || 1;
    const reach = Math.max(0, len - Math.min(tr.height, tr.width) * 0.6) / len; // 停在目標邊上，不是疊到正中間
    const [dx, dy] = [(b.x - a.x) * reach, (b.y - a.y) * reach];
    const back = Math.min(22, 8 + amount * 2);
    const [ux, uy] = [(-(b.x - a.x) / len) * back, (-(b.y - a.y) / len) * back];
    const spot = { node, w: node.offsetWidth, h: node.offsetHeight };
    const g = node.cloneNode(true); // 分身在最上層，衝到玩家頭像時不會被牌桌的框切掉
    for (const x of ["data-card", "tabindex"]) g.removeAttribute(x);
    g.classList.add("fx-ghost");
    g.classList.remove("tapped");
    Object.assign(g.style, { width: `${spot.w}px`, height: `${spot.h}px`, left: `${a.x - spot.w / 2}px`, top: `${a.y - spot.h / 2}px` });
    layer().append(g);
    node.style.opacity = "0";
    const total = dur(STRIKE);
    const anim = g.animate(
      [{ transform: "translate(0,0)", easing: "ease-out" }, { transform: `translate(${ux}px,${uy}px) scale(1.06)`, offset: 0.3, easing: "cubic-bezier(.6,0,1,.6)" },
        { transform: `translate(${dx}px,${dy}px) scale(1.06)`, offset: 0.52, easing: "ease-out" }, { transform: "translate(0,0)" }],
      { duration: total },
    );
    anim.onfinish = anim.oncancel = () => {
      g.remove();
      node.style.opacity = "";
    };
    await wait(STRIKE * 0.52);
    onHit();
    await wait(STRIKE * 0.48);
  }

  // 咒語或異能的傷害：一顆光點從來源飛到目標
  async function bolt(from, to, onHit) {
    if (from && to && moving()) {
      const a = center(ofEl(from)), b = center(ofEl(to));
      const n = el("div", { class: "fx-bolt", style: `left:${a.x}px;top:${a.y}px` });
      layer().append(n);
      n.animate([{ transform: "translate(-50%,-50%) scale(.5)" }, { transform: `translate(calc(-50% + ${b.x - a.x}px), calc(-50% + ${b.y - a.y}px)) scale(1.2)` }],
        { duration: dur(220), easing: "cubic-bezier(.5,0,1,.7)" }).onfinish = () => n.remove();
      await wait(220);
    }
    onHit();
    await wait(260);
  }

  function banner(text, cls, ms) {
    if (pace() === 0) return;
    const n = el("div", { class: `fx-banner ${cls}`, text });
    $("#play-table").append(n);
    n.animate([{ opacity: 0, transform: "translate(-50%,-50%) scaleX(.7)" }, { opacity: 1, transform: "translate(-50%,-50%)", offset: 0.2 },
      { opacity: 1, transform: "translate(-50%,-50%)", offset: 0.75 }, { opacity: 0, transform: "translate(-50%,-50%)" }], { duration: dur(ms) + 120 }).onfinish = () => n.remove();
  }

  // ---------------------------------------------------------------- 連線

  const GROW = 220; // 線從來源長到目標
  let wires = []; // [{key, from, to, cls}]：from、to 是函式，畫的時候才找元素（牌桌可能重畫過）
  let aim = null; // {from}：跟著滑鼠的瞄準線
  let mouse = null;
  const born = new Map(); // 線的 key → 什麼時候開始長；已經在畫面上的線，牌桌重畫時不會再長一次

  // 牌桌捲動時，端點超出牌桌的部分貼在邊上
  function clamp(p, r) {
    return { x: Math.min(r.right, Math.max(r.left, p.x)), y: Math.min(r.bottom, Math.max(r.top, p.y)) };
  }
  // 從中心往對方走，停在框外一點點
  function edge(r, toward) {
    const c = center(r), dx = toward.x - c.x, dy = toward.y - c.y;
    const k = Math.min(1, 1 / Math.max(Math.abs(dx) / (r.width / 2 + 5) || 0, Math.abs(dy) / (r.height / 2 + 5) || 0, 0.0001));
    return { x: c.x + dx * k, y: c.y + dy * k };
  }
  const svgEl = (tag, attrs, ...kids) => {
    const e = document.createElementNS("http://www.w3.org/2000/svg", tag);
    for (const [k, x] of Object.entries(attrs)) e.setAttribute(k, x);
    e.append(...kids);
    return e;
  };
  // 往上拱的控制點。橫向越遠拱得越高，正上正下就是直的，所以瞄準時滑鼠繞一圈，線也不會突然翻面
  function arch(a, b, table) {
    const lift = Math.min(170, Math.abs(b.x - a.x) * 0.35);
    return { x: (a.x + b.x) / 2, y: Math.max(table.top + 12, (a.y + b.y) / 2 - lift) };
  }
  // 一支箭：尾巴細、越靠近目標越粗，最後是箭頭。grown：長到哪裡了（0～1）
  function arrow(a, c, b, width, grown) {
    const at = (t) => ({ x: (1 - t) ** 2 * a.x + 2 * t * (1 - t) * c.x + t * t * b.x, y: (1 - t) ** 2 * a.y + 2 * t * (1 - t) * c.y + t * t * b.y });
    const len = Math.hypot(b.x - a.x, b.y - a.y) || 1;
    const w = width * Math.min(1, len / 70);
    const neck = Math.max(0, grown - (w * 2.4) / len);
    const left = [], right = [];
    const side = (p, q, half) => { // p 到 q 這個方向的左右兩點
      const d = Math.hypot(q.x - p.x, q.y - p.y) || 1, nx = (-(q.y - p.y) / d) * half, ny = ((q.x - p.x) / d) * half;
      return [{ x: p.x + nx, y: p.y + ny }, { x: p.x - nx, y: p.y - ny }];
    };
    const tip = at(grown);
    for (let i = 0; i <= 20; i++) {
      const t = (neck * i) / 20;
      const [l, r] = side(at(t), at(t + 0.01), 0.8 + (w / 2 - 0.8) * (t / (neck || 1)));
      left.push(l);
      right.push(r);
    }
    const [hl, hr] = side(at(neck), tip, w * 1.35);
    return `M${[...left, hl, tip, hr, ...right.reverse()].map((p) => `${p.x.toFixed(1)} ${p.y.toFixed(1)}`).join("L")}Z`;
  }

  const WIDTH = { atk: 8, me: 10, opp: 12, aim: 10 };
  const rub = () => {
    for (const n of $("#play-wires").querySelectorAll(".wire")) n.remove();
  };
  let frame = null;
  function draw() {
    frame = null;
    rub();
    const svg = $("#play-wires"), table = ofEl($("#play .table-wrap"));
    if (!table) return;
    const now = performance.now();
    const aimed = new Map(); // 被指著的牌或頭像 → 誰指的
    let growing = false;
    const add = (a, b, cls, grown) => {
      const kind = cls.split(" ")[0], id = `fade-${svg.childElementCount}`;
      const g = svgEl("linearGradient", { id, gradientUnits: "userSpaceOnUse", x1: a.x, y1: a.y, x2: b.x + 0.1, y2: b.y + 0.1 }, // 尾巴淡，讓下面的牌看得清楚
        svgEl("stop", { offset: 0, "stop-opacity": 0.15 }), svgEl("stop", { offset: 0.6, "stop-opacity": 0.85 }), svgEl("stop", { offset: 1, "stop-opacity": 1 }));
      svg.append(svgEl("g", { class: `wire ${cls}` }, g, svgEl("path", { d: arrow(a, arch(a, b, table), b, WIDTH[kind], grown), fill: `url(#${id})` })));
    };
    // 端點朝著彎過去的方向找，線才會垂直碰到目標的邊
    const ends = (from, to) => {
      const c = arch(center(from), center(to), table);
      return [clamp(edge(from, c), table), clamp(edge(to, c), table)];
    };
    for (const w of wires) {
      const t = born.get(w.key) ?? 0;
      const grown = t && moving() ? 1 - (1 - Math.min(1, Math.max(0, (now - t) / dur(GROW)))) ** 2 : 1;
      if (grown < 1) growing = true;
      const target = w.to(), from = ofEl(w.from()), to = ofEl(target);
      if (!grown || !from?.width || !to?.width) continue;
      add(...ends(from, to), w.cls, grown);
      if (grown === 1) aimed.set(target, w.cls);
    }
    const from = aim && mouse && ofEl(aim.from());
    if (from?.width) {
      const hot = document.elementFromPoint(mouse.x, mouse.y)?.closest("#play .target"); // 移到可以選的目標上就吸過去
      const [a, b] = hot ? ends(from, ofEl(hot)) : [edge(from, arch(center(from), mouse, table)), mouse];
      add(a, b, hot ? "aim locked" : "aim", 1);
    }
    for (const n of document.querySelectorAll("#play [data-aimed]")) if (!aimed.has(n)) delete n.dataset.aimed;
    for (const [n, cls] of aimed) n.dataset.aimed = cls;
    // 線還在長、或牌還在動（端點會跟著跑）：下一格再畫
    const busy = growing || (wires.length && $("#play .table-wrap").getAnimations({ subtree: true }).some((x) => !(x instanceof CSSAnimation) && !(x instanceof CSSTransition)));
    if (busy) frame = requestAnimationFrame(draw);
  }
  // 新的線等牌走到位才開始長；原本就在的線一直留著
  function wire(list, aiming) {
    wires = list;
    aim = aiming;
    const keys = new Set(list.map((w) => w.key));
    for (const k of born.keys()) if (!keys.has(k)) born.delete(k);
    for (const k of keys) if (!born.has(k)) born.set(k, moving() ? performance.now() + dur(travel) : 0);
    cancelAnimationFrame(frame);
    draw();
  }
  let queued = false;
  const redraw = () => {
    if (queued || !(wires.length || aim)) return;
    queued = true;
    requestAnimationFrame(() => {
      queued = false;
      cancelAnimationFrame(frame);
      draw();
    });
  };
  $("#play").addEventListener("pointermove", (e) => {
    mouse = { x: e.clientX, y: e.clientY };
    if (aim) redraw();
  });
  $("#play").addEventListener("scroll", redraw, true);
  addEventListener("resize", redraw);

  function clear() {
    if (reading) wake();
    wires = [];
    aim = null;
    cancelAnimationFrame(frame);
    born.clear();
    last = new Map();
    flying.clear();
    rub();
    for (const n of layer().querySelectorAll(":scope > :not(svg)")) n.remove();
  }

  return {
    survey, settle, emerge, float, hit, strike, bolt, banner, wire, wait, read, canRead, skip, clear,
    setRate: (r) => (rate = r in PACE ? r : "normal"),
    hurry: (on) => (hurry = on),
    resume: () => (skipping = false),
  };
})();
