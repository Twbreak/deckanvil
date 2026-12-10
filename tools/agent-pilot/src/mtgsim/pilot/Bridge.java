package mtgsim.pilot;

import com.google.gson.Gson;
import com.google.gson.JsonObject;
import com.google.gson.JsonParser;

import java.io.BufferedReader;
import java.io.BufferedWriter;
import java.io.IOException;
import java.io.InputStreamReader;
import java.io.OutputStreamWriter;
import java.io.UncheckedIOException;
import java.net.Socket;
import java.nio.charset.StandardCharsets;

/**
 * 跟 Python 端的連線：一行一個 JSON 物件（JSON lines）。
 * Java 送出 hello / decide / outcome / game_over / bye，Python 只回 answer。
 */
public final class Bridge implements AutoCloseable {
    private final Socket socket;
    private final BufferedReader in;
    private final BufferedWriter out;
    private final Gson gson = new Gson();
    private int nextId = 1;

    public Bridge(String host, int port) throws IOException {
        socket = new Socket(host, port);
        socket.setTcpNoDelay(true);
        in = new BufferedReader(new InputStreamReader(socket.getInputStream(), StandardCharsets.UTF_8));
        out = new BufferedWriter(new OutputStreamWriter(socket.getOutputStream(), StandardCharsets.UTF_8));
    }

    public synchronized int nextId() {
        return nextId++;
    }

    public synchronized void send(JsonObject msg) {
        try {
            out.write(gson.toJson(msg));
            out.write('\n');
            out.flush();
        } catch (IOException e) {
            throw new UncheckedIOException(e);
        }
    }

    /** 送出決策請求，等對應 id 的 answer。連線斷掉時回傳 null（呼叫端會交給 Forge AI）。 */
    public synchronized JsonObject request(JsonObject req) {
        int id = req.get("id").getAsInt();
        send(req);
        try {
            while (true) {
                String line = in.readLine();
                if (line == null) {
                    return null;
                }
                if (line.isBlank()) {
                    continue;
                }
                JsonObject msg = JsonParser.parseString(line).getAsJsonObject();
                if (msg.has("id") && msg.get("id").getAsInt() == id) {
                    return msg;
                }
            }
        } catch (IOException e) {
            return null;
        }
    }

    @Override
    public void close() {
        try {
            socket.close();
        } catch (IOException ignored) {
        }
    }
}
