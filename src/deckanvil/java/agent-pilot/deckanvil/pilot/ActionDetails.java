package deckanvil.pilot;

import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import forge.ai.ComputerUtilMana;
import forge.game.GameEntity;
import forge.game.GameObject;
import forge.game.ability.AbilityUtils;
import forge.game.ability.ApiType;
import forge.game.ability.effects.CharmEffect;
import forge.card.CardStateName;
import forge.game.card.Card;
import forge.game.cost.Cost;
import forge.game.cost.CostPayment;
import forge.game.player.Player;
import forge.game.spellability.AbilitySub;
import forge.game.spellability.SpellAbility;
import forge.game.spellability.SpellAbilityStackInstance;
import forge.game.spellability.TargetChoices;
import forge.game.spellability.TargetRestrictions;
import forge.game.staticability.StaticAbilityMustTarget;
import forge.game.zone.ZoneType;
import forge.util.MyRandom;

import java.util.ArrayList;
import java.util.Comparator;
import java.util.HashSet;
import java.util.IdentityHashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Random;
import java.util.Set;
import java.util.function.Function;
import java.util.function.Supplier;

/**
 * 打一張牌（或起動一個異能）時要選的細節：模式、X 值、目標、傷害怎麼分配。
 *
 * <p>describe 把能選的列給 agent，apply 把 agent 的回答套到 SpellAbility 上。這裡只檢查合不合規則、付不付得起，
 * 不問 Forge AI 值不值得打：以前細節由 Forge AI 的 canPlaySa 填，它覺得不值得就不讓打
 * （docs/training-interface.md 的 A5）。順序照 CR 601.2：先選模式和 X，再選目標。</p>
 */
final class ActionDetails {
    /** X 最多列到多少，跟 Forge 的 determineLeftoverMana 一樣。 */
    private static final int MAX_X = 99;

    final SpellAbility sa;
    private final Player me;
    private final StateBuilder sb;
    /** 可以選的 X；這個動作沒有 X 要選時是 null。 */
    private final List<Integer> xs;
    /** 牌上的全部模式，照印的順序；不是選模式的牌時是 null。 */
    private final List<AbilitySub> modes;
    /** 現在能選的模式（例如沒有合法目標的不行）。 */
    private final Set<Integer> openModes = new HashSet<>();
    /** 不是選模式的牌：每組目標。 */
    private final List<Slot> slots = new ArrayList<>();
    private final Map<Integer, List<Slot>> modeSlots = new LinkedHashMap<>();
    /** agent 選好的模式和各自的目標，施放時由 takeModes 交給 Forge。 */
    private List<Pick> picks;

    /** 一組目標：候選的代號 → 對象，和它對哪些 X 合法。 */
    private static final class Slot {
        final SpellAbility s;
        final Map<String, GameObject> byRef = new LinkedHashMap<>();
        final Map<String, JsonObject> candidates = new LinkedHashMap<>();
        final Map<String, List<Integer>> legalAt = new LinkedHashMap<>();
        int min = Integer.MAX_VALUE;
        int max = 0;
        int divide = 0;
        boolean dependsOnX = false;
        private int[] first;

        Slot(SpellAbility s) {
            this.s = s;
        }

        /** 記下 X 是這個值時的數量；回傳候選夠不夠。 */
        boolean observe(Integer x, Map<String, GameObject> legal, Function<GameObject, JsonObject> brief) {
            int lo = s.getMinTargets();
            int hi = s.getMaxTargets();
            Integer div = s.isDividedAsYouChoose() ? s.getDividedValue() : null;
            if (legal.size() < lo) {
                return false;
            }
            int[] now = {lo, hi, div == null ? 0 : div};
            if (first == null) {
                first = now;
            } else if (first[0] != lo || first[1] != hi || first[2] != now[2]) {
                dependsOnX = true;
            }
            min = Math.min(min, lo);
            max = Math.max(max, hi);
            divide = Math.max(divide, now[2]);
            legal.forEach((ref, o) -> {
                byRef.put(ref, o);
                candidates.computeIfAbsent(ref, r -> brief.apply(o));
                legalAt.computeIfAbsent(ref, r -> new ArrayList<>()).add(x);
            });
            return true;
        }
    }

    /** 這個動作的說明，在還沒選任何東西時取的；選過模式之後，Forge 會把選的模式接在後面。 */
    String label;

    private record Pick(int mode, List<TargetChoices> targets) { }

