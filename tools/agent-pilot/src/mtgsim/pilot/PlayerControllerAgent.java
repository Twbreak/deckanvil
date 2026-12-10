package mtgsim.pilot;

import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import forge.LobbyPlayer;
import forge.ai.AiPlayDecision;
import forge.ai.ComputerUtilAbility;
import forge.ai.ComputerUtilCard;
import forge.ai.ComputerUtilCost;
import forge.ai.PlayerControllerAi;
import forge.game.Game;
import forge.game.GameEntity;
import forge.game.GameObject;
import forge.game.ability.ApiType;
import forge.game.card.Card;
import forge.game.card.CardCollection;
import forge.game.card.CardCollectionView;
import forge.game.combat.Combat;
import forge.game.combat.CombatUtil;
import forge.game.phase.PhaseHandler;
import forge.game.phase.PhaseType;
import forge.game.player.Player;
import forge.game.spellability.SpellAbility;
import forge.game.spellability.SpellAbilityStackInstance;
import forge.game.spellability.TargetRestrictions;
import forge.game.zone.ZoneType;

import java.util.ArrayList;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.function.Function;

/**
 * LLM 駕駛的控制器：調度、主要動作（含目標）、攻擊、阻擋交給外部 agent，其餘全部沿用 Forge AI。
 * agent 的回答一律在這裡重新驗證；無效就重問一次，再無效就交給 super（Forge AI）。
 */
public class PlayerControllerAgent extends PlayerControllerAi {
    private static final int MAX_ATTEMPTS = 2;
    /** 同一個優先權窗口最多問幾次，避免無限迴圈。 */
    private static final int MAX_PER_WINDOW = 15;

    private final Bridge bridge;
    private final List<Player> seats;
    private StateBuilder sb;

    private String windowKey = "";
    private int windowCount = 0;
    private String lastFailure = null;

    public PlayerControllerAgent(Game game, Player p, LobbyPlayer lp, Bridge bridge, List<Player> seats) {
        super(game, p, lp);
        this.bridge = bridge;
        this.seats = seats;
    }

    private boolean active() {
        return bridge != null && !getGame().isSimulationCopy();
    }

    private StateBuilder sb() {
        if (sb == null) {
            sb = new StateBuilder(getGame(), getPlayer(), seats);
        }
        return sb;
    }

    // ------------------------------------------------------------------ 共用：問 agent、驗證、重問、退回

    /**
     * 送出決策請求。apply 驗證並套用回答：成功回傳 null，失敗回傳錯誤訊息（且不得留下半套的狀態）。
     * 回傳 true 代表 agent 的決策已套用；false 代表要交給 Forge AI。
     */
    private boolean ask(String kind, JsonObject payload, Function<JsonObject, String> apply) {
        int id = bridge.nextId();
        String error = null;
        JsonObject previous = null;
        for (int attempt = 1; attempt <= MAX_ATTEMPTS; attempt++) {
            StateBuilder s = sb();
            s.begin();
            JsonObject req = payload.deepCopy();
            req.addProperty("type", "decide");
            req.addProperty("id", id);
            req.addProperty("kind", kind);
            req.addProperty("seat", seats.indexOf(getPlayer()));
            req.addProperty("attempt", attempt);
            req.addProperty("log_index", s.logSize());
            req.add("state", s.state());
            JsonArray recent = s.recent();
            if (lastFailure != null) {
                recent.add("（系統）" + lastFailure);
                lastFailure = null;
            }
            req.add("recent", recent);
            if (error != null) {
                req.addProperty("error", error);
                req.add("previous", previous);
            }
            req.add("card_texts", s.cardTexts());

            JsonObject ans = bridge.request(req);
            if (ans == null) {
                outcome(id, "delegated", "bridge 斷線");
                return false;
            }
            if (ans.has("delegate") && ans.get("delegate").getAsBoolean()) {
                outcome(id, "delegated", ans.has("reason") ? ans.get("reason").getAsString() : null);
                return false;
            }
            String err;
            try {
                err = apply.apply(ans);
            } catch (RuntimeException e) {
                err = "回答格式錯誤：" + e.getMessage();
            }
            if (err == null) {
                outcome(id, "ok", null);
                return true;
            }
            error = err;
            previous = ans;
            outcome(id, attempt < MAX_ATTEMPTS ? "retry" : "fallback", err);
        }
        return false;
    }

