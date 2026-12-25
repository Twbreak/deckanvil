package deckanvil.play;

import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonNull;
import com.google.gson.JsonObject;
import com.google.gson.JsonPrimitive;
import deckanvil.pilot.StateBuilder;
import forge.LobbyPlayer;
import forge.deck.CardPool;
import forge.game.Game;
import forge.game.GameEntityView;
import forge.game.GameLogEntry;
import forge.game.GameLogEntryType;
import forge.game.card.Card;
import forge.game.card.CardView;
import forge.game.combat.Combat;
import forge.game.combat.CombatUtil;
import forge.game.phase.PhaseType;
import forge.game.player.DelayedReveal;
import forge.game.player.IHasIcon;
import forge.game.player.Player;
import forge.game.player.PlayerView;
import forge.game.spellability.SpellAbility;
import forge.game.spellability.SpellAbilityStackInstance;
import forge.game.spellability.SpellAbilityView;
import forge.game.spellability.StackItemView;
import forge.game.spellability.TargetChoices;
import forge.gamemodes.match.AbstractGuiGame;
import forge.gamemodes.match.Selection;
import forge.gamemodes.match.input.InputBlock;
import forge.gamemodes.match.input.InputPassPriority;
import forge.gamemodes.match.input.InputSelectTargets;
import forge.gui.FThreads;
import forge.item.PaperCard;
import forge.localinstance.skin.FSkinProp;
import forge.player.PlayerControllerHuman;
import forge.trackable.TrackableCollection;
import forge.trackable.TrackableObject;
import forge.util.FSerializableFunction;
import forge.util.ITriggerEvent;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collection;
import java.util.EnumSet;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.ConcurrentHashMap;
import java.util.function.Function;
import java.util.stream.Collectors;

/**
 * Forge 真人控制器（PlayerControllerHuman）的「畫面」，把它接到網頁。
 *
 * Forge 用兩種方式問玩家：
 * - 輸入（input）：一句提示、兩個按鈕，玩家點牌、點玩家或按按鈕。出牌、付費、指定目標、攻擊、阻擋都是這種。
 * - 問題（ask）：跳出選單等答案。模式、X、排序、占卜、可選觸發、找牌都是這種。
 *
 * 送出去的盤面都經過 StateBuilder，只有這個玩家看得到的資訊。
 *
 * 送出：hello（PlayGame 送）、state{state,log,card_texts}（state 是 null 時盤面沿用上一份；
 * 堆疊補上 id、kind、targets，攻擊者補上 blocked）、input{prompt,ok,cancel,ok_on,cancel_on,undo,cards,targets,
 * chosen,actionable,why}、ask{id,kind,title,…}（kind：choose／amounts／text）、ask_done{id}、note{kind,title,text}、
 * game_over（PlayGame 送）。why 是手牌不能用的原因（{牌的 id: [{code,…}]}，沒列到的就是不知道），note 的 kind 是 bad 時
 * 可能有 why（選目標時點的牌為什麼不能選），格式見 WhyNot。
 * 收到：answer{id,picks|amounts|text}、ok、cancel、undo、concede、card{id}、player{ref}、stack{id}、
 * block{id,attacker}、unblock{id}（沒有 id 就全部收回）。
 */
public final class WebGui extends AbstractGuiGame {
    private static final EnumSet<PhaseType> OWN_STOPS = EnumSet.of(PhaseType.MAIN1, PhaseType.MAIN2,
            PhaseType.COMBAT_DECLARE_BLOCKERS);
    private static final EnumSet<PhaseType> OPP_STOPS = EnumSet.of(PhaseType.COMBAT_DECLARE_ATTACKERS,
            PhaseType.COMBAT_DECLARE_BLOCKERS, PhaseType.END_OF_TURN);

    /** 可以給玩家看的 log。ZONE_CHANGE 可能洩漏牌庫搜尋的結果，不給（跟 StateBuilder.PUBLIC_LOG 一樣）。 */
    private static final EnumSet<GameLogEntryType> PUBLIC_LOG = EnumSet.of(
            GameLogEntryType.TURN, GameLogEntryType.MULLIGAN, GameLogEntryType.LAND, GameLogEntryType.STACK_ADD,
            GameLogEntryType.STACK_RESOLVE, GameLogEntryType.COMBAT, GameLogEntryType.DAMAGE, GameLogEntryType.LIFE,
            GameLogEntryType.DISCARD, GameLogEntryType.EFFECT_REPLACED, GameLogEntryType.PLAYER_CONTROL,
            GameLogEntryType.GAME_OUTCOME);

