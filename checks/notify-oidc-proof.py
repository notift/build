#!/usr/bin/env python3
"""De OIDC-weg van notify_deployment.py (migratie 023) tegen lokale servers. Geen GitHub, geen netwerk.

Meet: het token wordt gevraagd met de audience van het platform; het bericht gaat met Authorization: Bearer en schema 2;
er gaat geen repogeheim en geen HMAC mee; het token staat nooit in stdout of stderr; zonder token geen bericht en exit 1;
met een repogeheim de oude weg; een redirect wordt niet gevolgd.
"""
import contextlib
import importlib.util
import io
import json
import os
import sys
import threading
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

sys.dont_write_bytecode = True
source = Path(__file__).resolve().parent / "notify_deployment.py"
spec = importlib.util.spec_from_file_location("notify", source)
sender = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sender)

JWT = "eyJhbGciOiJSUzI1NiJ9proef.eyJpc3MiOiJwcm9lZiJ9proef.c2lnbmF0dXJlcHJvZWZwcm9lZg"
REQUEST_TOKEN = "actions-request-token-proef-0123456789"
state = {"token_status": 200, "endpoint_status": 202, "redirect": False}
seen = []


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        seen.append(("GET", self.path, dict(self.headers), b""))
        if state["token_status"] != 200:
            self.send_response(state["token_status"]); self.end_headers(); return
        body = json.dumps({"value": JWT}).encode()
        self.send_response(200); self.send_header("Content-Type", "application/json"); self.end_headers(); self.wfile.write(body)

    def do_POST(self):
        data = self.rfile.read(int(self.headers["Content-Length"]))
        seen.append(("POST", self.path, dict(self.headers), data))
        if state["redirect"]:
            # Naar een "andere host" (hier dezelfde lokale server op een ander pad, zodat een gevolgde redirect te zien is).
            self.send_response(302); self.send_header("Location", f"http://127.0.0.1:{server.server_port}/elders"); self.end_headers(); return
        self.send_response(state["endpoint_status"]); self.end_headers()

    def log_message(self, *args):
        pass


server = HTTPServer(("127.0.0.1", 0), Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
real_build_opener = urllib.request.build_opener


class LocalOpener:
    """Stuurt https://app.notift.nl en de tokenserver van Actions naar de lokale server; houdt de echte handlers."""
    def __init__(self, *handlers):
        self.inner = real_build_opener(*handlers)

    def open(self, request, timeout):
        url = urllib.parse.urlsplit(request.full_url)
        assert url.scheme == "https", request.full_url
        local = urllib.request.Request(f"http://127.0.0.1:{server.server_port}{url.path}{'?' + url.query if url.query else ''}",
                                       data=request.data, headers=dict(request.header_items()), method=request.get_method())
        return self.inner.open(local, timeout=timeout)


sender.urllib.request.build_opener = lambda *handlers: LocalOpener(*handlers)
base = dict(REF="refs/heads/main", RUN_ID="20001", RUN_ATTEMPT="1", REPOSITORY="notift/testsite", REPOSITORY_ID="9001",
            COMMIT="a" * 40, MODULE="mod_90001", PROJECT="prj_90001", PACKAGE="ghcr.io/notift/mod_90001", BUILD="proof.20001",
            IMAGE="ghcr.io/notift/mod_90001@sha256:" + "a" * 64, WORKFLOW="b" * 40,
            ACTIONS_ID_TOKEN_REQUEST_URL="https://pipelines.actions.githubusercontent.com/oidc/token?api-version=2.0",
            ACTIONS_ID_TOKEN_REQUEST_TOKEN=REQUEST_TOKEN)
good = bad = 0


def run(env):
    for k in list(os.environ):
        if k in base or k == "NOTIFT_DEPLOY_SECRET":
            del os.environ[k]
    os.environ.update(env)
    seen.clear()
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = sender.main()
    return code, out.getvalue() + err.getvalue()


def check(name, cond):
    global good, bad
    if cond:
        good += 1; print(f"  ok   {name}")
    else:
        bad += 1; print(f"  FOUT {name}")


try:
    code, logs = run(base)
    gets = [s for s in seen if s[0] == "GET"]; posts = [s for s in seen if s[0] == "POST"]
    q = urllib.parse.parse_qs(urllib.parse.urlsplit(gets[0][1]).query) if gets else {}
    check("OIDC: exit 0 op 202", code == 0)
    check("token gevraagd met audience https://app.notift.nl en de verzoekkop van Actions",
          q.get("audience") == ["https://app.notift.nl"] and gets[0][2].get("Authorization") == "bearer " + REQUEST_TOKEN)
    check("bericht naar /api/deployments met Authorization: Bearer <token>", len(posts) == 1 and posts[0][1] == "/api/deployments"
          and posts[0][2].get("Authorization") == "Bearer " + JWT)
    body = json.loads(posts[0][3]) if posts else {}
    check("schema 2 met repository_id, commit, run en bouwlaagversie", body.get("schema") == 2 and body.get("repository_id") == "9001"
          and body.get("commit") == "a" * 40 and body.get("workflow_sha") == "b" * 40 and body.get("run_id") == "20001")
    check("geen HMAC-koppen en geen event-id buiten het token", posts and not any(k.lower().startswith("x-notift") for k in posts[0][2]))
    check("het token en de verzoekkop staan niet in stdout of stderr", JWT not in logs and REQUEST_TOKEN not in logs)

    state["token_status"] = 500
    code, logs = run(base)
    check("tokenserver faalt: exit 1, geen bericht, vaste melding", code == 1 and not [s for s in seen if s[0] == "POST"] and "oidc-token-unavailable" in logs)
    state["token_status"] = 200

    for status in (400, 401, 503):
        state["endpoint_status"] = status
        code, logs = run(base)
        check(f"platform antwoordt {status}: exit 1, geen token in de log", code == 1 and JWT not in logs)
    state["endpoint_status"] = 202

    state["redirect"] = True
    code, logs = run(base)
    check("een redirect van het platform wordt niet gevolgd (het token gaat niet naar een andere host): exit 1, niets op /elders",
          code == 1 and not [s for s in seen if s[1].startswith("/elders")])
    state["redirect"] = False

    code, logs = run({**base, "NOTIFT_DEPLOY_SECRET": "local-only-signing-secret"})
    posts = [s for s in seen if s[0] == "POST"]
    check("met een repogeheim: de oude weg (HMAC, geen token gevraagd, geen Authorization)", code == 0 and not [s for s in seen if s[0] == "GET"]
          and posts and "X-Notift-Signature" in posts[0][2] and "Authorization" not in posts[0][2])

    code, logs = run({**base, "REF": "refs/heads/feature"})
    check("andere branch: geen token, geen bericht, exit 0", code == 0 and not seen)

    env = {k: v for k, v in base.items() if not k.startswith("ACTIONS_")}
    code, logs = run(env)
    check("geen geheim en geen id-token: write: waarschuwing, exit 0, niets verstuurd", code == 0 and "::warning::" in logs and not seen)
finally:
    server.shutdown(); server.server_close()
print(f"\n  {good} goed, {bad} fout")
sys.exit(0 if bad == 0 else 1)
