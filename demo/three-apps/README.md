# Three-tier demo: client app, WSO2 and services, bank

One payment, followed step by step through three separate tiers. You can also register a new client on screen and test its id, secret and tokens in 30 situations, sunny and rainy. All money and names are pretend.

| Folder | Tier | Screen |
|---|---|---|
| `1-client-app/` | Orbit Pay, a wallet app | http://localhost:8701 |
| `2-middle-tier/` | WSO2 API Manager 4.7.0, WSO2 Integrator: MI 4.6.0, ledger, RabbitMQ, signing service | http://localhost:8702 |
| `3-bank-tier/` | Northgate Bank, a small core bank with its own books | http://localhost:8703 |
| `stage/` | The presenter's screen (not a tier) | http://localhost:8700 |

```bash
./start.sh      # then open http://localhost:8700
./stop.sh       # stops it and removes its data
```

Needs Docker with Compose v2, plus Java 21 and Maven for the first start (it builds the platform's images).

**Presenting it: read [HANDBOOK.md](HANDBOOK.md).**

Checks: `python3 -m unittest discover -s tests -p 'test_*.py'` (no Docker) and, with the demo running, `python3 tests/check_demo.py`
(every situation and the tier separation). CI runs both on real WSO2 images: `.github/workflows/demo-three-tier.yml`.
