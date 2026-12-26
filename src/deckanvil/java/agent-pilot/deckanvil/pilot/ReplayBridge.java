package deckanvil.pilot;

import com.google.gson.Gson;
import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonNull;
import com.google.gson.JsonObject;
import com.google.gson.JsonParser;
import forge.StaticData;
import forge.game.Game;
import forge.game.card.Card;
import forge.game.zone.Zone;
import forge.game.zone.ZoneType;
import forge.game.phase.PhaseType;
import forge.game.player.Player;
import forge.util.MyRandom;

import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.Random;
import java.util.TreeSet;

/**
 * 從紀錄重打一局：不連線，每個決策都用錄下的答案回答，並逐題檢查 Forge 送來的請求、引擎的結果都跟紀錄一樣。
 * 有一點不同就丟 {@link Stop}，不會默默繼續。
 *
 * 有設定 {@link Branch} 時，到了那一題就重新發看不到的牌、換成候選打法，之後雙方都交給 Forge AI。
 */
public final class ReplayBridge extends Bridge {
    /** 這一局不用再打了。Error 而不是 Exception：控制器只接 RuntimeException。 */
    public static final class Stop extends Error {
        public final String status;
        public final int at;

        Stop(String status, int at, String reason) {
            super(reason, null, false, false);
            this.status = status;
            this.at = at;
        }
    }

    /** 到第 target 筆紀錄時，用 deal 重新發牌（null 是不發），之後的亂數換成 rng，回答 answer。 */
    public record Branch(int target, JsonObject answer, Random deal, Random rng) {
    }

    private static final Gson GSON = new Gson();

    private final JsonArray records;
    private final Branch branch;
    private final Map<Player, KnownCards> known = new HashMap<>();
    private List<Player> seats = List.of();
    private int next = 0;
    private boolean chosen = false;
    private boolean handedOver = false;
    private boolean played = false;
    private String castProblem = null;
    private KnownCards.Report report = null;
    private Stop stop = null;
    private JsonArray plan;
    private int step, viewerSeat;
    private JsonObject snapshot;
    /** 路線裡宣告過攻擊或阻擋：步驟用完後繼續讓過，到戰鬥傷害結算才停。 */
    private boolean fought;
    /** 正在回答的是對手的選擇，交給 Forge AI。 */
    private boolean opponentAsked;
    private Map<String, Object> mismatch;

    /** 實際走過的每一步：路線裡的第幾個（從 0 起），-1 是自動讓過。接續時照這個重走，才會停在同一個地方。 */
    private final List<Integer> path = new ArrayList<>();

    public List<Integer> path() { return path; }
    /** 用掉幾個步驟。路線不合法時，就是不合法的那一步是第幾步。 */
    public int used() { return step; }
    /** 停下來是因為下一步跟引擎現在問的不是同一種決策：{step, planned, asked}；不是就 null。 */
    public Map<String, Object> mismatch() { return mismatch; }

    public void preview(JsonArray steps) { plan = steps; }
    public boolean previewing() { return chosen && plan != null; }
    void unsupported() { throw fail("unsupported", "尚未支援的選擇"); }
    public JsonObject snapshot() { return snapshot; }

    boolean opponent(Player player) {
        return previewing() && player != seats.get(viewerSeat);
    }

    boolean responsePending() {
        return step < plan.size() && "response".equals(plan.get(step).getAsJsonObject().get("kind").getAsString());
    }

    /** 只在重播 JVM 中建立假設。未公開的牌只占一個位置，不讀牌名，也不從對手牌表搜尋。 */
    Card responseCard(Player player) {
        if (!responsePending()) return null;
        String name = plan.get(step).getAsJsonObject().get("action").getAsString();
        KnownCards seen = known.get(seats.get(viewerSeat));
        Zone hand = player.getZone(ZoneType.Hand);
        List<Card> cards = new ArrayList<>();
        int unknown = -1;
        for (Card c : hand.getCards()) {
            if (seen.isKnown(c)) {
                if (name.equals(c.getName())) return c;
            } else if (unknown < 0) {
                unknown = cards.size();
            }
            cards.add(c);
        }
        if (unknown < 0) throw fail("no_slot", "沒有未知手牌位置");
        var paper = StaticData.instance().getCommonCards().getCard(name);
        if (paper == null) throw fail("unsupported", "無法建立假設牌");
        Card assumed = Card.fromPaperCard(paper, player);
        assumed.setGameTimestamp(player.getGame().getNextTimestamp());
        cards.set(unknown, assumed);
        hand.setCards(cards);
        return assumed;
    }

    private JsonObject response(JsonObject req) {
        JsonArray actions = req.getAsJsonArray("actions");
        if (!responsePending() || actions.size() != 2)
            throw fail("response_unavailable", "無法在這個時機施放假設牌");
        JsonObject action = actions.get(1).getAsJsonObject();
        path.add(step);
        JsonObject spec = plan.get(step++).getAsJsonObject();
        if (action.has("forge_decides_details") || !spec.get("action").equals(action.get("name")))
            throw fail("unsupported", "假設回應不能委派");
        JsonObject out = new JsonObject();
        out.add("action", action.get("id"));
        out.add("targets", spec.get("targets"));
        out.add("pay", spec.get("pay"));
        return out;
    }