    private ActionDetails(SpellAbility sa, Player me, StateBuilder sb, List<Integer> xs, List<AbilitySub> modes) {
        this.sa = sa;
        this.me = me;
        this.sb = sb;
        this.xs = xs;
        this.modes = modes;
    }

    // ------------------------------------------------------------------ 判斷

    static boolean isModal(SpellAbility sa) {
        return sa.getApi() == ApiType.Charm;
    }

    /** X 是不是玩家自己選的（有些牌的 X 是算出來的，例如「X 是目標的數量」）。 */
    static boolean choosesX(SpellAbility sa) {
        Cost cost = sa.getPayCosts();
        return cost != null && cost.hasXInAnyCostPart() && "Count$xPaid".equals(sa.getSVar("X"));
    }

    /** 少數的牌由對手或隨機決定模式、目標，沒有東西給 agent 選，細節照舊交給 Forge AI 填。 */
    static boolean leftToForge(SpellAbility sa) {
        if (isModal(sa)) {
            if (sa.hasParam("Random") || sa.hasParam("Chooser")) {
                return true;
            }
            for (AbilitySub mode : sa.getAdditionalAbilityList("Choices")) {
                if (chosenByOthers(mode)) {
                    return true;
                }
            }
        }
        return chosenByOthers(sa);
    }

    /**
     * 只因「由某位玩家替我選目標」才交給 Forge 的動作：替每組目標定下選的人（選得出來的第一位），
     * 施放時 Forge 會清掉目標、交給那位玩家的控制器選。隨機的目標或模式不算，回傳 false。
     */
    /** 交給 Forge 只是因為目標由別的玩家選（不是隨機、不是別人選模式），駕駛自己沒有細節要選。 */
    static boolean othersPickTargets(SpellAbility sa) {
        if (!leftToForge(sa) || (isModal(sa) && (sa.hasParam("Random") || sa.hasParam("Chooser")))) return false;
        if (isModal(sa)) return false; // 模式還是駕駛要選的，目前沒辦法跟別人選的目標一起問
        for (SpellAbility s : targetSlots(sa)) {
            TargetRestrictions tr = s.getTargetRestrictions();
            if (tr == null || tr.isRandomTarget()) return false;
            if (!s.hasParam("TargetingPlayer")) return false; // 跟別人選的目標混在一起的自己的目標，也還沒辦法一起問
        }
        return true;
    }

    static boolean deferTargets(SpellAbility sa) {
        if (!othersPickTargets(sa)) return false;
        for (SpellAbility s : targetSlots(sa)) {
            if (!s.hasParam("TargetingPlayer")) continue;
            Player pick = null;
            for (Player p : AbilityUtils.getDefinedPlayers(s.getHostCard(), s.getParam("TargetingPlayer"), s)) {
                s.setTargetingPlayer(p);
                if (s.getTargetRestrictions().hasCandidates(s)) {
                    pick = p;
                    break;
                }
            }
            if (pick == null) return false;
            s.setTargetingPlayer(pick);
        }
        return true;
    }

    /** 每一組要指定的目標都至少有一個合法對象。 */
    static boolean hasTargets(SpellAbility sa) {
        for (SpellAbility s : targetSlots(sa)) {
            TargetRestrictions tr = s.getTargetRestrictions();
            if (tr == null || tr.getMinTargets(s.getHostCard(), s) == 0) continue;
            if (s.hasParam("TargetingPlayer")) {
                // 由某位玩家替我選目標：選的人還沒定，看可能選的玩家裡有沒有人選得出來
                Player before = s.getTargetingPlayer();
                boolean any = false;
                for (Player p : AbilityUtils.getDefinedPlayers(s.getHostCard(), s.getParam("TargetingPlayer"), s)) {
                    s.setTargetingPlayer(p);
                    any |= tr.hasCandidates(s);
                }
                s.setTargetingPlayer(before);
                if (!any) return false;
            } else if (!tr.hasCandidates(s)) {
                return false;
            }
        }
        return true;
    }

    private static boolean chosenByOthers(SpellAbility sa) {
        for (SpellAbility s : targetSlots(sa)) {
            TargetRestrictions tr = s.getTargetRestrictions();
            if (tr == null || tr.isRandomTarget() || s.hasParam("TargetingPlayer") || s.getTargetingPlayer() != null) {
                return true;
            }
        }
        return false;
    }

