// 對打頁「我自己」：在網頁上打一局。盤面、提示、問題都由 Forge 決定（Java 的 WebGui），這裡只負責畫和把點擊送回去。
// 牌的樣子、詳細資料、log 的翻譯跟回放共用 app.js／logtext.js。
"use strict";

const Play = (() => {
  const tab = $("#tab-battle");
  let job = null; // 正在打的工作 id
  let v = null; // 最新的畫面（play.PlaySession.view）
  let names = []; // 雙方在 Forge 裡的名稱，顯示時換成「你／對手」
  let base = new Map(); // 上次輪到你動作時每張牌的樣子：標出對手動作之後變了什麼
  let openPile = null; // {seat, zone, label}
  let shownAsk = null;
  let seenNote = 0;
  let flash = null; // {text, until}
  let lastClick = 0;
  let lastNote = "";
  let scrolled = false; // 玩家自己捲過戰場

  const stripIds = (s) => (s || "").replace(/ \((\d+)\)/g, "");
  const cardName = (text) => (text || "").replace(/ \(\d+\)$/, "");

  // ---------------------------------------------------------------- 文字：Forge 的英文提示換成中文，沒列到的保留原文

  const NUM = { one: "1", two: "2", three: "3", a: "1", an: "1" };
  const BUTTONS = {
    OK: "確定", Cancel: "取消", "End Turn": "結束回合", Auto: "自動選", Undo: "復原", "Alpha Strike": "全部攻擊", "Call Back": "全部收回",
    Yes: "是", No: "否", Keep: "留下", Mulligan: "調度（重抽）", Play: "先手", Draw: "後手", Top: "牌庫頂", Bottom: "牌庫底",
    Library: "牌庫頂", Graveyard: "墳墓場", heads: "正面", tails: "反面", Done: "完成", Disabled: "",
  };
  const TARGETS = {
    "any target": "任意目標", "target creature": "目標生物", "target player": "目標玩家", "target opponent": "目標對手", "target spell": "目標咒語",
    "target permanent": "目標永久物", "target creature or planeswalker": "目標生物或鵬洛客", "target player or planeswalker": "目標玩家或鵬洛客",
    "target noncreature spell": "目標非生物咒語", "target land you control": "目標由你操控的地", "target creature you control": "目標由你操控的生物",
    "target permanent you control": "目標由你操控的永久物", "target nonland permanent": "目標非地永久物", "target artifact": "目標神器",
  };
  const LINES = [
    [/^Waiting for .*$/, () => "對手動作中…"],
    [/^Do you want to keep your hand\?$/, () => "要留下這副起手嗎？"],
    [/^(.+) is going first\.$/, (m) => `${m[1]}先手`],
    [/^(?:.+), you are going first!?$/, () => "你先手"],
    [/^(?:.+), you are going (?:2nd|second)\.?$/, () => ""],
    [/^(?:.+), you have won the coin toss\.$/, () => "你贏了擲硬幣"],
    [/^Would you like to play or draw\?$/, () => "要先手還是後手？"],
    [/^Select creatures to attack (.+?) or select player\/card you wish to attack\.$/, () => "點要攻擊的生物，選好按「確定」"],
    [/^Select creatures to block (.+?) or select another attacker to declare blockers for\.?$/, (m) => `點要阻擋「${m[1]}」的生物，或點另一個攻擊者`],
    [/^Select another attacker to declare blockers for\.?$/, () => "點攻擊者，再點要阻擋它的生物"],
    [/^Return 0 card\(s\) to the bottom of your library$/, () => "選好了，按「確定」"],
    [/^Return (\d+) card\(s\) to the bottom of your library$/, (m) => `點 ${m[1]} 張手牌放到牌庫底`],
    [/^Attack declaration invalid$/, () => "不能這樣攻擊：可能有生物這回合一定要攻擊，或有生物不能單獨攻擊"],
    [/^(.+) must block each combat but was not assigned to block any attacker now\.?$/, (m) => `「${m[1]}」這次一定要阻擋`],
    [/^(.+) must still block (.+?)\.?$/, (m) => `「${m[1]}」還必須阻擋「${m[2]}」`],
    [/^\[Explore\] Put (.+) in your graveyard\?$/, (m) => `探險：「${m[1]}」要放進墳墓場嗎？（不要的話留在牌庫頂）`],
    [/^Select (\d+) more (.+) card\(s\) to reveal\.$/, (m) => `再選 ${m[1]} 張 ${m[2]} 牌來展示`],
    [/^Put (\d+) (\S+) counters? on a creature you control$/, (m) => `選一個由你操控的生物，放 ${m[1]} 個 ${m[2]} 指示物`],
    [/^Parent Targeted:.*$/, () => ""],
    [/^Do you want to discard your hand\?$/, () => "要棄掉整副手牌嗎？"],
    [/^How many times do you want to pay (.+) for (.+)\?$/, (m) => `「${m[2]}」要付幾次 ${m[1]}？`],
    [/^Choose the one to stay on battlefield.*$/, () => "選要留在戰場的那一張（其他的進墳墓場）"],
    [/^Cleanup Phase$/, () => "清除步驟"],
    [/^Select 0 card\(s\) to discard to bring your hand down/, () => "選好了，按「確定」"],
    [/^Select (\d+) card\(s\) to discard to bring your hand down to the maximum of (\d+) cards\.$/, (m) => `手牌上限 ${m[2]} 張，點 ${m[1]} 張要棄掉的牌`],
    [/^Select cards? to untap$/, () => "點要重置的牌"],
    [/^Select (.+?)\.?$/, (m) => (TARGETS[m[1].toLowerCase()] ? `點選${TARGETS[m[1].toLowerCase()]}` : /\btarget\b/.test(m[1]) ? `點選目標：${m[1]}` : null)],
    [/^Do you want to pay (\d+) life\?$/, (m) => `要付 ${m[1]} 點生命嗎？`],
    [/^Sacrifice (.+)\?$/, (m) => `要犧牲「${m[1]}」嗎？`],
    [/^Put (.+) on the top of library or graveyard\?$/, (m) => `「${m[1]}」要放在牌庫頂還是墳墓場？`],
    [/^Put (.+) on the top or bottom of (?:your )?library\?$/, (m) => `「${m[1]}」要放在牌庫頂還是牌庫底？`],
    [/^(.+) - Call coin flip$/, (m) => `${m[1]}：猜擲硬幣的結果`],
    // 問題的標題
    [/^Choose X for (.+)$/, (m) => `「${m[1]}」的 X 要多少？`],
    [/^Choose optional costs$/, () => "要付額外費用嗎？"],
    [/^Choose card\(s\) to put into hand$/, () => "選要放進手牌的牌"],
    [/^Select a card from your library$/, () => "從牌庫選一張牌"],
    [/^Select a card from your hand$/, () => "從手牌選一張牌"],
    [/^Search your (hand|library|graveyard)\?$/, (m) => `要搜尋你的${{ hand: "手牌", library: "牌庫", graveyard: "墳墓場" }[m[1]]}嗎？`],
    [/^Cancel Search\? Up to (\d+) more card\(s\) can be selected\.$/, (m) => `還可以再選 ${m[1]} 張，要結束搜尋嗎？`],
    [/^Reveal(?:ing|ed) .*$|^Face-down card leaves .*$/, () => "展示的牌"],
    [/^Select up to (\w+) cards from your library$/, (m) => `從牌庫選最多 ${NUM[m[1]] || m[1]} 張牌`],
    [/^Choose a creature type$/, () => "選一種生物類別"],
    [/^Choose a basic land type$/, () => "選一種基本地類別"],
    [/^Select Mana to Produce$/, () => "選要產生的法術力"],
    [/^(?:.*? - )?Looking at cards in ?(.*)$/, (m) => (/hand$/.test(m[1]) ? "看對手的手牌" : "看這些牌")],
    [/^(?:Select order for|Reorder) simultaneous abilities：Resolve first$/, () => "同時觸發的異能，先點的先結算"],
    [/^Arrange cards to be put on top of your library：.*$/, () => "排牌庫頂的順序，先點的在最上面"],
    [/^Select cards to be put on the bottom of your library：.*$/, () => "選要放到牌庫底的牌（不選的留在牌庫頂）"],
    [/^Select cards to be put into the graveyard：.*$/, () => "選要放進墳墓場的牌（不選的留在牌庫頂）"],
    [/^(?:.+) - Choose a mode$/, () => "選一種模式"],
    [/^Enter a number greater than or equal to (\d+):$/, (m) => `輸入 ${m[1]} 以上的數字`],
  ];

  function plain(text) {
    let t = text || "";
    names.forEach((n, i) => (t = t.split(n).join(i ? "對手" : "你")));
    return stripIds(t).trim();
  }
  function zh(text) {
    return plain(text)
      .split("\n")
      .map((line) => {
        for (const [re, to] of LINES) {
          const m = line.trim().match(re);
          const out = m && to(m);
          if (out !== null && out !== undefined) return out;
        }
        return line.trim();
      })
      .filter(Boolean)
      .join("\n");
  }

  // 文字裡的 {1}{R}、{T} 畫成費用圖示
  function withMana(text) {
    const parts = [];
    let at = 0;
    for (const m of text.matchAll(/(?:\{[^}]+\})+/g)) {
      parts.push(text.slice(at, m.index), manaCost(m[0]));
      at = m.index + m[0].length;
    }
    parts.push(text.slice(at));
    return parts.filter((x) => x !== "");
  }

  // 下面那一條：在做什麼（about）、要你做什麼（say）、兩個按鈕的字
  function describe(i, st) {
    const text = i.prompt || "";
    const stack = st.stack?.length || 0;
    const mine = st.active === "you";
    const label = (s) => BUTTONS[s] ?? s ?? "";
    let about = "", say, ok = label(i.ok), cancel = label(i.cancel);
    if (/^Priority:/.test(text)) {
      const phase = LogText.PHASE_ZH[st.phase] || "";
      about = `第 ${st.turn} 回合・${mine ? "你" : "對手"}的${phase}`;
      if (stack) {
        const top = st.stack[0];
        say = `${top.controller === "you" ? "你" : "對手"}的「${top.name ? shownName(top.name) : stripIds(top.text)}」在堆疊上，要回應嗎？`;
        ok = top.controller === "you" ? "結算" : "不回應";
      } else {
        say = mine ? "輪到你：點牌使用，或繼續" : "要在對手的回合做什麼嗎？";
        ok = mine ? "下一步" : "讓過";
      }
      if (i.cancel === "End Turn" && !mine) cancel = "這回合都讓過";
      return { about, say, ok, cancel };
    }
    const pay = text.match(/Pay Mana Cost: (.*)$/m);
    if (pay) {
      about = plain(text.slice(0, pay.index)).split("\n")[0];
      return { about, say: ["支付 ", ...withMana(pay[1]), "：點地產生法術力，或按「自動付費」"], ok: i.ok === "Auto" ? "自動付費" : ok, cancel };
    }
    if (/^Select creatures to attack/.test(text)) ok = st.combat?.length ? "確定攻擊" : "不攻擊";
    if (/declare blockers for/.test(text)) ok = (st.combat || []).some((c) => c.blockers.length) ? "確定阻擋" : "不阻擋";
    const parts = text.split(/\n\s*\n/);
    if (parts.length > 1 && !/going first|going 2nd|coin toss/.test(text)) about = plain(parts.shift());
    return { about, say: zh(parts.join("\n")).replace(/\n/g, "　"), ok, cancel };
  }

  // ---------------------------------------------------------------- 盤面

  const seatOf = (who) => (who === "you" ? 0 : who === "opponent" ? 1 : null);

  function card(c) {
    const out = { ...c };
    if (c.attached_to !== undefined) out.attachedTo = c.attached_to;
    if (c.face_down) out.faceDown = true;
    if (!c.name) out.faceDown = true;
    return out;
  }

  const cardsIn = (st) =>
    [...st.battlefield.you, ...st.battlefield.opponent, ...st.you.hand, ...st.you.graveyard, ...(st.you.exile || []), ...st.opponent.graveyard,
      ...(st.opponent.exile || []), ...(st.opponent.revealed_hand || [])];

  const look = (st) => new Map([...st.battlefield.you, ...st.battlefield.opponent].map((c) => [c.id, cardKey(c)]));

  // 這一刻每張牌的標記：chosen 已經選的、target 可以選的、can 現在能用的
  function marksOf(i) {
    const marks = new Map();
    if (!i || v.ask || v.result) return marks;
    for (const [list, cls] of [[i.actionable, "can"], [i.targets, "target"], [i.cards, "target"], [i.chosen, "chosen"]])
      for (const x of list || []) if (x.card !== undefined) marks.set(x.card, cls);
    return marks;
  }
  const refMarked = (i, ref) => !v.ask && [...(i?.targets || []), ...(i?.cards || [])].some((x) => x.player === ref);

  function pick(c) {
    const i = v.input;
    if (!i || v.ask || v.result) return;
    send({ type: "card", id: c.id }, c.name ? `現在不能這樣用「${shownName(c.name)}」` : "現在不能選這張牌");
  }
  function hover(c, seat, zone) {
    showDetail({ card: c, seat, zone }, $("#play-detail"));
    const t = v?.texts[c.name];
    if (!cardInfo[c.name] && t) $("#play-detail").append(el("p", { class: "muted small", text: t.type }), el("p", { class: "oracle", text: t.text })); // 衍生物
  }

  function player(p, bf, seat, ctx) {
    const attached = new Map();
    for (const c of bf) if (c.attachedTo !== undefined) attached.set(c.attachedTo, [...(attached.get(c.attachedTo) || []), c]);
    const type = (c) => cardInfo[c.name]?.type_line || v.texts[c.name]?.type || "";
    const isLand = (c) => /\bLand\b/.test(type(c)) && c.power === undefined;
    const roots = bf.filter((c) => c.attachedTo === undefined || !bf.some((h) => h.id === c.attachedTo));
    const row = (cls, cards) =>
      el("div", { class: `zone ${cls}` }, groupCards(cards, (c) => battlefieldKey(c, attached, ctx)).map((g) => pile(g, seat, "battlefield", ctx, attached)));
    const pileOf = (zone, label) => {
      const cards = p[zone] || [];
      const hot = cards.map((c) => ctx.marks.get(c.id)).filter(Boolean);
      return el("button", {
        type: "button", class: `pile ${hot.includes("target") ? "target" : hot[0] || ""}`, "data-pile": `${seat}-${zone}`, text: `${label} ${cards.length}`,
        onclick: () => {
          openPile = openPile?.seat === seat && openPile.zone === zone ? null : { seat, zone, label };
          render();
        },
      });
    };
    const target = refMarked(v.input, p.ref);
    const bar = el("div", { class: `pbar ${v.state.active === (seat ? "opponent" : "you") ? "active" : ""}` },
      el("button", { type: "button", class: `who pname ${target ? "target" : ""}`, "data-player": p.ref, title: target ? "選這位玩家" : null, onclick: () => v.input && !v.ask && send({ type: "player", ref: p.ref }) },
        el("b", { text: LABELS[seat] }), " ", v.hello?.[seat ? "opponent" : "you"] || ""),
      el("span", { class: `life ${p.life <= 5 ? "low" : ""}`, title: "生命", text: `♥ ${p.life}` }),
      p.poison ? el("span", { class: "poison", text: `毒 ${p.poison}` }) : null,
      seat ? el("span", { class: "muted", text: `手牌 ${p.hand_count}` }) : null,
      el("span", { class: "muted", text: `牌庫 ${p.library}` }),
      pileOf("graveyard", "墳墓場"), pileOf("exile", "放逐"),
      p.mana_pool ? el("b", { class: "ok", text: `法術力 ${p.mana_pool}` }) : null);
    const others = row("row-perm", roots.filter((c) => !isLand(c)));
    const lands = row("row-lands", roots.filter(isLand));
    const hand = (cards, label) =>
      el("div", { class: "zone row-hand" }, el("span", { class: "zone-label", text: label }),
        groupCards(cards, (c) => `${c.name}|${ctx.marks.get(c.id) || ""}`).map((g) => pile(g, seat, "hand", ctx)));
    const shown = (p.revealed_hand || []).map(card);
    const rows = seat
      ? [bar, shown.length ? hand(shown, "已知手牌") : null, lands, others]
      : [others, lands];
    // 自己的手牌和狀態列固定在牌桌下面，視窗再小也看得到，只有戰場會捲
    if (!seat) $("#play-mine").replaceChildren(hand(p.hand.map(card), `手牌 ${p.hand.length}`), bar);
    return el("section", { class: `player ${seat ? "side-opp" : "side-me"}` }, rows);
  }

  function middle(st) {
    const targets = new Map((v.ask ? [] : [...(v.input?.targets || []), ...(v.input?.cards || [])]).filter((x) => x.stack !== undefined).map((x) => [x.stack, x]));
    return el("div", { class: "middle" },
      el("div", { class: "turn" }, el("b", { text: st.turn ? `第 ${st.turn} 回合` : "開局" }),
        st.turn ? ` ${LABELS[seatOf(st.active)] || ""}・${LogText.PHASE_ZH[st.phase] || ""}` : "", st.turn ? phaseTrack({ ...st, active: seatOf(st.active) }) : null),
      el("div", { class: "stack" }, el("span", { class: "zone-label", text: `堆疊 ${st.stack.length}` }),
        st.stack.map((s) =>
          el("div", { class: `stack-item ${targets.has(s.id) ? "target" : ""}`, title: stripIds(s.text), "data-stack": s.id,
            onclick: () => targets.has(s.id) && send({ type: "stack", id: s.id }), onmouseenter: () => s.name && hover({ id: s.source, name: s.name }, seatOf(s.controller), "stack") },
          el("b", { text: s.name ? shownName(s.name) : "?" }), el("span", { class: "muted", text: ` ${LABELS[seatOf(s.controller)] || ""}` })))),
      el("div"));
  }

  function renderTable() {
    const board = $("#play-board");
    for (const x of [board, $("#play-mine")]) x.classList.toggle("art-mode", opts.images.checked && opts.tableArt.checked);
    const st = v?.state;
    if (!st) return $("#play-mine").replaceChildren(), board.replaceChildren(el("p", { class: "empty", text: "Forge 啟動中…" }));
    const combat = st.combat || [];
    const bf = { you: st.battlefield.you.map(card), opponent: st.battlefield.opponent.map(card) };
    const now = look(st);
    const ctx = {
      marks: marksOf(v.input), onpick: pick, onhover: hover,
      changed: new Set(base.size ? [...now].filter(([id, k]) => base.get(id) !== k).map(([id]) => id) : []),
      attackers: new Set(combat.map((a) => a.attacker)), blockers: new Set(combat.flatMap((a) => a.blockers)),
    };
    board.replaceChildren(player(st.opponent, bf.opponent, 1, ctx), middle(st), player(st.you, bf.you, 0, ctx));
    if (!scrolled) { // 戰場放不下時對準中線，雙方靠近中線的生物都看得到；自己捲過就不再動它
      const mid = board.querySelector(".middle");
      board.scrollTop = mid.offsetTop + mid.offsetHeight / 2 - board.offsetTop - board.clientHeight / 2;
    }
    const box = $("#play-pile");
    box.hidden = !openPile || !!v.ask;
    if (!box.hidden) {
      const cards = (st[openPile.seat ? "opponent" : "you"][openPile.zone] || []).map(card);
      box.replaceChildren(
        el("h3", {}, `${LABELS[openPile.seat]}${openPile.label}（${cards.length}） `,
          el("button", { type: "button", class: "small-btn", text: "關閉", onclick: () => { openPile = null; render(); } })),
        el("div", { class: "play-opts" }, cards.map((c) => cardEl(c, openPile.seat, openPile.zone, ctx))));
    }
  }

  // ---------------------------------------------------------------- 下面那一條、問題、log

  function renderBar() {
    const i = v?.input, st = v?.state;
    const [ok, cancel, undo, say] = ["#play-ok", "#play-cancel", "#play-undo", "#play-prompt"].map($);
    const idle = !i || !st || v.ask || v.result || v.closed;
    ok.hidden = cancel.hidden = undo.hidden = !!idle;
    const flashing = flash && Date.now() < flash.until;
    say.classList.toggle("flash", !!flashing);
    if (v?.result || v?.closed) return; // 結束的訊息由 finish() 寫
    if (idle) {
      $("#play-about").textContent = "";
      say.textContent = v?.ask ? "請在上面選擇" : "Forge 啟動中…";
      return;
    }
    const d = describe(i, st);
    $("#play-about").textContent = d.about;
    if (flashing) say.textContent = flash.text;
    else say.replaceChildren(...[d.say].flat());
    for (const [b, label, on] of [[ok, d.ok, i.ok_on], [cancel, d.cancel, i.cancel_on]]) {
      b.textContent = label;
      b.disabled = !on;
      b.hidden = !label;
    }
    undo.hidden = !i.undo || !/^Priority:/.test(i.prompt || "");
  }

  function renderAsk() {
    const a = v?.ask;
    const box = $("#play-ask");
    if ((a?.id ?? null) === shownAsk) return;
    shownAsk = a?.id ?? null;
    box.hidden = !a;
    if (!a) return box.replaceChildren();
    const answer = (m) => send({ type: "answer", id: a.id, ...m });
    const head = [el("h3", { text: zh(a.title) || "請選擇" }), a.message ? el("p", { text: zh(a.message), style: "white-space: pre-line" }) : null];
    const done = el("button", { type: "button", class: "primary", text: "確定" });
    if (a.kind === "choose") chooseBody(a, box, head, done, answer);
    else if (a.kind === "amounts") amountsBody(a, box, head, done, answer);
    else {
      const input = el("input", { type: a.numeric ? "number" : "text", value: a.initial || "", "aria-label": zh(a.title) });
      const go = () => input.value.trim() && answer({ text: input.value.trim() });
      done.onclick = go;
      input.onkeydown = (e) => e.key === "Enter" && go();
      box.replaceChildren(...head.filter(Boolean), el("div", { class: "row-buttons" }, input, done));
      input.focus();
    }
  }

  function chooseBody(a, box, head, done, answer) {
    const single = a.max === 1 && !a.ordered;
    const picks = single ? [] : [...a.selected];
    const asCards = a.options.length > 0 && a.options.every((o) => o.card !== undefined);
    const toggle = (n) => {
      if (a.max === 0) return;
      if (single) return answer({ picks: [n] });
      const at = picks.indexOf(n);
      if (at >= 0) picks.splice(at, 1);
      else if (picks.length < a.max) picks.push(n);
      draw();
    };
    const opts_ = el("div", { class: `play-opts ${asCards || a.options.every((o) => o.text.length < 14) ? "" : "lines"}` });
    const all = a.ordered && a.min === a.options.length && a.min > 1;
    function draw() {
      opts_.replaceChildren(...a.options.map((o, n) => {
        const at = picks.indexOf(n);
        if (asCards) {
          const name = cardName(o.text);
          const c = { id: o.card, name, faceDown: /^\(?face.?down/i.test(name) };
          const ctx = { onpick: () => toggle(n), onhover: hover, marks: new Map(at >= 0 ? [[o.card, "chosen"]] : []) };
          return el("div", { class: "opt-card", "data-opt": n }, cardEl(c, 0, (o.zone || "").toLowerCase(), ctx), a.ordered && at >= 0 ? el("span", { class: "opt-n", text: at + 1 }) : null);
        }
        return el("button", { type: "button", "data-opt": n, "aria-pressed": String(at >= 0), onclick: () => toggle(n) },
          a.ordered && at >= 0 ? `${at + 1}. ` : "", withMana(BUTTONS[o.text] || plain(o.text)));
      }));
      done.disabled = picks.length < a.min || picks.length > a.max;
      done.textContent = a.max === 0 ? "看過了" : picks.length || a.min ? "確定" : "都不選";
    }
    done.onclick = () => answer({ picks });
    const hint = single || !a.max ? "" : (a.min === a.max ? `選 ${a.min} 個` : `選 ${a.min}～${a.max} 個`) + (a.ordered ? "，照順序點" : "") ;
    draw();
    box.replaceChildren(...head.filter(Boolean), hint ? el("p", { class: "muted small", text: hint }) : "", opts_,
      el("div", { class: "row-buttons" },
        all ? el("button", { type: "button", text: "照列出的順序", onclick: () => answer({ picks: a.options.map((_, n) => n) }) }) : "",
        single ? (a.min === 0 ? el("button", { type: "button", "data-skip": "1", text: "不選", onclick: () => answer({ picks: [] }) }) : "") : done));
  }

  function amountsBody(a, box, head, done, answer) {
    const inputs = a.options.map((o, n) =>
      el("input", { type: "number", min: a.least, max: a.total, value: n ? a.least : a.total - a.least * (a.options.length - 1), "aria-label": plain(o.text) }));
    const left = el("p", { class: "small", role: "status" });
    const check = () => {
      const rest = a.total - inputs.reduce((t, x) => t + (Number(x.value) || 0), 0);
      left.textContent = `總共 ${a.total} 點` + (rest > 0 ? `，還有 ${rest} 點沒分` : rest < 0 ? `，多分了 ${-rest} 點` : "");
      done.disabled = rest !== 0 || inputs.some((x) => x.value === "" || Number(x.value) < a.least || !Number.isInteger(Number(x.value)));
    };
    inputs.forEach((x) => (x.oninput = check));
    check();
    done.onclick = () => answer({ amounts: inputs.map((x) => Number(x.value)) });
    box.replaceChildren(...head.filter(Boolean), left,
      el("div", { class: "play-opts lines" }, a.options.map((o, n) => el("label", {}, inputs[n], plain(o.text), o.lethal !== undefined ? el("span", { class: "muted small", text: `致命傷害 ${o.lethal}` }) : null))), done);
  }

  function addLog(lines) {
    const ol = $("#play-log");
    const stick = ol.scrollTop + ol.clientHeight >= ol.scrollHeight - 8; // 往上捲在看舊的時候不要拉回來
    const players = names.map((name, seat) => ({ name, seat }));
    for (const s of lines) {
      ol.append(el("li", { class: `log-${s.kind.toLowerCase()} ${seatClass(LogText.stepActor({ ...s, state: null }, null, players))}`, title: s.text },
        el("span", { class: "kind", text: LogText.KIND_ZH[s.kind] || s.kind }), el("span", { text: LogText.translateLog(s.kind, s.text, players) })));
    }
    if (stick) ol.scrollTop = ol.scrollHeight;
  }

  function render() {
    if (!job) return;
    hidePreview();
    renderTable();
    renderBar();
    renderAsk();
  }

  // ---------------------------------------------------------------- 收送

  function say(text, ms = 2500) {
    flash = { text, until: Date.now() + ms };
    renderBar();
    setTimeout(renderBar, ms + 20);
  }

  let badText = "現在不能這樣做";
  async function send(m, ifBad = "現在不能這樣做") {
    badText = ifBad;
    if (v?.state && m.type !== "answer") base = look(v.state);
    try {
      await api(`/api/jobs/${job}/play`, { method: "POST", body: m });
    } catch (e) {
      say("送不出去：" + e.message);
    }
  }

  function button(type) {
    const now = Date.now();
    if (now - lastClick < 350) return; // 連點兩下只算一次，不然會多跳過一個階段
    lastClick = now;
    send({ type });
  }

  async function start(j) {
    if (job) return;
    job = j.id;
    v = null;
    names = [];
    base = new Map();
    openPile = shownAsk = flash = null;
    seenNote = 0;
    scrolled = false;
    lastNote = "";
    tab.classList.add("playing");
    $("#play-log").replaceChildren();
    $("#play-ask").hidden = true;
    $("#play-detail").replaceChildren(el("p", { class: "muted small", text: "滑鼠移到牌上看詳細資料。" }));
    $("#play-concede").disabled = $("#play-quit").disabled = false;
    render();
    const id = job;
    let since = -1, logFrom = 0, tries = 0;
    while (job === id) {
      let next;
      try {
        next = await api(`/api/jobs/${id}/play?since=${since}&log_from=${logFrom}`);
        tries = 0;
      } catch (e) {
        if (++tries > 5) return fail("跟伺服器斷線了：" + e.message);
        say("連不上伺服器，重試中…");
        await new Promise((r) => setTimeout(r, 1000));
        continue;
      }
      if (job !== id) return;
      v = next;
      since = v.version;
      if (v.hello) names = v.hello.players;
      addLog(v.log);
      logFrom = v.log_from + v.log.length;
      for (const n of v.notes.filter((x) => x.seq > seenNote)) {
        seenNote = n.seq;
        if (n.kind === "bad") say(badText);
        else if (n.kind !== "unsupported") {
          const text = [n.title, n.text].map(zh).filter(Boolean).join("：");
          if (text !== lastNote) addLog([{ kind: "INFORMATION", text }]); // 同一句連著來（例如重按不合規則的攻擊）只記一次
          lastNote = text;
          say(text, 4000);
        }
      }
      try {
        render();
      } catch (e) {
        reportError(e); // 畫面出錯也要繼續收，不然這一局就卡死了
      }
      if (v.state) {
        const wanted = [...cardsIn(v.state).map((c) => c.name), ...v.state.stack.map((s) => s.name), ...(v.ask?.options || []).filter((o) => o.card !== undefined).map((o) => cardName(o.text))];
        if (wanted.some((n) => n && !(n in cardInfo)))
          loadCardInfo(wanted).then(() => { shownAsk = null; render(); }).catch(() => {});
      }
      if (v.result || v.closed) break;
    }
    if (job === id) await finish(id);
  }

  function ending(text, about, ...buttons) {
    v = { ...(v || { state: null, texts: {} }), ask: null, closed: true };
    render();
    $("#play-about").textContent = about;
    $("#play-prompt").textContent = text;
    $("#play-concede").disabled = $("#play-quit").disabled = true;
    const box = $("#play-ask");
    box.hidden = false;
    box.replaceChildren(el("h3", { text }), el("p", { class: "muted small", text: about }), el("div", { class: "row-buttons" }, buttons,
      el("button", { type: "button", id: "play-back", text: "回到對打設定", onclick: leave })));
  }
  const fail = (text) => ending("這一局中斷了", text);

  // 打完了：等伺服器把回放和分析存好
  async function finish(id) {
    const r = v.result;
    const text = r ? (r.winner === 0 ? "你贏了！" : r.winner === 1 ? "你輸了" : "平手") : "這一局結束了";
    ending(text, "儲存回放中…");
    let done;
    try {
      do {
        done = await api(`/api/jobs/${id}`);
        if (done.status === "running") await new Promise((ok) => setTimeout(ok, 300));
      } while (done.status === "running" && job === id);
    } catch (e) {
      return fail("讀不到結果：" + e.message);
    }
    if (job !== id) return;
    if (done.status !== "done") return fail(done.message);
    if (!done.run_id) return leave();
    lastRun = done.run_id;
    const go = (view) => async () => {
      leave();
      await showBattleRun(view);
      const run = runs.find((x) => x.id === lastRun);
      if (view === "replay" && run?.games?.length) openGame(run.id, run.games[0].id);
    };
    ending(text, [r ? `共 ${r.turns} 回合` : "", done.warning ? `⚠ ${done.warning}` : ""].filter(Boolean).join("　"),
      el("button", { type: "button", id: "play-again", class: "primary", text: "再打一局", onclick: () => { leave(); $("#battle-start").click(); } }),
      el("button", { type: "button", id: "play-replay", text: "觀看回放", onclick: go("replay") }),
      done.analysis === "ready" ? el("button", { type: "button", id: "play-analysis", text: "看分析", onclick: go("analysis") }) : "");
  }

  function leave() {
    job = null;
    v = null;
    hidePreview();
    tab.classList.remove("playing");
    if (shownDetail?.box === $("#play-detail")) shownDetail = null;
    $("#battle-status").classList.add("idle");
    $("#battle-msg").textContent = "";
    $("#battle-start").disabled = false;
  }

  for (const ev of ["wheel", "touchmove", "pointerdown"]) $("#play-board").addEventListener(ev, (e) => (scrolled ||= ev !== "pointerdown" || e.target === e.currentTarget), { passive: true });
  $("#play-ok").addEventListener("click", () => button("ok"));
  $("#play-cancel").addEventListener("click", () => button("cancel"));
  $("#play-undo").addEventListener("click", () => button("undo"));
  $("#play-concede").addEventListener("click", () => confirm("要投降嗎？這一局算你輸，會存成回放。") && send({ type: "concede" }));
  $("#play-quit").addEventListener("click", async () => {
    if (!job || !confirm("要中止這一局嗎？不會留下紀錄。")) return;
    const id = job;
    try {
      await api(`/api/jobs/${id}/cancel`, { method: "POST" });
    } catch (e) {
      say("中止失敗：" + e.message);
    }
  });

  return { start, refresh: () => { if (job && v?.state && !v.closed) { shownAsk = null; render(); } }, active: () => job !== null };
})();
