import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import deckanvil.pilot.Bridge;
import deckanvil.pilot.PlayerControllerAgent;
import deckanvil.pilot.StopPoints;
import deckanvil.play.Link;
import deckanvil.play.WebGui;
import forge.GuiDesktop;
import forge.LobbyPlayer;
import forge.StaticData;
import forge.ai.LobbyPlayerAi;
import forge.deck.Deck;
import forge.game.Game;
import forge.game.GameEntity;
import forge.game.GameRules;
import forge.game.GameState;
import forge.game.GameType;
import forge.game.Match;
import forge.game.card.Card;
import forge.game.card.CounterType;
import forge.game.player.Player;
import forge.game.player.PlayerController;
import forge.game.player.RegisteredPlayer;
import forge.game.spellability.SpellAbility;
import forge.game.spellability.SpellAbilityStackInstance;
import forge.game.zone.ZoneType;
import forge.gui.FThreads;
import forge.gui.GuiBase;
import forge.gui.control.FControlGameEventHandler;
import forge.item.PaperCard;
import forge.localinstance.properties.ForgePreferences.FPref;
import forge.model.FModel;
import forge.player.PlayerControllerHuman;

import javax.tools.ToolProvider;
import java.lang.reflect.Constructor;
import java.lang.reflect.Method;
import java.lang.reflect.Modifier;
import java.net.URL;
import java.net.URLClassLoader;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeSet;
import java.util.concurrent.SynchronousQueue;
import java.util.function.Supplier;

/**
 * 照指定的盤面開一局，把我們的控制器問的每一題原樣轉給 Python，答案也只從 Python 來。這裡不做任何遊戲選擇，
 * 也不判斷對錯。兩個地方用：規則情境測試（tests/rules，說明在 docs/rules-scenarios.md）和組合技試打
 * （deckanvil combo-check，src/deckanvil/combo.py，說明在 docs/combo-check.md）。
 * 用法：ScenarioRunner --link host:port。一個行程依序跑很多個情境。
 *
 * 收到：start{human,state[],stops?,deck?}、answer{…}（回答駕駛座位的問題）、settle{n}、stop；其他的照
 * {@link WebGui#receive}。stops 是駕駛座位的停點（預設 all，寫法見 StopPoints）；有 deck（[{name,count}]）時開局先送
 * hello{players,deck,missing}，格式跟正式對局的一樣，deck 是 0 號座位的牌表。
 * 送出：ready、駕駛座位的 decide／outcome（格式同 docs/agent-pilot.md）、played{problem}（駕駛選的動作執行完）、
 * forge_chose{seat,method,result}（Forge AI 替座位做了選擇）、WebGui 的訊息、settled{n,waiting,error,board}。
 */
public class ScenarioRunner {
    /** 單純查資料、通知的方法，不是選擇。 */
    private static final Set<String> NOT_A_CHOICE = Set.of("isAI", "getGame", "getMatch", "getPlayer", "getLobbyPlayer",
            "tempShowCards", "endTempShowCards", "getFullControl", "isFullControl", "isGuiPlayer", "canPlayUnlimitedLands",
            "getAnteResult", "isOrderedZone", "reveal", "notifyOfValue", "revealAnte", "revealAISkipCards", "revealUnsupported",
            "cheatShuffle", "complainCardsCantPlayWell", "resetAtEndOfTurn", "autoPassCancel", "awaitNextInput",
            "cancelAwaitNextInput", "sideboardsByItself", "getSideboardingReport", "playSpellAbilityNoStack");
    /** PlayerControllerAgent 會問駕駛的。沒有東西可以選時它才不問。 */
    private static final Set<String> ASKED = Set.of("chooseSpellAbilityToPlay", "playChosenSpellAbility",
            "mulliganKeepHand", "tuckCardsViaMulligan", "declareAttackers", "declareBlockers");
    /** getCostDecisionMaker 只是建立付費用的物件，不是選擇。怎麼付法術力（payManaCost、召集……）由駕駛的 pay 決定，照樣把關。 */
    private static final Set<String> PAYMENT = Set.of("getCostDecisionMaker");

    private static Link link;
    private static Constructor<?> strictAgent;
    private static Table table;

