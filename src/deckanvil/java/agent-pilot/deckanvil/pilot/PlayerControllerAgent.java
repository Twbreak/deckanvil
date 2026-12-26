package deckanvil.pilot;

import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import forge.LobbyPlayer;
import forge.game.mana.ManaConversionMatrix;
import forge.game.cost.CostPartMana;
import forge.util.ITriggerEvent;
import forge.StaticData;
import forge.card.ColorSet;
import forge.card.ICardFace;
import forge.card.MagicColor;
import forge.ai.ComputerUtilCost;
import forge.game.card.CardState;
import forge.game.card.CounterType;
import forge.game.cost.Cost;
import forge.game.cost.CostPayment;
import forge.game.keyword.KeywordInterface;
import forge.game.staticability.StaticAbility;
import com.google.common.collect.ListMultimap;
import java.util.Collection;
import forge.card.mana.ManaCost;
import forge.card.mana.ManaCostShard;
import forge.ai.AiPlayDecision;
import forge.ai.ComputerUtil;
import forge.ai.ComputerUtilAbility;
import forge.ai.ComputerUtilCard;
import forge.ai.ComputerUtilMana;
import forge.ai.PlayerControllerAi;
import forge.game.Game;
import forge.game.keyword.Keyword;
import forge.game.GameActionUtil;
import forge.game.GameEntity;
import forge.game.GameObject;
import forge.game.card.Card;
import forge.game.card.CardLists;
import forge.ai.AiCostDecision;
import forge.game.cost.CostDecisionMakerBase;
import forge.game.cost.CostAdjustment;
import forge.game.cost.CostBehold;
import forge.game.cost.CostBeholdExile;
import forge.game.cost.CostDiscard;
import forge.game.cost.CostPart;
import forge.game.replacement.ReplacementEffect;
import forge.game.spellability.TargetChoices;
import java.util.function.Predicate;
import forge.game.cost.CostSacrifice;
import forge.game.cost.CostPayLife;
import forge.game.cost.CostUntap;
import forge.game.cost.CostTap;
import forge.game.cost.CostPutCounter;
import forge.game.cost.CostTapType;
import forge.game.cost.CostReturn;
import forge.game.cost.CostExile;
import forge.game.cost.PaymentDecision;
import forge.game.player.PlayerActionConfirmMode;
import forge.game.trigger.WrappedAbility;
import forge.game.card.CardCollection;
import forge.game.card.CardCollectionView;
import forge.game.card.CardView;
import forge.game.combat.Combat;
import forge.game.combat.CombatUtil;
import forge.game.mana.ManaCostBeingPaid;
import forge.game.phase.PhaseHandler;
import forge.game.phase.PhaseType;
import forge.game.player.DelayedReveal;
import forge.game.player.Player;
import forge.game.player.PlayerView;
import forge.game.spellability.AbilitySub;
import forge.game.spellability.OptionalCostValue;
import forge.game.spellability.SpellAbility;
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

/**
 * LLM 駕駛的控制器：調度、主要動作（含目標）、攻擊、阻擋交給外部 agent，其餘全部沿用 Forge AI。
 * agent 的回答一律在這裡重新驗證；無效就重問一次，再無效就交給 super（Forge AI）。
 */
public class PlayerControllerAgent extends PlayerControllerAi {
    // 評測用：只有指定的駕駛座位使用本控制器。無法完成必要選擇時中止，禁止靜默代打。
    private static final boolean STUDY = "1".equals(System.getenv("DECKANVIL_STRICT_PILOT"));
    private static final int MAX_ATTEMPTS = STUDY ? 5 : 2;
    /** 同一個優先權窗口最多問幾次，避免無限迴圈。 */
    private static final int MAX_PER_WINDOW = 15;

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
    private int choiceId = -1;
    /** 駕駛自己決定（或規則上只有一種做法）的選擇數。規則情境的 StrictAgent 用它分辨「駕駛選了」和「退回 Forge AI」。 */
    private int settled;

    public int settled() {
        return settled;
    }

    /** 規則上只剩一種做法，不用問也不算 Forge AI 代選。 */
    private <T> T forced(T value) {
        settled++;
        return value;
    }
    /** 正在列 agent 能選的動作、檢查它的選擇，或付它選的動作的費用：能橫置來付的都可以用。 */
    private boolean agentPays = false;
    private ManaPlan payment;
    /** 駕駛這次出牌寫的付款明細；施放時 payManaCost 照它付。 */
    private ManaPayment explicitPay;
    private String payFailure;
    private boolean paying;
    /** 正在列出能做的動作：這時算「付不付得起」只是試算，不是選擇。 */
    private boolean listing;
    /** 這是這一題最後一次重問：付款再寫錯就替駕駛補（ManaPayment.repair），不讓整個動作作廢。評測和推演不補。 */
    private boolean lastTry;
    /** 這次替駕駛補的付款（原因和實際的明細），跟著 outcome 送出去記錄。 */
    private JsonObject payFixed;
    /** 正在執行 Forge AI 代選的動作（駕駛委派）：它的付款也由 AI 決定。 */
    private boolean delegatedPlay;

    public PlayerControllerAgent(Game game, Player p, LobbyPlayer lp, Bridge bridge, List<Player> seats, StopPoints stops) {
        super(game, p, lp);
        this.bridge = bridge;
        this.seats = seats;
        this.stops = stops == null ? StopPoints.defaults() : stops;
    }

    private boolean previewing() {
        return bridge instanceof ReplayBridge r && r.previewing();
    }

    // 尚未接到駕駛的選擇不能拿 Forge AI 的答案冒充模型的推演。
    private void requireLiveChoice() {
        if (bridge instanceof ReplayBridge r && r.opponent(getPlayer())) return; // 推演裡對手的選擇本來就由 Forge AI 決定
        if (previewing()) ((ReplayBridge) bridge).unsupported();
        if (STUDY && active() && !listing) throw new IllegalStateException("評測不允許委派未支援的選擇");
    }

    // ------------------------------------------------------------------ 玩家的其他選擇：都問駕駛
    //
    // 原則：真人坐在牌桌上要自己決定的，一律問駕駛，包括猜硬幣、產生法術力時選哪一色。規則上只剩一種做法的不問
    // （numberedOptions／askNumber 會直接回傳，記成 forced）。駕駛委派、重問仍錯或斷線時才退回 Forge AI。

    @Override
    public boolean confirmPayment(CostPart cost, String prompt, SpellAbility sa) {
        Boolean yes = yesNo(sa, prompt == null || prompt.isBlank() ? "要不要支付 " + cost : prompt, "支付", "不支付");
        if (yes != null) return yes;
        requireLiveChoice();
        return super.confirmPayment(cost, prompt, sa);
    }

    @Override
    public boolean confirmReplacementEffect(ReplacementEffect effect, SpellAbility sa, GameEntity affected, String question) {
        Card host = effect.getHostCard();
        String text = (host == null ? "" : "[" + host.getId() + "] " + host.getName() + "：") + clean(question);
        Boolean yes = yesNo(sa, text, "是", "否", host == null ? List.of() : List.of(host));
        if (yes != null) return yes;
        requireLiveChoice();
        return super.confirmReplacementEffect(effect, sa, affected, question);
    }

    @Override
    public ReplacementEffect chooseSingleReplacementEffect(List<ReplacementEffect> choices) {
        List<String> labels = new ArrayList<>();
        List<Card> shown = new ArrayList<>();
        for (ReplacementEffect re : choices) {
            Card host = re.getHostCard();
            if (host != null) shown.add(host);
            labels.add((host == null ? "" : "[" + host.getId() + "] " + host.getName() + "：") + clean(re.getDescription()));
        }
        List<Integer> p = effectOptions(null, "好幾個取代效應都適用，選先套用哪一個", labels, 1, 1, shown);
        if (p != null) return choices.get(p.get(0));
        if (previewing() && choices.size() == 1) return choices.get(0);
        requireLiveChoice();
        return super.chooseSingleReplacementEffect(choices);
    }

    /** 改變咒語或異能的目標（例如 Misdirection）：從合法的新目標選，數量跟原本一樣；optional 時可以不改。 */
    @Override
    public TargetChoices chooseNewTargetsFor(SpellAbility ability, Predicate<GameObject> filter, boolean optional) {
        SpellAbility sa = ability instanceof WrappedAbility w ? w.getWrappedAbility() : ability;
        if (active() && sa.usesTargeting() && sa.getTargetRestrictions() != null && !sa.isDividedAsYouChoose()) {
            int count = Math.max(1, sa.getTargets().size());
            List<GameObject> candidates = new ArrayList<>();
            List<String> labels = new ArrayList<>();
            List<Card> shown = new ArrayList<>();
            List<GameEntity> all = new ArrayList<>(getGame().getPlayers());
            all.addAll(getGame().getCardsIn(ZoneType.Battlefield));
            for (ZoneType z : List.of(ZoneType.Graveyard, ZoneType.Exile)) all.addAll(getGame().getCardsIn(z));
            for (GameEntity e : all) {
                if (!sa.canTarget(e) || (filter != null && !filter.test(e))) continue;
                if (e instanceof Card c && !sb().visible(c)) continue;
                candidates.add(e);
                labels.add(entityRef(e).get("text").getAsString());
                if (e instanceof Card c) shown.add(c);
            }
            Card host = sa.getHostCard();
            String old = sa.getTargets().stream().map(String::valueOf).collect(java.util.stream.Collectors.joining("、"));
            List<Integer> p = candidates.isEmpty() ? null : effectOptions(sa,
                    "改變 " + (host == null ? "" : host.getName()) + " 的目標（原本：" + old + "）"
                            + (optional ? "，不選就不改" : ""),
                    labels, optional ? 0 : Math.min(count, candidates.size()), Math.min(count, candidates.size()), shown);
            if (p != null) {
                if (p.isEmpty()) return null;
                TargetChoices fresh = new TargetChoices();
                for (int i : p) fresh.add(candidates.get(i));
                sa.setTargets(fresh); // Forge 不看回傳值，直接讀咒語身上的目標
                return fresh;
            }
        }
        requireLiveChoice();
        return super.chooseNewTargetsFor(ability, filter, optional);
    }

    /** Forge 的二選一，第一個選項代表 true（照 PlayerControllerHuman）。 */
    private static final Map<BinaryChoiceType, List<String>> BINARY = Map.of(
            BinaryChoiceType.HeadsOrTails, List.of("正面（heads）", "反面（tails）"),
            BinaryChoiceType.TapOrUntap, List.of("橫置", "重置"),
            BinaryChoiceType.OddsOrEvens, List.of("奇數（odds）", "偶數（evens）"),
            BinaryChoiceType.UntapOrLeaveTapped, List.of("重置", "保持橫置"),
            BinaryChoiceType.PlayOrDraw, List.of("先手（play）", "後手（draw）"),
            BinaryChoiceType.LeftOrRight, List.of("左邊", "右邊"),
            BinaryChoiceType.AddOrRemove, List.of("放上指示物", "移除指示物"),
            BinaryChoiceType.IncreaseOrDecrease, List.of("增加", "減少"));

    private Boolean binary(SpellAbility sa, String question, BinaryChoiceType type) {
        List<String> labels = BINARY.get(type);
        if (labels == null) labels = List.of("是", "否");
        List<Integer> p = effectOptions(sa, question, labels, 1, 1, List.of());
        return p == null ? null : p.get(0) == 0;
    }

    @Override
    public boolean chooseBinary(SpellAbility sa, String question, BinaryChoiceType type, Boolean defaultChoice) {
        Boolean b = binary(sa, question, type);
        if (b != null) return b;
        requireLiveChoice();
        return super.chooseBinary(sa, question, type, defaultChoice);
    }

    @Override
    public boolean chooseBinary(SpellAbility sa, String question, BinaryChoiceType type, Map<String, Object> params) {
        Boolean b = binary(sa, question, type);
        if (b != null) return b;
        requireLiveChoice();
        return super.chooseBinary(sa, question, type, params);
    }

    /** 猜硬幣（call）或在好幾次擲硬幣裡選要算哪一次的結果（例如 Krark's Thumb）。 */
    @Override
    public boolean chooseFlipResult(SpellAbility sa, Player flipper, boolean call) {
        List<String> labels = call ? List.of("正面（heads）", "反面（tails）") : List.of("算贏", "算輸");
        String title = call ? "猜硬幣：正面還是反面" : "選要採用的擲硬幣結果";
        List<Integer> p = effectOptions(sa, title, labels, 1, 1, List.of());
        if (p != null) return p.get(0) == 0;
        requireLiveChoice();
        return super.chooseFlipResult(sa, flipper, call);
    }

