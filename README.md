# DIMO Vehicle Monitor

Small Python scripts that watch a car through the [DIMO](https://dimo.org) telemetry API:

- **`dimo_watch.py`** notices when the car reports a *new* diagnostic trouble code (check-engine code)
  and saves what the car was doing around that moment: how long the engine had been running, outside
  and coolant temperature, fuel level, whether there was a fill-up in the two hours before, and any
  highway driving (speed, RPM, throttle) in the 20 minutes before. That context is often what you need
  to make sense of an intermittent fault that has cleared by the time you get to a scan tool.
- **`dimo_health.py`** takes a full snapshot of every signal the car reports, with 24-hour
  min / average / max, and flags things worth a look: low 12V battery, high or never-warm coolant,
  low or uneven tire pressures, fuel trims out of range, recent trouble codes, and the check-engine light.

A GitHub Actions workflow runs both on a schedule for free and opens a GitHub issue when a new trouble
code shows up, so you get an email without running anything yourself.

The scripts only read data. They never send commands to the vehicle, and they never request location.

## What you need

- A car connected to DIMO, for example with an OBD-II device or a supported connected-car integration.
  Which signals you get depends on the connection: an OBD device gives standard OBD data (and sometimes
  tire pressures), but not every car reports every signal.
- A free DIMO developer license, created in the [DIMO Developer Console](https://console.dimo.org).
- Python 3.10 or newer.

## 1. Set up DIMO access

The [DIMO developer docs](https://docs.dimo.org/developer-docs) have the current steps and screenshots.
In outline:

1. Sign in to the [DIMO Developer Console](https://console.dimo.org) and create a developer license.
2. On the license, **generate an API key** and copy it somewhere safe. This is your `DIMO_API_KEY`.
3. Add a **redirect URI** (`http://localhost:3000` works). This is your `DIMO_DOMAIN`.
4. Copy the license's **client ID** (it starts with `0x`). This is your `DIMO_CLIENT_ID`.
5. **Share your vehicle with the license.** The owner has to grant the license permission to read the
   vehicle's data. Sharing basic, non-location telemetry is enough for these scripts.
6. Find the vehicle's **token ID** (a number). This is your `DIMO_TOKEN_ID`.

## 2. Run it on your computer

```bash
git clone https://github.com/<you>/<this-repo>.git
```

```bash
cd <this-repo>
```

```bash
pip install -r requirements.txt
```

```bash
cp dimo_config.example.py dimo_config.py
```

Open `dimo_config.py` and fill in your four values. It is listed in `.gitignore`, so it won't be committed.
You can also set the same names as environment variables instead; they take priority over the file.

Then:

```bash
python dimo_health.py
```

```bash
python dimo_watch.py
```

To look at the conditions around any past moment (UTC), for example a time you remember the
check-engine light coming on:

```bash
python dimo_watch.py --at 2026-06-15T18:30:00Z
```

## 3. Run it automatically with GitHub Actions

The workflow in `.github/workflows/dimo-monitor.yml` runs the watcher every hour and the health snapshot
once a day (13:03 UTC), on GitHub's servers.

> **Use a private repository.** In a public repository, workflow logs, issues and branches are visible
> to everyone, and they would contain your car's data. Click **Use this template → Create a new
> repository** and choose **Private**. (A fork of a public repository can't be made private.) The
> workflow skips itself in public repositories as a safety net.

1. Create your own **private** copy of this repository.
2. In your copy, open **Settings → Secrets and variables → Actions**.
3. On the **Secrets** tab, add `DIMO_API_KEY`.
4. On the **Variables** tab, add `DIMO_CLIENT_ID`, `DIMO_DOMAIN` and `DIMO_TOKEN_ID`.
   Optionally add `DIMO_UNITS` (`imperial` or `metric`, default `imperial`) and `DIMO_VEHICLE_NAME`
   (used in issue titles, e.g. `the Civic`).
5. Open the **Actions** tab, enable workflows if asked, pick **DIMO monitor**, and click **Run workflow**
   to test it. The run summary shows the output.

How it behaves:

- State and logs live on a separate `data` branch (`dimo_watch_state.json`, `dimo_dtc_events.jsonl`,
  `dimo_snapshots.jsonl`), so your main branch stays clean. The workflow creates that branch on its first run.
- When a **new** trouble code appears, it opens an issue with the conditions around it. Turn on GitHub
  notifications for the repository to get these by email or on your phone.
- The very first run records whatever code DIMO is already holding without opening an issue, so you
  aren't alerted about something old.
- **Run workflow** has an optional *at* field: give it a UTC time to analyze that moment instead.
- Private repositories on the free plan get a monthly allowance of Actions minutes. Each run takes
  about a minute, so hourly fits comfortably. Don't schedule it much more often than that.

## Reading the results

- **DIMO keeps the last trouble code it ever saw.** Always check the timestamp. A code from weeks ago is
  history, not an active fault. The health snapshot only flags codes from the last 48 hours.
- Every event in `dimo_dtc_events.jsonl` is stored in metric units (°C, km/h), whatever `DIMO_UNITS` says.
  Comparing several events side by side is the useful part: does the code keep showing up after a
  fill-up, at highway speed, on cold mornings, after a certain run time?
- The health thresholds are rough, general-purpose values. They are at the top of `dimo_health.py`
  (for example `TIRE_MIN_KPA`, `COOLANT_MAX_C`). Check your owner's manual and door-jamb placard and
  adjust them for your car.
- The `Latest values` section of the health report prints raw DIMO values in DIMO's units (metric).

## Customizing

- **Signals around a code:** edit `SIGNALS` in `dimo_watch.py`. Names come from DIMO's telemetry schema;
  `python dimo_health.py` lists every signal your car actually reports.
- **Window and thresholds:** `LOOKBACK_MIN`, `FILLUP_JUMP_PCT`, `HIGHWAY_KMH` and friends at the top of
  `dimo_watch.py`.
- **Schedule:** the `cron` lines in the workflow. If you change the daily one, change the matching
  `github.event.schedule == '...'` check in the *Daily health snapshot* step too.

## Privacy and security

- Never commit `dimo_config.py` or your API key. In GitHub, keep the key in a repository **secret**.
- Location signals are excluded from the health snapshot on purpose, and the watcher never asks for them.
  You only need to share non-location telemetry with your developer license.
- The scripts are read-only and never send commands to the car.

## Disclaimer

Not affiliated with DIMO. This is a hobby tool, not a diagnosis: use it to collect clues, and have a
qualified mechanic look at anything that matters for safety.

## License

[MIT](LICENSE)