    private void outcome(int id, String status, String error) {
        JsonObject o = new JsonObject();
        o.addProperty("type", "outcome");
        o.addProperty("id", id);
        o.addProperty("status", status);
        if (error != null) {
            o.addProperty("error", error);
        }
        bridge.send(o);
    }

    private static JsonArray arr(JsonObject o, String key) {
        JsonElement e = o.get(key);
        if (e == null || e.isJsonNull()) {
            return new JsonArray();
        }
        if (!e.isJsonArray()) {
            throw new IllegalArgumentException(key + " 必須是陣列");
        }
        return e.getAsJsonArray();
    }

    private JsonObject cardBrief(Card c) {
        sb().noteText(c);
        JsonObject m = new JsonObject();
        m.addProperty("id", c.getId());
        m.addProperty("name", c.getName());
        if (c.isCreature()) {
            m.addProperty("pt", c.getNetPower() + "/" + c.getNetToughness());
        }
        return m;
    }

    // ------------------------------------------------------------------ 調度

    @Override
    public boolean mulliganKeepHand(Player firstPlayer, int cardsToReturn) {
        if (!active()) {
            return super.mulliganKeepHand(firstPlayer, cardsToReturn);
        }
        JsonObject p = new JsonObject();
        p.addProperty("on_play", firstPlayer == getPlayer());
        p.addProperty("cards_to_bottom_if_keep", cardsToReturn);
        JsonArray hand = new JsonArray();
        for (Card c : getPlayer().getCardsIn(ZoneType.Hand)) {
            hand.add(cardBrief(c));
        }
        p.add("hand", hand);
        final boolean[] keep = {true};
        boolean ok = ask("mulligan", p, ans -> {
            if (!ans.has("keep") || !ans.get("keep").isJsonPrimitive()) {
                return "需要 keep: true 或 false";
            }
            keep[0] = ans.get("keep").getAsBoolean();
            return null;
        });
        return ok ? keep[0] : super.mulliganKeepHand(firstPlayer, cardsToReturn);
    }

    @Override
    public CardCollectionView tuckCardsViaMulligan(CardCollectionView hand, int cardsToReturn) {
        if (!active() || cardsToReturn <= 0) {
            return super.tuckCardsViaMulligan(hand, cardsToReturn);
        }
        JsonObject p = new JsonObject();
        p.addProperty("count", cardsToReturn);
        JsonArray h = new JsonArray();
        Map<Integer, Card> byId = new LinkedHashMap<>();
        for (Card c : hand) {
            h.add(cardBrief(c));
            byId.put(c.getId(), c);
        }
        p.add("hand", h);
        CardCollection chosen = new CardCollection();
        boolean ok = ask("tuck", p, ans -> {
            chosen.clear();
            for (JsonElement e : arr(ans, "cards")) {
                Card c = byId.get(e.getAsInt());
                if (c == null) {
                    return "卡牌 " + e + " 不在手上";
                }
                if (!chosen.contains(c)) {
                    chosen.add(c);
                }
            }
            if (chosen.size() != cardsToReturn) {
                return "必須剛好選 " + cardsToReturn + " 張，選了 " + chosen.size() + " 張";
            }
            return null;
        });
        return ok ? chosen : super.tuckCardsViaMulligan(hand, cardsToReturn);
    }

    // ------------------------------------------------------------------ 主要動作

    /** 這個時點要不要問 agent（見 docs/agent-pilot.md 第 4 節）。 */
    private boolean isStopPoint() {
        Game game = getGame();
        PhaseHandler ph = game.getPhaseHandler();
        PhaseType phase = ph.getPhase();
        Player me = getPlayer();
        if (!game.getStack().isEmpty()) {
            SpellAbilityStackInstance top = game.getStack().peek();
            return top.getActivatingPlayer() != me; // 只在對手的東西上堆疊時回應
        }
        if (phase == null) {
            return false;
        }
        if (ph.isPlayerTurn(me)) {
            return phase == PhaseType.MAIN1 || phase == PhaseType.MAIN2
                    || (phase == PhaseType.COMBAT_DECLARE_BLOCKERS && ph.inCombat());
        }
        return (phase == PhaseType.COMBAT_DECLARE_BLOCKERS && ph.inCombat()) || phase == PhaseType.END_OF_TURN;
    }

