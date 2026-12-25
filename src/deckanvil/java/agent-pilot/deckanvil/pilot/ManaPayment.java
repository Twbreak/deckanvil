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
import forge.game.cost.CostRemoveCounter;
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

    private List<Item> items;
    private int agreed = -1; // 回答當下算出來要付多少（法術力值）；-1 是沒算過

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
            if (ability(card, color, me, null) != null) {
                items.add(new Item(card, color, false, false));
            } else if (!card.isTapped() && (card.isCreature() || card.isArtifact())) {
                items.add(new Item(card, color, false, true)); // 召集、即興、水馭：施放時才知道能不能這樣付
            } else {
                return cannot(card, color);
            }
        }
        out[0] = new ManaPayment(items);
        return null;
    }

    /**
     * 這張牌現在能照 pay 產生這個顏色的法術力異能，沒有就回傳 null。題目列的來源（ManaPlan）和付款都看這裡，
     * 列出來的才會真的付得出來。同一個顏色有好幾個時，挑法術力能用在 sa 上的、再挑只要橫置的；sa 是 null 時不看用途。
     */
    static SpellAbility ability(Card card, String color, Player me, SpellAbility sa) {
        return ability(card, color, me, sa, false);
    }

    /** big：同一個顏色有產得比較多的異能（Tablet of Discovery 的 {R}{R} 只能施放瞬間和法術）、而且能用在 sa 上時，用那個。 */
    private static SpellAbility ability(Card card, String color, Player me, SpellAbility sa, boolean big) {
        SpellAbility best = null;
        int rank = 0;
        for (SpellAbility ma : card.getManaAbilities()) {
            ma.setActivatingPlayer(me);
            if (!writable(ma) || !ma.canProduce(color) || !ma.canPlay()) continue;
            if (ma.getPayCosts() != null && !CostPayment.canPayAdditionalCosts(ma.getPayCosts(), ma, false, me)) continue;
            if (produced(ma, color).isEmpty()) continue;
            int now = (sa == null || ma.getManaPart().meetsManaRestrictions(sa) ? 2 : 0) + (onlyTaps(ma) ? 1 : 0) + 1;
            if (big && now >= 3) now += 4 * produced(ma, color).size();
            if (now > rank) {
                best = ma;
                rank = now;
            }
        }
        return best;
    }

    private static boolean onlyTaps(SpellAbility ma) {
        return ma.getPayCosts() == null || ma.getPayCosts().getCostParts().stream().allMatch(p -> p instanceof CostTap);
    }

    /**
     * pay 寫得了的法術力異能：費用只有橫置、付生命、犧牲自己、拿掉自己的指示物，產量也先算得出來。其他的（過濾地和
     * Signet 要付法術力、Springleaf Drum 要橫置別的牌、任意組合的好幾點）列成自己的動作，見 PlayerControllerAgent.needsOwnActivation。
     */
    static boolean writable(SpellAbility ma) {
        if (ma.getManaPart() == null) return false;
        if (ma.getPayCosts() != null) {
            if (ma.getPayCosts().hasManaCost()) return false;
            for (CostPart part : ma.getPayCosts().getCostParts()) {
                boolean self = part instanceof CostSacrifice || part instanceof CostRemoveCounter;
                if (!(part instanceof CostTap || part instanceof CostPayLife || (self && part.payCostFromSource()))) return false;
            }
        }
        return amount(ma) != null;
    }

    /** 為什麼這張牌現在不能產生這個顏色，寫給駕駛看。 */
    private static String cannot(Card card, String color) {
        return cannot(card, color, "");
    }

    private static String cannot(Card card, String color, String more) {
        String why = "";
        if (card.isTapped()) {
            why = "（已經橫置）";
        } else if (card.getManaAbilities().isEmpty()) {
            why = "（它不是法術力來源）";
        } else if (card.isCreature() && card.isSick()) {
            why = "（召喚失調）";
        } else {
            for (SpellAbility ma : card.getManaAbilities()) {
                if (ma.canProduce(color) && !writable(ma)) why = "（那個異能要先當成動作起動，再用 pool 付）";
            }
        }
        return "pay：[" + card.getId() + "] " + card.getName() + " 現在不能產生 " + color + why + more;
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

    /** 選這個顏色啟動一次，會一起產生哪些法術力。Simic Growth Chamber 這種「加 {G}{U}」的，寫哪一色都是兩點一起產。 */
    static List<String> produced(SpellAbility ma, String color) {
        Integer n = amount(ma);
        if (n == null) return List.of();
        String all = ma.getManaPart().getOrigProduced();
        List<String> each = all.matches("[WUBRGC]( [WUBRGC])+") ? List.of(all.split(" ")) : List.of(color);
        List<String> out = new ArrayList<>();
        for (int i = 0; i < n; i++) out.addAll(each);
        return out;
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

    private boolean big; // 照一點算不夠付時，改用產得比較多的異能

    /** 照明細試付。先當每個來源產一般的量；不夠付，再看改用產得比較多、有使用限制的異能（見 ability）付不付得清。 */
    private String validate(ManaCostBeingPaid cost, SpellAbility sa, Player me, boolean effect) {
        big = false;
        String problem = tryPay(cost, sa, me, effect);
        if (problem == null || !problem.startsWith(SHORT)) return problem;
        big = true;
        if (tryPay(cost, sa, me, effect) == null) return null;
        big = false;
        return problem;
    }

    /** 在費用副本上依序試付。先核對整份明細，再啟動任何法術力異能或支付生命。 */
    private String tryPay(ManaCostBeingPaid cost, SpellAbility sa, Player me, boolean effect) {
        ManaCostBeingPaid left = new ManaCostBeingPaid(cost);
        ManaPool pool = me.getManaPool();
        List<Mana> available = new ArrayList<>();
        pool.forEach(available::add);
        int life = 0;
        for (Item item : items) {
            if (item.tapOnly()) {
                if (tapped.contains(item)) continue;
                return cannot(item.card(), item.color(), "；這個費用也不能橫置它來付（召集、即興才可以）");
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
            if (item.card() == null) {
                Mana mana = available.stream().filter(m -> m.getColor() == color && m.meetsManaRestrictions(sa)
                        && left.isNeeded(m, pool)).findFirst().orElse(null);
                if (mana == null) return "pay 的 " + item.text() + " 付不到剩下的 " + left;
                available.remove(mana);
                left.payMana(mana, pool);
                continue;
            }
            SpellAbility ma = ability(item.card(), item.color(), me, sa, big);
            if (ma == null) return cannot(item.card(), item.color());
            if (!ma.getManaPart().meetsManaRestrictions(sa)) {
                return "pay：" + item.text() + " 不能支付這個費用（它產生的法術力有使用限制）";
            }
            if (ma.getPayCosts() != null) {
                for (CostPart part : ma.getPayCosts().getCostParts()) {
                    if (!(part instanceof CostPayLife)) continue;
                    life += part.getAbilityAmount(ma);
                    if (!me.canPayLife(life, effect, sa)) return "pay：生命不足";
                }
            }
            boolean used = false;
            for (String c : produced(ma, item.color())) {
                Mana mana = new Mana(colorByte(c), item.card(), ma.getManaPart(), me);
                if (left.isPaid() || !left.isNeeded(mana, pool)) continue; // 多的留在法術力池
                left.payMana(mana, pool);
                used = true;
            }
            if (!used) return "pay 的 " + item.text() + " 付不到剩下的 " + left;
        }
        return left.isPaid() ? null : "pay 不夠付：還欠 " + left;
    }

    private static final Pattern LOOSE = Pattern.compile("(\\d+|pool)\\W*:\\W*([WUBRGC])\\b");
    private static final String SHORT = "pay 不夠付";

    /**
     * 駕駛重問後還是寫錯時，替它補成付得清的明細；付不清就回傳 null。它寫的來源能用的先用（包括它選的付生命、犧牲寶藏），
     * 不夠的只補沒有代價的：池裡的法術力、只要橫置而且沒有副作用的來源，顏色少的先用、生物留到最後。
     * 不會替它付生命，也不會替它犧牲東西。base 是它寫的、確定能召集或即興的牌（見 tapsIn），cost 已經扣掉這些。
     */
    static ManaPayment repair(JsonObject answer, ManaPayment base, ManaCostBeingPaid cost, SpellAbility sa, Player me, boolean effect) {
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
            String problem = base.plus(now).validate(cost, sa, me, effect);
            for (Item item : start) {
                if (problem == null || !problem.startsWith(SHORT)) break;
                now.add(item);
                String next = base.plus(now).validate(cost, sa, me, effect);
                if (next == null || next.startsWith(SHORT)) problem = next;
                else now.remove(now.size() - 1);
            }
            if (problem == null || fill(now, spare, 0, base, cost, sa, me, effect, new int[] {3000})) return base.plus(now);
        }
        return null;
    }

    /** 駕駛寫的明細裡，沒有法術力異能可用、只能拿來召集或即興的牌。算完費用（chooseCardsForConvokeOrImprovise）才知道哪些真的用得上。 */
    static ManaPayment tapsIn(JsonObject answer, Player me) {
        List<Item> out = new ArrayList<>();
        for (JsonElement e : PlayerControllerAgent.arr(answer, "pay")) {
            Matcher m = LOOSE.matcher(e.isJsonPrimitive() ? e.getAsString() : "");
            if (!m.find() || m.group(1).equals("pool")) continue;
            for (Card c : me.getCardsIn(ZoneType.Battlefield)) {
                if (String.valueOf(c.getId()).equals(m.group(1)) && !c.isTapped() && (c.isCreature() || c.isArtifact())
                        && ability(c, m.group(2), me, null) == null && out.stream().noneMatch(x -> x.card() == c)) {
                    out.add(new Item(c, m.group(2), false, true));
                }
            }
        }
        return new ManaPayment(out);
    }

    /** 只留真的用來召集或即興的牌，再加上 more。 */
    private ManaPayment plus(List<Item> more) {
        List<Item> all = new ArrayList<>(items.stream().filter(tapped::contains).toList());
        all.addAll(more);
        ManaPayment out = new ManaPayment(all);
        out.tapped.addAll(tapped);
        return out;
    }

    /** 重新算一次費用之前呼叫：忘掉上次算的時候哪些牌用來召集或即興。 */
    void begin() {
        tapped.clear();
    }

    /** 從 at 開始往 now 加來源，直到剛好付清。tries 是還能試幾次，盤面很大時不會卡住。 */
    private static boolean fill(List<Item> now, List<Item> spare, int at, ManaPayment base, ManaCostBeingPaid cost,
                                SpellAbility sa, Player me, boolean effect, int[] tries) {
        Set<String> seen = new HashSet<>();
        for (int i = at; i < spare.size(); i++) {
            Item item = spare.get(i);
            if (item.card() == null ? count(now, item) >= count(spare, item) : now.stream().anyMatch(x -> x.card() == item.card())) continue;
            if (!seen.add((item.card() == null ? "pool" : item.card().getName() + free(item.card(), me)) + ":" + item.color())) continue;
            if (tries[0]-- <= 0) return false;
            now.add(item);
            String problem = base.plus(now).validate(cost, sa, me, effect);
            if (problem == null || (problem.startsWith(SHORT) && fill(now, spare, i + 1, base, cost, sa, me, effect, tries))) return true;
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
            SpellAbility ma = ability(card, color, me, null);
            if (ma != null && ma.getSubAbility() == null && ma.getPayCosts() != null && onlyTaps(ma)) out.add(color);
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
                            || ability(c, m.group(2), me, null) == null) continue;
                    out.add(new Item(c, m.group(2), false, false));
                }
            }
        }
        return out;
    }

    /**
     * 回答當下先在費用副本上試付一次，少付、多列、產不出來就直接重問，不用等到施放才失敗。
     * cost 是算過召集、即興之後剩下的（算的時候 tapToPay 已經記下 pay 裡哪些牌用得上）。
     */
    String precheck(ManaCostBeingPaid cost, SpellAbility sa, Player me) {
        String problem = validate(cost, sa, me, false);
        if (problem == null) return null;
        int mana = (int) items.stream().filter(i -> !i.life() && !i.tapOnly()).count();
        if (problem.startsWith("已經付清了")) return problem + "（這個動作只要付 " + cost + "，pay 列了 " + mana + " 個法術力來源）";
        return problem + "（這個動作要付 " + cost + "，pay 列了 " + mana + " 個法術力來源；每一點通用 {1} 也要再列一個來源）";
    }

    /** 記下回答當下的費用。之後才變少的（見 trim），付款時略過用不到的來源。 */
    void agree(ManaCostBeingPaid cost) {
        agreed = cost.getConvertedManaCost();
    }

    /**
     * 費用在作答之後才變少（Harmonize 在 pay 寫好之後才問要橫置哪隻生物減費）：駕駛照原來的費用寫，不是它多列，
     * 只留付得清要用的來源，不多橫置、不多付生命。taken 是選去付其他費用的牌（要橫置減費的那隻），不能再拿來付；其他的先省有代價的，再省寫在後面的。
     * 費用沒有變少時不動；剩下的付不清時不替它補，照原本的規則退回。
     */
    void trim(ManaCostBeingPaid cost, SpellAbility sa, Player me, boolean effect, Set<Card> taken) {
        if (agreed < 0 || cost.getConvertedManaCost() >= agreed) return;
        List<Item> keep = new ArrayList<>(items);
        keep.removeIf(i -> i.card() != null && taken.contains(i.card()) || i.tapOnly() && !tapped.contains(i));
        items = keep;
        if (!covers(keep, cost, sa, me, effect)) return;
        List<Item> order = new ArrayList<>(keep);
        java.util.Collections.reverse(order);
        order.sort(java.util.Comparator.comparing(i -> !costly(i, me)));
        for (boolean again = true; again; ) { // 拿掉一個之後，前面留下的可能也用不到了
            again = false;
            for (Item item : order) {
                List<Item> less = new ArrayList<>(keep);
                if (item.tapOnly() || !less.remove(item) || !covers(less, cost, sa, me, effect)) continue;
                keep = less;
                again = true;
            }
        }
        items = keep;
    }

    /** 這些來源付得清 cost；多的不管。 */
    private boolean covers(List<Item> some, ManaCostBeingPaid cost, SpellAbility sa, Player me, boolean effect) {
        List<Item> now = new ArrayList<>();
        for (Item item : some) {
            now.add(item);
            String problem = with(now).validate(cost, sa, me, effect);
            if (problem == null) return true;
            if (!problem.startsWith(SHORT)) now.remove(now.size() - 1);
        }
        return with(now).validate(cost, sa, me, effect) == null;
    }

    private ManaPayment with(List<Item> some) {
        ManaPayment out = new ManaPayment(some);
        out.tapped.addAll(tapped);
        return out;
    }

    /** 用掉它除了橫置還有別的代價或副作用（付生命、犧牲、傷害）。 */
    private static boolean costly(Item item, Player me) {
        return item.life() || (item.card() != null && !item.tapOnly() && !free(item.card(), me).contains(item.color()));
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
                return cannot(item.card(), item.color());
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
            SpellAbility ma = ability(item.card(), item.color(), me, sa, big);
            if (ma == null) return cannot(item.card(), item.color());
            if (produced(ma, item.color()).stream().noneMatch(c -> cost.isAnyPartPayableWith(colorByte(c), pool))) {
                return "pay 的 " + item.text() + "：" + item.color() + " 付不到剩下的 " + cost;
            }
            // 接在後面的也要設：Gemstone Caverns 有幸運指示物時，任意顏色寫在子異能裡
            List<AbilityManaPart> parts = ma.getAllManaParts();
            for (AbilityManaPart part : parts) {
                if (part.isAnyMana() || part.isComboMana()) part.setExpressChoice(item.color());
            }
            try {
                CostPayment payment = new CostPayment(ma.getPayCosts(), ma);
                if (!payment.payComputerCosts(new AiCostDecision(me, ma, effect))) {
                    return "pay：[" + item.card().getId() + "] " + item.card().getName() + " 的法術力異能付不出它自己的費用";
                }
                me.getGame().getStack().addAndUnfreeze(ma);
                pool.payManaFromAbility(sa, cost, ma);
            } finally {
                parts.forEach(AbilityManaPart::clearExpressChoice);
            }
        }
        if (!cost.isPaid()) return "pay 不夠付：還欠 " + cost;
        return null;
    }
}