    /** 付款成功才送 ok。重問仍失敗就不支付，不委派給 Forge AI。 */
    private boolean payOrNot(SpellAbility sa, String question, Cost cost, Iterable<Card> shown) {
        ManaPayment[] plan = {null};
        JsonObject p = new JsonObject();
        if (sa != null && sa.getHostCard() != null) p.addProperty("source", sa.getHostCard().getName());
        p.addProperty("prompt", question);
        JsonObject modes = new JsonObject();
        modes.addProperty("min", 1);
        modes.addProperty("max", 1);
        JsonArray options = new JsonArray();
        String[] labels = {"支付", "不支付"};
        for (int i = 0; i < 2; i++) {
            JsonObject option = new JsonObject();
            option.addProperty("mode", i);
            option.addProperty("text", labels[i]);
            options.add(option);
        }
        modes.add("options", options);
        p.add("modes", modes);
        boolean mana = cost.hasManaCost() && !cost.getTotalMana().isZero();
        if (mana) {
            p.addProperty("pay_cost", cost.getTotalMana().getSimpleString());
            p.add("mana_sources", new ManaPlan(getPlayer()).describe());
        }
        boolean[] yes = {false};
        // 選牌的子決策要在父決策回覆後才送出，沿用施放時的暫存筆記與重播順序。
        int[] pending = cost.getCostParts().stream().anyMatch(AgentCosts::selectable) ? new int[1] : null;
        boolean ok = ask("effect_options", p, answer -> {
            JsonArray picked = arr(answer, "modes");
            if (picked.size() != 1 || !picked.get(0).isJsonPrimitive()) return "modes 要選一個：[0] 支付或 [1] 不支付";
            int i = picked.get(0).getAsInt();
            if (i != 0 && i != 1) return "選項不存在";
            yes[0] = i == 0;
            plan[0] = null;
            if (!yes[0]) return ManaPayment.requested(answer) ? "不支付時 pay 要給 []" : null;
            if (mana) {
                String problem = ManaPayment.parse(answer, getPlayer(), plan);
                if (problem != null && (plan[0] = repairPay(problem, answer, effectCost(cost.getTotalMana(), sa, true), sa, true)) == null) return problem;
            } else if (ManaPayment.requested(answer)) {
                return "不用付法術力時 pay 要給 []";
            }
            payFailure = null;
            if (pending != null) return null;
            if (payWithPlan(cost, sa, plan[0]) && payFailure == null) return null;
            if (mana && payFixed == null && payFailure != null) { // 明細整份檢查過才會動用來源，失敗時還沒付任何東西
                plan[0] = repairPay(payFailure, answer, effectCost(cost.getTotalMana(), sa, true), sa, true);
                if (plan[0] != null) {
                    payFailure = null;
                    if (payWithPlan(cost, sa, plan[0]) && payFailure == null) return null;
                    payFixed = null;
                }
            }
            return payFailure != null ? payFailure : "無法支付這筆費用";
        }, shown, pending);
        if (!ok || pending == null) return ok && yes[0];
        boolean paid = yes[0] && payWithPlan(cost, sa, plan[0]) && payFailure == null;
        JsonObject result = new JsonObject();
        result.addProperty("type", "played");
        result.addProperty("id", pending[0]);
        if (yes[0] && !paid) result.addProperty("error", payFailure != null ? payFailure : "額外費用未付清");
        bridge.send(result);
        return paid;
    }

    /** 現在實際要付的費用：場上的減費、加費都算進去，跟 precheckPay 用同一個算法，題目寫的才會是 Forge 真的要收的。
     *  沒有變動或算不出來時照牌面寫。看目標才知道的減費，選目標之前算不進來。 */
    private String actualCost(SpellAbility sa) {
        Cost cost = sa.getPayCosts();
        String printed = cost.toSimpleString();
        if (!cost.hasManaCost()) return printed;
        pricing = true;
        try {
            Cost raised = CostAdjustment.adjust(cost, sa, false);
            ManaCostBeingPaid plain = new ManaCostBeingPaid(cost.getTotalMana());
            ManaCostBeingPaid need = new ManaCostBeingPaid(raised.getTotalMana());
            CostAdjustment.adjust(need, sa, getPlayer(), null, true, false);
            String was = plain.toManaCost().getSimpleString();
            String now = need.toManaCost().getSimpleString();
            return was.equals(now) || !printed.contains(was) ? printed : printed.replace(was, now); // 只換法術力的部分
        } catch (RuntimeException e) {
            return printed;
        } finally {
            pricing = false;
        }
    }

    @Override
    public CardCollectionView chooseCardsToDelve(int genericAmount, CardCollection grave) {
        CardCollectionView picked = super.chooseCardsToDelve(genericAmount, grave);
        return pricing ? forced(picked) : picked; // 只是算費用，還沒有真的放逐
    }

    private boolean pricing; // 正在算費用：召集、即興要不要橫置是駕駛的選擇，不先扣掉

    /** 出牌的 pay 在回答當下先試付：費用照 Forge 算（含 X、減費、加費），算不出來就留到施放時再檢查。 */
    private String precheckPay(SpellAbility sa, ManaPayment plan) {
        String failedBefore = payFailure;
        payFailure = null;
        try {
            ManaCostBeingPaid need = plan == null ? null : manaNeeded(sa, plan);
            if (payFailure != null) return payFailure; // 召集或即興的牌超過上限
            if (need == null) return null;
            plan.agree(need);
            return plan.precheck(need, sa, getPlayer());
        } finally {
            payFailure = failedBefore;
        }
    }

    /** 這個動作還要付多少法術力。plan 裡用來召集、即興的牌先扣掉，跟真的施放時一樣，不是照 Forge AI 會橫置的牌算。 */
    private ManaCostBeingPaid manaNeeded(SpellAbility sa, ManaPayment plan) {
        Cost cost = sa.getPayCosts();
        if (cost == null || !cost.hasManaCost()) return null;
        boolean wasPaying = agentPays;
        ManaPayment was = explicitPay;
        agentPays = true;
        explicitPay = plan;
        plan.begin();
        try {
            return ActionDetails.asCast(sa, () -> ActionDetails.withoutGameRandom(
                    () -> ComputerUtilMana.calculateManaCost(cost, sa, getPlayer(), true, 0, false)));
        } catch (RuntimeException e) {
            return null;
        } finally {
            agentPays = wasPaying;
            explicitPay = was;
        }
    }

    /** 出牌的付款補成付得清的；它寫的召集、即興照用。 */
    private ManaPayment repairCast(String problem, JsonObject answer, SpellAbility sa) {
        if (!lastTry || sa == null) return null;
        ManaPayment taps = ManaPayment.tapsIn(answer, getPlayer());
        String failedBefore = payFailure;
        ManaCostBeingPaid need = manaNeeded(sa, taps);
        payFailure = failedBefore;
        return repairPay(problem, answer, taps, need, sa, false);
    }

    private ManaPayment repairPay(String problem, JsonObject answer, ManaCostBeingPaid need, SpellAbility sa, boolean effect) {
        return repairPay(problem, answer, ManaPayment.tapsIn(new JsonObject(), getPlayer()), need, sa, effect);
    }

    /** 最後一次重問還是寫錯付款（problem）：替駕駛補成付得清的，記下補了什麼。不是最後一次、或補不出來就回傳 null。 */
    private ManaPayment repairPay(String problem, JsonObject answer, ManaPayment taps, ManaCostBeingPaid need, SpellAbility sa,
                                  boolean effect) {
        if (!lastTry || problem == null || need == null || sa == null) return null;
        ManaPayment fixed = ManaPayment.repair(answer, taps, need, sa, getPlayer(), effect);
        if (fixed == null) return null;
        payFixed = new JsonObject();
        payFixed.addProperty("reason", problem);
        JsonArray items = new JsonArray();
        fixed.describe().forEach(items::add);
        payFixed.add("pay", items);
        return fixed;
    }

    private ManaCostBeingPaid effectCost(ManaCost mana, SpellAbility sa, boolean effect) {
        return ComputerUtilMana.calculateManaCost(new Cost(mana, effect), sa, getPlayer(), false, 0, effect);
    }

    /** 照駕駛的明細付一筆費用（法術力以外的部分照 Forge 的付費流程）。 */
    private boolean payWithPlan(Cost cost, SpellAbility sa, ManaPayment plan) {
        boolean wasPaying = agentPays;
        ManaPayment was = explicitPay;
        agentPays = plan != null;
        explicitPay = plan;
        try {
            return new CostPayment(cost, sa).payComputerCosts(getCostDecisionMaker(getPlayer(), sa, true, ""));
        } finally {
            agentPays = wasPaying;
            explicitPay = was;
        }
    }

    private Boolean yesNo(SpellAbility sa, String question, String yes, String no) {
        return yesNo(sa, question, yes, no, List.of());
    }

    private Boolean yesNo(SpellAbility sa, String question, String yes, String no, Iterable<Card> shown) {
        List<Integer> p = numberedOptions("effect_options", sa, question, List.of(yes, no), 1, 1, shown);
        return p == null ? null : p.get(0) == 0;
    }

    private static String colorLabel(byte c) {
        if (c == MagicColor.WHITE) return "白（W）";
        if (c == MagicColor.BLUE) return "藍（U）";
        if (c == MagicColor.BLACK) return "黑（B）";
        if (c == MagicColor.RED) return "紅（R）";
        if (c == MagicColor.GREEN) return "綠（G）";
        return "無色（C）";
    }

    private static List<Byte> colorsIn(ColorSet colors, boolean colorless) {
        List<Byte> out = new ArrayList<>();
        for (byte c : MagicColor.WUBRG) if (colors.hasAnyColor(c)) out.add(c);
        if (colorless) out.add(MagicColor.COLORLESS);
        return out;
    }

    private Byte pickColor(String message, SpellAbility sa, List<Byte> colors) {
        List<String> labels = new ArrayList<>();
        colors.forEach(c -> labels.add(colorLabel(c)));
        List<Integer> p = effectOptions(sa, message, labels, 1, 1, List.of());
        return p == null ? null : colors.get(p.get(0));
    }

    /** 也包括產生法術力時選哪一色：會影響之後還能打什麼，是玩家的決定。 */
    @Override
    public byte chooseColor(String message, SpellAbility sa, ColorSet colors) {
        List<Byte> list = colorsIn(colors, false);
        Byte c = list.isEmpty() ? null : pickColor(message, sa, list);
        if (c != null) return c;
        requireLiveChoice();
        return super.chooseColor(message, sa, colors);
    }

    @Override
    public byte chooseColorAllowColorless(String message, Card card, ColorSet colors) {
        Byte c = pickColor(message, card == null ? null : card.getFirstSpellAbility(), colorsIn(colors, true));
        if (c != null) return c;
        requireLiveChoice();
        return super.chooseColorAllowColorless(message, card, colors);
    }

    @Override
    public ColorSet chooseColors(String message, SpellAbility sa, int min, int max, ColorSet options) {
        List<Byte> list = colorsIn(options, false);
        if (!list.isEmpty() && max > 0) {
            List<String> labels = new ArrayList<>();
            list.forEach(c -> labels.add(colorLabel(c)));
            List<Integer> p = effectOptions(sa, message, labels, Math.min(min, list.size()), Math.min(max, list.size()), List.of());
            if (p != null) {
                int mask = 0;
                for (int i : p) mask |= list.get(i);
                return ColorSet.fromMask(mask);
            }
        }
        requireLiveChoice();
        return super.chooseColors(message, sa, min, max, options);
    }

    @Override
    public String chooseSomeType(String kindOfType, SpellAbility sa, Collection<String> validTypes, boolean isOptional) {
        List<String> types = new ArrayList<>(validTypes);
        if (!types.isEmpty()) {
            List<String> labels = types;
            String title = "選一個" + kindOfType + "類別";
            if (types.size() > MANY_TYPES) {
                Map<String, String> likely = likelyTypes(types);
                if (!likely.isEmpty()) {
                    types = new ArrayList<>(likely.keySet());
                    labels = new ArrayList<>(likely.values());
                    title += "（全部有 " + validTypes.size() + " 種，只列你的牌組和對手公開的牌有的）";
                }
            }
            List<Integer> p = effectOptions(sa, title, labels, isOptional ? 0 : 1, 1, List.of());
            if (p != null) return p.isEmpty() ? null : types.get(p.get(0));
        }
        requireLiveChoice();
        return super.chooseSomeType(kindOfType, sa, validTypes, isOptional);
    }

    /** 類別超過這麼多種（生物類別有三百多種）時，只列用得到的。 */
    private static final int MANY_TYPES = 40;

