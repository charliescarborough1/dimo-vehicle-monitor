"""
DIMO trouble-code watcher.

Run it on a schedule. When the car reports a diagnostic trouble code (DTC) it
hasn't seen before, it pulls the driving data around that moment and saves a
summary: engine run time, outside and coolant temperature, fuel level, any
fill-up in the two hours before, and any highway driving just before the code.
That context is often what you need to make sense of an intermittent fault.

    python dimo_watch.py                              # check for a new code
    python dimo_watch.py --at 2026-06-15T18:30:00Z    # analyze any past moment (UTC)

Settings come from dimo_config.py; environment variables override them.
Events are appended to dimo_dtc_events.jsonl. No location data is requested.
This script only reads data. It never sends commands to the vehicle.
"""

import argparse
import json
import os
import sys
from datetime import datetime, timedelta

from dimo import DIMO

try:
    import dimo_config
except ImportError:
    dimo_config = None

STATE_PATH = "dimo_watch_state.json"
EVENTS_PATH = "dimo_dtc_events.jsonl"

LOOKBACK_MIN = 120      # how far before the code to look (long enough to catch a fill-up)
AFTER_MIN = 5           # how far after the code to look
INTERVAL = "30s"        # resolution of the data pulled around the code
FILLUP_JUMP_PCT = 5     # a fuel-level rise this big between samples counts as a fill-up
HIGHWAY_KMH = 100       # speed that counts as highway driving (~62 mph)
HIGHWAY_WINDOW_MIN = 20 # how far before the code to list highway driving

# (short name in the output, DIMO signal name)
SIGNALS = [
    ("spd", "speed"),
    ("rpm", "powertrainCombustionEngineSpeed"),
    ("tps", "powertrainCombustionEngineTPS"),
    ("ect", "powertrainCombustionEngineECT"),
    ("amb", "exteriorAirTemperature"),
    ("fuel", "powertrainFuelSystemRelativeLevel"),
    ("rt", "obdRunTime"),
]


def setting(name, default=None):
    """Environment variable if set, otherwise the value in dimo_config.py."""
    value = os.environ.get(name) or getattr(dimo_config, name, None) or default
    if not value:
        sys.exit(f"Missing setting: {name}. Set it in dimo_config.py or as an environment variable.")
    return str(value)


METRIC = setting("DIMO_UNITS", "imperial").lower().startswith("m")


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def parse(ts):
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def temp(c):
    return round(c) if METRIC else round(c * 9 / 5 + 32)


def speed(kmh):
    return round(kmh) if METRIC else round(kmh * 0.621371)


T_UNIT = "C" if METRIC else "F"
S_UNIT = "km/h" if METRIC else "mph"


# --- DIMO API ----------------------------------------------------------------

def connect():
    dimo = DIMO("Production")
    token_id = int(setting("DIMO_TOKEN_ID"))
    auth = dimo.auth.get_dev_jwt(
        client_id=setting("DIMO_CLIENT_ID"),
        domain=setting("DIMO_DOMAIN"),
        private_key=setting("DIMO_API_KEY"),
    )
    jwt = dimo.token_exchange.exchange(auth["access_token"], token_id)["token"]
    return dimo, jwt, token_id


def gql(dimo, query, jwt):
    resp = dimo.telemetry.query(query, jwt)
    if resp.get("errors"):
        raise RuntimeError(resp["errors"])
    return resp["data"]


def latest_dtc(dimo, jwt, token_id):
    q = "{ signalsLatest(tokenId: %d) { obdDTCList { timestamp value } } }" % token_id
    item = gql(dimo, q, jwt)["signalsLatest"].get("obdDTCList")
    return (item["timestamp"], item["value"]) if item else (None, None)


def get_window(dimo, jwt, token_id, center):
    frm = iso(center - timedelta(minutes=LOOKBACK_MIN))
    to = iso(center + timedelta(minutes=AFTER_MIN))
    fields = " ".join(f"{a}: {n}(agg: AVG)" for a, n in SIGNALS)
    q = ('{ signals(tokenId: %d, from: "%s", to: "%s", interval: "%s") '
         '{ timestamp %s } }' % (token_id, frm, to, INTERVAL, fields))
    return gql(dimo, q, jwt)["signals"] or []


# --- Analysis ----------------------------------------------------------------

