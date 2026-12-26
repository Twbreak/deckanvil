import com.google.gson.Gson;
import com.google.gson.GsonBuilder;
import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import com.google.gson.JsonParser;
import deckanvil.pilot.AgentSeats;
import deckanvil.pilot.KnownCards;
import deckanvil.pilot.ReplayBridge;
import deckanvil.pilot.StopPoints;
import forge.GuiDesktop;
import forge.deck.Deck;
import forge.deck.io.DeckSerializer;
import forge.game.Game;
import forge.game.GameRules;
import forge.game.GameType;
import forge.game.Match;
import forge.game.player.GameLossReason;
import forge.game.player.Player;
import forge.game.player.RegisteredPlayer;
import forge.game.zone.ZoneType;
import forge.gui.GuiBase;
import forge.model.FModel;

import java.io.BufferedReader;
import java.io.File;
import java.io.InputStreamReader;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.EnumSet;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Random;
import java.util.Set;
import java.util.TreeMap;
import java.util.TreeSet;

/**
 * 分支重跑（deckanvil branch，見 docs/branch.md）：從錄好的一局重打到某個決策，重新發看不到的牌、換成候選打法，
 * 再由雙方的 Forge AI 打完，回報誰贏。載入一次卡牌資料後，從 stdin 一行讀一份工作（JSON）：
 *   {"id": "…", "decks": ["a.dck", "b.dck"], "seed": 這一批的種子, "game": 局號, "timeout": 秒,
 *    "agents": [{"seat": 0, "stops": "own:MAIN1,…"}], "records": [{"obs", "answer", "status"}, …],
 *    "target": 第幾筆紀錄, "tasks": [{"candidate": "c1", "deal": 0, "seed": 這次發牌的種子, "answer": {…}}]}
 * ai（選填）：跟錄這一局時一樣的 Forge AI 設定 {"dir": 設定檔資料夾, "profiles": {"1": 設定檔}, "search": {"1": "max"}}
 * （見 ReplayRecorder 的 --ai-dir、--ai、--search）。漏了的話對手會打得不一樣，重打就對不上紀錄。
 * 沒有 target 時只照紀錄打完整局（檢查這一局能不能重打）。
 *
 * 每次都從開局重打，不複製盤面：GameCopier 會漏掉一部分狀態，用同一個種子重打才準。
 *
 * stdout 每次打完印一行「DECKANVIL 」加 JSON（type 是 check 或 playout），一份工作做完印 type=done，開始前印 type=ready。
 * 逾時的那一局停不下來的話會繼續抽亂數、影響後面的局，所以逾時之後這個行程就結束（exit code 4），由 Python 端重開。
 */
public class BranchRunner {
    static final int EXIT_TIMED_OUT = 4;
    /** 發牌和之後對局的亂數都從同一個種子來，加這個數分成兩條不相關的亂數。 */
    static final long DEAL_SALT = 0x5DEECE66DL;
    static final Gson LINE = new GsonBuilder().serializeNulls().disableHtmlEscaping().create();

    public static void main(String[] args) throws Exception {
        System.setProperty("java.awt.headless", "true");
        GuiBase.setInterface(new GuiDesktop());
        FModel.initialize(null, null);
        BufferedReader in = new BufferedReader(new InputStreamReader(System.in, StandardCharsets.UTF_8));
        emit(new LinkedHashMap<>(Map.of("type", "ready")));
        String line;
        while ((line = in.readLine()) != null) {
            if (line.isBlank()) continue;
            JsonObject job = JsonParser.parseString(line).getAsJsonObject();
            String id = job.get("id").getAsString();
            if (job.has("target")) {
                for (JsonElement t : job.getAsJsonArray("tasks")) play(id, job, t.getAsJsonObject());
            } else {
                play(id, job, null);
            }
            Map<String, Object> m = new LinkedHashMap<>();
            m.put("type", "done");
            m.put("id", id);
            emit(m);
        }
        System.exit(0);
    }

    static void emit(Map<String, Object> m) {
        System.out.println("DECKANVIL " + LINE.toJson(m));
        System.out.flush();
    }

