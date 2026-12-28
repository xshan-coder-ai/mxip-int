# Demo handbook: follow a payment from the client to the bank

One screen shows a payment travelling from a client app, through WSO2, to a bank and back. You can change the token and the request, choose one of 53 cases, and see where each one succeeds or stops. You need no technical knowledge to present it.

The companies, people and money are invented. WSO2, the ledger, RabbitMQ and PostgreSQL are real, and so is every step on the screen: it appears only when one of the apps has a record of it.

![A payment that works](handbook-images/paid.png)

## 1. The apps

| App | What it is | Start and stop it alone |
|---|---|---|
| **Orbit Pay** | The client. It gets tokens and sends requests. It does not know that a bank exists | `orbit-pay/start.sh`, `orbit-pay/stop.sh` |
| **MXIP** | The middleware: WSO2 API Manager 4.7.0, WSO2 Integrator: MI 4.6.0, a ledger, RabbitMQ and PostgreSQL | `mxip/start.sh`, `mxip/stop.sh` |
| **Northgate Bank** | Accounts beginning with `NGB` | `banks/start.sh northgate`, `banks/stop.sh northgate` |
| **Eastbridge Bank** | Accounts beginning with `EBB` | `banks/start.sh eastbridge`, `banks/stop.sh eastbridge` |
| **Cedar Valley Bank** | Accounts beginning with `CVB` | `banks/start.sh cedar`, `banks/stop.sh cedar` |

The screen is a separate small program (`screen/`). It is only a window: it holds no payment and no account. When an app is stopped, its panel says so and the others carry on.

Orbit Pay and the banks are on separate networks and cannot reach each other. Only MXIP can reach both sides.

## 2. Before the audience arrives

You need Docker with Compose v2, with about 6 GB of memory for it. The first start, and the first one after an update, also needs Java 21, Maven, make and an internet connection, because it builds the platform's images.

1. In the repository, on branch `demo/three-apps`: `cd demo/three-apps && ./start.sh`.
2. Open http://localhost:8700.
3. The first time, the page registers three clients and collects a few tokens to try. This takes about a minute, and the top line shows its progress.
4. Play **A payment that works** once. The first payment after a start is the slowest.
5. Put the browser in full screen (F11). The page fits any window and never scrolls.

`./stop.sh` stops everything and keeps clients, payments and books. `./stop.sh --clean` also removes them.

The demo and the repository's main lab (`deploy/compose`) use some of the same ports, so stop one before starting the other.

## 3. The screen

**Top:** the path of the request. A small marker moves from part to part; the key on it means that a token or a secret travels along. The box on the right shows the message itself.

- **Case** prepares the apps and plays one of the 53 cases. **Play this case** plays it again.
- **Play**, **Pause**, **Back**, **Next step** and **To the end** move through what was recorded. The request itself runs at full speed.
- Green means passed, red means refused, amber means waiting.

**Bottom:** one panel for each app.

| Panel | Tab | What you can do there |
|---|---|---|
| Orbit Pay | **Request** | Paste, type or assign a token. Change the method, address, payload and headers. Choose who is paid. Send |
| | **Get a token** | Sign in with a client id and secret, choose what to ask for, cancel a token |
| | **Payments** | The last five payments. **Read it** prepares a request for one of them |
| MXIP | **Steps** | Everything that has happened to this request so far |
| | **Token check** | The gateway's six checks, and which one failed |
| | **Clients** | Suspend a client, register a new one, make a new secret, use up a request limit |
| | **Bank link** | MXIP's own secret at the chosen bank. Take the ledger away for 8 seconds |
| Bank | (list at the top left) | Choose which bank the panel shows. It follows the payment by itself |
| | **Accounts** | Balances, the bank's decision on this request, close or open an account |
| | **Access** | Suspend MXIP, withdraw its permission, end its token, make a new secret, choose how the bank answers next |

## 4. A payment that works, step by step

This is the one to explain slowly. Press **Next step** as you talk.

| Step | What happens | You can say |
|---|---|---|
| 1 | Orbit Pay asks for a token | "It shows its client id and secret. This is the only moment the secret is used." |
| 2 | The token service returns a token | "Like a day ticket: useful for an hour, worthless afterwards." |
| 3 | Orbit Pay sends the request, token attached | "The token proves who is asking. The request key makes sure a repeat is never paid twice." |
| 4 | The gateway validates the token | "Six checks. Open **Token check** to see them." |
| 5 | The gateway forwards the request | "It adds a signed note saying who is calling, so nobody can walk around the gate." |
| 6 | The ledger records the payment | "It is written down before any money moves. A power cut cannot lose it." |
| 7 | Orbit Pay gets a tracking number | "'We have it', not 'paid'. The bank has not answered yet." |
| 8, 9 | MXIP signs in to the bank and gets a bank token | "Now MXIP is the client. It has its own id and secret at every bank." |
| 10 | MXIP sends the transfer, bank token attached | "The request arrived as JSON. The bank speaks SOAP. MXIP translates." |
| 11 | The bank authorises it and moves the money | "It checks the token, then whether MXIP may use this account, then the money." |
| 12, 13 | The bank answers, and the ledger records the result | "'Completed' is written only with the bank's receipt as proof." |
| 14, 15 | Orbit Pay asks for the result and gets it | "Same token, checked again. The answer is back in JSON." |

