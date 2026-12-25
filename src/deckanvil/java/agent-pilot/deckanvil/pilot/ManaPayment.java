package deckanvil.pilot;

import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import forge.ai.AiCostDecision;
import forge.game.ability.AbilityUtils;
import forge.card.MagicColor;
import forge.game.card.Card;
import java.util.Map;
import java.util.LinkedHashMap;
import forge.game.card.CardCollectionView;
import forge.card.mana.ManaCostShard;
import forge.card.mana.ManaCost;
import forge.game.cost.CostPayment;
import forge.game.cost.CostPart;
import forge.game.cost.CostTap;
import forge.game.cost.CostPayLife;
import forge.game.cost.CostSacrifice;
import forge.game.mana.ManaCostBeingPaid;
import forge.game.mana.ManaPool;
import forge.game.mana.Mana;
import forge.game.player.Player;
import forge.game.spellability.AbilityManaPart;
import forge.game.spellability.SpellAbility;
import forge.game.zone.ZoneType;

import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Set;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * 駕駛寫在回答裡的付款明細（pay）：每一項是「哪張牌產什麼顏色」「用法術力池裡的哪個顏色」或「用 2 點生命付一個非瑞克西亞法術力」。
 * 施放時照明細一項一項付，不經過 Forge AI 的付款程式；付不清或多付就失敗，Forge 會把整個施放退回。
 */
final class ManaPayment {
    private static final Pattern ITEM = Pattern.compile("(\\d+|pool):([WUBRGC])|life");

    /** tapOnly：不是法術力來源，只能橫置來召集、即興或水馭。 */
    private record Item(Card card, String color, boolean life, boolean tapOnly) {
        String text() {
            return life ? "life" : (card == null ? "pool" : String.valueOf(card.getId())) + ":" + color;
        }
    }

    private final List<Item> items;

    private ManaPayment(List<Item> items) {
        this.items = items;
    }

    static boolean requested(JsonObject answer) {
        return answer.has("pay") && answer.get("pay").isJsonArray() && !answer.getAsJsonArray("pay").isEmpty();
    }

    /** 檢查格式和來源，回傳錯誤或 null；out[0] 放解析好的明細。 */
    static String parse(JsonObject answer, Player me, ManaPayment[] out) {
        out[0] = null;
        if (!answer.has("pay") || answer.get("pay").isJsonNull()) {
            out[0] = new ManaPayment(List.of());
            return null;
        }
        if (!answer.get("pay").isJsonArray()) return "pay 要是陣列";
        JsonArray arr = answer.getAsJsonArray("pay");
        List<Item> items = new ArrayList<>();
        Set<Card> used = new HashSet<>();
        int[] pool = new int[6];
        for (JsonElement e : arr) {
            String s = e.isJsonPrimitive() ? e.getAsString().trim() : "";
            Matcher m = ITEM.matcher(s);
            if (!m.matches()) return "pay 的每一項要寫成「牌的 id:顏色」「pool:顏色」或「life」，這項看不懂：" + s;
            if (s.equals("life")) {
                items.add(new Item(null, null, true, false));
                continue;
            }
            String color = m.group(2);
            if (m.group(1).equals("pool")) {
                int i = "WUBRGC".indexOf(color);
                if (++pool[i] > me.getManaPool().getAmountOfColor(colorByte(color))) {
                    return "法術力池裡沒有那麼多 " + color;
                }
                items.add(new Item(null, color, false, false));
                continue;
            }
            int id = Integer.parseInt(m.group(1));
            Card card = null;
            for (Card c : me.getCardsIn(ZoneType.Battlefield)) {
                if (c.getId() == id) card = c;
            }
            if (card == null) return "pay：戰場上沒有你的 " + id + " 號牌";
            if (!used.add(card)) return "pay：" + id + " 號牌只能用一次";
            if (ability(card, color, me) != null) {
                items.add(new Item(card, color, false, false));
            } else if (!card.isTapped() && (card.isCreature() || card.isArtifact())) {
                items.add(new Item(card, color, false, true)); // 召集、即興、水馭：施放時才知道能不能這樣付
            } else {
                return "pay：[" + id + "] " + card.getName() + " 現在不能產生 " + color
                        + (card.isTapped() ? "（已經橫置）" : "");
            }
        }
        out[0] = new ManaPayment(items);
        return null;
    }

    /** 這張牌能產生這個顏色、而且現在能啟動的法術力異能；自己要付法術力的（例如過濾地）先不支援。 */
    private static SpellAbility ability(Card card, String color, Player me) {
        for (SpellAbility ma : card.getManaAbilities()) {
            ma.setActivatingPlayer(me);
            if (!ma.canPlay() || !ma.canProduce(color)) continue;
            if (ma.getPayCosts() != null && ma.getPayCosts().hasManaCost()) continue;
            return ma;
        }
        return null;
    }