    static void play(String id, JsonObject job, JsonObject task) throws Exception {
        Map<String, Object> out = new LinkedHashMap<>();
        out.put("type", task == null ? "check" : "playout");
        out.put("id", id);
        ReplayBridge.Branch branch = null;
        if (task != null) {
            out.put("candidate", task.get("candidate").getAsString());
            out.put("deal", task.get("deal").getAsInt());
            long s = task.get("seed").getAsLong();
            branch = new ReplayBridge.Branch(job.get("target").getAsInt(), task.getAsJsonObject("answer"),
                    new Random(ReplayRecorder.gameSeed(s ^ DEAL_SALT, 0)),
                    new ReplayRecorder.GameRandom(ReplayRecorder.gameSeed(s, 0)));
        }
        long t0 = System.nanoTime();
        ReplayBridge bridge = new ReplayBridge(job.getAsJsonArray("records"), branch);
        boolean preview = task != null && task.has("steps");
        if (preview) bridge.preview(task.getAsJsonArray("steps"));
        Throwable[] error = {null};
        Game[] game = {null};
        List<Player> seats = new ArrayList<>();
        AgentSeats[] agents = {null};
        Thread th = new Thread(() -> {
            try {
                agents[0] = agentSeats(job, bridge);
                Match match = setUp(job, agents[0], bridge, game, seats);
                match.startGame(game[0]);
            } catch (Throwable t) {
                error[0] = t;
            }
        });
        th.setDaemon(true);
        th.start();
        th.join(job.get("timeout").getAsInt() * 1000L);
        boolean timedOut = th.isAlive();
        long now = System.nanoTime();
        out.put("ms", (now - t0) / 1_000_000);
        out.put("replay_ms", bridge.branchedAt() == 0 ? null : (bridge.branchedAt() - t0) / 1_000_000);
        String status = "ok";
        String reason = null;
        if (timedOut) {
            status = "timeout";
            reason = "超過 " + job.get("timeout").getAsInt() + " 秒還沒打完";
        } else if (bridge.stopped() != null) {
            status = bridge.stopped().status;
            reason = bridge.stopped().getMessage();
            out.put("at", bridge.stopped().at);
        } else if (error[0] != null) {
            error[0].printStackTrace();
            status = "error";
            reason = error[0].toString();
        } else if (task != null && bridge.report() == null) {
            status = "diverged";
            reason = "對局在到達這一題之前就結束了";
        } else if (task == null && bridge.answered() != job.getAsJsonArray("records").size()) {
            status = "diverged";
            reason = "對局提早結束，紀錄還有 " + (job.getAsJsonArray("records").size() - bridge.answered()) + " 題沒問到";
            out.put("at", bridge.answered());
        } else if (bridge.castProblem() != null) {
            status = "not_played";
            reason = bridge.castProblem();
        }
        if (status.equals("ok")) {
            String problem = result(game[0], seats, agents[0], out);
            if (problem != null) {
                status = "winner_mismatch";
                reason = problem;
            }
        }
        KnownCards.Report r = bridge.report();
        if (preview) {
            out.put("used", bridge.used());
            out.put("path", bridge.path());
            if (bridge.mismatch() != null) out.put("mismatch", bridge.mismatch());
            if (!timedOut && bridge.snapshot() != null && ("resolved".equals(status) || "needs_choice".equals(status)))
                out.put("observation", bridge.snapshot());
        } else if (r != null) {
            out.put("kept", r.kept().stream().map(k -> {
                Map<String, Object> m = new LinkedHashMap<>();
                m.put("seat", k.seat());
                m.put("zone", k.zone());
                m.put("slot", k.slot());
                m.put("id", k.id());
                m.put("name", k.name());
                return m;
            }).toList());
            out.put("warnings", r.warnings());
            out.put("deal_id", r.dealId());
        }
        out.put("status", status);
        out.put("reason", reason);
        emit(out);
        if (timedOut) System.exit(EXIT_TIMED_OUT);
    }

    static AgentSeats agentSeats(JsonObject job, ReplayBridge bridge) {
        Set<Integer> seats = new TreeSet<>();
        Map<Integer, StopPoints> stops = new HashMap<>();
        for (JsonElement a : job.getAsJsonArray("agents")) {
            JsonObject o = a.getAsJsonObject();
            int seat = o.get("seat").getAsInt();
            seats.add(seat);
            if (o.has("stops") && !o.get("stops").getAsString().isBlank()) {
                stops.put(seat, StopPoints.parse(o.get("stops").getAsString()));
            }
        }
        return new AgentSeats(bridge, seats, stops);
    }

    /** 目前載入的 AI 設定檔資料夾；null 是 Forge 自己的 res/ai。 */
    private static String aiDir;

    private static Map<Integer, String> seatMap(JsonObject o, String key) {
        Map<Integer, String> out = new TreeMap<>();
        if (o.has(key)) o.getAsJsonObject(key).entrySet().forEach(e -> out.put(Integer.parseInt(e.getKey()), e.getValue().getAsString()));
        return out;
    }

