# MXIP — production-grade integration platform on WSO2

Reference implementation of an enterprise integration platform on **WSO2 API Manager 4.7.0** and **WSO2 Integrator: MI 4.6.0**, with a **Java 21 / Spring Boot** system-of-record service, **PostgreSQL 18**, **RabbitMQ 4** quorum queues, **Kubernetes**, **OpenTelemetry** and a signed-image CI/CD pipeline.

Its first integration is the hardest kind: partner payments to a bank, where a timeout must never become a duplicate debit or a false failure.

> Fictional case study (Meridian Exchange, Orbit Pay, Northgate Bank). Not a description of any real organisation.

| Read | For |
|---|---|
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Zones, responsibilities, payment sequences, state machine, deployment, security, observability |
| [docs/DECISIONS.md](docs/DECISIONS.md) | Stack choices and why (language, framework, broker, secrets) |
| [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md) | Setup, commands, NGB mock behaviours |
| [docs/KNOWN_ISSUES.md](docs/KNOWN_ISSUES.md) | What is verified, what is not, gaps, roadmap |

**To see it working:** [demo/three-tier](demo/three-tier/README.md) shows one payment travelling through a client app, WSO2 and its services, and a bank, one step at a time ([presenter's handbook](demo/three-tier/HANDBOOK.md)).

```bash
make test && make lint && make build && make up
```
