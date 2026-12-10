package mtgsim.pilot;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import forge.GuiDesktop;
import forge.LobbyPlayer;
import forge.deck.Deck;
import forge.deck.io.DeckSerializer;
import forge.game.Game;
import forge.game.GameEndReason;
import forge.game.GameRules;
import forge.game.GameType;
import forge.game.Match;
import forge.game.player.Player;
import forge.game.player.RegisteredPlayer;
import forge.gui.GuiBase;
import forge.item.PaperCard;
import forge.model.FModel;
import forge.player.GamePlayerUtil;

import java.io.File;
import java.util.ArrayList;
import java.util.EnumSet;
import java.util.List;
import java.util.Map;

/**
 * 跑「LLM 駕駛 vs Forge AI」的對局。
 *
 * 用法（工作目錄必須是 Forge 安裝資料夾，才會讀到 forge.profile.properties）：
 *   java -cp forge-gui-desktop-...jar;tools/agent-pilot/build mtgsim.pilot.AgentPilotMain \
 *        --bridge 127.0.0.1:PORT [--games N] [--seed S] [--seat 0|1] [--timeout SEC] deckA.dck deckB.dck
 *
 * --seat 指定哪一副由 agent 駕駛（預設 0，也就是第一副）。決策透過 bridge 問 Python 端。
 */
public class AgentPilotMain {
    public static void main(String[] args) throws Exception {
        String bridgeAddr = null;
        int games = 1;
        Long seed = null;
        int seat = 0;
        int timeout = 7200;
        List<String> decks = new ArrayList<>();
        for (int i = 0; i < args.length; i++) {
            switch (args[i]) {
                case "--bridge" -> bridgeAddr = args[++i];
                case "--games" -> games = Integer.parseInt(args[++i]);
                case "--seed" -> seed = Long.parseLong(args[++i]);
                case "--seat" -> seat = Integer.parseInt(args[++i]);
                case "--timeout" -> timeout = Integer.parseInt(args[++i]);
                default -> decks.add(args[i]);
            }
        }
        if (decks.size() != 2 || bridgeAddr == null) {
            System.err.println("用法：--bridge host:port [--games N] [--seed S] [--seat 0|1] deckA.dck deckB.dck");
            System.exit(2);
        }
        int colon = bridgeAddr.lastIndexOf(':');
        Bridge bridge = new Bridge(bridgeAddr.substring(0, colon), Integer.parseInt(bridgeAddr.substring(colon + 1)));

        System.setProperty("java.awt.headless", "true");
        GuiBase.setInterface(new GuiDesktop());
        FModel.initialize(null, null);
        if (seed != null) {
            forge.util.MyRandom.setRandom(new java.util.Random(seed));
        }

        List<Deck> loaded = new ArrayList<>();
        for (String d : decks) {
            Deck deck = DeckSerializer.fromFile(new File(d));
            if (deck == null) {
                throw new IllegalArgumentException("讀不到牌組 " + d);
            }
            loaded.add(deck);
        }

        for (int g = 0; g < games; g++) {
            List<Player> seats = new ArrayList<>();
            List<RegisteredPlayer> players = new ArrayList<>();
            List<LobbyPlayer> lobby = new ArrayList<>();
            for (int i = 0; i < loaded.size(); i++) {
                RegisteredPlayer rp = new RegisteredPlayer(loaded.get(i));
                LobbyPlayer lp;
                if (i == seat) {
                    LobbyPlayerAgent a = new LobbyPlayerAgent("Pilot(" + (i + 1) + ")-" + loaded.get(i).getName(), bridge, seats);
                    a.setAiProfile("Default");
                    lp = a;
                } else {
                    lp = GamePlayerUtil.createAiPlayer("Ai(" + (i + 1) + ")-" + loaded.get(i).getName(), i);
                }
                rp.setPlayer(lp);
                players.add(rp);
                lobby.add(lp);
            }
            GameRules rules = new GameRules(GameType.Constructed);
            rules.setAppliedVariants(EnumSet.of(GameType.Constructed));
            rules.setGamesPerMatch(1);
            Match match = new Match(rules, players, "AgentPilot");
            Game game = match.createGame();
            seats.addAll(game.getRegisteredPlayers());
            game.setNoGUIUser();

            JsonObject hello = new JsonObject();
            hello.addProperty("type", "hello");
            hello.addProperty("game", g);
            hello.addProperty("seat", seat);
            hello.addProperty("seed", seed);
            JsonArray ps = new JsonArray();
            for (int i = 0; i < seats.size(); i++) {
                JsonObject pm = new JsonObject();
                pm.addProperty("ref", "p" + i);
                pm.addProperty("name", seats.get(i).getName());
                pm.addProperty("deck", loaded.get(i).getName());
                pm.addProperty("pilot", i == seat ? "agent" : "forge");
                ps.add(pm);
            }
            hello.add("players", ps);
            hello.add("deck", deckList(loaded.get(seat)));
            bridge.send(hello);

            final String[] error = {null};
            long t0 = System.currentTimeMillis();
            Thread th = new Thread(() -> {
                try {
                    match.startGame(game);
                } catch (Throwable t) {
                    error[0] = t.toString();
                    t.printStackTrace();
                }
            }, "agent-pilot-game");
            th.setDaemon(true);
            th.start();
            th.join(timeout * 1000L);
            boolean timedOut = false;
            if (th.isAlive()) {
                timedOut = true;
                try {
                    game.setGameOver(GameEndReason.Draw);
                } catch (Throwable ignored) {
                }
                th.join(5000);
            }
            long ms = System.currentTimeMillis() - t0;

            Integer winner = null;
            boolean draw = true;
            if (game.getOutcome() != null && !game.getOutcome().isDraw()) {
                LobbyPlayer w = game.getOutcome().getWinningLobbyPlayer();
                winner = lobby.indexOf(w);
                draw = false;
            }
            JsonObject over = new JsonObject();
            over.addProperty("type", "game_over");
            over.addProperty("game", g);
            if (winner != null) {
                over.addProperty("winner", winner);
            }
            over.addProperty("draw", draw);
            over.addProperty("turns", game.getPhaseHandler().getTurn());
            over.addProperty("ms", ms);
            over.addProperty("timed_out", timedOut);
            if (error[0] != null) {
                over.addProperty("error", error[0]);
            }
            JsonArray log = new JsonArray();
            List<forge.game.GameLogEntry> entries = new ArrayList<>(game.getGameLog().getLogEntries(null));
            java.util.Collections.reverse(entries);
            for (forge.game.GameLogEntry e : entries) {
                log.add(e.type().name() + ": " + e.message());
            }
            over.add("log", log);
            bridge.send(over);
        }
        JsonObject bye = new JsonObject();
        bye.addProperty("type", "bye");
        bridge.send(bye);
        bridge.close();
        System.exit(0);
    }

    private static JsonArray deckList(Deck deck) {
        JsonArray a = new JsonArray();
        for (Map.Entry<PaperCard, Integer> e : deck.getMain()) {
            PaperCard pc = e.getKey();
            JsonObject m = new JsonObject();
            m.addProperty("name", pc.getName());
            m.addProperty("count", e.getValue());
            try {
                m.addProperty("cost", pc.getRules().getManaCost().toString());
                m.addProperty("type", pc.getRules().getType().toString());
                m.addProperty("text", pc.getRules().getOracleText().replace("\\n", "\n"));
            } catch (RuntimeException ignored) {
            }
            a.add(m);
        }
        return a;
    }
}
