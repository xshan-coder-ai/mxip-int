import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpServer;
import java.io.IOException;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.HexFormat;
import java.util.List;
import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.Executors;
import javax.crypto.Mac;
import javax.crypto.spec.SecretKeySpec;

/**
 * MX webhook signing service (CH-27 §5, CH-12 §8B, CH-48). JDK only.
 *
 * POST /v1/sign   headers X-MX-Partner, X-MX-Timestamp; body = exact webhook bytes
 *                 -> 200 text/plain "v1=<hex>[,v1=<hex>]"  (one signature per active key: rotation overlap)
 * GET  /health    -> 200
 *
 * signature = hex(HMAC-SHA256(key, timestamp + "." + body)); keys are per partner, >= 256 bits, from env
 * (Kubernetes Secret synced from Vault by External Secrets Operator):
 *   WEBHOOK_KEYS_<PARTNER>  comma-separated hex keys, newest first (partner id upper-cased, non-alnum -> _)
 *   WEBHOOK_KEYS_DEFAULT    lab fallback; leave unset in production
 */
public final class Signer {
    private static final Map<String, List<byte[]>> CACHE = new ConcurrentHashMap<>();

    public static void main(String[] args) throws IOException {
        int port = Integer.parseInt(System.getenv().getOrDefault("PORT", "8091"));
        HttpServer server = HttpServer.create(new InetSocketAddress(port), 0);
        server.createContext("/health", ex -> respond(ex, 200, "UP"));
        server.createContext("/v1/sign", Signer::sign);
        server.setExecutor(Executors.newVirtualThreadPerTaskExecutor());
        server.start();
        System.out.println("webhook-signer listening on :" + port);
    }

    static void sign(HttpExchange ex) throws IOException {
        try {
            if (!"POST".equals(ex.getRequestMethod())) { respond(ex, 405, "method not allowed"); return; }
            String partner = ex.getRequestHeaders().getFirst("X-MX-Partner");
            String ts = ex.getRequestHeaders().getFirst("X-MX-Timestamp");
            if (partner == null || ts == null || !ts.matches("\\d{1,12}")) { respond(ex, 400, "partner and timestamp required"); return; }
            List<byte[]> keys = keysFor(partner);
            if (keys.isEmpty()) { respond(ex, 404, "no key for partner"); return; }
            byte[] body = ex.getRequestBody().readAllBytes();
            respond(ex, 200, signatures(keys, ts, body));
        } catch (Exception e) {
            respond(ex, 500, "signing failed");
        }
    }

    static String signatures(List<byte[]> keys, String ts, byte[] body) throws Exception {
        List<String> out = new ArrayList<>();
        for (byte[] key : keys) {
            Mac mac = Mac.getInstance("HmacSHA256");
            mac.init(new SecretKeySpec(key, "HmacSHA256"));
            mac.update((ts + ".").getBytes(StandardCharsets.US_ASCII));
            out.add("v1=" + HexFormat.of().formatHex(mac.doFinal(body)));
        }
        return String.join(",", out);
    }

    static List<byte[]> keysFor(String partner) {
        return CACHE.computeIfAbsent(partner, p -> {
            String env = System.getenv("WEBHOOK_KEYS_" + p.toUpperCase().replaceAll("[^A-Z0-9]", "_"));
            if (env == null || env.isBlank()) env = System.getenv("WEBHOOK_KEYS_DEFAULT");
            List<byte[]> keys = new ArrayList<>();
            if (env != null) {
                for (String hex : env.split(",")) {
                    byte[] k = HexFormat.of().parseHex(hex.trim());
                    if (k.length < 32) throw new IllegalStateException("webhook key shorter than 256 bits for " + p);
                    keys.add(k);
                }
            }
            return keys;
        });
    }

    static void respond(HttpExchange ex, int status, String text) throws IOException {
        byte[] b = text.getBytes(StandardCharsets.UTF_8);
        ex.getResponseHeaders().set("Content-Type", "text/plain; charset=utf-8");
        ex.sendResponseHeaders(status, b.length);
        try (OutputStream os = ex.getResponseBody()) { os.write(b); }
    }
}
