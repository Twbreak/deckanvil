package deckanvil.pilot;

import forge.ai.AiCostDecision;
import forge.game.ability.AbilityUtils;
import forge.game.card.Card;
import forge.game.card.CardCollection;
import forge.game.card.CardLists;
import forge.game.cost.Cost;
import forge.game.cost.CostAdjustment;
import forge.game.cost.CostBehold;
import forge.game.cost.CostBeholdExile;
import forge.game.cost.CostBlight;
import forge.game.cost.CostCollectEvidence;
import forge.game.cost.CostDiscard;
import forge.game.cost.CostExile;
import forge.game.cost.CostPart;
import forge.game.cost.CostPartMana;
import forge.game.cost.CostPutCounter;
import forge.game.cost.CostReturn;
import forge.game.cost.CostSacrifice;
import forge.game.cost.CostTapType;
import forge.game.cost.ICostVisitor;
import forge.game.cost.PaymentDecision;
import forge.game.player.Player;
import forge.game.spellability.SpellAbility;
import forge.game.staticability.StaticAbility;
import forge.game.staticability.StaticAbilityMode;
import forge.game.zone.ZoneType;

import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Set;
import java.util.function.BooleanSupplier;
import java.util.regex.Pattern;

/** ComputerUtil 直接建立 AiCostDecision。只在實際施放期間替換費用複本的選牌步驟，
 *  檢查、付款、觸發與退費仍走原來的 CostPart。 */
final class AgentCosts {
    private final PlayerControllerAgent controller;
    private final SpellAbility sa;
    private final Set<Card> used = new HashSet<>();

    AgentCosts(PlayerControllerAgent controller, SpellAbility sa) {
        this.controller = controller;
        this.sa = sa;
    }

    boolean play(BooleanSupplier action) {
        Cost original = sa.getPayCosts();
        if (original != null) {
            original.getCostParts().stream().filter(AgentCosts::leftToForge).forEach(c -> controller.forgeChose("payCost", String.valueOf(c)));
        }
        if (original != null && original.getCostParts().stream().anyMatch(AgentCosts::selectable)) {
            Cost copy = original.copy();
            copy.getCostParts().replaceAll(this::replace);
            sa.setPayCosts(copy);
        }
        try {
            return action.getAsBoolean();
        } finally {
            sa.setPayCosts(original);
            undo.forEach(Runnable::run);
            undo.clear();
        }
    }

    private final List<Runnable> undo = new ArrayList<>();

    /**
     * 「施放的額外費用是展示並放逐一張哥布林」這類寫成靜態異能的費用，Forge 付款時才加進去，play 換不到。移到堆疊、付款之前
     * （PlayerControllerAgent.playWithRollback）呼叫：照 Forge 算出來的加上去，那個靜態異能暫時當成加 {0}，免得算兩次；play 結束時還原。
     */
    void takeOverRaised(SpellAbility now) {
        if (now.getPayCosts() == null) return;
        takeOverHarmonize(now);
        Set<Card> cards = new java.util.LinkedHashSet<>();
        cards.add(now.getHostCard());
        for (ZoneType z : List.of(ZoneType.Battlefield, ZoneType.Stack, ZoneType.Command)) {
            now.getHostCard().getGame().getCardsIn(z).forEach(cards::add);
        }
        for (Card card : cards) {
            for (StaticAbility st : card.getStaticAbilities()) {
                if (!st.checkMode(StaticAbilityMode.RaiseCost) || !st.getParamOrDefault("Cost", "").contains("<")) continue;
                String text = st.getParam("Cost");
                List<CostPart> with = choices(now);
                List<CostPart> without;
                try {
                    st.putParam("Cost", "0");
                    without = choices(now);
                } finally {
                    st.putParam("Cost", text); // 算到一半出錯也不能把牌改壞
                }
                List<CostPart> added = new ArrayList<>(with);
                for (CostPart c : without) {
                    for (int i = 0; i < added.size(); i++) {
                        if (added.get(i).toString().equals(c.toString())) {
                            added.remove(i);
                            break;
                        }
                    }
                }
                if (added.size() != with.size() - without.size() || added.stream().noneMatch(AgentCosts::selectable)) {
                    // 沒有要選的，或跟原本的費用併在一起分不開：照舊給 Forge
                    added.stream().filter(c -> selectable(c) || leftToForge(c)).forEach(c -> controller.forgeChose("payCost", c.toString()));
                    continue;
                }
                Cost before = now.getPayCosts();
                Cost cost = before.copy();
                added.forEach(c -> cost.getCostParts().add(replace(c)));
                cost.sort();
                undo.add(0, () -> {
                    st.putParam("Cost", text);
                    if (now != sa) now.setPayCosts(before);
                });
                st.putParam("Cost", "0");
                now.setPayCosts(cost);
            }
        }
    }

