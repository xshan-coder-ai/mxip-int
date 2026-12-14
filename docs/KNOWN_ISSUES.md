# Known issues, unverified items and roadmap

## Verification status (updated 2026-12-14, M1 pass 1)

Build sandbox limits: Maven Central, WSO2 Nexus and Docker Hub are blocked, and there is no Docker
daemon. Dependency coordinates and runtime behaviour were therefore verified **against upstream
source code at the pinned tags** (read from GitHub), not by building.

| Area | Verified | How | Still to verify |
|---|---|---|---|
| MXTL domain rules | 11/11 tests pass | JDK 21 | — |
| MI JWT verifier | 3/3 tests pass at `--release 17` | JDK 21 | — |
| Spring Boot 4.2.0 starters | `webmvc`, `validation`, `jdbc`, `flyway`, `actuator`, `opentelemetry`, `rabbitmq`, `test` exist; Flyway PG module and Testcontainers 2.0.5 managed by the BOM | spring-boot v4.2.0 source | `mvn verify` |
| Spring AMQP 4.2.0 | `CorrelationData.getFuture()`, `getReturned()`, `Confirm` is a record with `ack()` | spring-amqp v4.2.0 source | — |
| Testcontainers 2.0.5 | `org.testcontainers.postgresql.PostgreSQLContainer`, `org.testcontainers.rabbitmq.RabbitMQContainer`, `(String)` constructors; artifacts `testcontainers-postgresql/-rabbitmq/-junit-jupiter`; `@ServiceConnection` supports both | testcontainers-java 2.0.5 + spring-boot source | IT run |
| Config properties | `spring.jackson.property-naming-strategy`, `spring.rabbitmq.*` (publisher confirm type, template mandatory), `management.opentelemetry.tracing.export.otlp.endpoint` | Boot 4.2.0 `@ConfigurationProperties` | — |
| MI build | CAR plugin 5.4.21, project layout and pom match the MI for VS Code template | wso2/mi-vscode source | `mvn package` |
| MI extension deps | Synapse 4.1.0-wso2v48, Axis2 1.6.1-wso2v127; `AbstractHandler`, `JsonUtil.getNewJsonPayload(ctx, String, boolean, boolean)`, `Axis2Sender` exist; handler properties set via setters and `addProperty` | wso2/micro-integrator v4.6.0 pom, wso2/wso2-synapse v4.1.0-wso2v48 | `mvn verify` |
| RabbitMQ inbound | All parameter names exist; `autodeclare=false` honoured; `SET_ROLLBACK_ONLY` → reject without requeue (DLX); past `max.dead.lettered.count` → publish to error exchange, else **discard** | MI v4.6.0 `RabbitMQConsumer`, wso2-axis2-transports v2.0.0-wso2v87 | Runtime |
| Parameter injection | `$SYSTEM:X` resolves env var `X`; address endpoints resolve it; `get-property('system'|'env', …)` scopes exist | Synapse `ResolverFactory`, `AddressEndpointFactory`, `XMLConfigConstants` | Runtime |
| HTTP endpoint templates | Only the first variable gets reserved (`{+}`) expansion automatically | Synapse `HTTPEndpoint` | Runtime |
| Contract, manifests | Spectral clean; YAML/XML well-formed; architecture lint passes | local | `helm lint`, `kubeconform` (CI) |
| Not run at all | `make test`, CAR and image builds, `docker compose up`, `apictl import`, `make smoke` | — | Needs CI (push) or a Docker host |

## Defects fixed in M1 pass 1

1. **RabbitMQ starter:** since Boot 4, `spring-boot-starter-amqp` is generic AMQP 1.0 with no `RabbitTemplate` or publisher confirms. Changed to `spring-boot-starter-rabbitmq`. Boot raised from 4.0.1 to 4.2.0.
2. **IT Flyway credentials:** `${spring.datasource.username}` resolved to `mxtl_app` (absent in the container) under `@ServiceConnection`. Removed; Flyway uses the container's connection details. Empty `spring.flyway.user/password` defaults removed from `application.yaml`.
3. **IT pool vs threads:** 24 threads against a 20-connection pool could turn pool waits into failures. Reduced to 16.
4. **Ledger command URLs:** `{uri.var.ledger_base}{uri.var.ledger_path}` would percent-encode `/` and `?` in the path (claim, outcome, lease, inquiry-result). Now `{+…}{+…}`.
5. **Poison messages discarded:** without an error exchange, MI acks and drops messages past the dead-letter limit. Added `rabbitmq.message.error.exchange.name=mx.error` (→ `mx-parked`, alerted).
6. **Version placeholders:** CAR plugin 5.4.21, Synapse 4.1.0-wso2v48, Axis2 1.6.1-wso2v127; MI pom aligned with the generated template; extension compiled for Java 17.
7. **MI Dockerfile:** uses the base image's `WSO2_SERVER_HOME` instead of a hard-coded path.

No payment rule changed (D-011, D-015, D-016, D-021 untouched).

## Open items

- Flyway: Boot 4.2 manages Flyway 12.11; the migration images still use `flyway/flyway:11-alpine`. Plain SQL works on both; align after confirming the 12.x image tag.
- `deploy/compose/mi/deployment.local.toml` mounts at `/home/wso2carbon/wso2mi-4.6.0/conf` (layout per the product's Docker distribution; confirm on the image).
- Local end-to-end needs APIM's backend JWT enabled, the gateway cert exported for MI, and a local API variant without `mutualssl` (DEVELOPMENT.md). Not yet scripted.

## Gaps (not implemented in v0.1)

1. Webhook delivery (signing service + MI flow); queue and event exist.
2. CPR permit-fee saga.
3. Settlement and reconciliation (SFTP file, SETTLED / RECON_EXCEPTION).
4. Reversals.
5. APIM Kubernetes values (Pattern 3) via `wso2/helm-apim`.
6. DR (D-CH33-1/2/3).
7. Payment-invariant oracle job (TBL-CH57-05).
8. Outbox relay confirms one message at a time.
9. Per-partner decimal profiles (D-CH35-1).

## Roadmap

| Milestone | Content | Exit criteria |
|---|---|---|
| M1 Build green | CI green on GitHub; compose stack up; API imported; smoke passes | All four |
| M2 LAB-3 parity | Toxiproxy faults; Case A/B/C drills; oracle job | Zero oracle breaks over 1,000 faulted runs |
| M3 Webhooks | Signing service, MI webhook flow | T27 set |
| M4 APIM on Kubernetes | Pattern 3 values, Key Manager, partner mTLS | Staging token/quota/mTLS tests |
| M5 CPR + reconciliation | Saga, settlement import | LAB-4/LAB-5 |
