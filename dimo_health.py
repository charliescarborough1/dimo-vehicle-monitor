"""
DIMO vehicle health snapshot.

Finds every signal your car reports, pulls the latest value of each and a 24h
min/avg/max for the numeric ones, runs some rough health checks, prints a
report, and appends the snapshot to dimo_snapshots.jsonl.

    python dimo_health.py

Settings come from dimo_config.py; environment variables override them.
Location signals are skipped on purpose, so no GPS data ends up in the log.
This script only reads data. It never sends commands to the vehicle.
"""

import json
import os
import sys
from datetime import datetime, timedelta, timezone

from dimo import DIMO

try:
    import dimo_config
except ImportError:
    dimo_config = None

HISTORY_HOURS = 24
HISTORY_INTERVAL = "1h"
LOG_PATH = "dimo_snapshots.jsonl"
CHUNK = 15                      # signals per history query

# Signals never requested or logged. Location is excluded for privacy.
SKIP_PREFIXES = ("currentLocation",)

# --- Health thresholds -------------------------------------------------------
# Rough, general-purpose values. Check your owner's manual and adjust.
STALE_HOURS = 48                # no data for this long -> warn
DTC_RECENT_HOURS = 48           # trouble codes newer than this count as active
BATTERY_NOW_MIN_V = 12.0        # single 12V reading below this -> warn
BATTERY_AVG_MIN_V = 12.3        # 24h average 12V below this -> warn
COOLANT_MAX_C = 110             # coolant hotter than this -> warn
COOLANT_WARM_C = 80             # coolant never reaching this in 24h -> possible stuck-open thermostat
INTAKE_MAX_C = 70               # intake air hotter than this -> warn
FUEL_TRIM_MAX_PCT = 10          # |long-term fuel trim| above this -> warn
TIRE_MIN_KPA = 210              # ~30 psi. Your door-jamb placard has the real number.
TIRE_SPREAD_KPA = 35            # ~5 psi difference between tires -> warn
FUEL_LOW_PCT = 15


def setting(name, default=None):
    """Environment variable if set, otherwise the value in dimo_config.py."""
    value = os.environ.get(name) or getattr(dimo_config, name, None) or default
    if not value:
        sys.exit(f"Missing setting: {name}. Set it in dimo_config.py or as an environment variable.")
    return str(value)


METRIC = setting("DIMO_UNITS", "imperial").lower().startswith("m")


