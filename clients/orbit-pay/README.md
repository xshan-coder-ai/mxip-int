# Orbit Pay: the client app

A fictional payment company's own app: it pays people, shops and permit fees through MXIP. It is hosted on its own.
It shares no network, file, database or secret with the MXIP stack; the two meet only over HTTPS.

```
browser ──https──> your reverse proxy ──> Orbit Pay ──https──> MXIP gateway and token service
                                   MXIP ──https──> Orbit Pay  /orbit-pay/webhooks
```

| Screen | What it does |
|---|---|
| Pay | A payment or a permit fee, step by step in plain words; "make something go wrong"; the raw message, editable |
| Payments | Every payment this app sent, its tracking number and bank receipt; ask MXIP; send an unanswered one again |
| Connection | Client id, the token in use, a new token, a typed one; the signed news MXIP sent |

## Next to the local lab

`scripts/e2e/run.sh`, then `make client`. It registers the app, starts it, and prints its address and password. Repeat it
after each `run.sh`, which makes a new API Manager. On Linux and Docker Desktop.

## Hosting it

1. **Choose its address**, for example `https://pay.example`, and put a reverse proxy with a certificate in front. The app
   itself speaks plain HTTP on port 8096, on this computer only (`ORBIT_BIND`, `ORBIT_PORT`).
2. **MXIP registers it:** `WEBHOOK_URL=https://pay.example/orbit-pay/webhooks scripts/partners/register-orbit-pay.sh`. That
   gives the client id and secret, and the webhook address to add to the ledger's settings.
3. **Settings:** `cp .env.example .env` and fill it in. A missing or unsafe setting stops the start with a clear message.
4. **Start:** `docker compose up -d --build`. The image is built from the repository root, because MXIP's own signature
   check (`mocks/orbitpay/orbitpay_mock.py`) goes in unchanged.

MXIP must be able to reach the webhook address, and the app must reach MXIP's gateway and token service. Outside the local
lab MXIP also asks for a client certificate (`CLIENT_CERT`, `CLIENT_KEY`) and checks permissions (`SCOPES`).

**A lab through a tunnel:** expose the gateway (8243) and only the paths `/oauth2/token` and `/oauth2/revoke` of 9443. Never
expose the rest of 9443: the lab's administrator is `admin`/`admin`.

## What it guarantees

- The client secret, the webhook key and whole tokens never reach the browser.
- A payment and its request key are on disk before anything is sent. After no answer, a 503 or a restart, it is sent again
  with the same key and the same words, so it can never be paid twice. A refusal at the door (401, 403, 429) does not settle a
  payment whose first try may have arrived.
- A webhook counts only with a genuine, fresh signature. Repeated and older ones change nothing.
- Everything except the page's own files, `/health` and the webhook needs signing in. Ten wrong passwords in a minute
  close the door for a minute, for everybody.

## Limits

- One password for everybody, and one process: sessions and the token live in memory, payments in one SQLite file (`/data`).
- `WEBHOOK_RECEIPTS=on` shows every webhook call without signing in, for the payment-invariant checker. Lab and CI only.
- Payees are fixed in `server.py`; the bank simulator accepts any account.

## Tests

`python3 -m unittest discover -s clients/orbit-pay -p 'test_*.py'` needs no network. `scripts/e2e/orbit-pay.sh --check` plays
ten situations against the lab, through this app's own address (CI runs it).
Fonts: `web/FONT-LICENSES.txt`.
