// 實測用的機器人：在對打頁的牌桌上亂點，用來找會卡住的提示和問題。stress.py 會載入它；進度和統計在 window.__bot。
(() => {
  const zz = (ms) => new Promise((r) => setTimeout(r, ms));
  const rnd = (n) => Math.floor(Math.random() * n);
  const vis = (q) => [...document.querySelectorAll(q)].filter((x) => !x.hidden && x.offsetParent !== null);
  const bot = (window.__bot = { done: false, stuck: null, steps: 0, asks: {}, says: {}, english: {}, pageScroll: 0, handHidden: 0, blocks: { put: 0, refused: 0, moved: 0, back: 0, cleared: 0 }, blockBad: [] });
  let key = "", tried = new Set();
  // 阻擋：擋 → 改擋 → 收回 → 全部收回，每一步都核對 Forge 送回來的盤面，最後隨便擋幾隻再確定
  const lanes = () => [...document.querySelectorAll(".arena .lane.theirs")].map((l) => {
    const cells = [...l.querySelectorAll(":scope > .cell")].map((c) => [...c.querySelectorAll("[data-card]")].map((x) => x.dataset.card));
    return { attacker: cells[0][0], blockers: cells[1] };
  });
  const guards = (id) => lanes().filter((l) => l.blockers.includes(id)).map((l) => l.attacker);
  const until = async (f) => { for (let n = 0; n < 25; n++) { if (f()) return true; await zz(100); } return false; };
  const tap = (id) => document.querySelector(`#play-board [data-card="${id}"]`).click();
  const refused = () => /不能擋/.test(document.querySelector("#play-prompt").textContent);
  async function put(id, attacker) { // 回傳擋上了沒有；沒擋上一定要有說明，而且原本的不變
    const before = guards(id).join();
    await until(() => !refused());
    await zz(2600); // 上一句說明顯示完
    tap(id);
    if (lanes().length > 1) tap(attacker);
    await until(() => guards(id).includes(attacker) || refused());
    if (guards(id).includes(attacker)) return bot.blocks.put++, true;
    bot.blocks.refused++;
    if (!refused() || guards(id).join() !== before) bot.blockBad.push(`擋不了時：${before} → ${guards(id)}，說明「${document.querySelector("#play-prompt").textContent}」`);
    return false;
  }
  async function block(ok, cancel) {
    const ids = vis("#play-board .side-me .row-perm .card.can").map((x) => x.dataset.card), foes = lanes().map((l) => l.attacker);
    if (ids.length && foes.length) {
      const id = ids[rnd(ids.length)], [a, b] = [...foes].sort(() => Math.random() - 0.5);
      if (await put(id, a)) {
        if (b && (await put(id, b))) {
          if (guards(id).join() === b) bot.blocks.moved++; else bot.blockBad.push(`改擋 ${a} → ${b}，結果 ${guards(id)}`);
        }
        tap(id);
        if (foes.length > 1) tap(id);
        if (await until(() => !guards(id).length)) bot.blocks.back++; else bot.blockBad.push(`收不回來：${guards(id)}`);
        if (await put(id, a)) {
          cancel.click();
          if (await until(() => !lanes().some((l) => l.blockers.length))) bot.blocks.cleared++; else bot.blockBad.push("全部收回沒有用");
        } else bot.blockBad.push("收回後擋不回去");
      }
      for (const x of ids) if (rnd(3)) await put(x, foes[rnd(foes.length)]);
    }
    await zz(700);
    if (/不能|must|should/.test(document.querySelector("#play-prompt").textContent) && !cancel.hidden) cancel.click(); // 這樣擋不合規則（威脅只有一隻擋）
    else ok.click();
    return "block";
  }
  function act() {
    const back = document.querySelector("#play-back");
    if (back) { if (document.querySelector("#play-replay")) { bot.result = document.querySelector("#play-ask h3").textContent; return "end"; } return /中斷/.test(document.querySelector("#play-ask").innerText) ? ((bot.stuck = document.querySelector("#play-ask").innerText), "end") : null; }
    bot.pageScroll = Math.max(bot.pageScroll, document.documentElement.scrollHeight - innerHeight);
    const m = document.querySelector("#play-mine"); if (m.getBoundingClientRect().bottom > innerHeight) bot.handHidden++;
    const ask = document.querySelector("#play-ask");
    if (!ask.hidden) {
      const t = ask.querySelector("h3").textContent; bot.asks[t] = (bot.asks[t] || 0) + 1;
      if (/[a-z]{3,} [a-z]{3,}/.test(t)) bot.english[t] = 1;
      const opts = [...ask.querySelectorAll("[data-opt]")], done = ask.querySelector(".row-buttons .primary, :scope > .primary");
      const inp = ask.querySelector("input:not([type=number])") || (ask.querySelector("h3") && !opts.length && ask.querySelector(".row-buttons input"));
      if (inp) inp.value = "1";
      const click = (o) => (o.querySelector(".card") || o).click();
      if (!done || !done.offsetParent) { const skip = ask.querySelector("[data-skip]"); if (skip && (!opts.length || !rnd(6))) skip.click(); else click(opts[rnd(opts.length)]); return "ask"; }
      if (opts.length && (done.disabled || rnd(2))) { const n = rnd(opts.length); if (!tried.has("o" + n) || done.disabled) { tried.add("o" + n); click(opts[n]); if (!ask.querySelector(".row-buttons .primary")?.disabled) ask.querySelector(".row-buttons .primary")?.click(); return "ask"; } }
      const xs = [...ask.querySelectorAll("input[type=number]")];
      if (xs.length > 1) { // 分配傷害：盡量給最後一個（能打玩家時就是玩家），網頁不讓分就照致命傷害給，最後全給第一個
        const total = Number(xs[0].max), lethal = xs.map((x) => Number(x.closest("label")?.textContent.match(/致命傷害 (\d+)/)?.[1] || 0));
        const put = (f) => { let left = total; const want = xs.map((x, n) => { const k = Math.min(left, f(n)); left -= k; return k; }); want[want.length - 1] += left; xs.forEach((x, n) => (x.value = want[n])); xs[0].oninput(); return !done.disabled; };
        if (!put(() => 0) && !put((n) => lethal[n])) put((n) => (n ? 0 : total));
      }
      if (!done.disabled) done.click();
      return "ask";
    }
    const ok = document.querySelector("#play-ok"), cancel = document.querySelector("#play-cancel");
    const say = document.querySelector("#play-prompt").textContent, about = document.querySelector("#play-about").textContent;
    if (ok.hidden && cancel.hidden) return null;
    const s = say.replace(/「.*?」/g, "「」"); bot.says[s] = (bot.says[s] || 0) + 1;
    if (/[a-z]{3,} [a-z]{3,}/.test(s)) bot.english[s.slice(0, 110)] = 1;
    const now = about + "|" + s + "|" + vis("#play .chosen").length;
    if (now !== key) { key = now; tried = new Set(); }
    const press = () => { const b = !ok.disabled && !ok.hidden ? ok : !cancel.disabled && !cancel.hidden ? cancel : null; b?.click(); return b?.id; };
    if (/^支付/.test(say)) { if (!tried.has("pay")) { tried.add("pay"); const land = vis("#play-board .side-me .row-lands .card:not(.tapped)"); if (land.length && !rnd(3)) { land[rnd(land.length)].click(); return "tap"; } } else if (tried.has("pay2")) { cancel.click(); return "cancel"; } else tried.add("pay2"); return press(); }
    if (/不能這樣攻擊/.test(say) && !cancel.disabled) { cancel.click(); return "alpha"; } // 有生物必須攻擊
    if (/要攻擊的生物/.test(say)) { if (!tried.has("a") && /全部攻擊/.test(cancel.textContent) && rnd(4)) { tried.add("a"); cancel.click(); return "alpha"; } return press(); }
    if (/宣告阻擋/.test(about)) return block(ok, cancel);
    const hot = vis("#play .card.target, #play .who.target, #play .stack-item.target").filter((x) => !tried.has(x.dataset.card || x.dataset.player || x.dataset.stack));
    if (hot.length && (ok.disabled || rnd(3))) { const t = hot[rnd(hot.length)]; tried.add(t.dataset.card || t.dataset.player || t.dataset.stack); t.click(); return "target"; }
    const pileT = vis("#play .pile.target"); if (pileT.length && ok.disabled && !tried.has("pile")) { tried.add("pile"); pileT[0].click(); return "pile"; }
    if (/點 \d+ 張/.test(say) && !(ok.disabled && !rnd(8) && !cancel.disabled && (cancel.click(), true))) { const h = vis("#play-mine .card:not(.chosen)"); h[rnd(h.length)]?.click(); return "pick"; }
    if (/輪到你|要在對手|要回應/.test(say)) { const can = vis("#play .card.can").filter((x) => !tried.has(x.dataset.card)); const land = can.find((x) => /Land/.test(x.querySelector(".c-type").textContent) && x.closest("#play-mine")); const c = land || (rnd(4) ? can[rnd(can.length)] : null); if (c) { tried.add(c.dataset.card); c.click(); return "play"; } }
    return press();
  }
  (async () => {
    let last = "", idle = 0;
    while (true) {
      await zz(400);
      const sig = document.querySelector("#play").innerText.length + document.querySelector("#play-log").childElementCount + document.querySelector("#play-prompt").textContent + document.querySelector("#play-ask").innerText;
      idle = sig === last ? idle + 1 : 0; last = sig;
      if (idle > 60) { bot.stuck = document.querySelector("#play-prompt").textContent + " / " + document.querySelector("#play-ask").innerText; break; }
      try { bot.steps++; if ((await act()) === "end") break; } catch (e) { bot.stuck = String(e.stack); break; }
    }
    bot.done = true;
  })();
})();