    /**
     * 啟動一次產幾點。隨盤面變動的（「每有一個哥布林就加 {R}」）照現在的盤面算；要到結算才知道的
     * （任意顏色組合的好幾點、特殊寫法、亂數）回傳 null。
     */
    static Integer amount(SpellAbility ma) {
        AbilityManaPart part = ma.getManaPart();
        if (part == null || part.isSpecialMana()) return null;
        String count = ma.getParamOrDefault("Amount", "1");
        if (!count.matches("[0-9]+") && (count + ma.getSVar(count)).contains("Random")) return null;
        int n = AbilityUtils.calculateAmount(ma.getHostCard(), count, ma);
        return part.isComboMana() && n != 1 ? null : Integer.valueOf(n);
    }

    static byte colorByte(String color) {
        return color.equals("C") ? (byte) MagicColor.COLORLESS : MagicColor.fromName(color);
    }

    private final Set<Item> tapped = new HashSet<>();

    /**
     * 召集、即興、水馭要橫置哪些牌：pay 裡不是法術力來源的生物或神器。每張照寫的顏色付一個符號
     * （召集的生物要是那個顏色才能付有色的，否則付無色）。回傳 null 代表 pay 裡沒有這種牌。
     */
    Map<Card, ManaCostShard> tapToPay(ManaCost cost, CardCollectionView untapped, boolean artifacts, boolean creatures) {
        ManaCostBeingPaid left = new ManaCostBeingPaid(cost);
        Map<Card, ManaCostShard> out = new LinkedHashMap<>();
        for (Item item : items) {
            if (!item.tapOnly()) continue;
            Card c = item.card();
            if (!untapped.contains(c) || !((creatures && c.isCreature()) || (artifacts && c.isArtifact()))) continue;
            byte color = colorByte(item.color());
            if (color != MagicColor.COLORLESS && !c.getColor().hasAnyColor(color)) color = (byte) MagicColor.COLORLESS;
            ManaCostShard shard = left.payManaViaConvoke(color);
            if (shard == null) continue;
            out.put(c, shard);
            tapped.add(item);
        }
        return out;
    }

    /** 在費用副本上依序試付。先核對整份明細，再啟動任何法術力異能或支付生命。 */
    private String validate(ManaCostBeingPaid cost, SpellAbility sa, Player me, boolean effect) {
        ManaCostBeingPaid left = new ManaCostBeingPaid(cost);
        ManaPool pool = me.getManaPool();
        List<Mana> available = new ArrayList<>();
        pool.forEach(available::add);
        int life = 0;
        for (Item item : items) {
            if (item.tapOnly()) {
                if (tapped.contains(item)) continue;
                return "pay 的 " + item.text() + " 沒有用於召集或即興";
            }
            if (left.isPaid()) return "已經付清了，pay 多列了 " + item.text();
            if (item.life()) {
                if (!left.containsPhyrexianMana()) return "pay 的 life：這個費用沒有非瑞克西亞法術力";
                life += 2;
                if (!me.canPayLife(life, effect, sa)) return "pay 的 life：現在不能付 " + life + " 點生命";
                left.payPhyrexian();
                continue;
            }
            byte color = colorByte(item.color());
            int amount = 1;
            Mana mana;
            if (item.card() == null) {
                mana = available.stream().filter(m -> m.getColor() == color && m.meetsManaRestrictions(sa)
                        && left.isNeeded(m, pool)).findFirst().orElse(null);
                available.remove(mana);
            } else {
                SpellAbility ma = ability(item.card(), item.color(), me);
                if (ma == null || ma.getManaPart() == null || !ma.getManaPart().meetsManaRestrictions(sa))
                    return "pay：" + item.text() + " 不能支付這個費用";
                // 來源自身的費用只能是已確定的動作。不能在此讓 AiCostDecision 另挑犧牲品。
                for (CostPart part : ma.getPayCosts().getCostParts()) {
                    if (part instanceof CostTap || (part instanceof CostSacrifice && part.payCostFromSource())) continue;
                    if (part instanceof CostPayLife) {
                        life += part.getAbilityAmount(ma);
                        if (!me.canPayLife(life, effect, sa)) return "pay：生命不足";
                    } else {
                        return "pay：" + item.text() + " 有尚未支援的啟動費用";
                    }
                }
                mana = new Mana(color, item.card(), ma.getManaPart(), me);
                Integer count = amount(ma);
                if (count == null) return "pay：" + item.text() + " 無法預先確定產量或組合";
                amount = count;
                if (amount < 1) return "pay：" + item.text() + " 不會產生法術力";
            }
            if (mana == null || !left.isNeeded(mana, pool)) return "pay 的 " + item.text() + " 付不到剩下的 " + left;
            for (int i = 0; i < amount && !left.isPaid() && left.isNeeded(mana, pool); i++)
                left.payMana(mana, pool);
        }
        return left.isPaid() ? null : "pay 不夠付：還欠 " + left;
    }