    /** Harmonize 減費要橫置的生物是施放途中才加進費用的，play 也換不到。讓 Forge AI 選的話，它會跳過它打算拿來付法術力的。 */
    private void takeOverHarmonize(SpellAbility now) {
        if (now == sa || !now.isHarmonize() || now.getPayCosts().getCostParts().stream().noneMatch(c -> c instanceof CostTapType && selectable(c))) return;
        Cost before = now.getPayCosts();
        Cost cost = before.copy();
        cost.getCostParts().replaceAll(c -> c instanceof CostTapType ? replace(c) : c);
        undo.add(0, () -> now.setPayCosts(before));
        now.setPayCosts(cost);
    }

    /** 駕駛這次已經選去付其他費用的牌。 */
    Set<Card> taken() {
        return used;
    }

    private static List<CostPart> choices(SpellAbility now) {
        return CostAdjustment.adjust(now.getPayCosts(), now, false).getCostParts().stream().filter(c -> !(c instanceof CostPartMana)).toList();
    }

    /**
     * 「選任意張，合起來至少 N」的費用：搭載、備鞍看力量合計，蒐集證據看法術力值合計，Nethergoyf 的逃脫看牌的類別有幾種。
     * 選哪些由駕駛決定，合計不夠就退回。
     */
    enum Sum {
        POWER("+withTotalPowerGE", "力量合計"), CMC("+withTotalCMCGE", "法術力值合計"), TYPES("+withTypesGE", "牌的類別種數");

        final String mark, label;

        Sum(String mark, String label) {
            this.mark = mark;
            this.label = label;
        }

        static Sum of(CostPart c) {
            if (c instanceof CostCollectEvidence) return CMC;
            String type = c.getType();
            if (type == null || !(c instanceof CostTapType || c instanceof CostExile)) return null;
            for (Sum s : values()) {
                if (type.matches(".*" + Pattern.quote(s.mark) + "[0-9]+")) return s;
            }
            return null;
        }

        int need(CostPart c, SpellAbility sa) {
            if (c instanceof CostCollectEvidence) return c.getAbilityAmount(sa);
            return Integer.parseInt(c.getType().substring(c.getType().indexOf(mark) + mark.length()));
        }

        /** 去掉合計條件的類型，拿來找候選。 */
        String type(CostPart c) {
            if (c instanceof CostCollectEvidence) return "Card";
            return c.getType().substring(0, c.getType().indexOf(mark));
        }

        int total(Iterable<Card> cards, SpellAbility sa) {
            if (this == POWER) return CardLists.getTotalPower(cards, sa);
            if (this == TYPES) return AbilityUtils.countCardTypesFromList(cards, false);
            int n = 0;
            for (Card c : cards) n += c.getCMC();
            return n;
        }
    }

    /**
     * 從墳墓場施放、又要從墳墓場蒐集證據時（Detective's Phoenix），那張牌自己已經在堆疊上，不能算進去。
     * Forge 檢查付不付得起時把它也算了，會列出其實付不出來的動作。
     */
    static boolean enoughEvidence(SpellAbility sa, Player me) {
        if (!sa.isSpell()) return true;
        for (CostPart c : sa.getPayCosts().getCostParts()) {
            if (!(c instanceof CostCollectEvidence)) continue;
            int sum = 0;
            for (Card x : me.getCardsIn(ZoneType.Graveyard)) {
                if (x.getId() != sa.getHostCard().getId() && x.canExiledBy(sa, false)) sum += x.getCMC();
            }
            if (sum < Sum.CMC.need(c, sa)) return false;
        }
        return true;
    }