def is_num(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def temp(c):
    return f"{c:.0f}°C" if METRIC else f"{c * 9 / 5 + 32:.0f}°F"


def pressure(kpa):
    return f"{kpa:.0f} kPa" if METRIC else f"{kpa * 0.145038:.0f} psi"


def distance(km):
    return f"{km:.0f} km" if METRIC else f"{km * 0.621371:.0f} miles"


# --- DIMO API ----------------------------------------------------------------

def gql(dimo, query, jwt):
    resp = dimo.telemetry.query(query, jwt)
    if resp.get("errors"):
        raise RuntimeError(resp["errors"])
    return resp["data"]


def get_vehicle_jwt(dimo, token_id):
    auth = dimo.auth.get_dev_jwt(
        client_id=setting("DIMO_CLIENT_ID"),
        domain=setting("DIMO_DOMAIN"),
        private_key=setting("DIMO_API_KEY"),
    )
    # No privileges listed: the SDK uses whatever the owner shared with your license.
    return dimo.token_exchange.exchange(auth["access_token"], token_id)["token"]


def vehicle_info(dimo, token_id):
    try:
        q = "{ vehicle(tokenId: %d) { definition { make model year } } }" % token_id
        d = dimo.identity.query(q)["data"]["vehicle"]["definition"]
        return f"{d['year']} {d['make']} {d['model']}"
    except Exception:
        return f"Vehicle #{token_id}"


def available_signals(dimo, token_id, jwt):
    data = gql(dimo, "{ availableSignals(tokenId: %d) }" % token_id, jwt)
    return sorted(n for n in data["availableSignals"] or [] if not n.startswith(SKIP_PREFIXES))


def fetch_latest(dimo, token_id, jwt, names):
    """Try everything in one query; fall back to one at a time if that errors."""
    def build(ns):
        body = " ".join(f"{n} {{ timestamp value }}" for n in ns)
        return "{ signalsLatest(tokenId: %d) { lastSeen %s } }" % (token_id, body)

    try:
        return gql(dimo, build(names), jwt)["signalsLatest"], []
    except Exception:
        merged, failed = {}, []
        for n in names:
            try:
                merged.update(gql(dimo, build([n]), jwt)["signalsLatest"])
            except Exception:
                failed.append(n)
        return merged, failed


def fetch_history(dimo, token_id, jwt, numeric_names):
    """Min/avg/max per signal over the last HISTORY_HOURS."""
    now = datetime.now(timezone.utc)
    frm = (now - timedelta(hours=HISTORY_HOURS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    to = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    stats = {}

    for i in range(0, len(numeric_names), CHUNK):
        chunk = numeric_names[i:i + CHUNK]
        fields = " ".join(
            f"{n}_min: {n}(agg: MIN) {n}_avg: {n}(agg: AVG) {n}_max: {n}(agg: MAX)"
            for n in chunk
        )
        q = ('{ signals(tokenId: %d, from: "%s", to: "%s", interval: "%s") '
             '{ timestamp %s } }' % (token_id, frm, to, HISTORY_INTERVAL, fields))
        try:
            rows = gql(dimo, q, jwt)["signals"] or []
        except Exception:
            continue
        for n in chunk:
            mins = [r[f"{n}_min"] for r in rows if is_num(r.get(f"{n}_min"))]
            avgs = [r[f"{n}_avg"] for r in rows if is_num(r.get(f"{n}_avg"))]
            maxs = [r[f"{n}_max"] for r in rows if is_num(r.get(f"{n}_max"))]
            if avgs:
                stats[n] = {"min": min(mins), "avg": sum(avgs) / len(avgs), "max": max(maxs)}
    return stats


def age_hours(ts):
    try:
        t = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        return (datetime.now(timezone.utc) - t).total_seconds() / 3600
    except (AttributeError, ValueError):
        return None


# --- Health checks -----------------------------------------------------------

def health_checks(vals, last_seen, history, stamps):
    flags = []
    v = vals.get

    seen_age = age_hours(last_seen)
    if seen_age is not None and seen_age > STALE_HOURS:
        flags.append(f"No data for {seen_age / 24:.0f} days. Everything below may be stale.")

    # DIMO keeps the last code it ever saw, so only flag it if it's recent.
    dtcs = v("obdDTCList")
    dtc_age = age_hours(stamps.get("obdDTCList"))
    if dtcs and dtc_age is not None and dtc_age < DTC_RECENT_HOURS:
        flags.append(f"Trouble codes reported in the last {DTC_RECENT_HOURS}h: {dtcs}")

    mil = v("obdDistanceWithMIL")
    if is_num(mil) and mil > 0:
        flags.append(f"Check-engine light has been on for about {distance(mil)} of driving.")

    # Many newer cars use "smart" charging, so running voltage can swing a lot.
    # The 24h average says more than any single reading.
    batt = v("lowVoltageBatteryCurrentVoltage")
    if is_num(batt) and batt < BATTERY_NOW_MIN_V:
        flags.append(f"12V battery reads {batt:.1f}V right now (low if the engine is off).")
    bh = history.get("lowVoltageBatteryCurrentVoltage")
    if bh and bh["avg"] < BATTERY_AVG_MIN_V:
        flags.append(f"12V battery averaged {bh['avg']:.1f}V over {HISTORY_HOURS}h. Worth a load test.")

    ect = v("powertrainCombustionEngineECT")
    if is_num(ect) and ect > COOLANT_MAX_C:
        flags.append(f"Coolant temperature {temp(ect)} is high.")
    eh = history.get("powertrainCombustionEngineECT")
    if eh and eh["max"] < COOLANT_WARM_C:
        flags.append(f"Coolant never passed {temp(eh['max'])} in {HISTORY_HOURS}h. "
                     "Could just be short trips, but a stuck-open thermostat looks like this.")

    iat = v("obdIntakeTemp")
    if is_num(iat) and iat > INTAKE_MAX_C:
        flags.append(f"Intake air temperature {temp(iat)} is high.")

    for name in ("obdLongTermFuelTrim1", "obdLongTermFuelTrim2"):
        t = v(name)
        if is_num(t) and abs(t) > FUEL_TRIM_MAX_PCT:
            flags.append(f"{name} at {t:.1f}% (possible vacuum leak, fuel delivery, or sensor issue).")

    tires = [v(k) for k in (
        "chassisAxleRow1WheelLeftTirePressure",
        "chassisAxleRow1WheelRightTirePressure",
        "chassisAxleRow2WheelLeftTirePressure",
        "chassisAxleRow2WheelRightTirePressure",
    ) if is_num(v(k))]
    if tires:
        lo, hi = min(tires), max(tires)
        if lo < TIRE_MIN_KPA:
            flags.append(f"Lowest tire pressure is {pressure(lo)}.")
        if hi - lo > TIRE_SPREAD_KPA:
            flags.append(f"Tire pressures differ by {pressure(hi - lo)} between wheels.")

    fuel = v("powertrainFuelSystemRelativeLevel")
    if is_num(fuel) and fuel < FUEL_LOW_PCT:
        flags.append(f"Fuel level at {fuel:.0f}%.")

    return flags


def notes_for(vals, history, stamps):
    """Informational lines that aren't problems."""
    notes = []

    dtcs = vals.get("obdDTCList")
    ts = stamps.get("obdDTCList")
    dtc_age = age_hours(ts)
    if dtcs and dtc_age is not None and dtc_age >= DTC_RECENT_HOURS:
        notes.append(f"Last trouble code ever reported: {dtcs} on {ts[:10]} "
                     f"({dtc_age / 24:.0f} days ago). Not currently active.")

    # Turbocharged engines only: manifold pressure above barometric pressure is boost.
    mp = history.get("obdMAP")
    baro = vals.get("obdBarometricPressure")
    if mp and is_num(baro) and mp["max"] > baro:
        notes.append(f"Peak manifold pressure above atmospheric in the last {HISTORY_HOURS}h: "
                     f"{pressure(mp['max'] - baro)} (boost, if the engine is turbocharged).")

    load = history.get("obdEngineLoad")
    if load:
        notes.append(f"Engine load over {HISTORY_HOURS}h: avg {load['avg']:.0f}%, peak {load['max']:.0f}%.")
    return notes


# --- Main --------------------------------------------------------------------

def main():
    token_id = int(setting("DIMO_TOKEN_ID"))
    dimo = DIMO("Production")
    jwt = get_vehicle_jwt(dimo, token_id)

    names = available_signals(dimo, token_id, jwt)
    latest, failed = fetch_latest(dimo, token_id, jwt, names)
    last_seen = latest.get("lastSeen")

    vals, stamps = {}, {}
    for n in names:
        item = latest.get(n)
        if isinstance(item, dict) and item.get("value") is not None:
            vals[n] = item["value"]
            stamps[n] = item.get("timestamp")

    numeric = [n for n, x in vals.items() if is_num(x)]
    history = fetch_history(dimo, token_id, jwt, numeric)
    flags = health_checks(vals, last_seen, history, stamps)
    notes = notes_for(vals, history, stamps)

    print(f"\n=== {vehicle_info(dimo, token_id)} ===")
    print(f"Last seen: {last_seen}")
    print(f"Signals available: {len(names)} | with data: {len(vals)}\n")

    print("--- Health flags ---")
    print("\n".join(f"! {f}" for f in flags) if flags else "None triggered.")

    if notes:
        print("\n--- Notes ---")
        print("\n".join(f"- {n}" for n in notes))

    print(f"\n--- Latest values, raw DIMO units (with {HISTORY_HOURS}h min / avg / max) ---")
    for n in sorted(vals):
        h = history.get(n)
        extra = f"   [{h['min']:.2f} / {h['avg']:.2f} / {h['max']:.2f}]" if h else ""
        print(f"{n}: {vals[n]}{extra}")

    if failed:
        print(f"\nCould not query: {', '.join(failed)}")

    snapshot = {
        "pulled_at": datetime.now(timezone.utc).isoformat(),
        "token_id": token_id,
        "last_seen": last_seen,
        "latest": vals,
        "timestamps": stamps,
        "history": history,
        "flags": flags,
        "notes": notes,
    }
    with open(LOG_PATH, "a") as fh:
        fh.write(json.dumps(snapshot) + "\n")
    print(f"\nSnapshot appended to {LOG_PATH}")


if __name__ == "__main__":
    main()
