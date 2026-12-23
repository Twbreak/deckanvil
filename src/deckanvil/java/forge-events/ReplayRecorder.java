import com.google.gson.Gson;
import com.google.gson.GsonBuilder;
import com.google.gson.JsonObject;
import com.google.gson.JsonParser;
import forge.GuiDesktop;
import forge.LobbyPlayer;
import forge.ai.LobbyPlayerAi;
import forge.ai.PlayerControllerAi;
import forge.ai.SideboardAdvisor;
import forge.deck.Deck;
import forge.deck.DeckSection;
import forge.deck.io.DeckSerializer;
import forge.item.PaperCard;
import forge.game.Game;
import forge.game.GameEntity;
import forge.game.GameLogEntry;
import forge.game.GameRules;
import forge.game.GameType;
import forge.game.Match;
import forge.game.card.Card;
import forge.game.card.CounterType;
import forge.game.combat.Combat;
import forge.game.phase.PhaseHandler;
import forge.game.player.Player;
import forge.game.player.RegisteredPlayer;
import forge.game.spellability.SpellAbilityStackInstance;
import forge.game.zone.ZoneType;
import forge.gui.GuiBase;
import forge.model.FModel;
import forge.player.GamePlayerUtil;
import deckanvil.pilot.AgentSeats;
import deckanvil.pilot.LobbyPlayerAgent;
import deckanvil.pilot.PlayerControllerAgent;
import deckanvil.pilot.StopPoints;

import java.io.BufferedReader;
import java.io.File;
import java.io.InputStreamReader;
import java.io.OutputStreamWriter;
import java.io.PrintWriter;
import java.io.Writer;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.EnumSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;
import java.util.Observable;
import java.util.Observer;
import java.util.zip.GZIPOutputStream;

/**
 * 跑 Forge AI 對 AI 對局，每一筆 GameLog 紀錄都附上完整盤面快照，輸出回放 JSON。
 *
 * 用法（工作目錄必須是 Forge 安裝資料夾，才會讀到 forge.profile.properties）：
 *   java -cp forge-gui-desktop-...jar;tools/forge-events/build ReplayRecorder \
 *        --out out_dir --games N [--first F --step K | --only G1,G2,...] [--seed S] [--timeout SEC]
 *        [--bridge host:port --agent 0 [--agent 1] [--stops SEAT=SPEC]...]
 *        [--ai-dir DIR] [--ai SEAT=設定檔]... [--search SEAT=on|max]... deckA.dck deckB.dck
 *
 * --first／--step：這個行程跑第 F、F+K、F+2K… 局（共 N 局），讓好幾個 Forge 行程平行錄同一批；
 * 局號決定檔名和亂數：第 g 局的亂數種子是 gameSeed(S, g)，不管拆成幾個行程，同一局都打得一模一樣。
 * --only：只跑這幾局（逗號分隔的局號，取代 --games／--first／--step），批次指令續跑時補沒打完的局用。
 *
 * --agent 指定由外部 agent（LLM）駕駛的座位，決策透過 --bridge 問 Python 端（tools/agent-pilot 的
 * deckanvil.pilot.AgentSeats）；沒給就是雙方都是 Forge AI。
 *
 * --ai：這個座位的 Forge AI 用哪一個設定檔（.ai 的檔名）；--search：這個座位出手前先試算（見 {@link #searchFirst}）。
 * --ai-dir：設定檔從這個資料夾載入，不用 Forge 的 res/ai（難度和風格由 Python 端的 viewer/forgeai.py 合併好）。
 * 沒指定的座位照舊：Forge 偏好設定裡的設定檔、不試算。
 *
 * 每局寫一個 game-XXX.json.gz（schema 見 docs/replay-schema.md），並在 stdout 印一行
 * REPLAY<TAB>局號<TAB>檔名<TAB>勝方座位或-<TAB>回合數<TAB>毫秒<TAB>步數。
 *
 * --serve：店家賽用。載入一次卡牌資料後，從 stdin 一行讀一場比賽（JSON），打完再讀下一場：
 *   {"id": "t01-r1-m01", "decks": ["a.dck", "b.dck"], "out": "比賽的 games 資料夾", "seed": 123,
 *    "maxGames": 3, "winsNeeded": 2, "sideboard": false, "first": -1, "timeout": 120,
 *    "bridge": "127.0.0.1:port", "agents": [{"seat": 0, "stops": "own:MAIN1,..."}]}
 * 同一個 Match 連打到有人贏 winsNeeded 局或打滿 maxGames 局（第二局起由上一局的輸家先手）。
 * sideboard：第二局起雙方用 Forge 的 SideboardAdvisor 看對手牌組換備牌（LLM 座位也一樣，不問 LLM）。
 * ai（選填）：雙方的 AI 設定檔名稱。search（選填）：這些座位的 Forge AI 出手前先試算（見 {@link #searchFirst}），
 * 例如 {"0": "on", "1": "max"}。--ai-dir 在開 --serve 的時候給。
 * first：第一局由哪個座位先手（決賽圈的高種子）；-1 是擲硬幣。
 * bridge／agents（選填）：這場有 LLM 駕駛，agents 列出的座位透過 bridge 問 Python 端（每場一條連線，打完送 bye）。
 * 開下一局前 bridge 已經斷線就不再打，這場回報 error「LLM 連線中斷」，已經打完的局照算。
 * stdout 每局印一行、整場打完印一行，都是「DECKANVIL 」加 JSON（type 是 game／match），開始收工作前印 type=ready。
 */
