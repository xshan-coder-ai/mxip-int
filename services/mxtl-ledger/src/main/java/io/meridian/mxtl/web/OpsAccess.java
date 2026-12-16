package io.meridian.mxtl.web;

import io.meridian.mxtl.approval.ApprovalException;
import io.meridian.mxtl.approval.ApprovalVerifier;
import io.meridian.mxtl.domain.Json;
import jakarta.servlet.FilterChain;
import jakarta.servlet.ServletException;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;
import java.io.IOException;
import java.util.List;
import java.util.regex.Pattern;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.core.Ordered;
import org.springframework.core.annotation.Order;
import org.springframework.stereotype.Component;
import org.springframework.web.filter.OncePerRequestFilter;

/**
 * Operator access (P-015, M25).
 * <ul>
 *   <li><b>Read token on ops GETs</b>, on every port: breaks, DR register and site, CPR windows, sagas and the
 *       settlement file list need {@code X-MX-Operator} with a {@code use=read} token (role {@code ops-viewer}). The
 *       paths MI reads (a payment's status, the live quote, the file register lookup) stay as they are.</li>
 *   <li><b>Ops listener</b> ({@code mxtl.ops.port}, 8081): the only port the operations namespace may reach. It serves
 *       the ops GETs and the four-eyes operator actions, nothing else (404): MI's ledger calls (accept, claim, outcome,
 *       saga steps, webhooks, settlement ingest) are authenticated by the network alone and stay on 8080, which
 *       admits only MI.</li>
 * </ul>
 */
@Component
@Order(Ordered.HIGHEST_PRECEDENCE + 10)
public class OpsAccess extends OncePerRequestFilter {

    /** GETs MI makes (no operator behind them): never need a read token. */
    static final List<Pattern> MI_READS = List.of(
            Pattern.compile("^/v1/transactions/[^/]+$"),
            Pattern.compile("^/v1/quotes/live$"),
            Pattern.compile("^/v1/settlement-files/known$"));

    /** Operations reads: a read token on every port. */
    static final List<Pattern> OPS_READS = List.of(
            Pattern.compile("^/v1/recon/breaks(/[^/]+)?$"),
            Pattern.compile("^/v1/dr/lost-window(/[^/]+)?$"),
            Pattern.compile("^/v1/dr/site$"),
            Pattern.compile("^/v1/cpr/windows$"),
            Pattern.compile("^/v1/sagas(/by-payment)?(/[^/]+)?$"),
            Pattern.compile("^/v1/settlement-files$"));

    /** Four-eyes operator actions (each checks its own operator and approver tokens): allowed on the ops port. */
    static final List<Pattern> OPS_ACTIONS = List.of(
            Pattern.compile("^/v1/recon/breaks/[^/]+/(acknowledge|bank-query|bank-answer|propose|approve|reject|write-off|write-off/approve)$"),
            Pattern.compile("^/v1/transactions/[^/]+/reversal-(request|refusal|confirmation)$"),
            Pattern.compile("^/v1/sagas/[^/]+/(refund-release|resolve)$"),
            Pattern.compile("^/v1/settlement-files/[^/]+/revalidate$"),
            Pattern.compile("^/v1/dr/lost-window$"),
            Pattern.compile("^/v1/dr/lost-window/[^/]+/(present|absent|recreate)$"),
            Pattern.compile("^/v1/dr/site/(declare|epoch|full-mode|resume)$"),
            Pattern.compile("^/v1/cpr/windows$"),
            Pattern.compile("^/v1/cpr/windows/[^/]+/(cancel|shorten)$"),
            Pattern.compile("^/v1/webhooks/[^/]+/redeliver$"));

    private final ApprovalVerifier approvals;
    private final int opsPort;

    public OpsAccess(ApprovalVerifier approvals, @Value("${mxtl.ops.port:8081}") int opsPort) {
        this.approvals = approvals;
        this.opsPort = opsPort;
    }

    static boolean matches(List<Pattern> ps, String path) {
        for (Pattern p : ps) if (p.matcher(path).matches()) return true;
        return false;
    }

    static boolean opsRead(String method, String path) {
        return "GET".equals(method) && !matches(MI_READS, path) && matches(OPS_READS, path);
    }

    @Override
    protected void doFilterInternal(HttpServletRequest req, HttpServletResponse res, FilterChain chain)
            throws ServletException, IOException {
        // the container's decoded, normalised path (not the raw URI): "//", "%2F" or "/./" cannot dodge a pattern
        String path = req.getServletPath() + (req.getPathInfo() == null ? "" : req.getPathInfo());
        String method = req.getMethod();
        boolean read = opsRead(method, path);
        if (opsPort > 0 && req.getLocalPort() == opsPort
                && !(read || ("POST".equals(method) && matches(OPS_ACTIONS, path)))) {
            problem(res, 404, "not-found", "not served on the operations port");
            return;
        }
        if (read) {
            try {
                approvals.verifyRead(req.getHeader(ApprovalVerifier.OPERATOR_HEADER));
            } catch (ApprovalException e) {
                problem(res, e.status(), e.problem(), e.getMessage());
                return;
            }
        }
        chain.doFilter(req, res);
    }

    private static void problem(HttpServletResponse res, int status, String type, String detail) throws IOException {
        res.setStatus(status);
        res.setContentType("application/problem+json");
        res.getOutputStream().write(Json.problem(status, type, "Operator access refused", detail, null));
    }
}
