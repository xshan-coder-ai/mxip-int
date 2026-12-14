package io.meridian.mxtl.domain;

import java.nio.charset.StandardCharsets;
import java.util.LinkedHashMap;
import java.util.Map;

/**
 * Minimal deterministic JSON writer for stored responses. Stored bodies are written once and
 * replayed byte-identically (D-CH37-4), so their bytes must not depend on a library's
 * serialisation settings.
 */
public final class Json {
    private Json() {}

    public static byte[] object(Map<String, ?> fields) {
        StringBuilder sb = new StringBuilder("{");
        boolean first = true;
        for (Map.Entry<String, ?> e : fields.entrySet()) {
            if (e.getValue() == null) continue;
            if (!first) sb.append(',');
            first = false;
            quote(sb, e.getKey());
            sb.append(':');
            Object v = e.getValue();
            if (v instanceof Number || v instanceof Boolean) sb.append(v);
            else quote(sb, v.toString());
        }
        return sb.append('}').toString().getBytes(StandardCharsets.UTF_8);
    }

    /** RFC 9457 problem body with MX problem-type URIs. */
    public static byte[] problem(int status, String type, String title, String detail, String mxTxnId) {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("type", "https://api.mx.example/problems/" + type);
        m.put("title", title);
        m.put("status", status);
        m.put("detail", detail);
        m.put("mx_txn_id", mxTxnId);
        return object(m);
    }

    /** A JSON string literal, or {@code null}. */
    public static String string(String s) {
        if (s == null) return "null";
        StringBuilder sb = new StringBuilder();
        quote(sb, s);
        return sb.toString();
    }

    public static String objectString(Map<String, ?> fields) {
        return new String(object(fields), StandardCharsets.UTF_8);
    }

    private static void quote(StringBuilder sb, String s) {
        sb.append('"');
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            switch (c) {
                case '"' -> sb.append("\\\"");
                case '\\' -> sb.append("\\\\");
                case '\n' -> sb.append("\\n");
                case '\r' -> sb.append("\\r");
                case '\t' -> sb.append("\\t");
                default -> {
                    if (c < 0x20) sb.append(String.format("\\u%04x", (int) c));
                    else sb.append(c);
                }
            }
        }
        sb.append('"');
    }
}