    public static void main(String[] args) throws Exception {
        System.setProperty("java.awt.headless", "true");
        GuiBase.setInterface(new GuiDesktop());
        FModel.initialize(null, prefs -> { // 跟 PlayGame 一樣
            prefs.setPref(FPref.UI_SELECT_FROM_CARD_DISPLAYS, false);
            prefs.setPref(FPref.UI_ENABLE_SOUNDS, false);
            prefs.setPref(FPref.UI_VOL_SOUNDS, "0");
            prefs.setPref(FPref.UI_ENABLE_MUSIC, false);
            prefs.setPref(FPref.UI_VOL_MUSIC, "0");
            prefs.setPref(FPref.UI_SEPARATE_UNDO_BUTTON, true);
            prefs.setPref(FPref.UI_SHOW_ACTIONABLE_HIGHLIGHTS, true);
            return null;
        });
        strictAgent = compileStrictAgent();
        link = new Link(args[1]);
        link.listen(ScenarioRunner::receive, () -> System.exit(0));
        link.send(msg("ready"));
        Thread.currentThread().join();
    }

    private static void receive(JsonObject m) {
        switch (m.get("type").getAsString()) {
            case "start" -> {
                table = new Table();
                table.start(m);
            }
            case "pilot" -> table.bridge.answer(m);
            case "settle" -> link.send(table.settle(m.get("n").getAsInt()));
            case "stop" -> table.stop();
            default -> table.gui.receive(m);
        }
    }

    private static JsonObject msg(String type) {
        JsonObject m = new JsonObject();
        m.addProperty("type", type);
        return m;
    }

    // ------------------------------------------------------------------ 嚴格模式：Forge AI 代選的都要回報

    /**
     * 產生並編譯 StrictAgent：PlayerControllerAgent 加上「選擇方法結束時駕駛沒有選（settled 沒變多）就回報」。從 PlayerController 的方法清單產生，
     * 不用手寫，Forge 升級多了新的選擇也不會漏掉。
     */
    private static Constructor<?> compileStrictAgent() throws Exception {
        Set<String> choices = new TreeSet<>();
        for (Method m : PlayerController.class.getDeclaredMethods()) {
            if (!NOT_A_CHOICE.contains(m.getName()) && !ASKED.contains(m.getName()) && !PAYMENT.contains(m.getName())) {
                choices.add(m.getName());
            }
        }
        StringBuilder src = new StringBuilder("""
                @SuppressWarnings({"unchecked", "rawtypes"})
                public class StrictAgent extends deckanvil.pilot.PlayerControllerAgent {
                    public StrictAgent(forge.game.Game g, forge.game.player.Player p, forge.LobbyPlayer lp,
                                       deckanvil.pilot.Bridge b, java.util.List seats, deckanvil.pilot.StopPoints s) {
                        super(g, p, lp, b, seats, s);
                    }
                    @Override public java.util.List chooseSpellAbilityToPlay() {
                        return ScenarioRunner.priority(this, () -> super.chooseSpellAbilityToPlay());
                    }
                """);
        for (Method m : PlayerControllerAgent.class.getMethods()) {
            int mod = m.getModifiers();
            if (!choices.contains(m.getName()) || m.isBridge() || Modifier.isFinal(mod) || Modifier.isStatic(mod)) {
                continue;
            }
            List<String> params = new ArrayList<>();
            List<String> names = new ArrayList<>();
            for (Class<?> p : m.getParameterTypes()) {
                names.add("a" + names.size());
                params.add(p.getCanonicalName() + " a" + params.size());
            }
            boolean nothing = m.getReturnType() == void.class;
            String call = "super." + m.getName() + "(" + String.join(", ", names) + ");";
            src.append("    @Override public ").append(m.getReturnType().getCanonicalName()).append(' ').append(m.getName())
                    .append('(').append(String.join(", ", params)).append(")")
                    .append(m.getExceptionTypes().length == 0 ? "" : " throws Exception").append(" {\n        int before = settled();\n        ")
                    .append(nothing ? call + " Object r = null;" : "var r = " + call)
                    .append("\n        if (settled() == before) ScenarioRunner.forgeChose(this, \"").append(m.getName()).append("\", r")
                    .append(names.isEmpty() ? "" : ", new Object[] {" + String.join(", ", names) + "}").append(");\n")
                    .append(nothing ? "" : "        return r;\n").append("    }\n");
        }
        src.append("}\n");
        Path dir = Files.createTempDirectory("deckanvil-strict");
        Path file = Files.writeString(dir.resolve("StrictAgent.java"), src);
        int code = ToolProvider.getSystemJavaCompiler().run(null, null, null, "-nowarn", "-encoding", "UTF-8",
                "-cp", System.getProperty("java.class.path"), "-d", dir.toString(), file.toString());
        if (code != 0) {
            throw new IllegalStateException("編譯不出 StrictAgent（Forge 的 PlayerController 改了？）：" + file);
        }
        ClassLoader loader = new URLClassLoader(new URL[] {dir.toUri().toURL()}, ScenarioRunner.class.getClassLoader());
        return loader.loadClass("StrictAgent").getConstructors()[0];
    }

