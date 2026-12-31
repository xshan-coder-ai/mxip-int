# Authorization lab

Six ways to decide who may call an API, each proved on real servers by a call that passes and a call that is refused
with an exact code. API Manager 4.7.0, Micro Integrator 4.6.0 and OPA 1.4.2 run as local processes; no Docker needed.

```bash
export JAVA_HOME=/path/to/jdk-21
labs/authz/lab.sh up            # first time: downloads about 800 MB; then about 1 minute
labs/authz/lab.sh test          # all six, about 1.5 minutes; or one: test opa
labs/authz/lab.sh down          # stops the servers and deletes them with their keys
```

Linux x86-64 only. It uses ports 8093, 8094, 8181, 8243, 8253, 8280, 8290, 9164 and 9443, so stop the compose stack first.
The servers keep their default passwords: run it on a workstation or a CI runner, never on a shared network.

## What each case proves

| Case | Passes | Refused |
|---|---|---|
| `scope-role` | A `lab-manager` posts a transfer | A `lab-clerk` gets a token without the scope: 403, 900910 |
| `app-scope` | The settlement job uses its application scope | The reporting job asks for the same scope, gets `default`: 403, 900910 |
| `api-key` | A key on the API it was made for | The same key on another API of the same application: 403, 900908 |
| `bound-token` | A certificate-bound token with its own certificate | The same token with another registered certificate, or none: 401, 900901 |
| `opa` | A POST with `x-branch: HQ` | Another branch, or no header: 403, 902012 |
| `mi-jwt` | A token with `orders:write` on Micro Integrator | Missing scope 403, 900910; wrong audience, expired or no `cnf` 401, 900901; wrong `typ` 401, 900905; no token 401, 900902 |

Every refused call is also checked against the backend's own call counter: it must not have arrived. Each case has a
control call, so a broken API cannot pass for a refusal.

## What the servers do that is easy to miss

- **Application scopes** are off by default (`[apim.key_manager] enable_application_scopes_for_resident_km`). In the
  Developer Portal REST API they go in `additionalProperties.application_scopes` of the key request; the `scopes` field
  there does not set them. The client must still ask for the scope with every token request.
- **A role must exist** before a scope is bound to it (404, code 903250).
- **An API key** made on an API's API Keys page works only after it is linked to an application subscribed to
  that API (when the API requires subscriptions).
- **API Manager issues certificate-bound tokens** when `[oauth.mutualtls] client_certificate_header` is set and the token
  request carries the certificate in that header as one line of Base64, without the PEM markers. Presenting the
  certificate in the TLS handshake of the token request alone did not bind the token.
- **A new client certificate** waits for two timers, each 10 minutes by default:
  `[transport.passthru_https.listener] ssl_profile_interval` (ms) and `[apim.certificate_reloader] period` (s). Until
  both have fired the connection is dropped or the call gets 401, 900901.
- **OPA** receives the method, path, caller and headers, not the body. Header names keep the case the client sent, so a
  rule has to compare them in lower case.
- **Micro Integrator's JWT handler** is `OAuth2AuthorizationHandler`. It takes the scopes from the OpenAPI definition
  shipped as `<API name>_swagger` metadata in the Carbon application (`car.py`). With no definition it accepts any valid
  token without a scope check; the `publishSwagger` attribute alone did not load one.
- **Micro Integrator hides the code:** the caller gets the status, `WWW-Authenticate` and no error body. The lab adds
  `X-Lab-Error-Code` with a small handler (`mi/errorcode`) to assert the exact code. Do not use it in production.

## Files

| File | Purpose |
|---|---|
| `lab.sh` | Up, test, logs, down; downloads are pinned by SHA-256 |
| `cases.py`, `am.py` | The six cases; client for the API Manager REST APIs |
| `configure.py` | The settings that differ from the shipped `deployment.toml` files |
| `services.py` | Stand-in backend with a call counter, and the identity provider's key endpoint |
| `opa/`, `mi/`, `car.py` | OPA rule; Micro Integrator APIs and their packaging |
