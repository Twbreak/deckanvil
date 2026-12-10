// 詞彙表：把萬智牌的英文用語固定成官方繁中譯法。純函式，瀏覽器（window.Glossary）和 node（require）都能用。
//
// 格式（一行一條，# 開頭是註解）：
//   Flying = 飛行          英文 = 繁中：機翻前先換成中文；整行都是詞彙時直接用腳本翻，不送機翻
//   法力 => 魔法力          錯 => 對：機翻後修正（已經正確的譯名不會被改壞，見 parseGlossary）
(function (root, factory) {
  if (typeof module === "object" && module.exports) module.exports = factory();
  else root.Glossary = factory();
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  const CJK = "　-〿㐀-鿿豈-﫿＀-￯";
  const escapeRe = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");

  // 最後一個字的一般複數：+s、+es、子音+y → ies（不規則複數要另外列）
  function pluralAlt(word) {
    const w = escapeRe(word);
    if (/[^aeiou]y$/i.test(word)) return `(?:${w}|${escapeRe(word.slice(0, -1))}ies)`;
    return `${w}(?:s|es)?`;
  }

  function termRegex(en) {
    const words = en.trim().split(/\s+/);
    const last = words.pop();
    const body = [...words.map(escapeRe), pluralAlt(last)].join("\\s+");
    // 整個字比對；後面接 's 時一起吃掉，譯成「的」
    return new RegExp(`(?<![A-Za-z0-9'])${body}('s)?(?![A-Za-z0-9])`, "gi");
  }

  function parseGlossary(text) {
    const terms = [];
    const fixes = [];
    for (const raw of String(text || "").split(/\r?\n/)) {
      const line = raw.trim();
      if (!line || line.startsWith("#")) continue;
      const arrow = line.indexOf("=>");
      if (arrow > 0) {
        const from = line.slice(0, arrow).trim();
        const to = line.slice(arrow + 2).trim();
        if (from) fixes.push({ from, to });
        continue;
      }
      const eq = line.indexOf("=");
      if (eq > 0) {
        const en = line.slice(0, eq).trim();
        const zh = line.slice(eq + 1).trim();
        if (en && zh && /[A-Za-z]/.test(en)) terms.push({ en, zh, re: termRegex(en) });
      }
    }
    // 長的先換（字數多的優先，再看字元數），「first strike」才不會被「strike」搶先
    terms.sort((a, b) => b.en.split(/\s+/).length - a.en.split(/\s+/).length || b.en.length - a.en.length);
    const byWord = new Map();
    for (const t of terms) if (!byWord.has(t.en.toLowerCase())) byWord.set(t.en.toLowerCase(), t.zh);
    // 機翻修正：「錯」和詞彙表的中文譯名放進同一個正規式，從左到右、每個位置取最長的。
    //   「法力 => 魔法力」碰到已經正確的「魔法力」時，譯名從更前面開始，會先被認走，不會變成「魔魔法力」；
    //   「墓地 => 墳墓場」裡雖然有譯名「地」，但「墓地」比較早開始，照樣會被修正。
    const fixTo = new Map();
    for (const f of fixes) if (!fixTo.has(f.from)) fixTo.set(f.from, f.to);
    const keep = terms.map((t) => t.zh).filter((z) => z.length >= 2);
    const alts = [...new Set([...fixTo.keys(), ...keep])].sort((a, b) => b.length - a.length);
    const fixRe = fixTo.size ? new RegExp(alts.map(escapeRe).join("|"), "g") : null;
    return { terms, fixes, byWord, fixTo, fixRe };
  }

  // 查一個詞（不分大小寫，認得一般複數）
  function lookup(word, gl) {
    const w = word.toLowerCase();
    if (gl.byWord.has(w)) return gl.byWord.get(w);
    const cands = [w.replace(/ies$/, "y"), w.replace(/es$/, ""), w.replace(/s$/, "")];
    for (const c of cands) if (c !== w && gl.byWord.has(c)) return gl.byWord.get(c);
    return null;
  }

  // 機翻前：把詞彙表裡的英文換成中文
  function preSubstitute(line, gl) {
    let out = String(line);
    for (const t of gl.terms) {
      t.re.lastIndex = 0;
      out = out.replace(t.re, (m, poss) => t.zh + (poss ? "的" : ""));
    }
    return out;
  }

  // 拆出句尾括號裡的提示文字：「Flying (This creature can't be blocked…)」→ body + reminders
  function splitReminder(line) {
    const reminders = [];
    const body = String(line)
      .replace(/\s*\(([^()]*)\)/g, (m, inner) => {
        reminders.push(inner);
        return "";
      })
      .trim();
    return { body, reminders };
  }

  // 整行都是詞彙（用逗號或分號隔開的關鍵字，可以帶費用或數字）時直接翻，否則回傳 null
  function scriptOnly(line, gl) {
    const text = String(line).trim();
    if (!text) return null;
    const parts = text.split(/\s*[,;]\s*/);
    const out = [];
    for (const part of parts) {
      const m = part.match(/^(.*?)(?:\s*((?:\{[^}]+\})+|\d+|X))?$/);
      const word = (m && m[1]) || part;
      const zh = lookup(word.trim(), gl);
      if (!zh) return null;
      out.push(zh + (m && m[2] ? m[2] : ""));
    }
    return out.join("，");
  }

  // 類別行：Legendary Creature — Human Monk → 傳奇生物 ～人類／修行僧。查不到的字原樣保留並列在 unknown
  function typeLine(en, gl) {
    const unknown = [];
    // 從左到右，先試三個字、兩個字的詞條（Basic Snow Land → 雪境基本地、Time Lord → 時間領主）
    const chunks = (text) => {
      const words = text.trim().split(/\s+/).filter(Boolean);
      const out = [];
      for (let i = 0; i < words.length; ) {
        let n = Math.min(3, words.length - i);
        for (; n > 1; n--) {
          const zh = lookup(words.slice(i, i + n).join(" "), gl);
          if (zh) {
            out.push(zh);
            break;
          }
        }
        if (n <= 1) {
          const zh = lookup(words[i], gl);
          if (!zh) unknown.push(words[i]);
          out.push(zh || words[i]);
          n = 1;
        }
        i += n;
      }
      return out;
    };
    const one = (part) => {
      const [left, right] = part.split(/\s+[—–-]\s+/);
      let out = chunks(left).join("");
      if (right && right.trim()) out += " ～" + chunks(right).join("／");
      return out;
    };
    return { zh: String(en || "").split(/\s+\/\/\s+/).map(one).join(" // "), unknown };
  }

  // em dash 印成「～」（選擇一項～、守護～支付3點生命）；只有傳紀章節開頭的「I — 」照留
  function dashes(line) {
    const saga = line.match(/^\s*((?:[IVX]+\s*[,，、]\s*)*[IVX]+)\s*[—―]+\s*/);
    const head = saga ? saga[1] + " — " : "";
    return head + line.slice(saga ? saga[0].length : 0).replace(/\s*[—―]+\s*/g, "～");
  }

  // 機翻後：套用「錯 => 對」，整理中文標點和空白
  function postFix(text, gl) {
    let out = String(text || "");
    if (gl.fixRe) out = out.replace(gl.fixRe, (m) => (gl.fixTo.has(m) ? gl.fixTo.get(m) : m));
    out = out
      .replace(/｛/g, "{")
      .replace(/｝/g, "}")
      .replace(new RegExp(`([${CJK}])[ \\t]+`, "g"), "$1")
      .replace(new RegExp(`[ \\t]+(?=[${CJK}])`, "g"), "")
      .replace(new RegExp(`([${CJK}}])\\s*:`, "g"), "$1：")
      .replace(new RegExp(`([${CJK}])\\s*,\\s*`, "g"), "$1，")
      .replace(new RegExp(`([${CJK}])\\s*;\\s*`, "g"), "$1；")
      .replace(new RegExp(`([${CJK}])\\.(?=\\s|$)`, "gm"), "$1。")
      .replace(/\(\s*/g, "（")
      .replace(/\s*\)/g, "）");
    return out.split("\n").map(dashes).join("\n").trim();
  }

  return { parseGlossary, lookup, preSubstitute, splitReminder, scriptOnly, typeLine, postFix };
});
