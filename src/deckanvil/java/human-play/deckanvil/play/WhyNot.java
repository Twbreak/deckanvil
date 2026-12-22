package deckanvil.play;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import com.google.gson.JsonPrimitive;
import forge.ai.ComputerUtilAbility;
import forge.ai.ComputerUtilMana;
import forge.ai.PlayerControllerAi;
import forge.card.CardStateName;
import forge.card.mana.ManaAtom;
import forge.card.mana.ManaCostShard;
import forge.game.Game;
import forge.game.GameActionUtil;
import forge.game.ability.ApiType;
import forge.game.card.Card;
import forge.game.card.CardLists;
import forge.game.cost.Cost;
import forge.game.cost.CostDiscard;
import forge.game.cost.CostExile;
import forge.game.cost.CostPart;
import forge.game.cost.CostPayLife;
import forge.game.cost.CostPayment;
import forge.game.cost.CostSacrifice;
import forge.game.cost.CostTap;
import forge.game.keyword.Keyword;
import forge.game.mana.Mana;
import forge.game.phase.PhaseHandler;
import forge.game.player.Player;
import forge.game.replacement.ReplacementEffect;
import forge.game.replacement.ReplacementType;
import forge.game.spellability.AbilityManaPart;
import forge.game.spellability.SpellAbility;
import forge.game.spellability.TargetRestrictions;
import forge.game.staticability.StaticAbility;
import forge.game.staticability.StaticAbilityCantBeCast;
import forge.game.staticability.StaticAbilityCantTarget;
import forge.game.staticability.StaticAbilityCastWithFlash;
import forge.game.staticability.StaticAbilityMode;
import forge.game.trigger.Trigger;
import forge.game.trigger.TriggerType;
import forge.game.zone.ZoneType;
import forge.gamemodes.match.input.InputPayMana;
import forge.gamemodes.match.input.InputSelectTargets;

import java.lang.reflect.Field;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Objects;
import java.util.Set;
import java.util.function.Predicate;

/**
 * 說明一張手牌為什麼現在不能用、選目標時一張牌為什麼不能選。只是給玩家看的說明，能不能用還是 Forge 決定。
 *
 * 規則：寧可不說，也不能說錯。每一種用法（正面、背面、歷險、替代費用…）都確定用不了才說；算不準的（召集、挖掘、
 * 橫置時多產法術力的效果…）就不說。只讀盤面：不付費、不問玩家，借用 Forge 算「哪些牌能用」時的同一套檢查，
 * 也一樣先換成 AI 控制器，中途才不會跳出問題。
 *
 * 原因是 {code, …參數}，網頁（play.js 的 WHY）組成中文：
 * 手牌：turn／phase／stack（時機）、land_used{n}、mana{need?,colors?,mixed?,enough?}、target、forbidden{by?}、condition、
 * cost{part?}、legendary、split_second、no_cost；是地的有 land，牌有好幾面而且原因不同時有 face。
 * 目標：type{types}、prop{props}、zone{zones}、hexproof、shroud、protection、cant_target{by?}、
 * not_together（不能跟已經選的一起）、not_target（不知道原因）。
 */
final class WhyNot {
    private static final long BUDGET_NS = 150_000_000L; // 手牌很多又很複雜時，算不完的就不說
    private static final String COLORS = "WUBRGC";
    private static final byte[] COLOR_BITS = {ManaAtom.WHITE, ManaAtom.BLUE, ManaAtom.BLACK, ManaAtom.RED, ManaAtom.GREEN,
            ManaAtom.COLORLESS};
    private static final int ANY = ManaAtom.ALL_MANA_TYPES;
    /** 可以不用法術力付費用的關鍵字。 */
    private static final List<Keyword> OTHER_PAYMENT = List.of(Keyword.CONVOKE, Keyword.DELVE, Keyword.IMPROVISE,
            Keyword.ASSIST, Keyword.EMERGE, Keyword.OFFERING);

