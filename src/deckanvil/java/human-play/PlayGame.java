import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import deckanvil.play.Link;
import deckanvil.play.WebGui;
import forge.GuiDesktop;
import forge.LobbyPlayer;
import forge.deck.Deck;
import forge.deck.io.DeckSerializer;
import forge.game.Game;
import forge.game.GameRules;
import forge.game.GameType;
import forge.game.Match;
import forge.game.player.Player;
import forge.game.player.RegisteredPlayer;
import forge.gui.GuiBase;
import forge.gui.control.FControlGameEventHandler;
import forge.localinstance.properties.ForgePreferences.FPref;
import forge.model.FModel;
import forge.player.GamePlayerUtil;
import forge.player.LobbyPlayerHuman;
import forge.player.PlayerControllerHuman;

import java.io.File;
import java.io.OutputStreamWriter;
import java.io.Writer;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.EnumSet;
import java.util.List;
import java.util.concurrent.CountDownLatch;
import java.util.zip.GZIPOutputStream;

/**
 * 真人（座位 0）在網頁上對 Forge AI 打一局，同時照樣錄回放。
 * 用法：PlayGame --link host:port --out 資料夾 --seed N [--ai-dir 資料夾] [--ai 1=設定檔] [--search 1=on|max] 我的牌組.dck 對手.dck
 * 畫面透過 --link 接到 Python 端（deckanvil.viewer.play），訊息格式見 WebGui。
 * 打完寫 game-000.json.gz，並在 stdout 印跟 ReplayRecorder 一樣的 REPLAY 進度行。
 */
public class PlayGame {
    /** Forge 建立真人玩家時會把名稱裡的「Human」換掉，錄製器就對不出勝方；這裡照原名建立。 */
    static class Human extends LobbyPlayerHuman {
        Human(String name) {
            super(name);
        }

        @Override
        public Player createIngamePlayer(Game game, int id) {
            Player p = new Player(getName(), game, id);
            p.setFirstController(new PlayerControllerHuman(game, p, this) {
                @Override
                public void updateAchievements() {
                    // 桌面版的成就：會寫進 forge-user/achievements，這裡用不到
                }
            });
            return p;
        }
    }