    /** StrictAgent 呼叫的：沒有動作可以做時控制器不會問、直接讓過；這裡補問一題只有「讓過」的，情境才看得到每個時點。 */
    public static List<?> priority(PlayerController who, Supplier<List<?>> choose) {
        int before = table.bridge.asked;
        List<?> chosen = choose.get();
        if (who.getGame() == table.game && table.bridge.asked == before) {
            table.bridge.onlyPass(table.seats.indexOf(who.getPlayer()));
        }
        return chosen;
    }

    /** StrictAgent 呼叫的：Forge AI 的程式替這個座位決定了 method。 */
    public static void forgeChose(PlayerController who, String method, Object result, Object... args) {
        if (who.getGame() != table.game) {
            return; // 上一個情境，或 Forge AI 試算用的複本
        }
        boolean onlyOneWay = switch (method) {
            case "orderMoveToZoneList" -> count(args[0]) <= 1 || args[1] == ZoneType.Graveyard; // 墳墓場裡的順序
            case "orderSimultaneousSa", "orderAndPlaySimultaneousSa", "chooseCounterType",
                    "chooseSingleReplacementEffect", "chooseSingleStaticAbility" -> count(args[0]) <= 1;
            case "assignCombatDamage" -> count(args[1]) == 1 && args[4] == null; // 一個對象，又不能分給玩家
            default -> false;
        };
        if (onlyOneWay) {
            return;
        }
        JsonObject m = msg("forge_chose");
        m.addProperty("seat", table.seats.indexOf(who.getPlayer()));
        m.addProperty("method", method);
        m.addProperty("result", String.valueOf(result));
        if (method.equals("chooseModeForAbility") && result instanceof List<?> modes) {
            JsonArray a = new JsonArray(); // 牌上的第幾個模式，用來核對是不是駕駛選的
            List<Map<String, String>> all = ((SpellAbility) args[0]).getAdditionalAbilityList("Choices").stream()
                    .map(SpellAbility::getMapParams).toList();
            modes.forEach(x -> a.add(all.indexOf(((SpellAbility) x).getMapParams())));
            m.add("modes", a);
        }
        link.send(m);
    }

    private static int count(Object items) {
        int n = 0;
        for (Object ignored : (Iterable<?>) items) n++;
        return n;
    }

    /** 情境結束，中止還在等答案的對局。 */
    private static final class Stopped extends Error {
    }

    /** 駕駛座位的問題走同一條連線；等答案時停在 request 裡。 */
    private static final class ScenarioBridge extends Bridge {
        private final SynchronousQueue<JsonObject> answers = new SynchronousQueue<>();
        private volatile boolean waiting = false;
        private volatile boolean arranging = false; // 正在把指定的盤面擺上去
        private int asked = 0;

        void answer(JsonObject m) {
            waiting = false;
            try {
                answers.put(m);
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
            }
        }

        @Override
        public void send(JsonObject m) {
            link.send(m);
        }

        @Override
        public JsonObject request(JsonObject req) {
            if (arranging) return whileArranging(req);
            asked++;
            link.send(req);
            waiting = true;
            try {
                JsonObject ans = answers.take();
                if (ans.has("stop")) {
                    throw new Stopped();
                }
                return ans;
            } catch (InterruptedException e) {
                throw new Stopped();
            }
        }

