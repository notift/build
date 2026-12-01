#!/usr/bin/env python3
"""Publicatiebericht: geen geheim in argv, stdout of foutdetails.

Twee wegen, gekozen op wat de job heeft (migratie 023, de GitHub App):
  - NOTIFT_DEPLOY_SECRET gezet: de oude weg, HMAC met het repogeheim (besluit 54), tot de repo via de app gekoppeld is
    en Leon het geheim in GitHub weghaalt.
  - Geen geheim, wel id-token: write: een OIDC-token van GitHub Actions (audience https://app.notift.nl) als
    Authorization: Bearer. GitHub tekent repo, commit, run en de versie van deze workflow (job_workflow_sha);
    de werker controleert die handtekening. Er is geen geheim per repo meer.
"""
import hashlib
import hmac
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

AUDIENCE = "https://app.notift.nl"
ENDPOINT = "https://app.notift.nl/api/deployments"


def publication(environ):
    event = "github-" + environ["RUN_ID"] + "-" + environ["RUN_ATTEMPT"]
    body = json.dumps({
        "schema": 1, "event_id": event,
        "repository": environ["REPOSITORY"].lower(), "ref": environ["REF"],
        "commit": environ["COMMIT"], "module": environ["MODULE"],
        "project": environ["PROJECT"], "package": environ["PACKAGE"],
        "build": environ["BUILD"], "image": environ["IMAGE"],
        "workflow_sha": environ["WORKFLOW"],
        "run_id": environ["RUN_ID"], "run_attempt": environ["RUN_ATTEMPT"],
    }, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    timestamp = str(int(time.time()))
    signature = hmac.new(environ["NOTIFT_DEPLOY_SECRET"].encode(),
                         timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()
    return body, {"Content-Type": "application/json", "X-Notift-Event-Id": event,
                  "X-Notift-Timestamp": timestamp, "X-Notift-Signature": "sha256=" + signature}


def publication_oidc(environ):
    """Schema 2: wat GitHub in het token tekent, staat ook in het bericht; de database eist dat ze gelijk zijn."""
    body = json.dumps({
        "schema": 2,
        "repository": environ["REPOSITORY"].lower(), "repository_id": environ["REPOSITORY_ID"],
        "ref": environ["REF"], "commit": environ["COMMIT"], "module": environ["MODULE"],
        "project": environ["PROJECT"], "package": environ["PACKAGE"],
        "build": environ["BUILD"], "image": environ["IMAGE"],
        "workflow_sha": environ["WORKFLOW"],
        "run_id": environ["RUN_ID"], "run_attempt": environ["RUN_ATTEMPT"],
    }, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    return body


class NoRedirect(urllib.request.HTTPRedirectHandler):
    # Geen redirects: de headers met het geheim of het token mogen nooit naar een andere host gaan.
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def oidc_token(environ):
    """Het ID-token van deze job, voor de audience van het platform. Geen token in stdout of foutmeldingen."""
    url = environ.get("ACTIONS_ID_TOKEN_REQUEST_URL", "")
    bearer = environ.get("ACTIONS_ID_TOKEN_REQUEST_TOKEN", "")
    if not url.startswith("https://") or not bearer:
        return None
    sep = "&" if "?" in url else "?"
    request = urllib.request.Request(url + sep + "audience=" + urllib.parse.quote(AUDIENCE, safe=""),
                                     headers={"Authorization": "bearer " + bearer, "Accept": "application/json"})
    try:
        with urllib.request.build_opener(NoRedirect).open(request, timeout=30) as response:
            value = json.loads(response.read(16384)).get("value")
    except (urllib.error.URLError, TimeoutError, ValueError, AttributeError):
        return None
    if not isinstance(value, str) or value.count(".") != 2 or len(value) > 8192:
        return None
    return value


def main():
    if not os.environ.get("NOTIFT_DEPLOY_SECRET") and not os.environ.get("ACTIONS_ID_TOKEN_REQUEST_URL"):
        print("::warning::geen repogeheim en geen id-token: write, publicatie blijft beschikbaar zonder stagingmelding")
        return 0
    if os.environ.get("REF") != "refs/heads/main":
        print("Geen stagingmelding voor deze branch")
        return 0
    if os.environ.get("NOTIFT_DEPLOY_SECRET"):
        body, headers = publication(os.environ)
    else:
        token = oidc_token(os.environ)
        if token is None:
            print("::error::oidc-token-unavailable", file=sys.stderr)
            return 1
        body = publication_oidc(os.environ)
        headers = {"Content-Type": "application/json", "Authorization": "Bearer " + token}
    request = urllib.request.Request(ENDPOINT, data=body, headers=headers, method="POST")
    try:
        with urllib.request.build_opener(NoRedirect).open(request, timeout=30) as response:
            if response.status != 202:
                print("::error::deployment-not-accepted", file=sys.stderr)
                return 1
    except (urllib.error.URLError, TimeoutError):
        print("::error::deployment-not-accepted", file=sys.stderr)
        return 1
    print("Stagingmelding geaccepteerd (202)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
