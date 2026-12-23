import os, sys, json, time, math, difflib, requests
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

THRESHOLD = 10
NFL_THRESHOLD = 7  # NFL alerts at 7+ behind
CLOSE = 6          # "close" = favorite down this many or more, but under THRESHOLD
MIN_SPREAD = {"NFL": -1, "CFB": 6, "NBA": 5, "CBB": 0}  # favorite must be favored by MORE than this
STAKE = 35         # flat bet size shown on PLAY pings
MAX_DEFICIT = {"CBB": 14}  # no alert if the favorite is down MORE than this (15+ down at half almost never wins)
HEARTBEAT_MIN = 60 # minutes between status pings
STATE_FILE = "state.json"
TOKEN = os.environ["TELEGRAM_TOKEN"]
CHAT = os.environ["TELEGRAM_CHAT_ID"]
BASE = "https://site.api.espn.com/apis/site/v2/sports/"

# label, url, days (Python weekday, Mon=0..Sun=6; None = every day),
# first hour, last hour (ET, end exclusive), last period to alert in, period name
LEAGUES = [
    ("NFL", BASE + "football/nfl/scoreboard", None, 13, 24, 2, "Q"),
    ("CFB", BASE + "football/college-football/scoreboard?groups=80&limit=200", None, 11, 24, 2, "Q"),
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
        return s.get("baseline", {}), set(s.get("alerted", [])), s.get("last_hb", 0), s.get("prep_date", "")
    except Exception:
        return {}, set(), 0, ""

def save_state(baseline, alerted, last_hb, prep_date):
    json.dump({"baseline": baseline, "alerted": sorted(alerted), "last_hb": last_hb,
               "prep_date": prep_date}, open(STATE_FILE, "w"))

def parse_odds(comp):
    odds = comp.get("odds") or []
    if not odds:
        return None
    parts = odds[0].get("details", "").split()
    if len(parts) != 2 or parts[0] == "EVEN":
        return None
    return parts[0], parts[1].lstrip("-")

# ---- grades and live prices (grades.json is rebuilt every week by grade.py) ----
SERIES = {"NBA": "10345", "CBB": "10470", "NFL": "12185", "CFB": "12756"}
GAME_SEC = {"NBA": (4, 720), "CBB": (2, 1200), "NFL": (4, 900), "CFB": (4, 900)}
WORDS = {"A": "edge has held up", "B": "ahead so far, not proven", "C": "no edge found", "D": "has lost money, skip"}

def win_rate(label, spread, deficit, period, clock):
    try:
        w = json.load(open("grades.json"))["model"][label]
        n, sec = GAME_SEC[label]
        c = [float(x) for x in clock.split(":")]
        left = max(0, n - period) * sec + (c[0] * 60 + c[1] if len(c) == 2 else c[0])
        f = left / (n * sec)
        x = [1, spread, spread * f, deficit, deficit * (1 - f), f]
        return 1 / (1 + math.exp(-sum(a * b for a, b in zip(w, x))))
    except Exception as e:
        print("win_rate", e)
        return None

def grade(label, spread, kind):
    try:
        size = "big" if spread > 5 else "small"
        return json.load(open("grades.json"))["groups"][label + "_" + size + "_" + kind]["g"]
    except Exception as e:
        print("grade", e)
        return "C"

def like(a, b):
    a, b = a.lower(), b.lower()
    return difflib.SequenceMatcher(None, a, b).ratio()

def mid(token):
    r = requests.get("https://clob.polymarket.com/midpoint?token_id=" + token, timeout=10)
    return float(r.json()["mid"])

def live_prices(label, fav, dog):
    """Best effort: (favorite moneyline price, (line, price) for the spread nearest 50c)."""
    try:
        now = datetime.utcnow()
        a, b = (now - timedelta(hours=5)).strftime("%Y-%m-%dT%H:%M:%SZ"), (now + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        best, score, idx = None, 1.3, 0
        for off in range(0, 200, 20):
            evs = requests.get("https://gamma-api.polymarket.com/events?series_id=" + SERIES[label] + "&closed=false&limit=20&offset="
                               + str(off) + "&start_time_min=" + a + "&start_time_max=" + b, timeout=20).json()
            for ev in evs:
                tm = ev.get("teams") or []
                if len(tm) != 2:
                    continue
                nm = [[x for x in (t.get("name"), t.get("alias"), (t.get("alias") or "") + " " + (t.get("name") or "")) if x] for t in tm]
                for i in (0, 1):
                    s1, s2 = max(like(fav, x) for x in nm[i]), max(like(dog, x) for x in nm[1 - i])
                    if min(s1, s2) > .6 and s1 + s2 > score:
                        best, score, idx = ev, s1 + s2, i
                        names = (nm[i], nm[1 - i])
            if len(evs) < 20:
                break
        if not best:
            return None, None
        ml, sp = None, None
        for m in best["markets"]:
            kind = m.get("sportsMarketType")
            if kind not in ("moneyline", "spreads") or m.get("closed") or not m.get("clobTokenIds"):
                continue
            if kind == "spreads" and (m.get("marketMetadata") or {}).get("line_family", "full.spread") != "full.spread":
                continue
            o, tok, pr = json.loads(m["outcomes"]), json.loads(m["clobTokenIds"]), json.loads(m.get("outcomePrices") or "[0,0]")
            g = [max(like(x, y) for y in names[0]) - max(like(x, y) for y in names[1]) for x in o]
            k = 0 if g[0] > g[1] else 1
            if kind == "moneyline":
                ml = mid(tok[k])
            elif float(m.get("volumeNum") or 0) > 300:
                p = float(pr[k])
                if sp is None or abs(p - .5) < abs(sp[1] - .5):
                    sp = (m["line"] if k == 0 else -m["line"], p, tok[k])
        try:
            sp = (sp[0], mid(sp[2])) if sp else None
        except Exception:
            sp = None
        return ml, sp
    except Exception as e:
        print("live_prices", e)
        return None, None

def play_type(label, spread):
    """The two bets that held up on real prices. Everything else is a SKIP."""
    if label == "NBA" and spread > 5:
        return "fav"
    if label == "CBB" and spread <= 5:
        return "lead"
    return None

def ping(label, fav, dog, spread, fs, os_, when, period, clock):
    d, kind = os_ - fs, play_type(label, spread)
    if not kind:
        return ("SKIP [" + label + "] " + fav + " (favored by " + format(spread, "g") + ") trail " + dog + " " + str(fs) + "-" + str(os_) + ", " + when
                + ". " + WORDS[grade(label, spread, "m")].capitalize() + ".")
    p = win_rate(label, spread, d, period, clock)
    if kind == "fav":
        team, other, g = fav, dog, grade(label, spread, "m")
        why = "favored by " + format(spread, "g") + ", trail " + dog + " " + str(fs) + "-" + str(os_)
    else:
        team, other, p = dog, fav, (1 - p if p else None)
        why = "lead " + fav + " " + str(os_) + "-" + str(fs)
        try:
            g = json.load(open("grades.json"))["groups"]["CBB_lead_m"]["g"]
        except Exception:
            g = "B"
    ml, _ = live_prices(label, team, other)
    head = "PLAY" if g in "AB" and not (ml and ml > .9) else "SKIP"
    out = [head + " [" + label + "] " + team + " to win", why + ", " + when]
    if ml and head == "PLAY":
        out.append("Price " + str(round(100 * ml)) + "c. Bet $" + str(STAKE) + ", then set a sell limit at " + str(min(97, round(100 * ml) + 15)) + "c")
    elif head == "PLAY":
        out.append("Couldn't get the price. Bet $" + str(STAKE) + ", skip if over 90c, sell limit 15c above what you paid")
    elif ml and ml > .9:
        out.append("Price " + str(round(100 * ml)) + "c is too high")
    if p:
        out.append("Similar teams won " + str(round(100 * p)) + "% in past seasons. Grade " + g + " (" + WORDS[g] + ")")
    return "\n".join(out)

def advice(label, fav, dog, spread, deficit, period, clock):
    gm, gs = grade(label, spread, "m"), grade(label, spread, "s")
    out = ["To win: grade " + gm + " (" + WORDS[gm] + ")", "Spread: grade " + gs + " (" + WORDS[gs] + ")"]
    p = win_rate(label, spread, deficit, period, clock)
    if p:
        out.append("Won " + str(round(100 * p)) + "% of similar past games")
    ml, sp = live_prices(label, fav, dog)
    if ml:
        out.append("Polymarket now: " + str(round(100 * ml)) + "c to win, +15c target " + str(min(97, round(100 * ml) + 15)) + "c")
    if sp and .3 < sp[1] < .7:
        out.append("Spread " + format(sp[0], "+g") + ": " + str(round(100 * sp[1])) + "c")
    return "\n".join(out)

FIRST_RUN = True
TEST = os.environ.get("TEST_PING", "")
LOOP_MINUTES = float(os.environ.get("LOOP_MINUTES", "0"))
POLL_SECONDS = 60

def main():
    global FIRST_RUN
    debug = FIRST_RUN and len(sys.argv) > 1 and sys.argv[1] == "debug"
    FIRST_RUN = False
    now = datetime.now(ZoneInfo("America/New_York"))
    baseline, alerted, last_hb, prep_date = load_state()
    watch = []
    starts = []   # (start time ET, league) of today's games inside the alert hours
    counts = {}
    all_ids = set()
    seen = []
    live_window = False
    live_count = 0
    close_games = []

    for label, url, days, h1, h2, max_period, pname in LEAGUES:
        if label != "NFL":
            h1 = 11  # weekend basketball has daytime games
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
            sd_today = None
            if days is None or now.weekday() in days:
                try:
                    sd = datetime.fromisoformat(ev["date"].replace("Z", "+00:00")).astimezone(now.tzinfo)
                    if sd.date() == now.date() and sd.hour >= h1:
                        starts.append((sd, label))
                        sd_today = sd
                        counts[label] = counts.get(label, 0) + 1
                except Exception:
                    pass
            teams = {c["team"]["abbreviation"]: c for c in comp["competitors"]}
            if debug and len(seen) < 25:
                seen.append(f"  {ev.get('shortName')}: {state}, odds {parse_odds(comp)}")

            if state == "pre":
                fav = parse_odds(comp)
                if fav and fav[0] in teams:
                    baseline[game_id] = {"abbr": fav[0], "spread": fav[1]}
                    if sd_today and float(fav[1]) > MIN_SPREAD[label]:
                        dog = [a for a in teams if a != fav[0]][0]
                        watch.append((sd_today, f"[{label}] {fav[0]} -{fav[1]} vs {dog}, "
                                                f"{sd_today.strftime('%-I:%M %p')}"))
                continue

            if state != "in" or not in_window:
                continue
            live_window = True
            period = status.get("period", 0)
            clock = status.get("displayClock", "")
            b = baseline.get(game_id)
            if not b or b["abbr"] not in teams:
                continue
            if float(b["spread"]) <= MIN_SPREAD[label]:
                continue  # only favorites bigger than the league minimum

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
            if thr <= deficit <= MAX_DEFICIT.get(label, 999):
                send(ping(label, fav['team']['displayName'], other['team']['displayName'], float(b["spread"]), fav_score, oth_score,
                          f"{pname}{period} {clock}", period, clock))
                alerted.add(game_id)

    today = now.strftime("%Y-%m-%d")
    upcoming = [x for x in starts if x[0] > now]
    if upcoming and prep_date != today:
        first = min(upcoming)[0]
        if first - timedelta(minutes=15) <= now:
            games = ", ".join(f"{n} {k}" for k, n in counts.items())
            msg = (f"Let's get it. Here's the stage ({now.strftime('%-I:%M %p')} ET): bot is running. "
                   f"First game {first.strftime('%-I:%M %p')} ET. Games today: {games}.")
            if watch:
                lines = [w[1] for w in sorted(watch)]
                msg += f"\nFavorites I'm watching ({len(lines)}):\n" + "\n".join(lines[:15])
                if len(lines) > 15:
                    msg += f"\n+{len(lines) - 15} more"
            send(msg)
            prep_date = today

    if live_window and time.time() - last_hb >= HEARTBEAT_MIN * 60:
        msg = f"Status {now.strftime('%-I:%M %p')} ET: bot is running. {live_count} tracked games live."
        if close_games:
            msg += "\nGetting close:\n" + "\n".join(close_games)
        else:
            msg += "\nNothing worth a bet right now."
        send(msg)
        last_hb = time.time()

    if debug:
        send("Test: bot is connected.\n" + "\n".join(seen))
        if TEST:
            lab, fv, dg, spd = TEST.split("|")
            send("SAMPLE, not a real alert\n" + ping(lab, fv, dg, float(spd), 19, 30, "3:00 left in the 1st", 1, "3:00"))

    baseline = {k: v for k, v in baseline.items() if k in all_ids}
    alerted = {a for a in alerted if a in all_ids}
    save_state(baseline, alerted, last_hb, prep_date)

end = time.time() + LOOP_MINUTES * 60
while True:
    try:
        main()
    except Exception as e:
        print("error:", e)
    if time.time() + POLL_SECONDS >= end:
        break
    time.sleep(POLL_SECONDS)