    /** 費用要放逐 X 張、類別至少 N 種（Nethergoyf 的逃脫）時，X 最少和最多可以是幾；沒有這種費用回傳 null。 */
    static int[] xRange(SpellAbility sa, Player me) {
        for (CostPart c : sa.getPayCosts().getCostParts()) {
            if (Sum.of(c) != Sum.TYPES || !(c instanceof CostExile e)) continue;
            List<Card> left = new ArrayList<>();
            CardLists.getValidCards(me.getCardsIn(e.getFrom()), Sum.TYPES.type(c).split(";"), me, sa.getHostCard(), sa).forEach(x -> {
                if (x.getId() != sa.getHostCard().getId()) left.add(x);
            });
            // 一次多一張，記下湊得出哪些類別組合，直到有一組夠多種
            Set<Set<Object>> reach = new HashSet<>();
            reach.add(Set.of());
            for (int n = 0; n <= left.size(); n++) {
                if (reach.stream().anyMatch(x -> x.size() >= Sum.TYPES.need(c, sa))) return new int[] {n, left.size()};
                Set<Set<Object>> more = new HashSet<>();
                for (Set<Object> x : reach) {
                    for (Card card : left) {
                        Set<Object> y = new HashSet<>(x);
                        card.getType().getCoreTypes().forEach(y::add);
                        more.add(y);
                    }
                }
                reach = more;
            }
            return new int[] {1, 0};
        }
        return null;
    }

    /** 要選牌付的費用，而且只是「選 N 張符合條件的牌」；總和、同名、隨機、整手牌這些特別寫法照舊交給 Forge。 */
    static boolean selectable(CostPart c) {
        if (kind(c) == null || c.payCostFromSource()) return false;
        String type = c.getType();
        if (Sum.of(c) != null) return true;
        return type != null && !List.of("Random", "Hand", "OriginalHost", "LastDrawn", "All").contains(type)
                && !type.contains("WithSameName") && !type.contains("WithDifferentNames")
                && !type.contains("WithDifferentManaValues") && !type.contains("withTotal") && !type.contains("FromTop")
                && !type.contains("shares") && !"All".equals(c.getAmount())
                && !(c instanceof CostBehold && type.contains("ChosenType")); // 施放時才選類別，現在還不知道哪些牌符合
    }

    /** 付的時候有得選、但還沒接管的費用（總和、同名這些特別寫法）：Forge AI 會代選，要記下來。隨機和「全部」沒有得選。 */
    private static boolean leftToForge(CostPart c) {
        String type = c.getType();
        return kind(c) != null && !selectable(c) && !c.payCostFromSource() && type != null && !"All".equals(c.getAmount())
                && !List.of("Random", "Hand", "OriginalHost", "LastDrawn", "All").contains(type) && !type.contains("FromTop");
    }

    /** 用哪一種決策問；棄牌、犧牲有自己的，其他用通用的「選牌」（effect）。不接管的是 null。 */
    private static String kind(CostPart c) {
        if (c instanceof CostDiscard) return "discard";
        if (c instanceof CostSacrifice) return "sacrifice";
        if (c instanceof CostExile e) {
            return e.zoneRestriction == 1 && !e.getFrom().contains(ZoneType.Library) ? "effect" : null;
        }
        return c instanceof CostReturn || c instanceof CostTapType || c instanceof CostPutCounter || c instanceof CostBehold || c instanceof CostCollectEvidence
                ? "effect" : null;
    }

    private String question(CostPart c) {
        String text = ask(c).replace("CARDNAME", sa.getHostCard().getName());
        Sum sum = Sum.of(c);
        return sum == null ? text : text + "，" + sum.label + "至少 " + sum.need(c, sa);
    }

