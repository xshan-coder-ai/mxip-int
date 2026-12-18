# MXIP demo invitation (final, 2026-12-18)

Sent by email or WhatsApp with the demo console shared through ngrok (`tools/demo-console/REMOTE_DEMO.md`).
The ngrok URL below is the one used on 2026-12-18; a free URL changes when ngrok restarts, so update it before resending.
Screenshots, in order: `invitation/MXIP-Demo-Step1-Visit-Site.png`, `invitation/MXIP-Demo-Payment-Flow.png`,
`invitation/MXIP-Demo-Transaction-Status.png` (Steps 1–3; Steps 2–3 captured through the ngrok link on the live lab).

## Email

**Subject:** Invitation: Live Demo of MXIP – Payment Integration Platform on WSO2

Dear [Name],

I hope you are doing well.

I'm pleased to share that, in my spare time, I have built MXIP (MX Integration Platform), a payment integration
platform built on WSO2 API Manager 4.7 and WSO2 Micro Integrator 4.6. It is now ready for a demo.

Here is what MXIP shows:
- A secured Payments API (OAuth2, idempotency keys) exposed through the WSO2 API Gateway
- Integration with a core banking system (SOAP) and a legacy government service (SOAP / WS-Security) through Micro Integrator
- Transaction tracking, status inquiry and four-eyes approval for exceptions
- Automated build, test and deployment through GitHub Actions

Demo link: https://dipped-cabbage-magma.ngrok-free.dev/

**Step 1 – Open the demo.** When you open the link, ngrok first shows a one-time security notice. This is expected
and safe. Please click the "Visit Site" button (highlighted below) to continue to the MXIP demo console.

![Step 1](invitation/MXIP-Demo-Step1-Visit-Site.png)

**Step 2 – Send a normal payment.** Press "Show me" next to "Send a normal payment". The console explains each step in
plain words: the payment is accepted at once with a tracking number, sent to the bank, confirmed, and every step is
recorded in the ledger.

![Step 2](invitation/MXIP-Demo-Payment-Flow.png)

**Step 3 – See how MXIP tracks a transaction when the bank is late.** Press "Show me" next to "The bank answers too
late". MXIP never guesses: it checks with the bank first, and only then tells the partner the payment is "completed".

![Step 3](invitation/MXIP-Demo-Transaction-Status.png)

The console has seven scenarios in total, including insufficient funds, duplicate requests, unauthorised access and a
two-officer approval. Each one takes under a minute and ends with "The platform behaved exactly as designed." All
banks, partners and money in the demo are simulated.

Please note:
- The demo is temporarily hosted through ngrok from my development environment. The monitoring and administration
  consoles (dashboards, API Publisher, message queue and tracing) are available only in a live walkthrough, so they do
  not appear on the shared link.
- If the link is down or a page does not respond, please contact me and I will restart it right away.

I would be glad to arrange a short live walkthrough at a time that suits you, to go through the architecture, the
monitoring consoles and the design decisions behind the platform.

Thank you for your time. I look forward to your feedback.

Best regards,
Zeeshan Haider
[Phone / WhatsApp]
[Email]

## WhatsApp

Send the three screenshots right after the message, in order.

```text
Hello [Name], I hope you're well.

In my spare time I've built *MXIP*, a payment integration platform on *WSO2 API Manager 4.7* and *Micro Integrator 4.6*: a secured Payments API, integration with core banking and legacy government SOAP services, transaction tracking, four-eyes approvals, and CI/CD through GitHub Actions.

It's ready for a demo 👇
https://dipped-cabbage-magma.ngrok-free.dev/

*Step 1:* ngrok first shows a one-time security notice. This is expected. Tap *"Visit Site"* (screenshot 1).
*Step 2:* Press *Show me* on "Send a normal payment" to follow a payment from request to bank confirmation (screenshot 2).
*Step 3:* Press *Show me* on "The bank answers too late" to see how MXIP checks the status with the bank before confirming (screenshot 3).

There are 7 scenarios in total, each under a minute. All banks, partners and money are simulated.

*Please note:* the demo runs temporarily through ngrok. The monitoring and admin consoles (dashboards, API Publisher, tracing) are available only in a live walkthrough. If the link is down, just message me and I'll restart it.

Happy to arrange a short live walkthrough whenever convenient.

Best regards,
Zeeshan Haider
```
