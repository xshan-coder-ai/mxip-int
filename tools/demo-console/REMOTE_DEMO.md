# Remote demo checklist (lab only)

Share the demo console with people who are not on your machine, through an ngrok tunnel. Simulated bank, partner
and registry only; never use this for Dev, QA or production.

1. **Start the lab.** `scripts/e2e/run.sh` and wait until it finishes green.
2. **Start ngrok** to the console port: `ngrok http 8095`. Copy the public URL (for example
   `https://name.ngrok-free.dev`). A free URL changes on every ngrok restart unless you reserved a domain.
3. **Start the console with that URL allowed:**
   `DEMO_ALLOWED_ORIGINS=https://name.ngrok-free.dev make demo`
   It must print `Also accepting actions from: https://name.ngrok-free.dev`. Exact origin only: no path, no trailing
   wildcard. Without it, every button from the tunnel is refused (403) and the page says so.
4. **Check the link from outside** (a phone on mobile data, or another network):
   - ngrok shows a one-time notice; press **Visit Site**.
   - All tiles under "Is everything running?" are green.
   - **Send a normal payment** ends with "The platform behaved exactly as designed".
   - **Prepare for the next audience** ends with "Ready for the next audience".
   - The "Look deeper" card is hidden (those consoles are localhost-only; show them in a live walkthrough).
5. **Stop the tunnel afterwards** (Ctrl+C in the ngrok window). While it runs, anyone with the URL can run scenarios
   and reset the lab. Restart the console without `DEMO_ALLOWED_ORIGINS` for local use.

If a step fails: press **Check the system**, then **Prepare for the next audience**, and try again. Details in
`docs/DEVELOPMENT.md` ("Demo console", "Remote demo through a tunnel").