    private static final Pattern LOOSE = Pattern.compile("(\\d+|pool)\\W*:\\W*([WUBRGC])\\b");
    private static final String SHORT = "pay 不夠付";

    /**
     * 駕駛重問後還是寫錯時，替它補成付得清的明細；付不清就回傳 null。它寫的來源能用的先用（包括它選的付生命、犧牲寶藏），
     * 不夠的只補沒有代價的：池裡的法術力、只要橫置而且沒有副作用的來源，顏色少的先用、生物留到最後。
     * 不會替它付生命，也不會替它犧牲東西。
     */
    static ManaPayment repair(JsonObject answer, ManaCostBeingPaid cost, SpellAbility sa, Player me, boolean effect) {
        Card self = !sa.isSpell() && sa.getPayCosts() != null && sa.getPayCosts().hasTapCost() ? sa.getHostCard() : null;
        List<Item> spare = new ArrayList<>();
        me.getManaPool().forEach(m -> spare.add(new Item(null, MagicColor.toShortString(m.getColor()), false, false)));
        List<Card> cards = new ArrayList<>();
        me.getCardsIn(ZoneType.Battlefield).forEach(cards::add);
        cards.sort(java.util.Comparator.comparing(Card::isCreature).thenComparing(c -> free(c, me).size()));
        for (Card c : cards) {
            if (c != self) free(c, me).forEach(color -> spare.add(new Item(c, color, false, false)));
        }
        for (List<Item> start : List.of(usable(answer, me, self), List.<Item>of())) {
            List<Item> now = new ArrayList<>();
            String problem = new ManaPayment(now).validate(cost, sa, me, effect);
            for (Item item : start) {
                if (problem == null || !problem.startsWith(SHORT)) break;
                now.add(item);
                String next = new ManaPayment(now).validate(cost, sa, me, effect);
                if (next == null || next.startsWith(SHORT)) problem = next;
                else now.remove(now.size() - 1);
            }
            if (problem == null || fill(now, spare, 0, cost, sa, me, effect, new int[] {3000})) return new ManaPayment(now);
        }
        return null;
    }

    /** 從 at 開始往 now 加來源，直到剛好付清。tries 是還能試幾次，盤面很大時不會卡住。 */
    private static boolean fill(List<Item> now, List<Item> spare, int at, ManaCostBeingPaid cost, SpellAbility sa, Player me,
                                boolean effect, int[] tries) {
        Set<String> seen = new HashSet<>();
        for (int i = at; i < spare.size(); i++) {
            Item item = spare.get(i);
            if (item.card() == null ? count(now, item) >= count(spare, item) : now.stream().anyMatch(x -> x.card() == item.card())) continue;
            if (!seen.add((item.card() == null ? "pool" : item.card().getName() + free(item.card(), me)) + ":" + item.color())) continue;
            if (tries[0]-- <= 0) return false;
            now.add(item);
            String problem = new ManaPayment(now).validate(cost, sa, me, effect);
            if (problem == null || (problem.startsWith(SHORT) && fill(now, spare, i + 1, cost, sa, me, effect, tries))) return true;
            now.remove(now.size() - 1);
        }
        return false;
    }

    private static long count(List<Item> items, Item item) {
        return items.stream().filter(item::equals).count();
    }

    /** 這張牌只要橫置就能產、沒有其他代價或副作用（傷害、付生命、犧牲）的顏色。 */
    private static List<String> free(Card card, Player me) {
        List<String> out = new ArrayList<>();
        for (String color : List.of("W", "U", "B", "R", "G", "C")) {
            SpellAbility ma = ability(card, color, me);
            if (ma != null && ma.getSubAbility() == null && ma.getPayCosts() != null
                    && ma.getPayCosts().getCostParts().stream().allMatch(p -> p instanceof CostTap)) out.add(color);
        }
        return out;
    }