    private String planned() {
        return step < plan.size() ? plan.get(step).getAsJsonObject().get("kind").getAsString() : null;
    }

    private boolean passPlanned() {
        return "priority".equals(planned()) && "pass".equals(plan.get(step).getAsJsonObject().get("action").getAsString());
    }

    /** 堆疊是空的，而路線在等後面的攻擊、阻擋或戰鬥傷害：這次優先權替模型讓過。已經過了那個時機就不讓，免得一路走到別的回合。 */
    private boolean passThrough(JsonObject state) {
        if (state.get("phase").isJsonNull() || state.get("active").isJsonNull()) return false;
        PhaseType phase = PhaseType.valueOf(state.get("phase").getAsString());
        boolean myTurn = "you".equals(state.get("active").getAsString());
        if (step == plan.size()) {
            return fought && !phase.isBefore(PhaseType.COMBAT_DECLARE_ATTACKERS) && phase.isBefore(PhaseType.COMBAT_DAMAGE);
        }
        if ("attack".equals(planned())) return myTurn && phase.isBefore(PhaseType.COMBAT_DECLARE_ATTACKERS);
        return "block".equals(planned()) && (myTurn || phase.isBefore(PhaseType.COMBAT_DECLARE_BLOCKERS));
    }

    private JsonObject simulate(JsonObject req) {
        boolean priority = "priority".equals(req.get("kind").getAsString());
        boolean mine = req.get("seat").getAsInt() == viewerSeat;
        JsonObject out = new JsonObject();
        opponentAsked = !mine && !priority;
        if (opponentAsked) {
            out.addProperty("delegate", true); // 阻擋、犧牲等對手的選擇由 Forge AI 決定
        } else if (!mine) {
            out = response(req);
        } else if (priority && step > 0 && !req.getAsJsonObject("state").getAsJsonArray("stack").isEmpty()) {
            path.add(passPlanned() ? step++ : -1); // 模型寫的「讓過」就是讓堆疊結算
            out.addProperty("action", "pass");
        } else if (priority && passThrough(req.getAsJsonObject("state"))) {
            path.add(-1);
            out.addProperty("action", "pass");
        } else {
            snapshot = req.deepCopy();
            String asked = req.get("kind").getAsString();
            while (!priority && passPlanned()) step++; // 多寫的「讓過」：這個時機引擎沒有問
            if (step == plan.size()) throw fail(priority ? "resolved" : "needs_choice", "");
            String planned = planned();
            JsonObject answer = plan.get(step).getAsJsonObject();
            if (answer.has("delegate")) throw fail("illegal", "推演步驟與當前決策不符");
            if (!asked.equals(planned)) {
                // 停在這裡讓模型看到現在要決定什麼、接著選，不把前面走過的作廢
                mismatch = Map.of("step", step + 1, "planned", planned, "asked", asked);
                throw fail("needs_choice", "");
            }
            path.add(step++);
            fought |= "attack".equals(planned) || "block".equals(planned);
            if (priority) {
                for (JsonElement a : req.getAsJsonArray("actions")) {
                    JsonObject action = a.getAsJsonObject();
                    if (action.has("forge_decides_details") && action.get("id").equals(answer.get("action")))
                        throw fail("unsupported", "此動作仍需引擎代選細節");
                }
            }
            out = answer.deepCopy();
            snapshot = null;
        }
        out.addProperty("type", "answer");
        out.add("id", req.get("id"));
        return out;
    }

    private long branchedAt = 0;

    /** records：每筆是 {"obs": 請求原文, "answer": 答案, "status": 引擎的結果}，照發生的順序。 */
    public ReplayBridge(JsonArray records, Branch branch) {
        this.records = records;
        this.branch = branch;
    }

    /** createGame 之後、開打之前呼叫：開始記每個座位看過哪些牌。 */
    public void watch(Game game) {
        seats = new ArrayList<>(game.getRegisteredPlayers());
        for (Player p : seats) {
            known.put(p, new KnownCards(game, p));
        }
    }

    public Stop stopped() {
        return stop;
    }

    public int answered() {
        return next;
    }

    public KnownCards.Report report() {
        return report;
    }

    public String castProblem() {
        return castProblem;
    }

    /** 換成候選打法的時間（System.nanoTime）；還沒到是 0。 */
    public long branchedAt() {
        return branchedAt;
    }

    private Stop fail(String status, String reason) {
        if (stop == null) {
            stop = new Stop(status, next, reason);
        }
        return stop;
    }

    @Override
    public boolean handedOver() {
        return handedOver;
    }

    @Override
    public void saw(Player viewer, Iterable<Integer> cardIds) {
        KnownCards k = known.get(viewer);
        if (k != null && !handedOver) {
            k.see(cardIds);
        }
    }

    @Override
    public void played(String problem) {
        if (previewing() && problem != null) throw fail("not_played", problem);
        if (chosen && !played) {
            played = true;
            castProblem = problem;
        }
    }