    /** 用得到的類別 → 給駕駛看的說明：自己牌組裡的照張數多到少，接著是對手公開的牌有的。只用駕駛本來就知道的資訊。 */
    private Map<String, String> likelyTypes(List<String> valid) {
        Map<String, Integer> mine = new LinkedHashMap<>();
        forge.deck.Deck deck = getPlayer().getRegisteredPlayer().getDeck();
        if (deck != null && !deck.getMain().isEmpty()) {
            for (Map.Entry<forge.item.PaperCard, Integer> e : deck.getMain()) {
                if (e.getKey().getRules().getType().hasAllCreatureTypes()) continue;
                for (String t : e.getKey().getRules().getType().getCreatureTypes()) mine.merge(t, e.getValue(), Integer::sum);
            }
        }
        for (Card c : getPlayer().getCardsIn(ZoneType.Battlefield)) {
            if (c.getType().hasAllCreatureTypes()) continue; // 化形有全部的類別，列了等於沒篩
            for (String t : c.getType().getCreatureTypes()) mine.putIfAbsent(t, 0); // 衍生物
        }
        Map<String, String> out = new LinkedHashMap<>();
        mine.entrySet().stream().sorted((a, b) -> b.getValue() - a.getValue()).filter(e -> valid.contains(e.getKey()))
                .forEach(e -> out.put(e.getKey(), e.getKey() + (e.getValue() == 0 ? "（你的場上有）" : "（你的牌組有 " + e.getValue() + " 張）")));
        for (Player other : getPlayer().getOpponents()) {
            for (ZoneType z : List.of(ZoneType.Battlefield, ZoneType.Graveyard, ZoneType.Exile)) {
                for (Card c : other.getCardsIn(z)) {
                    if (!sb().visible(c) || c.getType().hasAllCreatureTypes()) continue;
                    for (String t : c.getType().getCreatureTypes()) {
                        if (valid.contains(t)) out.putIfAbsent(t, t + "（對手公開的牌有）");
                    }
                }
            }
        }
        return out;
    }

    /** 選一個範圍內的整數，回答 x。範圍可能很大（例如付任意點生命），所以不列成選項。 */
    private Integer askNumber(SpellAbility sa, String title, int min, int max) {
        if (!active() || max < min) return null;
        if (min == max) return forced(min);
        JsonObject p = new JsonObject();
        if (sa != null && sa.getHostCard() != null) p.addProperty("source", sa.getHostCard().getName());
        p.addProperty("prompt", title);
        p.addProperty("min", min);
        p.addProperty("max", max);
        int[] value = {min};
        boolean ok = ask("number", p, answer -> {
            JsonElement e = answer.get("x");
            if (e == null || !e.isJsonPrimitive() || !e.getAsJsonPrimitive().isNumber()) return "x 要是整數";
            int n = e.getAsBigDecimal().intValueExact();
            if (n < min || n > max) return "x 要在 " + min + "～" + max + " 之間";
            value[0] = n;
            return null;
        }, sa == null || sa.getHostCard() == null ? List.of() : List.of(sa.getHostCard()));
        return ok ? value[0] : null;
    }

    @Override
    public int chooseNumber(SpellAbility sa, String title, int min, int max) {
        Integer n = askNumber(sa, title, min, max);
        if (n != null) return n;
        requireLiveChoice();
        return super.chooseNumber(sa, title, min, max);
    }

    @Override
    public int chooseNumber(SpellAbility sa, String title, int min, int max, Map<String, Object> params) {
        Integer n = askNumber(sa, title, min, max);
        if (n != null) return n;
        requireLiveChoice();
        return super.chooseNumber(sa, title, min, max, params);
    }

    @Override
    public int chooseNumber(SpellAbility sa, String title, List<Integer> values, Player relatedPlayer) {
        List<Integer> distinct = new ArrayList<>(new java.util.LinkedHashSet<>(values));
        List<String> labels = new ArrayList<>();
        distinct.forEach(v -> labels.add(String.valueOf(v)));
        List<Integer> p = distinct.isEmpty() ? null : effectOptions(sa, title, labels, 1, 1, List.of());
        if (p != null) return distinct.get(p.get(0));
        requireLiveChoice();
        return super.chooseNumber(sa, title, values, relatedPlayer);
    }

    @Override
    public int chooseNumberForCostReduction(SpellAbility sa, int min, int max) {
        Integer n = askNumber(sa, "費用要減少多少", min, max);
        if (n != null) return n;
        requireLiveChoice();
        return super.chooseNumberForCostReduction(sa, min, max);
    }

    @Override
    public int chooseNumberForKeywordCost(SpellAbility sa, Cost cost, KeywordInterface keyword, String prompt, int max) {
        Integer n = askNumber(sa, "要付幾次 " + keyword.getTitle() + "（每次 " + cost.toSimpleString() + "）", 0, max);
        if (n != null) return n;
        requireLiveChoice();
        return super.chooseNumberForKeywordCost(sa, cost, keyword, prompt, max);
    }

    @Override
    public CounterType chooseCounterType(List<CounterType> options, SpellAbility sa, String prompt, Map<String, Object> params) {
        List<String> labels = new ArrayList<>();
        options.forEach(o -> labels.add(o.getName()));
        List<Integer> p = options.isEmpty() ? null : effectOptions(sa, prompt, labels, 1, 1, List.of());
        if (p != null) return options.get(p.get(0));
        requireLiveChoice();
        return super.chooseCounterType(options, sa, prompt, params);
    }

    @Override
    public String chooseKeywordForPump(List<String> options, SpellAbility sa, String prompt, Card tgtCard) {
        List<Integer> p = options.isEmpty() ? null : effectOptions(sa, prompt, options, 1, 1, List.of());
        if (p != null) return options.get(p.get(0));
        requireLiveChoice();
        return super.chooseKeywordForPump(options, sa, prompt, tgtCard);
    }

    @Override
    public String chooseProtectionType(SpellAbility sa, List<String> choices) {
        List<Integer> p = choices.isEmpty() ? null : effectOptions(sa, "選要得到保護的對象", choices, 1, 1, List.of());
        if (p != null) return choices.get(p.get(0));
        requireLiveChoice();
        return super.chooseProtectionType(sa, choices);
    }

    @Override
    public Object vote(SpellAbility sa, String prompt, List<Object> options, ListMultimap<Object, Player> votes,
                       Player forPlayer, boolean optional) {
        List<String> labels = new ArrayList<>();
        List<Card> shown = new ArrayList<>();
        for (Object o : options) {
            if (o instanceof Card c) {
                shown.add(c);
                labels.add("[" + c.getId() + "] " + c.getName());
            } else if (o instanceof Player pl) {
                labels.add(entityRef(pl).get("text").getAsString());
            } else {
                labels.add(String.valueOf(o));
            }
        }
        List<Integer> p = options.isEmpty() ? null : effectOptions(sa, prompt, labels, optional ? 0 : 1, 1, shown);
        if (p != null) return p.isEmpty() ? null : options.get(p.get(0));
        requireLiveChoice();
        return super.vote(sa, prompt, options, votes, forPlayer, optional);
    }

    @Override
    public String chooseCardName(SpellAbility sa, List<ICardFace> faces, String message) {
        List<String> names = new ArrayList<>();
        faces.forEach(f -> { if (!names.contains(f.getName())) names.add(f.getName()); });
        List<Integer> p = names.isEmpty() ? null : effectOptions(sa, message, names, 1, 1, List.of());
        if (p != null) return names.get(p.get(0));
        requireLiveChoice();
        return super.chooseCardName(sa, faces, message);
    }

    /** 說出一個牌名：可以說任何符合條件的牌，不限這局看過的。回答 action 寫英文完整牌名。 */
    @Override
    public String chooseCardName(SpellAbility sa, Predicate<ICardFace> cpp, String valid, String message) {
        ICardFace face = askName(sa, message, cpp);
        if (face != null) return face.getName();
        requireLiveChoice();
        return super.chooseCardName(sa, cpp, valid, message);
    }

    @Override
    public ICardFace chooseSingleCardFace(SpellAbility sa, String message, Predicate<ICardFace> cpp, String name) {
        ICardFace face = askName(sa, message, cpp);
        if (face != null) return face;
        requireLiveChoice();
        return super.chooseSingleCardFace(sa, message, cpp, name);
    }

    @Override
    public ICardFace chooseSingleCardFace(SpellAbility sa, List<ICardFace> faces, String message) {
        List<String> labels = new ArrayList<>();
        faces.forEach(f -> labels.add(f.getName()));
        List<Integer> p = faces.isEmpty() ? null : effectOptions(sa, message, labels, 1, 1, List.of());
        if (p != null) return faces.get(p.get(0));
        requireLiveChoice();
        return super.chooseSingleCardFace(sa, faces, message);
    }

    private ICardFace askName(SpellAbility sa, String message, Predicate<ICardFace> cpp) {
        if (!active()) return null;
        JsonObject p = new JsonObject();
        if (sa != null && sa.getHostCard() != null) p.addProperty("source", sa.getHostCard().getName());
        p.addProperty("prompt", message);
        JsonArray seen = new JsonArray();
        java.util.Set<String> names = new java.util.TreeSet<>();
        for (Card c : getGame().getCardsInGame()) {
            if (!sb().visible(c) || c.isToken()) continue;
            ICardFace f = faceByName(c.getName());
            if (f != null && cpp.test(f)) names.add(c.getName());
        }
        names.forEach(seen::add);
        p.add("seen", seen);
        ICardFace[] chosen = {null};
        boolean ok = ask("name", p, answer -> {
            JsonElement e = answer.get("action");
            if (e == null || !e.isJsonPrimitive() || e.getAsString().isBlank()) return "action 要寫英文完整牌名";
            ICardFace f = faceByName(e.getAsString().trim());
            if (f == null) return "找不到叫做「" + e.getAsString() + "」的牌，要寫英文完整牌名";
            if (!cpp.test(f)) return f.getName() + " 不符合這次的條件";
            chosen[0] = f;
            return null;
        }, sa == null || sa.getHostCard() == null ? List.of() : List.of(sa.getHostCard()));
        return ok ? chosen[0] : null;
    }

    private static ICardFace faceByName(String name) {
        try {
            return StaticData.instance().getCommonCards().getFaceByName(name);
        } catch (RuntimeException e) {
            return null;
        }
    }

    @Override
    public CardState chooseSingleCardState(SpellAbility sa, List<CardState> states, String message, Map<String, Object> params) {
        List<String> labels = new ArrayList<>();
        states.forEach(s -> labels.add(s.getName() + "（" + s.getTypeWithChanges() + "）"));
        List<Integer> p = states.isEmpty() ? null : effectOptions(sa, message, labels, 1, 1, List.of());
        if (p != null) return states.get(p.get(0));
        requireLiveChoice();
        return super.chooseSingleCardState(sa, states, message, params);
    }

    @Override
    public StaticAbility chooseSingleStaticAbility(List<StaticAbility> abilities) {
        // 好幾個減費效果先套哪個（CR 601.2f）。列動作、檢查答案時 Forge 也會算費用，那只是試算，不問；
        // 效果都一樣時（兩隻同名的牌）先後沒差，也不問
        if (active() && !abilities.isEmpty()
                && (ActionDetails.trying() || abilities.stream().map(StaticAbility::toString).distinct().count() == 1)) {
            return forced(abilities.get(0));
        }
        List<String> labels = new ArrayList<>();
        List<Card> shown = new ArrayList<>();
        for (StaticAbility st : abilities) {
            Card host = st.getHostCard();
            if (host != null) shown.add(host);
            labels.add((host == null ? "" : "[" + host.getId() + "] " + host.getName() + "：") + clean(st.toString()));
        }
        List<Integer> p = abilities.isEmpty() ? null : effectOptions(null, "選一個靜止式異能", labels, 1, 1, shown);
        if (p != null) return abilities.get(p.get(0));
        requireLiveChoice();
        return super.chooseSingleStaticAbility(abilities);
    }

    @Override
    public List<Card> exertAttackers(List<Card> attackers) {
        CardCollection picked = attackers.isEmpty() ? null
                : selectCards("effect", null, "選要竭力（exert）的攻擊生物，竭力的生物下次你的重置步驟不會重置",
                new CardCollection(attackers), 0, attackers.size(), null);
        if (picked != null) return new ArrayList<>(picked);
        requireLiveChoice();
        return super.exertAttackers(attackers);
    }

    @Override
    public List<Card> enlistAttackers(List<Card> attackers) {
        CardCollection picked = attackers.isEmpty() ? null
                : selectCards("effect", null, "選要徵召（enlist）的攻擊生物", new CardCollection(attackers), 0, attackers.size(), null);
        if (picked != null) return new ArrayList<>(picked);
        requireLiveChoice();
        return super.enlistAttackers(attackers);
    }

    /** 「除非支付……」：問要不要付；付不起就不問。費用由駕駛指定。 */
    @Override
    public boolean payCostToPreventEffect(Cost cost, SpellAbility sa, boolean alreadyPaid, FCollectionView<Player> allPayers) {
        if (active()) {
            boolean can;
            try {
                can = ComputerUtilCost.canPayCost(cost, sa, getPlayer(), true);
            } catch (RuntimeException e) {
                can = true;  // 判斷不了就照樣問，付不出來 Forge 會回報
            }
            if (!can) return forced(false);
            String what = sa == null ? "" : describe(sa);
            if (what.isBlank() && sa != null) what = clean(sa.getRootAbility().getDescription());
            if (what.isBlank() && sa != null && sa.getHostCard() != null) what = sa.getHostCard().getCurrentState().getOracleText();
            return payOrNot(sa, what + "——要不要支付 " + cost.toSimpleString() + "？", cost,
                    sa == null || sa.getHostCard() == null ? List.of() : List.of(sa.getHostCard()));
        }
        requireLiveChoice();
        return super.payCostToPreventEffect(cost, sa, alreadyPaid, allPayers);
    }