    /** 駕駛寫的明細裡還能用的項目；多了方括號、牌名的也讀得懂，重複、已橫置、產不出那個顏色的跳過。 */
    private static List<Item> usable(JsonObject answer, Player me, Card self) {
        List<Item> out = new ArrayList<>();
        if (!answer.has("pay") || !answer.get("pay").isJsonArray()) return out;
        for (JsonElement e : answer.getAsJsonArray("pay")) {
            if (!e.isJsonPrimitive()) continue;
            String s = e.getAsString().trim();
            Matcher m = LOOSE.matcher(s);
            if (s.equals("life")) {
                out.add(new Item(null, null, true, false));
            } else if (m.find() && m.group(1).equals("pool")) {
                Item item = new Item(null, m.group(2), false, false);
                if (count(out, item) < me.getManaPool().getAmountOfColor(colorByte(m.group(2)))) out.add(item);
            } else if (m.reset().find()) {
                String id = m.group(1);
                for (Card c : me.getCardsIn(ZoneType.Battlefield)) {
                    if (!String.valueOf(c.getId()).equals(id) || c == self || out.stream().anyMatch(x -> x.card() == c)
                            || ability(c, m.group(2), me) == null) continue;
                    out.add(new Item(c, m.group(2), false, false));
                }
            }
        }
        return out;
    }

    /**
     * 回答當下先在費用副本上試付一次，少付、多列、產不出來就直接重問，不用等到施放才失敗。
     * 召集、即興的明細要在施放流程裡才知道橫置哪些牌能付哪一點，這裡不檢查。
     */
    String precheck(ManaCostBeingPaid cost, SpellAbility sa, Player me) {
        if (hasTapOnly()) return null;
        String problem = validate(cost, sa, me, false);
        if (problem == null) return null;
        int mana = (int) items.stream().filter(i -> !i.life()).count();
        if (problem.startsWith("已經付清了")) return problem + "（這個動作只要付 " + cost + "，pay 列了 " + mana + " 個法術力來源）";
        return problem + "（這個動作要付 " + cost + "，pay 列了 " + mana + " 個法術力來源；每一點通用 {1} 也要再列一個來源）";
    }

    boolean hasTapOnly() {
        return items.stream().anyMatch(Item::tapOnly);
    }

    List<String> describe() {
        List<String> out = new ArrayList<>();
        items.forEach(i -> out.add(i.text()));
        return out;
    }

    /** 照明細付 cost。付清回傳 null，否則回傳原因（呼叫的人要讓這次施放失敗）。 */
    String pay(ManaCostBeingPaid cost, SpellAbility sa, Player me, boolean effect) {
        String problem = validate(cost, sa, me, effect);
        if (problem != null) return problem;
        ManaPool pool = me.getManaPool();
        for (Item item : items) {
            if (item.tapOnly()) {
                if (tapped.contains(item)) continue;
                return "pay 的 " + item.text() + "：" + item.card().getName() + " 不是法術力來源，這個動作也不能用它召集或即興";
            }
            if (cost.isPaid()) return "已經付清了，pay 多列了 " + item.text() + "；只列要用的";
            if (item.life()) {
                if (!cost.containsPhyrexianMana()) return "pay 的 life：這個費用沒有非瑞克西亞法術力";
                if (!me.canPayLife(2, effect, sa)) return "pay 的 life：現在不能付 2 點生命";
                cost.payPhyrexian();
                sa.setSpendPhyrexianMana(true);
                me.payLife(2, sa, effect);
                continue;
            }
            byte color = colorByte(item.color());
            if (item.card() == null) {
                if (!pool.tryPayCostWithColor(color, sa, cost, sa.getPayingMana())) {
                    return "pay 的 pool:" + item.color() + " 付不到這個費用的任何部分";
                }
                continue;
            }
            if (!cost.isAnyPartPayableWith(color, pool)) {
                return "pay 的 " + item.text() + "：" + item.color() + " 付不到剩下的 " + cost;
            }
            SpellAbility ma = ability(item.card(), item.color(), me);
            if (ma == null) return "pay：[" + item.card().getId() + "] " + item.card().getName() + " 現在不能產生 " + item.color();
            AbilityManaPart part = ma.getManaPart();
            if (part != null && (part.isAnyMana() || part.isComboMana())) part.setExpressChoice(item.color());
            try {
                CostPayment payment = new CostPayment(ma.getPayCosts(), ma);
                if (!payment.payComputerCosts(new AiCostDecision(me, ma, effect))) {
                    return "pay：[" + item.card().getId() + "] " + item.card().getName() + " 的法術力異能付不出它自己的費用";
                }
                me.getGame().getStack().addAndUnfreeze(ma);
                pool.payManaFromAbility(sa, cost, ma);
            } finally {
                if (part != null) part.clearExpressChoice();
            }
        }
        if (!cost.isPaid()) return "pay 不夠付：還欠 " + cost;
        return null;
    }
}