public class ReplayRecorder {
    static final ZoneType[] ZONES = {ZoneType.Hand, ZoneType.Battlefield, ZoneType.Graveyard,
            ZoneType.Exile, ZoneType.Command};

    public static void main(String[] args) throws Exception {
        String out = "replays";
        int games = 1;
        int first = 0;
        int step = 1;
        List<Integer> only = null;
        Long seed = null;
        int timeout = 120;
        List<String> decks = new ArrayList<>();
        String bridgeAddr = null;
        boolean serve = false;
        java.util.Set<Integer> agentSeats = new java.util.TreeSet<>();
        java.util.Map<Integer, deckanvil.pilot.StopPoints> agentStops = new java.util.HashMap<>();
        Map<Integer, String> profiles = new java.util.TreeMap<>();
        Map<Integer, String> search = new java.util.TreeMap<>();
        String aiDir = null;
        for (int i = 0; i < args.length; i++) {
            switch (args[i]) {
                case "--serve" -> serve = true;
                case "--out" -> out = args[++i];
                case "--games" -> games = Integer.parseInt(args[++i]);
                case "--first" -> first = Integer.parseInt(args[++i]);
                case "--step" -> step = Integer.parseInt(args[++i]);
                case "--only" -> {
                    only = new ArrayList<>();
                    for (String x : args[++i].split(",")) if (!x.isBlank()) only.add(Integer.parseInt(x.trim()));
                }
                case "--seed" -> seed = Long.parseLong(args[++i]);
                case "--timeout" -> timeout = Integer.parseInt(args[++i]);
                case "--bridge" -> bridgeAddr = args[++i];
                case "--agent" -> agentSeats.add(Integer.parseInt(args[++i]));
                case "--stops" -> AgentSeats.parseStopsArg(args[++i], agentStops);
                case "--ai" -> parseSeat("--ai", args[++i], profiles);
                case "--search" -> parseSeat("--search", args[++i], search);
                case "--ai-dir" -> aiDir = args[++i];
                default -> decks.add(args[i]);
            }
        }
        if (decks.size() != 2 && !serve) {
            System.err.println("需要剛好兩副 .dck 牌組");
            System.exit(2);
        }
        System.setProperty("java.awt.headless", "true");
        GuiBase.setInterface(new GuiDesktop());
        FModel.initialize(null, null);
        loadProfiles(aiDir);
        if (serve) {
            serveMatches();
            System.exit(0);
        }
        if (seed != null) forge.util.MyRandom.setRandom(new java.util.Random(seed));

        Files.createDirectories(Path.of(out));
        List<Deck> loaded = new ArrayList<>();
        for (String d : decks) {
            Deck deck = DeckSerializer.fromFile(new File(d));
            if (deck == null) throw new IllegalArgumentException("讀不到牌組 " + d);
            loaded.add(deck);
        }
        if (!agentSeats.isEmpty() && bridgeAddr == null) {
            System.err.println("--agent 需要搭配 --bridge");
            System.exit(2);
        }
        AgentSeats agents = agentSeats.isEmpty() ? null : new AgentSeats(bridgeAddr, agentSeats, agentStops);
        if (only != null) games = only.size();
        for (int j = 0; j < games; j++) {
            int g = only != null ? only.get(j) : first + j * step;
            if (agents != null && !agents.readyForGame(g, games)) {
                agents.close();
                System.exit(AgentSeats.EXIT_DISCONNECTED);
            }
            // 每局重設亂數：第 g 局只跟種子和局號有關，跟前面打了幾局、在哪個行程打都無關
            if (seed != null) forge.util.MyRandom.setRandom(new GameRandom(gameSeed(seed, g)));
            List<RegisteredPlayer> players = new ArrayList<>();
            if (agents != null) agents.newGame();
            for (int i = 0; i < loaded.size(); i++) {
                RegisteredPlayer rp = new RegisteredPlayer(loaded.get(i));
                String deckName = loaded.get(i).getName();
                LobbyPlayer lp = agents != null ? agents.lobbyPlayer(i, deckName)
                        : GamePlayerUtil.createAiPlayer("Ai(" + (i + 1) + ")-" + deckName, i);
                if (profiles.containsKey(i)) ((LobbyPlayerAi) lp).setAiProfile(profiles.get(i));
                rp.setPlayer(lp);
                players.add(rp);
            }
            GameRules rules = new GameRules(GameType.Constructed);
            rules.setAppliedVariants(EnumSet.of(GameType.Constructed));
            rules.setGamesPerMatch(1);
            Match match = new Match(rules, players, "Replay");
            Game game = match.createGame();
            searchFirst(game, search);
            Recorder rec = new Recorder(game, loaded);
            game.getGameLog().addObserver(rec);
            game.setNoGUIUser();
            if (agents != null) agents.startGame(game, g, seed, loaded);
            long t0 = System.currentTimeMillis();
            Thread th = new Thread(() -> {
                try {
                    match.startGame(game);
                } catch (Throwable t) {
                    rec.error = t.toString();
                    t.printStackTrace();
                }
            });
            th.setDaemon(true);
            th.start();
            th.join(timeout * 1000L);
            if (th.isAlive()) {
                rec.timedOut = true;
                try {
                    game.setGameOver(forge.game.GameEndReason.Draw);
                } catch (Throwable ignored) {
                }
                th.join(5000);
            }
            long ms = System.currentTimeMillis() - t0;
            Path file = Path.of(out, String.format("game-%03d.json.gz", g));
            try (Writer w = new OutputStreamWriter(new GZIPOutputStream(Files.newOutputStream(file)),
                    StandardCharsets.UTF_8)) {
                rec.write(w, ms, g, seed);
            }
            Integer win = rec.winnerSeat();
            if (agents != null) agents.gameOver(game, g, ms, rec.timedOut, rec.error, null);
            // 給 Python 端解析的進度行
            System.out.println("REPLAY\t" + g + "\t" + file.getFileName() + "\t" + (win == null ? "-" : win)
                    + "\t" + game.getPhaseHandler().getTurn() + "\t" + ms + "\t" + rec.steps.size());
            System.out.flush();
        }
        if (agents != null) agents.close();
        System.exit(0);
    }