    /** 目前所有合法的非法術力動作（照 forge.ai.simulation.SpellAbilityPicker 的列法，但不問 AI 想不想打）。 */
    private List<SpellAbility> legalActions() {
        Game game = getGame();
        Player me = getPlayer();
        CardCollection cards = ComputerUtilCard.dedupeCards(ComputerUtilAbility.getAvailableCards(game, me));
        List<SpellAbility> all = ComputerUtilAbility.getSpellAbilities(cards, me);
        List<SpellAbility> cands = ComputerUtilAbility.getOriginalAndAltCostAbilities(all, me);
        List<SpellAbility> out = new ArrayList<>();
        for (SpellAbility sa : cands) {
            if (sa.isManaAbility()) {
                continue;
            }
            try {
                sa.setActivatingPlayer(me);
                if (!sa.checkRestrictions(sa.getHostCard(), me)) {
                    continue;
                }
                if (sa.isLandAbility()) {
                    if (sa.canPlay()) {
                        out.add(sa);
                    }
                    continue;
                }
                if (!sa.isLegalAfterStack() || !sa.canPlay()) {
                    continue;
                }
                if (!ComputerUtilCost.canPayCost(sa, me, false)) {
                    continue;
                }
                if (!ComputerUtilAbility.isFullyTargetable(sa)) {
                    continue;
                }
                if (getAi().hasFailedToCast(sa)) {
                    continue;
                }
                out.add(sa);
            } catch (RuntimeException e) {
                // 個別異能檢查出錯就略過，不影響其他動作
            }
        }
        return out;
    }

    private static List<SpellAbility> targetSlots(SpellAbility sa) {
        List<SpellAbility> slots = new ArrayList<>();
        for (SpellAbility s = sa; s != null; s = s.getSubAbility()) {
            if (s.usesTargeting()) {
                slots.add(s);
            }
        }
        return slots;
    }

    /** 目標或費用細節太複雜，交給 Forge AI 決定（LLM 只決定要不要打這張）。 */
    private static boolean needsForgeDetails(SpellAbility sa) {
        if (sa.getApi() == ApiType.Charm) {
            return true;
        }
        if (sa.getPayCosts() != null && sa.getPayCosts().hasXInAnyCostPart()) {
            return true;
        }
        List<SpellAbility> slots = targetSlots(sa);
        if (slots.size() > 3) {
            return true;
        }
        for (SpellAbility s : slots) {
            TargetRestrictions tr = s.getTargetRestrictions();
            if (tr == null || s.isDividedAsYouChoose() || tr.isRandomTarget() || s.getTargetingPlayer() != null) {
                return true;
            }
            List<ZoneType> zones = tr.getZone();
            if (zones != null && zones.contains(ZoneType.Stack)) {
                return true;
            }
        }
        return false;
    }

    private String describe(SpellAbility sa) {
        String s = sa.toString();
        return s == null ? "" : s.replace("\\n", " ").trim();
    }

    private String kindOf(SpellAbility sa) {
        if (sa.isLandAbility()) {
            return "land";
        }
        return sa.isSpell() ? "spell" : "ability";
    }

    private JsonObject entityRef(GameEntity e) {
        JsonObject m = new JsonObject();
        if (e instanceof Player p) {
            m.addProperty("ref", sb().ref(p));
            m.addProperty("text", (p == getPlayer() ? "你自己" : "對手") + "（" + p.getName() + "，生命 " + p.getLife() + "）");
        } else if (e instanceof Card c) {
            m.addProperty("ref", c.getId());
            sb().noteText(c);
            String txt = c.getName();
            if (c.isCreature()) {
                txt += " " + c.getNetPower() + "/" + c.getNetToughness();
            }
            txt += "（" + (c.getController() == getPlayer() ? "你的" : "對手的") + "，"
                    + (c.getZone() == null ? "?" : c.getZone().getZoneType().name()) + "）";
            m.addProperty("text", txt);
        } else {
            m.addProperty("ref", String.valueOf(e));
            m.addProperty("text", String.valueOf(e));
        }
        return m;
    }

    private GameObject resolveRef(JsonElement ref) {
        if (ref == null || ref.isJsonNull()) {
            return null;
        }
        if (ref.isJsonPrimitive() && ref.getAsJsonPrimitive().isNumber()) {
            return findCard(ref.getAsInt());
        }
        String s = ref.getAsString();
        Player p = sb().playerByRef(s);
        if (p != null) {
            return p;
        }
        try {
            return findCard(Integer.parseInt(s));
        } catch (NumberFormatException e) {
            return null;
        }
    }