If MXIP still has a valid bank token, steps 8 and 9 become one: "MXIP still has a bank token, and uses it again".

## 5. Testing it yourself

**Assign a token by hand.** On **Request**, choose one under **Assign a token**, or paste any text into the token box. The line below it says what the token claims. Change one letter and send: the gateway refuses it, because the signature no longer matches.

**Change the request.** Edit the payload, the address or a header, or switch a header off. Then **Send request**. Press it twice without changing anything: the second answer is the same, and there is still one payment. **New payment** gives you a fresh reference and key.

**Choose the bank.** The beginning of the receiving account's number decides which bank is used. Choose somebody under **Pay to**, or type the number. An account that no bank claims goes to Northgate, which does not know it.

**Register a client.**

1. On MXIP's **Clients**, type a name and press **Register**. The id and the secret are shown once.
2. Press **Give it to Orbit Pay**. The id and secret appear on **Get a token**.
3. Press **Get a token**, then go to **Request** and send.

**Make a bank refuse MXIP, then repair it.**

1. On the bank's **Access**, press **Make a new secret for MXIP**.
2. In Orbit Pay, press **New payment**, then **Send request**. The payment is accepted, and waits.
3. Copy the new secret into MXIP's **Bank link** and press **Save the secret**. The waiting payment goes through by itself, and the path continues where it stopped.

![Eastbridge refuses MXIP, and the payment waits](handbook-images/bank-refuses-mxip.png)

**Stop a whole app.** In a terminal, run `banks/stop.sh eastbridge`. Its panel says that it is not running, and the other banks still pay. A payment to it is accepted and waits. Start the bank again, and the payment arrives, once.

## 6. The 53 cases

Choosing a case first puts everything back to normal, then prepares what the case needs with the same buttons you have, then sends a real request. Your own changes to the request are replaced.

**Start here**

| No. | Case | Who refuses | What Orbit Pay gets | Money moves |
|---|---|---|---|---|
| 1 | A payment that works | Nobody | 202, then COMPLETED | Once |
| 2 | Read a payment | Nobody | 200 | No |

**Asking for a token**

| No. | Case | Who refuses | What Orbit Pay gets | Money moves |
|---|---|---|---|---|
| 3 | Wrong secret | Token service | 401 `invalid_client` | No |
| 4 | Unknown client id | Token service | 401 `invalid_client` | No |
| 5 | Password sign-in, not allowed | Token service | 400 `unauthorized_client` | No |
| 6 | Sign-in type does not exist | Token service | 400 `invalid_request` | No |
| 7 | Sign-in type is missing | Token service | 400 `invalid_request` | No |
| 8 | Made-up permission | Gateway, when paying | 403, code 900910 | No |

**Tokens that end**

| No. | Case | Who refuses | What Orbit Pay gets | Money moves |
|---|---|---|---|---|
| 9 | Token ended, Orbit Pay renews it | Nobody | 202, then COMPLETED | Once |
| 10 | MXIP reuses its bank token | Nobody | 202, then COMPLETED | Once |
| 11 | Bank token ended, MXIP renews it | Nobody | 202, then COMPLETED | Once |

**Token**

| No. | Case | Who refuses | What Orbit Pay gets | Money moves |
|---|---|---|---|---|
| 12 | No token attached | Gateway | 401, code 900902 | No |
| 13 | Id and secret in place of a token | Gateway | 401, code 900902 | No |
| 14 | Made-up token | Gateway | 401, code 900901 | No |
| 15 | Token with one letter changed | Gateway | 401, code 900901 | No |
| 16 | Token has expired | Gateway | 401, code 900901 | No |
| 17 | Token was cancelled | Gateway | 401, code 900901 | No |
| 18 | Read-only token used to pay | Gateway | 403, code 900910 | No |
| 19 | Client is suspended | Gateway | 401, code 900907 | No |
| 20 | Too many requests | Gateway | 429, code 900804 | No |

**Payload and headers**