        /** 擺盤面時牌進場問的（例如 Blood Crypt 要不要付 2 點生命）：不是這一局的決定，不問駕駛，不然盤面只擺到一半。
         *  可以不要的一律不要（橫置與否、生命照盤面寫的），一定要選的（例如選顏色）交給 Forge AI。 */
        private static JsonObject whileArranging(JsonObject req) {
            JsonObject ans = new JsonObject();
            if (req.has("modes") && req.get("modes").isJsonObject()) {
                for (var e : req.getAsJsonObject("modes").getAsJsonArray("options")) {
                    JsonObject option = e.getAsJsonObject();
                    if (!Set.of("不支付", "否").contains(option.get("text").getAsString())) continue;
                    JsonArray no = new JsonArray();
                    no.add(option.get("mode").getAsInt());
                    ans.add("modes", no);
                    ans.add("pay", new JsonArray());
                    return ans;
                }
            }
            ans.addProperty("delegate", true);
            ans.addProperty("reason", "擺盤面");
            return ans;
        }

        void onlyPass(int seat) {
            JsonObject pass = new JsonObject();
            pass.addProperty("id", "pass");
            pass.addProperty("text", "讓過（沒有別的動作）");
            JsonArray actions = new JsonArray();
            actions.add(pass);
            JsonObject q = msg("decide");
            q.addProperty("id", nextId());
            q.addProperty("kind", "priority");
            q.addProperty("seat", seat);
            q.add("actions", actions);
            String id = request(q).get("action").getAsString();
            JsonObject m = msg("outcome");
            m.addProperty("status", id.equals("pass") ? "ok" : "fallback");
            m.addProperty("error", "只能讓過");
            send(m);
        }

        @Override
        public void played(String problem) {
            JsonObject m = msg("played");
            m.addProperty("problem", problem);
            link.send(m);
        }
    }

    // ------------------------------------------------------------------ 一個情境

    private static final class Table {
        final ScenarioBridge bridge = new ScenarioBridge();
        final List<Player> seats = new ArrayList<>();
        Game game;
        WebGui gui;
        String stops = "all";
        private Thread thread;
        private volatile Throwable error;

        void start(JsonObject job) {
            List<String> state = new ArrayList<>();
            job.getAsJsonArray("state").forEach(e -> state.add(e.getAsString()));
            boolean human = job.get("human").getAsBoolean();
            if (job.has("stops") && !job.get("stops").isJsonNull()) {
                stops = job.get("stops").getAsString();
            }
            JsonArray deck = job.has("deck") && job.get("deck").isJsonArray() ? job.getAsJsonArray("deck") : null;
            forge.util.MyRandom.setRandom(new ReplayRecorder.GameRandom(1));
            // 執行緒名稱要用 Game 開頭，Forge 靠它認對局執行緒
            thread = new Thread(() -> {
                try {
                    play(state, human, deck);
                } catch (Stopped e) {
                    // 正常結束
                } catch (Throwable t) {
                    error = t;
                    t.printStackTrace();
                }
            }, "Game-scenario");
            thread.setDaemon(true);
            thread.start();
        }

        /** 跟正式對局開局時送的一樣（AgentSeats.startGame），組 prompt 的後端靠它知道自己的牌表。 */
        private JsonObject hello(JsonArray deck) {
            JsonObject hello = msg("hello");
            hello.addProperty("game", 0);
            hello.addProperty("seat", 0);
            JsonArray ps = new JsonArray();
            for (int i = 0; i < seats.size(); i++) {
                JsonObject pm = new JsonObject();
                pm.addProperty("ref", "p" + i);
                pm.addProperty("name", seats.get(i).getName());
                pm.addProperty("deck", i == 0 ? "試打" : "空場");
                pm.addProperty("pilot", i == 0 ? "agent" : "forge");
                ps.add(pm);
            }
            hello.add("players", ps);
            JsonArray cards = new JsonArray();
            JsonArray missing = new JsonArray();
            for (var e : deck) {
                JsonObject want = e.getAsJsonObject();
                String name = want.get("name").getAsString();
                PaperCard pc = StaticData.instance().getCommonCards().getCard(name);
                if (pc == null) {
                    missing.add(name);
                    continue;
                }
                JsonObject m = new JsonObject();
                m.addProperty("name", pc.getName());
                m.addProperty("count", want.get("count").getAsInt());
                try {
                    m.addProperty("cost", pc.getRules().getManaCost().toString());
                    m.addProperty("type", pc.getRules().getType().toString());
                    m.addProperty("text", pc.getRules().getOracleText().replace("\\n", "\n"));
                } catch (RuntimeException ignored) {
                }
                cards.add(m);
            }
            hello.add("deck", cards);
            hello.add("missing", missing);
            return hello;
        }

