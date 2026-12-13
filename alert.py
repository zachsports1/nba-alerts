import os, sys, json, time, requests
from datetime import datetime
from zoneinfo import ZoneInfo

THRESHOLD = 10
NFL_THRESHOLD = 7  # NFL alerts at 7+ behind
CLOSE = 6          # "close" = favorite down this many or more, but under THRESHOLD
HEARTBEAT_MIN = 28 # minutes between status pings
STATE_FILE = "state.json"
TOKEN = os.environ["TELEGRAM_TOKEN"]
CHAT = os.environ["TELEGRAM_CHAT_ID"]
BASE = "https://site.api.espn.com/apis/site/v2/sports/"

# label, url, days (Python weekday, Mon=0..Sun=6; None = every day),
# first hour, last hour (ET, end exclusive), last period to alert in, period name
LEAGUES = [
    ("NFL", BASE + "football/nfl/scoreboard", [6], 13, 22, 2, "Q"),
    ("NBA", BASE + "basketball/nba/scoreboard", None, 19, 23, 2, "Q"),
    ("CBB", BASE + "basketball/mens-college-basketball/scoreboard?groups=50&limit=200", None, 19, 23, 1, "H"),
]

def send(text):
    requests.post(
        f"https://api.telegram.org/bot{TOKEN}/sendMessage",
        data={"chat_id": CHAT, "text": text}, timeout=15)

def load_state():
    try:
        s = json.load(open(STATE_FILE))
        return s.get("baseline", {}), set(s.get("alerted", [])), s.get("last_hb", 0)
    except Exception:
        return {}, set(), 0

def save_state(baseline, alerted, last_hb):
    json.dump({"baseline": baseline, "alerted": sorted(alerted), "last_hb": last_hb},
              open(STATE_FILE, "w"))

def parse_odds(comp):
    odds = comp.get("odds") or []
    if not odds:
        return None
    parts = odds[0].get("details", "").split()
    if len(parts) != 2 or parts[0] == "EVEN":
        return None
    return parts[0], parts[1].lstrip("-")

FIRST_RUN = True
LOOP_MINUTES = float(os.environ.get("LOOP_MINUTES", "0"))
POLL_SECONDS = 60

def main():
    global FIRST_RUN
    debug = FIRST_RUN and len(sys.argv) > 1 and sys.argv[1] == "debug"
    FIRST_RUN = False
    now = datetime.now(ZoneInfo("America/New_York"))
    baseline, alerted, last_hb = load_state()
    all_ids = set()
    seen = []
    any_window = False
    live_count = 0
    close_games = []

    for label, url, days, h1, h2, max_period, pname in LEAGUES:
        if label != "NFL" and now.weekday() >= 5:
            h1 = 11  # weekend basketball has daytime games
        in_window = (days is None or now.weekday() in days) and h1 <= now.hour < h2
        any_window = any_window or in_window
        try:
            events = requests.get(url, timeout=20).json().get("events", [])
        except Exception as e:
            seen.append(f"{label}: error {e}")
            continue
        seen.append(f"{label}: {len(events)} games")

        for ev in events:
            status = ev["status"]
            state = status["type"]["state"]
            comp = ev["competitions"][0]
            game_id = label + ev["id"]
            all_ids.add(game_id)
            teams = {c["team"]["abbreviation"]: c for c in comp["competitors"]}
            if debug and len(seen) < 25:
                seen.append(f"  {ev.get('shortName')}: {state}, odds {parse_odds(comp)}")

            if state == "pre":
                fav = parse_odds(comp)
                if fav and fav[0] in teams:
                    baseline[game_id] = {"abbr": fav[0], "spread": fav[1]}
                continue

            if state != "in" or not in_window:
                continue
            period = status.get("period", 0)
            clock = status.get("displayClock", "")
            b = baseline.get(game_id)
            if not b or b["abbr"] not in teams:
                continue
            if label != "NFL" and float(b["spread"]) <= 5:
                continue  # basketball: only favorites of more than 5 points

            live_count += 1
            fav = teams[b["abbr"]]
            other = [c for a, c in teams.items() if a != b["abbr"]][0]
            fav_score = int(fav.get("score", 0))
            oth_score = int(other.get("score", 0))
            deficit = oth_score - fav_score

            thr = NFL_THRESHOLD if label == "NFL" else THRESHOLD
            close = thr - 4 if label == "NFL" else CLOSE
            if close <= deficit < thr and period <= max_period:
                close_games.append(f"[{label}] {fav['team']['abbreviation']} (fav -{b['spread']}) "
                                   f"down {deficit}, {pname}{period} {clock}")

            if game_id in alerted or period > max_period:
                continue
            if deficit >= thr:
                send(f"[{label}] {fav['team']['displayName']} (favored by {b['spread']}) trail "
                     f"{other['team']['displayName']} {fav_score}-{oth_score}, "
                     f"{pname}{period} {clock}. Down {deficit}.")
                alerted.add(game_id)

    if any_window and time.time() - last_hb >= HEARTBEAT_MIN * 60:
        msg = f"Status {now.strftime('%-I:%M %p')} ET: bot is running. {live_count} tracked games live."
        if close_games:
            msg += "\nGetting close:\n" + "\n".join(close_games)
        else:
            msg += "\nNothing worth a bet right now."
        send(msg)
        last_hb = time.time()

    if debug:
        send("Test: bot is connected.\n" + "\n".join(seen))

    baseline = {k: v for k, v in baseline.items() if k in all_ids}
    alerted = {a for a in alerted if a in all_ids}
    save_state(baseline, alerted, last_hb)

end = time.time() + LOOP_MINUTES * 60
while True:
    try:
        main()
    except Exception as e:
        print("error:", e)
    if time.time() + POLL_SECONDS >= end:
        break
    time.sleep(POLL_SECONDS)