    private final Game game;
    private final Player me;
    private final Predicate<Card> visible;

    // 以下在每次 hand() 開始時重算
    private List<StaticAbility> bans;
    private boolean oddMana;
    private List<List<SpellAbility>> sources;

    WhyNot(Game game, Player me, Predicate<Card> visible) {
        this.game = game;
        this.me = me;
        this.visible = visible;
    }

    /** 一種用法的結論。stuck：確定現在用不了；why：原因，null 是不知道。 */
    private record Verdict(boolean stuck, JsonObject why) {
        static final Verdict MAYBE = new Verdict(false, null);
        static final Verdict STUCK = new Verdict(true, null);

        static Verdict of(JsonObject why) {
            return new Verdict(true, why);
        }

        static Verdict of(String code) {
            return of(reason(code));
        }
    }

    private static JsonObject reason(String code) {
        JsonObject m = new JsonObject();
        m.addProperty("code", code);
        return m;
    }

    // ------------------------------------------------------------------ 手牌

    /** 手牌裡不能用的牌：id → 原因的清單。usable 是 Forge 說能用的牌（綠框），只有 Forge 沒算到的禁止效果才說。 */
    JsonObject hand(Set<Integer> usable) {
        JsonObject out = new JsonObject();
        try {
            me.runWithController(() -> explain(usable, out), new PlayerControllerAi(game, me, me.getOriginalLobbyPlayer()));
        } catch (RuntimeException | StackOverflowError e) {
            System.err.println("[play] 不能用的原因略過一次：" + e);
        }
        return out;
    }

    private void explain(Set<Integer> usable, JsonObject out) {
        long end = System.nanoTime() + BUDGET_NS;
        survey();
        for (Card c : new ArrayList<>(me.getCardsIn(ZoneType.Hand))) {
            if (System.nanoTime() > end) return;
            try {
                JsonArray why = usable.contains(c.getId()) ? banned(c) : unusable(c);
                if (why != null) out.add(String.valueOf(c.getId()), why);
            } catch (RuntimeException | StackOverflowError e) {
                System.err.println("[play] 不知道「" + c + "」為什麼不能用：" + e);
            }
        }
    }

    /** 掃一遍場上：禁止施放的效果、讓法術力算不準的效果。 */
    private void survey() {
        bans = new ArrayList<>();
        oddMana = false;
        sources = null;
        for (Card c : game.getCardsIn(ZoneType.STATIC_ABILITIES_SOURCE_ZONES)) {
            for (StaticAbility st : c.getStaticAbilities()) {
                if (st.checkConditions(StaticAbilityMode.CantBeCast)) bans.add(st);
                oddMana |= changesPayment(st);
            }
            for (Trigger t : c.getTriggers()) {
                oddMana |= t.getMode() == TriggerType.TapsForMana || t.getMode() == TriggerType.ManaAdded;
            }
            for (ReplacementEffect r : c.getReplacementEffects()) oddMana |= r.getMode() == ReplacementType.ProduceMana;
            for (SpellAbility ma : c.getManaAbilities()) { // 別人的，但誰都能啟動
                oddMana |= c.getController() != me && !"You".equals(ma.getRestrictions().getActivator());
            }
        }
    }

    /** 換法術力顏色、看目標減費、給咒語召集之類的：施放前算出來的費用不一定是最後要付的。 */
    private static boolean changesPayment(StaticAbility st) {
        if (st.checkMode(StaticAbilityMode.ManaConvert)) return true;
        if (st.checkMode(StaticAbilityMode.ReduceCost) || st.checkMode(StaticAbilityMode.SetCost)) return st.hasParam("ValidTarget");
        if (!st.checkMode(StaticAbilityMode.Continuous) || !st.hasParam("AddKeyword")) return false;
        String given = st.getParam("AddKeyword");
        return given.contains(Keyword.AFFINITY.toString()) || OTHER_PAYMENT.stream().anyMatch(k -> given.contains(k.toString()));
    }