        private void play(List<String> state, boolean human, JsonArray cards) {
            List<RegisteredPlayer> players = new ArrayList<>();
            for (int i = 0; i < 2; i++) {
                Deck deck = new Deck("scenario"); // 開局抽起手用，擺盤面時全部換掉
                deck.getMain().add(StaticData.instance().getCommonCards().getCard("Plains"), 20);
                RegisteredPlayer rp = new RegisteredPlayer(deck);
                rp.setPlayer(human && i == 0 ? new PlayGame.Human("me") : new StrictSeat(i == 0 ? "me" : "opp", this));
                players.add(rp);
            }
            GameRules rules = new GameRules(GameType.Puzzle); // 不調度，其他規則跟一般對局一樣
            rules.setGamesPerMatch(1);
            rules.setWarnAboutAICards(false);
            Match match = new Match(rules, players, "Scenario");
            game = match.createGame();
            seats.addAll(game.getRegisteredPlayers());
            if (cards != null) {
                link.send(hello(cards));
            }
            if (human) { // 接線照 PlayGame
                Player me = seats.get(0);
                PlayerControllerHuman c = (PlayerControllerHuman) me.getController();
                gui = new WebGui(link, game, me, seats);
                c.setGui(gui);
                gui.setGameView(game.getView());
                gui.setOriginalGameController(me.getView(), c);
                game.subscribeToEvents(new FControlGameEventHandler(c));
                game.subscribeToEvents(c.getYieldController());
                for (Player p : seats) p.updateOpponentsForView();
            } else {
                game.setNoGUIUser();
            }
            match.startGame(game, () -> {
                GameState s = new GameState();
                s.parse(state);
                bridge.arranging = true;
                try {
                    s.applyToGame(game);
                    for (int i = 0; i < seats.size(); i++) { // 速度（Start your engines!）Forge 的盤面檔寫不了
                        for (String line : state) {
                            if (line.startsWith("p" + i + "speed=")) seats.get(i).setSpeed(Integer.parseInt(line.substring(line.indexOf('=') + 1)));
                        }
                    }
                } finally {
                    bridge.arranging = false;
                }
                if (gui != null) gui.pushState();
            });
        }

        /** 等到對局停下來等人（或結束），再連同盤面回報。盤面直接從 Forge 讀，不經過 StateBuilder（它也是被測的）。 */
        JsonObject settle(int n) {
            String on = "busy";
            long limit = System.currentTimeMillis() + 60_000;
            int still = 0;
            String last = null;
            while (still < 3 && System.currentTimeMillis() < limit) {
                on = waiting();
                still = on.equals("busy") || !on.equals(last) ? 0 : still + 1;
                last = on;
                try {
                    FThreads.invokeInEdtAndWait(() -> { }); // 排在前面的畫面更新、點擊都先做完
                    Thread.sleep(bridge.waiting ? 1 : 10);
                } catch (InterruptedException e) {
                    break;
                }
            }
            JsonObject m = msg("settled");
            m.addProperty("n", n);
            m.addProperty("waiting", on);
            m.addProperty("error", error == null ? null : error.toString());
            m.add("board", on.equals("busy") || game == null ? null : board());
            return m;
        }

        private String waiting() {
            if (!thread.isAlive()) {
                return "over";
            }
            if (bridge.waiting) {
                return "pilot";
            }
            if (gui != null && thread.getState() == Thread.State.WAITING) {
                for (StackTraceElement e : thread.getStackTrace()) {
                    if (e.getMethodName().equals("awaitLatchRelease")) return "input";
                    if (e.getClassName().equals("deckanvil.play.WebGui") && e.getMethodName().equals("ask")) return "ask";
                }
            }
            return "busy";
        }

        /** 網頁座位停在等輸入的執行緒叫不醒，就留著（daemon，不再有人點它）。 */
        void stop() {
            if (gui != null) { // Forge 的「等對手」計時器還會再送提示，混進下一個情境
                gui.cancelAwaitNextInput();
                FThreads.invokeInEdtAndWait(() -> { });
            }
            if (bridge.waiting) {
                JsonObject m = new JsonObject();
                m.addProperty("stop", true);
                bridge.answer(m);
            }
        }

