package io.meridian.mxtl.approval;

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * Minimal strict JSON reader for a JWT header or claim set: one object whose values are strings, integers, booleans,
 * null or arrays of strings. Anything else (nesting, fractions, trailing data) is refused: claims we do not read are
 * not worth a general parser in the approval path.
 */
final class ClaimsParser {

    private final String s;
    private int i;

    private ClaimsParser(String s) { this.s = s; }

    static Map<String, Object> parse(String json) {
        ClaimsParser p = new ClaimsParser(json);
        Map<String, Object> m = p.object();
        p.ws();
        if (p.i != p.s.length()) throw new IllegalArgumentException("trailing data");
        return m;
    }

    private Map<String, Object> object() {
        ws(); expect('{');
        Map<String, Object> m = new LinkedHashMap<>();
        ws();
        if (peek() == '}') { i++; return m; }
        while (true) {
            ws(); String k = string(); ws(); expect(':'); ws();
            if (m.put(k, value()) != null) throw new IllegalArgumentException("duplicate claim " + k);
            ws();
            char c = next();
            if (c == '}') return m;
            if (c != ',') throw new IllegalArgumentException("expected , or }");
        }
    }

    private Object value() {
        char c = peek();
        if (c == '"') return string();
        if (c == '[') return array();
        if (s.startsWith("true", i)) { i += 4; return Boolean.TRUE; }
        if (s.startsWith("false", i)) { i += 5; return Boolean.FALSE; }
        if (s.startsWith("null", i)) { i += 4; return null; }
        int start = i;
        if (c == '-') i++;
        while (i < s.length() && Character.isDigit(s.charAt(i))) i++;
        if (i == start || (i == start + 1 && c == '-')) throw new IllegalArgumentException("unsupported value");
        return Long.parseLong(s.substring(start, i));
    }

    private List<String> array() {
        expect('[');
        List<String> out = new ArrayList<>();
        ws();
        if (peek() == ']') { i++; return out; }
        while (true) {
            ws(); out.add(string()); ws();
            char c = next();
            if (c == ']') return out;
            if (c != ',') throw new IllegalArgumentException("expected , or ]");
        }
    }

    private String string() {
        expect('"');
        StringBuilder b = new StringBuilder();
        while (true) {
            char c = next();
            if (c == '"') return b.toString();
            if (c < 0x20) throw new IllegalArgumentException("control character");
            if (c != '\\') { b.append(c); continue; }
            char e = next();
            switch (e) {
                case '"', '\\', '/' -> b.append(e);
                case 'b' -> b.append('\b');
                case 'f' -> b.append('\f');
                case 'n' -> b.append('\n');
                case 'r' -> b.append('\r');
                case 't' -> b.append('\t');
                case 'u' -> { b.append((char) Integer.parseInt(s.substring(i, i + 4), 16)); i += 4; }
                default -> throw new IllegalArgumentException("bad escape");
            }
        }
    }

    private void ws() { while (i < s.length() && Character.isWhitespace(s.charAt(i))) i++; }

    private char peek() {
        if (i >= s.length()) throw new IllegalArgumentException("unexpected end");
        return s.charAt(i);
    }

    private char next() { char c = peek(); i++; return c; }

    private void expect(char c) { if (next() != c) throw new IllegalArgumentException("expected " + c); }
}