    private JsonArray unusable(Card c) {
        Map<String, Verdict> faces = new LinkedHashMap<>();
        for (SpellAbility sa : ways(c)) {
            Verdict v = check(sa, c);
            if (!v.stuck()) return null; // 這樣用說不定可以：不說
            faces.merge(sa.getCardState().getName(), v, WhyNot::merge);
        }
        JsonArray out = new JsonArray();
        boolean same = faces.values().stream().map(Verdict::why).distinct().count() == 1;
        faces.forEach((name, v) -> {
            if (v.why() == null || same && !out.isEmpty()) return;
            JsonObject m = v.why().deepCopy();
            if (!same) m.addProperty("face", name);
            out.add(m);
        });
        return out.isEmpty() ? null : out;
    }

    /** 綠框的牌：Forge 標記時沒看禁止施放的效果，點了卻不會動。只有每一種用法都被禁止時才說。 */
    private JsonArray banned(Card c) {
        if (bans.isEmpty() && !limitsItself(c)) return null;
        JsonObject why = null;
        for (SpellAbility sa : c.getAllPossibleAbilities(me, true)) {
            JsonObject ban = sa.isSpell() ? bannedBy(sa, host(sa, c)) : null;
            if (ban == null) return null;
            why = ban;
        }
        if (why == null) return null;
        JsonArray out = new JsonArray();
        out.add(why);
        return out;
    }

    private static boolean limitsItself(Card c) { // 牌上自己寫「只能在…施放」
        return c.getStaticAbilities().stream().anyMatch(st -> st.checkMode(StaticAbilityMode.CantBeCast));
    }

    /** 同一面的另一種施放方式（替代費用）：原因一樣才說，細節不同就只說大概。 */
    private static Verdict merge(Verdict base, Verdict other) {
        if (base.why() == null || other.why() == null || base.why().equals(other.why())) return base;
        String code = base.why().get("code").getAsString();
        return code.equals(other.why().get("code").getAsString()) ? Verdict.of(code) : Verdict.STUCK;
    }

    /** 從手牌用這張牌的每一種方式：施放、當地使用、背面、歷險，加上替代費用。Card.getAllPossibleAbilities 會丟掉用不了的，所以自己列。 */
    private List<SpellAbility> ways(Card c) {
        List<SpellAbility> all = new ArrayList<>();
        c.getSpellAbilities().forEach(all::add);
        if (c.isModal() && c.hasState(CardStateName.Backside)) c.getState(CardStateName.Backside).getSpellAbilities().forEach(all::add);
        if (c.hasState(CardStateName.Secondary)) c.getState(CardStateName.Secondary).getSpellAbilities().forEach(all::add);
        List<SpellAbility> out = new ArrayList<>();
        for (SpellAbility sa : all) {
            if (!sa.isSpell() && !sa.isLandAbility()) continue;
            out.add(sa);
            out.addAll(GameActionUtil.getAlternativeCosts(sa, me, false));
        }
        for (SpellAbility sa : out) sa.setActivatingPlayer(me);
        return out;
    }

    /** 背面、歷險要用那一面的樣子檢查。 */
    private static Card host(SpellAbility sa, Card c) {
        return Objects.requireNonNullElse(sa.getAlternateHost(c), c);
    }