    private Card findCard(int id) {
        for (Card c : getGame().getCardsInGame()) {
            if (c.getId() == id) {
                return c;
            }
        }
        return null;
    }

    @Override
    public List<SpellAbility> chooseSpellAbilityToPlay() {
        if (!active()) {
            return super.chooseSpellAbilityToPlay();
        }
        List<SpellAbility> legal = legalActions();
        if (legal.isEmpty() || !isStopPoint()) {
            return null; // 沒事可做，或不是停點：讓過
        }
        PhaseHandler ph = getGame().getPhaseHandler();
        String key = ph.getTurn() + ":" + ph.getPhase() + ":" + getGame().getStack().size();
        if (!key.equals(windowKey)) {
            windowKey = key;
            windowCount = 0;
        }
        if (++windowCount > MAX_PER_WINDOW) {
            return super.chooseSpellAbilityToPlay();
        }

        JsonObject p = new JsonObject();
        JsonArray actions = new JsonArray();
        JsonObject pass = new JsonObject();
        pass.addProperty("id", "pass");
        pass.addProperty("kind", "pass");
        pass.addProperty("text", getGame().getStack().isEmpty() ? "讓過（進入下一個步驟）" : "讓過（讓堆疊結算）");
        actions.add(pass);
        Map<String, SpellAbility> byId = new LinkedHashMap<>();
        Map<String, List<SpellAbility>> slotsById = new LinkedHashMap<>();
        Map<String, List<Set<GameObject>>> candById = new LinkedHashMap<>();
        int n = 1;
        for (SpellAbility sa : legal) {
            String id = "a" + n++;
            byId.put(id, sa);
            sb().noteText(sa);
            JsonObject a = new JsonObject();
            a.addProperty("id", id);
            a.addProperty("kind", kindOf(sa));
            Card host = sa.getHostCard();
            a.addProperty("card", host.getId());
            a.addProperty("name", host.getName());
            a.addProperty("from", host.getZone() == null ? "?" : host.getZone().getZoneType().name());
            a.addProperty("text", describe(sa));
            if (sa.getPayCosts() != null && !sa.isLandAbility()) {
                a.addProperty("cost", sa.getPayCosts().toSimpleString());
            }
            boolean forgeDetails = needsForgeDetails(sa);
            if (forgeDetails) {
                a.addProperty("forge_decides_details", true);
            } else {
                List<SpellAbility> slots = targetSlots(sa);
                if (!slots.isEmpty()) {
                    JsonArray ts = new JsonArray();
                    List<Set<GameObject>> cands = new ArrayList<>();
                    for (int i = 0; i < slots.size(); i++) {
                        SpellAbility s = slots.get(i);
                        TargetRestrictions tr = s.getTargetRestrictions();
                        JsonObject slot = new JsonObject();
                        slot.addProperty("slot", i);
                        slot.addProperty("min", tr.getMinTargets(host, s));
                        slot.addProperty("max", tr.getMaxTargets(host, s));
                        String d = s.getDescription();
                        if (d != null && !d.isBlank()) {
                            slot.addProperty("for", d.trim());
                        }
                        JsonArray c = new JsonArray();
                        Set<GameObject> set = new HashSet<>();
                        for (GameEntity e : tr.getAllCandidates(s, false)) {
                            if (s.canTarget(e)) {
                                c.add(entityRef(e));
                                set.add(e);
                            }
                        }
                        slot.add("candidates", c);
                        ts.add(slot);
                        cands.add(set);
                    }
                    a.add("targets", ts);
                    slotsById.put(id, slots);
                    candById.put(id, cands);
                }
            }
            actions.add(a);
        }
        p.add("actions", actions);

        final SpellAbility[] chosen = {null};
        final boolean[] passed = {false};
        boolean ok = ask("priority", p, ans -> {
            String id = ans.has("action") ? ans.get("action").getAsString() : null;
            if (id == null) {
                return "缺少 action";
            }
            if (id.equals("pass")) {
                passed[0] = true;
                return null;
            }
            SpellAbility sa = byId.get(id);
            if (sa == null) {
                return "沒有這個動作 id：" + id;
            }
            if (sa.isLandAbility()) {
                chosen[0] = sa;
                return null;
            }
            if (needsForgeDetails(sa)) {
                AiPlayDecision d = getAi().canPlaySa(sa); // 會順便填 X 值、模式、目標
                if (d != AiPlayDecision.WillPlay) {
                    sa.resetTargets();
                    return "這個動作的細節（X 值、模式或目標）由 Forge 決定，但 Forge 判斷現在無法執行：" + d;
                }
                chosen[0] = sa;
                return null;
            }
            List<SpellAbility> slots = slotsById.getOrDefault(id, List.of());
            if (slots.isEmpty()) {
                chosen[0] = sa;
                return null;
            }
            JsonArray tg = arr(ans, "targets");
            if (tg.size() != slots.size()) {
                return "這個動作有 " + slots.size() + " 組目標，targets 必須是 " + slots.size() + " 個陣列";
            }
            List<Set<GameObject>> cands = candById.get(id);
            String err = null;
            for (int i = 0; i < slots.size() && err == null; i++) {
                SpellAbility s = slots.get(i);
                s.resetTargets();
                JsonElement group = tg.get(i);
                JsonArray refs = group.isJsonArray() ? group.getAsJsonArray() : new JsonArray();
                if (!group.isJsonArray()) {
                    refs.add(group);
                }
                for (JsonElement r : refs) {
                    GameObject o = resolveRef(r);
                    if (o == null || !cands.get(i).contains(o)) {
                        err = "第 " + i + " 組目標 " + r + " 不在候選清單裡";
                        break;
                    }
                    s.getTargets().add(o);
                }
                if (err == null && !s.isTargetNumberValid()) {
                    err = "第 " + i + " 組目標數量不對";
                }
            }
            if (err == null && !getGame().getStack().hasLegalTargeting(sa)) {
                err = "這組目標不合法";
            }
            if (err != null) {
                for (SpellAbility s : slots) {
                    s.resetTargets();
                }
                return err;
            }
            chosen[0] = sa;
            return null;
        });
        if (!ok) {
            return super.chooseSpellAbilityToPlay();
        }
        if (passed[0] || chosen[0] == null) {
            return null;
        }
        List<SpellAbility> out = new ArrayList<>();
        out.add(chosen[0]);
        return out;
    }

