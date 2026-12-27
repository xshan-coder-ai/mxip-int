package io.meridian.mi.bank;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNull;

import com.sun.net.httpserver.HttpServer;
import io.meridian.mi.bank.BankTokens.Result;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Clock;
import java.time.Instant;
import java.time.ZoneOffset;
import java.util.ArrayList;
import java.util.List;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

class BankTokensTest {

    @TempDir Path dir;
    private HttpServer bank;
    private final List<String> asked = new ArrayList<>();
    private int status = 200;
    private String life = ",\"expires_in\":900";
    private long now = 1_000_000;
    private Path client;

    @BeforeEach
    void start() throws Exception {
        bank = HttpServer.create(new InetSocketAddress(InetAddress.getLoopbackAddress(), 0), 0);
        bank.createContext("/oauth2/token", x -> {
            asked.add(x.getRequestHeaders().getFirst("Authorization") + " "
                    + new String(x.getRequestBody().readAllBytes(), StandardCharsets.UTF_8));
            byte[] b = (status == 200 ? "{\"access_token\":\"t" + asked.size() + "\"" + life + "}" : "{\"error\":\"invalid_client\"}")
                    .getBytes(StandardCharsets.UTF_8);
            x.sendResponseHeaders(status, b.length);
            x.getResponseBody().write(b);
            x.close();
        });
        bank.start();
        client = dir.resolve("bank-client.properties");
        write("mxip", "s1");
    }

    @AfterEach
    void stop() {
        bank.stop(0);
    }

    private void write(String id, String secret) throws Exception {
        Files.writeString(client, "client_id=" + id + "\nclient_secret=" + secret + "\n");
    }

    private BankTokens tokens() {
        Clock moving = new Clock() {
            @Override public ZoneOffset getZone() { return ZoneOffset.UTC; }
            @Override public Clock withZone(java.time.ZoneId z) { return this; }
            @Override public Instant instant() { return Instant.ofEpochSecond(now); }
        };
        return new BankTokens("http://127.0.0.1:" + bank.getAddress().getPort() + "/oauth2/token", client.toString(),
                "transfers:create", moving);
    }

    @Test
    void isOffWithoutAnAddress() {
        BankTokens.Answer a = new BankTokens(null, null, null, Clock.systemUTC()).get();
        assertEquals(Result.OFF, a.result());
        assertNull(a.token());
    }

    @Test
    void asksOnceAndUsesTheTokenAgain() {
        BankTokens t = tokens();
        assertEquals(new BankTokens.Answer(Result.NEW, "t1"), t.get());
        assertEquals(new BankTokens.Answer(Result.REUSED, "t1"), t.get());
        assertEquals(List.of("Basic bXhpcDpzMQ== grant_type=client_credentials&scope=transfers%3Acreate"), asked);
    }

    @Test
    void renewsShortlyBeforeTheEnd() {
        BankTokens t = tokens();
        t.get();
        now += 869;
        assertEquals(Result.REUSED, t.get().result());
        now += 1;
        assertEquals(new BankTokens.Answer(Result.NEW, "t2"), t.get());
    }

    @Test
    void asksAgainAfterTheBankRefusedTheToken() {
        BankTokens t = tokens();
        t.get();
        t.forget();
        assertEquals(new BankTokens.Answer(Result.NEW, "t2"), t.get());
    }

    @Test
    void aNewSecretIsUsedAtOnce() throws Exception {
        BankTokens t = tokens();
        t.get();
        write("mxip", "s2");
        assertEquals(new BankTokens.Answer(Result.NEW, "t2"), t.get());
    }

    @Test
    void tellsRefusedFromUnreachable() throws Exception {
        BankTokens t = tokens();
        status = 401;
        assertEquals(new BankTokens.Answer(Result.REFUSED, null), t.get());
        status = 503;
        assertEquals(Result.UNREACHABLE, t.get().result());
        bank.stop(0);
        assertEquals(Result.UNREACHABLE, t.get().result());
        Files.delete(client);
        assertEquals(Result.REFUSED, t.get().result());
    }

    @Test
    void anAnswerWithoutALifetimeIsKeptBriefly() {
        life = "";
        BankTokens t = tokens();
        assertEquals(Result.NEW, t.get().result());
        now += 31;
        assertEquals(Result.NEW, t.get().result());
    }
}
