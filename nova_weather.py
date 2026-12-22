#!/usr/bin/env python3
"""
NOVA (Unisphere) Drone API -> dispatch board weather.

Read-only. Pulls the forecast for the GSTT and GOSH route missions and writes
nova.js for the board: per hour, the wind at each route's cruise height plus
NOVA's own verdict (nominal / moderate / severe) against your mission limits.
Pure standard library.

Env:
  NOVA_CLIENT_ID, NOVA_CLIENT_SECRET   from NOVA: Settings > Org > API integration
Optional:
  NOVA_OUT     output path (default ./nova.js)
  NOVA_HOURS   forecast hours to pull (default 24)
  NOVA_PROBE   set to 1 to dump raw JSON (missions + one forecast) and exit

Docs: https://docs.unisphere.io/unisphere-apis/drone
"""
import os, sys, json, base64, urllib.request, urllib.parse, urllib.error
from datetime import datetime, timedelta, timezone

AUTH_URL = "https://auth.unisphere.io/oauth2/token"
API      = "https://api.unisphere.io/v1/drone"

# route -> NOVA mission name + cruise height (m) the wind is read at
ROUTES = {
    # NOVA evaluates both missions at 100m AGL (it uses AGL, set org-wide), and the
    # forecast has a reading at exactly 100m, so reading the 100m layer makes the
    # board's displayed wind the same figure NOVA judges its GO/NOGO against.
    "GSTT": {"mission": "London - GSTT Local", "alt": 100},
    "GOSH": {"mission": "London - GOSH Local", "alt": 100},
}
RANK = {"nominal": 0, "moderate": 1, "severe": 2, "unknown": 3}


def _req(url, data=None, headers=None):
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
    cid = os.environ["NOVA_CLIENT_ID"].strip()
    sec = os.environ["NOVA_CLIENT_SECRET"].strip()
    basic = {"Authorization": "Basic " + base64.b64encode(f"{cid}:{sec}".encode()).decode()}
    status, _, text = _req(AUTH_URL, data={"grant_type": "client_credentials"}, headers=basic)
    if status != 200:
        # fall back to credentials in the body
        status, _, text = _req(AUTH_URL, data={
            "grant_type": "client_credentials", "client_id": cid, "client_secret": sec})
    if status != 200:
        print(f"token failed {status}: {text[:300]}", file=sys.stderr)
        sys.exit(1)
    return json.loads(text)["access_token"]


def api_get(path, token, query=None):
    url = API + path + ("?" + urllib.parse.urlencode(query) if query else "")
    status, hdrs, text = _req(url, headers={"Authorization": "Bearer " + token})
    if status != 200:
        print(f"GET {path} -> {status}: {text[:300]}", file=sys.stderr)
        return None
    return json.loads(text) if text.strip() else None


def _items(obj):
    if isinstance(obj, list):
        return obj
    for k in ("data", "items", "missions", "results"):
        if isinstance(obj, dict) and isinstance(obj.get(k), list):
            return obj[k]
    return []


def find_mission_id(missions, name):
    for m in _items(missions):
        if str(m.get("name", "")).strip().lower() == name.strip().lower():
            return m.get("id") or m.get("mission_id")
    return None


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _interp(readings, parameter, alt):
    """Value of a parameter at a height, interpolated between NOVA's levels."""
    pts = sorted((r["altitude"], r["value"]) for r in readings
                 if r.get("parameter") == parameter
                 and r.get("altitude") is not None and r.get("value") is not None)
    if not pts:
        return None
    if alt <= pts[0][0]:
        return round(pts[0][1], 1)
    if alt >= pts[-1][0]:
        return round(pts[-1][1], 1)
    for (a0, v0), (a1, v1) in zip(pts, pts[1:]):
        if a0 <= alt <= a1:
            f = (alt - a0) / (a1 - a0) if a1 != a0 else 0
            return round(v0 + f * (v1 - v0), 1)
    return round(pts[-1][1], 1)


def _reading(readings, parameter, altitude):
    for r in readings:
        if r.get("parameter") == parameter and r.get("altitude") == altitude:
            return r.get("value")
    return None


PARAM_LABEL = {
    "wind_speed": "Wind", "wind_gust": "Gust", "wind_direction": "Wind dir",
    "precipitation": "Precip", "precipitation_probability": "Precip",
    "visibility": "Visibility", "kp_index_forecast": "KP",
    "general_icing": "Icing", "thunderstorm_probability": "T-storm",
    "air_temperature": "Temp", "relative_humidity": "Humidity", "dew_point": "Dew pt",
    "cloud_base": "Cloud base", "cloud_ceiling": "Cloud ceiling", "cloud_cover_low": "Cloud",
}


