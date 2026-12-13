import os, sys, json, requests
from datetime import datetime
from zoneinfo import ZoneInfo

THRESHOLD = 10
MAX_PERIOD = 2
ALERT_START, ALERT_END = 12, 18
STATE_FILE = "state.json"
TOKEN = os.environ["TELEGRAM_TOKEN"]
CHAT = os.environ["TELEGRAM_CHAT_ID"]
ESPN = "https://site.api.espn.com/apis/site/v2/sports/football/nfl/scoreboard"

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
    hour = datetime.now(ZoneInfo("America/New_York")).hour
    in_window = ALERT_START <= hour < ALERT_END

    baseline, alerted = load_state()
    data = requests.get(ESPN, timeout=15).json()
    events = data.get("events", [])
    seen = []

    for ev in events:
        status = ev["status"]
        state = status["type"]["state"]
        comp = ev["competitions"][0]
        game_id = ev["id"]
        teams = {c["team"]["abbreviation"]: c for c in comp["competitors"]}
        seen.append(f"{ev.get('shortName')}: {state}, odds {parse_odds(comp)}")

        if state == "pre":
            fav = parse_odds(comp)
            if fav and fav[0] in teams:
                baseline[game_id] = {"abbr": fav[0], "spread": fav[1]}
            continue

        if state != "in" or not in_window or game_id in alerted:
            continue
        period = status.get("period", 0)
        b = baseline.get(game_id)
        if period > MAX_PERIOD or not b or b["abbr"] not in teams:
            continue

        fav = teams[b["abbr"]]
        other = [c for a, c in teams.items() if a != b["abbr"]][0]
        fav_score = int(fav.get("score", 0))
        oth_score = int(other.get("score", 0))
        deficit = oth_score - fav_score

        if deficit >= THRESHOLD:
            clock = status.get("displayClock", "")
            send(f"{fav['team']['displayName']} (favored by {b['spread']}) trail "
                 f"{other['team']['displayName']} {fav_score}-{oth_score}, "
                 f"Q{period} {clock}. Down {deficit}.")
            alerted.add(game_id)

    if debug:
        listing = "\n".join(seen[:16]) if seen else "none found"
        send("Test: bot is connected. NFL games ESPN shows right now:\n" + listing)

    current = {ev["id"] for ev in events}
    baseline = {k: v for k, v in baseline.items() if k in current}
    alerted = {a for a in alerted if a in current}
    save_state(baseline, alerted)

main()
