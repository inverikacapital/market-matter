"""
Market Matters ticker: triggers "Update market data" (update.yml) at fixed IST times on NSE
trading days, and keeps itself running.

Why: GitHub's cron scheduler often starts jobs hours late or skips them, so the site
missed whole sessions. This job instead stays awake, fires each slot itself, and just
before GitHub's 6-hour job limit it starts the next ticker run (a relay), so the chain
never depends on cron. The cron entries in ticker.yml only restart the chain if it breaks.

Run by .github/workflows/ticker.yml. Needs the `gh` CLI with GH_TOKEN and GH_REPO set.
"""
import json
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

IST = timezone(timedelta(hours=5, minutes=30))
ROOT = Path(__file__).resolve().parent.parent
RUN_FOR = 340 * 60          # hand over well before GitHub's 6-hour (360 min) job limit
SLACK = 20                  # fire 20s after each slot so the slot's prices have landed

# Slots (IST) on every NSE trading day
SLOTS = (["08:00"]                                                   # overnight global cues
         + [f"{9 + (15 + 15 * i) // 60:02d}:{(15 + 15 * i) % 60:02d}" for i in range(27)]  # 09:15 ... 15:45
         + ["16:15", "16:45"]                                        # settled close
         + ["19:15", "19:45", "20:15", "20:45", "21:15"])            # NSE FII/DII release


def log(msg):
    print(f"{datetime.now(IST):%Y-%m-%d %H:%M:%S} IST  {msg}", flush=True)


def holidays():
    try:
        return set(json.loads((ROOT / "market" / "holidays.json").read_text("utf-8")).get("days", {}))
    except Exception:  # noqa: BLE001
        return set()


def trading_day(d, hol):
    return d.weekday() < 5 and d.isoformat() not in hol


def upcoming_slots(now, hol, days=8):
    for k in range(days):
        d = (now + timedelta(days=k)).date()
        if not trading_day(d, hol):
            continue
        for hm in SLOTS:
            h, m = map(int, hm.split(":"))
            t = datetime(d.year, d.month, d.day, h, m, tzinfo=IST)
            if t > now:
                yield t


def gh(*args):
    r = subprocess.run(["gh", *args], capture_output=True, text=True)
    if r.returncode:
        log(f"gh {' '.join(args)} failed: {r.stderr.strip()[:300]}")
    return r


def trigger_update():
    log("-> triggering update")
    gh("workflow", "run", "update.yml", "--ref", "main")


def minutes_since_last_update():
    r = gh("run", "list", "--workflow", "update.yml", "--limit", "1", "--json", "createdAt", "--jq", ".[0].createdAt")
    try:
        last = datetime.fromisoformat(r.stdout.strip().replace("Z", "+00:00"))
        return (datetime.now(timezone.utc) - last).total_seconds() / 60
    except Exception:  # noqa: BLE001
        return 1e9


def in_window(now, hol):
    if not trading_day(now.date(), hol):
        return False
    hm = now.hour * 60 + now.minute
    return 9 * 60 + 15 < hm <= 15 * 60 + 50 or 19 * 60 + 15 < hm <= 21 * 60 + 20


def main():
    started = time.time()
    hol = holidays()
    now = datetime.now(IST)
    log(f"ticker started; {len(hol)} NSE holidays known")

    # woke up mid-session (e.g. after a late start)? catch up now, unless an update ran very recently
    if in_window(now, hol) and minutes_since_last_update() > 10:
        trigger_update()

    for slot in upcoming_slots(now, hol):
        if slot.timestamp() - started > RUN_FOR:
            break
        wait = slot.timestamp() + SLACK - time.time()
        if wait > 0:
            time.sleep(wait)
        trigger_update()

    # nothing more to fire in this run: stay up until the hand-over point (overnight / weekends),
    # otherwise each run would immediately start the next one in a tight loop
    rest = started + RUN_FOR - time.time()
    if rest > 0:
        log(f"no more slots in this run; waiting {rest / 60:.0f} min before handing over")
        time.sleep(rest)

    # relay: start the next ticker run so the chain keeps going without relying on cron
    log("handing over to the next ticker run")
    if gh("workflow", "run", "ticker.yml", "--ref", "main").returncode:
        sys.exit(1)   # make the failure visible in Actions; the cron backups will restart the chain


if __name__ == "__main__":
    main()
