package deckanvil.pilot;

import forge.ai.LobbyPlayerAi;
import forge.game.Game;
import forge.game.player.Player;

import java.util.List;

/** 建立由 agent 駕駛的玩家；底層退回時用 Forge AI。 */
public class LobbyPlayerAgent extends LobbyPlayerAi {
    private final Bridge bridge;
    private final List<Player> seats;
    private final StopPoints stops;

    public LobbyPlayerAgent(String name, Bridge bridge, List<Player> seats, StopPoints stops) {
        super(name, null);
        this.bridge = bridge;
        this.seats = seats;
        this.stops = stops;
    }

    @Override
    public Player createIngamePlayer(Game game, int id) {
        Player p = new Player(getName(), game, id);
        p.setFirstController(new PlayerControllerAgent(game, p, this, bridge, seats, stops));
        return p;
    }
}
