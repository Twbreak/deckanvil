package deckanvil.pilot;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import forge.game.Game;
import forge.game.GameEntity;
import forge.game.GameLogEntry;
import forge.game.GameLogEntryType;
import forge.game.card.Card;
import forge.game.card.CardView;
import forge.game.card.CounterType;
import forge.game.combat.Combat;
import forge.game.phase.PhaseHandler;
import forge.game.player.Player;
import forge.game.player.PlayerView;
import forge.game.spellability.SpellAbility;
import forge.game.spellability.SpellAbilityStackInstance;
import forge.game.zone.ZoneType;

import java.util.Collections;
import java.util.EnumSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;

/**
 * 從某位玩家的視角組出盤面 JSON：只放這位玩家看得到的資訊。
 * 對手手牌只給張數；面朝下或不公開的牌用 CardView.canBeShownTo 判斷。
 */
public final class StateBuilder {
    /** 會轉給 agent 的 GameLog 類型。ZONE_CHANGE 可能洩漏牌庫搜尋結果，先不給。 */
    private static final Set<GameLogEntryType> PUBLIC_LOG = EnumSet.of(
            GameLogEntryType.TURN, GameLogEntryType.MULLIGAN, GameLogEntryType.LAND,
            GameLogEntryType.STACK_ADD, GameLogEntryType.STACK_RESOLVE, GameLogEntryType.COMBAT,
            GameLogEntryType.DAMAGE, GameLogEntryType.LIFE, GameLogEntryType.DISCARD,
            GameLogEntryType.EFFECT_REPLACED, GameLogEntryType.PLAYER_CONTROL, GameLogEntryType.GAME_OUTCOME);
    private static final int MAX_RECENT = 40;

    private final Game game;
    private final Player me;
    private final List<Player> seats;
    private int seenLog = 0;
    /** 這次請求裡出現過的牌，名稱 → 牌面資訊，讓 Python 補 Oracle 文字。 */
    private Map<String, JsonObject> texts = new LinkedHashMap<>();

    public StateBuilder(Game game, Player me, List<Player> seats) {
        this.game = game;
        this.me = me;
        this.seats = seats;
    }

    public String ref(Player p) {
        return "p" + seats.indexOf(p);
    }

    public Player playerByRef(String ref) {
        if (ref == null || !ref.startsWith("p")) {
            return null;
        }
        try {
            int i = Integer.parseInt(ref.substring(1));
            return i >= 0 && i < seats.size() ? seats.get(i) : null;
        } catch (NumberFormatException e) {
            return null;
        }
    }

    public String who(Player p) {
        return p == me ? "you" : "opponent";
    }

    /** 新一次請求開始：清空這次的牌面文字表。 */
    public void begin() {
        texts = new LinkedHashMap<>();
    }

    public JsonObject cardTexts() {
        JsonObject o = new JsonObject();
        texts.forEach(o::add);
        return o;
    }

    public JsonObject state() {
        PhaseHandler ph = game.getPhaseHandler();
        JsonObject s = new JsonObject();
        s.addProperty("turn", ph.getTurn());
        s.addProperty("active", ph.getPlayerTurn() == null ? null : who(ph.getPlayerTurn()));
        s.addProperty("phase", ph.getPhase() == null ? null : ph.getPhase().name());

        Player opp = me.getOpponents().isEmpty() ? null : me.getOpponents().get(0);
        s.add("you", playerInfo(me, true));
        if (opp != null) {
            s.add("opponent", playerInfo(opp, false));
        }

        JsonObject bf = new JsonObject();
        bf.add("you", zone(me, ZoneType.Battlefield, true));
        if (opp != null) {
            bf.add("opponent", zone(opp, ZoneType.Battlefield, true));
        }
        s.add("battlefield", bf);

        JsonArray stack = new JsonArray();
        for (SpellAbilityStackInstance si : game.getStack()) {
            JsonObject m = new JsonObject();
            Card src = si.getSourceCard();
            if (src != null) {
                m.addProperty("source", src.getId());
                m.addProperty("name", visible(src) ? src.getName() : null);
                if (visible(src)) {
                    noteText(src);
                }
            }
            m.addProperty("controller", si.getActivatingPlayer() == null ? null : who(si.getActivatingPlayer()));
            m.addProperty("text", si.getStackDescription());
            stack.add(m);
        }
        s.add("stack", stack);

        Combat combat = ph.getCombat();
        if (combat != null && !combat.getAttackers().isEmpty()) {
            JsonArray atk = new JsonArray();
            for (Card a : combat.getAttackers()) {
                JsonObject m = new JsonObject();
                m.addProperty("attacker", a.getId());
                GameEntity def = combat.getDefenderByAttacker(a);
                if (def instanceof Player dp) {
                    m.addProperty("defender", ref(dp));
                } else if (def instanceof Card dc) {
                    m.addProperty("defender", dc.getId());
                }
                JsonArray bl = new JsonArray();
                for (Card b : combat.getBlockers(a)) {
                    bl.add(b.getId());
                }
                m.add("blockers", bl);
                // 阻擋者死了或離場，攻擊者還是被阻擋（CR 509.1h），所以不能只看 blockers。null＝還沒宣告阻擋
                if (combat.isBlocked(a)) m.addProperty("blocked", true);
                else if (combat.isUnblocked(a)) m.addProperty("blocked", false);
                else m.add("blocked", com.google.gson.JsonNull.INSTANCE);
                atk.add(m);
            }
            s.add("combat", atk);
        }
        return s;
    }

