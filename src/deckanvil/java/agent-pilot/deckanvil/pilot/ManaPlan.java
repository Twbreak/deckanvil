package deckanvil.pilot;

import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import forge.ai.AiCardMemory;
import forge.game.card.Card;
import forge.game.card.CardCollection;
import forge.game.card.CardCollectionView;
import forge.game.player.Player;
import forge.game.spellability.SpellAbility;
import forge.game.zone.ZoneType;

import java.util.ArrayList;
import java.util.Comparator;
import java.util.HashMap;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.function.Supplier;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

import static forge.ai.AiCardMemory.MemorySet.HELD_MANA_SOURCES_FOR_NEXT_SPELL;

/** 一次優先權決策的來源清單。預檢和執行使用相同的保留集合，不改動戰場。 */
final class ManaPlan {
    private static final List<String> COLORS = List.of("W", "U", "B", "R", "G", "C");
    private final Player player;
    private final Map<Card, List<String>> sources = new LinkedHashMap<>();
    private final Set<Card> held = new LinkedHashSet<>();

    ManaPlan(Player player) {
        this.player = player;
        for (Card card : player.getCardsIn(ZoneType.Battlefield)) {
            if (card.getManaAbilities().isEmpty()) continue;
            List<String> colors = new ArrayList<>();
            for (String color : COLORS) {
                if (source(card, color, player) != null) colors.add(color);
            }
            sources.put(card, colors);
        }
    }

    /** 付款時會用的那個法術力異能；現在付不了的（條件不符、召喚失調、要先付法術力）是 null。已橫置的列出重置後能產的顏色。 */
    private static SpellAbility source(Card card, String color, Player me) {
        if (!card.isTapped()) return ManaPayment.ability(card, color, me, null);
        for (SpellAbility mana : card.getManaAbilities()) {
            if (mana.canProduce(color) && ManaPayment.writable(mana)) return mana;
        }
        return null;
    }

    JsonArray describe() {
        JsonArray result = new JsonArray();
        sources.forEach((card, colors) -> {
            if (colors.isEmpty()) return; // 現在一個顏色都付不了，列出來只會害駕駛寫錯
            JsonObject o = new JsonObject();
            o.addProperty("id", card.getId());
            o.addProperty("name", card.getName());
            o.addProperty("colors", String.join("", colors));
            o.addProperty("tapped", card.isTapped());
            JsonObject amounts = new JsonObject();
            for (String color : colors) {
                List<String> made = ManaPayment.produced(source(card, color, player), color);
                if (made.stream().distinct().count() > 1) o.addProperty("together", String.join("", made));
                else if (made.size() != 1) amounts.addProperty(color, made.size());
            }
            // 哪些顏色一次不是剛好產一點、現在產幾點（Howlsquad Heavy 每隻哥布林一點）
            if (amounts.size() > 0) o.add("amounts", amounts);
            JsonObject bonus = card.isTapped() ? null : bonus(card, colors);
            if (bonus != null) o.add("bonus", bonus);
            JsonObject limit = limit(card, colors);
            if (limit != null) o.add("limit", limit);
            result.add(o);
        });
        return result;
    }

    /** 同一個顏色還有產得更多、但有使用限制的異能（Tablet of Discovery 的 {R}{R} 只能施放瞬間和法術）：哪個顏色、幾點、什麼限制。 */
    private JsonObject bonus(Card card, List<String> colors) {
        for (String color : colors) {
            int usual = ManaPayment.produced(source(card, color, player), color).size();
            for (SpellAbility mana : card.getManaAbilities()) {
                if (!mana.canProduce(color) || !ManaPayment.writable(mana) || !mana.canPlay()) continue;
                int n = ManaPayment.produced(mana, color).size();
                if (n <= usual || mana.getManaPart().getManaRestrictions().isBlank()) continue;
                JsonObject o = new JsonObject();
                o.addProperty("color", color);
                o.addProperty("amount", n);
                Matcher m = ONLY.matcher(String.valueOf(mana.getDescription()));
                o.addProperty("text", m.find() ? m.group() : "Spend this mana only as the card says.");
                return o;
            }
        }
        return null;
    }

    private static final Pattern ONLY = Pattern.compile("Spend this mana only[^.]*\\.");

