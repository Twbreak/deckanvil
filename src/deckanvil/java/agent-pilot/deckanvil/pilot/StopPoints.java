package deckanvil.pilot;

import forge.game.Game;
import forge.game.phase.PhaseHandler;
import forge.game.phase.PhaseType;
import forge.game.player.Player;
import forge.game.spellability.SpellAbilityStackInstance;

import java.util.Collections;
import java.util.LinkedHashSet;
import java.util.Set;

/**
 * 什麼時候拿到優先權要問 agent（停點）。
 *
 * <p>由逗號分隔的停點組成，例如 {@code own:MAIN1,own:MAIN2,opp:END_OF_TURN,stack:opp}：
 * <ul>
 *   <li>{@code own:階段}／{@code opp:階段}：堆疊是空的、在自己／對手回合的這個步驟（階段名稱是 Forge 的 PhaseType，
 *       例如 UPKEEP、MAIN1、COMBAT_DECLARE_ATTACKERS、END_OF_TURN）</li>
 *   <li>{@code stack:opp}／{@code stack:own}：堆疊最上面是對手／自己的咒語或異能</li>
 *   <li>{@code all}：每次拿到優先權都問</li>
 *   <li>{@code choices}：不是時點，是開關。可選費用、付費時選哪一張、可選觸發、要犧牲東西的法術力異能也問 agent
 *       （2026-12-24 加的）；沒寫就照以前由 Forge AI 決定，所以更早的錄影還能照原樣重打</li>
 * </ul>
 * 停點等級（精簡／加強／完整）定義在 Python 端 deckanvil.pilot.settings.STOP_LEVELS，用 --stops 傳進來。
 * 不管哪個等級，沒有「讓過」以外的合法動作時都不會問。
 */
public final class StopPoints {
    /** 沒有指定時用的停點，等於「精簡」等級。 */
    public static final String DEFAULT =
            "own:MAIN1,own:MAIN2,own:COMBAT_DECLARE_BLOCKERS,opp:COMBAT_DECLARE_BLOCKERS,opp:END_OF_TURN,stack:opp";

    /**
     * 可用的階段名稱（Forge PhaseType 的常數名）。用字串比對，不在解析參數時載入 PhaseType：
     * PhaseType 初始化時要讀 Forge 的語系檔，命令列解析時 Forge 還沒初始化。
     */
    private static final Set<String> PHASES = Set.of("UNTAP", "UPKEEP", "DRAW", "MAIN1", "COMBAT_BEGIN",
            "COMBAT_DECLARE_ATTACKERS", "COMBAT_DECLARE_BLOCKERS", "COMBAT_FIRST_STRIKE_DAMAGE", "COMBAT_DAMAGE",
            "COMBAT_END", "MAIN2", "END_OF_TURN", "CLEANUP");

    private final Set<String> points;
    private final boolean all;

    private StopPoints(Set<String> points) {
        this.points = Collections.unmodifiableSet(points);
        this.all = points.contains("all");
    }

    public static StopPoints parse(String spec) {
        Set<String> s = new LinkedHashSet<>();
        for (String part : (spec == null || spec.isBlank() ? DEFAULT : spec).split(",")) {
            String p = part.trim();
            if (p.isEmpty()) {
                continue;
            }
            if (!p.equals("all") && !p.equals("choices") && !p.equals("stack:opp") && !p.equals("stack:own")) {
                int colon = p.indexOf(':');
                String side = colon < 0 ? "" : p.substring(0, colon);
                if (!side.equals("own") && !side.equals("opp")) {
                    throw new IllegalArgumentException("不認得的停點：" + p);
                }
                if (!PHASES.contains(p.substring(colon + 1))) {
                    throw new IllegalArgumentException("不認得的階段：" + p);
                }
            }
            s.add(p);
        }
        return new StopPoints(s);
    }

    public static StopPoints defaults() {
        return parse(DEFAULT);
    }

    public Set<String> points() {
        return points;
    }

    public boolean asksChoices() {
        return points.contains("choices");
    }

    /** 戰鬥中宣告攻擊之後的步驟：沒有進入戰鬥（沒有生物攻擊）時 Forge 會略過，這裡也不問。 */
    private static boolean needsCombat(PhaseType phase) {
        return phase == PhaseType.COMBAT_DECLARE_ATTACKERS || phase == PhaseType.COMBAT_DECLARE_BLOCKERS
                || phase == PhaseType.COMBAT_FIRST_STRIKE_DAMAGE || phase == PhaseType.COMBAT_DAMAGE
                || phase == PhaseType.COMBAT_END;
    }

    /** me 現在拿到優先權，要不要問 agent。 */
    public boolean shouldAsk(Game game, Player me) {
        if (all) {
            return true;
        }
        if (!game.getStack().isEmpty()) {
            SpellAbilityStackInstance top = game.getStack().peek();
            return points.contains(top.getActivatingPlayer() == me ? "stack:own" : "stack:opp");
        }
        PhaseHandler ph = game.getPhaseHandler();
        PhaseType phase = ph.getPhase();
        if (phase == null || (needsCombat(phase) && !ph.inCombat())) {
            return false;
        }
        return points.contains((ph.isPlayerTurn(me) ? "own:" : "opp:") + phase.name());
    }

    @Override
    public String toString() {
        return String.join(",", points);
    }
}
