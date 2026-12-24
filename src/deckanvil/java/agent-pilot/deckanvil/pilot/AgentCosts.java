package deckanvil.pilot;

import forge.ai.AiCostDecision;
import forge.game.card.Card;
import forge.game.card.CardCollection;
import forge.game.card.CardLists;
import forge.game.cost.Cost;
import forge.game.cost.CostBlight;
import forge.game.cost.CostDiscard;
import forge.game.cost.CostExile;
import forge.game.cost.CostPart;
import forge.game.cost.CostPutCounter;
import forge.game.cost.CostReturn;
import forge.game.cost.CostSacrifice;
import forge.game.cost.CostTapType;
import forge.game.cost.ICostVisitor;
import forge.game.cost.PaymentDecision;
import forge.game.player.Player;
import forge.game.spellability.SpellAbility;
import forge.game.zone.ZoneType;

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
        if (original == null || original.getCostParts().stream().noneMatch(AgentCosts::selectable)) {
            return action.getAsBoolean();
        }
        Cost copy = original.copy();
        List<CostPart> parts = copy.getCostParts();
        parts.replaceAll(this::replace);
        sa.setPayCosts(copy);
        try {
            return action.getAsBoolean();
        } finally {
            sa.setPayCosts(original);
        }
    }

    /** 要選牌付的費用，而且只是「選 N 張符合條件的牌」；總和、同名、隨機、整手牌這些特別寫法照舊交給 Forge。 */
    static boolean selectable(CostPart c) {
        if (kind(c) == null || c.payCostFromSource()) return false;
        String type = c.getType();
        return type != null && !List.of("Random", "Hand", "OriginalHost", "LastDrawn", "All").contains(type)
                && !type.contains("WithSameName") && !type.contains("WithDifferentNames")
                && !type.contains("WithDifferentManaValues") && !type.contains("withTotal") && !type.contains("FromTop")
                && !type.contains("shares") && !"All".equals(c.getAmount());
    }

    /** 用哪一種決策問；棄牌、犧牲有自己的，其他用通用的「選牌」（effect）。不接管的是 null。 */
    private static String kind(CostPart c) {
        if (c instanceof CostDiscard) return "discard";
        if (c instanceof CostSacrifice) return "sacrifice";
        if (c instanceof CostExile e) {
            return e.zoneRestriction == 1 && !e.getFrom().contains(ZoneType.Library) ? "effect" : null;
        }
        return c instanceof CostReturn || c instanceof CostTapType || c instanceof CostPutCounter ? "effect" : null;
    }

    private String question(CostPart c) {
        if (c instanceof CostPutCounter) return "支付費用：" + c + "（選指示物要全部放在哪一個上面）";
        if (c instanceof CostTapType) return "支付費用：" + c + "（選要橫置的）";
        if (c instanceof CostReturn) return "支付費用：" + c + "（選要移回手上的）";
        if (c instanceof CostExile) return "支付費用：" + c + "（選要放逐的）";
        return "支付費用：" + c;
    }

    private boolean payable(CostPart part, Card c, boolean effect) {
        if (used.contains(c) || (sa.isSpell() && c.getId() == sa.getHostCard().getId())) return false;
        if (part instanceof CostDiscard) return c.canBeDiscardedBy(sa, effect);
        if (part instanceof CostSacrifice) return c.canBeSacrificedBy(sa, effect);
        if (part instanceof CostExile) return c.canExiledBy(sa, effect);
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