    static List<SpellAbility> targetSlots(SpellAbility sa) {
        List<SpellAbility> out = new ArrayList<>();
        for (SpellAbility s = sa; s != null; s = s.getSubAbility()) {
            if (s.usesTargeting()) {
                out.add(s);
            }
        }
        return out;
    }

    // ------------------------------------------------------------------ 列出能選的

    /** Forge 檢查付不付得起時，每看一個法術力來源就抽一次亂數。列選項和檢查回答用另外的亂數，
     *  這一局後面的洗牌和 Forge AI 的決定才不會因為多問了幾次就不一樣。 */
    static <T> T withoutGameRandom(Supplier<T> work) {
        Random game = MyRandom.getRandom();
        MyRandom.setRandom(new Random(0));
        trials++;
        try {
            return work.get();
        } finally {
            trials--;
            MyRandom.setRandom(game);
        }
    }

    private static int trials;

    /** 正在試算（列動作、算費用、檢查答案），還沒真的施放：這時 Forge 要玩家做的選擇不拿去問駕駛。 */
    static boolean trying() {
        return trials > 0;
    }

    /**
     * 當成正在施放 sa 來算。牌上「有沒有付增幅」看的是牌記得的施放（castSA），而 Forge 檢查能不能施放時會把它
     * 設成正在查的版本、查完不還原：同一張牌列完付增幅的版本後，不付的也會被當成有付，目標數量就反了
     * （Bloodchief's Thirst）。算完放回去。
     * 歷險、雙面、分割的牌也先翻到要施放的那一面：費用和加減費看的是那一面（Hearth Elemental 自己的減費不能算到 Stoke Genius 上，
     * Thalia 要算 Free the Fae 不是生物），Forge 施放時才翻。
     */
    static <T> T asCast(SpellAbility sa, Supplier<T> work) {
        if (!sa.isSpell()) return work.get();
        Card host = sa.getHostCard();
        SpellAbility before = host.getCastSA();
        CardStateName face = host.getCurrentStateName();
        CardStateName cast = sa.getCardStateName();
        boolean flip = cast != null && cast != face && !host.isInPlay() && !host.isFaceDown() && host.hasState(cast);
        host.setCastSA(sa);
        if (flip) host.setState(cast, false);
        try {
            return work.get();
        } finally {
            if (flip) host.setState(face, false);
            host.setCastSA(before);
        }
    }

    /** 算出這個動作能選的細節；現在沒有合法的選法時回傳 null。 */
    static ActionDetails of(SpellAbility sa, Player me, StateBuilder sb, Function<GameEntity, JsonObject> entityRef) {
        Runnable restore = remember(sa);
        try {
            return asCast(sa, () -> withoutGameRandom(() -> read(sa, me, sb, entityRef)));
        } finally {
            restore.run();
        }
    }

    /** Forge AI 考慮過這個動作時，會把它想選的模式、目標、X 留在上面。列選項時會清掉，看完要放回去，
     *  不然把這題交還給 Forge AI 時，它的決定會跟沒列過選項時不一樣。 */
    private static Runnable remember(SpellAbility sa) {
        Integer x = sa.getXManaCostPaid();
        List<AbilitySub> chosen = sa.getChosenList();
        AbilitySub next = sa.getSubAbility();
        Map<SpellAbility, TargetChoices> targets = new IdentityHashMap<>();
        targetSlots(sa).forEach(s -> targets.put(s, s.getTargets()));
        if (isModal(sa)) {
            sa.getAdditionalAbilityList("Choices").forEach(m -> targetSlots(m).forEach(s -> targets.put(s, s.getTargets())));
        }
        return () -> {
            sa.setXManaCostPaid(x);
            if (isModal(sa)) {
                sa.setChosenList(chosen);
                sa.setSubAbility(next);
            }
            targets.forEach(SpellAbility::setTargets);
        };
    }

    private static ActionDetails read(SpellAbility sa, Player me, StateBuilder sb, Function<GameEntity, JsonObject> entityRef) {
        List<Integer> xs = choosesX(sa) ? xValues(sa, me) : null;
        boolean modal = isModal(sa);
        ActionDetails d = new ActionDetails(sa, me, sb, xs, modal ? sa.getAdditionalAbilityList("Choices") : null);
        d.reset();
        d.label = sa.toString();
        Function<GameObject, JsonObject> brief = o -> o instanceof SpellAbility on ? d.stackRef(on) : entityRef.apply((GameEntity) o);
        if (modal) {
            return d.readModes(brief) ? d : null;
        }
        for (SpellAbility s : targetSlots(sa)) {
            d.slots.add(new Slot(s));
        }
        if (d.slots.isEmpty()) {
            return xs != null && xs.isEmpty() ? null : d;
        }
        if (!d.readSlots(d.slots, brief, true)) {
            return null;
        }
        return d;
    }