    private final Link link;
    private final Game game;
    private final Player me;
    private final List<Player> seats;
    private final PlayerControllerHuman controller;
    private final StateBuilder sb;
    private final WhyNot whyNot;
    private final Map<Integer, CompletableFuture<JsonObject>> asks = new ConcurrentHashMap<>();
    private int nextAsk = 1;
    private int seenLog = 0;
    private volatile boolean over = false;

    private String prompt = "";
    private CardView promptCard = null;
    private String ok = "";
    private String cancel = "";
    private boolean okOn = false;
    private boolean cancelOn = false;
    private JsonObject why = new JsonObject(); // 手牌不能用的原因，跟著提示一起算

    /** seats：自己排第一個。兩位真人對打時兩邊的順序相反，所以網頁上自己永遠是 p0，不用分房主和客人。 */
    public WebGui(Link link, Game game, Player me, List<Player> seats) {
        this.link = link;
        this.game = game;
        this.me = me;
        this.seats = seats;
        this.controller = (PlayerControllerHuman) me.getController();
        this.sb = new StateBuilder(game, me, seats);
        this.whyNot = new WhyNot(game, me, sb::visible);
    }

    // ------------------------------------------------------------------ 玩家 → Forge

    public void receive(JsonObject m) {
        String type = m.get("type").getAsString();
        switch (type) {
            case "answer" -> {
                CompletableFuture<JsonObject> f = asks.get(m.get("id").getAsInt());
                if (f != null) f.complete(m);
            }
            case "concede" -> {
                releaseAsks();
                FThreads.invokeInEdtLater(controller::concede);
            }
            case "ok" -> FThreads.invokeInEdtLater(controller::selectButtonOk);
            case "cancel" -> FThreads.invokeInEdtLater(controller::selectButtonCancel);
            case "undo" -> FThreads.invokeInEdtLater(controller::undoLastAction);
            case "card" -> {
                int id = m.get("id").getAsInt();
                FThreads.invokeInEdtLater(() -> selectCard(game.findById(id)));
            }
            case "block" -> {
                int id = m.get("id").getAsInt(), attacker = m.get("attacker").getAsInt();
                FThreads.invokeInEdtLater(() -> {
                    if (!block(game.findById(id), game.findById(attacker))) flashIncorrectAction();
                });
            }
            case "unblock" -> {
                Integer id = m.has("id") && !m.get("id").isJsonNull() ? m.get("id").getAsInt() : null;
                FThreads.invokeInEdtLater(() -> unblock(id));
            }
            case "player" -> {
                Player p = sb.playerByRef(m.get("ref").getAsString());
                if (p != null) FThreads.invokeInEdtLater(() -> controller.selectPlayer(p.getView(), null));
            }
            case "stack" -> {
                int id = m.get("id").getAsInt();
                FThreads.invokeInEdtLater(() -> {
                    for (StackItemView v : getGameView().getStack()) {
                        if (v.getId() == id) {
                            controller.selectStackItem(v);
                            return;
                        }
                    }
                });
            }
            default -> System.err.println("[play] 不認得的動作：" + type);
        }
    }

    private void selectCard(Card c) {
        Selection before = getSelection();
        boolean chosen = c != null && before.chosen().contains(c.getView());
        boolean valid = c != null && before.cards().contains(c.getView());
        if (c != null && controller.selectCard(c.getView(), null, null)) return;
        if (!(controller.getInputProxy().getInput() instanceof InputSelectTargets input)) {
            flashIncorrectAction();
            return;
        }
        if (chosen) return; // 再點一次已經選的目標：收回，不是不能選
        note("bad", "", "", whyNot.target(input, c, valid));
        input.showMessage(); // Forge 把提示換成了英文的原因，換回來
    }

    // 宣告阻擋。Forge 原本要先選攻擊者，再點阻擋者，而且只有還選著同一個攻擊者時再點一次才會收回；
    // 網頁直接說「誰擋誰」，按確定之前都能改。
    private boolean blocking() {
        return controller.getInputProxy().getInput() instanceof InputBlock && game.getCombat() != null;
    }

