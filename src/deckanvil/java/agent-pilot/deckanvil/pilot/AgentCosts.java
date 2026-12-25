package deckanvil.pilot;

import forge.ai.AiCostDecision;
import forge.game.card.Card;
import forge.game.card.CardCollection;
import forge.game.card.CardLists;
import forge.game.cost.Cost;
import forge.game.cost.CostAdjustment;
import forge.game.cost.CostBehold;
import forge.game.cost.CostBeholdExile;
import forge.game.cost.CostBlight;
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

    private static List<CostPart> choices(SpellAbility now) {
        return CostAdjustment.adjust(now.getPayCosts(), now, false).getCostParts().stream().filter(c -> !(c instanceof CostPartMana)).toList();
    }

    /** 要選牌付的費用，而且只是「選 N 張符合條件的牌」；總和、同名、隨機、整手牌這些特別寫法照舊交給 Forge。 */
    static boolean selectable(CostPart c) {
        if (kind(c) == null || c.payCostFromSource()) return false;
        String type = c.getType();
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
        return c instanceof CostReturn || c instanceof CostTapType || c instanceof CostPutCounter || c instanceof CostBehold
                ? "effect" : null;
    }

    private String question(CostPart c) {
        if (c instanceof CostPutCounter) return "支付費用：" + c + "（選指示物要全部放在哪一個上面）";
        if (c instanceof CostTapType) return "支付費用：" + c + "（選要橫置的）";
        if (c instanceof CostReturn) return "支付費用：" + c + "（選要移回手上的）";
        if (c instanceof CostExile) return "支付費用：" + c + "（選要放逐的）";
        if (c instanceof CostBeholdExile) return "支付費用：" + c + "（選要放逐的，場上或手上的都可以）";
        if (c instanceof CostBehold) return "支付費用：" + c + "（選要展示的，場上或手上的都可以）";
        return "支付費用：" + c;
    }

    private boolean payable(CostPart part, Card c, boolean effect) {
        if (used.contains(c) || (sa.isSpell() && c.getId() == sa.getHostCard().getId())) return false;
        if (part instanceof CostDiscard) return c.canBeDiscardedBy(sa, effect);
        if (part instanceof CostSacrifice) return c.canBeSacrificedBy(sa, effect);
        if (part instanceof CostExile || part instanceof CostBeholdExile) return c.canExiledBy(sa, effect);
        if (part instanceof CostPutCounter p) return c.canReceiveCounters(p.getCounter());
        if (part instanceof CostTapType t) return c.canTap() && (t.canTapSource || c.getId() != sa.getHostCard().getId());
        return true;
    }

    PaymentDecision choose(CostPart part, AiCostDecision ai) {
        if (!selectable(part)) return null;
        Player player = ai.getPlayer();
        boolean counter = part instanceof CostPutCounter;
        int n = counter ? 1 : part.getAbilityAmount(sa); // 指示物全部放在同一個上面
        if (n <= 0 || player != controller.getPlayer()) return null;
        CardCollection from = new CardCollection(part instanceof CostExile e ? player.getCardsIn(e.getFrom())
                : part instanceof CostBehold b ? player.getCardsIn(b.getRevealFrom())
                : player.getCardsIn(part instanceof CostDiscard ? ZoneType.Hand : ZoneType.Battlefield));
        CardCollection valid = CardLists.getValidCards(from, part.getType().split(";"), player, sa.getHostCard(), sa);
        valid.removeIf(c -> !payable(part, c, ai.isEffect()));
        if (valid.size() < n) return null;
        CardCollection chosen = controller.selectCards(kind(part), sa, question(part), valid, n, n, null);
        if (chosen == null) return null;
        used.addAll(chosen);
        return counter ? PaymentDecision.card(chosen.get(0)) : PaymentDecision.card(chosen);
    }

    private CostPart replace(CostPart c) {
        if (!selectable(c)) return c;
        if (c instanceof CostDiscard) return new Discard(c);
        if (c instanceof CostSacrifice) return new Sacrifice(c);
        if (c instanceof CostExile e) return new Exile(e);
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