    // 順序跟 Forge 的 Spell.canPlay、PlaySpellAbility 一樣，每一步都用它的檢查
    private Verdict check(SpellAbility sa, Card c) {
        Card host = host(sa, c);
        if (sa.isLandAbility()) return land(sa, host);
        Cost cost = sa.getPayCosts();
        if (cost.hasManaCost() && cost.getCostMana().getMana().isNoCost()) return Verdict.of("no_cost");
        if (game.getStack().isSplitSecondOnStack()) return Verdict.of("split_second");
        boolean playable = sa.canPlay();
        if (!playable) {
            if (sa.canPlay(true)) return Verdict.MAYBE; // 多付額外費用就可以
            if (!sa.canCastTiming(host, me) && !StaticAbilityCastWithFlash.anyWithFlashNeedsInfo(sa, host, me)) return Verdict.of(timing());
            if ((host.isSorcery() || host.isInstant()) && host.getType().isLegendary() && CardLists.getValidCardCount(
                    me.getCardsIn(ZoneType.Battlefield), "Creature.Legendary,Planeswalker.Legendary", me, host, sa) == 0) {
                return Verdict.of("legendary");
            }
        }
        JsonObject ban = bannedBy(sa, host);
        if (ban != null) return Verdict.of(ban);
        if (!playable) {
            return sa.getRestrictions().canPlay(host, sa) && !CostPayment.canPayAdditionalCosts(cost, sa, false)
                    ? Verdict.of(unpaid(cost, sa)) : Verdict.STUCK;
        }
        if (sa.isCastFaceDown()) return Verdict.MAYBE;
        if (!ComputerUtilAbility.isFullyTargetable(sa)) return Verdict.of("target");
        return mana(sa, host);
    }

    /** 不能用巫術時機的東西時，卡在哪裡。 */
    private String timing() {
        PhaseHandler ph = game.getPhaseHandler();
        return !ph.isPlayerTurn(me) ? "turn" : !ph.getPhase().isMain() ? "phase" : "stack";
    }

    private Verdict land(SpellAbility sa, Card host) {
        if (sa.canPlay()) return Verdict.MAYBE;
        JsonObject m;
        if (!game.getPhaseHandler().isPlayerTurn(me)) {
            m = reason("turn");
        } else if (!me.getMaxLandPlaysInfinite() && me.getLandsPlayedThisTurn() >= me.getMaxLandPlays()) {
            m = reason("land_used");
            m.addProperty("n", me.getLandsPlayedThisTurn());
        } else if (!me.canCastSorcery() && !sa.withFlash(host, me)) {
            m = reason(timing());
        } else if (StaticAbilityCantBeCast.cantPlayLandAbility(sa, host, me)) {
            m = reason("forbidden");
        } else {
            return Verdict.STUCK;
        }
        m.addProperty("land", true);
        return Verdict.of(m);
    }

    /** 禁止施放這個咒語的效果；沒有就是 null。 */
    private JsonObject bannedBy(SpellAbility sa, Card host) {
        List<StaticAbility> all = new ArrayList<>(bans);
        for (StaticAbility st : host.getStaticAbilities()) if (st.checkConditions(StaticAbilityMode.CantBeCast)) all.add(st);
        if (all.isEmpty()) return null;
        SpellAbility before = host.getCastSA();
        try {
            host.setCastSA(sa); // 有些限制看「正在施放的咒語」，Forge 也是先設再查；查完放回去
            for (StaticAbility st : all) {
                if (!StaticAbilityCantBeCast.applyCantBeCastAbility(st, sa, host, me)) continue;
                return st.getHostCard().getId() == host.getId() ? reason("condition") : by("forbidden", st.getHostCard());
            }
            return null;
        } finally {
            host.setCastSA(before);
        }
    }

    /** 這個效果是哪張牌的。看不到那張牌就不說是哪張。 */
    private JsonObject by(String code, Card source) {
        JsonObject m = reason(code);
        Card c = source.isImmutable() ? source.getEffectSource() : source; // 咒語留下的效果：說是哪個咒語
        if (c != null && visible.test(c) && !c.isFaceDown()) m.addProperty("by", c.getName());
        return m;
    }

    private JsonObject unpaid(Cost cost, SpellAbility sa) {
        JsonObject m = reason("cost");
        for (CostPart p : cost.getCostParts()) {
            if (p.canPay(sa, me, false)) continue;
            m.addProperty("part", p instanceof CostSacrifice ? "sacrifice" : p instanceof CostDiscard ? "discard"
                    : p instanceof CostPayLife ? "life" : null);
            break;
        }
        return m;
    }