    // ------------------------------------------------------------------ Forge AI 的難度和風格（PlayGame、店家賽也用）

    /** 「座位=值」（--ai、--search）加進 out。 */
    static void parseSeat(String option, String arg, Map<Integer, String> out) {
        int eq = arg.indexOf('=');
        if (eq < 1 || eq == arg.length() - 1) throw new IllegalArgumentException(option + " 要寫成 座位=值：" + arg);
        out.put(Integer.parseInt(arg.substring(0, eq)), arg.substring(eq + 1));
    }

    /** --ai-dir：AI 設定檔改從這個資料夾載入（Python 端合併好難度和風格的那一份），取代 Forge 的 res/ai。 */
    static void loadProfiles(String dir) {
        if (dir != null) forge.ai.AiProfileUtil.loadAllProfiles(dir.endsWith(File.separator) ? dir : dir + File.separator);
    }

    /**
     * 讓這些座位的 Forge AI 出手前先試算（Flat Monte Carlo）：挑幾個候選打法，重洗看不到的牌，各試打幾次再選。
     * modes：座位 → on（試算的量照 AI 設定檔）或 max（至少用 Forge 最強的量，跟桌面版 HostedMatch 一樣）。
     * 這裡逐座位設，另一方可以不試算。createGame 之後、startGame 之前呼叫（調度也會用到）。
     * 試算有時間上限（max 是每個決定 1.5 秒、每回合 6 秒），所以同一個種子重跑不保證一樣。
     * 用反射呼叫：這是 Forge 2.0.16 才有的功能，之後可能改名；改了只有會試算的難度不能用，不會讓整個錄製器編譯不過。
     */
    static void searchFirst(Game game, Map<Integer, String> modes) throws Exception {
        for (var mode : modes.entrySet()) {
            Object ai = ((PlayerControllerAi) game.getRegisteredPlayers().get(mode.getKey()).getController()).getAi();
            try {
                ai.getClass().getMethod("setFlatMonteCarloOverride", Boolean.class).invoke(ai, true);
                ai.getClass().getMethod("setFlatMonteCarloMaxOverride", Boolean.class).invoke(ai, mode.getValue().equals("max"));
            } catch (NoSuchMethodException e) {
                throw new IllegalStateException("這一版 Forge 的 AI 不會試算，請把難度改成「快速」", e);
            }
        }
    }

