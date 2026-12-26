// 對打頁「我自己」：在網頁上打一局。盤面、提示、問題都由 Forge 決定（Java 的 WebGui），這裡只負責畫和把點擊送回去。
// 牌的樣子、詳細資料、log 的翻譯跟回放共用 app.js／logtext.js；移動、衝撞、連線在 playfx.js。
// 盤面一格一格來（frames），排隊播完才輪到玩家動作。呈現的規則見 docs/play-feel.md。
"use strict";

const Play = (() => {
  let tab = $("#tab-battle"); // 牌桌在哪一頁：自己打在「對打」，跟朋友打在「跟朋友打」
  let job = null; // 正在打的工作 id；在朋友的房間裡打時是 "room"
  let io = null; // 畫面從哪裡拿、動作送去哪裡：{view, act}；朋友的房間是 room.js 給的，另外有 guest、leave
  let v = null; // 畫面上的樣子：play.PlaySession.view，加上現在播到的盤面 state；busy＝還在播
  let net = null; // 伺服器給的最新一份
  let queue = []; // 還沒播的盤面
  let drawn = null; // 上一次畫出來的盤面：比對牌從哪裡來、去了哪裡
  let held = null; // 宣告阻擋時拿起來、還沒決定要擋誰的生物
  let declared = null, declaredAt = 0; // 現在在宣告攻擊還是阻擋、什麼時候開始的
  let caption = ""; // 播放中下面那一條寫的字
  let recent = []; // 最近用過的牌 [{seat, verb, name}]
  const known = new Map(); // 牌的 id → 最後看到的樣子（正在付費、選目標的牌暫時不在任何一區）
  let names = []; // 雙方在 Forge 裡的名稱，顯示時換成「你／對手」
  let base = new Map(); // 上次輪到你動作時每張牌的樣子：標出對手動作之後變了什麼
  let openPile = null; // {seat, zone, label}
  let shownAsk = null;
  let seenNote = 0;
  let flash = null; // {text, until}
  let hovered = null; // 詳細資料裡是哪張牌的 id：原因跟著盤面更新
  let clicked = ""; // 剛點的牌名：Forge 說不行時用
  let lastClick = 0;
  let lastNote = "";
  let scrolled = false; // 玩家自己捲過戰場
  let reading = false; // 對手用了沒看過的牌，停著等玩家看完
  const met = new Set(); // 這一局在堆疊上看過的咒語
  let told = { turn: null, keys: new Set() }; // 這回合演過的觸發：一樣的再來就快快帶過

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

  // 拿掉 Forge 附在說明後面的內部資訊：[Zone Changer: …]、(Targeting: …)
  const tidy = (t) => t.replace(/ ?\[[A-Z][\w ]+: .*\]$/, "").replace(/ ?\(Targeting: .*\)/, "");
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
    if (declaring() === "block") {
      const n = new Set((st.combat || []).flatMap((c) => c.blockers)).size;
      const say = held !== null
        ? blocksOf(held).length ? `點攻擊者，讓${nameOf(held)}改擋它；再點一次${nameOf(held)}就收回` : `點${nameOf(held)}要擋的攻擊者`
        : (st.combat || []).length === 1 ? "點要用來阻擋的生物，再點一次收回；按確定前都能改" : "點你的生物，再點它要擋的攻擊者；按確定前都能改";
      return { about: `第 ${st.turn} 回合・宣告阻擋`, say, ok: n ? `確定阻擋（${n} 隻）` : "不阻擋", cancel: n ? "全部收回" : "", cancelOn: true };
    }
    const parts = text.split(/\n\s*\n/);
    if (parts.length > 1 && !/going first|going 2nd|coin toss/.test(text)) about = tidy(plain(parts.shift()));
    return { about, say: zh(parts.join("\n")).replace(/\n/g, "　"), ok, cancel };
  }

  // ---------------------------------------------------------------- 為什麼不能用、不能選：Java 的 WhyNot 送代碼，這裡組成句子

  const COLOR_ZH = { W: "白色", U: "藍色", B: "黑色", R: "紅色", G: "綠色", C: "無色" };
  const KINDS = {
    Creature: "生物", Artifact: "神器", Enchantment: "結界", Land: "地", Planeswalker: "鵬洛客", Battle: "戰役", Permanent: "永久物", Instant: "瞬間",
    Sorcery: "巫術", Equipment: "武具", Vehicle: "載具", Aura: "靈氣", Player: "玩家", Opponent: "對手", Any: "生物、鵬洛客、戰役或玩家",
  };
  const PLACES = { Battlefield: "戰場上", Graveyard: "墳墓場裡", Stack: "堆疊上", Hand: "手牌裡", Exile: "放逐區裡" };
  const TRAITS = {
    YouCtrl: "由你操控的", OppCtrl: "由對手操控的", YouDontCtrl: "不是由你操控的", YouOwn: "你擁有的", OppOwn: "對手擁有的", Other: "這張以外的",
    attacking: "正在攻擊的", blocking: "正在阻擋的", tapped: "已經橫置的", untapped: "沒有橫置的", withFlying: "有飛行的", withoutFlying: "沒有飛行的",
    token: "衍生物", "!token": "不是衍生物的", Legendary: "傳奇的", nonLegendary: "不是傳奇的", Basic: "基本地", nonBasic: "不是基本地的",
  };
  const HUES = { White: "白色", Blue: "藍色", Black: "黑色", Red: "紅色", Green: "綠色" };
  function trait(p) { // Forge 的條件：nonBlack、powerLE2…；沒列到的是 undefined
    if (TRAITS[p]) return TRAITS[p];
    const n = p.match(/^(power|toughness|cmc)(LE|GE|EQ)(\d+)$/);
    if (n) return `${{ power: "力量", toughness: "防禦力", cmc: "法術力值" }[n[1]]} ${n[3]} ${{ LE: "以下", GE: "以上", EQ: "" }[n[2]]}的`;
    const [, not, word] = p.match(/^(non)?(.*)$/);
    if (HUES[word]) return `${not ? "不是" : ""}${HUES[word]}的`;
    return KINDS[word] && (not ? `不是${KINDS[word]}的` : KINDS[word]);
  }

  function lacking(r) {
    const colors = Object.entries(r.colors || {}).map(([c, n]) => `${n} 點${COLOR_ZH[c]}`).join("、");
    if (r.enough) return r.mixed ? "法術力夠多，但顏色湊不齊" : `法術力的顏色不對，還缺 ${colors}`;
    if (!r.need) return "法術力不夠";
    if (r.mixed) return `法術力不夠，還差 ${r.need} 點，顏色也湊不齊`;
    const sum = Object.values(r.colors || {}).reduce((a, b) => a + b, 0);
    return `法術力不夠，還差 ${sum === r.need ? colors : `${r.need} 點`}${sum && sum < r.need ? `，其中要有 ${colors}` : ""}`;
  }
  const WHY = {
    turn: (r) => `現在不是你的回合，只能在自己的主階段${r.land ? "使用地" : "施放"}`,
    phase: (r) => `現在不是主階段，只能在自己的主階段${r.land ? "使用地" : "施放"}`,
    stack: (r) => `堆疊上還有東西，結算完才能${r.land ? "使用地" : "施放"}`,
    land_used: (r) => `這回合已經使用過${r.n > 1 ? ` ${r.n} 張` : ""}地`,
    mana: lacking,
    target: () => "沒有可以選的目標",
    forbidden: (r) => (r.by ? `「${shownName(r.by)}」的效果` : "有效果") + (r.land ? "不讓你使用地" : "不讓你施放"),
    condition: () => "還沒達到牌上寫的施放條件",
    cost: (r) => ({ sacrifice: "沒有東西可以犧牲來付額外費用", discard: "手牌不夠棄來付額外費用", life: "生命不夠付額外費用" })[r.part] || "付不起額外費用",
    legendary: () => "要操控傳奇生物或傳奇鵬洛客才能施放",
    split_second: () => "堆疊上有轉瞬的咒語，結算完才能施放",
    no_cost: () => "沒有法術力費用，不能直接施放",
  };
  // 手牌裡這張為什麼不能用；不知道就是空字串
  function whyText(id) {
    const list = !v?.ask && !v?.result && v?.input?.why?.[id];
    const known = (list || []).filter((r) => WHY[r.code]);
    return known.length ? "現在不能用：" + known.map((r) => (r.face ? `「${shownName(r.face)}」` : "") + WHY[r.code](r)).join("；") : "";
  }

  const either = (words) => (words.length && words.every(Boolean) ? `只能選${[...new Set(words)].join("或")}` : "");
  const WHY_TARGET = {
    type: (r) => either(r.types.map((t) => KINDS[t])),
    prop: (r) => either(r.props.map(trait)),
    zone: (r) => either(r.zones.map((z) => PLACES[z] && `${PLACES[z]}的`)),
    hexproof: () => "它有辟邪",
    shroud: () => "它有帷幕",
    protection: () => "它有保護",
    cant_target: (r) => (r.by ? `「${shownName(r.by)}」的效果讓它不能當目標` : ""),
    not_together: () => "不能跟已經選的目標一起選",
  };
  function whyTarget(r) {
    const name = clicked ? `「${shownName(clicked)}」` : "這張牌";
    const text = WHY_TARGET[r.code]?.(r);
    return text ? `不能選${name}：${text}` : `${name}不能當這個的目標`;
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
    if (declaring() === "block") {
      for (const a of v.state.combat || []) {
        marks.delete(a.attacker);
        if (held !== null) marks.set(a.attacker, "target");
        for (const b of a.blockers) if (known.get(b)) marks.set(b, "can"); // 已經在擋的也還能點
      }
      if (held !== null) marks.set(held, "chosen");
    }
    return marks;
  }
  const refMarked = (i, ref) => !v.ask && [...(i?.targets || []), ...(i?.cards || [])].some((x) => x.player === ref);

  // 宣告攻擊、阻擋：attack／block／null
  const declaring = () => {
    const text = (!v?.ask && !v?.result && v?.input?.prompt) || "";
    return /^Select creatures to attack/.test(text) ? "attack" : /declare blockers for/.test(text) ? "block" : null;
  };
  const blocksOf = (id) => (v.state.combat || []).filter((a) => a.blockers.includes(id)); // 這隻現在擋著誰
  const nameOf = (id) => `「${shownName(known.get(id)?.name || "")}」`;

  // 阻擋：點自己的生物，再點要擋的攻擊者（只有一個攻擊者時點一下就擋）。按確定前都能改擋、收回
  function pickBlock(c) {
    const attackers = (v.state.combat || []).map((a) => a.attacker);
    const no = (id) => `「${shownName(c.name)}」不能擋${nameOf(id)}`;
    if (attackers.includes(c.id)) {
      if (held === null) return say("先點你要用來阻擋的生物，再點攻擊者");
      send({ type: "block", id: held, attacker: c.id }, `${nameOf(held)}不能擋「${shownName(c.name)}」`);
      held = null;
      return render();
    }
    const now = blocksOf(c.id).length;
    if (!now && !(v.input.actionable || []).some((x) => x.card === c.id)) return say(`「${shownName(c.name)}」現在不能阻擋`);
    if (attackers.length === 1) return send(now ? { type: "unblock", id: c.id } : { type: "block", id: c.id, attacker: attackers[0] }, no(attackers[0]));
    if (held === c.id) { // 再點一次：已經在擋的收回，還沒擋的放下
      held = null;
      if (now) send({ type: "unblock", id: c.id });
    } else held = c.id;
    render();
  }

  function pick(c) {
    const i = v.input;
    if (!i || v.ask || v.result) return;
    if (declaring() === "block") return pickBlock(c);
    clicked = c.name || "";
    const why = whyText(c.id), name = c.name ? `「${shownName(c.name)}」` : "";
    if (why) say(name + why, 4000); // 先說原因，照樣送出去：法術力不夠、沒有目標時 Forge 自己不會說
    send({ type: "card", id: c.id }, why ? "" : name ? `現在不能這樣用${name}` : "現在不能選這張牌");
  }
  function hover(c, seat, zone) {
    hovered = c.id;
    showDetail({ card: c, seat, zone, why: () => whyText(c.id) }, $("#play-detail"));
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
    const due = incoming(p.ref);
    const bar = el("div", { class: `pbar ${v.state.active === (seat ? "opponent" : "you") ? "active" : ""}` },
      el("div", { class: "p-side" },
        el("span", { class: "pname" }, el("b", { text: LABELS[seat] }), " ", v.hello?.[seat ? "opponent" : "you"] || ""),
        seat ? el("span", { class: "backs muted", "data-hand": 1 }, `手牌 ${p.hand_count}`, el("span", { class: "fan" }, Array.from({ length: Math.min(10, p.hand_count) }, () => el("i")))) : null,
        el("span", { class: "muted", "data-lib": seat, text: `牌庫 ${p.library}` })),
      el("button", { type: "button", class: `who avatar ${target ? "target" : ""} ${p.life <= 5 ? "low" : ""}`, "data-player": p.ref, title: target ? `選${LABELS[seat]}當目標` : "生命",
        onclick: () => target && send({ type: "player", ref: p.ref }) },
        el("span", { class: "life" }, "♥ ", el("span", { class: "life-n", text: p.life })),
        target ? el("span", { class: "tag", text: "點這裡" }) : null,
        due ? el("span", { class: "due", title: "沒被擋住的攻擊力合計（沒算踐踏、連擊和之後的變化）", text: `預計 −${due}` }) : null),
      el("div", { class: "p-side end" },
        p.mana_pool ? el("b", { class: "ok", text: `法術力 ${p.mana_pool}` }) : null,
        p.poison ? el("span", { class: "poison", text: `毒 ${p.poison}` }) : null,
        pileOf("graveyard", "墳墓場"), pileOf("exile", "放逐")));
    const home = roots.filter((c) => !ctx.fighting.has(c.id)); // 在戰鬥的牌站到中間去了
    const others = row("row-perm", home.filter((c) => !isLand(c)));
    const lands = row("row-lands", home.filter(isLand));
    const hand = (cards, label) =>
      el("div", { class: "zone row-hand" }, el("span", { class: "zone-label", text: label }),
        groupCards(cards, (c) => `${c.name}|${ctx.marks.get(c.id) || ""}`).map((g) => pile(g, seat, "hand", ctx)));
    const shown = (p.revealed_hand || []).map(card);
    const rows = seat
      ? [shown.length ? hand(shown, "已知手牌") : null, lands, others]
      : [others, lands];
    // 雙方的狀態列（頭像）和自己的手牌固定在戰場上下，視窗再小也看得到、點得到，只有戰場會捲
    if (seat) $("#play-opp").replaceChildren(bar);
    else $("#play-mine").replaceChildren(hand(p.hand.map(card), `手牌 ${p.hand.length}`), bar);
    return el("section", { class: `player ${seat ? "side-opp" : "side-me"}` }, rows);
  }

  // 打到這位玩家的攻擊力合計；傷害開始結算之後就不用預告了
  function incoming(ref) {
    if (!/^COMBAT_(BEGIN|DECLARE)/.test(v.state.phase || "")) return 0;
    const power = new Map([...v.state.battlefield.you, ...v.state.battlefield.opponent].map((c) => [c.id, Number(c.power) || 0]));
    return (v.state.combat || []).filter((a) => a.defender === ref && open(a)).reduce((t, a) => t + Math.max(0, power.get(a.attacker) || 0), 0);
  }
  const open = (a) => !a.blocked && !a.blockers.length; // 沒被擋住

  function middle(st) {
    return el("div", { class: "middle" },
      el("div", { class: "turn" }, el("b", { text: st.turn ? `第 ${st.turn} 回合` : "開局" }),
        st.turn ? ` ${LABELS[seatOf(st.active)] || ""}・${LogText.PHASE_ZH[st.phase] || ""}` : "", st.turn ? phaseTrack({ ...st, active: seatOf(st.active) }) : null),
      el("div", { class: "recent" }, recent.length ? el("span", { class: "zone-label", text: "最近" }) : null,
        recent.map((x) => el("span", { class: `used ${x.seat ? "seat-opp" : "seat-me"}`, title: `${LABELS[x.seat]}${x.verb} ${x.name}`, text: shownName(x.name), onmouseenter: () => hover({ name: x.name }, x.seat, "stack") }))));
  }

  // 戰鬥：一個攻擊者一路，對手那一側在上面，阻擋者站在攻擊者對面。橫置的牌在這裡擺正，數字才看得清楚
  function arena(st, bf, ctx) {
    if (!ctx.fighting.size) return null;
    const all = new Map([...bf.you.map((c) => [c.id, [c, 0]]), ...bf.opponent.map((c) => [c.id, [c, 1]])]);
    const attached = new Map();
    for (const [c] of all.values()) if (c.attachedTo !== undefined) attached.set(c.attachedTo, [...(attached.get(c.attachedTo) || []), c]);
    const placed = new Set();
    const stand = (id) => {
      if (placed.has(id) || !all.has(id)) return null; // 一隻擋好幾個攻擊者時只站第一路
      placed.add(id);
      const [c, seat] = all.get(id);
      return cardStack({ ...c, tapped: false }, attached, seat, ctx);
    };
    return el("div", { class: "arena" }, (st.combat || []).map((a) => {
      const mine = all.get(a.attacker)?.[1] === 0;
      const atk = el("div", { class: "cell" }, stand(a.attacker));
      const def = el("div", { class: "cell" }, a.blockers.map(stand));
      const mark = el("div", { class: `clash ${open(a) ? "open" : ""}`, text: a.blockers.length ? "⚔" : a.blocked ? "已被擋住" : mine ? "▲" : "▼" });
      return el("div", { class: `lane ${mine ? "mine" : "theirs"}` }, mine ? [def, mark, atk] : [atk, mark, def]);
    }));
  }

  // 堆疊：最上面那個（下一個結算的）放大顯示內文，其他只留標題。要在牌桌上選目標時全部縮小，不擋住牌
  const VERB = { spell: "施放", trigger: "觸發", ability: "啟動" };
  function stage(st, picking) {
    const targets = new Set((v.ask ? [] : [...(v.input?.targets || []), ...(v.input?.cards || [])]).map((x) => x.stack).filter((x) => x !== undefined));
    const items = [...st.stack];
    const held = pending(st);
    if (held) items.unshift({ ...held, source: held.id, controller: "you", kind: "spell", pending: true });
    const box = $("#play-stage");
    box.classList.toggle("slim", picking || !$("#play-ask").hidden);
    box.replaceChildren(...bundle(items, targets).map((same, n) => {
      const s = same[0];
      const seat = seatOf(s.controller);
      const info = cardInfo[s.name];
      const face = info?.faces?.find((f) => f.name === s.name) || info?.faces?.[0] || info;
      const zhText = info && Translate.detail(info)?.faces?.[Math.max(0, info.faces?.indexOf(face) ?? 0)]?.text;
      const text = s.kind === "spell" || !s.kind ? zhText || face?.oracle_text || v.texts[s.name]?.text || "" : tidy(plain(s.text));
      const hot = targets.has(s.id);
      const art = opts.images.checked && info && s.name;
      return el("div", {
        class: `stack-item ${n ? "" : "lead"} ${seat ? "seat-opp" : "seat-me"} ${hot ? "target" : ""} ${info ? colorClass(info, s) : ""}`,
        "data-stack": s.id ?? null, "data-stack-more": same.length > 1 ? same.slice(1).map((x) => x.id).join(" ") : null, "data-spell": s.kind === "spell" || !s.kind ? s.source : null, "data-source": s.source,
        onclick: () => hot && send({ type: "stack", id: s.id }), onmouseenter: () => s.name && hover({ id: s.source, name: s.name }, seat, "stack"),
      },
        el("div", { class: "s-who", text: `${LABELS[seat] || ""}${s.pending ? "準備施放" : VERB[s.kind] || ""}` }, same.length > 1 ? el("span", { class: "s-times", title: `${same.length} 個一樣的，一個一個結算`, text: `×${same.length}` }) : null),
        el("div", { class: "c-head" }, el("b", { text: s.name ? shownName(s.name) : "?" }), info && s.kind === "spell" ? manaCost(info.mana_cost) : null),
        art ? el("div", { class: "s-art", style: `--art: url("${imageUrl(info.name, "art_crop", faceOf(info, s.name))}")` }) : null,
        el("div", { class: "s-text" }, withMana(text)));
    }));
  }
  // 同一種觸發連著好幾個：疊成一個標 ×N。有目標的、現在可以選來當目標的要分開看
  const sameKey = (s) => (s.kind === "trigger" && !s.targets?.length ? `${s.controller}|${s.name}|${stripIds(s.text)}` : null);
  function bundle(items, hot) {
    const out = [];
    for (const s of items) {
      const last = out.at(-1), key = hot.has(s.id) ? null : sameKey(s);
      if (last && key !== null && !hot.has(last[0].id) && sameKey(last[0]) === key) last.push(s);
      else out.push([s]);
    }
    return out;
  }
  // 正在選目標、付費的那張牌：Forge 已經把它拿出手牌，但還沒放上堆疊
  function pending(st) {
    const id = v.input?.card;
    if (id === null || id === undefined || !known.has(id) || /^Priority:/.test(v.input.prompt || "")) return null;
    return [...cardsIn(st), ...st.stack.map((s) => ({ id: s.source }))].some((c) => c.id === id) ? null : known.get(id);
  }

  const cardNode = (id) => document.querySelector(`#play-table .card[data-card="${id}"], #play-mine .card[data-card="${id}"], #play .card[data-pile-cards~="${id}"]`);
  const stackNode = (id) => document.querySelector(`#play-stage [data-stack="${id}"], #play-stage [data-stack-more~="${id}"]`);
  const sourceNode = (id) => document.querySelector(`#play-stage [data-source="${id}"]`) || cardNode(id);
  const avatar = (ref) => document.querySelector(`#play [data-player="${ref}"]`);
  const refNode = (x) => (x.card !== undefined ? cardNode(x.card) : x.stack !== undefined ? stackNode(x.stack) : avatar(x.player));

  // 衝著誰：堆疊上的東西 → 它的目標，沒被擋住的攻擊者 → 打的人；我在選目標時，線跟著滑鼠
  function wires(st, picking) {
    const list = [];
    for (const s of st.stack) for (const t of s.targets || []) list.push({ key: `${s.id}>${JSON.stringify(t)}`, from: () => stackNode(s.id), to: () => refNode(t), cls: s.controller === "you" ? "me" : "opp" });
    for (const a of st.combat || [])
      if (open(a)) list.push({ key: `${a.attacker}>atk`, from: () => cardNode(a.attacker), to: () => (typeof a.defender === "string" ? avatar(a.defender) : cardNode(a.defender)), cls: "atk" });
    const src = v.input?.card ?? st.stack[0]?.source;
    if (held !== null) return Fx.wire(list, { from: () => cardNode(held) }); // 拿著一隻要阻擋的生物
    Fx.wire(list, picking && src !== undefined ? { from: () => sourceNode(src) } : null);
  }

  // 牌在盤面的哪一區
  function zoneOf(st, id) {
    const has = (list) => (list || []).some((c) => c.id === id);
    for (const seat of [0, 1]) {
      const who = seat ? "opponent" : "you", p = st[who];
      const c = st.battlefield[who].find((x) => x.id === id);
      if (c) return { seat, zone: "battlefield", token: c.token };
      for (const zone of ["graveyard", "exile"]) if (has(p[zone])) return { seat, zone };
      if (has(seat ? p.revealed_hand : p.hand)) return { seat, zone: "hand" };
    }
    const s = st.stack.find((x) => x.source === id);
    return s ? { seat: seatOf(s.controller), zone: "stack" } : null;
  }
  const at = (sel) => document.querySelector(`#play ${sel}`);
  // 新出現的牌從哪裡來（null：憑空出現，例如衍生物）
  function origin(id) {
    const was = zoneOf(drawn, id), now = zoneOf(v.state, id);
    if (was && (was.zone === "graveyard" || was.zone === "exile")) return at(`[data-pile="${was.seat}-${was.zone}"]`);
    if (now?.token) return null;
    if (now?.seat === 1) return at("[data-hand]");
    if (now?.zone === "hand" || !known.has(id)) return at('[data-lib="0"]');
    return "seen";
  }
  // 不見的牌去了哪裡（null：原地消失；undefined：還不知道）
  function exit(id) {
    const was = zoneOf(drawn, id), now = zoneOf(v.state, id);
    if (now && (now.zone === "graveyard" || now.zone === "exile")) return at(`[data-pile="${now.seat}-${now.zone}"]`);
    if (!was || was.zone === "hand") return undefined;
    if (was.token || was.zone === "stack") return null;
    return at(was.seat ? "[data-hand]" : '[data-lib="0"]');
  }

  function renderTable(slow = false) {
    const board = $("#play-board");
    for (const x of [board, $("#play-mine"), $("#play-opp")]) x.classList.toggle("art-mode", opts.images.checked && opts.tableArt.checked);
    const st = v?.state;
    if (!st) {
      drawn = null;
      for (const x of ["#play-mine", "#play-opp", "#play-stage"]) $(x).replaceChildren();
      return board.replaceChildren(el("p", { class: "empty", text: "Forge 啟動中…" }));
    }
    const before = drawn && Fx.survey($("#play"));
    const combat = st.combat || [];
    const bf = { you: st.battlefield.you.map(card), opponent: st.battlefield.opponent.map(card) };
    const now = look(st);
    const attackers = new Set(combat.map((a) => a.attacker)), blockers = new Set(combat.flatMap((a) => a.blockers));
    const ctx = {
      marks: marksOf(v.input), onpick: pick, onhover: hover, attackers, blockers, fighting: new Set([...attackers, ...blockers]),
      changed: new Set(base.size && !v.busy ? [...now].filter(([id, k]) => base.get(id) !== k).map(([id]) => id) : []),
    };
    const picking = !v.ask && !v.result && !!(v.input?.targets?.length || v.input?.cards?.length) && !/creatures to (attack|block)|declare blockers|to discard|bottom of your library/.test(v.input.prompt || "");
    const top = board.scrollTop;
    const strip = middle(st), fight = arena(st, bf, ctx);
    board.replaceChildren(...[player(st.opponent, bf.opponent, 1, ctx), strip, fight, player(st.you, bf.you, 0, ctx)].filter(Boolean));
    stage(st, picking);
    if (scrolled) board.scrollTop = top;
    else { // 戰場放不下時對準中線（戰鬥時對準交戰的地方）；自己捲過就不再動它
      const mid = fight || strip;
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
    Fx.settle($("#play"), before, { origin, exit, slow });
    const fresh = new Map(); // 疊成一個的只從第一個來源冒出來
    if (drawn) for (const s of st.stack) if (s.kind !== "spell" && !drawn.stack.some((x) => x.id === s.id) && !fresh.has(stackNode(s.id))) fresh.set(stackNode(s.id), cardNode(s.source));
    for (const [node, source] of fresh) Fx.emerge(node, source);
    for (const c of cardsIn(st)) if (c.name) known.set(c.id, c);
    drawn = st;
    wires(st, picking);
  }

  // ---------------------------------------------------------------- 播放：一格一格比對前後，決定要演什麼、停多久

  const DAMAGE = /^(.+?) \((\d+)\) deals (\d+) (?:(?:non-)?combat )?damage(?: \([^)]*\))? to (.+?)(?: \((\d+)\))?\.?$/; // 生物互打時不寫 combat，死觸等會多一段括號
  function damageIn(log) {
    const hits = [];
    for (const x of log)
      for (const line of x.kind === "DAMAGE" ? x.text.split("\n") : []) {
        const m = line.trim().match(DAMAGE);
        if (!m) continue;
        const seat = m[5] === undefined ? names.indexOf(m[4]) : -1;
        if (seat < 0 && m[5] === undefined) continue;
        hits.push({ source: Number(m[2]), amount: Number(m[3]), to: seat >= 0 ? { player: `p${seat}` } : { card: Number(m[5]) } });
      }
    return hits;
  }

  // 這一格停多久（毫秒，含移動的時間）；slow：是對手做的，用慢的節奏動。秒數見 docs/play-feel.md
  function holdFor(a, b) {
    let ms = 0, slow = false;
    const hold = (x, theirs = false) => {
      ms = Math.max(ms, x);
      slow ||= theirs;
    };
    if (a.turn !== b.turn) hold(b.active === "you" ? 650 : 450);
    const ids = (st) => new Set(st.stack.map((s) => s.id));
    const [was, now] = [ids(a), ids(b)];
    if (told.turn !== b.turn) told = { turn: b.turn, keys: new Set() };
    for (const s of b.stack) {
      if (was.has(s.id) || s.controller !== "opponent") continue;
      const key = sameKey(s);
      if (key !== null && told.keys.has(key)) hold(300);
      else hold(1350, true);
      if (key !== null) told.keys.add(key);
    }
    for (const s of a.stack) {
      if (now.has(s.id) || s.controller !== "opponent") continue;
      if (b.stack.some((x) => sameKey(x) !== null && sameKey(x) === sameKey(s))) hold(150); // 後面還有一樣的
      else hold(550, true);
    }
    const had = new Set([...a.battlefield.you, ...a.battlefield.opponent].map((c) => c.id));
    if (b.battlefield.opponent.some((c) => !had.has(c.id))) hold(700, true);
    if (gone(a, b).length) hold(350);
    const sum = (st, f) => (st.combat || []).reduce((t, x) => t + f(x), 0);
    const actor = (st, attacking) => (st.active === "opponent") === attacking; // 這一步是不是對手做的
    if (sum(b, () => 1) > sum(a, () => 1) && actor(b, true)) hold(900, true);
    if (sum(b, (x) => x.blockers.length) > sum(a, (x) => x.blockers.length) && actor(b, false)) hold(900, true);
    return { ms, slow };
  }

  const onField = (st) => [...st.battlefield.you, ...st.battlefield.opponent].map((c) => c.id);
  // 離開戰場的牌
  function gone(a, b) {
    const has = new Set(onField(b));
    return onField(a).filter((id) => !has.has(id));
  }
  // 同時死掉的牌 Forge 一張一張報：接著來的幾格如果也只是牌離開戰場，併成一格一起走
  async function gatherDeaths(a, f) {
    if (!gone(a, f.state).length) return f;
    if (!queue.length) await Fx.wait(80);
    while (queue.length && onlyLeaves(f.state, queue[0])) f = { state: queue[0].state, log: [...f.log, ...queue.shift().log] };
    return f;
  }
  function onlyLeaves(a, f) {
    const b = f.state;
    const stack = (st) => st.stack.map((s) => s.id).join();
    return !f.log.length && a.turn === b.turn && a.phase === b.phase && stack(a) === stack(b) && a.you.life === b.you.life && a.opponent.life === b.opponent.life &&
      gone(a, b).length > 0 && !gone(b, a).length;
  }

  // 對手用了這一局還沒看過的牌，而且 Forge 沒問你就往下走了：沒有別的機會看，停到玩家按下去
  function unread(a, b) {
    const was = new Set(a.stack.map((s) => s.id));
    const fresh = b.stack.filter((s) => !was.has(s.id) && s.kind === "spell" && s.name);
    const seen = new Set([...known.values()].map((c) => c.name));
    const strange = fresh.some((s) => s.controller === "opponent" && !met.has(s.name) && !seen.has(s.name));
    for (const s of fresh) met.add(s.name);
    return strange;
  }

  function impact(hits) {
    for (const h of hits) {
      const node = refNode(h.to);
      if (!node) continue;
      Fx.hit(node, h.amount);
      Fx.float(node, `−${h.amount}`, h.amount >= 5 ? "big" : "");
      const life = node.querySelector(".life-n");
      if (life) life.textContent = Number(life.textContent) - h.amount;
    }
  }

  async function strikes(hits) {
    const left = new Set(hits);
    const fighting = v.state.phase?.startsWith("COMBAT") ? v.state.combat || [] : [];
    for (const a of fighting) { // 一路一路打：攻擊者衝過去，碰到的同時對方也還手
      const out = hits.filter((h) => h.source === a.attacker && (h.to.player === a.defender || h.to.card === a.defender || a.blockers.includes(h.to.card)));
      const back = hits.filter((h) => h.to.card === a.attacker && a.blockers.includes(h.source));
      if (!out.length && !back.length) continue;
      for (const h of [...out, ...back]) left.delete(h);
      const aim = refNode(out[0]?.to || { card: back[0].source });
      await Fx.strike(cardNode(a.attacker), aim, out.reduce((t, h) => t + h.amount, 0), () => impact([...out, ...back]));
    }
    const sources = new Map();
    for (const h of left) sources.set(h.source, [...(sources.get(h.source) || []), h]);
    for (const [id, list] of sources) await Promise.all(list.map((h) => Fx.bolt(sourceNode(id), refNode(h.to), () => impact([h]))));
  }

  // 戰鬥傷害是好幾筆連著來的，併成一格一起演
  async function gather(f) {
    if (!queue.length) await Fx.wait(80);
    while (queue.length && queue[0].state.turn === f.state.turn && queue[0].log.every((x) => x.kind === "DAMAGE" || x.kind === "LIFE"))
      f = { state: queue[0].state, log: [...f.log, ...queue.shift().log] };
    return f;
  }

  async function playFrame(f) {
    const a = v.state;
    if (!a) {
      v.state = f.state;
      return addLog(f.log);
    }
    let hits = damageIn(f.log);
    if (hits.length) {
      f = await gather(f);
      hits = damageIn(f.log);
      if (drawn !== a) renderTable(); // 前面不用停的幾格還沒畫
      say1(f.log);
      await strikes(hits);
    }
    f = await gatherDeaths(a, f);
    const b = f.state, { ms, slow } = holdFor(a, b), strange = unread(a, b);
    const changed = [["you", "p0"], ["opponent", "p1"]].map(([who, ref]) => [ref, b[who].life - a[who].life, hits.some((h) => h.to.player === ref)]).filter(([, d, seen]) => d && !seen);
    v.state = b;
    addLog(f.log);
    if (!ms && !changed.length && !hits.length) return; // 沒有要停的：跟下一格一起畫，自己的動作不用等
    if (ms) say1(f.log);
    renderTable(slow);
    if (a.turn !== b.turn) Fx.banner(b.active === "you" ? "你的回合" : "對手的回合", b.active === "you" ? "seat-me" : "seat-opp", ms);
    for (const [ref, d] of changed) Fx.float(avatar(ref), d > 0 ? `+${d}` : `−${-d}`, d > 0 ? "gain" : "");
    await Fx.wait(ms);
    if (strange && queue.length && Fx.canRead()) {
      reading = true;
      renderBar();
      await Fx.read();
      reading = false;
      renderBar();
    }
  }
  function say1(log) {
    const x = log.filter((l) => l.kind !== "LIFE").at(-1);
    if (x) caption = LogText.translateLog(x.kind, x.text, names.map((name, seat) => ({ name, seat })));
    renderBar();
  }

  async function pump() {
    if (v?.busy) return;
    const id = job;
    const state = v?.state || null;
    if (queue.length) {
      v = { ...net, state, input: null, ask: null, result: null, closed: false, busy: true };
      while (queue.length && job === id) {
        Fx.hurry(queue.length > 8);
        try {
          await playFrame(queue.shift());
        } catch (e) {
          reportError(e); // 演出出錯也要繼續，不然這一局就卡死了
        }
        if (job === id) v.texts = net.texts;
      }
    }
    if (job !== id) return;
    Fx.resume();
    caption = "";
    v = { ...net, state: v?.state || null };
    render();
  }

  // ---------------------------------------------------------------- 下面那一條、問題、log

  function renderBar() {
    const i = v?.input, st = v?.state;
    const why = $("#play-detail .why");
    if (why) why.textContent = whyText(hovered);
    const [ok, cancel, undo, say] = ["#play-ok", "#play-cancel", "#play-undo", "#play-prompt"].map($);
    const idle = !i || !st || v.ask || v.result || v.closed;
    ok.hidden = cancel.hidden = undo.hidden = !!idle;
    const flashing = flash && Date.now() < flash.until;
    say.classList.toggle("flash", !!flashing);
    if (v?.result || v?.closed) return; // 結束的訊息由 finish() 寫
    if (idle) {
      $("#play-about").textContent = reading ? "第一次看到這張牌，看完再繼續" : v?.busy ? "點牌桌或按空白鍵可以跳過" : "";
      if (reading) {
        ok.hidden = ok.disabled = false;
        ok.textContent = "繼續";
      }
      say.textContent = flashing ? flash.text : v?.ask ? "請在上面選擇" : st ? caption || "對手動作中…" : "Forge 啟動中…";
      return;
    }
    const d = describe(i, st);
    $("#play-about").textContent = d.about;
    if (flashing) say.textContent = flash.text;
    else say.replaceChildren(...[d.say].flat());
    for (const [b, label, on] of [[ok, d.ok, i.ok_on], [cancel, d.cancel, d.cancelOn || i.cancel_on]]) {
      b.textContent = label;
      b.disabled = !on;
      b.hidden = !label;
    }
    undo.hidden = !i.undo || i.cancel === "Undo" || !/^Priority:/.test(i.prompt || "");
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
      const low = (n) => a.options[n].lethal !== undefined && Number(inputs[n].value) < a.options[n].lethal;
      const short = a.options.some((o, n) => o.after_lethal && Number(inputs[n].value) > 0 && inputs.slice(0, n).some((_, m) => low(m))); // 踐踏過去的傷害
      const walker = a.options.some((o) => o.after_lethal && o.lethal !== undefined); // 踐踏鵬洛客：阻擋者 → 鵬洛客 → 玩家
      if (short) left.textContent += walker ? "。排在前面的都要先分到致命傷害，剩下的才能給後面的" : "。每個阻擋者都要先分到致命傷害，剩下的才能給玩家";
      done.disabled = short || rest !== 0 || inputs.some((x) => x.value === "" || Number(x.value) < a.least || !Number.isInteger(Number(x.value)));
    };
    inputs.forEach((x) => (x.oninput = check));
    check();
    done.onclick = () => answer({ amounts: inputs.map((x) => Number(x.value)) });
    box.replaceChildren(...head.filter(Boolean), left,
      el("div", { class: "play-opts lines" }, a.options.map((o, n) => el("label", {}, inputs[n], plain(o.text), o.lethal !== undefined ? el("span", { class: "muted small", text: `致命傷害 ${o.lethal}` }) : null))), done);
  }

  // 滑鼠移到牌上時詳細資料會變高、把 log 擠矮：原本停在最底下的要跟著留在最底下，不然之後的新紀錄就不會捲出來
  // 只有往上捲才算離開最底下（捲到底和變矮可能發生在同一格，那時看起來也不在最底下）
  let logAtEnd = true, logTop = 0;
  $("#play-log").addEventListener("scroll", ({ target: t }) => {
    if (t.scrollTop + t.clientHeight >= t.scrollHeight - 8) logAtEnd = true;
    else if (t.scrollTop < logTop) logAtEnd = false;
    logTop = t.scrollTop;
  });
  new ResizeObserver(([{ target }]) => logAtEnd && (target.scrollTop = target.scrollHeight)).observe($("#play-log"));

  function addLog(lines) {
    const ol = $("#play-log");
    const players = names.map((name, seat) => ({ name, seat }));
    for (const s of lines) {
      const used = s.text.match(/ (cast|played|activated|triggered) (.+?)(?: \(\d+\))?(?: targeting .*)?$/);
      if (used && (s.kind === "STACK_ADD" || s.kind === "LAND")) {
        const seat = names.findIndex((n) => s.text.startsWith(n));
        if (seat >= 0) recent = [...recent, { seat, verb: { cast: "施放", played: "使用", activated: "啟動", triggered: "觸發" }[used[1]], name: used[2] }].slice(-6);
      }
      ol.append(el("li", { class: `log-${s.kind.toLowerCase()} ${seatClass(LogText.stepActor({ ...s, state: null }, null, players))}`, title: s.text },
        el("span", { class: "kind", text: LogText.KIND_ZH[s.kind] || s.kind }), el("span", { text: LogText.translateLog(s.kind, s.text, players) })));
    }
    if (logAtEnd) ol.scrollTop = ol.scrollHeight; // 往上捲在看舊的時候不要拉回來
  }

  function render() {
    if (!job) return;
    hidePreview();
    const kind = declaring();
    if (kind !== declared) declaredAt = Date.now();
    declared = kind;
    if (kind !== "block" || !v.state.battlefield.you.some((c) => c.id === held)) held = null;
    renderAsk();
    renderTable();
    renderBar();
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
      await io.act(m);
    } catch (e) {
      say("送不出去：" + e.message);
    }
  }

  function button(type) {
    const now = Date.now();
    if (now - lastClick < 350) return; // 連點兩下只算一次，不然會多跳過一個階段
    const kind = declaring();
    if (kind && type === "ok" && now - declaredAt < 600) return; // 剛輪到宣告攻擊或阻擋：這一下多半是上一步多按的
    if (kind === "block" && type === "ok" && held !== null && !blocksOf(held).length) return say(`${nameOf(held)}還沒選要擋誰：點攻擊者，或再點一次放下`);
    lastClick = now;
    if (kind === "block" && type === "cancel") {
      held = null;
      return send({ type: "unblock" });
    }
    send({ type });
  }

  const local = (id) => ({
    view: (since, frame) => api(`/api/jobs/${id}/play?since=${since}&frame=${frame}`),
    act: (m) => api(`/api/jobs/${id}/play`, { method: "POST", body: m }),
  });

  // 跟朋友打時的連線狀況，寫在按鈕旁邊；空的就不顯示
  function peer(text, ok = false) {
    $("#play-peer").textContent = text;
    $("#play-peer").classList.toggle("muted", ok);
    $("#play-peer").hidden = !text;
  }

  async function start(j, link = local(j.id)) {
    if (job) return;
    job = j.id;
    io = link;
    peer("");
    const quit = $("#play-quit");
    quit.textContent = io.guest ? "離開" : "中止";
    quit.title = io.guest ? "投降並離開房間" : "直接結束，不留紀錄";
    v = net = drawn = null;
    queue = [];
    recent = [];
    caption = "";
    known.clear();
    forgetTokens();
    Fx.clear();
    names = [];
    base = new Map();
    openPile = shownAsk = flash = hovered = null;
    seenNote = 0;
    scrolled = reading = false;
    met.clear();
    told = { turn: null, keys: new Set() };
    lastNote = "";
    tab = $(j.friend || io.guest ? "#tab-room" : "#tab-battle");
    if ($("#play").parentElement !== tab) tab.append($("#play"));
    tab.classList.add("playing");
    $("#play-log").replaceChildren();
    logAtEnd = true;
    $("#play-ask").hidden = true;
    $("#play-detail").replaceChildren(el("p", { class: "muted small", text: "滑鼠移到牌上看詳細資料。" }));
    $("#play-concede").disabled = $("#play-quit").disabled = false;
    render();
    const id = job;
    let since = -1, frame = -1, tries = 0;
    while (job === id) {
      let next;
      try {
        next = await io.view(since, frame);
        tries = 0;
      } catch (e) {
        if (job !== id) return;
        if (e.fatal) return fail(e.message);
        if (++tries > 5) return fail("跟伺服器斷線了：" + e.message);
        say("連不上伺服器，重試中…");
        await new Promise((r) => setTimeout(r, 1000));
        continue;
      }
      if (job !== id) return;
      net = next;
      since = net.version;
      if (net.hello) names = net.hello.players;
      const last = net.frames.at(-1);
      if (last) frame = last.n;
      queue.push(...net.frames);
      for (const n of net.notes.filter((x) => x.seq > seenNote)) {
        seenNote = n.seq;
        if (n.kind === "bad") {
          if (n.why) say(whyTarget(n.why), 4000);
          else if (badText) say(badText);
        }
        else if (n.kind !== "unsupported") {
          const text = [n.title, n.text].map(zh).filter(Boolean).join("：");
          if (text !== lastNote) addLog([{ kind: "INFORMATION", text }]); // 同一句連著來（例如重按不合規則的攻擊）只記一次
          lastNote = text;
          say(text, 4000);
        }
      }
      // 卡牌資料先要：堆疊上的大張要有內文可以讀，所以等一下下（最多 0.4 秒），等不到就先播
      const state = last?.state;
      const wanted = [...(state ? [...cardsIn(state).map((c) => c.name), ...net.frames.flatMap((f) => f.state.stack.map((s) => s.name))] : []), ...(net.ask?.options || []).filter((o) => o.card !== undefined).map((o) => cardName(o.text))];
      if (wanted.some((n) => n && !(n in cardInfo))) {
        const got = loadCardInfo(wanted).then(() => { shownAsk = null; if (job === id && v && !v.busy) render(); }).catch(() => {});
        await Promise.race([got, new Promise((ok) => setTimeout(ok, 400))]);
        if (job !== id) return;
      }
      pump();
      if (net.result || net.closed) break;
    }
    while (job === id && v?.busy) await new Promise((ok) => setTimeout(ok, 50)); // 最後一擊播完再宣布結果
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
      el("button", { type: "button", id: "play-back", text: tab.id === "tab-room" ? "回到跟朋友打" : "回到對打設定", onclick: leave })));
  }
  const fail = (text) => ending("這一局中斷了", text);

  // 打完了：等伺服器把回放和分析存好
  async function finish(id) {
    const r = net.result;
    const text = r ? (r.winner === 0 ? "你贏了！" : r.winner === 1 ? "你輸了" : "平手") : "這一局結束了";
    if (io.guest) return ending(text, r ? `共 ${r.turns} 回合。回放存在房主的電腦上。` : "房主中止了，或這一局沒有開成。");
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
      if (view === "replay" && runId === lastRun && run?.games?.length) openGame(run.id, run.games[0].id);
    };
    ending(text, [r ? `共 ${r.turns} 回合` : "", done.warning ? `⚠ ${done.warning}` : ""].filter(Boolean).join("　"),
      done.friend ? "" : el("button", { type: "button", id: "play-again", class: "primary", text: "再打一局", onclick: () => { leave(); $("#battle-start").click(); } }),
      el("button", { type: "button", id: "play-replay", text: "觀看回放", onclick: go("replay") }),
      done.analysis === "ready" ? el("button", { type: "button", id: "play-analysis", text: "看分析", onclick: go("analysis") }) : "");
  }

  function leave() {
    const link = io;
    job = io = null;
    peer("");
    v = net = drawn = null;
    queue = [];
    Fx.clear();
    hidePreview();
    tab.classList.remove("playing");
    if (shownDetail?.box === $("#play-detail")) shownDetail = null;
    if (tab.id === "tab-battle") {
      $("#battle-status").classList.add("idle");
      $("#battle-msg").textContent = "";
      $("#battle-start").disabled = false;
    }
    link?.leave?.();
  }

  for (const ev of ["wheel", "touchmove", "pointerdown"]) $("#play-board").addEventListener(ev, (e) => (scrolled ||= ev !== "pointerdown" || e.target === e.currentTarget), { passive: true });
  for (const x of ["#play-table", "#play-mine"]) $(x).addEventListener("click", () => v?.busy && Fx.skip(), true);
  // 空白鍵＝主要的按鈕（播放中是跳過）。焦點在按鈕、輸入框上時照瀏覽器原本的行為
  document.addEventListener("keydown", (e) => {
    if (e.key !== " " || !job || !tab.classList.contains("active") || e.target.closest("button, input, select, textarea, summary, dialog")) return;
    e.preventDefault();
    if (e.repeat) return;
    if (v?.busy) Fx.skip();
    else if (!$("#play-ok").hidden && !$("#play-ok").disabled) button("ok");
  });
  const speed = $("#play-speed");
  speed.value = store("deckanvil.playSpeed") || "normal";
  Fx.setRate(speed.value);
  speed.addEventListener("change", () => {
    store("deckanvil.playSpeed", speed.value);
    Fx.setRate(speed.value);
  });
  $("#play-ok").addEventListener("click", () => {
    if (!v?.busy) return button("ok");
    lastClick = Date.now(); // 連點「繼續」不會順便送出下一個動作
    Fx.skip();
  });
  $("#play-cancel").addEventListener("click", () => button("cancel"));
  $("#play-undo").addEventListener("click", () => button("undo"));
  $("#play-concede").addEventListener("click", () => confirm("要投降嗎？這一局算你輸，會存成回放。") && send({ type: "concede" }));
  $("#play-quit").addEventListener("click", async () => {
    if (!job) return;
    if (io.guest) {
      if (!confirm("要離開房間嗎？這一局算你輸。")) return;
      await io.act({ type: "concede" }).catch(() => {}); // 斷線時送不出去，還是要能離開
      return leave();
    }
    if (!confirm("要中止這一局嗎？不會留下紀錄。")) return;
    const id = job;
    try {
      await api(`/api/jobs/${id}/cancel`, { method: "POST" });
    } catch (e) {
      say("中止失敗：" + e.message);
    }
  });

  return { start, refresh: () => { if (job && v?.state && !v.closed) { shownAsk = null; render(); } }, active: () => job !== null, playing: () => job !== null && !v?.closed, peer, local };
})();