    /** 有些顏色只能用在特定的地方（例如 Secluded Courtyard 的彩色只能施放指定類別的生物）：哪些顏色、牌面怎麼寫、選了哪個類別。 */
    private static JsonObject limit(Card card, List<String> colors) {
        String limited = "", text = "";
        for (String color : colors) {
            boolean free = false;
            String why = "";
            for (SpellAbility mana : card.getManaAbilities()) {
                if (!mana.canProduce(color) || !ManaPayment.writable(mana) || (!card.isTapped() && !mana.canPlay())) continue;
                if (mana.getManaPart().getManaRestrictions().isBlank()) {
                    free = true;
                } else {
                    Matcher m = ONLY.matcher(String.valueOf(mana.getDescription()));
                    why = m.find() ? m.group() : "Spend this mana only as the card says.";
                }
            }
            if (!free && !why.isEmpty()) {
                limited += color;
                text = why;
            }
        }
        if (limited.isEmpty()) return null;
        JsonObject o = new JsonObject();
        o.addProperty("colors", limited);
        o.addProperty("text", text);
        if (card.hasChosenType() && text.contains("chosen type")) o.addProperty("chosen", card.getChosenType());
        return o;
    }

    // 一個來源只保留一次。若雙色地已被分配，嘗試把原來的顏色轉給另一個來源。
    private boolean reserve(String color, List<Card> available, Map<Card, String> assigned, Set<Card> seen) {
        for (Card card : available) {
            if (!sources.get(card).contains(color) || !seen.add(card)) continue;
            String other = assigned.get(card);
            if (other == null || reserve(other, available, assigned, seen)) {
                assigned.put(card, color);
                return true;
            }
        }
        return false;
    }

    static boolean requested(JsonObject answer) {
        return !PlayerControllerAgent.arr(answer, "pay_from").isEmpty()
                || !PlayerControllerAgent.arr(answer, "reserve_colors").isEmpty();
    }

    void clear() {
        held.clear();
    }

    String select(JsonObject answer, SpellAbility action) {
        Set<Integer> allowed = new HashSet<>();
        for (JsonElement value : PlayerControllerAgent.arr(answer, "pay_from")) {
            int id = value.getAsInt();
            if (!allowed.add(id) || sources.keySet().stream().noneMatch(c -> c.getId() == id)) {
                return "pay_from 來源不存在或重複：" + id;
            }
        }
        List<Card> available = new ArrayList<>();
        for (Card c : sources.keySet()) {
            if (!allowed.isEmpty() && !allowed.contains(c.getId())) held.add(c);
            if (c.isTapped() || allowed.contains(c.getId()) || (c.isCreature() && c.isSick())) continue;
            if (c == action.getHostCard() && action.getPayCosts() != null && action.getPayCosts().hasTapCost()) continue;
            available.add(c);
        }
        available.sort(Comparator.comparingInt(c -> sources.get(c).size()));
        Map<Card, String> assigned = new HashMap<>();
        for (JsonElement value : PlayerControllerAgent.arr(answer, "reserve_colors")) {
            String color = value.getAsString();
            if (!COLORS.contains(color) || !reserve(color, available, assigned, new HashSet<>())) {
                return "無法在指定支付來源以外保留 " + color + "，請檢查可用來源";
            }
        }
        held.addAll(assigned.keySet());
        return null;
    }

    CardCollection filter(CardCollectionView untapped) {
        CardCollection filtered = new CardCollection(untapped);
        filtered.removeIf(held::contains);
        return filtered;
    }

    <T> T during(Supplier<T> action) {
        List<Card> added = new ArrayList<>();
        try {
            for (Card card : held) {
                if (!AiCardMemory.isRememberedCard(player, card, HELD_MANA_SOURCES_FOR_NEXT_SPELL)) {
                    AiCardMemory.rememberCard(player, card, HELD_MANA_SOURCES_FOR_NEXT_SPELL);
                    added.add(card);
                }
            }
            return action.get();
        } finally {
            for (Card card : added) {
                AiCardMemory.forgetCard(player, card, HELD_MANA_SOURCES_FOR_NEXT_SPELL);
            }
        }
    }
}