def _pstat(ev):
    """Per-parameter NOVA verdict (worst kept per label), nominal included."""
    out = {}
    if ev:
        for pr in ev.get("parameters", []):
            st = pr.get("status")
            if st not in ("nominal", "moderate", "severe"):
                continue
            lab = PARAM_LABEL.get(pr.get("parameter"), pr.get("parameter"))
            if RANK.get(st, 0) >= RANK.get(out.get(lab, "nominal"), 0):
                out[lab] = st
    return out


def parse_forecast(fc, alt):
    """Per hour: wind at cruise height + NOVA's worst verdict across points."""
    series = fc.get("locations") or fc.get("routes") or [{"timesteps": fc.get("timesteps", [])}]
    byt = {}
    for s in series:
        for ts in s.get("timesteps", []):
            t = ts.get("valid_time")
            rs = ts.get("readings", [])
            st = (ts.get("evaluation") or {}).get("status", "unknown")
            rec = {
                "t": t[11:16] if t else "",
                "iso": t,
                "ws": _interp(rs, "wind_speed", alt),
                "gust": _interp(rs, "wind_gust", alt),
                "dir": _interp(rs, "wind_direction", alt),
                "temp": _reading(rs, "air_temperature", 2),
                "precip": _reading(rs, "precipitation", None),
                "vis": _reading(rs, "visibility", None),
                "kp": _reading(rs, "kp_index_forecast", None),
                "status": st,
                "_pstat": _pstat(ts.get("evaluation")),
            }
            cur = byt.get(t)
            if cur is None:
                byt[t] = rec
            else:  # worst case across locations at the same hour
                if rec["ws"] is not None and (cur["ws"] is None or rec["ws"] > cur["ws"]):
                    cur["ws"] = rec["ws"]
                if rec["gust"] is not None and (cur["gust"] is None or rec["gust"] > cur["gust"]):
                    cur["gust"] = rec["gust"]
                if RANK.get(st, 3) > RANK.get(cur["status"], 3):
                    cur["status"] = st
                for lab, fst in rec["_pstat"].items():
                    if RANK.get(fst, 0) > RANK.get(cur["_pstat"].get(lab, "nominal"), 0):
                        cur["_pstat"][lab] = fst
    rows = []
    for k in sorted(byt):
        r = byt[k]
        ps = r.pop("_pstat", {})
        r["pstat"] = ps
        r["flags"] = sorted(([lab, sv] for lab, sv in ps.items() if sv != "nominal"),
                            key=lambda x: -RANK[x[1]])
        rows.append(r)
    return {"alt": alt, "rows": rows}


def main():
    token = get_token()
    missions = api_get("/missions", token)

    if os.environ.get("NOVA_PROBE") == "1":
        print("=== MISSIONS (raw) ===")
        print(json.dumps(missions, indent=2)[:7000])
        mid = find_mission_id(missions, ROUTES["GSTT"]["mission"])
        print("\nGSTT mission id:", mid)
        if mid:
            now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
            fc = api_get(f"/missions/{mid}/forecast", token,
                         {"start": iso(now), "end": iso(now + timedelta(hours=12))})
            print("\n=== FORECAST (GSTT) ===")
            print(json.dumps(fc, indent=2)[:9000])
        return

    now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    start = now.replace(hour=0)            # from midnight so earlier ops hours are included
    end = start + timedelta(hours=60)      # covers today + tomorrow in full
    out = {"updated": iso(now)}
    for label, cfg in ROUTES.items():
        mid = find_mission_id(missions, cfg["mission"])
        if not mid:
            print(f"warning: mission not found: {cfg['mission']}", file=sys.stderr)
            continue
        fc = api_get(f"/missions/{mid}/forecast", token,
                     {"start": iso(start), "end": iso(end)})
        if fc:
            out[label] = parse_forecast(fc, cfg["alt"])

    path = os.environ.get("NOVA_OUT", "nova.js")
    with open(path, "w") as f:
        f.write("window.NOVA = " + json.dumps(out) + ";")
    print("wrote", path)
    print(json.dumps(out)[:4000])   # echo for inspection


if __name__ == "__main__":
    main()