| No. | Case | Who refuses | What Orbit Pay gets | Money moves |
|---|---|---|---|---|
| 21 | No request key | Gateway or integrator | 400 | No |
| 22 | Request key has the wrong form | Gateway or integrator | 400 | No |
| 23 | Payload is not JSON | Gateway or integrator | 400 | No |
| 24 | Amount is missing | Gateway or integrator | 400 | No |
| 25 | Amount is a number, not text | Gateway or integrator | 400 | No |
| 26 | Amount is negative | Gateway or integrator | 400 | No |
| 27 | Account number is too short | Gateway or integrator | 400 | No |
| 28 | Unknown extra field | Gateway or integrator | 400 | No |
| 29 | Unknown purpose | Gateway or integrator | 400 | No |

**Payment rules**

| No. | Case | Who refuses | What Orbit Pay gets | Money moves |
|---|---|---|---|---|
| 30 | Half a dinar | Ledger | 422 `too-many-decimals` | No |
| 31 | Amount is zero | Ledger | 422 `invalid-amount` | No |
| 32 | Currency not accepted | Ledger | 422 `unsupported-currency` | No |
| 33 | Permit fee without its quote | Ledger | 422 `validation` | No |
| 34 | Same request sent twice | Nobody | 202 | Once |
| 35 | One request key for two payments | Ledger | 422 `idempotency-key-reused` | Once |
| 36 | Same reference with a new key | Ledger | 409 `duplicate-reference` | Once |
| 37 | Tracking number does not exist | Ledger | 404 `not-found` | No |
| 38 | Another client’s payment | Ledger | 404 `not-found` | No |
| 39 | Ledger is away for a moment | Nobody | 202, then COMPLETED | Once |

**Bank**

| No. | Case | Who refuses | What Orbit Pay gets | Money moves |
|---|---|---|---|---|
| 40 | Receiving account is closed | The bank | 202, then FAILED | No |
| 41 | Receiving account does not exist | The bank | 202, then FAILED | No |
| 42 | Above the bank’s limit | The bank | 202, then FAILED | No |
| 43 | Not enough money at the bank | The bank | 202, then FAILED | No |
| 44 | MXIP may not use this account | The bank | 202, then FAILED | No |
| 45 | Bank refuses MXIP’s secret | The bank’s sign-in | 202, then PENDING | No |
| 46 | Bank answers slowly | Nobody | 202, then COMPLETED | Once |
| 47 | Bank is closed | Nobody | 202, then COMPLETED | Once |
| 48 | Money moves, but the answer is lost | Nobody | 202, then COMPLETED | Once |

**Several banks**

| No. | Case | Who refuses | What Orbit Pay gets | Money moves |
|---|---|---|---|---|
| 49 | Pay an Eastbridge account | Nobody | 202, then COMPLETED | Once |
| 50 | Pay a Cedar Valley account | Nobody | 202, then COMPLETED | Once |
| 51 | One bank is closed, another still pays | Nobody | 202, then COMPLETED | Once |
| 52 | Only one bank refuses MXIP | The bank’s sign-in | 202, then PENDING | No |
| 53 | Closed account at Cedar Valley | The bank | 202, then FAILED | No |

Some words for the ones that raise questions:

- **An expired token and a renewed one** start the same way. The difference is the box **Renew an ended token by itself** on **Get a token**.
- **A client that is suspended** gets 401, not 403. That is how WSO2 API Manager answers.
- **When the bank refuses a payment**, Orbit Pay hears only `FAILED`. The reason stays with MXIP and the bank.
- **When the answer is lost**, MXIP does not send the transfer again, because that could pay twice. It asks the bank "did you move it?" instead.

![The answer was lost, so MXIP asked the bank](handbook-images/lost-answer.png)

**What is not here.** Ways of signing in where a person uses a login page (authorization code, with or without PKCE) are not part of this platform. Its clients are other companies' servers. A client that tries another way is refused, as cases 5 to 7 show.

## 7. A 15-minute running order

| Minutes | Show | Why here |
|---|---|---|
| 0 to 1 | The screen: three colours, three kinds of app | The audience learns the map first |
| 1 to 5 | **A payment that works**, with **Next step** | Slowly, using section 4 |
| 5 to 7 | **Token with one letter changed**, then **Token has expired** | Open **Token check**: a different check fails each time |
| 7 to 8 | **Read-only token used to pay** | Knowing who you are is one thing, what you may do is another |
| 8 to 9 | **Same request sent twice** | Everyone has pressed a button twice |
| 9 to 11 | **One bank is closed, another still pays** | Several banks, and trouble at one stays there |
| 11 to 13 | **Money moves, but the answer is lost** | The strongest one, so it comes near the end |
| 13 to 15 | Let the audience choose, or change the payload themselves | |

