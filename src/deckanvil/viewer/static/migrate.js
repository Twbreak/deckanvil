"use strict";
// 改名前（mtgsim）存的設定、上次選的牌組、機翻結果，搬到 deckanvil.* 的 key
// 每個 key 各自 try：機翻快取很大時寫新 key 可能超過容量，不能讓它擋住其他設定的搬移，也不能每次載入都重試。
// 所以先讀出來、刪掉舊的騰出空間再寫；還是寫不進去就放棄（機翻結果只是快取，之後會重翻）
(() => {
  let oldKeys = [];
  try {
    oldKeys = Object.keys(localStorage).filter((k) => k.startsWith("mtgsim."));
  } catch {}
  for (const old of oldKeys) {
    try {
      const key = "deckanvil." + old.slice("mtgsim.".length);
      const value = localStorage.getItem(old);
      localStorage.removeItem(old);
      if (localStorage.getItem(key) === null) localStorage.setItem(key, value);
    } catch {}
  }
})();
