package io.meridian.mxtl.webhook;

import io.meridian.mxtl.config.MxtlProperties;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import org.springframework.stereotype.Component;

/**
 * Client of the webhook signing service (services/webhook-signer). The HMAC keys live only there
 * (Vault via ESO); MXTL and MI never hold them (CH-27 §5, CH-48).
 */
@Component
public class SignerClient {

    public static class SignerUnavailableException extends RuntimeException {
        public SignerUnavailableException(String msg, Throwable cause) { super(msg, cause); }
    }

    private final HttpClient http;
    private final MxtlProperties props;

    public SignerClient(MxtlProperties props) {
        this.props = props;
        this.http = HttpClient.newBuilder().connectTimeout(props.webhooks().signerTimeout()).build();
    }

    /** Returns the X-MX-Signature header value, e.g. "v1=ab12...,v1=cd34..." during key rotation. */
    public String sign(String partner, long timestamp, byte[] body) {
        HttpRequest req = HttpRequest.newBuilder(URI.create(props.webhooks().signerUrl() + "/v1/sign"))
                .timeout(props.webhooks().signerTimeout())
                .header("X-MX-Partner", partner)
                .header("X-MX-Timestamp", Long.toString(timestamp))
                .header("Content-Type", "application/octet-stream")
                .POST(HttpRequest.BodyPublishers.ofByteArray(body))
                .build();
        try {
            HttpResponse<String> resp = http.send(req, HttpResponse.BodyHandlers.ofString());
            if (resp.statusCode() != 200 || !resp.body().startsWith("v1=")) {
                throw new SignerUnavailableException("signer answered " + resp.statusCode(), null);
            }
            return resp.body().trim();
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            throw new SignerUnavailableException("interrupted", e);
        } catch (java.io.IOException e) {
            throw new SignerUnavailableException("signer unreachable", e);
        }
    }
}