    /** 可以選的 X：下限到付得起的上限。 */
    private static List<Integer> xValues(SpellAbility sa, Player me) {
        Cost cost = sa.getPayCosts();
        sa.setXManaCostPaid(null);
        int max = MAX_X;
        if (sa.hasParam("XMax")) {
            max = Math.min(max, AbilityUtils.calculateAmount(sa.getHostCard(), sa.getParam("XMax"), sa));
        }
        Integer other = cost.getMaxForNonManaX(sa, me, false); // 例如鵬洛客的 -X：最多是忠誠度
        int[] range = AgentCosts.xRange(sa, me); // Nethergoyf 的逃脫：X 張牌要湊得出四種類別。Forge 對這種費用只會算出 0
        if (range != null) {
            max = Math.min(max, range[1]);
        } else if (other != null) {
            max = Math.min(max, other);
        }
        boolean mana = sa.costHasManaX();
        List<Integer> out = new ArrayList<>();
        for (int x = Math.max(mana ? cost.getCostMana().getXMin() : 0, range == null ? 0 : range[0]); x <= max; x++) {
            if (x > 0 && mana && !ComputerUtilMana.canPayManaCost(sa, me, x, false)) {
                break;
            }
            out.add(x);
        }
        sa.setXManaCostPaid(null);
        return out;
    }

    /** 讀出每組目標的數量和候選。候選會隨 X 改變（例如「法術力值為 X 的目標」），所以每個 X 各看一次；
     *  dropX 是把湊不齊目標的 X 拿掉。回傳有沒有合法的選法。 */
    private boolean readSlots(List<Slot> group, Function<GameObject, JsonObject> brief, boolean dropX) {
        if (xs == null) {
            for (Slot slot : group) {
                slot.s.clearTargets();
                if (!slot.observe(null, legalTargets(slot.s), brief)) {
                    return false;
                }
            }
            return true;
        }
        boolean any = false;
        for (Integer x : new ArrayList<>(xs)) {
            sa.setXManaCostPaid(x);
            List<Map<String, GameObject>> legal = new ArrayList<>();
            boolean enough = true;
            for (Slot slot : group) {
                slot.s.clearTargets();
                Map<String, GameObject> m = legalTargets(slot.s);
                legal.add(m);
                enough &= m.size() >= slot.s.getMinTargets();
            }
            if (!enough) {
                if (dropX) {
                    xs.remove(x);
                }
                continue;
            }
            any = true;
            for (int i = 0; i < group.size(); i++) {
                group.get(i).observe(x, legal.get(i), brief);
            }
        }
        sa.setXManaCostPaid(null);
        return any;
    }

    private boolean readModes(Function<GameObject, JsonObject> brief) {
        Set<AbilitySub> open = new HashSet<>();
        if (xs == null) {
            open.addAll(CharmEffect.makePossibleOptions(sa));
        } else {
            for (Integer x : xs) { // 有些模式選夠大的 X 才有合法目標
                sa.setXManaCostPaid(x);
                open.addAll(CharmEffect.makePossibleOptions(sa));
            }
            sa.setXManaCostPaid(null);
        }
        for (int i = 0; i < modes.size(); i++) {
            AbilitySub mode = modes.get(i);
            mode.setSVar("CharmOrder", String.valueOf(i + 1)); // chainAbilities 照這個排；上面列的時候會跳過不能選的
            if (!open.contains(mode)) {
                continue;
            }
            mode.setActivatingPlayer(me);
            List<Slot> group = new ArrayList<>();
            for (SpellAbility s : targetSlots(mode)) {
                s.setActivatingPlayer(me);
                group.add(new Slot(s));
            }
            if (group.isEmpty() || readSlots(group, brief, false)) {
                openModes.add(i);
                modeSlots.put(i, group);
            }
        }
        if (xs != null && xs.isEmpty()) {
            return false;
        }
        if (!sa.hasParam("CanRepeatModes")) {
            return openModes.size() >= Math.max(1, modeRange()[0]);
        }
        return !openModes.isEmpty();
    }