    private static String ask(CostPart c) {
        if (c instanceof CostPutCounter) return "支付費用：" + c + "（選指示物要全部放在哪一個上面）";
        if (c instanceof CostTapType) return "支付費用：" + c + "（選要橫置的）";
        if (c instanceof CostReturn) return "支付費用：" + c + "（選要移回手上的）";
        if (c instanceof CostExile || c instanceof CostCollectEvidence) return "支付費用：" + c + "（選要放逐的）";
        if (c instanceof CostBeholdExile) return "支付費用：" + c + "（選要放逐的，場上或手上的都可以）";
        if (c instanceof CostBehold) return "支付費用：" + c + "（選要展示的，場上或手上的都可以）";
        return "支付費用：" + c;
    }

    private boolean payable(CostPart part, Card c, boolean effect) {
        if (used.contains(c) || (sa.isSpell() && c.getId() == sa.getHostCard().getId())) return false;
        if (part instanceof CostDiscard) return c.canBeDiscardedBy(sa, effect);
        if (part instanceof CostSacrifice) return c.canBeSacrificedBy(sa, effect);
        if (part instanceof CostExile || part instanceof CostBeholdExile || part instanceof CostCollectEvidence) return c.canExiledBy(sa, effect);
        if (part instanceof CostPutCounter p) return c.canReceiveCounters(p.getCounter());
        if (part instanceof CostTapType t) return c.canTap() && (t.canTapSource || c.getId() != sa.getHostCard().getId());
        return true;
    }

    PaymentDecision choose(CostPart part, AiCostDecision ai) {
        if (!selectable(part)) return null;
        Player player = ai.getPlayer();
        boolean counter = part instanceof CostPutCounter;
        Sum sum = Sum.of(part);
        boolean free = sum == Sum.POWER || sum == Sum.CMC; // 張數不限，合計夠就好
        int n = counter || free ? 1 : part.getAbilityAmount(sa); // 指示物全部放在同一個上面
        if (n <= 0 || player != controller.getPlayer()) return null;
        CardCollection from = new CardCollection(part instanceof CostExile e ? player.getCardsIn(e.getFrom())
                : part instanceof CostCollectEvidence ? player.getCardsIn(ZoneType.Graveyard)
                : part instanceof CostBehold b ? player.getCardsIn(b.getRevealFrom())
                : player.getCardsIn(part instanceof CostDiscard ? ZoneType.Hand : ZoneType.Battlefield));
        CardCollection valid = CardLists.getValidCards(from, (sum == null ? part.getType() : sum.type(part)).split(";"), player, sa.getHostCard(), sa);
        valid.removeIf(c -> !payable(part, c, ai.isEffect()));
        if (valid.size() < n) return null;
        CardCollection chosen = sum == null ? controller.selectCards(kind(part), sa, question(part), valid, n, n, null)
                : controller.selectCardsWith(kind(part), sa, question(part), valid, n, free ? valid.size() : n, picked -> {
                    int total = sum.total(picked, sa);
                    return total >= sum.need(part, sa) ? null : "選的" + sum.label + "只有 " + total + "，至少要 " + sum.need(part, sa);
                });
        if (chosen == null) return null;
        used.addAll(chosen);
        return counter ? PaymentDecision.card(chosen.get(0)) : PaymentDecision.card(chosen);
    }

    private CostPart replace(CostPart c) {
        if (!selectable(c)) return c;
        if (c instanceof CostDiscard) return new Discard(c);
        if (c instanceof CostSacrifice) return new Sacrifice(c);
        if (c instanceof CostExile e) return new Exile(e);
        if (c instanceof CostCollectEvidence) return new Evidence(c);
        if (c instanceof CostReturn) return new Return(c);
        if (c instanceof CostTapType t) return new TapType(t);
        if (c instanceof CostBeholdExile) return new BeholdExile(c);
        if (c instanceof CostBehold) return new Behold(c);
        return c instanceof CostBlight ? new Blight(c) : new PutCounter((CostPutCounter) c);
    }

    private final class Discard extends CostDiscard {
        Discard(CostPart c) { super(c.getAmount(), c.getType(), c.getTypeDescription()); }