    private JsonObject playerInfo(Player p, boolean self) {
        JsonObject m = new JsonObject();
        m.addProperty("ref", ref(p));
        m.addProperty("name", p.getName());
        m.addProperty("life", p.getLife());
        if (p.getPoisonCounters() > 0) {
            m.addProperty("poison", p.getPoisonCounters());
        }
        if (p.getSpeed() > 0) {
            m.addProperty("speed", p.getSpeed());
        }
        m.addProperty("library", p.getCardsIn(ZoneType.Library).size());
        if (self) {
            m.add("hand", zone(p, ZoneType.Hand, false));
            m.addProperty("lands_played_this_turn", p.getLandsPlayedThisTurn());
            int pool = p.getManaPool().totalMana();
            if (pool > 0) {
                m.addProperty("mana_pool", pool);
                StringBuilder colors = new StringBuilder();
                for (String c : List.of("W", "U", "B", "R", "G", "C")) {
                    colors.append(c.repeat(p.getManaPool().getAmountOfColor(ManaPayment.colorByte(c))));
                }
                m.addProperty("mana_pool_colors", colors.toString());
            }
        } else {
            m.addProperty("hand_count", p.getCardsIn(ZoneType.Hand).size());
            JsonArray shown = new JsonArray();
            for (Card c : p.getCardsIn(ZoneType.Hand)) {
                if (visible(c)) {
                    shown.add(card(c, false));
                }
            }
            if (!shown.isEmpty()) {
                m.add("revealed_hand", shown);
            }
        }
        m.add("graveyard", zone(p, ZoneType.Graveyard, false));
        JsonArray exile = zone(p, ZoneType.Exile, false);
        if (!exile.isEmpty()) {
            m.add("exile", exile);
        }
        return m;
    }

    private JsonArray zone(Player p, ZoneType z, boolean battlefield) {
        JsonArray a = new JsonArray();
        for (Card c : p.getCardsIn(z)) {
            a.add(card(c, battlefield));
        }
        return a;
    }

    public boolean visible(Card c) {
        CardView v = c.getView();
        PlayerView pv = me.getView();
        return v.canBeShownTo(pv);
    }

    public JsonObject card(Card c, boolean battlefield) {
        JsonObject m = new JsonObject();
        m.addProperty("id", c.getId());
        boolean vis = visible(c);
        if (vis && !c.isFaceDown()) {
            m.addProperty("name", c.getName());
            noteText(c);
        } else if (c.isFaceDown() && vis) {
            m.addProperty("name", c.getName());
            m.addProperty("face_down", true);
            noteText(c);
        } else {
            m.addProperty("face_down", true);
        }
        if (c.isToken()) {
            m.addProperty("token", true);
        }
        if (battlefield) {
            if (c.isTapped()) {
                m.addProperty("tapped", true);
            }
            if (c.isCreature()) {
                m.addProperty("power", c.getNetPower());
                m.addProperty("toughness", c.getNetToughness());
                if (c.getDamage() > 0) {
                    m.addProperty("damage", c.getDamage());
                }
                if (c.isSick()) {
                    m.addProperty("sick", true);
                }
            }
            if (c.isPlaneswalker()) {
                m.addProperty("loyalty", c.getCurrentLoyalty());
            }
            if (c.getOwner() != c.getController()) {
                m.addProperty("owner", who(c.getOwner()));
            }
            GameEntity att = c.getEntityAttachedTo();
            if (att instanceof Card ac) {
                m.addProperty("attached_to", ac.getId());
            } else if (att instanceof Player ap) {
                m.addProperty("attached_to", ref(ap));
            }
            JsonObject counters = new JsonObject();
            for (CounterType ct : c.getCounters().elementSet()) {
                counters.addProperty(ct.getName(), c.getCounters(ct));
            }
            if (counters.size() > 0) {
                m.add("counters", counters);
            }
        }
        return m;
    }

    /** 記下這張牌的牌面文字（同名牌只記一次）。 */
    public void noteText(Card c) {
        String name = c.getName();
        if (name == null || name.isEmpty() || texts.containsKey(name)) {
            return;
        }
        CardView.CardStateView st = c.getView().getCurrentState();
        JsonObject t = new JsonObject();
        t.addProperty("cost", st.getManaCost() == null ? "" : st.getManaCost().toString());
        t.addProperty("type", st.getType() == null ? "" : st.getType().toString());
        String text = st.getOracleText();
        if (text == null || text.isBlank()) {
            text = c.getAbilityText();
        }
        t.addProperty("text", text == null ? "" : text.replace("\\n", "\n").trim());
        if (c.isCreature()) {
            t.addProperty("pt", st.getPower() + "/" + st.getToughness());
        }
        texts.put(name, t);
    }

    public void noteText(SpellAbility sa) {
        if (sa.getHostCard() != null) {
            noteText(sa.getHostCard());
        }
    }

    /** 上次呼叫之後新增的公開 GameLog（由舊到新）。 */
    public JsonArray recent() {
        List<GameLogEntry> all = game.getGameLog().getLogEntries(null); // 新的在前
        int n = all.size();
        JsonArray a = new JsonArray();
        if (n <= seenLog) {
            seenLog = n;
            return a;
        }
        List<GameLogEntry> fresh = new java.util.ArrayList<>(all.subList(0, n - seenLog));
        Collections.reverse(fresh);
        seenLog = n;
        int start = 0;
        java.util.List<String> lines = new java.util.ArrayList<>();
        for (GameLogEntry e : fresh) {
            if (PUBLIC_LOG.contains(e.type())) {
                lines.add(e.message());
            }
        }
        if (lines.size() > MAX_RECENT) {
            start = lines.size() - MAX_RECENT;
        }
        for (int i = start; i < lines.size(); i++) {
            a.add(lines.get(i));
        }
        return a;
    }

    /** 目前 GameLog 的筆數，對應回放 JSON 的 steps 序號（大約）。 */
    public int logSize() {
        return game.getGameLog().getLogEntries(null).size();
    }
}
