package deckanvil.pilot;

import forge.ai.AiCostDecision;
import forge.game.card.Card;
import forge.game.card.CardCollection;
import forge.game.card.CardLists;
import forge.game.cost.Cost;
import forge.game.cost.CostDiscard;
import forge.game.cost.CostPart;
import forge.game.cost.CostSacrifice;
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
        parts.replaceAll(c -> !selectable(c) ? c : c instanceof CostDiscard ? new Discard(c) : new Sacrifice(c));
        sa.setPayCosts(copy);
        try {
            return action.getAsBoolean();
        } finally {
            sa.setPayCosts(original);
        }
    }

    private static boolean selectable(CostPart c) {
        if (!(c instanceof CostDiscard || c instanceof CostSacrifice) || c.payCostFromSource()) return false;
        String type = c.getType();
        return type != null && !List.of("Random", "Hand", "OriginalHost", "LastDrawn").contains(type)
                && !type.contains("WithSameName") && !type.contains("WithDifferentNames")
                && !type.contains("WithDifferentManaValues") && !"All".equals(c.getAmount());
    }

    PaymentDecision choose(CostPart part, AiCostDecision ai) {
        if (!selectable(part)) return null;
        Player player = ai.getPlayer();
        boolean discard = part instanceof CostDiscard;
        int n = part.getAbilityAmount(sa);
        if (n <= 0 || player != controller.getPlayer()) return null;
        CardCollection valid = CardLists.getValidCards(player.getCardsIn(discard ? ZoneType.Hand : ZoneType.Battlefield),
                part.getType().split(";"), player, sa.getHostCard(), sa);
        valid.removeIf(c -> used.contains(c) || !(discard ? c.canBeDiscardedBy(sa, ai.isEffect())
                : c.canBeSacrificedBy(sa, ai.isEffect())));
        if (valid.size() < n) return null;
        CardCollection chosen = controller.selectCards(discard ? "discard" : "sacrifice", sa,
                "支付費用：" + part, valid, n, n, null);
        if (chosen == null) return null;
        used.addAll(chosen);
        return PaymentDecision.card(chosen);
    }

    private final class Discard extends CostDiscard {
        Discard(CostPart c) { super(c.getAmount(), c.getType(), c.getTypeDescription()); }

        @Override
        @SuppressWarnings("unchecked") // AiCostDecision implements ICostVisitor<PaymentDecision>
        public <T> T accept(ICostVisitor<T> visitor) {
            if (visitor instanceof AiCostDecision ai) {
                PaymentDecision choice = choose(this, ai);
                if (choice != null) return (T) choice;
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
                if (choice != null) return (T) choice;
            }
            return super.accept(visitor);
        }
    }
}
