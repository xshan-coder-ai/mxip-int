#!/usr/bin/env python3
"""Write the lab's settings into the products' shipped deployment.toml files.

    python3 configure.py am <path to deployment.toml>
    python3 configure.py mi <path to deployment.toml>

"[table]" in the list below is an array table ([[table]]). TOML refuses a table that is declared twice (the server then does not start), so each key is put inside the
table that already exists, and a table is added only when the shipped file has none. Running it twice changes nothing.
"""
import re
import sys

SETTINGS = {
    "am": [
        # DevPortal application keys may then carry application scopes (off by default).
        ("apim.key_manager", "enable_application_scopes_for_resident_km", "true"),
        # The gateway compares the client certificate with the token's cnf claim (RFC 8705).
        ("apim.oauth_config", "enable_certificate_bound_access_token", "true"),
        # The token endpoint reads the client certificate from this header and writes cnf.x5t#S256 into the token.
        # In production a TLS-terminating proxy must set it and strip it from outside requests.
        ("oauth.mutualtls", "client_certificate_header", '"x-lab-client-cert"'),
        # A client certificate added to an API works only after two separate timers have fired, both 10 minutes by
        # default: the TLS listener's (ms) and the one of the trust store copy the gateway checks itself (s).
        ("transport.passthru_https.listener", "ssl_profile_interval", "10000"),
        ("apim.certificate_reloader", "period", "10"),
    ],
    # Lab only: shows MI's internal error code to the caller (mi/errorcode/LabErrorCode.java).
    "mi": [("[synapse_handlers]", "name", '"LabErrorCode"'), ("[synapse_handlers]", "class", '"authzlab.LabErrorCode"')],
}


def put(text, table, key, value):
    line = f"{key} = {value}"
    head = re.search(rf"(?m)^\[{re.escape(table)}\][ \t]*$", text)
    if not head:
        return f"{text.rstrip()}\n\n[{table}]\n{line}\n"
    end = re.search(r"(?m)^\[", text[head.end():])
    stop = head.end() + end.start() if end else len(text)
    body = text[head.end():stop]
    old = re.search(rf"(?m)^{re.escape(key)}[ \t]*=.*$", body)
    body = body[:old.start()] + line + body[old.end():] if old else f"\n{line}{body}"
    return text[:head.end()] + body + text[stop:]


if __name__ == "__main__":
    product, path = sys.argv[1:]
    with open(path, encoding="utf-8") as f:
        text = f.read()
    for setting in SETTINGS[product]:
        text = put(text, *setting)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