    // ------------------------------------------------------------------ --serve：店家賽一場一場打

    static final Gson LINE = new GsonBuilder().serializeNulls().disableHtmlEscaping().create();

    static void emit(Map<String, Object> m) {
        System.out.println("DECKANVIL " + LINE.toJson(m));
        System.out.flush();
    }

    static void serveMatches() throws Exception {
        BufferedReader in = new BufferedReader(new InputStreamReader(System.in, StandardCharsets.UTF_8));
        Map<String, Object> ready = new LinkedHashMap<>();
        ready.put("type", "ready");
        emit(ready);
        String line;
        while ((line = in.readLine()) != null) {
            if (line.isBlank()) continue;
            JsonObject job = JsonParser.parseString(line).getAsJsonObject();
            String id = job.get("id").getAsString();
            try {
                playMatch(id, job);
            } catch (Throwable t) {
                t.printStackTrace();
                Map<String, Object> m = new LinkedHashMap<>();
                m.put("type", "match");
                m.put("id", id);
                m.put("error", t.toString());
                emit(m);
            }
        }
    }

    static void playMatch(String id, JsonObject job) throws Exception {
        List<Deck> decks = new ArrayList<>();
        for (var d : job.getAsJsonArray("decks")) {
            Deck deck = DeckSerializer.fromFile(new File(d.getAsString()));
            if (deck == null) throw new IllegalArgumentException("讀不到牌組 " + d.getAsString());
            decks.add(deck);
        }
        Path out = Path.of(job.get("out").getAsString());
        Files.createDirectories(out);
        long seed = job.get("seed").getAsLong();
        int maxGames = job.get("maxGames").getAsInt();
        int winsNeeded = job.get("winsNeeded").getAsInt();
        boolean sideboard = job.get("sideboard").getAsBoolean();
        int first = job.has("first") ? job.get("first").getAsInt() : -1;
        int timeout = job.has("timeout") ? job.get("timeout").getAsInt() : 120;

        forge.util.MyRandom.setRandom(new java.util.Random(seed));
        AgentSeats agents = serveAgents(job);
        try {
            playMatch(id, job, decks, out, seed, maxGames, winsNeeded, sideboard, first, timeout, agents);
        } finally {
            if (agents != null) agents.close();  // 送 bye，Python 端的 bridge 收到就結束
        }
    }

    /** 這場的 LLM 座位（"bridge"、"agents"）；沒有就是 null。 */
    static AgentSeats serveAgents(JsonObject job) throws java.io.IOException {
        if (!job.has("bridge") || job.get("bridge").isJsonNull()) return null;
        java.util.Set<Integer> seats = new java.util.TreeSet<>();
        Map<Integer, StopPoints> stops = new java.util.HashMap<>();
        for (var a : job.getAsJsonArray("agents")) {
            JsonObject o = a.getAsJsonObject();
            int seat = o.get("seat").getAsInt();
            seats.add(seat);
            if (o.has("stops") && !o.get("stops").getAsString().isBlank()) {
                stops.put(seat, StopPoints.parse(o.get("stops").getAsString()));
            }
        }
        if (seats.isEmpty()) return null;
        return new AgentSeats(job.get("bridge").getAsString(), seats, stops);
    }