    /** 要選幾個模式：{最少, 最多}。雪之季那種「共五個 {P}」的，最多是 {P} 的總數。 */
    private int[] modeRange() {
        if (sa.isEntwine()) {
            return new int[] {modes.size(), modes.size()};
        }
        Card host = sa.getHostCard();
        int num = AbilityUtils.calculateAmount(host, sa.getParamOrDefault("CharmNum", "1"), sa);
        int min = sa.hasParam("MinCharmNum") ? AbilityUtils.calculateAmount(host, sa.getParam("MinCharmNum"), sa) : num;
        if (!sa.hasParam("CanRepeatModes")) {
            num = Math.min(num, openModes.size());
        }
        return new int[] {min, num};
    }

    private static int pawprints(AbilitySub mode) {
        return mode.hasParam("Pawprint") ? AbilityUtils.calculateAmount(mode.getHostCard(), mode.getParam("Pawprint"), mode) : 0;
    }

    /** 現在合法的目標，代號 → 對象。牌用 id、玩家用 p0／p1、堆疊上的咒語和異能用 s1、s2（s1 最先結算）。 */
    private Map<String, GameObject> legalTargets(SpellAbility s) {
        Map<String, GameObject> out = new LinkedHashMap<>();
        TargetRestrictions tr = s.getTargetRestrictions();
        for (GameEntity e : tr.getAllCandidates(s, false)) {
            if (e instanceof Card c && c.isInZone(ZoneType.Stack)) {
                continue; // 堆疊上的咒語要指定的是咒語本身，在下面列
            }
            if (s.canTarget(e)) {
                out.put(e instanceof Card c ? String.valueOf(c.getId()) : sb.ref((Player) e), e);
            }
        }
        if (tr.getZone().contains(ZoneType.Stack)) {
            int i = 0;
            for (SpellAbilityStackInstance si : me.getGame().getStack()) {
                i++;
                if (s.canTargetSpellAbility(si.getSpellAbility())) {
                    out.put("s" + i, si.getSpellAbility());
                }
            }
        }
        return out;
    }

    private JsonObject stackRef(SpellAbility on) {
        int i = 0;
        for (SpellAbilityStackInstance si : me.getGame().getStack()) {
            i++;
            if (si.getSpellAbility() == on) {
                Card src = si.getSourceCard();
                boolean shown = src != null && sb.visible(src);
                if (shown) {
                    sb.noteText(src);
                }
                JsonObject m = new JsonObject();
                m.addProperty("ref", "s" + i);
                m.addProperty("text", (shown ? src.getName() : "看不到的牌") + "（" + (si.getActivatingPlayer() == me ? "你的" : "對手的")
                        + (on.isSpell() ? "咒語" : "異能") + "，堆疊第 " + i + " 個）");
                return m;
            }
        }
        throw new IllegalStateException("堆疊上沒有這個目標");
    }

    // ------------------------------------------------------------------ 描述

    /** 把能選的寫進送給 agent 的動作。 */
    void describe(JsonObject action) {
        if (xs != null) {
            action.add("x", ints(xs));
        }
        if (modes == null) {
            if (!slots.isEmpty()) {
                action.add("targets", describe(slots));
            }
            return;
        }
        Integer before = sa.getXManaCostPaid();
        if (xs != null && !xs.isEmpty()) {
            sa.setXManaCostPaid(xs.get(xs.size() - 1)); // 「選 X 個」的上限看最大的 X
        }
        int[] range = modeRange();
        sa.setXManaCostPaid(before);
        JsonObject m = new JsonObject();
        m.addProperty("min", range[0]);
        m.addProperty("max", range[1]);
        if (sa.hasParam("CanRepeatModes")) {
            m.addProperty("repeat", true);
        }
        JsonArray options = new JsonArray();
        for (int i : modeSlots.keySet()) {
            AbilitySub mode = modes.get(i);
            JsonObject o = new JsonObject();
            o.addProperty("mode", i);
            o.addProperty("text", text(mode.hasParam("SpellDescription") ? mode.getParam("SpellDescription") : mode.getDescription()));
            if (mode.hasParam("ModeCost")) {
                o.addProperty("cost", new Cost(mode.getParam("ModeCost"), false).toSimpleString());
            }
            if (mode.hasParam("Pawprint")) {
                o.addProperty("pawprints", pawprints(mode));
            }
            if (!modeSlots.get(i).isEmpty()) {
                o.add("targets", describe(modeSlots.get(i)));
            }
            options.add(o);
        }
        m.add("options", options);
        action.add("modes", m);
    }