    private boolean block(Card c, Card attacker) {
        if (c == null || attacker == null || !blocking() || !game.getCombat().isAttacking(attacker)) return false;
        Combat combat = game.getCombat();
        if (combat.isBlocking(c, attacker)) return true;
        controller.selectCard(attacker.getView(), null, null);
        controller.selectCard(c.getView(), null, null); // 能擋好幾隻的生物：加上去，原本擋的留著
        if (combat.isBlocking(c, attacker)) return true;
        if (!combat.isBlocking(c) || !CombatUtil.canBlock(attacker, c)) return false; // 擋不了新的：原本的不動
        List<Card> before = new ArrayList<>(combat.getAttackersBlockedBy(c));
        controller.selectCard(c.getView(), null, TAKE_BACK);
        controller.selectCard(c.getView(), null, null);
        if (combat.isBlocking(c, attacker)) return true;
        for (Card a : before) { // 還是擋不了：放回原本的
            controller.selectCard(a.getView(), null, null);
            controller.selectCard(c.getView(), null, null);
        }
        return false;
    }

    private void unblock(Integer id) {
        if (!blocking()) return;
        for (Card c : new ArrayList<>(game.getCombat().getAllBlockers())) {
            if (c.getController() == me && (id == null || c.getId() == id)) controller.selectCard(c.getView(), null, TAKE_BACK);
        }
    }

    /** Forge 桌面版的右鍵：把這隻阻擋者收回來，不管它擋的是誰。 */
    private static final ITriggerEvent TAKE_BACK = new ITriggerEvent() {
        @Override public int getButton() { return 3; }
        @Override public int getX() { return 0; }
        @Override public int getY() { return 0; }
    };

    /** 對局結束或斷線：等答案的地方都放行，不要讓對局執行緒卡住。 */
    public void releaseAsks() {
        for (CompletableFuture<JsonObject> f : asks.values()) f.complete(new JsonObject());
    }

    public void gameOver() {
        over = true;
        releaseAsks();
    }

    // ------------------------------------------------------------------ Forge → 玩家

    /** 盤面。game 執行緒（每一筆 log）或它停下來等玩家時呼叫；萬一正在變動就略過，下一次會補上。 */
    public synchronized void pushState() {
        try {
            sb.begin();
            JsonObject m = msg("state");
            JsonObject state = sb.state();
            describeStack(state.getAsJsonArray("stack"));
            if (state.has("combat")) describeCombat(state.getAsJsonArray("combat"));
            // 對手輸掉的那一刻就不在場上了：盤面留著上一份，只補 log
            m.add("state", state.has("opponent") ? state : JsonNull.INSTANCE);
            m.add("log", freshLog());
            m.add("card_texts", sb.cardTexts());
            link.send(m);
        } catch (RuntimeException e) {
            System.err.println("[play] 盤面略過一次：" + e);
        }
    }

    /** 堆疊補上 id（網頁才能點它當目標）、種類和目標（畫線用）。目標是公開資訊。 */
    private void describeStack(JsonArray stack) {
        int i = 0;
        for (SpellAbilityStackInstance si : game.getStack()) {
            if (i >= stack.size()) break;
            JsonObject m = stack.get(i++).getAsJsonObject();
            m.addProperty("id", si.getId());
            m.addProperty("kind", si.isSpell() ? "spell" : si.isTrigger() ? "trigger" : "ability");
            JsonArray targets = new JsonArray();
            for (SpellAbilityStackInstance part = si; part != null; part = part.getSubInstance()) {
                TargetChoices tc = part.getTargetChoices();
                if (tc == null) continue;
                for (Card c : tc.getTargetCards()) targets.add(target("card", c.getId()));
                for (Player p : tc.getTargetPlayers()) {
                    JsonObject t = new JsonObject();
                    t.addProperty("player", sb.ref(p));
                    targets.add(t);
                }
                for (SpellAbility sa : tc.getTargetSpells()) {
                    SpellAbilityStackInstance hit = game.getStack().getInstanceMatchingSpellAbilityID(sa);
                    if (hit != null) targets.add(target("stack", hit.getId()));
                }
            }
            m.add("targets", targets);
        }
    }

    private static JsonObject target(String kind, int id) {
        JsonObject t = new JsonObject();
        t.addProperty(kind, id);
        return t;
    }

