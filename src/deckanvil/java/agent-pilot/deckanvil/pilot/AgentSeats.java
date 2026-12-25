package deckanvil.pilot;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import forge.LobbyPlayer;
import forge.deck.Deck;
import forge.game.Game;
import forge.game.player.Player;
import forge.item.PaperCard;
import forge.player.GamePlayerUtil;

import java.io.IOException;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeSet;

/**
 * 哪些座位由外部 agent 駕駛，以及跟 bridge 之間的開局／結束訊息。
 * 給 tools/forge-events 的 ReplayRecorder 用（CLI 的 deckanvil pilot 和網頁對打都經過它）：任何會自己建立
 * Forge 對局的程式，只要用 {@link #lobbyPlayer} 建玩家、開局後呼叫 {@link #startGame}，那些座位就改由 agent 決策。
 */
public final class AgentSeats implements AutoCloseable {
    private final Bridge bridge;
    private final Set<Integer> agents;
    private final Map<Integer, StopPoints> stops;
    private List<Player> seats = new ArrayList<>();
    private final List<LobbyPlayer> lobby = new ArrayList<>();

    public AgentSeats(String bridgeAddr, Set<Integer> agents) throws IOException {
        this(bridgeAddr, agents, Map.of());
    }

    /** stops：每個座位的停點；沒列到的座位用 StopPoints.DEFAULT。 */
    public AgentSeats(String bridgeAddr, Set<Integer> agents, Map<Integer, StopPoints> stops) throws IOException {
        int colon = bridgeAddr.lastIndexOf(':');
        this.bridge = new Bridge(bridgeAddr.substring(0, colon), Integer.parseInt(bridgeAddr.substring(colon + 1)));
        this.agents = new TreeSet<>(agents);
        this.stops = new HashMap<>(stops);
    }

    /** 用現成的 Bridge（分支重跑的 ReplayBridge，不連線）。 */
    public AgentSeats(Bridge bridge, Set<Integer> agents, Map<Integer, StopPoints> stops) {
        this.bridge = bridge;
        this.agents = new TreeSet<>(agents);
        this.stops = new HashMap<>(stops);
    }

    /** 解析命令列的 --stops 參數：「座位=停點,停點,...」，例如 0=all 或 1=own:MAIN1,stack:opp。 */
    public static void parseStopsArg(String arg, Map<Integer, StopPoints> into) {
        int eq = arg.indexOf('=');
        if (eq < 0) {
            throw new IllegalArgumentException("--stops 的格式是 座位=停點,停點,...，收到：" + arg);
        }
        into.put(Integer.parseInt(arg.substring(0, eq).trim()), StopPoints.parse(arg.substring(eq + 1)));
    }

    public boolean isAgent(int seat) {
        return agents.contains(seat);
    }

    /** 跟 Python 端的連線：外面自己建 agent 座位的 LobbyPlayer 時用（例如店家賽要套換備牌規則的）。 */
    public Bridge bridge() {
        return bridge;
    }

    /** 這個座位的停點；沒設定是 null（PlayerControllerAgent 會用預設）。 */
    public StopPoints stops(int seat) {
        return stops.get(seat);
    }

    /**
     * 這一局的座位清單（{@link #startGame} 才會填好）。同一個 LobbyPlayer 連打好幾局時（店家賽的一場比賽），
     * 每局建 controller 時要拿當下這份，不能用建 LobbyPlayer 時那份：{@link #newGame} 每局換一份新的。
     */
    public List<Player> currentSeats() {
        return seats;
    }

    /** 登記外面建好的 LobbyPlayer（勝方座位靠它對）；每局 {@link #newGame} 之後重新登記。 */
    public void register(int seat, LobbyPlayer lp) {
        while (lobby.size() <= seat) {
            lobby.add(null);
        }
        lobby.set(seat, lp);
    }

    /** 每局開始前呼叫，清掉上一局的座位。 */
    public void newGame() {
        seats = new ArrayList<>();
        lobby.clear();
    }