    private JsonArray describe(List<Slot> group) {
        JsonArray out = new JsonArray();
        for (int i = 0; i < group.size(); i++) {
            Slot slot = group.get(i);
            JsonObject o = new JsonObject();
            o.addProperty("slot", i);
            o.addProperty("min", slot.min);
            o.addProperty("max", slot.max);
            if (slot.s.isDividedAsYouChoose()) {
                o.addProperty("divide", slot.divide);
            }
            if (slot.dependsOnX) {
                o.addProperty("depends_on_x", true);
            }
            String d = slot.s.getDescription();
            if (d != null && !d.isBlank()) {
                o.addProperty("for", d.trim());
            }
            JsonArray cands = new JsonArray();
            slot.candidates.forEach((ref, brief) -> {
                JsonObject c = brief.deepCopy();
                List<Integer> at = slot.legalAt.get(ref);
                if (xs != null && at.size() < xs.size()) {
                    c.add("x", ints(at)); // 只有選這些 X 時才合法
                }
                cands.add(c);
            });
            o.add("candidates", cands);
            out.add(o);
        }
        return out;
    }

    private String text(String s) {
        String name = sa.getHostCard().getName();
        return s == null ? "" : s.replace("CARDNAME", name).replace("NICKNAME", name).replace("\\n", " ").trim();
    }

    private static JsonArray ints(List<Integer> values) {
        JsonArray a = new JsonArray();
        values.forEach(a::add);
        return a;
    }

    private static String list(List<Integer> values) {
        int lo = values.get(0);
        int hi = values.get(values.size() - 1);
        if (values.size() > 2 && hi - lo == values.size() - 1) {
            return lo + "～" + hi;
        }
        List<String> s = new ArrayList<>();
        values.forEach(v -> s.add(String.valueOf(v)));
        return String.join("、", s);
    }

    // ------------------------------------------------------------------ 套用回答

    /** 模式、X、目標合起來只剩一種合法的填法時，回傳那個答案；還有得選就是 null。「最多一個目標」可以不選，算有得選。 */
    JsonObject onlyAnswer() {
        if (xs != null && xs.size() != 1) return null;
        JsonArray picked = new JsonArray();
        List<Slot> all = new ArrayList<>(slots);
        if (modes != null) {
            if (sa.hasParam("CanRepeatModes") || sa.hasParam("Pawprint") || modeRange()[0] < openModes.size()) return null;
            for (int i : modeSlots.keySet()) {
                picked.add(i);
                all.addAll(modeSlots.get(i));
            }
        }
        JsonArray groups = new JsonArray();
        for (Slot slot : all) {
            boolean divide = slot.s.isDividedAsYouChoose();
            if (slot.dependsOnX || slot.min != slot.max || slot.candidates.size() != slot.min || (divide && slot.min != 1)) return null;
            JsonArray refs = new JsonArray();
            for (String ref : slot.candidates.keySet()) {
                for (int i = 0; i < (divide ? slot.divide : 1); i++) refs.add(ref);
            }
            groups.add(refs);
        }
        JsonObject out = new JsonObject();
        out.add("modes", picked);
        out.add("targets", groups);
        if (xs != null) out.addProperty("x", xs.get(0));
        return out;
    }

    /** 套用 agent 的回答。成功回傳 null；失敗回傳原因，選過的東西都清掉。 */
    String apply(JsonObject ans) {
        return apply(ans, true);
    }

    /** 觸發入堆疊只選模式和目標，不再收取來源牌的施放費用。 */
    String apply(JsonObject ans, boolean checkPayment) {
        reset();
        String err = null;
        try {
            err = asCast(sa, () -> withoutGameRandom(() -> choose(ans, checkPayment)));
            return err;
        } catch (RuntimeException e) {
            err = "錯誤";
            throw e;
        } finally {
            if (err != null) {
                reset();
            }
        }
    }

