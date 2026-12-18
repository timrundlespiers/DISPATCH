#!/usr/bin/env python3
"""
NOVA (Unisphere) Drone API -> dispatch board weather.

Read-only. Pulls the forecast for the GSTT and GOSH route missions and (in
build mode) writes nova.js for the board. Pure standard library.

Env:
  NOVA_CLIENT_ID, NOVA_CLIENT_SECRET   from NOVA: Settings > Org > API integration
Optional:
  NOVA_OUT     output path for build mode (default ./nova.js)
  NOVA_PROBE   set to 1 to dump raw JSON (missions + one forecast) and exit

Docs: https://docs.unisphere.io/unisphere-apis/drone
"""
import os, sys, json, base64, urllib.request, urllib.parse, urllib.error
from datetime import datetime, timedelta, timezone

AUTH_URL = "https://auth.unisphere.io/oauth2/token"
API      = "https://api.unisphere.io/v1/drone"
SCOPES   = "drone.missions.read drone.forecast.read"
MISSIONS = {"GSTT": "London - GSTT Local", "GOSH": "London - GOSH Local"}


def _req(url, data=None, headers=None):
    """POST/GET. Returns (status, headers, body_text) even on HTTP errors."""
    h = {"Accept": "application/json"}
    if headers:
        h.update(headers)
    body = None
    if isinstance(data, dict):
        body = urllib.parse.urlencode(data).encode()
        h.setdefault("Content-Type", "application/x-www-form-urlencoded")
    req = urllib.request.Request(url, data=body, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, dict(r.headers), r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read().decode()


def get_token():
    cid_raw = os.environ["NOVA_CLIENT_ID"]
    sec_raw = os.environ["NOVA_CLIENT_SECRET"]
    cid, sec = cid_raw.strip(), sec_raw.strip()
    print(f"client_id={cid!r}  (len {len(cid)}, had_whitespace={cid != cid_raw})", file=sys.stderr)
    print(f"secret len={len(sec)}  (had_whitespace={sec != sec_raw})", file=sys.stderr)
    basic = base64.b64encode(f"{cid}:{sec}".encode()).decode()
    basic_hdr = {"Authorization": "Basic " + basic}

    # Try the common client-credentials shapes; stop at the first that works.
    attempts = [
        ("basic auth + scope",   basic_hdr, {"grant_type": "client_credentials", "scope": SCOPES}),
        ("basic auth, no scope", basic_hdr, {"grant_type": "client_credentials"}),
        ("body creds + scope",   None,      {"grant_type": "client_credentials",
                                             "client_id": cid, "client_secret": sec, "scope": SCOPES}),
        ("body creds, no scope", None,      {"grant_type": "client_credentials",
                                             "client_id": cid, "client_secret": sec}),
    ]
    for name, hdr, data in attempts:
        status, _, text = _req(AUTH_URL, data=data, headers=hdr)
        if status == 200:
            print(f"token ok via: {name}")
            return json.loads(text)["access_token"]
        print(f"token attempt [{name}] -> {status}: {text[:300]}", file=sys.stderr)
    print("all token attempts failed", file=sys.stderr)
    sys.exit(1)


def api_get(path, token, query=None):
    url = API + path
    if query:
        url += "?" + urllib.parse.urlencode(query)
    status, hdrs, text = _req(url, headers={"Authorization": "Bearer " + token})
    if status != 200:
        print(f"GET {path} -> {status}: {text[:300]}", file=sys.stderr)
        return hdrs, None
    return hdrs, (json.loads(text) if text.strip() else None)


def _items(obj):
    if isinstance(obj, list):
        return obj
    for k in ("items", "missions", "data", "results"):
        if isinstance(obj, dict) and isinstance(obj.get(k), list):
            return obj[k]
    return []


def find_mission_id(missions, name):
    for m in _items(missions):
        if str(m.get("name", "")).strip().lower() == name.lower():
            return m.get("id") or m.get("mission_id")
    return None


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def main():
    token = get_token()
    _, missions = api_get("/missions", token)

    if os.environ.get("NOVA_PROBE") == "1":
        print("=== MISSIONS (raw) ===")
        print(json.dumps(missions, indent=2)[:7000])
        gstt = find_mission_id(missions, MISSIONS["GSTT"])
        print("\nGSTT mission id:", gstt)
        print("GOSH mission id:", find_mission_id(missions, MISSIONS["GOSH"]))
        if gstt:
            now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
            _, fc = api_get(f"/missions/{gstt}/forecast", token,
                            {"start": iso(now), "end": iso(now + timedelta(hours=12))})
            print("\n=== FORECAST (GSTT, next 12h, raw) ===")
            print(json.dumps(fc, indent=2)[:9000])
        return

    # ---- build mode: filled in once the probe shows the real field names ----
    out = {}
    for label, name in MISSIONS.items():
        mid = find_mission_id(missions, name)
        if not mid:
            print(f"warning: mission not found: {name}", file=sys.stderr)
            continue
        now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
        _, fc = api_get(f"/missions/{mid}/forecast", token,
                        {"start": iso(now), "end": iso(now + timedelta(hours=24))})
        out[label] = fc   # TODO: parse wind/altitude once field names confirmed

    path = os.environ.get("NOVA_OUT", "nova.js")
    with open(path, "w") as f:
        f.write("window.NOVA = " + json.dumps(out) + ";")
    print("wrote", path)


if __name__ == "__main__":
    main()