    public static void main(String[] args) throws Exception {
        String addr = null;
        String out = null;
        long seed = 1;
        List<Deck> decks = new ArrayList<>();
        // 對手的難度和風格，跟錄製器的參數一樣
        java.util.Map<Integer, String> profiles = new java.util.TreeMap<>();
        java.util.Map<Integer, String> search = new java.util.TreeMap<>();
        String aiDir = null;
        for (int i = 0; i < args.length; i++) {
            switch (args[i]) {
                case "--link" -> addr = args[++i];
                case "--out" -> out = args[++i];
                case "--seed" -> seed = Long.parseLong(args[++i]);
                case "--ai" -> ReplayRecorder.parseSeat("--ai", args[++i], profiles);
                case "--search" -> ReplayRecorder.parseSeat("--search", args[++i], search);
                case "--ai-dir" -> aiDir = args[++i];
                default -> decks.add(DeckSerializer.fromFile(new File(args[i])));
            }
        }
        System.setProperty("java.awt.headless", "true");
        GuiBase.setInterface(new GuiDesktop());
        FModel.initialize(null, prefs -> {
            prefs.setPref(FPref.UI_SELECT_FROM_CARD_DISPLAYS, false); // 用清單問，不用桌面版的拖曳視窗
            prefs.setPref(FPref.UI_ENABLE_SOUNDS, false); // 不然 Java 會直接從這台電腦的喇叭播出牌音效
            prefs.setPref(FPref.UI_VOL_SOUNDS, "0");
            prefs.setPref(FPref.UI_ENABLE_MUSIC, false);
            prefs.setPref(FPref.UI_VOL_MUSIC, "0");
            prefs.setPref(FPref.UI_SEPARATE_UNDO_BUTTON, true); // 「復原」是另一顆按鈕，不佔用「結束回合」的位置
            prefs.setPref(FPref.UI_SHOW_ACTIONABLE_HIGHLIGHTS, true); // 告訴網頁哪些牌現在能用
            return null;
        });
        ReplayRecorder.loadProfiles(aiDir);
        Link link = new Link(addr);
        forge.util.MyRandom.setRandom(new ReplayRecorder.GameRandom(ReplayRecorder.gameSeed(seed, 0)));

        List<RegisteredPlayer> players = new ArrayList<>();
        for (int i = 0; i < 2; i++) {
            // 座位名稱跟 AI 對打一樣（Ai(1)-牌組名）：回放、文字 log 和分析都認這個格式，網頁上顯示成「我方」
            LobbyPlayer lp = i == 0 ? new Human("Ai(1)-" + decks.get(0).getName())
                    : GamePlayerUtil.createAiPlayer("Ai(2)-" + decks.get(1).getName(), 1);
            if (profiles.containsKey(i)) ((forge.ai.LobbyPlayerAi) lp).setAiProfile(profiles.get(i));
            RegisteredPlayer rp = new RegisteredPlayer(decks.get(i));
            rp.setPlayer(lp);
            players.add(rp);
        }
        GameRules rules = new GameRules(GameType.Constructed);
        rules.setAppliedVariants(EnumSet.of(GameType.Constructed));
        rules.setGamesPerMatch(1);
        rules.setWarnAboutAICards(false); // 不關的話，開局會把對手牌組裡「AI 不擅長」的牌列給玩家看
        Match match = new Match(rules, players, "Play");
        Game game = match.createGame();
        ReplayRecorder.searchFirst(game, search);
        ReplayRecorder.Recorder rec = new ReplayRecorder.Recorder(game, decks);
        game.getGameLog().addObserver(rec);

        // 接線順序照 forge.gamemodes.match.HostedMatch.startGame
        List<Player> seats = new ArrayList<>(game.getPlayers());
        Player me = seats.get(0);
        PlayerControllerHuman human = (PlayerControllerHuman) me.getController();
        WebGui gui = new WebGui(link, game, me, seats);
        human.setGui(gui);
        gui.setGameView(game.getView());
        gui.setOriginalGameController(me.getView(), human);
        game.subscribeToEvents(new FControlGameEventHandler(human));
        game.subscribeToEvents(human.getYieldController());
        for (Player p : seats) p.updateOpponentsForView();
        game.getGameLog().addObserver((o, a) -> gui.pushState());
        link.listen(gui::receive, () -> System.exit(3)); // 伺服器不見了就不用打了

        JsonObject hello = new JsonObject();
        hello.addProperty("type", "hello");
        hello.addProperty("you", decks.get(0).getName());
        hello.addProperty("opponent", decks.get(1).getName());
        JsonArray names = new JsonArray();
        for (Player p : seats) names.add(p.getName());
        hello.add("players", names);
        link.send(hello);

        String file = "game-000.json.gz";
        long t0 = System.currentTimeMillis();
        CountDownLatch done = new CountDownLatch(1);
        game.getAction().invoke(() -> {
            try {
                match.startGame(game);
            } catch (Throwable t) {
                rec.error = t.toString();
                t.printStackTrace();
            } finally {
                done.countDown();
            }
        });
        done.await();
        long ms = System.currentTimeMillis() - t0;
        gui.gameOver();
        gui.pushState();
        Path dir = Path.of(out);
        Files.createDirectories(dir);
        try (Writer w = new OutputStreamWriter(new GZIPOutputStream(Files.newOutputStream(dir.resolve(file))),
                StandardCharsets.UTF_8)) {
            rec.write(w, ms, 0, seed);
        }
        System.out.println(String.join("\t", "REPLAY", "0", file, rec.winnerSeat() == null ? "-" : rec.winnerSeat().toString(),
                String.valueOf(game.getPhaseHandler().getTurn()), String.valueOf(ms), String.valueOf(rec.steps.size())));
        JsonObject over = new JsonObject();
        over.addProperty("type", "game_over");
        over.addProperty("winner", rec.winnerSeat());
        over.addProperty("turns", game.getPhaseHandler().getTurn());
        over.addProperty("steps", rec.steps.size());
        over.addProperty("error", rec.error);
        link.send(over);
        System.exit(0);
    }
}