    private String choose(JsonObject ans, boolean checkPayment) {
        if (xs == null && modes == null && slots.isEmpty()) {
            // 列選項時還不知道模型會保留哪些來源。
            if (ManaPlan.requested(ans)) {
                return affordable(sa, me) ? null : "付不起：指定的來源或保留的顏色讓剩餘法術力不足";
            }
            return null;
        }
        if (xs != null) {
            JsonElement x = ans.get("x");
            if (x == null || x.isJsonNull()) {
                return "這個動作要選 X：x 可以是 " + list(xs);
            }
            if (!xs.contains(x.getAsInt())) {
                return "X 不能是 " + x.getAsInt() + "，可以是 " + list(xs);
            }
            sa.setXManaCostPaid(x.getAsInt());
        }
        JsonArray groups = PlayerControllerAgent.arr(ans, "targets");
        String err = modes == null ? chooseTargets(targetSlots(sa), slots, groups, 0) : chooseModes(PlayerControllerAgent.arr(ans, "modes"), groups);
        if (err != null) {
            return err;
        }
        if (!me.getGame().getStack().hasLegalTargeting(sa)) {
            return "這組目標不合法";
        }
        if (!StaticAbilityMustTarget.meetsMustTargetRestriction(sa)) {
            return "場上有效果規定一定要指定某個目標（例如旗手），這組目標沒有選它";
        }
        return !checkPayment || affordable(sa, me) ? null : "付不起：選這些模式、X 值和目標之後，費用超過你能付的（例如靠被指定的生物產生法術力時，Forge 可能不讓它付）";
    }

    /** 只看付不付得起。ComputerUtilCost.canPayCost 還會加上 AI 自己的考量（例如不想付守護的費用），不能用。
     *  橫置生物或神器來付的費用，見 PlayerControllerAgent.chooseCardsForConvokeOrImprovise。 */
    static boolean affordable(SpellAbility sa, Player me) {
        return ComputerUtilMana.canPayManaCost(sa.getPayCosts(), sa, me, 0, false)
                && CostPayment.canPayAdditionalCosts(sa.getPayCosts(), sa, false, me)
                && AgentCosts.enoughEvidence(sa, me);
    }

    private String chooseModes(JsonArray answer, JsonArray groups) {
        int[] range = modeRange();
        String need = "這個動作要選模式：modes 要" + (range[0] == range[1] ? "剛好 " + range[0] : "有 " + range[0] + "～" + range[1]) + " 個";
        boolean repeat = sa.hasParam("CanRepeatModes");
        List<Integer> picked = new ArrayList<>();
        int paws = 0;
        for (JsonElement e : answer) {
            int i = e.getAsInt();
            if (!openModes.contains(i)) {
                return "模式 " + i + " 不在可以選的清單裡";
            }
            if (!repeat && picked.contains(i)) {
                return "模式 " + i + " 不能選兩次";
            }
            picked.add(i);
            paws += pawprints(modes.get(i));
        }
        if (sa.hasParam("Pawprint")) {
            if (paws > range[1]) {
                return "選的模式總共要 " + paws + " 個 {P}，最多 " + range[1] + " 個";
            }
        } else if (picked.size() < range[0] || picked.size() > range[1]) {
            return need + "，選了 " + picked.size() + " 個";
        }
        // 回答裡的目標照 modes 的順序排；Forge 照牌上印的順序結算，所以目標要跟著換順序
        List<Integer> order = new ArrayList<>();
        List<Integer> offset = new ArrayList<>();
        int total = 0;
        for (int i = 0; i < picked.size(); i++) {
            order.add(i);
            offset.add(total);
            total += modeSlots.get(picked.get(i)).size();
        }
        if (groups.size() != total) {
            return "你選的模式總共有 " + total + " 組目標，targets 必須是 " + total + " 個陣列";
        }
        order.sort(Comparator.comparing(picked::get));
        List<AbilitySub> chain = new ArrayList<>();
        order.forEach(i -> chain.add(modes.get(picked.get(i))));
        CharmEffect.chainAbilities(sa, chain); // 複製一份接在後面，跟真的施放時一樣，費用和「不同的目標」才算得對
        List<SpellAbility> chained = targetSlots(sa);
        List<Pick> done = new ArrayList<>();
        int at = 0;
        for (int i : order) {
            List<Slot> group = modeSlots.get(picked.get(i));
            List<SpellAbility> mine = chained.subList(at, at + group.size());
            String err = chooseTargets(mine, group, groups, offset.get(i));
            if (err != null) {
                return err;
            }
            List<TargetChoices> targets = new ArrayList<>();
            mine.forEach(s -> targets.add(s.getTargets()));
            done.add(new Pick(picked.get(i), targets));
            at += group.size();
        }
        picks = done;
        if (sa.isEntwine()) {
            takeModes(sa); // 付了交織就是全選，施放時 Forge 不會再問，目標要先放到模式上
        }
        return null;
    }

