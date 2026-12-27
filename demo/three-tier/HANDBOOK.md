# Three-tier demo handbook

How to run and present the demo in which one payment travels from a client app, through WSO2 and its services, to a bank and back. You need no technical knowledge to present it. The technical proof is always on screen for anyone who asks.

Everything is pretend: Orbit Pay, Northgate Bank, Layla and the money. WSO2, the ledger service, RabbitMQ and PostgreSQL are real.

![The presenter's screen before a situation is chosen](handbook-images/start.png)

## 1. The three tiers

| Tier | In one sentence | What it is made of | Folder | Its own screen |
|---|---|---|---|---|
| 1. Client app | What the customer sees | Orbit Pay, a small Python web app | `1-client-app/` | http://localhost:8701 |
| 2. WSO2 and services | Checks, remembers and translates | WSO2 API Manager 4.7.0, WSO2 Integrator: MI 4.6.0, ledger (Java, Spring Boot, PostgreSQL), RabbitMQ, signing service (Java) | `2-middle-tier/` | http://localhost:8702 |
| 3. Bank | Where the money is | Northgate Bank, a small Python core bank with accounts and double-entry books | `3-bank-tier/` | http://localhost:8703 |

The tiers are separate programs on separate networks. The client app and the bank cannot reach each other at all; the automated check tries it from inside both. Tier 2 uses the platform's own code from `integration/`, `services/` and `apim/`. Only its wiring is new.

The presenter's screen, http://localhost:8700, is not a tier. It presses the buttons and reads each tier's own records.

**Who does what in the middle tier**

| Part | Call it | Its job |
|---|---|---|
| WSO2 API Manager | The front gate | Checks the app's pass and signs a note saying who is calling |
| WSO2 Integrator: MI | The translator | Checks the form, speaks JSON to the app and SOAP to the bank |
| Ledger service | The memory | Writes down every payment and every change before anything else happens |
| RabbitMQ | The waiting line | Holds payments while the bank is busy or closed |
| Signing service | The seal | Signs results, so the app knows they are genuine |

## 2. Before the audience arrives

You need Docker with Compose v2 and about 6 GB of memory for it. The first start also needs Java 21 and Maven, and an internet connection.

1. In the repository, on branch `demo/three-tier`: `cd demo/three-tier && ./start.sh`. In the automated run on GitHub, the first start took about 3 minutes, including the builds. A slower connection or laptop takes longer.
2. Open http://localhost:8700. The three dots at the top right must be green.
3. Play **A normal payment** once. The first payment after a start is the slowest, so get it out of the way.
4. Press **Start fresh for a new audience**. The wallet and the bank's books go back to the beginning. The ledger keeps its history, because it never deletes.
5. Put the browser in full screen (F11).

The demo and the repository's main lab (`deploy/compose`) use some of the same ports, so stop one before starting the other.

To show the tiers arriving one at a time, start them separately: `./start.sh bank`, `./start.sh middle`, `./start.sh client`, `./start.sh stage`.

## 3. Using the presenter's screen

- Choose one of the **Six ready stories**. The payment runs at once, at full speed. A normal one takes about a second, which is too fast to follow.
- Press **Next step** (or the right arrow key). Each press shows one recorded step: the numbered stop on the route, what happened, why it matters, and on the right the real record that proves it.
- **Back** (left arrow) returns. Click any numbered stop to jump to it. **Play by itself** moves on every five seconds.
- When a step has not happened yet, the screen says so and waits. Nothing is faked.
- The last screen checks the ending in the records of all three tiers.

Amber stops mean "waiting or not certain yet". Red stops mean "no".

## 4. A normal payment, step by step

This is the one to explain slowly. The other five are variations of it.

| Step | Tier | What happens | You can say | The proof on screen |
|---|---|---|---|---|
| 1 | Client | Layla presses "Pay" | "The app sets the money aside. It is on hold, not gone." | What the app saved |
| 2 | Client | The app gets a pass | "Like a visitor badge: it proves who you are, and it expires." | The pass, shortened (OAuth 2.0 access token) |
| 3 | Middle | The front gate checks the pass | "Every app comes through this one door." | MI's log line, with the caller's id from the gate's signed note |
| 4 | Middle | The integrator checks the form | "Mistakes are caught here, before they cost anyone money." | MI's log line with the ledger's answer |
| 5 | Middle | The ledger writes the payment down | "It is on record before anything else happens. A power cut cannot lose it." | Journal entry `ACCEPTED` |
| 6 | Client | The app gets a tracking number | "It says 'we have it', not 'paid'. The app never promises too early." | The JSON sent, and the answer `202 PENDING` |
| 7 | Middle | The payment joins the waiting line | "If the bank is busy, the line simply holds." | The message in RabbitMQ |
| 8 | Middle | The integrator translates and sends | "The app speaks JSON, the bank speaks SOAP. Neither has to change." | Journal entry `ATTEMPT_STARTED`, and the payment as JSON |
| 9 | Bank | The request reaches the bank | "Same payment, different language. The bank never sees the app." | The SOAP message |
| 10 | Bank | The bank moves the money | "Out of one account and into the other, in one action." | The two book entries and the receipt |
| 11 | Middle | The ledger records the bank's "yes" | "'Completed' is only written with the bank's receipt as proof." | Journal entry `OUTCOME_COMPLETED` |
| 12 | Middle | The result is sealed and sent | "Like a wax seal on a letter." | The result message and its delivery |
| 13 | Client | Layla sees "Paid" | "She hears it only once it is certain." | The message and its checked signature |

![Step 8: the integrator translates and sends](handbook-images/translate.png)

![The end of a normal payment, checked in all three tiers](handbook-images/normal-result.png)

Step 6 comes back up to the client in the middle of the route. Point at it: the customer has her answer while the bank has not been asked yet.

## 5. The six situations

### A normal payment
- **Say first:** "Let us follow 250,000 dinars from Layla's phone to Karim's account."
- **Notice:** the line goes down to the bank and back up.
- **Ending:** the money moved once, and all three tiers agree.

### The bank says no
- **Say first:** "Layla pays a shop whose account is closed."
- **Notice:** step 10 is red, with a reason. In the app, her money is back.
- **The point:** a clear "no" is a proper answer. The reason travels all the way back.

### Pressed twice
- **Say first:** "Who has never pressed a button twice?"
- **Notice:** the second press gets the same tracking number, and the bank receives one request.
- **The point:** each payment carries a request key. The same key can never become a second payment.

### The bank is closed (about 40 seconds)
- **Say first:** "Now I close the bank. Really: its port is shut, so nobody can connect."
- **While it waits:** open the bank's screen, which shows "Closed". It opens again after 12 seconds.
- **Notice:** the count of failed tries grows, then the payment goes through by itself.
- **The point:** Layla paid once and did nothing else. In the test run this took 21 seconds and 4 failed tries.

![The bank is closed and the payment waits](handbook-images/waiting.png)

### The bank answers too late (about 70 seconds)
- **Say first:** "This is the hard one, and the reason systems like this exist. The bank moves the money, but its answer gets lost."
- **While it waits (about 11 seconds):** ask the audience, "Should we send it again? Should we tell her it failed?" Both are wrong. The first may charge her twice. The second may be a lie.
- **Notice:** the ledger writes "unknown". Later the integrator asks the bank, "did you move it?", and the bank looks in its books.
- **The point:** the system never guesses. The whole story takes less than a minute, because the integrator asks the bank in 30-second rounds. The money moved once.

![No answer in time, so the ledger writes "unknown"](handbook-images/unknown.png)

### A stranger knocks
- **Say first:** "The gate's address is public. What if somebody without a pass tries?"
- **Notice:** the route stops at step 2. The last screen confirms that the ledger has no record and the bank received nothing.
- **The point:** the services behind the gate are never troubled by strangers.

![A request without a pass stops at the front gate](handbook-images/stranger.png)

## 6. Register a client and test every case

On the start screen, choose **Register and use a client**. Here a new client gets its own id and secret, uses them to get a token, and uses the token to pay. Every step is real and shown on the same route as before.

![A client has just been registered](handbook-images/client-registered.png)

### The sunny day, from registration to the final answer

| Step | What to do or look at | What happens | The proof on screen |
|---|---|---|---|
| 1. Register | Fill in name, contact person and email. Choose **Send payments and read them** and **As many as it needs**. Press **Register client** | The desk checks the details. API Manager creates the client, signs it up for the Payments API and issues an id and a secret | The details, the checks, and the calls to API Manager |
| 2. Keep the secret | Press **Next step** to the end, then **Choose another** | The secret is shown once and filled in for you. The desk keeps no copy | The secret, on this page only |
| 3. Send | Choose **Pay with a token** | The rest runs by itself. Reveal it with **Next step** | |
| 4. Id and secret are checked | "The gate knows the client and issues a token" | API Manager compares id and secret, and issues a token for one hour | The answer `200`, and what is written inside the token: client, permissions, expiry |
| 5. The token is attached | "The client attaches the token and sends the payment" | The request goes out as JSON, with the token and a request key | The request, with the token shortened |
| 6. The token is verified | "The front gate checks the app's pass" | The gate checks that the token is genuine, not expired, not cancelled, that the client is switched on and within its limit, and that the token carries `payments:write`. It also compares the form with the API's contract | MI's log line, with the client id from the gate's signed note |
| 7. The request is forwarded | "The integrator checks the form", then "The ledger writes the payment down" | MI checks the gate's note and the form. The ledger records the payment. The client gets a tracking number: `202 PENDING` | Log line, journal entry, and the answer |
| 8. The request is translated | "The integrator translates and sends" | MI turns the JSON into the bank's SOAP and calls the bank | The JSON here, the SOAP message in the bank's step |
| 9. The bank answers | "The bank moves the money", then "The ledger records the bank's 'yes'" | The middle tier waits for the bank, reads its SOAP answer, records it, and translates it back | The SOAP answer, and the line "from the bank / for the client" |
| 10. The final answer | "The client gets the final answer: paid" | The client asks with its tracking number and the same token. The gate checks the token again, and the ledger answers in JSON | The final JSON, with the bank's receipt |

![The gate issues a token, and shows what is written inside it](handbook-images/client-token.png)

![The final answer, in JSON](handbook-images/client-answer.png)

Why two answers? The client gets "we have it" at once and the final answer a moment later. It never has to hold the line while the bank works. The result also arrives by itself as a sealed message, so there are two ways to learn it.

### Rainy days at registration

| Try this | What must happen |
|---|---|
| A name with fewer than 3 letters, or with signs like `<` | Red text under the name. Nothing is created |
| No contact person | Red text under that field |
| An email without `@` | Red text under that field |
| The same name twice, also in capitals | "A client with this name is already registered." |

### Every other case

Choose a case in part 3 of the screen. The last screen says whether it ended as it must. All cases use the id and secret in part 2.

**Everything works**

| Choose | What you see | Answer to the client | Money moved |
|---|---|---|---|
| Pay with a token | The sunny day above | 202, then COMPLETED | Once |
| The bank takes 5 seconds | The client asks, hears "not yet", and asks again | 202, PENDING, then COMPLETED | Once |
| The request is sent twice | Both requests get the same tracking number | 202 twice, then COMPLETED | Once |
| The token expires and is renewed | Refused, then a new token, then paid | 401, then 202, then COMPLETED | Once |

**Getting a token (OAuth 2.0)**

| Choose | Why the gate refuses | Answer to the client |
|---|---|---|
| Just get a token | It does not. Look at what is written inside | 200 |
| Wrong secret | The id is right, the secret is not | 401 `invalid_client` |
| Unknown client id | Nobody registered it. The answer is the same as for a wrong secret, so a stranger cannot find out which ids exist | 401 `invalid_client` |
| A way that is not allowed | The client offers a user's password. It may only use its own id and secret | 400 `unauthorized_client` |
| A way that does not exist | The gate has never heard of it | 400 `invalid_request` |
| An incomplete question | The way to get a token is missing | 400 `invalid_request` |
| A made-up permission | The gate does issue a token, and writes the made-up permission into it. It opens nothing: the payment gets 403 | 200, then 403 |

**At the front gate**

| Choose | Why the gate refuses | Answer to the client |
|---|---|---|
| No token | There is none | 401, code 900902 |
| The secret instead of a token | The gate wants a token here | 401, code 900902 |
| A changed token | One letter of its signature is different | 401, code 900901 |
| An expired token | The desk gives the client a token for 6 seconds, and the client uses it after that | 401, code 900901 |
| A cancelled token | The client cancelled it (`/oauth2/revoke`) | 401, code 900901 |
| The token may only read | The token is good, but lacks `payments:write` | 403, code 900910 |
| The client is switched off | The desk switched it off. It is switched on again afterwards | 401, code 900907 |
| Too many requests | More than 20 in a minute. Register a client with **20 a minute** first. It works again when the next minute starts | 429, code 900804 |
| No request key | The API's contract requires it | 400 |
| The amount is missing | The form does not match the contract | 400 |

![The token is good, but it may only read](handbook-images/client-forbidden.png)

**At the services behind the gate**

| Choose | Who refuses, and why | Answer to the client | Money moved |
|---|---|---|---|
| Half a dinar | The ledger: dinars have no decimals here. The refusal is written down | 422 `too-many-decimals` | No |
| One key for two payments | The ledger: the key belongs to another payment | 422 `idempotency-key-reused` for the second | Once, for the first |
| Somebody else's payment | The ledger: this client has no such payment. It does not say that the payment exists | 404 `not-found` | No |
| The ledger is away | MI: it cannot write the payment down, so it does not accept it. The client repeats the request with the same key | 503 `ledger-unavailable`, then 202 | Once |

**At the bank**

| Choose | What the bank does | Final answer | Money moved |
|---|---|---|---|
| The account is closed | Says no, with the reason | FAILED | No |
| The account does not exist | Says no, with the reason | FAILED | No |
| Too much money | Says no: more than 10,000,000 in one transfer | FAILED | No |
| The bank is closed | Cannot be reached for 12 seconds. The payment waits and is tried again | COMPLETED | Once |
| The bank answers too late | Moves the money, but the answer is lost. The ledger writes "unknown", and MI asks the bank later | COMPLETED | Once |

### What the desk decides holds at the gate

| Do this in the list of registered clients | Then choose **Pay with a token** |
|---|---|
| Register a client that may **Only read payments** | 403. The client asks for permission to pay, and the gate leaves it out of the token |
| **Switch off** a client. Wait a few seconds | 401, code 900907. **Switch on** makes it work again |
| **New secret** | The new secret works. Type the old one into part 2: 401 |
| **Remove** a client | 401. Its id and secret belong to nobody |

You can also type into part 2 yourself: change one letter of the secret, or make up an id.

**What is not here.** The OAuth ways in which a person signs in on a login page (authorization code, with or without PKCE) are not part of this platform. Its clients are other companies' servers, and no person signs in at the gate. A client that tries another way is refused, as "A way that is not allowed" shows.

## 7. A 15-minute running order

| Minutes | Show | Why here |
|---|---|---|
| 0 to 2 | The start screen: name the three tiers | The audience learns the map before the journey |
| 2 to 6 | A normal payment, step by step | Slowly, using the table in section 4 |
| 6 to 7 | The bank says no | Same route, different ending |
| 7 to 8 | Pressed twice | Everyone has done it |
| 8 to 10 | The bank is closed | The waiting line earns its place |
| 10 to 13 | The bank answers too late | The strongest one, so it comes near the end |
| 13 to 14 | A stranger knocks | Short and clear |
| 14 to 15 | Questions | |

With only 5 minutes: a normal payment on **Play by itself**, then the bank answers too late.

For a technical audience, start with section 6: register a client, pay with a token, then show a changed token, a token that may only read, and a switched-off client. Or open the four screens in separate tabs and pay from the client app itself. The same steps then appear on the WSO2 screen (**Show the proof** opens each record), and the message appears on the bank's screen. Two buttons there, **Close the bank** and **Make the next answer slow**, let you cause the trouble by hand. You can also show the published API in WSO2's own console: https://localhost:9443/publisher (admin / admin; the browser warns about the demo certificate).

## 8. Questions you may get

**Is this really WSO2, or a mock-up?**
Real WSO2 API Manager and WSO2 Integrator: MI, running the same integration code as the platform in this repository. The bank and the app are small programs written for this demo.

**Why not let the app call the bank directly?**
Then every app needs the bank's language, the bank's secrets, and its own answer to "what if the bank is slow?". With the middle tier, that work is done once, for every app.

**What does WSO2 do, and what do the services do?**
WSO2 guards the door and connects systems. The ledger service owns the payment's state. WSO2 keeps no payment state of its own, so any part of it can restart without losing a payment.

**What if the middle tier crashes halfway?**
The payment is written down first (step 5). After a restart, the ledger puts forgotten payments back in line, and unclear ones are settled by asking the bank. This demo does not show it; the platform's own tests cover it by stopping the ledger in the middle of a run.

**How do you know money cannot move twice?**
Three independent locks: the request key, which the ledger remembers (step 5), the ledger's lock on each payment (step 8), and the bank, which refuses to repeat a reference it already knows.

**What if somebody fakes a "Paid" message to the app?**
The app checks the seal. A message with a wrong or old signature is refused and changes nothing.

**Is it fast?**
In the test run, payments after the first took 0.3 to 0.4 seconds from "Pay" to "Paid". That is one payment at a time on a test machine, so do not quote it as a performance figure.

## 9. If something goes wrong

| You see | Do this |
|---|---|
| A red dot at the top right | Read the words beside it. "Not answering yet": wait a minute after starting. "Closed": open the bank's screen and press **Open the bank** |
| "Another payment is still running" | Wait for it to finish. A stuck one is released after three minutes |
| "Waiting for the next step to really happen" for over two minutes | Press **Choose another** and play a normal payment. If that also waits, run `./start.sh` again; it repairs what is not running |
| `start.sh` says a port is already in use | Stop the main lab: `make down` in the repository's root folder |
| `start.sh` gives up waiting | Run the command it prints to see the log. The usual cause is too little memory for Docker |
| Nothing helps | `./stop.sh && ./start.sh`, which starts from zero in a few minutes |

## 10. What is simpler here than in production

Say this openly if asked. It does not weaken the demo.

| In this demo | In production |
|---|---|
| Apps prove who they are with an id and secret | Also with their own certificate (mutual TLS) |
| Anyone at this computer can register clients, without signing in | Registration needs a sign-in, a check of the company, and an approval |
| Results for every client are delivered to one address in the client tier | Each client has its own address and its own key |
| Passwords and certificates come with the public images | Secrets come from a vault |
| One copy of each part, on one computer | Several copies on Kubernetes, with a standby site |
| Plain connections inside the computer | Encrypted connections between all zones |
| The bank is asked again after 5 seconds, then at the next 30-second round | First question after 30 seconds |
| No end-of-day comparison with the bank's file | Part of the platform, shown in the older demo console (`make demo`) |

**One finding for the technical team, now fixed.** MI was set to stop waiting for the bank after 10 seconds, but in reality it waited up to 24. MI looks for overdue calls only at intervals, every 15 seconds unless told otherwise. It now looks every second, and the measured wait is 10.1 to 10.9 seconds (decision P-019 in `docs/DECISIONS.md`).

## 11. Where to find things

| To change | Look in |
|---|---|
| Names, accounts and balances | `ACCOUNTS` in `3-bank-tier/bank.py`, `PEOPLE` in `1-client-app/app.py` |
| Situations, amounts and endings | `SCENARIOS` in `stage/stage.py` |
| The words of a step | Each tier tells its own steps: `1-client-app/app.py`, `2-middle-tier/step-viewer/viewer.py`, `3-bank-tier/bank.py` |
| How the API is published, and its permissions and limits | `2-middle-tier/gateway-setup/setup_gateway.py` |
| How a client is registered | `2-middle-tier/gateway-setup/registry.py` |
| What a registered client sends in each case | `1-client-app/console.py` |
| Cases of a registered client and how each must end | `CLIENT_SCENARIOS` in `stage/stage.py` |
| How WSO2 checks, translates and sends | `integration/mi/src/main/wso2mi/artifacts/`: `apis/PaymentsAPI.xml`, `sequences/NgbDispatchSeq.xml`, `sequences/NgbInquirySeq.xml`, `sequences/WebhookDispatchSeq.xml` |
| How the ledger works | `services/mxtl-ledger/` and `docs/ARCHITECTURE.md` |

After a change, run `python3 tests/check_demo.py` with the demo running. It plays all six situations, checks every step and its proof, and checks that the tiers are still separate. `python3 tests/check_clients.py` registers clients and plays every case of section 6. GitHub does the same on every push that touches this folder.

*The pictures show steps recorded in the automated run on real WSO2 images on 27 December 2026 (GitHub Actions run 52128215205).*