With only 5 minutes: **A payment that works**, then **Money moves, but the answer is lost**.

## 8. Questions you may get

**Is this really WSO2, or a mock-up?**
Real WSO2 API Manager and WSO2 Integrator: MI, running the integration code of the platform in this repository. Orbit Pay and the banks are small programs written for this demo.

**How does MXIP know which bank to use?**
By the beginning of the account number. The list is in `mxip/bank-routes.properties`. A bank is added by adding a group there, not by changing code.

**Do all the banks speak the same language?**
Here, yes: the same SOAP format, with separate addresses, secrets, tokens and books. A bank with another format would need its own translation in MI.

**Can the client see the bank's token?**
No. Orbit Pay's token opens only the gateway, and MXIP's token opens only that one bank. Neither is ever passed on.

**How do you know money cannot move twice?**
Three independent locks: the request key, which the ledger remembers; the ledger's lock on each payment; and the bank, which never repeats a reference it already knows.

**What if MXIP stops halfway?**
The payment is written down before anything else happens. After a restart, the ledger puts waiting payments back in line, and settles unclear ones by asking the bank.

**Is it fast?**
Do not quote a figure from this demo. It runs one payment at a time on one computer.

## 9. If something goes wrong

| You see | Do this |
|---|---|
| "… is not running" on a panel | Run the start script that the panel names |
| "Not ready yet: …" in the top line | Wait. It tries again every few seconds. If it stays, look at `docker logs demo-screen-screen-1` |
| A case says that something is not running | Every case needs Orbit Pay, MXIP and its own bank. Start the missing one |
| The path stops and the number ends with "…" | The request is still running. A closed bank or a lost answer takes 10 to 40 seconds |
| "No clear answer" on **A payment that works**, and the bank stays idle | The integrator is from an older version of the demo. Get the latest version of this branch and run `mxip/start.sh`, which builds it again |
| "The limit was not reached" | Play the case again. The limit counts within one minute |
| `mxip/start.sh` says a port is already in use | Stop the main lab: `make down` in the repository's root folder |
| `mxip/start.sh` gives up waiting | Run the command it prints to see the log. The usual cause is too little memory for Docker |
| Nothing helps | `./stop.sh --clean && ./start.sh`, which starts from zero |

## 10. What is simpler here than in production

| In this demo | In production |
|---|---|
| Clients prove who they are with an id and secret | Also with their own certificate (mutual TLS) |
| Anyone at this computer can press every button, and tokens and secrets are visible | Every operator signs in, and nobody sees a secret |
| MXIP's first secret at each bank is a known example | Secrets come from a vault |
| Plain connections between MXIP and the banks | Encrypted connections with certificates |
| Orbit Pay trusts the gateway's certificate from the first call on | The certificate comes from a public authority |
| One copy of each part, on one computer | Several copies on Kubernetes, with a standby site |
| Nobody compares MXIP's records with the banks' files at the end of the day | Part of the platform for the first bank. Further banks would need their own file |

## 11. Where to find things

| To change | Look in |
|---|---|
| The cases and what each must give | `screen/cases.py` |
| The words of a step | `screen/story.py` |
| The page | `screen/web/index.html` (layout), `screen/web/app.js` (behaviour) |
| Banks, accounts and balances | `banks/bank.py`, `banks/*.env` |
| Which account goes to which bank | `mxip/bank-routes.properties` |
| How clients are registered | `mxip/console/desk.py`, `mxip/gateway-setup/setup_gateway.py` |
| How MXIP signs in to a bank | `integration/mi-extensions/src/main/java/io/meridian/mi/bank/`, `integration/mi/…/sequences/NgbSubmitSeq.xml` |
| How the ledger works | `services/mxtl-ledger/` and `docs/ARCHITECTURE.md` |

**Checks**

| Command | What it does |
|---|---|
| `python3 -m unittest discover -s tests -p 'test_*.py'` | Rules of each app, without Docker |
| `python3 tests/local_demo.py` | The whole page without Docker, with a stand-in for MXIP. For working on the page, not for presenting |
| `python3 tests/run_cases.py` | Plays all 53 cases on the running page in a browser, and checks each ending, how often money moved, and that nothing overflows |
| `python3 tests/check_alone.py` | Stops and starts every app alone, while the others work |
| `python3 tests/measure_bank_wait.py` | Measures how long MXIP waits for a silent bank |

GitHub runs all of them on every push that touches the demo (`.github/workflows/demo-three-apps.yml`).

*The pictures were taken with the stand-in for MXIP (`tests/local_demo.py`). The layout is the same; ids and tokens look different with the real WSO2.*
