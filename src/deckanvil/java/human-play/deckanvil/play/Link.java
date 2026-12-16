package deckanvil.play;

import com.google.gson.Gson;
import com.google.gson.GsonBuilder;
import com.google.gson.JsonObject;
import com.google.gson.JsonParser;

import java.io.BufferedReader;
import java.io.IOException;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.net.Socket;
import java.nio.charset.StandardCharsets;
import java.util.function.Consumer;

/** 跟 Python 端的連線，一行一個 JSON。跟 LLM 用的 Bridge 不同：玩家隨時可能點東西，所以兩個方向各自獨立。 */
public final class Link {
    private final Socket socket;
    private final OutputStream out;
    private final Gson gson = new GsonBuilder().serializeNulls().disableHtmlEscaping().create();

    public Link(String address) throws IOException {
        int colon = address.lastIndexOf(':');
        socket = new Socket(address.substring(0, colon), Integer.parseInt(address.substring(colon + 1)));
        socket.setTcpNoDelay(true);
        out = socket.getOutputStream();
    }

    public synchronized void send(JsonObject msg) {
        try {
            out.write((gson.toJson(msg) + "\n").getBytes(StandardCharsets.UTF_8));
            out.flush();
        } catch (IOException e) {
            System.err.println("[play] 送不出去：" + e);
        }
    }

    /** 開一條執行緒讀玩家的動作；斷線時呼叫 closed。 */
    public void listen(Consumer<JsonObject> handler, Runnable closed) {
        Thread t = new Thread(() -> {
            try (BufferedReader in = new BufferedReader(new InputStreamReader(socket.getInputStream(), StandardCharsets.UTF_8))) {
                String line;
                while ((line = in.readLine()) != null) {
                    try {
                        handler.accept(JsonParser.parseString(line).getAsJsonObject());
                    } catch (RuntimeException e) {
                        System.err.println("[play] 看不懂的動作 " + line + "：" + e);
                    }
                }
            } catch (IOException e) {
                System.err.println("[play] 斷線：" + e);
            }
            closed.run();
        }, "play-link");
        t.setDaemon(true);
        t.start();
    }
}
