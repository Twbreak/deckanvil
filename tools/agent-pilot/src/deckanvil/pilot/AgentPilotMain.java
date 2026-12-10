package deckanvil.pilot;

import com.google.gson.JsonArray;
import forge.GuiDesktop;
import forge.deck.Deck;
import forge.deck.io.DeckSerializer;
import forge.game.Game;
import forge.game.GameEndReason;
import forge.game.GameRules;
import forge.game.GameType;
import forge.game.Match;
import forge.game.player.RegisteredPlayer;
import forge.gui.GuiBase;
import forge.model.FModel;

import java.io.File;
import java.util.ArrayList;
import java.util.EnumSet;
import java.util.List;

/**
 * 跑「LLM 駕駛 vs Forge AI」的對局。
 *
 * 用法（工作目錄必須是 Forge 安裝資料夾，才會讀到 forge.profile.properties）：
 *   java -cp forge-gui-desktop-...jar;tools/agent-pilot/build deckanvil.pilot.AgentPilotMain \
 *        --bridge 127.0.0.1:PORT [--games N] [--seed S] [--seat 0|1]... [--stops SEAT=SPEC]... [--timeout SEC] deckA.dck deckB.dck
 *
 * --seat 指定哪一副由 agent 駕駛（預設 0，也就是第一副；給兩次 --seat 0 --seat 1 就是雙方都由 agent 駕駛）。決策透過 bridge 問 Python 端。
 */
public class AgentPilotMain {
    public static void main(String[] args) throws Exception {
        String bridgeAddr = null;
        int games = 1;
        Long seed = null;
        java.util.Set<Integer> seats = new java.util.TreeSet<>();
        java.util.Map<Integer, StopPoints> stops = new java.util.HashMap<>();
        int timeout = 7200;
        List<String> decks = new ArrayList<>();
        for (int i = 0; i < args.length; i++) {
            switch (args[i]) {
                case "--bridge" -> bridgeAddr = args[++i];
                case "--games" -> games = Integer.parseInt(args[++i]);
                case "--seed" -> seed = Long.parseLong(args[++i]);
                case "--seat" -> seats.add(Integer.parseInt(args[++i]));
                case "--stops" -> AgentSeats.parseStopsArg(args[++i], stops);
                case "--timeout" -> timeout = Integer.parseInt(args[++i]);
                default -> decks.add(args[i]);
            }
        }
        if (decks.size() != 2 || bridgeAddr == null) {
            System.err.println("用法：--bridge host:port [--games N] [--seed S] [--seat 0|1] deckA.dck deckB.dck");
            System.exit(2);
        }
        if (seats.isEmpty()) {
            seats.add(0);
        }
        AgentSeats agents = new AgentSeats(bridgeAddr, seats, stops);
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
            if (!agents.readyForGame(g, games)) {
                agents.close();
                System.exit(AgentSeats.EXIT_DISCONNECTED);
            }
            agents.newGame();
            List<RegisteredPlayer> players = new ArrayList<>();
            for (int i = 0; i < loaded.size(); i++) {
                RegisteredPlayer rp = new RegisteredPlayer(loaded.get(i));
                rp.setPlayer(agents.lobbyPlayer(i, loaded.get(i).getName()));
                players.add(rp);
            }
            GameRules rules = new GameRules(GameType.Constructed);
            rules.setAppliedVariants(EnumSet.of(GameType.Constructed));
            rules.setGamesPerMatch(1);
            Match match = new Match(rules, players, "AgentPilot");
            Game game = match.createGame();
            game.setNoGUIUser();
            agents.startGame(game, g, seed, loaded);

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

            JsonArray log = new JsonArray();
            List<forge.game.GameLogEntry> entries = new ArrayList<>(game.getGameLog().getLogEntries(null));
            java.util.Collections.reverse(entries);
            for (forge.game.GameLogEntry e : entries) {
                log.add(e.type().name() + ": " + e.message());
            }
            agents.gameOver(game, g, ms, timedOut, error[0], log);
        }
        agents.close();
        System.exit(0);
    }
}
