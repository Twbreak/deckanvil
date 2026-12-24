package deckanvil.pilot;

import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import forge.LobbyPlayer;
import forge.card.ColorSet;
import forge.card.MagicColor;
import forge.card.mana.ManaCost;
import forge.card.mana.ManaCostShard;
import forge.ai.AiController;
import forge.ai.AiCostDecision;
import forge.ai.AiPlayDecision;
import forge.ai.ComputerUtilAbility;
import forge.ai.ComputerUtilCard;
import forge.ai.ComputerUtilCost;
import forge.ai.ComputerUtilMana;
import forge.ai.PlayerControllerAi;
import forge.game.Game;
import forge.game.GameActionUtil;
import forge.game.GameEntity;
import forge.game.GameObject;
import forge.game.ability.AbilityUtils;
import forge.game.ability.ApiType;
import forge.game.ability.effects.CharmEffect;
import forge.game.card.Card;
import forge.game.card.CardCollection;
import forge.game.card.CardCollectionView;
import forge.game.card.CardLists;
import forge.game.card.CardView;
import forge.game.combat.Combat;
import forge.game.combat.CombatUtil;
import forge.game.cost.Cost;
import forge.game.cost.CostBlight;
import forge.game.cost.CostDiscard;
import forge.game.cost.CostExile;
import forge.game.cost.CostPart;
import forge.game.cost.CostPartMana;
import forge.game.cost.CostPartWithList;
import forge.game.cost.CostPayLife;
import forge.game.cost.CostPayment;
import forge.game.cost.CostPutCounter;
import forge.game.cost.CostReturn;
import forge.game.cost.CostSacrifice;
import forge.game.cost.CostTap;
import forge.game.cost.CostTapType;
import forge.game.cost.CostUntap;
import forge.game.cost.PaymentDecision;
import forge.game.mana.ManaCostBeingPaid;
import forge.game.phase.PhaseHandler;
import forge.game.phase.PhaseType;
import forge.game.player.DelayedReveal;
import forge.game.player.Player;
import forge.game.player.PlayerView;
import forge.game.spellability.AbilitySub;
import forge.game.spellability.OptionalCostValue;
import forge.game.spellability.SpellAbility;
import forge.game.trigger.WrappedAbility;
import forge.game.zone.MagicStack;
import forge.game.zone.Zone;
import forge.game.zone.ZoneType;
import forge.util.collect.FCollectionView;
import org.apache.commons.lang3.tuple.ImmutablePair;

import java.util.ArrayList;
import java.util.Comparator;
import java.util.HashSet;
import java.util.IdentityHashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.function.Consumer;
import java.util.function.Function;
import java.util.function.Supplier;
import java.util.regex.Pattern;

/**
 * LLM 駕駛的控制器：調度、主要動作（含目標）、攻擊、阻擋交給外部 agent，停點有 choices 時再加上可選費用、
 * 付費時選哪一張、可選觸發；其餘全部沿用 Forge AI。
 * agent 的回答一律在這裡重新驗證；無效就重問一次，再無效就交給 super（Forge AI）。
 */
public class PlayerControllerAgent extends PlayerControllerAi {
    private static final int MAX_ATTEMPTS = 2;
    /** 同一個優先權窗口最多問幾次，避免無限迴圈。 */
    private static final int MAX_PER_WINDOW = 15;
    /** 一張牌最多看幾種可選費用（n 種有 2 的 n 次方種付法）。 */
    private static final int MAX_OPTIONAL_COSTS = 3;

    private final Bridge bridge;
    private final List<Player> seats;
    private final StopPoints stops;
    private StateBuilder sb;

    private String windowKey = "";
    private int windowCount = 0;
    private String lastFailure = null;
    /** 正要執行的動作選好的細節，施放時 Forge 問模式要用（chooseModeForAbility）。 */
    private ActionDetails details = null;
    /** agent 這次選的動作（null 是讓過或交給 Forge AI）；付費時要知道是誰選的。 */
    private SpellAbility agentChoice = null;
    /** 正在列 agent 能選的動作、檢查它的選擇，或付它選的動作的費用：能橫置來付的都可以用。 */
    private boolean agentPays = false;
    /** 這次列出的動作裡，哪些有付可選費用。 */
    private final Map<SpellAbility, List<OptionalCostValue>> optionalCosts = new IdentityHashMap<>();
    /** agent 剛答應的可選觸發：接著付它的費用時，要選的東西也問 agent。 */
    private SpellAbility agreedTrigger = null;
    /** 剛才這個選擇是 agent 做的，或根本沒得選，不是 Forge AI 代選（試打台用，見 takeAgentDecided）。 */
    private boolean agentDecided = false;

