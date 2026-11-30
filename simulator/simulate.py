#!/usr/bin/env python3
"""RF traffic simulator (stdlib only).

Scenarios, run as one timeline against the default rule `rule-ism-high-power`
(2400-2483.5 MHz, > -50 dBm, min_duration_s=10, resolve_after_s=60):

  background  several sensors, quiet signals (out of band, or in band below threshold) -> no alert
  burst       short strong burst at 2462 MHz (< min_duration_s)                         -> no alert
  persistent  strong emitter at 2437 MHz seen by two sensors for --persist-s seconds      -> OPEN alert
  disappear   the persistent emitter stops; background continues                         -> auto-RESOLVED

Usage:
  python simulator/simulate.py --url http://localhost:8088 --rate 1
  python simulator/simulate.py --url http://<vm-ip> --rate 2 --persist-s 30 --resolve-wait 75
"""

import argparse
import json
import random
import sys
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta

SENSORS = {
    "sensor-01": (32.080, 34.780),
    "sensor-02": (32.085, 34.790),
    "sensor-03": (32.070, 34.770),
    "sensor-04": (32.060, 34.800),
    "sensor-05": (32.090, 34.760),
}
PERSISTENT_FREQ = 2437.0
BURST_FREQ = 2462.0


def now_iso(offset_s: float) -> str:
    return (datetime.now(UTC) + timedelta(seconds=offset_s)).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def observation(sensor: str, freq: float, power: float, bw: float, offset_s: float) -> dict:
    lat, lon = SENSORS[sensor]
    return {
        "sensor_id": sensor,
        "timestamp": now_iso(offset_s),
        "frequency_mhz": round(freq, 3),
        "bandwidth_khz": bw,
        "power_dbm": round(power, 1),
        "location": {"lat": lat, "lon": lon},
    }


def background(offset_s: float) -> list[dict]:
    out = []
    for sensor in SENSORS:
        if random.random() < 0.5:  # FM broadcast / cellular: outside every rule band
            out.append(
                observation(
                    sensor, random.choice([98.1, 101.5, 935.2, 1842.6]), random.uniform(-85, -60), 200, offset_s
                )
            )
        else:  # weak in-band noise below the -50 dBm threshold, away from the scenario emitters
            # (an in-band below-threshold report at the emitter's frequency would be a legitimate "reset")
            freq = random.choice([random.uniform(2405, 2430), random.uniform(2444, 2455), random.uniform(2470, 2480)])
            out.append(observation(sensor, freq, random.uniform(-95, -65), 20000, offset_s))
    return out


class Client:
    def __init__(self, url: str):
        self.url = url.rstrip("/")

    def _req(self, method: str, path: str, body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(
            self.url + path, data=data, method=method, headers={"content-type": "application/json"}
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, json.loads(resp.read() or b"null")
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read() or b"null")

    def post(self, batch):
        return self._req("POST", "/api/v1/observations", batch)

    def alerts(self, **params):
        query = "&".join(f"{k}={v}" for k, v in params.items())
        return self._req("GET", f"/api/v1/alerts?{query}")[1]


def banner(title: str, expect: str) -> None:
    print(f"\n=== {title}\n    expected: {expect}", flush=True)


def check(label: str, ok: bool) -> bool:
    print(f"    [{'PASS' if ok else 'FAIL'}] {label}", flush=True)
    return ok


def run_phase(client, seconds, rate, offset_s, extra) -> None:
    """Send background (+ extra(t) observations) every 1/rate seconds for `seconds`."""
    interval = 1.0 / rate
    start = time.monotonic()
    sent = 0
    while (elapsed := time.monotonic() - start) < seconds:
        batch = background(offset_s) + extra(elapsed)
        status, body = client.post(batch)
        if status != 201:
            print(f"    !! ingest failed {status}: {body}", file=sys.stderr)
        sent += len(batch)
        time.sleep(max(0.0, interval - (time.monotonic() - start - elapsed)))
    print(f"    sent {sent} observations in {seconds:.0f}s", flush=True)


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--url", default="http://localhost:8088")
    p.add_argument("--rate", type=float, default=1.0, help="ticks per second (each tick = one batch)")
    p.add_argument("--background-s", type=float, default=8)
    p.add_argument("--burst-s", type=float, default=3, help="must be < rule min_duration_s (10)")
    p.add_argument("--persist-s", type=float, default=20, help="must be > rule min_duration_s (10)")
    p.add_argument("--resolve-wait", type=float, default=75, help="> rule resolve_after_s (60)")
    p.add_argument("--time-offset-s", type=float, default=0, help="shift generated event timestamps")
    args = p.parse_args()
    client = Client(args.url)
    off = args.time_offset_s
    results = []
    since = datetime.now(UTC) - timedelta(seconds=1)

    def new_alerts(freq):
        return [
            a
            for a in client.alerts(limit=200)
            if abs(a["frequency_mhz"] - freq) <= 0.5 and a["first_seen"] >= since.isoformat()[:19]
        ]

    banner("1. background: 5 sensors, quiet / out-of-band signals", "no alert")
    run_phase(client, args.background_s, args.rate, off, lambda t: [])

    banner(f"2. short burst: sensor-02 @ {BURST_FREQ} MHz, -35 dBm for {args.burst_s:.0f}s", "NO alert (too short)")
    run_phase(client, args.burst_s, args.rate, off, lambda t: [observation("sensor-02", BURST_FREQ, -35, 20000, off)])
    run_phase(client, 4, args.rate, off, lambda t: [])  # let the burst settle
    results.append(check("no alert for the burst", new_alerts(BURST_FREQ) == []))

    banner(
        f"3. persistent emitter: sensor-01 + sensor-03 @ {PERSISTENT_FREQ} MHz, ~-38 dBm for {args.persist_s:.0f}s",
        "one OPEN alert after ~10s, deduplicated across both sensors",
    )
    run_phase(
        client,
        args.persist_s,
        args.rate,
        off,
        lambda t: [
            observation(
                "sensor-01", PERSISTENT_FREQ + random.uniform(-0.05, 0.05), random.uniform(-40, -36), 20000, off
            ),
            observation(
                "sensor-03", PERSISTENT_FREQ + random.uniform(-0.05, 0.05), random.uniform(-45, -41), 20000, off
            ),
        ],
    )
    time.sleep(2)
    opened = new_alerts(PERSISTENT_FREQ)
    for a in opened:
        print(
            f"    alert {a['alert_id']} state={a['state']} sensors={a['sensor_ids']} "
            f"occurrences={a['occurrences']} peak={a['peak_power_dbm']} first={a['first_seen']} last={a['last_seen']}"
        )
    results.append(check("exactly one alert opened", len(opened) == 1 and opened[0]["state"] == "OPEN"))
    results.append(
        check("alert has both sensors", bool(opened) and set(opened[0]["sensor_ids"]) == {"sensor-01", "sensor-03"})
    )

    banner(f"4. emitter disappears; background continues for {args.resolve_wait:.0f}s", "alert auto-RESOLVED")
    run_phase(client, args.resolve_wait, args.rate, off, lambda t: [])
    resolved = new_alerts(PERSISTENT_FREQ)
    for a in resolved:
        print(
            f"    alert {a['alert_id']} state={a['state']} resolution={a.get('resolution')} "
            f"resolved_at={a.get('resolved_at')}"
        )
    results.append(
        check(
            "alert auto-resolved",
            bool(resolved) and all(a["state"] == "RESOLVED" and a["resolution"] == "auto" for a in resolved),
        )
    )

    print(f"\n=== SUMMARY: {sum(results)}/{len(results)} expectations met")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