    /** 攻擊者補上「已經被擋住」：阻擋者離場之後 blockers 是空的，但傷害還是打不到玩家。 */
    private void describeCombat(JsonArray combat) {
        if (game.getCombat() == null) return;
        for (JsonElement e : combat) {
            JsonObject m = e.getAsJsonObject();
            Card c = game.findById(m.get("attacker").getAsInt());
            m.addProperty("blocked", c != null && game.getCombat().isBlocked(c));
        }
    }

    /** 上次之後新增的公開 log（由舊到新），連同類型。跟 StateBuilder.recent 一樣的範圍，但不截斷。 */
    private JsonArray freshLog() {
        List<GameLogEntry> all = game.getGameLog().getLogEntries(null); // 新的在前
        JsonArray out = new JsonArray();
        for (int i = all.size() - seenLog - 1; i >= 0; i--) {
            GameLogEntry e = all.get(i);
            if (!PUBLIC_LOG.contains(e.type())) continue;
            JsonObject m = new JsonObject();
            m.addProperty("kind", e.type().name());
            m.addProperty("text", e.message());
            out.add(m);
        }
        seenLog = all.size();
        return out;
    }

    private synchronized void pushInput() {
        JsonObject m = msg("input");
        m.addProperty("prompt", prompt);
        m.addProperty("card", promptCard == null ? null : promptCard.getId());
        m.addProperty("ok", ok);
        m.addProperty("cancel", cancel);
        m.addProperty("ok_on", okOn);
        m.addProperty("cancel_on", cancelOn);
        m.addProperty("undo", controller.canUndoLastAction());
        Selection s = getSelection();
        m.add("cards", options(s.cards(), null));
        m.add("targets", options(s.targets(), null));
        m.add("chosen", options(s.chosen(), null));
        m.add("actionable", options(s.actionable(), null));
        m.add("why", why);
        link.send(m);
    }

    private static JsonObject msg(String type) {
        JsonObject m = new JsonObject();
        m.addProperty("type", type);
        return m;
    }

    private <T> JsonArray options(Collection<? extends T> items, Function<T, String> text) {
        JsonArray a = new JsonArray();
        if (items != null) for (T o : items) a.add(option(o, text == null ? null : text.apply(o)));
        return a;
    }

    private JsonObject option(Object o, String text) {
        JsonObject m = new JsonObject();
        if (o instanceof CardView c) {
            m.addProperty("card", c.getId());
            m.addProperty("zone", c.getZone() == null ? null : c.getZone().name());
        } else if (o instanceof PlayerView p) {
            for (Player seat : seats) if (seat.getView() == p) m.addProperty("player", sb.ref(seat));
        } else if (o instanceof StackItemView s) {
            m.addProperty("stack", s.getId());
        }
        m.addProperty("text", text != null ? text : String.valueOf(o));
        return m;
    }

    /** 問一題，等玩家回答。對局結束時回傳空物件，呼叫端用預設值。 */
    private JsonObject ask(String kind, String title, JsonObject m) {
        pushState();
        CompletableFuture<JsonObject> f = new CompletableFuture<>();
        int id;
        synchronized (this) {
            id = nextAsk++;
        }
        asks.put(id, f);
        if (over) f.complete(new JsonObject());
        m.addProperty("type", "ask");
        m.addProperty("id", id);
        m.addProperty("kind", kind);
        m.addProperty("title", title);
        link.send(m);
        try {
            return f.join();
        } finally {
            asks.remove(id);
            JsonObject done = msg("ask_done");
            done.addProperty("id", id);
            link.send(done);
        }
    }

    /** 從清單選 min～max 個（-1 是不限）；ordered 時答案的順序有意義。答案不合規定就再問一次。 */
    private <T> List<T> pick(String title, int min, int max, List<T> items, List<T> selected, Function<T, String> text,
                             boolean ordered) {
        int lo = Math.max(0, min);
        int hi = max < 0 ? items.size() : Math.min(max, items.size());
        while (true) {
            JsonObject m = new JsonObject();
            m.addProperty("min", lo);
            m.addProperty("max", hi);
            m.addProperty("ordered", ordered);
            m.add("options", options(items, text));
            JsonArray pre = new JsonArray();
            if (selected != null) for (T s : selected) if (items.contains(s)) pre.add(items.indexOf(s));
            m.add("selected", pre);
            JsonObject ans = ask("choose", title, m);
            if (!ans.has("picks")) return new ArrayList<>(items.subList(0, Math.min(lo, items.size())));
            Set<Integer> seen = new HashSet<>();
            List<T> out = new ArrayList<>();
            for (JsonElement e : ans.getAsJsonArray("picks")) {
                int i = e.getAsInt();
                if (i >= 0 && i < items.size() && seen.add(i)) out.add(items.get(i));
            }
            if (out.size() >= lo && out.size() <= hi) return out;
        }
    }