    static void playMatch(String id, JsonObject job, List<Deck> decks, Path out, long seed, int maxGames,
                          int winsNeeded, boolean sideboard, int first, int timeout, AgentSeats agents) throws Exception {
        com.google.gson.JsonArray ai = job.has("ai") && job.get("ai").isJsonArray() ? job.getAsJsonArray("ai") : null;
        List<RegisteredPlayer> players = new ArrayList<>();
        for (int i = 0; i < decks.size(); i++) {
            String deckName = decks.get(i).getName();
            String name = "Ai(" + (i + 1) + ")-" + deckName;
            // AI 設定檔：有指定就用指定的，沒有就跟一般對打一樣用 Forge 偏好設定裡選的那個；
            // LLM 座位的設定檔是它交給 Forge AI 的決策用的
            String profile = ai != null && i < ai.size() && !ai.get(i).isJsonNull() ? ai.get(i).getAsString()
                    : ((LobbyPlayerAi) GamePlayerUtil.createAiPlayer(name, i)).getAiProfile();
            LobbyPlayerAi lp = agents != null && agents.isAgent(i)
                    ? new TourneyAgentLobby("Pilot(" + (i + 1) + ")-" + deckName, agents, i, sideboard, first)
                    : new TourneyLobby(name, sideboard, first);
            lp.setAiProfile(profile);
            RegisteredPlayer rp = new RegisteredPlayer(decks.get(i));
            rp.setPlayer(lp);
            players.add(rp);
        }
        GameRules rules = new GameRules(GameType.Constructed);
        rules.setAppliedVariants(EnumSet.of(GameType.Constructed));
        rules.setGamesPerMatch(3);
        Match match = new Match(rules, players, "Tournament");

        Map<Integer, String> search = new java.util.TreeMap<>();
        if (job.has("search")) {
            for (var s : job.getAsJsonObject("search").entrySet()) search.put(Integer.parseInt(s.getKey()), s.getValue().getAsString());
        }

        int[] wins = {0, 0};
        int draws = 0;
        int g = 0;
        String error = null;
        while (g < maxGames && wins[0] < winsNeeded && wins[1] < winsNeeded) {
            if (agents != null && !agents.isConnected()) {
                // 不然後面幾局會變成 Forge AI 對 Forge AI，卻還標成 LLM 駕駛
                System.err.println("[agent] bridge 已經斷線，這場停在第 " + g + " 局");
                error = "LLM 連線中斷";
                break;
            }
            forge.util.MyRandom.setRandom(new GameRandom(gameSeed(seed, g)));
            List<Map<String, Integer>> before = new ArrayList<>();
            for (RegisteredPlayer rp : players) before.add(mainCounts(rp.getDeck()));
            if (agents != null) {
                agents.newGame();  // 新的座位清單；同一組 LobbyPlayer 重新登記
                for (int i = 0; i < players.size(); i++) agents.register(i, players.get(i).getPlayer());
            }
            Game game = match.createGame();
            searchFirst(game, search);
            Recorder rec = new Recorder(game, decks);
            game.getGameLog().addObserver(rec);
            game.setNoGUIUser();
            if (agents != null) agents.startGame(game, g, seed, decks);
            long t0 = System.currentTimeMillis();
            Thread th = new Thread(() -> {
                try {
                    match.startGame(game);
                } catch (Throwable t) {
                    rec.error = t.toString();
                    t.printStackTrace();
                }
            });
            th.setDaemon(true);
            th.start();
            th.join(timeout * 1000L);
            if (th.isAlive()) {
                rec.timedOut = true;
                try {
                    game.setGameOver(forge.game.GameEndReason.Draw);
                } catch (Throwable ignored) {
                }
                th.join(5000);
            }
            long ms = System.currentTimeMillis() - t0;
            Path file = out.resolve(String.format("game-%03d.json.gz", g));
            try (Writer w = new OutputStreamWriter(new GZIPOutputStream(Files.newOutputStream(file)),
                    StandardCharsets.UTF_8)) {
                rec.write(w, ms, g, seed);
            }
            Integer win = rec.winnerSeat();
            if (agents != null) agents.gameOver(game, g, ms, rec.timedOut, rec.error, null);
            if (win == null) draws++;
            else wins[win]++;
            List<List<String>> swaps = new ArrayList<>();
            for (int i = 0; i < players.size(); i++) swaps.add(swapText(before.get(i), mainCounts(players.get(i).getDeck())));
            Map<String, Object> m = new LinkedHashMap<>();
            m.put("type", "game");
            m.put("id", id);
            m.put("index", g);
            m.put("file", file.getFileName().toString());
            m.put("winner", win);
            m.put("turns", game.getPhaseHandler().getTurn());
            m.put("ms", ms);
            m.put("steps", rec.steps.size());
            m.put("sideboard", swaps);
            emit(m);
            g++;
        }
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("type", "match");
        m.put("id", id);
        m.put("wins", List.of(wins[0], wins[1]));
        m.put("draws", draws);
        m.put("error", error);
        emit(m);
    }

    static Map<String, Integer> mainCounts(Deck deck) {
        Map<String, Integer> m = new TreeMap<>();
        for (PaperCard c : deck.getMain().toFlatList()) m.merge(c.getName(), 1, Integer::sum);
        return m;
    }