    /** 依序套用每組目標。offset 是第一組在回答裡的位置。 */
    private String chooseTargets(List<SpellAbility> abilities, List<Slot> group, JsonArray groups, int offset) {
        if (modes == null && groups.size() != group.size() && !group.isEmpty()) {
            return "這個動作有 " + group.size() + " 組目標，targets 必須是 " + group.size() + " 個陣列";
        }
        for (SpellAbility s : abilities) {
            s.clearTargets(); // 順便依 X 算出要分配的總數
        }
        for (int i = 0; i < group.size(); i++) {
            String err = chooseTargets(abilities.get(i), group.get(i), groups.get(offset + i), offset + i);
            if (err != null) {
                return err;
            }
        }
        return null;
    }

    private String chooseTargets(SpellAbility s, Slot slot, JsonElement answer, int index) {
        JsonArray refs = new JsonArray();
        if (answer.isJsonArray()) {
            refs = answer.getAsJsonArray();
        } else {
            refs.add(answer);
        }
        Map<String, Integer> counts = new LinkedHashMap<>();
        for (JsonElement r : refs) {
            String ref = r.getAsString();
            if (!slot.byRef.containsKey(ref)) {
                return "第 " + index + " 組目標 " + r + " 不在候選清單裡";
            }
            counts.merge(ref, 1, Integer::sum);
        }
        for (String ref : counts.keySet()) {
            GameObject o = slot.byRef.get(ref);
            if (!(o instanceof SpellAbility on ? s.canTargetSpellAbility(on) : s.canTarget(o))) {
                List<Integer> at = slot.legalAt.get(ref);
                Integer x = sa.getXManaCostPaid();
                return "第 " + index + " 組目標 " + ref + " 不合法" + (xs != null && !at.contains(x)
                        ? "：X 要是 " + list(at) : "（跟這次選的其他目標衝突，或超過總數的限制）");
            }
            s.getTargets().add(o);
        }
        if (!s.isTargetNumberValid()) {
            int lo = s.getMinTargets();
            int hi = s.getMaxTargets();
            return "第 " + index + " 組要選 " + (lo == hi ? lo : lo + "～" + hi) + " 個目標，選了 " + counts.size() + " 個";
        }
        if (s.isDividedAsYouChoose() && !counts.isEmpty()) {
            int total = s.getDividedValue() == null ? 0 : s.getDividedValue();
            int sum = counts.values().stream().mapToInt(Integer::intValue).sum();
            if (sum != total) {
                return "第 " + index + " 組要把 " + total + " 點分配給選的目標：同一個目標寫幾次就是幾點，總共要寫 " + total + " 個，寫了 " + sum + " 個";
            }
            counts.forEach((ref, n) -> s.addDividedAllocation(slot.byRef.get(ref), n));
        }
        return null;
    }

    /** 清掉這個動作上選過的東西，回到還沒選的樣子。 */
    void reset() {
        picks = null;
        if (xs != null) {
            sa.setXManaCostPaid(null);
        }
        if (modes == null) {
            targetSlots(sa).forEach(SpellAbility::clearTargets);
            return;
        }
        sa.setChosenList(null);
        sa.setSubAbility(null);
        modes.forEach(m -> targetSlots(m).forEach(SpellAbility::clearTargets));
    }

    /**
     * 施放時 Forge 問要選哪些模式（CharmEffect.makeChoices）：把選好的模式連同目標交出去。只給一次；不是選模式的動作回傳 null。
     * now 是正要施放的那一個：牌移到堆疊時來源換成新的物件，所以從它身上重新拿模式，不用之前那一份。
     */
    List<AbilitySub> takeModes(SpellAbility now) {
        if (picks == null) {
            return null;
        }
        List<AbilitySub> all = now.getAdditionalAbilityList("Choices");
        List<AbilitySub> out = new ArrayList<>();
        for (Pick p : picks) {
            AbilitySub mode = all.get(p.mode);
            if (out.contains(mode)) {
                mode = (AbilitySub) mode.copy(me); // 同一個模式選兩次，各有各的目標
            }
            List<SpellAbility> abilities = targetSlots(mode);
            for (int i = 0; i < abilities.size(); i++) {
                abilities.get(i).clearTargets();
                abilities.get(i).setTargets(p.targets.get(i).clone());
            }
            out.add(mode);
        }
        picks = null;
        return out;
    }
}