    /** 攻擊或阻擋要付的額外費用（例如 Ghostly Prison）。 */
    @Override
    public boolean payCombatCost(Card card, Cost cost, SpellAbility sa, String prompt) {
        if (active()) {
            String text = "[" + card.getId() + "] " + card.getName() + "：" + clean(prompt) + "（" + cost.toSimpleString() + "）";
            return payOrNot(sa, text.replace("CARDNAME", card.getName()), cost, List.of(card));
        }
        requireLiveChoice();
        return super.payCombatCost(card, cost, sa, prompt);
    }

    @Override
    public Player chooseStartingPlayer(boolean isFirstGame) {
        List<Player> order = new ArrayList<>(getGame().getPlayers());
        order.remove(getPlayer());
        order.add(0, getPlayer());
        List<String> labels = new ArrayList<>();
        labels.add("我先手（play）");
        for (int i = 1; i < order.size(); i++) labels.add("讓 " + order.get(i).getName() + " 先手（我 draw）");
        List<Integer> p = effectOptions(null, "決定誰先手", labels, 1, 1, List.of());
        if (p != null) return order.get(p.get(0));
        requireLiveChoice();
        return super.chooseStartingPlayer(isFirstGame);
    }

    /** 起手就能用的牌（例如 Leyline、Chancellor）：選要用哪些。 */
    @Override
    public List<SpellAbility> chooseSaToActivateFromOpeningHand(List<SpellAbility> usableFromOpeningHand) {
        List<String> labels = new ArrayList<>();
        List<Card> shown = new ArrayList<>();
        for (SpellAbility sa : usableFromOpeningHand) {
            Card host = sa.getHostCard();
            if (host != null) shown.add(host);
            labels.add((host == null ? "" : "[" + host.getId() + "] " + host.getName() + "：") + describe(sa));
        }
        List<Integer> p = labels.isEmpty() ? null
                : effectOptions(null, "開局：選要從起手使用的牌", labels, 0, labels.size(), shown);
        if (p != null) {
            List<SpellAbility> out = new ArrayList<>();
            for (int i : p) out.add(usableFromOpeningHand.get(i));
            return out;
        }
        requireLiveChoice();
        return super.chooseSaToActivateFromOpeningHand(usableFromOpeningHand);
    }

    private boolean active() {
        return wired() && !bridge.handedOver();
    }

    /** 有接 agent，而且是真的對局（不是 Forge AI 拿來試算的複本）。 */
    private boolean wired() {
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
        return ask(kind, payload, apply, List.of());
    }

    private boolean ask(String kind, JsonObject payload, Function<JsonObject, String> apply, Iterable<Card> shown) {
        return ask(kind, payload, apply, shown, null);
    }