    /** 這局開打前換了什麼：「-2 卡名」「+1 卡名」，換下來的在前面。 */
    static List<String> swapText(Map<String, Integer> before, Map<String, Integer> after) {
        List<String> out = new ArrayList<>();
        List<String> in = new ArrayList<>();
        java.util.Set<String> names = new java.util.TreeSet<>(before.keySet());
        names.addAll(after.keySet());
        for (String n : names) {
            int d = after.getOrDefault(n, 0) - before.getOrDefault(n, 0);
            if (d < 0) out.add(d + " " + n);
            else if (d > 0) in.add("+" + d + " " + n);
        }
        out.addAll(in);
        return out;
    }

    /** 店家賽的玩家：Forge AI，只是換備牌和第一局先後手由這裡決定。 */
    static class TourneyLobby extends LobbyPlayerAi {
        final boolean sideboard;
        final int first;

        TourneyLobby(String name, boolean sideboard, int first) {
            super(name, null);
            this.sideboard = sideboard;
            this.first = first;
        }

        @Override
        public Player createIngamePlayer(Game game, int id) {
            Player p = new Player(getName(), game, id);
            p.setFirstController(new TourneyController(game, p, this));
            return p;
        }
    }

    static class TourneyController extends PlayerControllerAi {
        final TourneyLobby lobby;

        TourneyController(Game game, Player p, TourneyLobby lobby) {
            super(game, p, lobby);
            this.lobby = lobby;
        }

        @Override
        public List<PaperCard> sideboard(Deck deck, GameType gameType, String message) {
            return tourneySideboard(getGame(), getPlayer(), deck, lobby.sideboard);
        }

        @Override
        public Player chooseStartingPlayer(boolean isFirstGame) {
            Player p = tourneyFirst(getGame(), isFirstGame, lobby.first);
            return p != null ? p : super.chooseStartingPlayer(isFirstGame);
        }
    }

    /** 店家賽的 LLM 參賽者：決策交給 agent（PlayerControllerAgent），換備牌和第一局先後手跟 Forge 參賽者一樣。 */
    static class TourneyAgentLobby extends LobbyPlayerAgent {
        final AgentSeats agents;
        final int seat;
        final boolean sideboard;
        final int first;

        TourneyAgentLobby(String name, AgentSeats agents, int seat, boolean sideboard, int first) {
            super(name, agents.bridge(), null, agents.stops(seat));
            this.agents = agents;
            this.seat = seat;
            this.sideboard = sideboard;
            this.first = first;
        }

        @Override
        public Player createIngamePlayer(Game game, int id) {
            Player p = new Player(getName(), game, id);
            p.setFirstController(new TourneyAgentController(game, p, this));
            return p;
        }
    }

    static class TourneyAgentController extends PlayerControllerAgent {
        final TourneyAgentLobby lobby;

        TourneyAgentController(Game game, Player p, TourneyAgentLobby lobby) {
            // 座位清單用這一局的（同一個 LobbyPlayer 會連打好幾局）
            super(game, p, lobby, lobby.agents.bridge(), lobby.agents.currentSeats(), lobby.agents.stops(lobby.seat));
            this.lobby = lobby;
        }

        @Override
        public List<PaperCard> sideboard(Deck deck, GameType gameType, String message) {
            return tourneySideboard(getGame(), getPlayer(), deck, lobby.sideboard);
        }

        @Override
        public Player chooseStartingPlayer(boolean isFirstGame) {
            Player p = tourneyFirst(getGame(), isFirstGame, lobby.first);
            return p != null ? p : super.chooseStartingPlayer(isFirstGame);
        }
    }

    /** 換備牌：沒打開就不換；打開時用 SideboardAdvisor 看對手上一局的主牌組換（不必開 Monte Carlo）。 */
    static List<PaperCard> tourneySideboard(Game game, Player player, Deck deck, boolean enabled) {
        if (!enabled || !deck.has(DeckSection.Sideboard)) return null;
        List<PaperCard> main = deck.get(DeckSection.Main).toFlatList();
        List<PaperCard> side = deck.get(DeckSection.Sideboard).toFlatList();
        Match match = game.getMatch();
        List<List<PaperCard>> opponents = new ArrayList<>();
        List<String> names = new ArrayList<>();
        for (RegisteredPlayer rp : match.getPlayers()) {
            if (rp == player.getRegisteredPlayer()) continue;
            List<PaperCard> known = match.getPlayedMain(rp);
            if (known != null && !known.isEmpty()) {
                opponents.add(known);
                names.add(rp.getPlayer().getName());
            }
        }
        if (opponents.isEmpty()) return null;
        SideboardAdvisor.Result plan = SideboardAdvisor.advise(player, main, side, opponents, names,
                SideboardAdvisor.maxSwapsFor(main.size()));
        if (plan.swaps.isEmpty()) return null;
        List<PaperCard> next = new ArrayList<>(main);
        for (SideboardAdvisor.Swap s : plan.swaps) {
            if (next.remove(s.out)) next.add(s.in);
        }
        return next;
    }