    /** 跟 ReplayRecorder.main 的每一局同樣的順序開局（先設亂數再建玩家），少一步就會打得不一樣。 */
    static Match setUp(JsonObject job, AgentSeats agents, ReplayBridge bridge, Game[] game, List<Player> seats) throws Exception {
        List<Deck> decks = new ArrayList<>();
        JsonArray files = job.getAsJsonArray("decks");
        for (JsonElement d : files) {
            Deck deck = DeckSerializer.fromFile(new File(d.getAsString()));
            if (deck == null) throw new IllegalArgumentException("讀不到牌組 " + d.getAsString());
            decks.add(deck);
        }
        int g = job.get("game").getAsInt();
        long seed = job.get("seed").getAsLong();
        forge.util.MyRandom.setRandom(new ReplayRecorder.GameRandom(ReplayRecorder.gameSeed(seed, g)));
        JsonObject ai = job.has("ai") ? job.getAsJsonObject("ai") : new JsonObject();
        if (ai.has("dir") && !ai.get("dir").getAsString().equals(aiDir)) {
            aiDir = ai.get("dir").getAsString();
            ReplayRecorder.loadProfiles(aiDir);
        }
        Map<Integer, String> profiles = seatMap(ai, "profiles");
        List<RegisteredPlayer> players = new ArrayList<>();
        agents.newGame();
        for (int i = 0; i < decks.size(); i++) {
            RegisteredPlayer rp = new RegisteredPlayer(decks.get(i));
            forge.LobbyPlayer lp = agents.lobbyPlayer(i, decks.get(i).getName());
            if (profiles.containsKey(i)) ((forge.ai.LobbyPlayerAi) lp).setAiProfile(profiles.get(i));
            rp.setPlayer(lp);
            players.add(rp);
        }
        GameRules rules = new GameRules(GameType.Constructed);
        rules.setAppliedVariants(EnumSet.of(GameType.Constructed));
        rules.setGamesPerMatch(1);
        Match match = new Match(rules, players, "Replay");
        game[0] = match.createGame();
        ReplayRecorder.searchFirst(game[0], seatMap(ai, "search"));
        // Forge AI 每次思考預設最多 5 秒，電腦忙的時候會提早收手、選得不一樣，同樣的輸入就會有不同的結果。
        // 放寬到跟這一局的上限一樣：想太久的局會變成 timeout，不會默默打成另一局。
        game[0].AI_TIMEOUT = job.get("timeout").getAsInt();
        game[0].setNoGUIUser();
        seats.addAll(game[0].getRegisteredPlayers());
        bridge.watch(game[0]);
        agents.startGame(game[0], g, seed, decks);
        return match;
    }

    /**
     * 寫進勝負，並用第二種方法核對；對不起來回傳原因。
     * 第一種是 Forge 的對局結果（GameOutcome 的贏家），第二種是每位玩家自己的落敗標記，
     * 因為生命歸零、中毒、抽乾牌庫落敗的，再看那個數字是不是真的到了。
     */
    static String result(Game game, List<Player> seats, AgentSeats agents, Map<String, Object> out) {
        Integer winner = agents.winnerSeat(game);
        out.put("winner", winner);
        out.put("turns", game.getPhaseHandler().getTurn());
        out.put("end", game.getOutcome() == null ? null : game.getOutcome().getWinCondition().name());
        List<Integer> life = new ArrayList<>();
        List<String> losses = new ArrayList<>();
        List<Integer> alive = new ArrayList<>();
        String problem = null;
        for (int i = 0; i < seats.size(); i++) {
            Player p = seats.get(i);
            GameLossReason loss = p.getOutcome() == null ? null : p.getOutcome().lossState;
            life.add(p.getLife());
            losses.add(loss == null ? null : loss.name());
            if (loss == null) {
                alive.add(i);
            } else if (loss == GameLossReason.LifeReachedZero && p.getLife() > 0
                    || loss == GameLossReason.Poisoned && p.getPoisonCounters() < 10
                    || loss == GameLossReason.Milled && !p.getCardsIn(ZoneType.Library).isEmpty()) {
                problem = "座位 " + i + " 的落敗原因是 " + loss + "，但最後的生命 " + p.getLife() + "、中毒 "
                        + p.getPoisonCounters() + "、牌庫 " + p.getCardsIn(ZoneType.Library).size() + " 張對不起來";
            }
        }
        out.put("life", life);
        out.put("losses", losses);
        if (game.getOutcome() == null) return "對局結束了，但沒有結果";
        if (winner == null ? alive.size() == 1 : alive.size() != 1 || !alive.get(0).equals(winner)) {
            problem = "Forge 說贏家是座位 " + winner + "，但沒有落敗標記的座位是 " + alive;
        }
        return problem;
    }
}