        JsonObject board() {
            JsonObject b = new JsonObject();
            b.addProperty("turn", game.getPhaseHandler().getTurn());
            b.addProperty("phase", String.valueOf(game.getPhaseHandler().getPhase() == null ? null
                    : game.getPhaseHandler().getPhase().name()));
            b.addProperty("active", seats.indexOf(game.getPhaseHandler().getPlayerTurn()));
            b.addProperty("over", game.isGameOver());
            Integer winner = null; // 贏的座位；還沒結束或平手是 null
            if (game.isGameOver() && game.getOutcome() != null && !game.getOutcome().isDraw()) {
                for (int i = 0; i < seats.size(); i++) {
                    if (seats.get(i).getLobbyPlayer() == game.getOutcome().getWinningLobbyPlayer()) winner = i;
                }
            }
            b.addProperty("winner", winner);
            JsonArray ps = new JsonArray();
            for (Player p : seats) {
                JsonObject o = new JsonObject();
                o.addProperty("life", p.getLife());
                for (ZoneType z : List.of(ZoneType.Battlefield, ZoneType.Hand, ZoneType.Graveyard, ZoneType.Exile, ZoneType.Library)) {
                    JsonArray a = new JsonArray();
                    for (Card c : p.getCardsIn(z)) a.add(card(c));
                    o.add(z.name().toLowerCase(), a);
                }
                ps.add(o);
            }
            b.add("players", ps);
            JsonArray stack = new JsonArray();
            for (SpellAbilityStackInstance si : game.getStack()) {
                JsonObject o = new JsonObject();
                o.addProperty("name", si.getSourceCard().getName());
                o.addProperty("seat", seats.indexOf(si.getActivatingPlayer()));
                o.addProperty("text", si.getStackDescription());
                // 觸發式異能的目標不經過控制器的選擇方法（Forge AI 在 orderAndPlaySimultaneousSa 裡面直接選），
                // 攔不到，所以寫在盤面上：是不是觸發、選了幾個目標、有幾個可以選
                SpellAbility sa = si.getSpellAbility();
                o.addProperty("trigger", si.isTrigger());
                o.addProperty("targets", si.getTargetChoices() == null ? 0 : si.getTargetChoices().size());
                int candidates = 0;
                try {
                    candidates = sa.usesTargeting() ? sa.getTargetRestrictions().getNumCandidates(sa) : 0;
                } catch (RuntimeException ignored) {
                }
                o.addProperty("candidates", candidates);
                stack.add(o);
            }
            b.add("stack", stack);
            return b;
        }

        private static JsonObject card(Card c) {
            JsonObject m = new JsonObject();
            m.addProperty("id", c.getId());
            m.addProperty("name", c.getName());
            m.addProperty("token", c.isToken());
            m.addProperty("tapped", c.isTapped());
            m.addProperty("damage", c.getDamage());
            if (c.isCreature()) {
                m.addProperty("power", c.getNetPower());
                m.addProperty("toughness", c.getNetToughness());
            }
            GameEntity on = c.getEntityAttachedTo();
            m.addProperty("attached_to", on instanceof Card a ? a.getId() : null);
            JsonObject counters = new JsonObject();
            for (CounterType t : c.getCounters().elementSet()) counters.addProperty(t.getName(), c.getCounters(t));
            m.add("counters", counters);
            return m;
        }
    }

    /** 駕駛座位：每次拿到優先權都問，用 StrictAgent。 */
    private static final class StrictSeat extends LobbyPlayerAi {
        private final Table table;

        StrictSeat(String name, Table table) {
            super(name, null);
            this.table = table;
            setAiProfile("Default");
        }

        @Override
        public Player createIngamePlayer(Game game, int id) {
            Player p = new Player(getName(), game, id);
            try {
                p.setFirstController((PlayerController) strictAgent.newInstance(game, p, (LobbyPlayer) this, table.bridge,
                        table.seats, StopPoints.parse(table.stops)));
            } catch (ReflectiveOperationException e) {
                throw new IllegalStateException(e);
            }
            return p;
        }
    }
}