    private int option(String title, String message, List<String> options, int def) {
        List<T2> xs = new ArrayList<>();
        for (int i = 0; i < options.size(); i++) xs.add(new T2(i, options.get(i)));
        JsonObject m = new JsonObject();
        m.addProperty("min", 1);
        m.addProperty("max", 1);
        m.addProperty("message", message);
        m.add("options", options(xs, T2::text));
        JsonObject ans = ask("choose", title == null ? "" : title, m);
        if (!ans.has("picks") || ans.getAsJsonArray("picks").isEmpty()) return def;
        int i = ans.getAsJsonArray("picks").get(0).getAsInt();
        return i >= 0 && i < options.size() ? i : def;
    }

    private record T2(int i, String text) {
    }

    /** 標了 after_lethal 的，要排在前面的都分到致命傷害才能給（踐踏鵬洛客：阻擋者 → 鵬洛客 → 玩家）。 */
    private static boolean lethalFirst(List<JsonObject> rows, Map<Integer, Integer> out) {
        boolean all = true;
        for (int i = 0; i < rows.size(); i++) {
            JsonObject r = rows.get(i);
            if (r.has("after_lethal") && out.get(i) > 0 && !all) return false;
            if (r.has("lethal")) all &= out.get(i) >= r.get("lethal").getAsInt();
        }
        return true;
    }

    /** 把 total 點分給好幾個對象。 */
    private Map<Integer, Integer> amounts(String title, List<JsonObject> rows, int total, int least) {
        while (true) {
            JsonObject m = new JsonObject();
            JsonArray a = new JsonArray();
            rows.forEach(a::add);
            m.add("options", a);
            m.addProperty("total", total);
            m.addProperty("least", least);
            JsonObject ans = ask("amounts", title, m);
            if (!ans.has("amounts")) return null;
            Map<Integer, Integer> out = new LinkedHashMap<>();
            int sum = 0;
            boolean bad = ans.getAsJsonArray("amounts").size() != rows.size();
            for (JsonElement e : ans.getAsJsonArray("amounts")) {
                int v = e.getAsInt();
                bad |= v < least;
                sum += v;
                out.put(out.size(), v);
            }
            if (!bad && sum == total && lethalFirst(rows, out)) return out;
        }
    }

    private void note(String kind, String title, String text) {
        note(kind, title, text, null);
    }

    private void note(String kind, String title, String text, JsonObject why) {
        JsonObject m = msg("note");
        m.addProperty("kind", kind);
        m.addProperty("title", title);
        m.addProperty("text", text);
        if (why != null) m.add("why", why);
        link.send(m);
    }

    // ------------------------------------------------------------------ 輸入：提示、按鈕、可以點的東西

    @Override
    public void showPromptMessage(PlayerView player, String message, CardView card) {
        cancelWaitingTimer();
        prompt = message;
        promptCard = card;
        pushState();
        why = whyNow();
        pushInput();
    }

    /** 輪到我有優先權時，手牌裡不能用的各是為什麼；其他時候是空的。 */
    private JsonObject whyNow() {
        if (!(controller.getInputProxy().getInput() instanceof InputPassPriority)) return new JsonObject();
        return whyNot.hand(getSelection().actionable().stream().map(CardView::getId).collect(Collectors.toSet()));
    }

    @Override
    public void updateButtons(PlayerView owner, String label1, String label2, boolean enable1, boolean enable2, boolean focus1) {
        ok = label1;
        cancel = label2;
        okOn = enable1;
        cancelOn = enable2;
        pushInput();
    }

    @Override
    public void setSelection(Selection s) {
        super.setSelection(s);
        pushInput();
    }

    @Override
    public void flashIncorrectAction() {
        note("bad", "", "");
    }