    public PlayerControllerAgent(Game game, Player p, LobbyPlayer lp, Bridge bridge, List<Player> seats, StopPoints stops) {
        super(game, p, lp);
        this.bridge = bridge;
        this.seats = seats;
        this.stops = stops == null ? StopPoints.defaults() : stops;
    }

    private boolean active() {
        return wired() && !bridge.handedOver();
    }

    /** 有接 agent，而且是真的對局（不是 Forge AI 拿來試算的複本）。 */
    private boolean wired() {
        return bridge != null && !getGame().isSimulationCopy();
    }

    /** 這個座位的可選費用、付費的選擇、可選觸發要問 agent（停點裡有 choices）。舊紀錄沒有，重打時就照舊。 */
    private boolean asksChoices() {
        return active() && stops.asksChoices();
    }

    /** 剛才那個選擇是不是 agent 做的；看過就清掉。 */
    public boolean takeAgentDecided() {
        boolean was = agentDecided;
        agentDecided = false;
        return was;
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
                err = "回答格式錯誤：" + e.getClass().getSimpleName() + (e.getMessage() == null ? "" : "：" + e.getMessage());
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

    static JsonArray arr(JsonObject o, String key) {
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

    /** 這個時點要不要問 agent：看停點設定（StopPoints，見 docs/agent-pilot.md 第 4 節）。 */
    private boolean isStopPoint() {
        return stops.shouldAsk(getGame(), getPlayer());
    }

    /** 目前所有合法的動作；只要橫置或付生命的法術力異能不列，付費時由 Forge 自動用（照 forge.ai.simulation.SpellAbilityPicker 的列法，但不問 AI 想不想打）。 */
    private List<SpellAbility> legalActions() {
        Game game = getGame();
        Player me = getPlayer();
        CardCollection cards = ComputerUtilCard.dedupeCards(ComputerUtilAbility.getAvailableCards(game, me));
        List<SpellAbility> all = ComputerUtilAbility.getSpellAbilities(cards, me);
        List<SpellAbility> cands = ComputerUtilAbility.getOriginalAndAltCostAbilities(all, me);
        List<SpellAbility> out = new ArrayList<>();
        if (asksChoices()) {
            cands = withOptionalCosts(cands);
        }
        for (SpellAbility sa : cands) {
            if (sa.isManaAbility() && !(asksChoices() && costsMoreThanTapping(sa))) {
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
                // 目標要看 X 的（例如「法術力值為 X 的目標」）這裡還不知道 X，留給 ActionDetails 一個一個看
                if (!ActionDetails.choosesX(sa) && !ComputerUtilAbility.isFullyTargetable(sa)) {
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

    /** 這個法術力異能要付出橫置、法術力、生命以外的東西（例如犧牲），用不用是玩家的決定。 */
    private static boolean costsMoreThanTapping(SpellAbility sa) {
        if (sa.getPayCosts() == null) {
            return false;
        }
        for (CostPart c : sa.getPayCosts().getCostParts()) {
            if (!(c instanceof CostPartMana || c instanceof CostTap || c instanceof CostUntap || c instanceof CostPayLife)) {
                return true;
            }
        }
        return false;
    }

    /** 每個有可選費用（增幅、協商、枯萎……）的咒語，不付和各種付法各列成一個動作，不付的在前面。 */
    private List<SpellAbility> withOptionalCosts(List<SpellAbility> cands) {
        List<SpellAbility> out = new ArrayList<>();
        for (SpellAbility sa : cands) {
            out.add(sa);
            if (sa.isLandAbility() || sa.isManaAbility()) {
                continue;
            }
            try {
                sa.setActivatingPlayer(getPlayer());
                List<OptionalCostValue> costs = GameActionUtil.getOptionalCostValues(sa);
                int n = Math.min(costs.size(), MAX_OPTIONAL_COSTS);
                for (int mask = 1; mask < 1 << n; mask++) {
                    List<OptionalCostValue> picked = new ArrayList<>();
                    for (int i = 0; i < n; i++) {
                        if ((mask >> i & 1) == 1) {
                            picked.add(costs.get(i));
                        }
                    }
                    SpellAbility paid = GameActionUtil.addOptionalCosts(sa, picked);
                    if (paid != null && paid != sa) {
                        paid.setActivatingPlayer(getPlayer());
                        optionalCosts.put(paid, picked);
                        out.add(paid);
                    }
                }
            } catch (RuntimeException e) {
                // 這張牌的可選費用列不出來：只留不付的打法
                System.err.println("列不出 " + sa.getHostCard() + " 的可選費用：" + e);
            }
        }
        return out;
    }

    /** 列合法動作時 Forge 會問要不要付可選費用：全部不付，付的打法由 withOptionalCosts 列。 */
    @Override
    public List<OptionalCostValue> chooseOptionalCosts(SpellAbility sa, List<OptionalCostValue> costs) {
        if (agentPays && asksChoices()) {
            agentDecided = true;
            return new ArrayList<>();
        }
        return super.chooseOptionalCosts(sa, costs);
    }

    private static String describe(SpellAbility sa) {
        return clean(sa.toString());
    }

    private static String clean(String s) {
        // 費用有 X 的永久物，Forge 會在後面加「(X=0)」；這時還沒選 X，留著會讓人以為 X 只能是 0
        return s == null ? "" : s.replace("\\n", " ").replaceFirst("\\s*\\(X=\\d+\\)\\s*$", "").trim();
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
        agentChoice = null;
        agentPays = true;
        try {
            List<SpellAbility> chosen = askForAction();
            if (chosen != null) {
                agentChoice = chosen.isEmpty() ? null : chosen.get(0);
                return chosen.isEmpty() ? null : chosen;
            }
        } finally {
            agentPays = false;
        }
        return super.chooseSpellAbilityToPlay();
    }

    /** 問 agent 要做什麼。空的清單是讓過；null 是交給 Forge AI 決定。 */
    private List<SpellAbility> askForAction() {
        optionalCosts.clear();
        List<SpellAbility> legal = legalActions();
        if (legal.isEmpty() || !isStopPoint()) {
            return List.of(); // 沒事可做，或不是停點：讓過
        }
        Map<SpellAbility, ActionDetails> choices = new IdentityHashMap<>();
        legal.removeIf(sa -> {
            if (sa.isLandAbility() || ActionDetails.leftToForge(sa)) {
                return false;
            }
            try {
                ActionDetails d = ActionDetails.of(sa, getPlayer(), sb(), this::entityRef);
                choices.put(sa, d);
                return d == null; // 沒有合法的選法（例如湊不齊目標）
            } catch (RuntimeException e) { // 一張牌的腳本有問題，不能讓整局中斷：這個動作的細節改由 Forge 決定
                System.err.println("列不出 " + sa.getHostCard() + " 的選項（" + describe(sa) + "）：" + e);
                return false;
            }
        });
        if (legal.isEmpty()) {
            return List.of();
        }
        PhaseHandler ph = getGame().getPhaseHandler();
        String key = ph.getTurn() + ":" + ph.getPhase() + ":" + getGame().getStack().size();
        if (!key.equals(windowKey)) {
            windowKey = key;
            windowCount = 0;
        }
        if (++windowCount > MAX_PER_WINDOW) {
            return null;
        }

        JsonObject p = new JsonObject();
        JsonArray actions = new JsonArray();
        JsonObject pass = new JsonObject();
        pass.addProperty("id", "pass");
        pass.addProperty("kind", "pass");
        pass.addProperty("text", getGame().getStack().isEmpty() ? "讓過（進入下一個步驟）" : "讓過（讓堆疊結算）");
        actions.add(pass);
        Map<String, SpellAbility> byId = new LinkedHashMap<>();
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
            ActionDetails d = choices.get(sa);
            a.addProperty("text", d == null ? describe(sa) : clean(d.label));
            if (sa.getPayCosts() != null && !sa.isLandAbility()) {
                a.addProperty("cost", sa.getPayCosts().toSimpleString());
            }
            if (sa.isManaAbility()) {
                a.addProperty("mana_ability", true);
            }
            if (optionalCosts.containsKey(sa)) {
                JsonArray paid = new JsonArray();
                optionalCosts.get(sa).forEach(c -> paid.add(clean(c.toString())));
                a.add("optional_costs", paid);
            }
            if (d != null) {
                d.describe(a);
            } else if (!sa.isLandAbility()) {
                a.addProperty("forge_decides_details", true);
            }
            actions.add(a);
        }
        p.add("actions", actions);

        final SpellAbility[] chosen = {null};
        final boolean[] passed = {false};
        details = null;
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
            ActionDetails d = choices.get(sa);
            if (d != null) {
                String err = d.apply(ans);
                if (err == null) {
                    chosen[0] = sa;
                    details = d;
                }
                return err;
            }
            AiPlayDecision can = getAi().canPlaySa(sa); // 會順便填對手或隨機決定的模式、目標
            if (can != AiPlayDecision.WillPlay) {
                sa.resetTargets();
                return "這個動作的細節由 Forge 決定，但 Forge 判斷現在無法執行：" + can;
            }
            chosen[0] = sa;
            return null;
        });
        if (!ok) {
            return null;
        }
        if (passed[0] || chosen[0] == null) {
            return List.of();
        }
        List<SpellAbility> out = new ArrayList<>();
        out.add(chosen[0]);
        return out;
    }

    @Override
    public boolean playChosenSpellAbility(SpellAbility sa) {
        if (!wired()) {  // 不看 handedOver：分支重跑時，候選打法就是在交給 Forge AI 之後才執行的
            return super.playChosenSpellAbility(sa);
        }
        int before = getGame().getStack().size();
        Card host = sa.getHostCard();
        ZoneType zoneBefore = host.getZone() == null ? null : host.getZone().getZoneType();
        boolean r;
        String failed = null;
        try {
            agentPays = sa == agentChoice;
            r = super.playChosenSpellAbility(sa);
        } finally {
            details = null;
            agentPays = false;
            agentChoice = null;
        }
        ZoneType zoneAfter = host.getZone() == null ? null : host.getZone().getZoneType();
        if (!sa.isLandAbility() && getGame().getStack().size() == before && zoneBefore == zoneAfter
                && getAi().hasFailedToCast(sa)) {
            failed = "上一個動作（" + describe(sa) + "）沒有成功執行，Forge 已退回費用";
            lastFailure = failed;
        }
        bridge.played(failed);
        return r;
    }

    /**
     * agent 選的動作，付費時有東西要選（犧牲哪一個、枯萎放在誰身上……）就問它。Forge AI 的 handlePlayingSpellAbility
     * 寫死用 AiCostDecision，所以這裡照它的流程（Forge 2.0.16）重做一次，只換掉做決定的人；沒有東西要選的照舊走 Forge 的。
     */
    @Override
    public boolean playWithRollback(SpellAbility sa, Consumer<SpellAbility> chooseTargets) {
        if (!agentPays || chooseTargets != null || !asksChoices() || !new Payment(sa, false).hasChoice()) {
            return super.playWithRollback(sa, chooseTargets);
        }
        Game game = getGame();
        MagicStack stack = game.getStack();
        String key = AiController.castKey(sa);
        int illegal = stack.getIllegalAdditionCount(sa.getHostCard());
        if (getAi().hasFailedToCast(sa)) {
            return false;
        }
        if (!stack.hasLegalTargeting(sa)) {
            getAi().noteFailedCast(key);
            return false;
        }
        Card host = sa.getHostCard();
        Zone from = host.getZone();
        host.setSplitStateToPlayAbility(sa);
        boolean moved = sa.isSpell() && !host.isCopiedSpell();
        if (moved) {
            sa.setHostCard(game.getAction().moveToStack(host, sa));
        }
        sa.resetPaidHash();
        sa.setPaidLife(0);
        sa = GameActionUtil.addExtraKeywordCost(sa);
        CostPayment payment = new CostPayment(sa.getPayCosts(), sa);
        boolean ok = sa.getApi() != ApiType.Charm || CharmEffect.makeChoices(sa);
        if (ok) {
            boolean frozen = stack.isFrozen();
            stack.freezeStack(sa);
            ok = payment.payComputerCosts(new Payment(sa, false));
            if (ok) {
                stack.addAndUnfreeze(sa);
            } else if (!frozen) {
                stack.unfreezeStack();
            }
        }
        if (!ok) {
            payment.refundPayment();
            if (moved && from != null && sa.getHostCard().isInZone(ZoneType.Stack)) {
                stack.returnStrandedSpell(sa.getHostCard(), from);
            }
        }
        if (!ok || stack.getIllegalAdditionCount(host) > illegal) {
            getAi().noteFailedCast(key);
        }
        return ok;
    }

    // ------------------------------------------------------------------ 從清單裡選（可選觸發、付費時選哪一張）

    private static JsonObject option(String ref, String text) {
        JsonObject o = new JsonObject();
        o.addProperty("ref", ref);
        o.addProperty("text", text);
        return o;
    }

    /** 問 agent 從 options 裡選 min～max 個，回傳選了第幾個；null 是交給 Forge AI。 */
    private List<Integer> choose(String purpose, SpellAbility sa, String text, int min, int max, List<JsonObject> options) {
        Card host = sa.getHostCard();
        sb().noteText(sa);
        JsonObject p = new JsonObject();
        p.addProperty("purpose", purpose);
        p.addProperty("card", host.getId());
        p.addProperty("name", host.getName());
        p.addProperty("text", text);
        p.addProperty("min", min);
        p.addProperty("max", max);
        JsonArray list = new JsonArray();
        List<String> refs = new ArrayList<>();
        for (JsonObject o : options) {
            list.add(o);
            refs.add(o.get("ref").getAsString());
        }
        p.add("options", list);
        List<Integer> picked = new ArrayList<>();
        boolean ok = ask("choose", p, ans -> {
            picked.clear();
            for (JsonElement e : arr(ans, "choices")) {
                int i = refs.indexOf(e.getAsString());
                if (i < 0) {
                    return "選項 " + e + " 不在清單裡";
                }
                if (picked.contains(i)) {
                    return "選項 " + e + " 不能選兩次";
                }
                picked.add(i);
            }
            if (picked.size() < min || picked.size() > max) {
                return "choices 要" + (min == max ? "剛好 " + min : "有 " + min + "～" + max) + " 個，選了 " + picked.size() + " 個";
            }
            return null;
        });
        return ok ? picked : null;
    }

    /**
     * 可選的觸發（「你可以……」、「你可以支付……」）。付不起就直接不用、不問；付幾次由玩家決定的（NumTimes），直接問要付幾次。
     * 觸發的目標在進堆疊時就由 Forge AI 選好了，不在這裡。
     */
    @Override
    public boolean confirmTrigger(WrappedAbility trigger) {
        agreedTrigger = null;
        SpellAbility sa = trigger.getWrappedAbility();
        String announce = sa.getParam("Announce");
        if (!asksChoices() || trigger.isMandatory() || (announce != null && !announce.equals("NumTimes"))) {
            return super.confirmTrigger(trigger);
        }
        String text = clean(trigger.getTrigger().toString());
        List<JsonObject> options = new ArrayList<>();
        if (announce != null) {
            options.add(option("0", "不付"));
            for (int n = 1; n <= MAX_TIMES && affordable(sa, n); n++) {
                options.add(option(String.valueOf(n), "付 " + n + " 次"));
            }
            setTimes(sa, 0);
        } else if (affordable(sa, null)) {
            options.add(option("yes", "要"));
            options.add(option("no", "不要"));
        }
        if (options.size() < 2) {
            agentDecided = true; // 付不起，沒得選
            return false;
        }
        List<Integer> picked = choose(announce == null ? "trigger" : "times", sa, text, 1, 1, options);
        if (picked == null) {
            return super.confirmTrigger(trigger);
        }
        agentDecided = true;
        String ref = options.get(picked.get(0)).get("ref").getAsString();
        if (ref.equals("no") || ref.equals("0")) {
            return false;
        }
        if (announce != null) {
            setTimes(sa, picked.get(0));
        }
        agreedTrigger = sa;
        return true;
    }

    private static final int MAX_TIMES = 20;

    private static void setTimes(SpellAbility sa, int n) {
        sa.setSVar("NumTimes", String.valueOf(n));
        sa.getHostCard().setSVar("NumTimes", String.valueOf(n));
    }

    /** 可選觸發的費用付不付得起，times 是付幾次（沒有這回事是 null）。只看規則，不問 AI 值不值得。 */
    private boolean affordable(SpellAbility sa, Integer times) {
        if (times != null) {
            setTimes(sa, times);
        }
        Cost cost = sa.getPayCosts();
        return cost == null || ActionDetails.withoutGameRandom(() ->
                ComputerUtilMana.canPayManaCost(cost, sa, getPlayer(), 0, true)
                        && CostPayment.canPayAdditionalCosts(cost, sa, true, getPlayer()));
    }

    /** agent 答應的觸發：費用照它的選擇付，付完就結算（同 ComputerUtil.playNoStack，但不問 AI 想不想付）。 */
    @Override
    public void playSpellAbilityNoStack(SpellAbility sa, boolean mayChooseNewTargets) {
        boolean agreed = sa == agreedTrigger;
        agreedTrigger = null;
        if (!agreed || sa.getPayCosts() == null) {
            super.playSpellAbilityNoStack(sa, mayChooseNewTargets);
            return;
        }
        CostPayment payment = new CostPayment(sa.getPayCosts(), sa);
        if (payment.payComputerCosts(new Payment(sa, true))) {
            AbilityUtils.resolve(sa);
        } else {
            payment.refundPayment();
            lastFailure = "觸發（" + describe(sa) + "）的費用沒有付成，沒有生效";
        }
    }

    /** agent 自己起動的法術力異能要產生哪一種顏色；付費時 Forge 自動用的照舊。 */
    @Override
    public byte chooseColor(String message, SpellAbility sa, ColorSet colors) {
        if (agentPays && asksChoices() && sa != null && sa.isManaAbility() && agentChoice != null
                && sa.getHostCard().getId() == agentChoice.getHostCard().getId()) {
            List<JsonObject> options = new ArrayList<>();
            List<Byte> values = new ArrayList<>();
            for (int i = 0; i < MagicColor.WUBRG.length; i++) {
                byte c = MagicColor.WUBRG[i];
                if (colors.hasAnyColor(c)) {
                    values.add(c);
                    options.add(option(MagicColor.toShortString(c), COLOR_NAMES[i]));
                }
            }
            if (values.size() == 1) {
                agentDecided = true;
                return values.get(0);
            }
            List<Integer> picked = options.isEmpty() ? null : choose("color", sa, "選要產生的法術力顏色", 1, 1, options);
            if (picked != null) {
                agentDecided = true;
                return values.get(picked.get(0));
            }
        }
        return super.chooseColor(message, sa, colors);
    }

    private static final String[] COLOR_NAMES = {"白", "藍", "黑", "紅", "綠"};

    /** 付費時要選哪些牌：可以選的比要付的多，就問 agent；其他（沒得選、寫法特別的費用）照 Forge AI 的。 */
    private final class Payment extends AiCostDecision {
        private final CardCollection used = new CardCollection();

        Payment(SpellAbility sa, boolean effect) {
            super(PlayerControllerAgent.this.getPlayer(), sa, effect);
        }

        boolean hasChoice() {
            if (ability.getPayCosts() == null) {
                return false;
            }
            for (CostPart c : ability.getPayCosts().getCostParts()) {
                if (c instanceof CostPartWithList list && candidates(list) != null) {
                    return true;
                }
            }
            return false;
        }

        /** 這部分費用可以選的牌；沒有東西要選，或這裡不會處理的費用是 null。 */
        private CardCollection candidates(CostPartWithList c) {
            String type = c.getType();
            if (c.payCostFromSource() || SPECIAL_TYPE.matcher(type).find() || "All".equals(c.getAmount())) {
                return null;
            }
            CardCollection from = new CardCollection();
            if (c instanceof CostPutCounter || c instanceof CostReturn || c instanceof CostSacrifice || c instanceof CostTapType) {
                from.addAll(player.getCardsIn(ZoneType.Battlefield));
            } else if (c instanceof CostDiscard) {
                from.addAll(player.getCardsIn(ZoneType.Hand));
            } else if (c instanceof CostExile e && e.zoneRestriction == 1 && !e.getFrom().contains(ZoneType.Library)) {
                from.addAll(player.getCardsIn(e.getFrom()));
            } else {
                return null;
            }
            CardCollection out = new CardCollection();
            for (Card x : CardLists.getValidCards(from, type.split(";"), player, source, ability)) {
                boolean can = !used.contains(x) && !(x.getId() == source.getId() && ability.isSpell());
                if (c instanceof CostSacrifice) {
                    can &= x.canBeSacrificedBy(ability, isEffect());
                } else if (c instanceof CostDiscard) {
                    can &= x.canBeDiscardedBy(ability, isEffect());
                } else if (c instanceof CostExile) {
                    can &= x.canExiledBy(ability, isEffect());
                } else if (c instanceof CostPutCounter p) {
                    can &= x.canReceiveCounters(p.getCounter());
                } else if (c instanceof CostTapType t) {
                    can &= x.canTap() && (t.canTapSource || x.getId() != source.getId());
                }
                if (can) {
                    out.add(x);
                }
            }
            int n = amount(c);
            return n > 0 && out.size() > n ? out : null;
        }

        private int amount(CostPartWithList c) {
            return c instanceof CostPutCounter ? 1 : c.getAbilityAmount(ability); // 指示物全部放在同一個上面
        }

        private PaymentDecision pick(CostPartWithList c, String purpose, Supplier<PaymentDecision> forge) {
            CardCollection cands = asksChoices() ? candidates(c) : null;
            if (cands != null) {
                List<JsonObject> options = new ArrayList<>();
                cands.forEach(x -> options.add(entityRef(x)));
                int n = amount(c);
                List<Integer> picked = choose(purpose, ability, clean(c.toString()), n, n, options);
                if (picked != null) {
                    CardCollection out = new CardCollection();
                    picked.forEach(i -> out.add(cands.get(i)));
                    used.addAll(out);
                    return c instanceof CostPutCounter ? PaymentDecision.card(out.get(0)) : PaymentDecision.card(out);
                }
            }
            return forge.get();
        }

        @Override
        public PaymentDecision visit(CostSacrifice c) {
            return pick(c, "sacrifice", () -> super.visit(c));
        }

        @Override
        public PaymentDecision visit(CostDiscard c) {
            return pick(c, "discard", () -> super.visit(c));
        }

        @Override
        public PaymentDecision visit(CostExile c) {
            return pick(c, "exile", () -> super.visit(c));
        }

        @Override
        public PaymentDecision visit(CostReturn c) {
            return pick(c, "return", () -> super.visit(c));
        }

        @Override
        public PaymentDecision visit(CostTapType c) {
            return pick(c, "tap", () -> super.visit(c));
        }

        @Override
        public PaymentDecision visit(CostPutCounter c) { // Forge 的 visit(CostBlight) 也會轉到這裡
            return pick(c, c instanceof CostBlight ? "blight" : "counter", () -> super.visit(c));
        }
    }

    /** 不是單純「選 N 張符合條件的牌」的費用寫法（總和、同名、隨機、整手牌……），交給 Forge。 */
    private static final Pattern SPECIAL_TYPE = Pattern.compile("ith|shares|Same|Different|FromTop|LastDrawn|^All$|^Hand$|^Random$|OriginalHost");

    /** 施放選模式的咒語時，Forge 問要選哪些：agent 已經選好了就照它的，其他（例如觸發）照舊由 Forge AI 選。 */
    @Override
    public List<AbilitySub> chooseModeForAbility(SpellAbility sa, List<AbilitySub> possible, int min, int num, boolean allowRepeat) {
        if (details != null && sa.getHostCard().getId() == details.sa.getHostCard().getId()) {
            List<AbilitySub> picked = details.takeModes(sa);
            if (picked != null) {
                return picked;
            }
        }
        return super.chooseModeForAbility(sa, possible, min, num, allowRepeat);
    }

    /**
     * 召集、即興、水馭（Waterbend）要橫置哪些牌來付。Forge AI 的挑法混了它自己的考量：攻擊前不肯為水馭橫置生物，
     * 之後會扣下它想留著阻擋的，而且帶隨機，所以合法的動作會列不出來，或列得出來卻說付不起。agent 選的動作先照 Forge AI 的挑法，不夠付時再加其他能橫置的牌。
     * 列選項、檢查、真的付費都會問到這裡，三邊的結果才會一致。
     */
    @Override
    public Map<Card, ManaCostShard> chooseCardsForConvokeOrImprovise(SpellAbility sa, ManaCost cost, CardCollectionView untapped,
                                                                     boolean artifacts, boolean creatures, Integer max) {
        Map<Card, ManaCostShard> picked = super.chooseCardsForConvokeOrImprovise(sa, cost, untapped, artifacts, creatures, max);
        if (!agentPays) {
            return picked;
        }
        return ActionDetails.withoutGameRandom(() -> tapMore(sa, cost, picked, untapped, artifacts, creatures, max));
    }

    private Map<Card, ManaCostShard> tapMore(SpellAbility sa, ManaCost cost, Map<Card, ManaCostShard> picked,
                                             CardCollectionView untapped, boolean artifacts, boolean creatures, Integer max) {
        ManaCostBeingPaid left = new ManaCostBeingPaid(cost);
        picked.values().forEach(shard -> left.decreaseShard(shard, 1));
        if (canFinish(left, sa)) {
            return picked;
        }
        CardCollection manaSources = ComputerUtilMana.getAvailableManaSources(getPlayer(), true);
        List<Card> more = new ArrayList<>();
        for (Card c : untapped) {
            if (!picked.containsKey(c) && !manaSources.contains(c)) { // 能產生法術力的已經算在法術力裡，不能算兩次
                more.add(c);
            }
        }
        // 損失小的先橫置：被這個動作指定的、還能攻擊的、強的生物留到最後
        more.sort(Comparator.comparing((Card c) -> sa.isTargeting(c))
                .thenComparing(c -> c.isCreature() && CombatUtil.canAttack(c))
                .thenComparing(c -> c.isCreature() ? ComputerUtilCard.evaluateCreature(c) : 0));
        Map<Card, ManaCostShard> all = new LinkedHashMap<>(picked);
        for (Card c : more) {
            if (max != null && all.size() >= max) {
                break;
            }
            Map<Card, ManaCostShard> one = ComputerUtilMana.getConvokeOrImproviseFromList(
                    left.toManaCost(), new ArrayList<>(List.of(c)), artifacts, creatures);
            one.forEach((card, shard) -> {
                all.put(card, shard);
                left.decreaseShard(shard, 1);
            });
            if (canFinish(left, sa)) {
                return all;
            }
        }
        return picked; // 全部橫置也不夠：照原本的，讓 Forge 判定付不起
    }

    private boolean canFinish(ManaCostBeingPaid left, SpellAbility sa) {
        return left.isPaid() || ComputerUtilMana.canPayManaCost(new ManaCostBeingPaid(left), sa, getPlayer(), false);
    }

    // ------------------------------------------------------------------ 看過哪些牌（分支重跑重新發牌時要留在原位）
    // 決定照舊由 Forge AI 做，這裡只把「這個座位看得到哪些牌」告訴 bridge；一般對局的 Bridge.saw 什麼都不做。

    private void saw(Iterable<?> cards) {
        if (cards == null || !wired()) {
            return;
        }
        List<Integer> ids = new ArrayList<>();
        for (Object o : cards) {
            if (o instanceof Card c) {
                ids.add(c.getId());
            } else if (o instanceof CardView v) {
                ids.add(v.getId());
            }
        }
        if (!ids.isEmpty()) {
            bridge.saw(getPlayer(), ids);
        }
    }

    private void saw(DelayedReveal r) {
        if (r != null) {
            saw(r.getCards());
        }
    }

    @Override
    public void reveal(CardCollectionView cards, ZoneType zone, Player owner, String message, boolean addSuffix) {
        saw(cards);
        super.reveal(cards, zone, owner, message, addSuffix);
    }

    @Override
    public void reveal(List<CardView> cards, ZoneType zone, PlayerView owner, String message, boolean addSuffix) {
        saw(cards);
        super.reveal(cards, zone, owner, message, addSuffix);
    }

    @Override
    public ImmutablePair<CardCollection, CardCollection> arrangeForScry(CardCollection topN) {
        saw(topN);
        return super.arrangeForScry(topN);
    }

    @Override
    public ImmutablePair<CardCollection, CardCollection> arrangeForSurveil(CardCollection topN) {
        saw(topN);
        return super.arrangeForSurveil(topN);
    }

    @Override
    public boolean willPutCardOnTop(Card c) {
        saw(List.of(c));
        return super.willPutCardOnTop(c);
    }

    @Override
    public CardCollectionView orderMoveToZoneList(CardCollectionView cards, ZoneType destinationZone, SpellAbility source) {
        saw(cards);
        return super.orderMoveToZoneList(cards, destinationZone, source);
    }

    @Override
    public <T extends GameEntity> T chooseSingleEntityForEffect(FCollectionView<T> options, DelayedReveal delayedReveal,
            SpellAbility sa, String title, boolean isOptional, Player targetedPlayer, Map<String, Object> params) {
        saw(options);
        saw(delayedReveal);
        return super.chooseSingleEntityForEffect(options, delayedReveal, sa, title, isOptional, targetedPlayer, params);
    }

    @Override
    public <T extends GameEntity> List<T> chooseEntitiesForEffect(FCollectionView<T> options, int min, int max,
            DelayedReveal delayedReveal, SpellAbility sa, String title, Player targetedPlayer, Map<String, Object> params) {
        saw(options);
        saw(delayedReveal);
        return super.chooseEntitiesForEffect(options, min, max, delayedReveal, sa, title, targetedPlayer, params);
    }

    @Override
    public Card chooseSingleCardForZoneChange(ZoneType destination, List<ZoneType> origin, SpellAbility sa,
            CardCollection fetchList, DelayedReveal delayedReveal, String selectPrompt, boolean isOptional, Player decider) {
        saw(fetchList);
        saw(delayedReveal);
        return super.chooseSingleCardForZoneChange(destination, origin, sa, fetchList, delayedReveal, selectPrompt,
                isOptional, decider);
    }

    @Override
    public List<Card> chooseCardsForZoneChange(ZoneType destination, List<ZoneType> origin, SpellAbility sa,
            CardCollection fetchList, int min, int max, DelayedReveal delayedReveal, String selectPrompt, Player decider) {
        saw(fetchList);
        saw(delayedReveal);
        return super.chooseCardsForZoneChange(destination, origin, sa, fetchList, min, max, delayedReveal, selectPrompt, decider);
    }

    @Override
    public CardCollection chooseCardsToDiscardFrom(Player p, SpellAbility sa, CardCollection validCards, int min, int max,
            CardCollectionView visibleCards) {
        saw(validCards);
        saw(visibleCards);
        return super.chooseCardsToDiscardFrom(p, sa, validCards, min, max, visibleCards);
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
            // 每次都從沒有攻擊者開始：上一次的答案可能套用到一半就丟例外（例如欄位型別不對），
            // 留下的攻擊者不清掉，重問之後就算新答案沒選它也會照樣攻擊
            combat.clearAttackers();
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
            undo.run();  // 同 declareAttackers：上一次套用到一半的阻擋先清掉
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