def analyze(rows, center, code):
    """Summarize conditions around the moment `center`. Values are stored in metric."""
    before = [r for r in rows if parse(r["timestamp"]) <= center]
    if not before:
        return None
    at = before[-1]

    def val(key, fn=round):
        return fn(at[key]) if at.get(key) is not None else None

    out = {
        "code": code,
        "reported_at": iso(center),
        "engine_run_min": val("rt", lambda s: round(s / 60, 1)),
        "ambient_c": val("amb"),
        "coolant_c": val("ect"),
        "fuel_pct": val("fuel"),
    }

    # Fill-up: the most recent sample where the fuel level jumped.
    out["minutes_since_fillup"] = None
    prev = None
    for r in before:
        if r.get("fuel") is None:
            continue
        if prev is not None and r["fuel"] - prev >= FILLUP_JUMP_PCT:
            out["minutes_since_fillup"] = round((center - parse(r["timestamp"])).total_seconds() / 60)
        prev = r["fuel"]

    # Highway driving shortly before the code.
    hwy = []
    for r in before:
        age = (center - parse(r["timestamp"])).total_seconds() / 60
        if age <= HIGHWAY_WINDOW_MIN and (r.get("spd") or 0) >= HIGHWAY_KMH:
            hwy.append({
                "min_before": round(age),
                "kmh": round(r["spd"]),
                "rpm": round(r["rpm"]) if r.get("rpm") is not None else None,
                "throttle_pct": round(r["tps"]) if r.get("tps") is not None else None,
            })
    out["highway_before"] = hwy
    return out


def fmt(value, fn, unit):
    return "?" if value is None else f"{fn(value)}{unit}"


def show(ev):
    print(f"\nCode {ev['code']} reported {ev['reported_at']}")
    run = ev["engine_run_min"]
    print(f"  Engine running: {'?' if run is None else f'{run} min'} | "
          f"outside {fmt(ev['ambient_c'], temp, T_UNIT)} | "
          f"coolant {fmt(ev['coolant_c'], temp, T_UNIT)} | "
          f"fuel {fmt(ev['fuel_pct'], round, '%')}")
    mins = ev["minutes_since_fillup"]
    print("  Fill-up: " + (f"about {mins} min before the code" if mins is not None
                           else f"none in the {LOOKBACK_MIN // 60} hours before"))
    if ev["highway_before"]:
        print(f"  Highway driving in the {HIGHWAY_WINDOW_MIN} min before:")
        for h in ev["highway_before"]:
            print(f"    {h['min_before']} min before: {speed(h['kmh'])} {S_UNIT}, "
                  f"{h['rpm']} rpm, throttle {h['throttle_pct']}%")
    else:
        print(f"  No highway driving in the {HIGHWAY_WINDOW_MIN} min before.")


def record(ev):
    with open(EVENTS_PATH, "a") as fh:
        fh.write(json.dumps(ev) + "\n")


def main():
    ap = argparse.ArgumentParser(description="Watch a DIMO vehicle for new trouble codes.")
    ap.add_argument("--at", help="analyze a specific UTC time instead, e.g. 2026-06-15T18:30:00Z")
    args = ap.parse_args()

    dimo, jwt, token_id = connect()

    if args.at:
        center = parse(args.at)
        ev = analyze(get_window(dimo, jwt, token_id, center), center, "(manual)")
        if ev:
            show(ev)
        else:
            print("No data in that window.")
        return

    ts, code = latest_dtc(dimo, jwt, token_id)
    if not ts:
        print("The car has never reported a trouble code.")
        if not os.path.exists(STATE_PATH):
            # Remember that we've checked, so the first real code counts as new.
            with open(STATE_PATH, "w") as fh:
                json.dump({"last_dtc_ts": None}, fh)
        return

    state = {}
    if os.path.exists(STATE_PATH):
        with open(STATE_PATH) as fh:
            state = json.load(fh)
    if state.get("last_dtc_ts") == ts:
        print(f"No new code. Last one: {code} at {ts}")
        return

    # DIMO keeps the last code it ever saw, so on the very first run this may be old.
    center = parse(ts)
    ev = analyze(get_window(dimo, jwt, token_id, center), center, code)
    if ev:
        show(ev)
        record(ev)
    else:
        print(f"Code {code} at {ts}, but no driving data was found around it.")
    with open(STATE_PATH, "w") as fh:
        json.dump({"last_dtc_ts": ts}, fh)


if __name__ == "__main__":
    main()
