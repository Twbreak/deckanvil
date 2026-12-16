package deckanvil.pilot;

import com.google.gson.Gson;
import com.google.gson.JsonObject;
import com.google.gson.JsonParser;

import forge.game.player.Player;

import java.io.BufferedReader;
import java.io.BufferedWriter;
import java.io.IOException;
import java.io.InputStreamReader;
import java.io.OutputStreamWriter;
import java.net.Socket;
import java.nio.charset.StandardCharsets;

/**
 * 跟 Python 端的連線：一行一個 JSON 物件（JSON lines）。
 * Java 送出 hello / decide / outcome / game_over / bye，Python 只回 answer。
 *
 * 連線斷掉之後不丟例外：send 什麼都不做、request 回傳 null，讓呼叫端交給 Forge AI。
 * 以前 send 會丟 UncheckedIOException，斷線後的下一次 outcome／game_over 就把對局執行緒
 * 和主程式一起打掉（進度行沒印、System.exit 沒跑到）。
 */
public class Bridge implements AutoCloseable {
    private final Socket socket;
    private final BufferedReader in;
    private final BufferedWriter out;
    private final Gson gson = new Gson();
    private int nextId = 1;
    private volatile boolean connected = true;

    public Bridge(String host, int port) throws IOException {
        socket = new Socket(host, port);
        socket.setTcpNoDelay(true);
        in = new BufferedReader(new InputStreamReader(socket.getInputStream(), StandardCharsets.UTF_8));
        out = new BufferedWriter(new OutputStreamWriter(socket.getOutputStream(), StandardCharsets.UTF_8));
    }

    /** 不連線：給從紀錄重打的 {@link ReplayBridge} 用。 */
    protected Bridge() {
        socket = null;
        in = null;
        out = null;
    }

    /** 之後的決策都交給 Forge AI（分支重跑：候選打法已經套用）。 */
    public boolean handedOver() {
        return false;
    }

    /** viewer 看過這些牌（占卜、檢索、公開…）。分支重跑重新發牌時，看過的牌要留在原位。 */
    public void saw(Player viewer, Iterable<Integer> cardIds) {
    }

    /** agent 選的動作執行完；problem 不是 null 代表沒有真的打出來（Forge 退回費用）。 */
    public void played(String problem) {
    }

    public synchronized int nextId() {
        return nextId++;
    }

    /** 連線還在嗎？斷線後所有決策都交給 Forge AI。 */
    public boolean isConnected() {
        return connected;
    }

    private void disconnect(String why) {
        if (connected) {
            connected = false;
            System.err.println("[agent] bridge 斷線，之後的決策交給 Forge AI：" + why);
        }
    }

    public synchronized void send(JsonObject msg) {
        if (!connected) {
            return;
        }
        try {
            out.write(gson.toJson(msg));
            out.write('\n');
            out.flush();
        } catch (IOException e) {
            disconnect(e.toString());
        }
    }

    /** 送出決策請求，等對應 id 的 answer。連線斷掉或收到壞掉的訊息時回傳 null（呼叫端會交給 Forge AI）。 */
    public synchronized JsonObject request(JsonObject req) {
        int id = req.get("id").getAsInt();
        send(req);
        if (!connected) {
            return null;
        }
        try {
            while (true) {
                String line = in.readLine();
                if (line == null) {
                    disconnect("Python 端關閉連線");
                    return null;
                }
                if (line.isBlank()) {
                    continue;
                }
                JsonObject msg = JsonParser.parseString(line).getAsJsonObject();
                if (msg.has("id") && !msg.get("id").isJsonNull() && msg.get("id").getAsInt() == id) {
                    return msg;
                }
            }
        } catch (IOException | RuntimeException e) {
            // RuntimeException：JSON 壞掉（JsonSyntaxException）或 id 不是數字；協定已經對不上，當作斷線
            disconnect(e.toString());
            return null;
        }
    }

    @Override
    public void close() {
        if (socket == null) {
            return;
        }
        try {
            socket.close();
        } catch (IOException ignored) {
        }
    }
}
