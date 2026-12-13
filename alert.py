import os, sys, json, requests
from datetime import datetime
from zoneinfo import ZoneInfo

THRESHOLD = 10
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
        return s.get("baseline", {}), set(s.get("alerted", []))
    except Exception:
        return {}, set()

def save_state(baseline, alerted):
    json.dump({"baseline": baseline, "alerted": sorted(alerted)}, open(STATE_FILE, "w"))

def parse_odds(comp):
    odds = comp.get("odds") or []
    if not odds:
        return None
    parts = odds[0].get("details", "").split()
    if len(parts) != 2 or parts[0] == "EVEN":
        return None
    return parts[0], parts[1].lstrip("-")

def main():
    debug = len(sys.argv) > 1 and sys.argv[1] == "debug"
    now = datetime.now(ZoneInfo("America/New_York"))
    baseline, alerted = load_state()
    all_ids = set()
    seen = []

    for label, url, days, h1, h2, max_period, pname in LEAGUES:
        in_window = (days is None or now.weekday() in days) and h1 <= now.hour < h2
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

            if state != "in" or not in_window or game_id in alerted:
                continue
            period = status.get("period", 0)
            b = baseline.get(game_id)
            if period > max_period or not b or b["abbr"] not in teams:
                continue

            fav = teams[b["abbr"]]
            other = [c for a, c in teams.items() if a != b["abbr"]][0]
            fav_score = int(fav.get("score", 0))
            oth_score = int(other.get("score", 0))
            deficit = oth_score - fav_score

            if deficit >= THRESHOLD:
                clock = status.get("displayClock", "")
                send(f"[{label}] {fav['team']['displayName']} (favored by {b['spread']}) trail "
                     f"{other['team']['displayName']} {fav_score}-{oth_score}, "
                     f"{pname}{period} {clock}. Down {deficit}.")
                alerted.add(game_id)

    if debug:
        send("Test: bot is connected.\n" + "\n".join(seen))

    baseline = {k: v for k, v in baseline.items() if k in all_ids}
    alerted = {a for a in alerted if a in all_ids}
    save_state(baseline, alerted)

main()
