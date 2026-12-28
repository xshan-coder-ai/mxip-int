package io.meridian.mi.bank;

import java.io.IOException;
import java.io.Reader;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Clock;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.List;
import java.util.Properties;
import java.util.TreeSet;

/**
 * Which bank a payment goes to, chosen by how the receiving account's number begins. The routes come from a mounted
 * properties file, one group per bank:
 * <pre>
 *   EBB.url=https://…            the bank's transfer service
 *   EBB.token_url=https://…      optional: where this platform signs in at that bank
 *   EBB.client_file=/…           its id and secret there
 *   EBB.token_scope=…
 * </pre>
 * An account that no route claims goes to the first bank, NGB, which is configured as before. Every bank has its own
 * sign-in and token, so trouble at one does not touch the others.
 */
public final class BankRoutes {

    /** url is null for the first bank: it keeps its own endpoint and breaker. */
    public record Bank(String id, String url, BankTokens tokens) {}

    private final Bank first;
    private final List<Bank> others;

    public BankRoutes(Bank first, List<Bank> others) {
        this.first = first;
        this.others = others.stream().sorted(Comparator.comparing((Bank b) -> b.id().length()).reversed()).toList();
    }

    public static BankRoutes load(Bank first, String file, Clock clock) {
        List<Bank> banks = new ArrayList<>();
        if (file != null && !file.isBlank()) {
            Properties p = new Properties();
            try (Reader r = Files.newBufferedReader(Path.of(file.trim()), StandardCharsets.UTF_8)) {
                p.load(r);
            } catch (IOException e) {
                throw new IllegalStateException("cannot read the bank routes " + file, e);
            }
            TreeSet<String> ids = new TreeSet<>();
            for (String k : p.stringPropertyNames()) ids.add(k.substring(0, Math.max(0, k.indexOf('.'))));
            for (String id : ids) {
                String url = p.getProperty(id + ".url");
                if (!id.matches("[A-Z0-9]{2,8}") || url == null || url.isBlank()) {
                    throw new IllegalStateException("bank route '" + id + "' needs a code of 2 to 8 capital letters or digits, and a url");
                }
                banks.add(new Bank(id, url.trim(), new BankTokens(p.getProperty(id + ".token_url"),
                        p.getProperty(id + ".client_file"), p.getProperty(id + ".token_scope"), clock)));
            }
        }
        return new BankRoutes(first, banks);
    }

    public Bank forAccount(String account) {
        return others.stream().filter(b -> account != null && account.startsWith(b.id())).findFirst().orElse(first);
    }

    public Bank byId(String id) {
        return others.stream().filter(b -> b.id().equals(id)).findFirst().orElse(first);
    }
}