    /** 第一局有指定先手（決賽圈的高種子）就照指定，回傳那個玩家；其他情況回傳 null，照 Forge（上一局的輸家選，AI 一律先手）。 */
    static Player tourneyFirst(Game game, boolean isFirstGame, int first) {
        List<Player> ps = new ArrayList<>(game.getPlayers());
        if (isFirstGame && first >= 0 && first < ps.size()) return ps.get(first);
        return null;
    }

    /** 第 g 局的亂數種子（splitmix64）：相鄰局號的種子差很多，java.util.Random 的前幾個數才不會相關。 */
    static long gameSeed(long seed, int g) {
        long z = seed + (g + 1) * 0x9E3779B97F4A7C15L;
        z = (z ^ (z >>> 30)) * 0xBF58476D1CE4E5B9L;
        z = (z ^ (z >>> 27)) * 0x94D049BB133111EBL;
        return z ^ (z >>> 31);
    }

    /**
     * 對局用的亂數。抽出來的數跟 java.util.Random 完全一樣，只多做一件事：呼叫堆疊超過 MAX_DEPTH 層時丟 StackOverflowError。
     *
     * 兩張 Flashback 都在墳場、其中一張可以打時，Forge 2.0.16 的 AI 會無窮遞迴：A 能不能重放 B，要先問 B 能不能重放 A
     *（ComputerUtil.targetPlayableSpellCard → PumpAi → canPlaySa → targetPlayableSpellCard…）。每一層都抽亂數，
     * 直到堆疊爆掉才放棄這次決策。真的爆掉的深度每次差幾十層，抽掉的亂數也就不一樣多，之後整局都跟著不同。
     * 固定在同一層停下來，同一個種子才會每次都打得一樣。
     * Forge 本來就會接住這個錯誤，所以 AI 的反應不變。
     *
     * 實測（7 副牌、322 局）：沒碰到遞迴時最深 74 層；真的爆掉在 3400 層左右，JVM 還沒編譯、只用直譯時約 1700 層。
     */
    static class GameRandom extends java.util.Random {
        static final int MAX_DEPTH = 500;
        private static final StackWalker WALKER = StackWalker.getInstance();

        GameRandom(long seed) {
            super(seed);
        }

        @Override
        protected int next(int bits) {
            if (WALKER.walk(s -> s.limit(MAX_DEPTH + 1L).count()) > MAX_DEPTH) {
                throw new StackOverflowError("AI 遞迴超過 " + MAX_DEPTH + " 層");
            }
            return super.next(bits);
        }
    }

    static class Recorder implements Observer {
        final Game game;
        final List<Deck> decks;
        final List<Map<String, Object>> steps = new ArrayList<>();
        boolean timedOut = false;
        String error = null;
        int seenLog = 0;

        final List<Player> seats;

        Recorder(Game game, List<Deck> decks) {
            this.game = game;
            this.decks = decks;
            // 輸掉的玩家會從 getPlayers() 移除，所以座位要在開局時固定下來
            this.seats = new ArrayList<>(game.getPlayers());
        }

        @Override
        public void update(Observable o, Object arg) {
            // GameLog 每 add 一筆就通知一次；getAllEntries 是舊到新。
        // 在通知當下拍盤面快照，所以每一步的盤面就是「這一筆 log 發生時」的狀態。
            List<GameLogEntry> all = game.getGameLog().getAllEntries();
            int n = all.size();
            for (int i = seenLog; i < n; i++) {
                GameLogEntry e = all.get(i);
                Map<String, Object> step = new LinkedHashMap<>();
                step.put("i", steps.size());
                step.put("kind", e.type().name());
                step.put("text", e.message());
                step.put("state", snapshot());
                steps.add(step);
            }
            seenLog = n;
        }

        Integer winnerSeat() {
            if (game.getOutcome() == null || game.getOutcome().isDraw()) return null;
            String name = game.getOutcome().getWinningLobbyPlayer().getName();
            for (Player p : seats) if (p.getName().equals(name)) return seat(p);
            return null;
        }