    @Override
    public boolean isUiSetToSkipPhase(PlayerView turn, PhaseType phase) {
        boolean combat = phase == PhaseType.COMBAT_DECLARE_ATTACKERS || phase == PhaseType.COMBAT_DECLARE_BLOCKERS;
        if (combat && (game.getCombat() == null || game.getCombat().getAttackers().isEmpty())) return true; // 沒有人攻擊
        return !(turn == me.getView() ? OWN_STOPS : OPP_STOPS).contains(phase);
    }

    // ------------------------------------------------------------------ 問題

    @Override
    public SpellAbilityView getAbilityToPlay(CardView host, List<SpellAbilityView> abilities, ITriggerEvent trigger) {
        if (abilities.isEmpty()) return null;
        if (abilities.size() == 1 && !abilities.get(0).promptIfOnlyPossibleAbility()) return abilities.get(0);
        List<SpellAbilityView> got = pick("選一個動作：" + host, 0, 1, abilities, null, Object::toString, false);
        return got.isEmpty() ? null : got.get(0);
    }

    @Override
    public <T> List<T> getChoices(String message, int min, int max, List<T> choices, List<T> selected,
                                  FSerializableFunction<T, String> display) {
        if (choices == null || choices.isEmpty()) return new ArrayList<>();
        Function<T, String> text = display == null ? null : display::apply;
        if (max == -1 && min == -1) { // 只是給玩家看
            pick(message, 0, 0, choices, null, text, false);
            return new ArrayList<>();
        }
        return pick(message, min, max, choices, selected, text, false);
    }

    @Override
    public <T> OrderResult<T> order(String title, String top, int remainingMin, int remainingMax, List<T> source,
                                    List<T> dest, CardView reference, boolean sideboarding, boolean canRemember) {
        List<T> all = new ArrayList<>(dest == null ? List.of() : dest);
        all.addAll(source == null ? List.of() : source);
        int lo = remainingMax < 0 ? 0 : Math.max(0, all.size() - remainingMax);
        int hi = remainingMin < 0 ? all.size() : all.size() - remainingMin;
        return new OrderResult<>(pick(title + "：" + top, lo, hi, all, dest, null, true), false);
    }

    @Override
    public GameEntityView chooseSingleEntityForEffect(String title, List<? extends GameEntityView> options,
                                                      DelayedReveal reveal, boolean optional) {
        showReveal(reveal);
        List<GameEntityView> got = pick(title, optional ? 0 : 1, 1, new ArrayList<>(options), null, null, false);
        return got.isEmpty() ? null : got.get(0);
    }

    @Override
    public List<GameEntityView> chooseEntitiesForEffect(String title, List<? extends GameEntityView> options, int min,
                                                        int max, DelayedReveal reveal) {
        showReveal(reveal);
        return pick(title, min, max, new ArrayList<>(options), null, null, false);
    }

    private void showReveal(DelayedReveal r) {
        if (r != null && !r.getCards().isEmpty()) reveal(r.getMessagePrefix(), new ArrayList<>(r.getCards()));
    }

    @Override
    public List<CardView> manipulateCardList(String title, Iterable<CardView> cards, Iterable<CardView> manipulable,
                                             boolean toTop, boolean toBottom, boolean toAnywhere) {
        // 用清單選（UI_SELECT_FROM_CARD_DISPLAYS 關掉）時 Forge 不會走這裡；真的走到就記下來
        note("unsupported", "manipulateCardList", title);
        List<CardView> all = new ArrayList<>();
        cards.forEach(all::add);
        return all;
    }

