package io.meridian.mi.bank;

import java.time.Clock;
import java.util.Map;
import java.util.TreeMap;
import org.apache.synapse.MessageContext;
import org.apache.synapse.core.axis2.Axis2MessageContext;
import org.apache.synapse.mediators.AbstractMediator;

/**
 * Chooses the payment's bank by its receiving account ({@code creditor}) and attaches the platform's own token at that
 * bank to the call that follows (action "attach"), or drops a token that bank has refused (action "forget").
 *
 * <p>Sets {@code bank_id}, {@code bank_url} (empty for the first bank, which has its own endpoint) and {@code bank_auth}:
 * OFF, NEW, REUSED, REFUSED or UNREACHABLE. The sequence decides what that means for the payment. Never faults: without
 * a token nothing has been sent, which is safe to repeat.
 *
 * <p>With none of these set, every payment goes to NGB without a token, as before: NGB_TOKEN_URL, NGB_CLIENT_FILE and
 * NGB_TOKEN_SCOPE for the first bank's sign-in, BANK_ROUTES_FILE for further banks (see {@link BankRoutes}).
 */
public class BankTokenMediator extends AbstractMediator {

    /** One set of banks and tokens for the whole server, whichever sequence asks. */
    private static final BankRoutes BANKS = BankRoutes.load(
            new BankRoutes.Bank("NGB", null, new BankTokens(System.getenv("NGB_TOKEN_URL"), System.getenv("NGB_CLIENT_FILE"),
                    System.getenv("NGB_TOKEN_SCOPE"), Clock.systemUTC())),
            System.getenv("BANK_ROUTES_FILE"), Clock.systemUTC());

    private String action = "attach";

    @Override
    public boolean mediate(MessageContext synCtx) {
        if ("forget".equals(action)) {
            BANKS.byId(String.valueOf(synCtx.getProperty("bank_id"))).tokens().forget();
            return true;
        }
        Object creditor = synCtx.getProperty("creditor");
        BankRoutes.Bank bank = BANKS.forAccount(creditor == null ? null : creditor.toString().replace("\"", ""));
        BankTokens.Answer a = bank.tokens().get();
        synCtx.setProperty("bank_id", bank.id());
        synCtx.setProperty("bank_url", bank.url() == null ? "" : bank.url());
        synCtx.setProperty("bank_auth", a.result().name());
        if (a.token() != null) headers(synCtx).put("Authorization", "Bearer " + a.token());
        return true;
    }

    @SuppressWarnings("unchecked")
    private static Map<String, Object> headers(MessageContext synCtx) {
        org.apache.axis2.context.MessageContext axis2 = ((Axis2MessageContext) synCtx).getAxis2MessageContext();
        Object h = axis2.getProperty(org.apache.axis2.context.MessageContext.TRANSPORT_HEADERS);
        if (h instanceof Map) return (Map<String, Object>) h;
        Map<String, Object> made = new TreeMap<>(String.CASE_INSENSITIVE_ORDER);
        axis2.setProperty(org.apache.axis2.context.MessageContext.TRANSPORT_HEADERS, made);
        return made;
    }

    public void setAction(String action) {
        this.action = action;
    }

    public String getAction() {
        return action;
    }
}
