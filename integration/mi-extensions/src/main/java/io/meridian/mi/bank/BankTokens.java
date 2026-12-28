package io.meridian.mi.bank;

import java.io.IOException;
import java.io.Reader;
import java.net.URI;
import java.net.URLEncoder;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Clock;
import java.time.Duration;
import java.util.Base64;
import java.util.Properties;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * This platform's own OAuth 2.0 token at the bank (client credentials): asked for once, kept until shortly before it
 * ends, asked for again when the bank refuses it or when the id or secret changes.
 *
 * <p>The id and secret come from a mounted properties file ({@code client_id}, {@code client_secret}) that is read
 * again on every use, so the secret store can replace them without a restart. Nothing here logs a secret or a token.
 */
public final class BankTokens {

    /** OFF: no token address is configured, the bank is called as before. */
    public enum Result { OFF, NEW, REUSED, REFUSED, UNREACHABLE }

    public record Answer(Result result, String token) {}

    private record Client(String id, String secret, String epoch) {}

    private static final Duration LIMIT = Duration.ofSeconds(4);
    private static final long MARGIN_SECONDS = 30;
    private static final Pattern TOKEN = Pattern.compile("\"access_token\"\\s*:\\s*\"([^\"\\\\\\s]+)\"");
    private static final Pattern LIFE = Pattern.compile("\"expires_in\"\\s*:\\s*\"?(\\d{1,9})");

    private final URI url;
    private final Path clientFile;
    private final String scope;
    private final Clock clock;
    private final HttpClient http = HttpClient.newBuilder().connectTimeout(LIMIT).build();

    private String token;
    private long endsAt;
    private Client usedFor;

    public BankTokens(String url, String clientFile, String scope, Clock clock) {
        this.url = blank(url) ? null : URI.create(url.trim());
        this.clientFile = blank(clientFile) ? null : Path.of(clientFile.trim());
        this.scope = blank(scope) ? null : scope.trim();
        this.clock = clock;
    }

    /** One caller at a time, so many payments waiting for a token cause one request, not many. */
    public synchronized Answer get() {
        if (url == null) return new Answer(Result.OFF, null);
        Client c = client();
        if (c == null) return new Answer(Result.REFUSED, null);
        long now = clock.instant().getEpochSecond();
        if (token != null && c.equals(usedFor) && now < endsAt) return new Answer(Result.REUSED, token);
        token = null;
        try {
            HttpResponse<String> r = http.send(request(c), HttpResponse.BodyHandlers.ofString());
            if (r.statusCode() >= 500) return new Answer(Result.UNREACHABLE, null);
            Matcher t = TOKEN.matcher(r.body());
            if (r.statusCode() != 200 || !t.find()) return new Answer(Result.REFUSED, null);
            Matcher life = LIFE.matcher(r.body());
            long seconds = life.find() ? Long.parseLong(life.group(1)) : 60;
            token = t.group(1);
            endsAt = now + Math.max(1, seconds - Math.min(MARGIN_SECONDS, seconds / 2));
            usedFor = c;
            return new Answer(Result.NEW, token);
        } catch (IOException e) {
            return new Answer(Result.UNREACHABLE, null);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            return new Answer(Result.UNREACHABLE, null);
        }
    }

    /** The bank refused the token: the next call asks for a new one. */
    public synchronized void forget() {
        token = null;
    }

    private HttpRequest request(Client c) {
        String pair = enc(c.id()) + ":" + enc(c.secret());           // RFC 6749, 2.3.1
        String form = "grant_type=client_credentials" + (scope == null ? "" : "&scope=" + enc(scope));
        return HttpRequest.newBuilder(url).timeout(LIMIT)
                .header("Authorization", "Basic " + Base64.getEncoder().encodeToString(pair.getBytes(StandardCharsets.UTF_8)))
                .header("Content-Type", "application/x-www-form-urlencoded").header("Accept", "application/json")
                .POST(HttpRequest.BodyPublishers.ofString(form)).build();
    }

    private Client client() {
        if (clientFile == null) return null;
        Properties p = new Properties();
        try (Reader r = Files.newBufferedReader(clientFile, StandardCharsets.UTF_8)) {
            p.load(r);
        } catch (IOException | IllegalArgumentException e) {
            return null;
        }
        String id = p.getProperty("client_id"), secret = p.getProperty("client_secret");
        return blank(id) || blank(secret) ? null : new Client(id.trim(), secret.trim(), p.getProperty("epoch", ""));
    }

    private static String enc(String s) {
        return URLEncoder.encode(s, StandardCharsets.UTF_8);
    }

    private static boolean blank(String s) {
        return s == null || s.isBlank();
    }
}