    @Override
    public boolean playChosenSpellAbility(SpellAbility sa) {
        if (!active()) {
            return super.playChosenSpellAbility(sa);
        }
        int before = getGame().getStack().size();
        Card host = sa.getHostCard();
        ZoneType zoneBefore = host.getZone() == null ? null : host.getZone().getZoneType();
        boolean r = super.playChosenSpellAbility(sa);
        ZoneType zoneAfter = host.getZone() == null ? null : host.getZone().getZoneType();
        if (!sa.isLandAbility() && getGame().getStack().size() == before && zoneBefore == zoneAfter
                && getAi().hasFailedToCast(sa)) {
            lastFailure = "上一個動作（" + describe(sa) + "）沒有成功執行，Forge 已退回費用";
        }
        return r;
    }

    // ------------------------------------------------------------------ 戰鬥

    @Override
    public void declareAttackers(Player attacker, Combat combat) {
        if (!active() || attacker != getPlayer()) {
            super.declareAttackers(attacker, combat);
            return;
        }
        List<GameEntity> defenders = new ArrayList<>(combat.getDefenders());
        JsonArray opts = new JsonArray();
        Map<Integer, Card> byId = new LinkedHashMap<>();
        Map<Integer, Set<GameEntity>> allowed = new LinkedHashMap<>();
        for (Card c : attacker.getCreaturesInPlay()) {
            if (!CombatUtil.canAttack(c)) {
                continue;
            }
            Set<GameEntity> ok = new HashSet<>();
            JsonArray defs = new JsonArray();
            for (GameEntity d : defenders) {
                if (CombatUtil.canAttack(c, d)) {
                    ok.add(d);
                    defs.add(entityRef(d).get("ref"));
                }
            }
            if (ok.isEmpty()) {
                continue;
            }
            JsonObject o = cardBrief(c);
            o.add("can_attack", defs);
            opts.add(o);
            byId.put(c.getId(), c);
            allowed.put(c.getId(), ok);
        }
        if (byId.isEmpty()) {
            super.declareAttackers(attacker, combat);
            return;
        }
        JsonObject p = new JsonObject();
        p.add("attackers", opts);
        JsonArray defs = new JsonArray();
        for (GameEntity d : defenders) {
            defs.add(entityRef(d));
        }
        p.add("defenders", defs);
        boolean ok = ask("attack", p, ans -> {
            for (JsonElement e : arr(ans, "attacks")) {
                JsonObject a = e.getAsJsonObject();
                Card c = byId.get(a.get("attacker").getAsInt());
                if (c == null) {
                    combat.clearAttackers();
                    return "生物 " + a.get("attacker") + " 不能攻擊";
                }
                GameObject d = a.has("defender") ? resolveRef(a.get("defender")) : null;
                if (d == null && allowed.get(c.getId()).size() == 1) {
                    d = allowed.get(c.getId()).iterator().next();
                }
                if (!(d instanceof GameEntity de) || !allowed.get(c.getId()).contains(de)) {
                    combat.clearAttackers();
                    return c.getName() + " 不能攻擊 " + a.get("defender");
                }
                if (!combat.isAttacking(c)) {
                    combat.addAttacker(c, de);
                }
            }
            if (!CombatUtil.validateAttackers(combat)) {
                combat.clearAttackers();
                return "攻擊宣告不符合規則（例如有生物必須攻擊、或攻擊需要額外條件）";
            }
            return null;
        });
        if (!ok) {
            combat.clearAttackers();
            super.declareAttackers(attacker, combat);
        }
    }

