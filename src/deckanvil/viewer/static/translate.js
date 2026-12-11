// 卡牌的中文顯示：官方繁中（卡片語言選繁中時，/api/cards 給的 info.zh）→ 瀏覽器機翻（機翻按鈕開啟時）→ 英文。
//
// 機翻用 Chrome 138 以上桌面版內建的 Translator API（離線、免費），翻譯前後用詞彙表（glossary.js）固定譯法。
// 翻譯結果存在 localStorage：key 是換過詞彙之後的原文，value 是機翻的原始輸出，顯示時才套用「錯 => 對」修正，
// 所以改了修正規則立刻生效；改了「英文 = 繁中」會讓原文變成新的 key，有影響的那幾行會自動重翻。
"use strict";

const Translate = (() => {
  const LANGS = { sourceLanguage: "en", targetLanguage: "zh-Hant" };
  const CACHE_KEY = "deckanvil.tr.v1";
  const state = {
    official: false, // 卡片語言是繁中：有官方繁中就用
    mt: false, // 機翻按鈕開著
    availability: "unknown", // unsupported / unavailable / downloadable / downloading / available
    progress: 0, // 翻譯模型下載進度 0～1
  };
  let gl = Glossary.parseGlossary("");
  let translator = null;
  let creating = null;
  let cache = loadCache();
  const queue = new Set();
  const failed = new Set();
  let running = false;
  let onUpdate = () => {};

  function loadCache() {
    try {
      const data = JSON.parse(localStorage.getItem(CACHE_KEY) || "{}");
      return data && typeof data === "object" ? data : {};
    } catch {
      return {};
    }
  }

  let saveTimer = null;
  function saveCache() {
    clearTimeout(saveTimer);
    saveTimer = setTimeout(() => {
      try {
        localStorage.setItem(CACHE_KEY, JSON.stringify(cache));
      } catch {
        // localStorage 滿了：這次的翻譯只留在記憶體
      }
    }, 500);
  }

  function clearCache() {
    cache = {};
    failed.clear();
    try {
      localStorage.removeItem(CACHE_KEY);
    } catch {}
    onUpdate();
  }

  const cacheSize = () => Object.keys(cache).length;
  const cacheBytes = () => JSON.stringify(cache).length * 2; // localStorage 用 UTF-16 存，大約兩倍字元數

  function setGlossary(text) {
    gl = Glossary.parseGlossary(text);
    failed.clear();
    onUpdate();
  }

  // 有些瀏覽器（例如 Electron 做的內建瀏覽器）有 Translator 但 availability() 永遠不回應，等太久就當成不能用
  const CHECK_TIMEOUT = 8000;
  let checking = null;
  function availability() {
    if (typeof self.Translator === "undefined") return Promise.resolve((state.availability = "unsupported"));
    if (checking) return checking;
    const timeout = new Promise((resolve) => setTimeout(() => resolve("unavailable"), CHECK_TIMEOUT));
    checking = Promise.race([self.Translator.availability(LANGS).catch(() => "unavailable"), timeout])
      .then((a) => (state.availability = a))
      .finally(() => (checking = null));
    return checking;
  }

  // 下載語言包：Chrome 規定要在使用者點擊時呼叫（create 要在 await 之前就呼叫到）
  let downloading = null;
  function download(onProgress) {
    if (translator) return Promise.resolve(translator);
    if (downloading) return downloading;
    const created = self.Translator.create({
      ...LANGS,
      monitor(m) {
        m.addEventListener("downloadprogress", (e) => {
          state.progress = e.loaded;
          if (onProgress) onProgress(e.loaded);
        });
      },
    });
    state.availability = "downloading";
    state.progress = 0;
    downloading = created
      .then((t) => {
        translator = t;
        state.availability = "available";
        pump();
        return t;
      })
      .finally(() => (downloading = null));
    return downloading;
  }

  async function getTranslator() {
    if (translator) return translator;
    if (creating) return creating;
    if (state.availability === "unsupported" || state.availability === "unavailable") return null; // 確定不能用就不再問
    if ((await availability()) !== "available") return null;
    creating = self.Translator.create(LANGS)
      .then((t) => (translator = t))
      .catch(() => null)
      .finally(() => (creating = null));
    return creating;
  }

  async function pump() {
    if (running || !queue.size) return;
    running = true;
    try {
      const t = await getTranslator();
      if (!t) return; // 還不能用：留在佇列，下載好語言包後再翻
      let done = 0;
      while (queue.size) {
        const src = queue.values().next().value;
        queue.delete(src);
        try {
          cache[src] = await t.translate(src);
        } catch {
          failed.add(src);
        }
        if (++done % 20 === 0) onUpdate(); // 翻很多時分批更新畫面
      }
      saveCache();
      onUpdate();
    } finally {
      running = false;
      if (queue.size && translator) pump();
    }
  }

  // 一段英文：有翻譯就回傳中文，還沒有就排隊並回傳 null
  function mtText(src) {
    const pre = Glossary.preSubstitute(src, gl);
    if (!/[A-Za-z]/.test(pre)) return Glossary.postFix(pre, gl); // 詞彙表就換完了
    if (pre in cache) return Glossary.postFix(cache[pre], gl);
    if (failed.has(pre)) return src; // 翻譯失敗就顯示英文，不要一直停在「翻譯中…」（改詞彙表或清快取時會重試）
    const a = state.availability;
    if (a !== "unsupported" && a !== "unavailable") {
      queue.add(pre);
      pump();
    }
    return null;
  }

  // 一行規則敘述：整行都是關鍵字就用詞彙表翻，提示文字另外機翻
  function mtLine(src) {
    if (!src.trim()) return src;
    const { body, reminders } = Glossary.splitReminder(src);
    const script = Glossary.scriptOnly(body, gl);
    if (script === null) return mtText(src);
    const rs = reminders.map(mtText);
    return rs.includes(null) ? null : script + rs.map((r) => `（${r}）`).join("");
  }

  function mtRules(text) {
    if (!text) return "";
    const lines = String(text).split("\n").map(mtLine);
    return lines.includes(null) ? null : lines.join("\n");
  }

  function mtType(en) {
    if (!en) return "";
    const { zh, unknown } = Glossary.typeLine(en, gl);
    let out = zh;
    for (const w of unknown) {
      const t = mtText(w);
      if (t === null) return null;
      out = out.replace(w, t);
    }
    return out;
  }

  function mtName(en) {
    const parts = String(en || "").split(" // ").map(mtText);
    return parts.includes(null) ? null : parts.join(" // ");
  }

  // 雙面牌現在朝上的是第幾面（Forge 給的是那一面的名字）
  function faceIndex(info, cardName) {
    if (!info.dfc || !cardName) return -1;
    return info.faces.findIndex((f) => (f.name || "").toLowerCase() === cardName.toLowerCase());
  }

  const official = (info) => (state.official && info && info.zh) || null;

  // 牌桌、清單用的中文名；沒有中文時回傳 null（顯示英文）
  function name(info, cardName) {
    if (!info) return null;
    const off = official(info);
    const i = faceIndex(info, cardName);
    if (i >= 0) {
      const z = off && off.faces[i] && off.faces[i].name;
      return z || (state.mt ? mtName(info.faces[i].name) : null);
    }
    return (off && off.name) || (state.mt ? mtName(info.name) : null);
  }

  // 牌桌用的中文類別行
  function type(info, cardName) {
    if (!info) return null;
    const off = official(info);
    const i = faceIndex(info, cardName);
    if (i >= 0) return (off && off.faces[i] && off.faces[i].type_line) || (state.mt ? mtType(info.faces[i].type_line) : null);
    return (off && (off.type_line || off.faces.map((f) => f.type_line).filter(Boolean).join(" // "))) || (state.mt ? mtType(info.type_line) : null);
  }

  // 詳細資料用：每一面的中文名、類別行、敘述和來源。sources 裡有 official／mt 表示有用到；pending 表示還在翻
  function detail(info) {
    const off = official(info);
    const faces = info.faces && info.faces.length ? info.faces : [info];
    const sources = new Set();
    let pending = false;
    const pick = (offVal, en, mtFn) => {
      if (offVal) {
        sources.add("official");
        return offVal;
      }
      if (!state.mt || !en) return null;
      const t = mtFn(en);
      if (t === null) pending = true;
      else sources.add("mt");
      return t;
    };
    const offFace = (i) => (off ? (info.faces && info.faces.length ? off.faces[i] || {} : off) : {});
    const out = faces.map((f, i) => ({
      name: pick(offFace(i).name, f.name, mtName),
      type_line: pick(offFace(i).type_line, f.type_line, mtType),
      text: pick(offFace(i).text, f.oracle_text, mtRules),
    }));
    return {
      name: pick(off && off.name, info.name, mtName),
      type_line: pick(off && off.type_line, info.type_line, mtType),
      faces: out,
      sources,
      pending,
      set: off ? off.set : null,
      // 這張牌有沒有需要機翻的英文（決定詳細資料要不要顯示機翻按鈕）
      hasEnglish: !off || !off.name || faces.some((f, i) => !offFace(i).text && f.oracle_text),
    };
  }

  return {
    state,
    availability,
    download,
    setGlossary,
    clearCache,
    cacheSize,
    cacheBytes,
    name,
    type,
    detail,
    set onUpdate(fn) {
      onUpdate = fn;
    },
  };
})();
