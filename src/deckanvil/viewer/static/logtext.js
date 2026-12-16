// 把 Forge 的英文 log 翻成台灣用語的短句；看不懂的就原樣顯示。卡名維持英文。
"use strict";

const PHASE_ZH = {
  UNTAP: "重置步驟",
  UPKEEP: "維持步驟",
  DRAW: "抽牌步驟",
  MAIN1: "戰鬥前主階段",
  COMBAT_BEGIN: "戰鬥開始步驟",
  COMBAT_DECLARE_ATTACKERS: "宣告攻擊者步驟",
  COMBAT_DECLARE_BLOCKERS: "宣告阻擋者步驟",
  COMBAT_FIRST_STRIKE_DAMAGE: "先攻傷害步驟",
  COMBAT_DAMAGE: "戰鬥傷害步驟",
  COMBAT_END: "戰鬥結束步驟",
  MAIN2: "戰鬥後主階段",
  END_OF_TURN: "結束步驟",
  CLEANUP: "清除步驟",
};

const PHASE_TEXT = {
  "Untap step": "UNTAP",
  "Upkeep step": "UPKEEP",
  "Draw step": "DRAW",
  "Main phase, precombat": "MAIN1",
  "Beginning of Combat Step": "COMBAT_BEGIN",
  "Declare Attackers Step": "COMBAT_DECLARE_ATTACKERS",
  "Declare Blockers Step": "COMBAT_DECLARE_BLOCKERS",
  "First Strike Damage Step": "COMBAT_FIRST_STRIKE_DAMAGE",
  "Combat Damage Step": "COMBAT_DAMAGE",
  "End of Combat Step": "COMBAT_END",
  "Main phase, postcombat": "MAIN2",
  "End step": "END_OF_TURN",
  "Cleanup step": "CLEANUP",
};

const KIND_ZH = {
  TURN: "回合",
  PHASE: "階段",
  LAND: "地",
  MANA: "法術力",
  STACK_ADD: "堆疊",
  STACK_RESOLVE: "結算",
  COMBAT: "戰鬥",
  DAMAGE: "傷害",
  LIFE: "生命",
  ZONE_CHANGE: "換區",
  DISCARD: "棄牌",
  MULLIGAN: "調度",
  EFFECT_REPLACED: "取代",
  GAME_OUTCOME: "結果",
  MATCH_RESULTS: "結果",
  PLAYER_CONTROL: "控制",
  INFORMATION: "資訊",
};

const ZONE_ZH = { Battlefield: "戰場", Graveyard: "墳墓場", Exile: "放逐區", Hand: "手牌", Library: "牌庫", Stack: "堆疊", Command: "指揮區" };

function stripIds(s) {
  return s.replace(/ \((\d+)\)/g, "");
}