        @Override
        @SuppressWarnings("unchecked") // AiCostDecision implements ICostVisitor<PaymentDecision>
        public <T> T accept(ICostVisitor<T> visitor) {
            if (visitor instanceof AiCostDecision ai) {
                PaymentDecision choice = choose(this, ai);
                return (T) choice;
            }
            return super.accept(visitor);
        }
    }

    private final class Sacrifice extends CostSacrifice {
        Sacrifice(CostPart c) { super(c.getAmount(), c.getType(), c.getTypeDescription()); }

        @Override
        @SuppressWarnings("unchecked")
        public <T> T accept(ICostVisitor<T> visitor) {
            if (visitor instanceof AiCostDecision ai) {
                PaymentDecision choice = choose(this, ai);
                return (T) choice;
            }
            return super.accept(visitor);
        }
    }

    private final class Exile extends CostExile {
        Exile(CostExile c) { super(c.getAmount(), c.getType(), c.getTypeDescription(), c.getFrom()); }

        @Override
        @SuppressWarnings("unchecked")
        public <T> T accept(ICostVisitor<T> visitor) {
            if (visitor instanceof AiCostDecision ai) {
                return (T) choose(this, ai);
            }
            return super.accept(visitor);
        }
    }

    private final class Evidence extends CostCollectEvidence {
        Evidence(CostPart c) { super(c.getAmount()); }

        @Override
        @SuppressWarnings("unchecked")
        public <T> T accept(ICostVisitor<T> visitor) {
            if (visitor instanceof AiCostDecision ai) {
                return (T) choose(this, ai);
            }
            return super.accept(visitor);
        }
    }

    private final class Return extends CostReturn {
        Return(CostPart c) { super(c.getAmount(), c.getType(), c.getTypeDescription()); }

        @Override
        @SuppressWarnings("unchecked")
        public <T> T accept(ICostVisitor<T> visitor) {
            if (visitor instanceof AiCostDecision ai) {
                return (T) choose(this, ai);
            }
            return super.accept(visitor);
        }
    }

    private final class TapType extends CostTapType {
        TapType(CostTapType c) { super(c.getAmount(), c.getType(), c.getTypeDescription(), c.canTapSource); }

        @Override
        @SuppressWarnings("unchecked")
        public <T> T accept(ICostVisitor<T> visitor) {
            if (visitor instanceof AiCostDecision ai) {
                return (T) choose(this, ai);
            }
            return super.accept(visitor);
        }
    }

    private final class Behold extends CostBehold {
        Behold(CostPart c) { super(c.getAmount(), c.getType(), c.getTypeDescription()); }

        @Override
        @SuppressWarnings("unchecked")
        public <T> T accept(ICostVisitor<T> visitor) {
            if (visitor instanceof AiCostDecision ai) {
                return (T) choose(this, ai);
            }
            return super.accept(visitor);
        }
    }

    private final class BeholdExile extends CostBeholdExile {
        BeholdExile(CostPart c) { super(c.getAmount(), c.getType(), c.getTypeDescription()); }

        @Override
        @SuppressWarnings("unchecked")
        public <T> T accept(ICostVisitor<T> visitor) {
            if (visitor instanceof AiCostDecision ai) {
                return (T) choose(this, ai);
            }
            return super.accept(visitor);
        }
    }

    private final class PutCounter extends CostPutCounter {
        PutCounter(CostPutCounter c) { super(c.getAmount(), c.getCounter(), c.getType(), c.getTypeDescription()); }

        @Override
        @SuppressWarnings("unchecked")
        public <T> T accept(ICostVisitor<T> visitor) {
            if (visitor instanceof AiCostDecision ai) {
                return (T) choose(this, ai);
            }
            return super.accept(visitor);
        }
    }

    private final class Blight extends CostBlight {
        Blight(CostPart c) { super(c.getAmount()); }

        @Override
        @SuppressWarnings("unchecked")
        public <T> T accept(ICostVisitor<T> visitor) {
            if (visitor instanceof AiCostDecision ai) {
                return (T) choose(this, ai);
            }
            return super.accept(visitor);
        }
    }
}