        Map<String, Object> snapshot() {
            Map<String, Object> s = new LinkedHashMap<>();
            PhaseHandler ph = game.getPhaseHandler();
            s.put("turn", ph.getTurn());
            s.put("active", ph.getPlayerTurn() == null ? null : seat(ph.getPlayerTurn()));
            s.put("phase", ph.getPhase() == null ? null : ph.getPhase().name());
            List<Map<String, Object>> ps = new ArrayList<>();
            for (Player p : seats) {
                Map<String, Object> pm = new LinkedHashMap<>();
                pm.put("seat", seat(p));
                pm.put("life", p.getLife());
                pm.put("poison", p.getPoisonCounters());
                pm.put("library", p.getCardsIn(ZoneType.Library).size());
                Map<String, Object> zones = new LinkedHashMap<>();
                for (ZoneType z : ZONES) {
                    List<Map<String, Object>> cs = new ArrayList<>();
                    for (Card c : p.getCardsIn(z)) cs.add(card(c, z == ZoneType.Battlefield));
                    zones.put(z.name().toLowerCase(), cs);
                }
                pm.put("zones", zones);
                ps.add(pm);
            }
            s.put("players", ps);
            List<Map<String, Object>> stack = new ArrayList<>();
            for (SpellAbilityStackInstance si : game.getStack()) {
                Map<String, Object> m = new LinkedHashMap<>();
                Card src = si.getSourceCard();
                m.put("source", src == null ? null : src.getId());
                m.put("name", src == null ? null : src.getName());
                m.put("controller", si.getActivatingPlayer() == null ? null : seat(si.getActivatingPlayer()));
                m.put("text", si.getStackDescription());
                stack.add(m);
            }
            s.put("stack", stack);
            Combat combat = ph.getCombat();
            if (combat != null) {
                List<Map<String, Object>> atk = new ArrayList<>();
                for (Card a : combat.getAttackers()) {
                    Map<String, Object> m = new LinkedHashMap<>();
                    m.put("attacker", a.getId());
                    GameEntity def = combat.getDefenderByAttacker(a);
                    m.put("defender", def instanceof Player dp ? "p" + seat(dp) : def instanceof Card dc ? dc.getId() : null);
                    List<Integer> bl = new ArrayList<>();
                    for (Card b : combat.getBlockers(a)) bl.add(b.getId());
                    m.put("blockers", bl);
                    atk.add(m);
                }
                s.put("combat", atk);
            }
            return s;
        }

        int seat(Player p) {
            return seats.indexOf(p);
        }

        Map<String, Object> card(Card c, boolean onBattlefield) {
            Map<String, Object> m = new LinkedHashMap<>();
            m.put("id", c.getId());
            m.put("name", c.isFaceDown() ? null : c.getName());
            if (c.isTapped()) m.put("tapped", true);
            if (c.isToken()) m.put("token", true);
            if (c.isFaceDown()) m.put("faceDown", true);
            if (c.isCreature()) {
                m.put("power", c.getNetPower());
                m.put("toughness", c.getNetToughness());
                if (c.getDamage() > 0) m.put("damage", c.getDamage());
                if (onBattlefield && c.isSick()) m.put("sick", true);
            }
            if (c.getOwner() != c.getController()) m.put("controller", seat(c.getController()));
            Card att = c.getAttachedTo();
            if (att != null) m.put("attachedTo", att.getId());
            var counters = c.getCounters();
            if (counters != null && !counters.isEmpty()) {
                Map<String, Integer> cm = new LinkedHashMap<>();
                for (CounterType k : counters.elementSet()) cm.put(k.toString(), counters.count(k));
                m.put("counters", cm);
            }
            return m;
        }

        void write(Writer w, long ms, int index, Long seed) {
            Map<String, Object> root = new LinkedHashMap<>();
            root.put("schema", "deckanvil-replay/1");
            root.put("source", "forge-events");
            root.put("approximate", false);
            root.put("game", index);
            root.put("seed", seed);
            List<Map<String, Object>> players = new ArrayList<>();
            for (Player p : seats) {
                Map<String, Object> pm = new LinkedHashMap<>();
                pm.put("seat", seat(p));
                pm.put("name", p.getName());
                pm.put("deck", decks.get(seat(p)).getName());
                players.add(pm);
            }
            root.put("players", players);
            Map<String, Object> result = new LinkedHashMap<>();
            result.put("winner", winnerSeat());
            result.put("turns", game.getPhaseHandler().getTurn());
            result.put("ms", ms);
            result.put("timedOut", timedOut);
            result.put("error", error);
            root.put("result", result);
            root.put("steps", steps);
            Gson gson = new GsonBuilder().serializeNulls().create();
            gson.toJson(root, w);
        }
    }
}