// players: [{name: "Ai(1)-..."}]；把玩家全名換成「我方／對手」
function translateLog(kind, text, players) {
  const labels = ["我方", "對手"];
  let t = text;
  players.forEach((p, i) => {
    t = t.split(p.name).join(labels[i] || p.name);
  });
  // 同時造成的傷害、同時宣告的阻擋寫在同一筆，一行一件
  if ((kind === "DAMAGE" || kind === "COMBAT") && t.includes("\n")) return t.split("\n").map((x) => translateLog(kind, x, players)).join("\n");
  let m;
  switch (kind) {
    case "TURN":
      if ((m = t.match(/^Turn (\d+) \((.+)\)$/))) return `第 ${m[1]} 回合（${m[2]}）`;
      break;
    case "PHASE":
      // 名字以 s 結尾時 Forge 只寫撇號：「…Towns' Untap step」
      if ((m = t.match(/^(.+?)'s? (.+)$/)) && PHASE_TEXT[m[2]]) return `${m[1]} ${PHASE_ZH[PHASE_TEXT[m[2]]]}`;
      break;
    case "LAND":
      if ((m = t.match(/^(.+?) played (.+)$/))) return `${m[1]} 使用地 ${stripIds(m[2])}`;
      break;
    case "MANA":
      if ((m = t.match(/^(.+?) \(\d+\) - \{T\}: Add (.+?)\.?$/))) return `橫置 ${m[1]}，產生 ${m[2].replace(/ or /g, " 或 ")}`;
      break;
    case "STACK_ADD":
      if ((m = t.match(/^(我方|對手) (cast|triggered|activated) (.+?)(?: targeting \[(.+)\])?$/))) {
        const verb = { cast: "施放", triggered: "觸發", activated: "起動" }[m[2]];
        return `${m[1]} ${verb} ${m[3]}` + (m[4] ? `，目標 ${stripIds(m[4])}` : "");
      }
      break;
    case "STACK_RESOLVE":
      return "結算：" + stripIds(t);
    case "LIFE":
      if ((m = t.match(/^Life: (.+) (-?\d+) > (-?\d+)$/))) return `${m[1]} 生命 ${m[2]} → ${m[3]}`;
      break;
    case "DAMAGE":
      if ((m = t.match(/^(.+?) deals (\d+) (combat |non-combat )?damage(?: \([^)]*\))? to (.+?)\.?$/)))
        return `${stripIds(m[1])} 對 ${stripIds(m[4])} 造成 ${m[2]} 點${m[3] === "combat " ? "戰鬥" : ""}傷害`;
      break;
    case "COMBAT":
      if ((m = t.match(/^(.+?) assigned (.+) to attack (.+?)\.?$/))) return `${m[1]} 宣告 ${stripIds(m[2]).replace(/ and /g, "、")} 攻擊 ${stripIds(m[3])}`;
      if ((m = t.match(/^(.+?) assigned (.+) to block (.+?)\.?$/))) return `${m[1]} 用 ${stripIds(m[2])} 阻擋 ${stripIds(m[3])}`;
      if ((m = t.match(/^(.+?) didn't block (.+?)\.?$/))) return `${m[1]} 沒有阻擋 ${stripIds(m[2])}`;
      break;
    case "ZONE_CHANGE":
      if ((m = t.match(/^(.+) \(\d+\) was put into (\w+) from (\w+)\.?$/)))
        return `${m[1]} 從${ZONE_ZH[m[3]] || m[3]}進入${ZONE_ZH[m[2]] || m[2]}`;
      if ((m = t.match(/^Send countered spell to (\w+)$/))) return `被反擊的咒語進入${ZONE_ZH[m[1]] || m[1]}`;
      break;
    case "DISCARD":
      if ((m = t.match(/^(.+?) discards (.+?)\.?$/))) return `${m[1]} 棄掉 ${stripIds(m[2])}`;
      break;
    case "MULLIGAN":
      if ((m = t.match(/^(.+?) has kept a hand of (\d+) cards$/))) return `${m[1]} 保留 ${m[2]} 張起手`;
      if ((m = t.match(/^(.+?) has mulliganed down to (\d+) cards\.?$/))) return `${m[1]} 調度到 ${m[2]} 張`;
      break;
    case "GAME_OUTCOME":
      if ((m = t.match(/^(.+?) has won because all opponents have lost$/))) return `${m[1]} 獲勝（所有對手都輸了）`;
      if ((m = t.match(/^(.+?) has lost because life total reached 0$/))) return `${m[1]} 落敗（生命歸零）`;
      if ((m = t.match(/^(.+?) has lost trying to draw cards from empty library$/))) return `${m[1]} 落敗（從空牌庫抽牌）`;
      if ((m = t.match(/^Turn (\d+)$/))) return `結束於第 ${m[1]} 回合`;
      break;
  }
  return stripIds(t);
}

// Forge 啟動時印出的已知無害訊息：對打進度 log 預設隱藏
const FORGE_NOISE = [
  /was not assigned to any set/,
  /res\/editions\/ folder\.?\s*$/,
  /^\s*folder\.\s*$/,
  /^Upcoming set .* dated in the future/,
  /^Read cards:/,
  /^Language '.*' loaded/,
  /\(ThreadUtil first call\)/,
  /^Error handling registered!?$/,
  /\[INFO \] GuiBase:/,
  /Did not have activator set in SpellAbility_Condition/,
  /^\s*$/,
];

function isForgeNoise(line) {
  return FORGE_NOISE.some((re) => re.test(line));
}

// 這一步是哪一方做的（seat），給 log 上色用；判斷不出來就回傳目前回合玩家
function stepActor(step, prev, players) {
  const text = step.text || "";
  // 1. 文字裡最先出現的玩家名字（「Ai(1)-… cast …」「Life: Ai(2)-… 20 > 17」）
  let best = null;
  for (const p of players) {
    const at = text.indexOf(p.name);
    if (at >= 0 && (best === null || at < best.at)) best = { at, seat: p.seat };
  }
  if (best) return best.seat;
  const states = [step.state, prev?.state].filter(Boolean);
  // 2. 結算：上一步堆疊裡對應的那一項（沒對到就取最上面）
  if (step.kind === "STACK_RESOLVE" && prev?.state?.stack?.length) {
    const stack = prev.state.stack;
    const hit = [...stack].reverse().find((s) => s.text && (text.includes(s.text) || s.text.includes(text)));
    return (hit || stack[stack.length - 1]).controller;
  }
  // 3. 文字裡的牌：「Name (id)」先用 id 找，再用開頭的牌名找；牌在哪一側就是哪一方
  const ids = [...text.matchAll(/\((\d+)\)/g)].map((m) => Number(m[1]));
  const where = (match) => {
    for (const st of states) {
      for (const s of st.stack || []) if (match({ id: s.source, name: s.name })) return s.controller;
      for (const p of st.players || []) {
        for (const zone of Object.values(p.zones || {})) if ((zone || []).some(match)) return p.seat;
      }
    }
    return null;
  };
  for (const id of ids) {
    const seat = where((c) => c.id === id);
    if (seat !== null) return seat;
  }
  const seat = where((c) => c.name && text.startsWith(c.name));
  if (seat !== null) return seat;
  return step.state?.active ?? null;
}

window.LogText = { translateLog, isForgeNoise, stepActor, PHASE_ZH, KIND_ZH };