    private boolean ask(String kind, JsonObject payload, Function<JsonObject, String> apply, Iterable<Card> shown,
                        int[] pending) {
        if (payload.has("prompt") && !payload.get("prompt").isJsonNull()) { // Forge 給的說明常留著腳本的 換行記號
            payload.addProperty("prompt", payload.get("prompt").getAsString().replace("\\n", "\n").replace("\r", ""));
        }
        int id = bridge.nextId();
        String error = null;
        JsonObject previous = null;
        for (int attempt = 1; attempt <= MAX_ATTEMPTS; attempt++) {
            StateBuilder s = sb();
            s.begin();
            shown.forEach(s::noteText);
            JsonObject req = payload.deepCopy();
            req.addProperty("type", "decide");
            req.addProperty("id", id);
            req.addProperty("kind", kind);
            req.addProperty("seat", seats.indexOf(getPlayer()));
            req.addProperty("attempt", attempt);
            req.addProperty("log_index", s.logSize());
            boolean hypotheticalOpponent = bridge instanceof ReplayBridge r && r.opponent(getPlayer());
            if (!hypotheticalOpponent) req.add("state", s.state());
            JsonArray recent = hypotheticalOpponent ? new JsonArray() : s.recent();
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
                if (STUDY) throw new IllegalStateException("評測 bridge 斷線");
                outcome(id, "delegated", "bridge 斷線");
                return false;
            }
            if (ans.has("delegate") && ans.get("delegate").getAsBoolean()) {
                if (STUDY) {
                    error = "模型未提交合法回答，請重新依格式決定";
                    previous = new JsonObject();
                    outcome(id, attempt < MAX_ATTEMPTS ? "retry" : "fallback", error);
                    continue;
                }
                outcome(id, "delegated", ans.has("reason") ? ans.get("reason").getAsString() : null);
                return false;
            }
            String err;
            lastTry = attempt == MAX_ATTEMPTS && !STUDY && !previewing();
            payFixed = null;
            try {
                err = ans.has("payment_error") && !"priority".equals(kind) && !(lastTry && payload.has("pay_cost"))
                        ? ans.get("payment_error").getAsString() : apply.apply(ans);
            } catch (RuntimeException e) {
                err = "回答格式錯誤：" + e.getClass().getSimpleName() + (e.getMessage() == null ? "" : "：" + e.getMessage());
            } finally {
                lastTry = false;
            }
            if (err == null) {
                if ("priority".equals(kind) && !"pass".equals(ans.get("action").getAsString())) {
                    choiceId = id;
                }
                if (pending != null) pending[0] = id;
                outcome(id, "ok", null, pending != null);
                settled++;
                return true;
            }
            error = err;
            previous = ans;
            outcome(id, attempt < MAX_ATTEMPTS ? "retry" : "fallback", err);
        }
        if (STUDY && !kind.equals("priority") && !payload.has("pay_cost"))
            throw new IllegalStateException("評測決策重問上限：" + kind);
        return false;
    }

    private void outcome(int id, String status, String error) {
        outcome(id, status, error, false);
    }

    private void outcome(int id, String status, String error, boolean pending) {
        JsonObject o = new JsonObject();
        o.addProperty("type", "outcome");
        o.addProperty("id", id);
        o.addProperty("status", status);
        // 重跑仍然在驗證時比對 outcome，實戰的 bridge 等到 played 才提交筆記。
        if ("ok".equals(status) && (pending || id == choiceId)) {
            o.addProperty("await_play", true);
        }
        if (error != null) {
            o.addProperty("error", error);
        } else if (payFixed != null) {
            o.add("pay_fixed", payFixed);
        }
        payFixed = null;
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

    /** 不用 AI 的 getOriginalAndAltCostAbilities，它會先問 chooseOptionalCosts 替玩家選好。
     *  同時有兩種增幅等情況要保留都不付、各付一種、兩種都付。 */
    private static void addCostChoices(SpellAbility base, List<OptionalCostValue> options,
                                       int start, List<OptionalCostValue> selected, List<SpellAbility> out) {
        out.add(selected.isEmpty() ? base : GameActionUtil.addOptionalCosts(base, selected));
        for (int i = start; i < options.size(); i++) {
            selected.add(options.get(i));
            addCostChoices(base, options, i + 1, selected, out);
            selected.remove(selected.size() - 1);
        }
    }

    private static List<SpellAbility> costChoices(List<SpellAbility> abilities, Player me) {
        List<SpellAbility> out = new ArrayList<>();
        for (SpellAbility original : abilities) {
            original.setActivatingPlayer(me);
            for (SpellAbility sa : GameActionUtil.getAdditionalCostSpell(original)) {
                List<SpellAbility> variants = new ArrayList<>();
                variants.add(sa);
                variants.addAll(GameActionUtil.getAlternativeCosts(sa, me, false));
                for (SpellAbility variant : variants) {
                    variant.setActivatingPlayer(me);
                    addCostChoices(variant, GameActionUtil.getOptionalCostValues(variant), 0, new ArrayList<>(), out);
                }
            }
        }
        return out;
    }

    /** 逐張列出非法術力動作。同名牌和先前施放失敗的牌也必須按目前盤面重新判定。 */
    private List<SpellAbility> legalActions() {
        Player me = getPlayer();
        CardCollection cards;
        if (bridge instanceof ReplayBridge r && r.opponent(me)) {
            Card response = r.responseCard(me);
            if (response == null) return List.of();
            cards = new CardCollection();
            cards.add(response);
        } else {
            cards = ComputerUtilAbility.getAvailableCards(getGame(), me);
        }
        List<SpellAbility> all = ComputerUtilAbility.getSpellAbilities(cards, me);
        List<SpellAbility> out = new ArrayList<>();
        for (SpellAbility sa : costChoices(all, me)) {
            if (sa.isManaAbility() && !needsOwnActivation(sa)) {
                continue; // 付費時寫在 pay 裡就好
            }
            try {
                if (ActionDetails.asCast(sa, () -> offered(sa, me))) out.add(sa);
            } catch (RuntimeException e) {
                // 個別異能檢查出錯就略過，不影響其他動作
            }
        }
        return out;
    }

    /** 現在能不能列成選項。要在 asCast 裡呼叫，不然付增幅和不付增幅的版本會互相影響。 */
    private static boolean offered(SpellAbility sa, Player me) {
        sa.setActivatingPlayer(me);
        if (!sa.checkRestrictions(sa.getHostCard(), me)) return false;
        if (sa.isLandAbility()) return sa.canPlay();
        if (!sa.isLegalAfterStack() || !sa.canPlay() || !ActionDetails.affordable(sa, me)) return false;
        // 由對手或隨機選目標的牌：Forge AI 的 isFullyTargetable 會當成自己要選而擋掉，只看有沒有合法目標
        if (ActionDetails.leftToForge(sa)) return ActionDetails.hasTargets(sa);
        // 目標要看 X 的（例如「法術力值為 X 的目標」）這裡還不知道 X，留給 ActionDetails 一個一個看
        return ActionDetails.choosesX(sa) || ComputerUtilAbility.isFullyTargetable(sa);
    }

    /**
     * 付款明細（pay）寫不了的法術力異能列成動作：費用要選別的牌（Bolg's Company 犧牲另一個哥布林、Springleaf Drum 橫置生物）、
     * 要付法術力（過濾地、Signet），或產的顏色要當場組合。先起動、法術力留在法術力池，再用 pool 付。
     * 橫置、犧牲自己、付生命的（地、寶藏）照舊寫在 pay 裡。
     */
    private static boolean needsOwnActivation(SpellAbility sa) {
        return sa.getPayCosts() != null && !ManaPayment.writable(sa);
    }

    /** 只是把法術力換個顏色：費用只有法術力和橫置，也沒有附帶效果。要犧牲自己的（Chromatic Star 會抽牌）不算。 */
    private static boolean onlyFilters(SpellAbility sa) {
        return sa.isManaAbility() && sa.getSubAbility() == null && sa.getPayCosts() != null && sa.getPayCosts().hasManaCost()
                && sa.getPayCosts().getCostParts().stream().allMatch(c -> c instanceof CostPartMana || c instanceof CostTap);
    }

    private static String describe(SpellAbility sa) {
        return clean(sa.toString());
    }

    private static String clean(String s) {
        // 費用有 X 的永久物，Forge 會在後面加「(X=0)」；這時還沒選 X，留著會讓人以為 X 只能是 0。
        // 觸發的說明後面還會帶 Forge 除錯用的「[Zone Changer: 牌名 (id)]」，不是牌上的字。
        return s == null ? "" : s.replace("\\n", " ").replace("\r", "").replaceFirst("\\s*\\(X=\\d+\\)\\s*$", "")
                .replaceAll("\\s*\\[Zone Changer:[^\\]]*\\]", "").trim();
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
        payment = null;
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
        listing = true;
        List<SpellAbility> legal;
        try {
            legal = ActionDetails.withoutGameRandom(this::legalActions);
        } finally {
            listing = false;
        }
        if (bridge instanceof ReplayBridge r && r.opponent(getPlayer()) && !r.responsePending()) return List.of();
        // 只剩把法術力換個顏色（過濾地、Signet）：能靠它付的動作上面都算進去了，一個也沒有就不用問
        if (!previewing() && legal.stream().allMatch(PlayerControllerAgent::onlyFilters)) {
            return List.of();
        }
        if (!previewing() && !isStopPoint()) {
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
        if (!previewing() && legal.isEmpty()) {
            return List.of();
        }
        PhaseHandler ph = getGame().getPhaseHandler();
        String key = ph.getTurn() + ":" + ph.getPhase() + ":" + getGame().getStack().size();
        if (!key.equals(windowKey)) {
            windowKey = key;
            windowCount = 0;
        }
        if (++windowCount > MAX_PER_WINDOW && !previewing()) {
            return STUDY ? List.of() : null;
        }

        JsonObject p = new JsonObject();
        JsonArray actions = new JsonArray();
        JsonObject pass = new JsonObject();
        pass.addProperty("id", "pass");
        pass.addProperty("kind", "pass");
        pass.addProperty("text", getGame().getStack().isEmpty() ? "讓過（進入下一個步驟）" : "讓過（讓堆疊結算）");
        actions.add(pass);
        Map<String, SpellAbility> byId = new LinkedHashMap<>();
        Set<String> listed = new HashSet<>();
        for (SpellAbility sa : legal) {
            sb().noteText(sa);
            JsonObject a = new JsonObject();
            a.addProperty("kind", kindOf(sa));
            Card host = sa.getHostCard();
            a.addProperty("card", host.getId());
            a.addProperty("name", host.getName());
            a.addProperty("from", host.getZone() == null ? "?" : host.getZone().getZoneType().name());
            ActionDetails d = choices.get(sa);
            String label = d == null ? describe(sa) : clean(d.label);
            List<String> extras = new ArrayList<>();
            sa.getOptionalCosts().forEach(cost -> extras.add(cost.name()));
            if (!extras.isEmpty()) {
                label += "（選付：" + String.join("、", extras) + "）";
            }
            if (sa.isManaAbility()) {
                label += "（法術力異能：法術力先進你的法術力池，這個階段沒用完就消失；之後的動作用 pool:顏色 付）";
            }
            a.addProperty("text", label);
            if (sa.getPayCosts() != null && !sa.isLandAbility()) {
                String printed = sa.getPayCosts().toSimpleString();
                String actual = ActionDetails.asCast(sa, () -> ActionDetails.withoutGameRandom(() -> actualCost(sa)));
                a.addProperty("cost", StateBuilder.plain(actual, host.getName()));
                if (!actual.equals(printed)) a.addProperty("printed_cost", StateBuilder.plain(printed, host.getName()));
            }
            if (d != null) {
                d.describe(a);
            } else if (ActionDetails.othersPickTargets(sa)) {
                a.addProperty("targets_chosen_by_opponent", true);
            } else if (!sa.isLandAbility()) {
                a.addProperty("forge_decides_details", true);
            }
            // 從墳墓場或放逐區打出的牌，Forge 會把同一個打法給兩次；內容完全一樣的只留一個
            if (!listed.add(a.toString())) continue;
            String id = "a" + (byId.size() + 1);
            byId.put(id, sa);
            JsonObject numbered = new JsonObject();
            numbered.addProperty("id", id);
            a.entrySet().forEach(e -> numbered.add(e.getKey(), e.getValue()));
            actions.add(numbered);
        }
        p.add("actions", actions);
        ManaPlan plan = ActionDetails.withoutGameRandom(() -> new ManaPlan(getPlayer()));
        p.add("mana_sources", plan.describe());

        final SpellAbility[] chosen = {null};
        final boolean[] passed = {false};
        details = null;
        explicitPay = null;
        boolean ok = ask("priority", p, ans -> {
            String malformed = ans.has("payment_error") ? ans.get("payment_error").getAsString() : null;
            if (malformed != null && (!lastTry || !ans.has("action"))) return malformed;
            payment = null;
            explicitPay = null;
            plan.clear();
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
            ManaPayment[] parsed = {null};
            String payProblem = malformed != null ? malformed : ManaPayment.parse(ans, getPlayer(), parsed);
            if (payProblem != null && !lastTry) return payProblem;
            ActionDetails d = choices.get(sa);
            String err = plan.during(() -> {
                if (d != null) return d.apply(ans);
                if (ActionDetails.leftToForge(sa) && ActionDetails.deferTargets(sa)) return null;
                if (STUDY) return "評測不允許委派細節，請自行選擇其他動作"; // 目標由別的玩家在施放時選
                AiPlayDecision can = getAi().canPlaySa(sa);
                if (can == AiPlayDecision.WillPlay) return null;
                sa.resetTargets();
                return "這個動作的細節由 Forge 決定，但 Forge 判斷現在無法執行：" + can;
            });
            if (err != null) {
                payment = null;
                return err;
            }
            String shortfall = payProblem != null ? payProblem : precheckPay(sa, parsed[0]);
            if (shortfall != null && (parsed[0] = repairCast(shortfall, ans, sa)) == null) {
                payment = null;
                if (d != null) d.reset(); // 可能要交給 Forge AI 重新決定，選好的模式、X、目標不能留在上面
                return shortfall;
            }
            chosen[0] = sa;
            details = d;
            explicitPay = parsed[0];
            return null;
        });
        if (!ok) {
            payment = null;
            explicitPay = null;
            return STUDY ? List.of() : null; // 付款補不出來也一樣：交給 Forge AI，不是讓過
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
        int playingId = sa == agentChoice ? choiceId : -1;
        payFailure = null;
        int before = getGame().getStack().size();
        Card host = sa.getHostCard();
        ZoneType zoneBefore = host.getZone() == null ? null : host.getZone().getZoneType();
        boolean r;
        String failed = null;
        try {
            agentPays = sa == agentChoice;
            if (agentPays) {
                AgentCosts costs = raised = new AgentCosts(this, sa);
                r = costs.play(() -> payment != null ? payment.during(() -> super.playChosenSpellAbility(sa))
                        : super.playChosenSpellAbility(sa));
            } else {
                // 駕駛把這一手交給 Forge AI（委派、後端錯誤）：動作和付款都是 AI 的，不再拆一題問付款
                delegatedPlay = true;
                r = super.playChosenSpellAbility(sa);
            }
        } finally {
            raised = null;
            delegatedPlay = false;
            details = null;
            payment = null;
            explicitPay = null;
            agentPays = false;
            agentChoice = null;
        }
        boolean failedNow = playingId >= 0 && getAi().hasFailedToCast(sa);
        ZoneType zoneAfter = host.getZone() == null ? null : host.getZone().getZoneType();
        if ((playingId >= 0 && payFailure != null) || (!sa.isLandAbility() && getGame().getStack().size() == before
                && zoneBefore == zoneAfter && getAi().hasFailedToCast(sa))) {
            failed = "上一個動作（" + describe(sa) + "）沒有成功執行，Forge 已退回費用"
                    + (payFailure == null ? "" : "：" + payFailure);
            lastFailure = failed;
        }
        // 駕駛可以改了付款或目標再打同一張，不能被 Forge AI 的「失敗過就別再試」擋掉
        if (failedNow) forgetFailedCast(sa);
        if (playingId >= 0) {
            JsonObject played = new JsonObject();
            played.addProperty("type", "played");
            played.addProperty("id", playingId);
            if (failed != null) {
                played.addProperty("error", failed);
            }
            bridge.send(played);
        }
        bridge.played(failed);
        return r;
    }

    /** prepareSingleSa 是 Forge AI 的 private 方法，直接呼叫 doTrigger，會蓋掉已選目標。
     *  只有普通、非複製、由這個座位選擇的觸發走這裡。ActionDetails 已照牌面順序接好模式。 */
    private boolean prepareTrigger(SpellAbility trigger) {
        if (!active() || trigger.isCopied() || trigger.getHostCard() == null) return false;
        if (ActionDetails.leftToForge(trigger)) {
            requireLiveChoice();
            return false;
        }
        if (!ActionDetails.isModal(trigger) && ActionDetails.targetSlots(trigger).isEmpty()) return false;
        ActionDetails choice = ActionDetails.of(trigger, getPlayer(), sb(), this::entityRef);
        if (choice == null) {
            requireLiveChoice();
            return false;
        }
        if (settledAlone(choice)) return true;
        JsonObject p = new JsonObject();
        p.addProperty("source", trigger.getHostCard().getName());
        String text = trigger.getDescription();
        if (text == null || text.isBlank()) text = trigger.getHostCard().getCurrentState().getOracleText();
        p.addProperty("prompt", text);
        choice.describe(p);
        // 沒有模式的觸發，多填的 modes 直接忽略：答案格式每一欄都要填，題目又列了 modes，小模型常常寫 [0]
        return ask("trigger_choices", p, answer -> choice.apply(answer, false), List.of(trigger.getHostCard()));
    }

    /** 正在執行駕駛選的動作時，接管費用選牌的物件。 */
    private AgentCosts raised;

    /** chooseTargets 是 Forge 在移到堆疊之後、付款之前呼叫的：趁那時候接管靜態異能加的費用（見 AgentCosts.takeOverRaised）。 */
    @Override
    public boolean playWithRollback(SpellAbility sa, Consumer<SpellAbility> chooseTargets) {
        AgentCosts costs = raised;
        if (costs == null) return super.playWithRollback(sa, chooseTargets);
        return super.playWithRollback(sa, now -> {
            if (chooseTargets != null) chooseTargets.accept(now);
            costs.takeOverRaised(now);
        });
    }

    /** 駕駛還不能選、由 Forge AI 代選的東西：告訴 Python 端記下來。 */
    void forgeChose(String method, String result) {
        JsonObject m = new JsonObject();
        m.addProperty("type", "forge_chose");
        m.addProperty("seat", seats.indexOf(getPlayer()));
        m.addProperty("method", method);
        m.addProperty("result", result);
        bridge.send(m);
    }

    /** 規則上只剩一種合法的填法：直接套用，不問駕駛。 */
    private boolean settledAlone(ActionDetails choice) {
        JsonObject only = choice.onlyAnswer();
        return only != null && choice.apply(only, false) == null && forced(true);
    }

    /** 費用寫「Mana<2 R\NumTimes>」、Announce$ NumTimes：玩家宣告付幾次。 */
    private static boolean announcesTimes(SpellAbility sa) {
        SpellAbility s = sa instanceof WrappedAbility w ? w.getWrappedAbility() : sa;
        return "NumTimes".equals(s.getParam("Announce"));
    }

    private static ManaCost timesCost(ManaCost each, int n) {
        ManaCostBeingPaid total = new ManaCostBeingPaid(ManaCost.ZERO);
        for (int i = 0; i < n; i++) total.addManaCost(each);
        return total.toManaCost();
    }

    /** 列出 x 能選到幾次：只是合法範圍的估計，實際付不付得起看駕駛寫的 pay。 */
    private boolean canPayTimes(ManaCost each, int n, SpellAbility sa) {
        return ComputerUtilMana.canPayManaCost(new ManaCostBeingPaid(timesCost(each, n)), sa, getPlayer(), false);
    }

    /**
     * 效果要我付的法術力（觸發異能結算時的費用，例如 Bloodthirsty Adversary 的「付 {2}{R} 任意次」）：付的當下問駕駛
     * 怎麼付，可以付任意次的也問次數。要不要付（「你可以」）在這之前已經另外問過。付款失敗就重問。一次都付不起時
     * 只剩「付 0 次」一個合法答案，不問，結果跟駕駛回答 x = 0 一樣。
     */
    private boolean payForEffect(ManaCost toPay, CostPartMana costPart, SpellAbility sa, boolean effect) {
        boolean times = costPart != null && (announcesTimes(sa) || announcesTimes(sa.getRootAbility()));
        ManaCost each = times ? costPart.getMana() : toPay;
        JsonObject p = new JsonObject();
        Card host = sa.getHostCard();
        if (host != null) p.addProperty("source", host.getName());
        String what = clean(sa.getDescription());
        if (what.isBlank()) what = clean(sa.getRootAbility().getDescription());
        if (what.isBlank()) what = describe(sa);
        if (what.isBlank() && host != null) what = host.getCurrentState().getOracleText();
        p.addProperty("pay_cost", each.getSimpleString());
        p.add("mana_sources", new ManaPlan(getPlayer()).describe());
        if (times) {
            JsonArray xs = new JsonArray();
            xs.add(0);
            if (!each.isZero()) {
                for (int n = 1; canPayTimes(each, n, sa); n++) xs.add(n);
            }
            if (xs.size() == 1) {
                if (host != null) host.setSVar("NumTimes", "0");
                return forced(true);
            }
            p.add("x", xs);
            p.addProperty("prompt", what + "\n（付 " + each.getSimpleString() + " 任意次：x 寫付幾次，0 是不付；pay 寫全部次數加起來怎麼付）");
        } else {
            p.addProperty("prompt", what + "\n（要付 " + each.getSimpleString() + "：pay 寫怎麼付）");
        }
        ManaPayment[] plan = new ManaPayment[1];
        boolean ok = ask("trigger_choices", p, answer -> {
            int n = 1; // 這題沒有模式和目標，多填的忽略
            if (times) {
                JsonElement x = answer.get("x");
                if (x == null || x.isJsonNull() || !x.isJsonPrimitive()) return "x 要寫付幾次：" + p.get("x");
                n = x.getAsInt();
                if (!p.getAsJsonArray("x").contains(x)) return "x 不能是 " + n + "，可以是 " + p.get("x");
                if (n == 0 && !arr(answer, "pay").isEmpty()) return "x 是 0（不付）時 pay 要給 []";
            }
            String problem = ManaPayment.parse(answer, getPlayer(), plan);
            if (problem != null && !lastTry) return problem;
            paying = true;
            try {
                ManaCostBeingPaid cost = times ? new ManaCostBeingPaid(timesCost(each, n)) : effectCost(each, sa, effect);
                if (problem == null) problem = plan[0].pay(cost, sa, getPlayer(), effect);
                if (problem != null) {
                    ManaPayment fixed = repairPay(problem, answer, cost, sa, effect);
                    if (fixed != null && (problem = fixed.pay(cost, sa, getPlayer(), effect)) != null) payFixed = null;
                }
                if (problem == null && times && host != null) host.setSVar("NumTimes", String.valueOf(n));
                return problem;
            } finally {
                paying = false;
            }
        }, host == null ? List.of() : List.of(host));
        return ok;
    }

    @Override
    public List<SpellAbility> orderSimultaneousSa(List<SpellAbility> abilities) {
        if (!active() || abilities.size() < 2) return super.orderSimultaneousSa(abilities);
        List<String> labels = new ArrayList<>();
        List<Card> shown = new ArrayList<>();
        for (SpellAbility sa : abilities) {
            Card c = sa.getHostCard();
            String text = clean(sa.getDescription());
            if (text.isBlank()) text = describe(sa);
            if (c != null) {
                shown.add(c);
                if (text.isBlank()) text = c.getCurrentState().getOracleText();
                text = "[" + c.getId() + "] " + c.getName() + " " + text;
            }
            labels.add(text);
        }
        int n = labels.size();
        List<Integer> order = numberedOptions("trigger_order", null, "依入堆疊順序排列，最後放入的最先結算",
                labels, n, n, shown);
        if (order == null) return super.orderSimultaneousSa(abilities);
        List<SpellAbility> result = new ArrayList<>();
        for (int i : order) result.add(abilities.get(i));
        return result;
    }

    // 只有 Forge 開啟舊版戰鬥規則時才會呼叫這三個排序方法。
    private CardCollection combatOrder(Card source, CardCollection cards) {
        if (!active() || cards.size() < 2) return null;
        return selectCards("order", null, source.getName() + " 的戰鬥傷害分配順序",
                cards, cards.size(), cards.size(), null);
    }

    @Override
    public CardCollection orderBlockers(Card attacker, CardCollection blockers) {
        CardCollection order = combatOrder(attacker, blockers);
        return order != null ? order : super.orderBlockers(attacker, blockers);
    }

    @Override
    public CardCollection orderAttackers(Card blocker, CardCollection attackers) {
        CardCollection order = combatOrder(blocker, attackers);
        return order != null ? order : super.orderAttackers(blocker, attackers);
    }

    @Override
    public CardCollection orderBlocker(Card attacker, Card extra, CardCollection blockers) {
        if (active() && !blockers.isEmpty()) {
            List<String> positions = new ArrayList<>();
            for (Card c : blockers) positions.add("在 [" + c.getId() + "] " + c.getName() + " 前");
            positions.add("最後");
            List<Integer> pos = effectOptions(null, attacker.getName() + " 新增阻擋者 " + extra.getName(),
                    positions, 1, 1, blockers);
            if (pos != null) {
                CardCollection result = new CardCollection(blockers);
                result.add(pos.get(0), extra);
                return result;
            }
        }
        return super.orderBlocker(attacker, extra, blockers);
    }

    private static final String DIVIDE_FREELY = "You may assign CARDNAME's combat damage divided as you choose among defending player and/or any number of creatures they control.";
    private Card freeAssignment;

    @Override
    public boolean confirmStaticApplication(Card card, PlayerActionConfirmMode mode, String message, String extra) {
        if (active() && mode != PlayerActionConfirmMode.AlternativeDamageAssignment) {
            // 「可以」類的靜止式異能（例如可以當作沒被阻擋），也是玩家的決定
            Boolean yes = yesNo(null, "[" + card.getId() + "] " + card.getName() + "：" + clean(message), "是", "否", List.of(card));
            if (yes != null) return yes;
        }
        if (!active() || mode != PlayerActionConfirmMode.AlternativeDamageAssignment) {
            requireLiveChoice();
            return super.confirmStaticApplication(card, mode, message, extra);
        }
        List<Integer> choice = effectOptions(null, card.getName() + " " + message, List.of("是", "否"), 1, 1, List.of(card));
        boolean use = choice == null ? super.confirmStaticApplication(card, mode, message, extra) : choice.get(0) == 0;
        freeAssignment = use && card.hasKeyword(DIVIDE_FREELY) ? card : null;
        return use;
    }

    @Override
    public Map<Card, Integer> assignCombatDamage(Card source, CardCollectionView cards, CardCollectionView remaining,
                                                 int total, GameEntity defender, boolean unordered) {
        boolean free = source == freeAssignment;
        freeAssignment = null;
        boolean spill = defender != null && (free || source.hasKeyword(Keyword.TRAMPLE)
                || source.hasKeyword("Trample:Planeswalker"));
        int count = cards.size() + (spill ? 1 : 0);
        if (!active() || count == 0 || total <= 0)
            return super.assignCombatDamage(source, cards, remaining, total, defender, unordered);

        if (count == 1) {
            Map<Card, Integer> forced = new LinkedHashMap<>();
            forced.put(cards.isEmpty() ? null : cards.get(0), total);
            return forced(forced);
        }
        JsonObject p = new JsonObject();
        p.addProperty("source", "[" + source.getId() + "] " + source.getName());
        p.addProperty("total", total);
        p.addProperty("ordered", !unordered && !free);
        JsonArray recipients = new JsonArray();
        CardCollection shown = new CardCollection(cards);
        shown.add(source);
        for (Card c : cards) {
            JsonObject item = entityRef(c);
            int lethal = c.isPlaneswalker() ? c.getCurrentLoyalty() - c.getTotalAssignedDamage() : c.getLethalDamage();
            if (c.isCreature() && source.hasKeyword(Keyword.DEATHTOUCH)) lethal = Math.min(1, lethal);
            item.addProperty("lethal", Math.max(0, lethal));
            if (!free && (!unordered || (c.isPlaneswalker() && !c.isCreature()))) {
                item.addProperty("requires_lethal", true);
            }
            recipients.add(item);
        }
        if (spill) {
            JsonObject item = entityRef(defender);
            item.addProperty("defender", true);
            item.addProperty("requires_lethal", !free);
            recipients.add(item);
            if (defender instanceof Card c) shown.add(c);
        }
        p.add("recipients", recipients);
        Map<Card, Integer> allocation = new LinkedHashMap<>();
        boolean ok = ask("combat_damage", p, answer -> {
            allocation.clear();
            JsonArray amounts = arr(answer, "damage");
            if (amounts.size() != count) return "damage 必須依序列出每個對象的傷害，沒分到填 0";
            int left = total;
            boolean lethalSoFar = true;
            for (int i = 0; i < count; i++) {
                JsonElement e = amounts.get(i);
                if (!e.isJsonPrimitive() || !e.getAsJsonPrimitive().isNumber()) return "傷害必須是整數";
                int amount = e.getAsBigDecimal().intValueExact();
                if (amount < 0 || amount > left) return "傷害不能是負數或超過剩餘點數";
                JsonObject item = recipients.get(i).getAsJsonObject();
                if (amount > 0 && !lethalSoFar && item.has("requires_lethal") && item.get("requires_lethal").getAsBoolean())
                    return "必須先對前面所有對象分配致命傷害";
                if (item.has("lethal") && amount < item.get("lethal").getAsInt()) lethalSoFar = false;
                // Forge 以 null 代表被攻擊的玩家、旅法師或戰役。
                if (amount > 0) allocation.put(i < cards.size() ? cards.get(i) : null, amount);
                left -= amount;
            }
            return left == 0 ? null : "必須分配全部 " + total + " 點傷害";
        }, shown);
        return ok ? allocation : super.assignCombatDamage(source, cards, remaining, total, defender, unordered);
    }

    @Override
    public void orderAndPlaySimultaneousSa(List<SpellAbility> abilities) {
        if (!active()) {
            super.orderAndPlaySimultaneousSa(abilities);
            return;
        }
        for (SpellAbility sa : orderSimultaneousSa(abilities)) {
            if (playedByTeammate(sa)) continue;
            if (sa.isTrigger() && prepareTrigger(sa)) {
                ComputerUtil.playStack(sa, getPlayer(), getGame());
            } else if ((STUDY || previewing()) && sa.isTrigger() && !sa.isCopied()) {
                ComputerUtil.playStack(sa, getPlayer(), getGame());
            } else {
                requireLiveChoice();
                super.orderAndPlaySimultaneousSa(new ArrayList<>(List.of(sa)));
            }
        }
    }

    @Override
    public boolean playTrigger(Card card, WrappedAbility sa, boolean mandatory) {
        if (prepareTrigger(sa)) return ComputerUtil.playNoStack(sa.getActivatingPlayer(), sa, getGame(), true);
        return super.playTrigger(card, sa, mandatory);
    }

    @Override
    public boolean chooseTargetsFor(SpellAbility sa) {
        if (!sa.isTrigger() && active() && sa.getTargetingPlayer() == getPlayer() && sa.getActivatingPlayer() != getPlayer()) {
            // 別人的咒語，規則要我替它選目標（例如 Evangelize）
            ActionDetails choice = ActionDetails.of(sa, getPlayer(), sb(), this::entityRef);
            if (choice != null) {
                JsonObject p = new JsonObject();
                p.addProperty("source", sa.getHostCard().getName());
                p.addProperty("prompt", "替 " + sa.getActivatingPlayer().getName() + " 的 " + sa.getHostCard().getName()
                        + " 選目標：" + describe(sa));
                choice.describe(p);
                if (settledAlone(choice) || ask("trigger_choices", p, answer -> choice.apply(answer, false), List.of(sa.getHostCard()))) {
                    return true;
                }
            }
            requireLiveChoice();
        }
        return (sa.isTrigger() && prepareTrigger(sa)) || super.chooseTargetsFor(sa);
    }

    @Override
    public void playSpellAbilityNoStack(SpellAbility sa, boolean choose) {
        boolean again = !(choose && sa.isTrigger() && prepareTrigger(sa)) && choose;
        if (!active() || !sa.isTrigger()) {
            super.playSpellAbilityNoStack(sa, again);
            return;
        }
        // 觸發結算時付的費用（例如 Boggart Mischief 的枯萎）：Forge 直接用 AI 的選牌，換成問駕駛
        new AgentCosts(this, sa).play(() -> {
            super.playSpellAbilityNoStack(sa, again);
            return true;
        });
    }

    /**
     * 從效果施放（瀑布、「你可以施放它」……）：要不要施放已經在前一題問過；這裡由駕駛選模式、目標、X，
     * 再照 Forge AI 自己放上堆疊的方式（ComputerUtil.playStack）施放，不經過 AI 的 canPlayFromEffectAI。
     */
    @Override
    public boolean playSaFromPlayEffect(SpellAbility sa) {
        if (active() && sa.getHostCard() != null && !ActionDetails.leftToForge(sa)) {
            ActionDetails choice = ActionDetails.of(sa, getPlayer(), sb(), this::entityRef);
            if (choice != null) {
                JsonObject p = new JsonObject();
                p.addProperty("source", sa.getHostCard().getName());
                p.addProperty("prompt", "從效果施放：" + describe(sa));
                choice.describe(p);
                boolean ok;
                if (settledAlone(choice)) {
                    ok = true;
                } else if (p.has("modes") || p.has("x") || (p.has("targets") && !p.getAsJsonArray("targets").isEmpty())) {
                    ok = ask("trigger_choices", p, answer -> choice.apply(answer, false), List.of(sa.getHostCard()));
                } else {
                    ok = forced(true);
                }
                if (ok) {
                    details = choice;
                    try {
                        return ComputerUtil.playStack(sa, getPlayer(), getGame());
                    } finally {
                        details = null;
                    }
                }
            }
        }
        requireLiveChoice();
        return super.playSaFromPlayEffect(sa);
    }

    /** 一張牌有好幾個異能都能用時選哪一個。 */
    @Override
    public SpellAbility getAbilityToPlay(Card hostCard, List<SpellAbility> abilities, ITriggerEvent triggerEvent) {
        if (active() && !abilities.isEmpty()) {
            List<String> labels = new ArrayList<>();
            abilities.forEach(a -> labels.add(describe(a)));
            List<Integer> p = effectOptions(null, "[" + hostCard.getId() + "] " + hostCard.getName() + "：選要用哪一個",
                    labels, 1, 1, List.of(hostCard));
            if (p != null) return abilities.get(p.get(0));
        }
        requireLiveChoice();
        return super.getAbilityToPlay(hostCard, abilities, triggerEvent);
    }

    @SuppressWarnings("unchecked")
    private void forgetFailedCast(SpellAbility sa) {
        try {
            java.lang.reflect.Field f = forge.ai.AiController.class.getDeclaredField("failedCasts");
            f.setAccessible(true);
            ((Map<String, Integer>) f.get(getAi())).remove(forge.ai.AiController.castKey(sa));
        } catch (ReflectiveOperationException e) {
            System.err.println("清不掉 Forge AI 的施放失敗紀錄：" + e);
        }
    }

    /** 駕駛選的動作照它寫的 pay 付法術力，不用 Forge AI 的付款程式。 */
    @Override
    public boolean payManaCost(ManaCost toPay, CostPartMana costPart, SpellAbility sa, String prompt,
                               ManaConversionMatrix matrix, boolean effect) {
        if (agentPays && explicitPay != null) {
            // {0} 沒有東西可選：啟動法術力異能時它自己的 {T}、付完咒語後 Forge 另外結算的免費部分（例如從 Light Up the Stage 放逐的牌）
            if (toPay.isZero()) return forced(true);
            if (paying) {
                payFailure = "付款途中又要付法術力（例如過濾地），目前不支援";
                return false;
            }
            paying = true;
            try {
                ManaCostBeingPaid cost = ComputerUtilMana.calculateManaCost(new Cost(toPay, effect), sa, getPlayer(), false, 0, effect);
                if (raised != null) explicitPay.trim(cost, sa, getPlayer(), effect, raised.taken());
                payFailure = explicitPay.pay(cost, sa, getPlayer(), effect);
                return forced(payFailure == null); // 照駕駛的明細付，不是 Forge AI 選的
            } finally {
                paying = false;
            }
        }
        // Forge 的自動次數估計可能是 0，即使有足夠來源。可重複的費用仍須詢問駕駛。
        boolean repeat = !paying && !listing && active() && costPart != null && sa != null
                && !costPart.getMana().isZero() && (announcesTimes(sa) || announcesTimes(sa.getRootAbility()));
        if (toPay.isZero() && !repeat) return forced(super.payManaCost(toPay, costPart, sa, prompt, matrix, effect));
        if (!listing && !delegatedPlay && active()) {
            if (paying || sa == null) return false;
            return payForEffect(toPay, costPart, sa, effect);
        }
        return super.payManaCost(toPay, costPart, sa, prompt, matrix, effect);
    }

    /** 施放時直接使用已選的模式。 */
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
        if (pricing) return forced(Map.of());
        if (agentPays && explicitPay != null) {
            Map<Card, ManaCostShard> chosen = explicitPay.tapToPay(cost, untapped, artifacts, creatures);
            if (max != null && chosen.size() > max) {
                payFailure = "pay 裡用來召集或即興的牌最多 " + max + " 張";
                return forced(Map.of());
            }
            return forced(chosen);
        }
        CardCollectionView candidates = agentPays && payment != null ? payment.filter(untapped) : untapped;
        Map<Card, ManaCostShard> picked = super.chooseCardsForConvokeOrImprovise(sa, cost, candidates, artifacts, creatures, max);
        if (!agentPays) {
            return listing ? forced(tapMore(sa, cost, picked, candidates, artifacts, creatures, max)) : picked;
        }
        // 駕駛還沒選好動作（列選項、檢查答案）：只是試算付不付得起，真的付時照 pay
        return forced(ActionDetails.withoutGameRandom(() -> tapMore(sa, cost, picked, candidates, artifacts, creatures, max)));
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

    // 只把引擎交給這個座位的候選送出去。檢索不附牌庫位置。
    /** Forge 沒給說明的選擇（Steamcore Scholar 的棄牌、Manamorphose 選顏色）：寫出是哪個效果要選的。 */
    private static String explained(SpellAbility sa, String prompt) {
        if (prompt != null && !prompt.isBlank()) return prompt;
        if (sa == null || sa.getHostCard() == null) return "";
        String text = clean(sa.getRootAbility().getDescription());
        if (text.isBlank()) text = sa.getHostCard().getCurrentState().getOracleText();
        text = "結算效果時的選擇：" + StateBuilder.plain(text, sa.getHostCard().getName());
        return text;
    }

    private JsonObject selection(SpellAbility sa, String prompt, CardCollectionView options, int min, int max) {
        JsonObject p = new JsonObject();
        if (sa != null && sa.getHostCard() != null) p.addProperty("source", sa.getHostCard().getName());
        p.addProperty("prompt", explained(sa, prompt));
        p.addProperty("min", min);
        p.addProperty("max", max);
        JsonArray candidates = new JsonArray();
        for (Card card : options) candidates.add(cardBrief(card));
        p.add("candidates", candidates);
        return p;
    }

    private static String readCards(JsonObject answer, String field, CardCollection remaining, CardCollection picked) {
        picked.clear();
        if (!answer.has(field) || !answer.get(field).isJsonArray()) return "缺少陣列 " + field;
        for (JsonElement e : arr(answer, field)) {
            if (!e.isJsonPrimitive() || !e.getAsJsonPrimitive().isNumber()) return "卡牌 id 要是整數";
            int id = e.getAsBigDecimal().intValueExact();
            Card c = remaining.stream().filter(x -> x.getId() == id).findFirst().orElse(null);
            if (c == null) return "卡牌 id 重複或不在清單裡：" + id;
            remaining.remove(c);
            picked.add(c);
        }
        return null;
    }

    /** null 表示委派；空集合表示駕駛刻意不選。 */
    CardCollection selectCards(String kind, SpellAbility sa, String prompt, CardCollectionView options,
                               int min, int max, CardCollectionView singleAlternative) {
        return selectCards(kind, sa, prompt, options, min, max, singleAlternative, false);
    }

    /** 選的牌合起來還要符合 rule（回傳哪裡不對，或 null）。 */
    CardCollection selectCardsWith(String kind, SpellAbility sa, String prompt, CardCollectionView options, int min, int max,
                                   java.util.function.Function<CardCollection, String> rule) {
        selectionRule = rule;
        try {
            return selectCards(kind, sa, prompt, options, min, max, null, false);
        } finally {
            selectionRule = null;
        }
    }

    private java.util.function.Function<CardCollection, String> selectionRule;

    private CardCollection selectCards(String kind, SpellAbility sa, String prompt, CardCollectionView options,
                                       int min, int max, CardCollectionView singleAlternative, boolean optional) {
        if (!active() || options == null || options.isEmpty() || max <= 0) return null;
        int hi = Math.min(max, options.size());
        int lo = Math.min(min, hi);
        // 候選全部都要選：只有一種答案，不問。排順序的除外；棄牌可以改棄一張特定的（singleAlternative）時還有得選
        if (!optional && lo == options.size() && !"order".equals(kind) && (singleAlternative == null || lo == 1)) {
            return forced(new CardCollection(options));
        }
        JsonObject p = selection(sa, prompt, options, lo, hi);
        if (optional) p.addProperty("optional", true);
        if (singleAlternative != null) {
            JsonArray ids = new JsonArray();
            for (Card c : singleAlternative) ids.add(c.getId());
            p.add("instead_one", ids);
        }
        CardCollection picked = new CardCollection();
        var rule = selectionRule;
        boolean ok = ask(kind, p, answer -> {
            String err = readCards(answer, "cards", new CardCollection(options), picked);
            if (err != null) return err;
            if (optional && picked.isEmpty()) return null;
            if (picked.size() == 1 && singleAlternative != null && singleAlternative.contains(picked.get(0))) return null;
            if (picked.size() < lo || picked.size() > hi) return "要選 " + lo + "～" + hi + " 張";
            return rule == null ? null : rule.apply(picked);
        }, options);
        return ok ? picked : null;
    }

    @Override
    public CostDecisionMakerBase getCostDecisionMaker(Player payer, SpellAbility sa, boolean effect, String prompt) {
        if (!active() || payer != getPlayer() || sa == null) {
            return super.getCostDecisionMaker(payer, sa, effect, prompt);
        }
        AgentCosts decisions = new AgentCosts(this, sa);
        return new AiCostDecision(payer, sa, effect) {
            @Override
            public PaymentDecision visit(CostDiscard part) {
                PaymentDecision answer = decisions.choose(part, this);
                return answer != null || AgentCosts.selectable(part) ? answer : super.visit(part);
            }

            @Override
            public PaymentDecision visit(CostSacrifice part) {
                PaymentDecision answer = decisions.choose(part, this);
                return answer != null || AgentCosts.selectable(part) ? answer : super.visit(part);
            }

            @Override
            public PaymentDecision visit(CostExile part) {
                PaymentDecision answer = decisions.choose(part, this);
                return answer != null || AgentCosts.selectable(part) ? answer : super.visit(part);
            }

            @Override
            public PaymentDecision visit(forge.game.cost.CostCollectEvidence part) {
                PaymentDecision answer = decisions.choose(part, this);
                return answer != null || AgentCosts.selectable(part) ? answer : super.visit(part);
            }

            @Override
            public PaymentDecision visit(CostReturn part) {
                PaymentDecision answer = decisions.choose(part, this);
                return answer != null || AgentCosts.selectable(part) ? answer : super.visit(part);
            }

            @Override
            public PaymentDecision visit(CostTapType part) {
                PaymentDecision answer = decisions.choose(part, this);
                return answer != null || AgentCosts.selectable(part) ? answer : super.visit(part);
            }

            @Override
            public PaymentDecision visit(CostBehold part) {
                PaymentDecision answer = decisions.choose(part, this);
                return answer != null || AgentCosts.selectable(part) ? answer : super.visit(part);
            }

            @Override
            public PaymentDecision visit(CostBeholdExile part) {
                PaymentDecision answer = decisions.choose(part, this);
                return answer != null || AgentCosts.selectable(part) ? answer : super.visit(part);
            }

            @Override
            public PaymentDecision visit(CostPutCounter part) {
                PaymentDecision answer = decisions.choose(part, this);
                return answer != null || AgentCosts.selectable(part) ? answer : super.visit(part);
            }
        };
    }

    private Boolean confirm(SpellAbility sa, String text) {
        JsonObject p = new JsonObject();
        p.addProperty("source", sa.getHostCard().getName());
        if (text == null || text.isBlank()) text = sa.getDescription();
        if (text == null || text.isBlank()) text = sa.getHostCard().getCurrentState().getOracleText();
        p.addProperty("prompt", text);
        boolean[] accept = {false};
        boolean ok = ask("trigger", p, answer -> {
            JsonElement e = answer.get("accept");
            if (e == null || !e.isJsonPrimitive() || !e.getAsJsonPrimitive().isBoolean()) return "accept 要是布林值";
            accept[0] = e.getAsBoolean();
            return null;
        }, List.of(sa.getHostCard()));
        return ok ? accept[0] : null;
    }

    @Override
    public boolean confirmTrigger(WrappedAbility sa) {
        if (active() && !sa.isMandatory()) {
            Boolean answer = confirm(sa, sa.getStackDescription());
            if (answer != null) return answer;
        }
        if ((STUDY || previewing()) && sa.isMandatory()) return true;
        return super.confirmTrigger(sa);
    }

    @Override
    public boolean confirmAction(SpellAbility sa, PlayerActionConfirmMode mode, String message,
                                 List<String> choices, Card card, Map<String, Object> params) {
        if (active() && sa != null && mode != PlayerActionConfirmMode.Random
                && (sa.getRootAbility().isTrigger() || mode == PlayerActionConfirmMode.ChangeZoneGeneral)) {
            Boolean answer = confirm(sa, message);
            if (answer != null) return answer;
        }
        requireLiveChoice();
        return super.confirmAction(sa, mode, message, choices, card, params);
    }

    @Override
    public CardCollectionView choosePermanentsToSacrifice(SpellAbility sa, int min, int max,
                                                         CardCollectionView valid, String message) {
        CardCollection picked = selectCards("sacrifice", sa, message, valid, min, max, null);
        return picked != null ? picked : super.choosePermanentsToSacrifice(sa, min, max, valid, message);
    }

    @Override
    public CardCollectionView chooseCardsToDiscardToMaximumHandSize(int count) {
        CardCollection picked = selectCards("discard", null, "回合結束，棄到手牌上限",
                getPlayer().getCardsIn(ZoneType.Hand), count, count, null);
        return picked != null ? picked : super.chooseCardsToDiscardToMaximumHandSize(count);
    }

    @Override
    public CardCollectionView chooseCardsToDiscardUnlessType(int count, CardCollectionView valid,
                                                            String[] types, SpellAbility sa) {
        if (active()) {
            CardCollection single = CardLists.getValidCards(valid, types, sa.getActivatingPlayer(), sa.getHostCard(), sa);
            CardCollection picked = selectCards("discard", sa, describe(sa), valid, count, count, single);
            if (picked != null) return picked;
        }
        return super.chooseCardsToDiscardUnlessType(count, valid, types, sa);
    }

    private ImmutablePair<CardCollection, CardCollection> arrange(CardCollection topN, boolean surveil) {
        saw(topN);
        if (active() && !topN.isEmpty()) {
            JsonObject p = selection(null, surveil ? "刺探" : "占卜", topN, 0, topN.size());
            CardCollection top = new CardCollection(), other = new CardCollection();
            boolean ok = ask(surveil ? "surveil" : "scry", p, answer -> {
                CardCollection remaining = new CardCollection(topN);
                String err = readCards(answer, "cards", remaining, top);
                if (err == null) err = readCards(answer, surveil ? "graveyard" : "bottom", remaining, other);
                if (err != null) return err;
                return remaining.isEmpty() ? null : "每張牌都要分配恰好一次";
            }, topN);
            if (ok) return ImmutablePair.of(top, other);
        }
        return surveil ? super.arrangeForSurveil(topN) : super.arrangeForScry(topN);
    }

    @Override
    public ImmutablePair<CardCollection, CardCollection> arrangeForScry(CardCollection topN) {
        return arrange(topN, false);
    }

    @Override
    public ImmutablePair<CardCollection, CardCollection> arrangeForSurveil(CardCollection topN) {
        return arrange(topN, true);
    }

    @Override
    public CardCollectionView chooseCardsForEffect(CardCollectionView options, SpellAbility sa, String title,
                                                   int min, int max, boolean optional, Map<String, Object> params) {
        saw(options);
        CardCollection picked = selectCards("effect", sa, title, options, min, max, null, optional);
        return picked != null ? picked : super.chooseCardsForEffect(options, sa, title, min, max, optional, params);
    }

    @Override
    public CardCollection chooseCardsForEffectMultiple(Map<String, CardCollection> groups, SpellAbility sa,
                                                       String title, boolean optional) {
        if (!active()) return super.chooseCardsForEffectMultiple(groups, sa, title, optional);
        CardCollection picked = new CardCollection();
        for (Map.Entry<String, CardCollection> group : groups.entrySet()) {
            CardCollection available = new CardCollection(group.getValue());
            available.removeAll(picked);
            if (!available.isEmpty()) {
                picked.addAll(chooseCardsForEffect(available, sa, title + " " + group.getKey(), 0, 1, optional, null));
            }
        }
        return picked;
    }

    @Override
    public CardCollectionView choosePermanentsToDestroy(SpellAbility sa, int min, int max,
                                                       CardCollectionView valid, String title) {
        CardCollection picked = selectCards("effect", sa, "消滅：" + title, valid, min, max, null);
        return picked != null ? picked : super.choosePermanentsToDestroy(sa, min, max, valid, title);
    }

    @Override
    public CardCollectionView chooseCardsToRevealFromHand(int min, int max, CardCollectionView valid) {
        CardCollection picked = selectCards("effect", null, "展示手牌", valid, min, max, null);
        return picked != null ? picked : super.chooseCardsToRevealFromHand(min, max, valid);
    }

    /** 效果選項未必是卡牌（例如牌堆或堆疊上的異能）。編號只在當次詢問有效。 */
    private List<Integer> effectOptions(SpellAbility sa, String title, List<String> labels,
                                        int min, int max, Iterable<Card> shown) {
        return numberedOptions("effect_options", sa, title, labels, min, max, shown);
    }

    private List<Integer> numberedOptions(String kind, SpellAbility sa, String title, List<String> labels,
                                          int min, int max, Iterable<Card> shown) {
        if (!active() || labels.isEmpty()) return null;
        if (min >= labels.size() && (labels.size() == 1 || !"trigger_order".equals(kind))) {
            List<Integer> all = new ArrayList<>(); // 每個都要選，只有一種答案（排順序的除外）
            for (int i = 0; i < labels.size(); i++) all.add(i);
            return forced(all);
        }
        JsonObject p = new JsonObject();
        if (sa != null && sa.getHostCard() != null) p.addProperty("source", sa.getHostCard().getName());
        p.addProperty("prompt", explained(sa, title));
        JsonObject modes = new JsonObject();
        modes.addProperty("min", min);
        modes.addProperty("max", max);
        JsonArray options = new JsonArray();
        for (int i = 0; i < labels.size(); i++) {
            JsonObject option = new JsonObject();
            option.addProperty("mode", i);
            option.addProperty("text", labels.get(i));
            options.add(option);
        }
        modes.add("options", options);
        p.add("modes", modes);
        List<Integer> picked = new ArrayList<>();
        boolean ok = ask(kind, p, answer -> {
            picked.clear();
            if (!answer.has("modes") || !answer.get("modes").isJsonArray()) return "缺少 modes";
            for (JsonElement e : arr(answer, "modes")) {
                if (!e.isJsonPrimitive() || !e.getAsJsonPrimitive().isNumber()) return "選項編號要是整數";
                int index = e.getAsBigDecimal().intValueExact();
                if (index < 0 || index >= labels.size() || picked.contains(index)) return "選項重複或不存在";
                picked.add(index);
            }
            return picked.size() < min || picked.size() > max ? "要選 " + min + "～" + max + " 個" : null;
        }, shown);
        return ok ? picked : null;
    }

    private String pileLabel(CardCollectionView pile, boolean hidden, CardCollection shown) {
        if (hidden) return "牌面朝下，共 " + pile.size() + " 張";
        saw(pile);
        shown.addAll(pile);
        List<String> names = new ArrayList<>();
        for (Card c : pile) names.add("[" + c.getId() + "] " + c.getName());
        return names.isEmpty() ? "空牌堆" : String.join("、", names);
    }

    @Override
    public boolean chooseCardsPile(SpellAbility sa, CardCollectionView first, CardCollectionView second, String faceDown) {
        if (active()) {
            CardCollection shown = new CardCollection();
            // 比照 Forge 人類介面：False 兩堆可見，True 兩堆隱藏，其餘只看第二堆。
            List<String> labels = List.of(pileLabel(first, !"False".equals(faceDown), shown),
                    pileLabel(second, "True".equals(faceDown), shown));
            List<Integer> picked = effectOptions(sa, "選一堆牌", labels, 1, 1, shown);
            if (picked != null) return picked.get(0) == 0;
        }
        return super.chooseCardsPile(sa, first, second, faceDown);
    }

    @Override
    public List<SpellAbility> chooseSpellAbilitiesForEffect(List<SpellAbility> options, SpellAbility sa, String title,
                                                           int count, Map<String, Object> params) {
        if (active() && count > 0 && count <= options.size()) {
            List<String> labels = new ArrayList<>();
            for (SpellAbility option : options) labels.add(describe(option));
            List<Integer> picked = effectOptions(sa, title, labels, count, count, List.of());
            if (picked != null) {
                List<SpellAbility> result = new ArrayList<>();
                for (int index : picked) result.add(options.get(index));
                return result;
            }
        }
        return super.chooseSpellAbilitiesForEffect(options, sa, title, count, params);
    }

    @Override
    public SpellAbility chooseSingleSpellForEffect(List<SpellAbility> options, SpellAbility sa, String title,
                                                  Map<String, Object> params) {
        if (active() && !options.isEmpty()) {
            List<String> labels = new ArrayList<>();
            for (SpellAbility option : options) labels.add(describe(option));
            List<Integer> picked = effectOptions(sa, title, labels, 1, 1, List.of());
            if (picked != null) return options.get(picked.get(0));
        }
        return super.chooseSingleSpellForEffect(options, sa, title, params);
    }

    @Override
    public boolean willPutCardOnTop(Card c) {
        saw(List.of(c));
        List<Integer> picked = effectOptions(null, c.getName(), List.of("放牌庫頂", "放牌庫底"), 1, 1, List.of(c));
        return picked != null ? picked.get(0) == 0 : super.willPutCardOnTop(c);
    }

    @Override
    public CardCollectionView orderMoveToZoneList(CardCollectionView cards, ZoneType destinationZone, SpellAbility source) {
        saw(cards);
        if (cards.size() > 1) {
            CardCollection order = selectCards("order", source, "排列移往 " + destinationZone + " 的牌",
                    cards, cards.size(), cards.size(), null);
            if (order != null) return order;
        }
        return super.orderMoveToZoneList(cards, destinationZone, source);
    }

    /** 有些效果經過通用的 GameEntity 介面。保留引擎給的原物件，不用名稱反查。 */
    private <T extends GameEntity> List<T> selectEntities(FCollectionView<T> options, SpellAbility sa,
                                                          String title, int min, int max) {
        if (!active() || options.isEmpty()) return null;
        CardCollection cards = new CardCollection();
        Map<Integer, T> byId = new LinkedHashMap<>();
        for (T option : options) {
            if (!(option instanceof Card c)) {
                List<String> labels = new ArrayList<>();
                List<Card> shown = new ArrayList<>();
                for (T candidate : options) {
                    labels.add(entityRef(candidate).get("text").getAsString());
                    if (candidate instanceof Card card) shown.add(card);
                }
                List<Integer> picks = effectOptions(sa, title, labels, min, max, shown);
                if (picks == null) return null;
                List<T> selected = new ArrayList<>();
                for (int index : picks) selected.add(options.get(index));
                return selected;
            }
            cards.add(c);
            byId.put(c.getId(), option);
        }
        CardCollection picked = selectCards("effect", sa, title, cards, min, max, null);
        if (picked == null) return null;
        List<T> result = new ArrayList<>();
        for (Card c : picked) result.add(byId.get(c.getId()));
        return result;
    }

    @Override
    public <T extends GameEntity> T chooseSingleEntityForEffect(FCollectionView<T> options, DelayedReveal delayedReveal,
            SpellAbility sa, String title, boolean isOptional, Player targetedPlayer, Map<String, Object> params) {
        saw(options);
        saw(delayedReveal);
        List<T> picked = selectEntities(options, sa, title, isOptional ? 0 : 1, 1);
        if (picked != null) return picked.isEmpty() ? null : picked.get(0);
        return super.chooseSingleEntityForEffect(options, delayedReveal, sa, title, isOptional, targetedPlayer, params);
    }

    @Override
    public <T extends GameEntity> List<T> chooseEntitiesForEffect(FCollectionView<T> options, int min, int max,
            DelayedReveal delayedReveal, SpellAbility sa, String title, Player targetedPlayer, Map<String, Object> params) {
        saw(options);
        saw(delayedReveal);
        List<T> picked = selectEntities(options, sa, title, min, max);
        if (picked != null) return picked;
        return super.chooseEntitiesForEffect(options, min, max, delayedReveal, sa, title, targetedPlayer, params);
    }

    @Override
    public Card chooseSingleCardForZoneChange(ZoneType destination, List<ZoneType> origin, SpellAbility sa,
            CardCollection fetchList, DelayedReveal delayedReveal, String selectPrompt, boolean isOptional, Player decider) {
        saw(fetchList);
        saw(delayedReveal);
        CardCollection picked = selectCards("search", sa, selectPrompt + " → " + destination, fetchList,
                isOptional ? 0 : 1, 1, null);
        if (picked != null) return picked.isEmpty() ? null : picked.get(0);
        return super.chooseSingleCardForZoneChange(destination, origin, sa, fetchList, delayedReveal, selectPrompt,
                isOptional, decider);
    }

    @Override
    public List<Card> chooseCardsForZoneChange(ZoneType destination, List<ZoneType> origin, SpellAbility sa,
            CardCollection fetchList, int min, int max, DelayedReveal delayedReveal, String selectPrompt, Player decider) {
        saw(fetchList);
        saw(delayedReveal);
        CardCollection picked = selectCards("search", sa, selectPrompt + " → " + destination, fetchList, min, max, null);
        if (picked != null) return picked;
        return super.chooseCardsForZoneChange(destination, origin, sa, fetchList, min, max, delayedReveal, selectPrompt, decider);
    }

    @Override
    public CardCollection chooseCardsToDiscardFrom(Player p, SpellAbility sa, CardCollection validCards, int min, int max,
            CardCollectionView visibleCards) {
        saw(validCards);
        saw(visibleCards);
        CardCollection picked = selectCards("discard", sa, "棄牌：" + p.getName(), validCards, min, max, null);
        if (picked != null) return picked;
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
        // 規則或效果要求攻擊的（躁狂的 Dragon's Rage Channeler、被激將的）：先寫清楚，不要等宣告被退回
        combat.clearAttackers();
        List<Card> must = new ArrayList<>();
        CombatUtil.getAllRequirements(combat).getRequirements().forEach((c, need) -> {
            if (need.hasRequirement() && byId.containsKey(c.getId())) must.add(c);
        });
        for (JsonElement o : opts) {
            if (must.stream().anyMatch(c -> c.getId() == o.getAsJsonObject().get("id").getAsInt())) {
                o.getAsJsonObject().addProperty("must_attack", true);
            }
        }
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
                List<String> missing = new ArrayList<>();
                must.stream().filter(c -> !combat.isAttacking(c)).forEach(c -> missing.add("[" + c.getId() + "] " + c.getName()));
                combat.clearAttackers();
                return "攻擊宣告不符合規則" + (missing.isEmpty() ? "（例如有的生物不能單獨攻擊、有的必須攻擊指定的對象）"
                        : "：這些生物現在必須攻擊，要列進 attacks：" + String.join("、", missing));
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
            Map<Card, Card> assigned = new IdentityHashMap<>();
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
                    Card already = assigned.get(b);
                    if (already != null) {
                        // 同一隻生物指派兩次：講清楚是重複，不然模型只看到「不能阻擋」會原封不動重送
                        return "[" + b.getId() + "] " + b.getName() + " 已經在擋 [" + already.getId() + "] " + already.getName()
                                + "，不能再擋 [" + a.getId() + "] " + a.getName() + "：一隻生物只能擋一個攻擊者，要擋哪一個只能選一個";
                    }
                    return b.getName() + " 不能阻擋 " + a.getName();
                }
                assigned.putIfAbsent(b, a);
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