    /** 建立第 seat 個座位的 LobbyPlayer：agent 座位用 LobbyPlayerAgent，其他用 Forge AI。 */
    public LobbyPlayer lobbyPlayer(int seat, String deckName) {
        LobbyPlayer lp;
        if (isAgent(seat)) {
            LobbyPlayerAgent a = new LobbyPlayerAgent("Pilot(" + (seat + 1) + ")-" + deckName, bridge, seats, stops.get(seat));
            a.setAiProfile("Default");
            lp = a;
        } else {
            lp = GamePlayerUtil.createAiPlayer("Ai(" + (seat + 1) + ")-" + deckName, seat);
        }
        register(seat, lp);
        return lp;
    }

    /** match.createGame() 之後、startGame 之前呼叫：固定座位，並對每個 agent 座位送 hello。 */
    public void startGame(Game game, int gameIndex, Long seed, List<Deck> decks) {
        seats.addAll(game.getRegisteredPlayers());
        for (int seat : agents) {
            JsonObject hello = new JsonObject();
            hello.addProperty("type", "hello");
            hello.addProperty("game", gameIndex);
            hello.addProperty("seat", seat);
            hello.addProperty("seed", seed);
            JsonArray ps = new JsonArray();
            for (int i = 0; i < seats.size(); i++) {
                JsonObject pm = new JsonObject();
                pm.addProperty("ref", "p" + i);
                pm.addProperty("name", seats.get(i).getName());
                pm.addProperty("deck", decks.get(i).getName());
                pm.addProperty("pilot", isAgent(i) ? "agent" : "forge");
                ps.add(pm);
            }
            hello.add("players", ps);
            hello.add("deck", deckList(decks.get(seat)));
            bridge.send(hello);
        }
    }

    /** 勝方座位；平手或沒有結果時回傳 null。 */
    public Integer winnerSeat(Game game) {
        if (game.getOutcome() == null || game.getOutcome().isDraw()) {
            return null;
        }
        int i = lobby.indexOf(game.getOutcome().getWinningLobbyPlayer());
        return i < 0 ? null : i;
    }

    /** 一局結束時呼叫。log 可以是 null（例如錄製器已經另外存了完整紀錄）。 */
    public void gameOver(Game game, int gameIndex, long ms, boolean timedOut, String error, JsonArray log) {
        Integer winner = winnerSeat(game);
        JsonObject over = new JsonObject();
        over.addProperty("type", "game_over");
        over.addProperty("game", gameIndex);
        if (winner != null) {
            over.addProperty("winner", winner);
        }
        over.addProperty("draw", winner == null);
        over.addProperty("turns", game.getPhaseHandler().getTurn());
        over.addProperty("ms", ms);
        over.addProperty("timed_out", timedOut);
        if (error != null) {
            over.addProperty("error", error);
        }
        if (log != null) {
            over.add("log", log);
        }
        bridge.send(over);
    }

    /** bridge 還連著嗎？斷線後 agent 座位的決策都會交給 Forge AI，主程式不該再開新的一局。 */
    public boolean isConnected() {
        return bridge.isConnected();
    }

    /**
     * 每局開始前呼叫：bridge 斷線就印出原因並回傳 false，主程式應該停止、用 {@link #EXIT_DISCONNECTED} 結束。
     * 不然後面幾局會變成 Forge AI 對 Forge AI，卻還標成 LLM 駕駛。
     */
    public boolean readyForGame(int gameIndex, int games) {
        if (bridge.isConnected()) {
            return true;
        }
        System.err.println("[agent] bridge 已經斷線，停止對打：已完成 " + gameIndex + "／" + games + " 局");
        return false;
    }

    /** bridge 斷線而提早結束時的 exit code。 */
    public static final int EXIT_DISCONNECTED = 3;

    @Override
    public void close() {
        JsonObject bye = new JsonObject();
        bye.addProperty("type", "bye");
        bridge.send(bye);
        bridge.close();
    }

    static JsonArray deckList(Deck deck) {
        JsonArray a = new JsonArray();
        for (Map.Entry<PaperCard, Integer> e : deck.getMain()) {
            PaperCard pc = e.getKey();
            JsonObject m = new JsonObject();
            m.addProperty("name", pc.getName());
            m.addProperty("count", e.getValue());
            try {
                m.addProperty("cost", pc.getRules().getManaCost().toString());
                m.addProperty("type", pc.getRules().getType().toString());
                m.addProperty("text", pc.getRules().getOracleText().replace("\\n", "\n").replace("\r", ""));
            } catch (RuntimeException ignored) {
            }
            a.add(m);
        }
        return a;
    }
}
