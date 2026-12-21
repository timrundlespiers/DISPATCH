#!/usr/bin/env python3
"""
notam_status.py — writes route GO/NOGO into routes.js for the dispatch board.

Rule (per ops):
 - GPS/GNSS jamming active now on a route => that route NOGO.
 - Our own TDA/TRA must be ACTIVE NOW, else NOGO. "Active now" means an
   activation NOTAM for one of our designators whose B)..C) window contains
   the current UTC time. Our area is matched by designator against the raw
   NATS feeds too, so it is found even when its centre sits outside the
   route's capture radius.
 - Fails CLOSED: any feed/parse error yields NOGO or unknown, never GO.
"""
import os, sys, json, re, importlib.util
from datetime import datetime, timezone

SCRIPTS = os.environ.get("SCRIPTS_DIR", os.path.dirname(os.path.abspath(__file__)))
OUT = os.environ.get("OUT_DIR", "/Users/tim.rundle-spiers/Library/CloudStorage/GoogleDrive-tim.rundle-spiers@matternet.com/My Drive/DISPATCH BOARD") + "/routes.js"

# Words that mark a NOTAM as an activation of our area
_ACT_HINTS = ("ACTIVAT", "QRDCA")
# Words that cancel / withdraw / deactivate an activation
_CANCEL_HINTS = ("CNL", "CANCEL", "DEACTIVAT", "NOT ACTIVE", "WITHDRAWN")


def load(name):
    path = os.path.join(SCRIPTS, name)
    spec = importlib.util.spec_from_file_location(name.replace(".py", ""), path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _parse_dt(s):
    """YYMMDDHHMM (UTC) -> aware datetime, or None."""
    try:
        return datetime.strptime(s, "%y%m%d%H%M").replace(tzinfo=timezone.utc)
    except (ValueError, TypeError):
        return None


def _window(text):
    """(start, end) UTC from the B)/C) fields. end=None means PERM/open-ended."""
    b = re.search(r"\bB\)\s*(\d{10})", text)
    c = re.search(r"\bC\)\s*([0-9]{10}|PERM\w*|EST\w*)", text, re.I)
    start = _parse_dt(b.group(1)) if b else None
    end = None
    if c:
        cv = c.group(1).upper()
        if not (cv.startswith("PERM") or cv.startswith("EST")):
            end = _parse_dt(cv)
    return start, end


def _is_activation(text):
    tu = text.upper()
    if any(h in tu for h in _CANCEL_HINTS):
        return False
    return any(h in tu for h in _ACT_HINTS)


def _active_now(text, designators, now):
    """True only if this NOTAM activates one of our designators and NOW is
    inside its B)..C) window."""
    tu = text.upper()
    if not any(d.upper() in tu for d in designators):
        return False
    if not _is_activation(text):
        return False
    start, end = _window(text)
    if start is None:
        return False  # no parseable window -> do not treat as active (fail closed)
    return now >= start and (end is None or now <= end)


def _area_active(notams, designators, now):
    for n in notams:
        if _active_now(n.get("text", ""), designators, now):
            return True
    return False


def _own_area_active(mod, designators, now):
    """Check the raw NATS feeds (no radius filter). Returns True/False, or
    None if the feeds could not be read at all (-> unknown)."""
    try:
        Parser = mod.NotamHTMLParser
        group  = mod.group_notams
        fetch  = mod.fetch_url
        feeds  = mod.NATS_FEEDS
    except Exception:
        return None
    read_any = False
    for url in feeds:
        try:
            html = fetch(url)
        except Exception:
            continue
        read_any = True
        if not any(d.upper() in html.upper() for d in designators):
            continue
        try:
            p = Parser(); p.feed(html)
            for n in group(p.get_blocks()):
                if _active_now(n["text"], designators, now):
                    return True
        except Exception:
            # parse error on this feed: try the others, never assume active
            continue
    return False if read_any else None


def route_status(mod, designators, now):
    """Return (status, cause) for one route."""
    try:
        notams = mod.fetch_notams()
    except Exception as e:
        print(f"  fetch failed: {e}", file=sys.stderr)
        return "unknown", "feed error"

    # Jamming active now => NOGO
    jam = [n for n in notams
           if _active_now_generic(n, now) and (
               n.get("jamming") is True or
               mod.is_jamming_notam(f"{n['id']} {n['text']}"))]
    if jam:
        return "nogo", "jamming"

    # Our TDA/TRA must be active NOW (radius-filtered OR raw-feed designator match)
    if _area_active(notams, designators, now):
        return "go", ""
    own = _own_area_active(mod, designators, now)
    if own is True:
        return "go", ""
    if own is None:
        return "unknown", "feed error"
    return "nogo", "area not active"


def _active_now_generic(n, now):
    """Window check for a jamming NOTAM (any designator)."""
    start, end = _window(n.get("text", ""))
    if start is None:
        # fall back to the feed's own flag if present
        return bool(n.get("active_today"))
    return now >= start and (end is None or now <= end)


def main():
    now = datetime.now(timezone.utc)
    sw = load("southwark_notam_report.py")
    gh = load("gosh_notam_report.py")

    gstt_status, gstt_cause = route_status(sw, ["EGTR196", "EGD196A"], now)
    gosh_status, gosh_cause = route_status(gh, ["EGD174A"], now)

    routes = {
        "asof": now.strftime("%H:%M"),
        "items": [
            {"name": "GSTT", "status": gstt_status, "cause": gstt_cause},
            {"name": "GOSH", "status": gosh_status, "cause": gosh_cause},
        ],
    }
    with open(OUT, "w") as f:
        f.write("window.LOCAL_ROUTES = " + json.dumps(routes) + ";")
    print(f"routes written: GSTT={gstt_status} GOSH={gosh_status} -> {OUT}")


if __name__ == "__main__":
    main()