    // ------------------------------------------------------------------ 法術力：每個來源能出什麼，跟費用配對

    /**
     * 一個能產法術力的東西這次能出的：每一點各是哪些顏色（ManaAtom 的位元）。
     * exact 是 false：真正能出的只會更少，所以「不夠」是對的，但差多少說不準。
     */
    private record Output(List<Integer> units, boolean exact) {
    }

    private Verdict mana(SpellAbility sa, Card host) {
        Cost cost = sa.getPayCosts();
        if (!cost.hasManaCost() || oddMana || sa.getMayPlay() != null || sa.isOffering() || sa.isEmerge()
                || cost.getMaxWaterbend() != null || sa.hasParam("TapCreaturesForMana") || sa.hasParam("Announce")
                || OTHER_PAYMENT.stream().anyMatch(host::hasKeyword)) {
            return Verdict.MAYBE;
        }
        for (StaticAbility st : host.getStaticAbilities()) if (changesPayment(st)) return Verdict.MAYBE;

        boolean exact = true;
        List<Integer> units = new ArrayList<>();
        for (Mana m : me.getManaPool()) {
            if (m.meetsManaRestrictions(sa)) units.add(m.isColorless() ? (int) ManaAtom.COLORLESS : (int) m.getColor());
        }
        int life = 0;
        for (List<SpellAbility> abilities : sources()) {
            if (abilities.get(0).getHostCard().getId() == host.getId()) continue; // 不能用自己付自己（Simian Spirit Guide）
            Output o = output(abilities, sa);
            if (o == null) return Verdict.MAYBE;
            units.addAll(o.units());
            exact &= o.exact();
            for (SpellAbility ma : abilities) {
                CostPayLife p = ma.getPayCosts().getCostPartByType(CostPayLife.class);
                if (p != null) life += p.getAbilityAmount(ma);
            }
        }
        exact &= life < me.getLife();

        List<ManaCostShard> need = new ArrayList<>();
        for (ManaCostShard s : ComputerUtilMana.calculateManaCost(cost, sa, me, true, 0, false).getUnpaidShards()) {
            if (s.isSnow() || s.isOr2Generic()) return Verdict.MAYBE;
            if (s == ManaCostShard.X) continue; // X 當 0
            if (s.isPhyrexian()) exact = false; // 可以付生命
            else need.add(s);
        }
        int missing = need.size() - matched(need, units);
        if (missing == 0) return Verdict.MAYBE;
        JsonObject m = reason("mana");
        if (exact) describe(m, need, units, missing);
        return Verdict.of(m);
    }

    private static void describe(JsonObject m, List<ManaCostShard> need, List<Integer> units, int missing) {
        m.addProperty("need", missing);
        if (units.size() >= need.size()) m.addProperty("enough", true); // 總數夠，是顏色不對
        List<ManaCostShard> colored = need.stream().filter(s -> !s.isGeneric()).toList();
        int short_ = colored.size() - matched(colored, units);
        JsonObject colors = new JsonObject();
        for (int i = 0; i < COLOR_BITS.length; i++) {
            int bit = COLOR_BITS[i];
            long want = colored.stream().filter(s -> !s.isMultiColor() && s.canBePaidWithManaOfColor((byte) bit)).count();
            int lack = (int) (want - units.stream().filter(u -> (u & bit) != 0).count());
            if (want == 0 || lack <= 0) continue;
            colors.addProperty(COLORS.substring(i, i + 1), lack);
            short_ -= lack;
        }
        if (short_ > 0) m.addProperty("mixed", true); // 單看每一色都夠，合起來不夠
        else if (colors.size() > 0) m.add("colors", colors);
    }