    @Override
    public Map<CardView, Integer> assignCombatDamage(CardView attacker, List<CardView> blockers, int damage,
                                                     GameEntityView defender, boolean overrideOrder, boolean maySkip) {
        List<CardView> keys = new ArrayList<>(blockers);
        List<JsonObject> rows = new ArrayList<>();
        CardView.CardStateView st = attacker.getCurrentState();
        Card source = game.findById(attacker.getId());
        for (CardView b : blockers) {
            JsonObject o = option(b, null);
            Card c = game.findById(b.getId());
            if (game.getCombat() != null && c != null && game.getCombat().getDefenderByAttacker(source) == c) {
                // 踐踏鵬洛客（CR 702.19c）：Forge 把被攻擊的鵬洛客接在阻擋者後面。它要分到等於忠誠度的傷害，死觸不會減少
                o.addProperty("lethal", Math.max(0, c.getCurrentLoyalty() - c.getTotalAssignedDamage()));
                o.addProperty("after_lethal", true);
            } else {
                int lethal = Math.max(0, b.getLethalDamage());
                o.addProperty("lethal", st.hasDeathtouch() ? Math.min(1, lethal) : lethal);
            }
            rows.add(o);
        }
        // 跟 Forge 桌面版（VAssignCombatDamage）一樣：被擋住的攻擊者要有踐踏，或「任意分配傷害」的異能，才分得到後面的玩家或鵬洛客
        boolean divide = st.hasDivideDamage() && overrideOrder;
        if (defender != null && (st.hasTrample() || divide || blockers.isEmpty())) {
            keys.add(null); // Forge 的約定：null 是被攻擊的玩家或鵬洛客
            JsonObject o = option(defender, null);
            if (!divide) o.addProperty("after_lethal", true); // 踐踏：每個阻擋者都分到致命傷害，剩下的才能給
            rows.add(o);
        }
        Map<Integer, Integer> got = amounts("分配戰鬥傷害：" + attacker, rows, damage, 0);
        if (got == null) return null;
        Map<CardView, Integer> out = new LinkedHashMap<>();
        got.forEach((i, v) -> out.put(keys.get(i), v));
        return out;
    }

    @Override
    public Map<Object, Integer> assignGenericAmount(CardView source, Map<Object, Integer> targets, int amount,
                                                    boolean atLeastOne, String label) {
        List<Object> keys = new ArrayList<>(targets.keySet());
        List<JsonObject> rows = new ArrayList<>();
        for (Object k : keys) rows.add(option(k, null));
        Map<Integer, Integer> got = amounts("分配 " + amount + " " + label + "：" + source, rows, amount, atLeastOne ? 1 : 0);
        Map<Object, Integer> out = new LinkedHashMap<>();
        for (int i = 0; i < keys.size(); i++) {
            out.put(keys.get(i), got != null ? got.get(i) : i == 0 ? amount : 0);
        }
        return out;
    }

    @Override
    public boolean confirm(CardView c, String question, boolean defaultYes, List<String> options) {
        List<String> labels = options == null || options.size() < 2 ? List.of("是", "否") : options;
        return option(c == null ? "" : c.toString(), question, labels, defaultYes ? 0 : 1) == 0;
    }

    @Override
    public boolean showConfirmDialog(String message, String title, String yes, String no, boolean defaultYes) {
        return option(title, message, Arrays.asList(yes, no), defaultYes ? 0 : 1) == 0;
    }

    @Override
    public int showOptionDialog(String message, String title, FSkinProp icon, List<String> options, int def) {
        return option(title, message, options, def);
    }

    @Override
    public String showInputDialog(String message, String title, FSkinProp icon, String initial, List<String> options,
                                  boolean numeric) {
        if (options != null && !options.isEmpty()) return options.get(option(title, message, options, 0));
        JsonObject m = new JsonObject();
        m.addProperty("message", message);
        m.addProperty("initial", initial);
        m.addProperty("numeric", numeric);
        JsonObject ans = ask("text", title, m);
        return ans.has("text") ? ans.get("text").getAsString() : initial;
    }

    @Override
    public void message(String message, String title) {
        note("message", title, message);
    }

    @Override
    public void showErrorDialog(String message, String title) {
        note("error", title, message);
    }

    @Override
    public List<PaperCard> sideboard(CardPool side, CardPool main, String message) {
        return main.toFlatList(); // 單局，不換備牌
    }

    // ------------------------------------------------------------------ 只影響 Forge 桌面版畫面，網頁用不到

    @Override
    protected void updateCurrentPlayer(PlayerView player) {
    }

    @Override
    public void openView(TrackableCollection<PlayerView> players) {
    }

    @Override
    public void showCombat() {
    }

    @Override
    public void alertUser() {
    }

    @Override
    public void finishGame() {
    }

    @Override
    public void setPanelSelection(CardView c) {
    }

    @Override
    public void setCard(CardView c) {
    }

    @Override
    public void setPlayerAvatar(LobbyPlayer player, IHasIcon icon) {
    }
}
