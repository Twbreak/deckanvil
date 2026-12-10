"""機翻詞彙表（viewer/static/glossary.js）：用 node 跑，沒有 node 就略過。"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

GLOSSARY_JS = Path(__file__).parent.parent / "src" / "deckanvil" / "viewer" / "static" / "glossary.js"
DEFAULT_TXT = GLOSSARY_JS.with_name("glossary-zht.txt")

NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="需要 node 才能測 glossary.js")

GLOSSARY = """
# 註解
Flying = 飛行
Vigilance = 警戒
Haste = 敏捷
First strike = 先攻
Strike = 打擊
draw a card = 抽一張牌
Creature = 生物
Legendary = 傳奇
Human = 人類
Monk = 修行僧
Time Lord = 時間領主
Elf = 妖精
Elves = 妖精
graveyard = 墳墓場
mana = 魔法力
Equip = 佩帶
spell = 咒語
phase = 階段
抓一張 => 抽一張
法術 => 咒語
法力 => 魔法力
結束階段 => 結束步驟
"""


def run_js(script: str) -> dict:
    code = f"const G = require({json.dumps(str(GLOSSARY_JS))});\nconst gl = G.parseGlossary({json.dumps(GLOSSARY)});\n" \
           f"const out = {{}};\n{script}\nprocess.stdout.write(JSON.stringify(out));"
    r = subprocess.run([NODE, "-e", code], capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def test_parse_and_lookup():
    out = run_js("""
out.terms = gl.terms.length; out.fixes = gl.fixes.length;
out.first = gl.terms[0].en;
out.lookup = [G.lookup('flying', gl), G.lookup('Creatures', gl), G.lookup('Elves', gl), G.lookup('nope', gl)];
""")
    assert out["terms"] == 18 and out["fixes"] == 4
    assert out["first"] == "draw a card"  # 字數多的排前面
    assert out["lookup"] == ["飛行", "生物", "妖精", None]


def test_pre_substitute_whole_words_longest_first():
    out = run_js("""
out.a = G.preSubstitute('First strike. When this creature enters, draw a card.', gl);
out.b = G.preSubstitute("Return target creature card from your graveyard. Exile all creatures.", gl);
out.c = G.preSubstitute("Strikes and Strikeforce", gl);
out.d = G.preSubstitute("the creature's power", gl);
""")
    assert out["a"] == "先攻. When this 生物 enters, 抽一張牌."
    assert out["b"] == "Return target 生物 card from your 墳墓場. Exile all 生物."
    assert out["c"] == "打擊 and Strikeforce"  # 整字比對
    assert out["d"] == "the 生物的 power"


def test_script_only_keyword_lines():
    out = run_js("""
out.a = G.scriptOnly('Flying, vigilance', gl);
out.b = G.scriptOnly('Haste', gl);
out.c = G.scriptOnly('Equip {2}', gl);
out.d = G.scriptOnly('Flying, trample', gl);
out.e = G.splitReminder('Haste (This creature can attack right away.)');
""")
    assert out["a"] == "飛行，警戒" and out["b"] == "敏捷" and out["c"] == "佩帶{2}"
    assert out["d"] is None  # 有一個不在詞彙表就要機翻
    assert out["e"] == {"body": "Haste", "reminders": ["This creature can attack right away."]}


def test_type_line():
    out = run_js("""
out.a = G.typeLine('Legendary Creature — Human Monk', gl);
out.b = G.typeLine('Creature — Time Lord Elf', gl);
out.c = G.typeLine('Creature — Human Wizard // Creature — Human Insect', gl);
""")
    assert out["a"] == {"zh": "傳奇生物 ～人類／修行僧", "unknown": []}
    assert out["b"]["zh"] == "生物 ～時間領主／妖精"
    assert out["c"] == {"zh": "生物 ～人類／Wizard // 生物 ～人類／Insect", "unknown": ["Wizard", "Insect"]}


def test_post_fix_protects_glossary_terms():
    out = run_js("""
out.a = G.postFix('你抽一張牌，然後支付 2 點法力。', gl);
out.b = G.postFix('使用魔法力施放此法術。', gl);
out.c = G.postFix('｛T｝: 加 {G} 。', gl);
out.d = G.postFix('生物 得 +1/+1 直到回合結束.', gl);
out.e = G.postFix('在結束階段，抓一張牌。你的階段。', gl);
""")
    assert out["a"] == "你抽一張牌，然後支付2點魔法力。"
    assert out["b"] == "使用魔法力施放此咒語。"  # 已經正確的「魔法力」不會變成「魔魔法力」
    assert out["c"] == "{T}：加{G}。"
    assert out["d"] == "生物得+1/+1直到回合結束。"
    # 「錯」裡含有譯名（階段）也照樣修正；單獨出現的譯名不動
    assert out["e"] == "在結束步驟，抽一張牌。你的階段。"


def test_post_fix_dashes():
    out = run_js("""
out.a = G.postFix('守護 — 支付 3 點生命。', gl);
out.b = G.postFix('選擇一項 —', gl);
out.c = G.postFix('I — 派出一個衍生物。', gl);
out.d = G.postFix('I, II — 抽一張牌。', gl);
""")
    assert out["a"] == "守護～支付3點生命。"
    assert out["b"] == "選擇一項～"
    assert out["c"] == "I — 派出一個衍生物。"  # 傳紀章節保留
    assert out["d"] == "I, II — 抽一張牌。"


def test_default_glossary_parses():
    if not DEFAULT_TXT.exists():
        pytest.skip("還沒有預設詞彙表")
    # 詞彙表太長，塞進 node -e 會超過 Windows 命令列長度上限，改由 node 自己讀檔
    code = f"const G = require({json.dumps(str(GLOSSARY_JS))});\n" \
           f"const gl = G.parseGlossary(require('fs').readFileSync({json.dumps(str(DEFAULT_TXT))}, 'utf8'));\n" \
           "process.stdout.write(JSON.stringify({terms: gl.terms.length, flying: G.lookup('Flying', gl), " \
           "creature: G.lookup('Creature', gl), line: G.scriptOnly('Flying, vigilance', gl), " \
           "draw: G.preSubstitute('draw a card', gl), type: G.typeLine('Basic Snow Land — Forest', gl).zh, " \
           "fix: G.postFix('將它放進你的墓地，然後支付法力。使用魔法力。', gl)}));"
    r = subprocess.run([NODE, "-e", code], capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    assert out["terms"] > 100 and out["flying"] == "飛行" and out["creature"] == "生物"
    assert out["line"] == "飛行，警戒"
    assert out["draw"] == "抽一張牌"  # 官方是「抽」，不是「抓」
    assert out["type"] == "雪境基本地 ～樹林"  # 多字詞條優先，語序照官方
    assert out["fix"] == "將它放進你的墳墓場，然後支付魔法力。使用魔法力。"