    /** 最多能付掉幾個費用符號（二分圖配對）。 */
    private static int matched(List<ManaCostShard> need, List<Integer> units) {
        int[] payer = new int[units.size()];
        Arrays.fill(payer, -1);
        int n = 0;
        for (int i = 0; i < need.size(); i++) if (assign(i, need, units, payer, new boolean[units.size()])) n++;
        return n;
    }

    private static boolean assign(int i, List<ManaCostShard> need, List<Integer> units, int[] payer, boolean[] tried) {
        for (int u = 0; u < tried.length; u++) {
            if (tried[u] || !pays(units.get(u), need.get(i))) continue;
            tried[u] = true;
            if (payer[u] < 0 || assign(payer[u], need, units, payer, tried)) {
                payer[u] = i;
                return true;
            }
        }
        return false;
    }

    private static boolean pays(int unit, ManaCostShard s) {
        if (s.isGeneric()) return true;
        for (byte bit : COLOR_BITS) if ((unit & bit) != 0 && s.canBePaidWithManaOfColor(bit)) return true;
        return false;
    }

    /** 現在能產法術力的東西，每個各自的法術力異能。 */
    private List<List<SpellAbility>> sources() {
        if (sources == null) {
            sources = new ArrayList<>();
            for (ZoneType z : List.of(ZoneType.Battlefield, ZoneType.Hand, ZoneType.Graveyard, ZoneType.Exile, ZoneType.Command)) {
                for (Card c : me.getCardsIn(z)) {
                    List<SpellAbility> all = InputPayMana.getAllManaAbilities(c, me);
                    if (!all.isEmpty()) sources.add(all);
                }
            }
        }
        return sources;
    }

    /** 這個來源最多能為這個咒語出什麼；null 是算不出來（例如可以一直用的）。 */
    private static Output output(List<SpellAbility> abilities, SpellAbility spell) {
        List<Output> each = new ArrayList<>();
        for (SpellAbility ma : abilities) {
            if (ma.getManaPart() == null) return null; // 先選顏色再產的（Nykthos, Shrine to Nyx）
            if (!ma.getManaPart().meetsManaRestrictions(spell)) continue;
            Output o = output(ma, spell);
            if (o == null || abilities.size() > 1 && !ma.getPayCosts().hasTapCost()) return null; // 好幾個都要橫置才確定只能用一個
            each.add(o);
        }
        if (each.isEmpty()) return new Output(List.of(), true);
        if (each.size() == 1) return each.get(0);
        int n = each.stream().mapToInt(o -> o.units().size()).max().orElse(0);
        int all = each.stream().flatMap(o -> o.units().stream()).reduce(0, (a, b) -> a | b);
        boolean one = each.stream().allMatch(o -> o.exact() && o.units().size() == 1); // 二選一，各出一點
        return new Output(Collections.nCopies(n, all), one);
    }

    private static Output output(SpellAbility ma, SpellAbility spell) {
        boolean once = false, exact = true;
        for (CostPart p : ma.getPayCosts().getCostParts()) {
            if (p.convertAmount() == null) return null; // X：付多少出多少
            if (p instanceof CostTap || (p instanceof CostSacrifice || p instanceof CostExile) && p.payCostFromSource()) once = true;
            else if (!(p instanceof CostPayLife)) exact = false; // 還要付法術力、橫置別的東西
        }
        AbilityManaPart part = ma.getManaPart();
        if (!once || part.isSpecialMana()) return null;
        int n = ma.amountOfManaGenerated(true);
        int total = ma.totalAmountOfManaGenerated(spell, true);
        if (ma.getApi() != ApiType.Mana || total != n) return new Output(Collections.nCopies(Math.max(1, Math.max(n, total)), ANY), false);
        List<Integer> units = new ArrayList<>();
        if (part.isAnyMana() || part.isComboMana()) {
            int mask = 0;
            for (int i = 0; i < COLOR_BITS.length; i++) if (part.canProduce(COLORS.substring(i, i + 1), ma)) mask |= COLOR_BITS[i];
            for (int i = 0; i < n; i++) units.add(mask);
            exact &= n <= 1 || part.isComboMana(); // 「任意一種顏色的兩點」要同色
        } else {
            String[] made = part.mana(ma).trim().split(" ");
            for (int i = 0; i < n; i++) {
                int at = COLORS.indexOf(made[i % made.length]);
                if (at < 0 || made[i % made.length].length() != 1) return null;
                units.add((int) COLOR_BITS[at]);
            }
        }
        return new Output(units, exact);
    }