    @Override
    public synchronized JsonObject request(JsonObject req) {
        if (stop != null) {
            throw stop;
        }
        if (previewing()) return simulate(req);
        if (next >= records.size()) {
            throw fail("diverged", "紀錄只有 " + records.size() + " 題，重打時多問了一題");
        }
        JsonObject rec = records.get(next).getAsJsonObject();
        String diff = firstDifference(clean(rec.getAsJsonObject("obs")),
                clean(JsonParser.parseString(GSON.toJson(req)).getAsJsonObject()), "");
        if (diff != null) {
            throw fail("diverged", "請求跟紀錄的 obs 不一樣：" + diff);
        }
        JsonObject answer = rec.getAsJsonObject("answer");
        if (branch != null && next == branch.target()) {
            Player viewer = seats.get(req.get("seat").getAsInt());
            report = known.get(viewer).redeal(branch.deal(), seats);
            MyRandom.setRandom(branch.rng());
            branchedAt = System.nanoTime();
            chosen = true;
            if (plan != null) {
                viewerSeat = seats.indexOf(viewer);
                // 只更換獨立 JVM 中的對手，先前的歷史仍按原控制器重播。
                for (Player p : seats) {
                    if (p != viewer && !(p.getController() instanceof PlayerControllerAgent))
                        p.dangerouslySetController(new PlayerControllerAgent(p.getGame(), p, p.getLobbyPlayer(), this, seats, null));
                }
                return simulate(req);
            }
            answer = branch.answer();
            // 讓過就沒有東西要執行：後面第一個動作是 Forge AI 自己的，打不出來不算候選的問題
            played = answer.has("action") && "pass".equals(answer.get("action").getAsString());
        }
        JsonObject out = answer.deepCopy();
        out.addProperty("type", "answer");
        out.add("id", req.get("id"));
        return out;
    }

    @Override
    public synchronized void send(JsonObject msg) {
        if (!"outcome".equals(msg.get("type").getAsString())) {
            return;
        }
        if (stop != null) {
            throw stop;
        }
        String status = msg.get("status").getAsString();
        String error = msg.has("error") && !msg.get("error").isJsonNull() ? msg.get("error").getAsString() : null;
        if (previewing()) {
            if (opponentAsked && status.equals("delegated")) return;
            if (!status.equals("ok")) throw fail("illegal", error == null ? status : error);
            return;
        }
        if (chosen) {
            if (!status.equals("ok") && !status.equals("delegated")) {
                throw fail("illegal", error == null ? status : error);
            }
            if (status.equals("delegated")) {
                played = true; // Forge AI 自己選的，打不打得出來都是它的選擇
            }
            handedOver = true;
            return;
        }
        JsonElement want = records.get(next).getAsJsonObject().get("status");
        String expected = want == null || want.isJsonNull() ? null : want.getAsString();
        if (expected != null && !expected.equals(status)) {
            throw fail("diverged", "引擎的結果跟紀錄不一樣：紀錄是 " + expected + "，重打是 " + status
                    + (error == null ? "" : "（" + error + "）"));
        }
        next++;
    }

    /** 比對前拿掉流水號：同一批裡前面打了幾局會影響它，跟局面無關。 */
    private static JsonObject clean(JsonObject obs) {
        JsonObject o = obs.deepCopy();
        o.remove("id");
        if (o.has("previous") && o.get("previous").isJsonObject()) {
            o.getAsJsonObject("previous").remove("id");
        }
        return o;
    }

    /** 第一個不一樣的地方（路徑和兩邊的值）；完全一樣是 null。null 和沒有這個欄位算一樣（Gson 送出時會省略 null）。 */
    static String firstDifference(JsonElement a, JsonElement b, String path) {
        a = a == null ? JsonNull.INSTANCE : a;
        b = b == null ? JsonNull.INSTANCE : b;
        if (a.isJsonObject() && b.isJsonObject()) {
            TreeSet<String> keys = new TreeSet<>(a.getAsJsonObject().keySet());
            keys.addAll(b.getAsJsonObject().keySet());
            for (String k : keys) {
                String d = firstDifference(a.getAsJsonObject().get(k), b.getAsJsonObject().get(k),
                        path.isEmpty() ? k : path + "." + k);
                if (d != null) {
                    return d;
                }
            }
            return null;
        }
        if (a.isJsonArray() && b.isJsonArray() && a.getAsJsonArray().size() == b.getAsJsonArray().size()) {
            for (int i = 0; i < a.getAsJsonArray().size(); i++) {
                String d = firstDifference(a.getAsJsonArray().get(i), b.getAsJsonArray().get(i), path + "[" + i + "]");
                if (d != null) {
                    return d;
                }
            }
            return null;
        }
        return a.equals(b) ? null : path + "：紀錄 " + brief(a) + "，重打 " + brief(b);
    }

    private static String brief(JsonElement e) {
        String s = e.toString();
        return s.length() > 120 ? s.substring(0, 120) + "…" : s;
    }
}