    @Override
    public void declareBlockers(Player defender, Combat combat) {
        if (!active() || defender != getPlayer()) {
            super.declareBlockers(defender, combat);
            return;
        }
        List<Card> attackers = new ArrayList<>();
        for (Card a : combat.getAttackers()) {
            if (combat.getDefenderPlayerByAttacker(a) == defender
                    || (combat.getDefenderByAttacker(a) instanceof Card dc && dc.getController() == defender)) {
                attackers.add(a);
            }
        }
        Map<Integer, Card> blockerById = new LinkedHashMap<>();
        Map<Integer, Card> attackerById = new LinkedHashMap<>();
        JsonArray bl = new JsonArray();
        for (Card b : defender.getCreaturesInPlay()) {
            if (!CombatUtil.canBlock(b, combat)) {
                continue;
            }
            JsonArray can = new JsonArray();
            for (Card a : attackers) {
                if (CombatUtil.canBlock(a, b, combat)) {
                    can.add(a.getId());
                }
            }
            if (can.isEmpty()) {
                continue;
            }
            JsonObject o = cardBrief(b);
            o.add("can_block", can);
            bl.add(o);
            blockerById.put(b.getId(), b);
        }
        if (attackers.isEmpty() || blockerById.isEmpty()) {
            super.declareBlockers(defender, combat);
            return;
        }
        JsonArray at = new JsonArray();
        for (Card a : attackers) {
            JsonObject o = cardBrief(a);
            GameEntity d = combat.getDefenderByAttacker(a);
            o.add("attacking", entityRef(d).get("ref"));
            at.add(o);
            attackerById.put(a.getId(), a);
        }
        JsonObject p = new JsonObject();
        p.add("attackers", at);
        p.add("blockers", bl);
        Runnable undo = () -> {
            for (Card b : new ArrayList<>(combat.getAllBlockers())) {
                if (b.getController() == defender) {
                    combat.undoBlockingAssignment(b);
                }
            }
        };
        boolean ok = ask("block", p, ans -> {
            for (JsonElement e : arr(ans, "blocks")) {
                JsonObject o = e.getAsJsonObject();
                Card b = blockerById.get(o.get("blocker").getAsInt());
                Card a = attackerById.get(o.get("attacker").getAsInt());
                if (b == null || a == null) {
                    undo.run();
                    return "阻擋 " + o + " 裡的生物不在清單裡";
                }
                if (!CombatUtil.canBlock(a, b, combat)) {
                    undo.run();
                    return b.getName() + " 不能阻擋 " + a.getName();
                }
                combat.addBlocker(a, b);
            }
            String err = CombatUtil.validateBlocks(combat, defender);
            if (err != null) {
                undo.run();
                return "阻擋不合法：" + err;
            }
            return null;
        });
        if (!ok) {
            undo.run();
            super.declareBlockers(defender, combat);
        }
    }
}