    // ------------------------------------------------------------------ 選目標

    /** 選目標時點了 Forge 不收的牌：為什麼。valid：單看這張牌可以選，是 Forge 列出來的目標。 */
    JsonObject target(InputSelectTargets input, Card c, boolean valid) {
        try {
            if (c != null && visible.test(c)) {
                SpellAbility sa = ability(input);
                if (!valid) return target(sa, c);
                if (!sa.getTargets().isEmpty()) return reason("not_together"); // 例如要不同操控者、總費用有上限
            }
        } catch (RuntimeException | ReflectiveOperationException | StackOverflowError e) {
            System.err.println("[play] 不知道「" + c + "」為什麼不能選：" + e);
        }
        return reason("not_target");
    }

    /** 正在選目標的咒語或異能。Forge 沒有公開的方法可以問。 */
    private static SpellAbility ability(InputSelectTargets input) throws ReflectiveOperationException {
        Field f = InputSelectTargets.class.getDeclaredField("sa");
        f.setAccessible(true);
        return (SpellAbility) f.get(input);
    }

    private JsonObject target(SpellAbility sa, Card c) {
        TargetRestrictions tgt = sa.getTargetRestrictions();
        if (tgt.getZone().stream().noneMatch(c::isInZone)) {
            JsonObject m = reason("zone");
            JsonArray zones = new JsonArray();
            tgt.getZone().forEach(z -> zones.add(z.name()));
            m.add("zones", zones);
            return m;
        }
        JsonObject m = invalid(sa, tgt.getValidTgts(), c);
        if (m != null) return m;
        StaticAbility st = StaticAbilityCantTarget.cantTarget(c, sa);
        if (st == null) return reason("not_target");
        if (st.isKeyword(Keyword.HEXPROOF)) return reason("hexproof");
        if (st.isKeyword(Keyword.SHROUD)) return reason("shroud");
        if (st.isKeyword(Keyword.PROTECTION)) return reason("protection");
        return by("cant_target", st.getHostCard());
    }

    /**
     * 不符合「目標必須是…」的哪一條。Forge 寫成 Creature.nonBlack+YouCtrl,Planeswalker：逗號是「或」，點後面是條件。
     * 種類都不對就說種類；種類對的，每一個「或」都只差一個條件時說那些條件。符合或說不清楚時是 null。
     */
    private static JsonObject invalid(SpellAbility sa, String[] valid, Card c) {
        Predicate<String> is = (v) -> c.isValid(v, sa.getActivatingPlayer(), sa.getHostCard(), sa);
        JsonArray types = new JsonArray(), props = new JsonArray();
        boolean clear = true;
        for (String v : valid) {
            v = v.trim();
            if (is.test(v)) return null;
            int dot = v.indexOf('.');
            String type = dot < 0 ? v : v.substring(0, dot);
            if (!types.contains(new JsonPrimitive(type))) types.add(type);
            if (!is.test(type)) continue;
            List<String> wrong = Arrays.stream(v.substring(dot + 1).split("\\+")).filter(p -> !is.test(type + "." + p)).toList();
            clear &= wrong.size() == 1;
            if (wrong.size() == 1 && !props.contains(new JsonPrimitive(wrong.get(0)))) props.add(wrong.get(0));
        }
        if (!clear) return reason("not_target");
        JsonObject m = reason(props.isEmpty() ? "type" : "prop");
        m.add(props.isEmpty() ? "types" : "props", props.isEmpty() ? types : props);
        return m;
    }
}
