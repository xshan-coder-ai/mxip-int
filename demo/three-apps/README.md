# Demo: follow a payment from the client to the bank

One screen over separately running apps. Send a payment with any token and any payload, or choose one of 53 cases, and watch where it goes. All money and names are invented; WSO2 is real.

| Folder | App | Alone |
|---|---|---|
| `orbit-pay/` | Orbit Pay, the client | `orbit-pay/start.sh`, `stop.sh` |
| `mxip/` | MXIP: WSO2 API Manager 4.7.0, WSO2 Integrator: MI 4.6.0, ledger, RabbitMQ, PostgreSQL | `mxip/start.sh`, `stop.sh` |
| `banks/` | Northgate, Eastbridge and Cedar Valley Bank, each with its own books, secret and tokens | `banks/start.sh northgate`, `stop.sh northgate` |
| `screen/` | The one screen. It holds no data | `screen/start.sh`, `stop.sh` |

```bash
./start.sh           # everything, then open http://localhost:8700
./stop.sh            # stops it, and keeps clients, payments and books
./stop.sh --clean    # also removes them
```

Needs Docker with Compose v2, plus Java 21, Maven and make for the first start and the first one after an update (it builds the platform's images).

**Presenting or testing it: read [HANDBOOK.md](HANDBOOK.md).**
