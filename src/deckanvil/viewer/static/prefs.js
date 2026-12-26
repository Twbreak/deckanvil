"use strict";
// 網頁的設定，存在 DeckAnvil 的資料夾（data/viewer-settings.json），不存在瀏覽器裡：
// 瀏覽器擋住網站資料、換另一個瀏覽器，設定都還在。打開網頁時跟 index.html 一起送來，改了就在背景存回去。
const Prefs = (() => {
  const given = JSON.parse(document.getElementById("saved-settings").textContent);
  const values = new Map(Object.entries(given || {}));
  const page = crypto.randomUUID?.() ?? String(Math.random()); // 這一頁；用別的電腦的網址打開時沒有 randomUUID
  const waiting = new Map(); // 改了、還沒確定存好的：名稱 → {value, n}；value 是 null 就是刪掉
  let n = 0; // 第幾次送
  let queued = false;
  let failed = false;

  // 還沒存過：以前存在這個瀏覽器裡的帶過來。瀏覽器裡的留著，舊版和另一個資料夾的 DeckAnvil 可能還要用
  if (!given) {
    try {
      for (const key of Object.keys(localStorage)) {
        if (key.startsWith("deckanvil.") && !key.startsWith("deckanvil.tr.")) set(key, localStorage.getItem(key)); // tr：機翻結果，留在瀏覽器
      }
    } catch { /* 瀏覽器不給讀：沒有舊設定可以帶 */ }
  }

  function get(key) {
    return values.get(key) ?? null;
  }

  function set(key, value) {
    value = value === null ? null : String(value);
    if (get(key) === value && !failed) return;
    if (value === null) values.delete(key);
    else values.set(key, value);
    waiting.set(key, { value, n: 0 });
    if (queued) return;
    queued = true;
    queueMicrotask(send); // 同一次操作改的好幾個一起送
  }

  // 改了馬上送，不等前一次回來：改完立刻重新整理，新的網頁才拿得到。每次都帶上所有還沒確定存好的，
  // 所以晚到的舊請求可以整個丟掉（伺服器看 page 和 n），不會把新的蓋回去
  async function send() {
    queued = false;
    const mine = ++n;
    const changes = {};
    for (const [key, x] of waiting) {
      changes[key] = x.value;
      x.n ||= mine; // 第一次送的是第幾次：這次或之後的成功，就是存好了
    }
    const body = new Blob([JSON.stringify({ page, n: mine, values: changes })], { type: "application/json" });
    const put = (keepalive) => fetch("/api/viewer-settings", { method: "PUT", body, keepalive });
    try {
      // keepalive：送到一半就離開網頁，瀏覽器會幫忙送完；同時在送的加起來最多 64 KB，超過會丟錯，就照一般的送
      const res = await put(true).catch(() => put(false));
      if (!res.ok) throw new Error(String(res.status));
      for (const [key, x] of waiting) if (x.n && x.n <= mine) waiting.delete(key);
      failed = false;
    } catch {
      failed = true; // 留在 waiting，下次改設定時一起再送
    }
    document.getElementById("store-warn").hidden = !failed;
  }

  return { get, set, saved: () => !waiting.size };
})();
