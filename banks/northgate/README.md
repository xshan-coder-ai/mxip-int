# Northgate Bank: the bank

A fictional bank, hosted on its own. It has its own image, settings, data and staff sign-in, and shares no network, file or
database with MXIP or Orbit Pay. MXIP reaches it only over HTTPS.

```
MXIP ──https──> :8447  /oauth2/token, /CoreBank/TransferService      nothing else is there
staff ─browser─> :8097  transfers, accounts, MXIP's access           behind a password
```

| Screen | What it does |
|---|---|
| Transfers | Each transfer MXIP asked for, the seven questions the bank asked, the money that moved, the raw message |
| Accounts | Balances, "the books balance", close or open an account |
| MXIP's access | Suspend MXIP, withdraw its right to pay, end its token, make a new secret; who knocked; the demo's next transfer |

The accounts, checks and double entry are `demo/three-apps/banks/bank.py`, copied into the image unchanged.

## Next to the local lab

`make mxip`, then `make bank`. It starts the bank with a fresh lab certificate, makes MXIP trust exactly that certificate, and
moves MXIP from the bank simulator to this bank. Do it before making payments, and again after each `make mxip`.

After "Make new" (secret): `scripts/e2e/northgate.sh --new-secret` and paste it. Until then MXIP's payments wait.

## Hosting it

1. **Certificate:** put `bank.pem` and `bank.key` for the bank's host name in `certs/`, or set `BEHIND_PROXY=yes` and let a
   reverse proxy do the HTTPS for both ports. The staff's page speaks plain HTTP on this computer only.
2. **Settings:** `cp .env.example .env` and fill it in. A missing or unsafe setting stops the start with a clear message.
3. **Start:** `docker compose up -d --build`. `NORTHGATE_PARTNER_BIND=0.0.0.0` opens MXIP's entrance to other computers; keep
   the staff's page private.
4. **MXIP:** Helm values `mi.ngbCoreBankUrl`, `mi.ngbCoreBankInquiryUrl` and `mi.ngbSignIn`, and the bank's certificate or its
   issuer in MI's trust list.

## What it guarantees

- Without a valid token the answer is 401, and nothing is booked. Strangers leave no transfer in the list.
- The same reference is paid once; asked again, the bank gives its first receipt.
- Secrets are stored as hashes. A new one is shown once and stops the old one and its token at once.
- "Close the bank" refuses new tokens with 503 for a minute. MXIP then knows that nothing was sent, and its payments wait.

## Limits

- One staff password, one process, one SQLite file (`/data`). IQD only.
- No settlement files: payments stay COMPLETED at MXIP and do not become SETTLED. The bank simulator covers that part.

## Tests

`python3 -m unittest discover -s banks/northgate -p 'test_*.py'` needs no network (it needs `openssl`).
`scripts/e2e/northgate.sh --check` plays 12 situations on the three running apps (workflow `three-layers`).
Fonts: `web/FONT-LICENSES.txt`.
