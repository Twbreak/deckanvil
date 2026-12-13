package deckanvil.pilot;

import com.google.common.eventbus.Subscribe;
import forge.game.Game;
import forge.game.card.Card;
import forge.game.event.GameEventCardChangeZone;
import forge.game.event.GameEventShuffle;
import forge.game.player.Player;
import forge.game.zone.Zone;
import forge.game.zone.ZoneType;

import java.util.ArrayList;
import java.util.Collections;
import java.util.HashSet;
import java.util.List;
import java.util.Random;
import java.util.Set;
import java.util.TreeSet;

/**
 * 一個座位（viewer）知道哪些手牌和牌庫裡的牌，以及照它的視角重新發看不到的牌。
 *
 * Forge 的 HiddenInfoShuffler 只看「現在能不能給你看」，占卜過、公開過的牌都會被洗掉，所以這裡自己記：
 * - viewer 的控制器看過的牌（{@link Bridge#saw}：占卜、刺探、檢索、公開、看對手手牌…）；
 * - 從公開的區域（戰場、墳場、放逐、堆疊）回到手牌或牌庫的牌；
 * - viewer 自己從手牌放回牌庫的牌。
 * 牌庫洗牌之後，那副牌庫裡的就全部忘掉。記不準的情況放進 {@link #warnings}，不會默默略過。
 */
public final class KnownCards {
    private final Game game;
    private final Player viewer;
    private final Set<Integer> known = new HashSet<>();
    /** 曾經看過的牌；先洗牌、再把選好的牌放到牌庫頂時（例如檢索到牌庫頂）要靠它認回來。 */
    private final Set<Integer> everSeen = new HashSet<>();
    private final Set<String> warnings = new TreeSet<>();

    public KnownCards(Game game, Player viewer) {
        this.game = game;
        this.viewer = viewer;
        game.subscribeToEvents(this);
    }

    public Player viewer() {
        return viewer;
    }

    public void see(Iterable<Integer> ids) {
        for (int id : ids) {
            known.add(id);
            everSeen.add(id);
        }
    }

    private static boolean hidden(ZoneType z) {
        return z == ZoneType.Hand || z == ZoneType.Library;
    }

    @Subscribe
    public void onMove(GameEventCardChangeZone e) {
        if (e.to() == null || !hidden(e.to().zoneType())) {
            return;
        }
        int id = e.card().getId();
        ZoneType from = e.from() == null ? null : e.from().zoneType();
        boolean mine = e.to().player() != null && e.to().player().getId() == viewer.getId();
        if (from == null) {
            return; // 開局把牌放進牌庫
        }
        if (!hidden(from)) {
            if (e.card().isFaceDown() && !mine && !everSeen.contains(id)) {
                warnings.add("opponent_face_down_returned"); // 對手面朝下的牌回到手牌或牌庫
            } else {
                see(List.of(id));
            }
        } else if (e.to().zoneType() == ZoneType.Library) {
            if (from == ZoneType.Library) {
                if (everSeen.contains(id)) {
                    known.add(id);
                }
            } else if (mine) {
                see(List.of(id));
            } else if (known.remove(id)) {
                warnings.add("opponent_returned_known_card"); // 已知的手牌放回牌庫：viewer 不一定知道放的是哪張
            }
        }
    }

    @Subscribe
    public void onShuffle(GameEventShuffle e) {
        for (Player p : game.getRegisteredPlayers()) {
            if (p.getId() == e.player().getId()) {
                for (Card c : p.getZone(ZoneType.Library).getCards()) {
                    known.remove(c.getId());
                }
            }
        }
    }

    private boolean isKnown(Card c) {
        return known.contains(c.getId()) || c.getView().canBeShownTo(viewer.getView());
    }

    /**
     * 重新發牌的結果：留在原位的牌（座位用 seats 的順序）、記不準的情況，和這次發牌的代號
     * （雙方手牌和牌庫順序的雜湊，一樣就是同一次發牌）。
     */
    public record Report(List<Kept> kept, List<String> warnings, String dealId) {
    }

    /** slot：牌庫裡從上面數來第幾張（0 是最上面）；手牌是在手上的順序。 */
    public record Kept(int seat, String zone, int slot, int id, String name) {
    }

    /**
     * 照 viewer 的視角重新發牌：每位玩家看不到的手牌和牌庫合在一起洗，再發回原本那些位置；看得到的留在原位。
     * rng 是 null 時不動牌，只回報哪些牌會留著。
     */
    public Report redeal(Random rng, List<Player> seats) {
        List<Kept> kept = new ArrayList<>();
        Set<String> warn = new TreeSet<>(warnings);
        for (int seat = 0; seat < seats.size(); seat++) {
            Player p = seats.get(seat);
            List<Zone> zones = List.of(p.getZone(ZoneType.Hand), p.getZone(ZoneType.Library));
            List<Card> pool = new ArrayList<>();
            for (Zone z : zones) {
                int slot = 0;
                for (Card c : z.getCards()) {
                    if (!isKnown(c)) {
                        pool.add(c);
                    } else if (p != viewer || z.getZoneType() != ZoneType.Hand) {
                        kept.add(new Kept(seat, z.getZoneType().name().toLowerCase(), slot, c.getId(), c.getName()));
                    }
                    slot++;
                }
            }
            for (ZoneType t : List.of(ZoneType.Battlefield, ZoneType.Exile)) {
                for (Card c : p.getCardsIn(t)) {
                    if (c.isFaceDown() && !isKnown(c)) { // viewer 看不到是什麼，但沒有重新發（例如 Bomat Courier 放逐的牌）
                        warn.add(p == viewer ? "own_face_down_kept" : "opponent_face_down_kept");
                    }
                }
            }
            if (rng == null || pool.isEmpty()) {
                continue;
            }
            // 先照編號排好再洗：結果只跟種子和「有哪些牌」有關，跟真正的牌序無關
            pool.sort(java.util.Comparator.comparingInt(Card::getId));
            Collections.shuffle(pool, rng);
            int next = 0;
            for (Zone z : zones) {
                List<Card> cards = new ArrayList<>();
                for (Card c : z.getCards()) {
                    cards.add(isKnown(c) ? c : null);
                }
                for (int i = 0; i < cards.size(); i++) {
                    if (cards.get(i) == null) {
                        cards.set(i, pool.get(next++));
                    }
                }
                z.setCards(cards);
            }
        }
        long hash = 1125899906842597L;
        for (Player p : seats) {
            for (ZoneType t : List.of(ZoneType.Hand, ZoneType.Library)) {
                for (Card c : p.getZone(t).getCards()) {
                    hash = hash * 1000003L + c.getId();
                }
                hash = hash * 1000003L - 1;
            }
        }
        return new Report(kept, List.copyOf(warn), Long.toHexString(hash));
    }
}
