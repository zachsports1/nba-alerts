import os, sys, json, time, requests
from datetime import date, datetime, timedelta
from concurrent.futures import ThreadPoolExecutor
from collections import defaultdict

BASE = "https://site.api.espn.com/apis/site/v2/sports/"

# key: path, scoreboard extra query, min favorite spread (favorite must be favored by MORE than this),
# periods that count as a checkpoint (cumulative after period k), thresholds to report (points behind)
LEAGUES = {
    "NFL":  dict(path="football/nfl", q="", min_spread=0, cps={1: "after Q1", 2: "halftime"}, thr=[7, 10, 14]),
    "CFB":  dict(path="football/college-football", q="&groups=80", min_spread=6, cps={1: "after Q1", 2: "halftime"}, thr=[10, 14, 17]),
    "NBA":  dict(path="basketball/nba", q="", min_spread=5, cps={1: "after Q1", 2: "halftime"}, thr=[10, 15, 20]),
    "CBB":  dict(path="basketball/mens-college-basketball", q="&groups=50", min_spread=5, cps={1: "halftime"}, thr=[10, 15, 20]),
    "WNBA": dict(path="basketball/wnba", q="", min_spread=5, cps={1: "after Q1", 2: "halftime"}, thr=[10, 15]),
    "NHL":  dict(path="hockey/nhl", q="", min_spread=0, cps={1: "after P1", 2: "after P2"}, thr=[1, 2]),
}

START = os.environ.get("START") or "2025-08-25"
END = os.environ.get("END") or (date.today() - timedelta(days=1)).isoformat()
ONLY = [x.strip() for x in (os.environ.get("ONLY") or "").split(",") if x.strip()]
THREADS = int(os.environ.get("THREADS") or "10")

SESSION = requests.Session()
stats = defaultdict(int)


def get(url):
    for attempt in range(4):
        try:
            r = SESSION.get(url, timeout=25)
            if r.status_code == 200:
                return r.json()
            if r.status_code in (429, 500, 502, 503, 504):
                time.sleep(2 * (attempt + 1))
                continue
            stats["http_" + str(r.status_code)] += 1
            return None
        except Exception:
            time.sleep(1 + attempt)
    stats["get_failed"] += 1
    return None


def daterange(a, b):
    d = a
    while d <= b:
        yield d
        d += timedelta(days=1)


def parse_game(ev):
    """Return dict with teams, linescores and final scores for a completed game, else None."""
    try:
        if not ev["status"]["type"].get("completed"):
            return None
        comp = ev["competitions"][0]
        teams = {}
        for c in comp["competitors"]:
            ls = [float(x.get("value", 0)) for x in (c.get("linescores") or [])]
            teams[c["homeAway"]] = {
                "abbr": c["team"].get("abbreviation"),
                "id": str(c["team"].get("id")),
                "score": float(c.get("score", 0)),
                "ls": ls,
            }
        if "home" not in teams or "away" not in teams:
            return None
        return {"id": str(ev["id"]), "home": teams["home"], "away": teams["away"], "date": ev.get("date", "")[:10]}
    except Exception:
        stats["parse_error"] += 1
        return None


def day_games(args):
    key, d = args
    cfg = LEAGUES[key]
    url = BASE + cfg["path"] + "/scoreboard?dates=" + d.strftime("%Y%m%d") + "&limit=400" + cfg["q"]
    js = get(url)
    out = []
    if not js:
        return out
    for ev in js.get("events", []):
        g = parse_game(ev)
        if g:
            out.append(g)
    return out


def trailing_at(g, k):
    """Return (trailing_side, deficit) after k periods, or None if not available / tied."""
    h, a = g["home"]["ls"], g["away"]["ls"]
    if len(h) < k or len(a) < k:
        return None
    hs, as_ = sum(h[:k]), sum(a[:k])
    if hs == as_:
        return None
    return ("home", as_ - hs) if hs < as_ else ("away", hs - as_)


def parse_favorite(js):
    """Return (favorite_abbr, spread_size) from an ESPN summary payload, or None."""
    cands = []
    for pc in js.get("pickcenter") or []:
        cands.append(pc)
    for o in (js.get("odds") or []):
        cands.append(o)
    try:
        for o in js["header"]["competitions"][0].get("odds") or []:
            cands.append(o)
    except Exception:
        pass
    for pc in cands:
        det = (pc.get("details") or "").split()
        if len(det) == 2 and det[0].upper() != "EVEN":
            try:
                return det[0], abs(float(det[1]))
            except Exception:
                pass
    for pc in cands:
        sp = pc.get("spread")
        if sp is None:
            continue
        try:
            sp = float(sp)
        except Exception:
            continue
        h, a = pc.get("homeTeamOdds") or {}, pc.get("awayTeamOdds") or {}
        if h.get("favorite"):
            ab = (h.get("team") or {}).get("abbreviation")
            if ab:
                return ab, abs(sp)
        if a.get("favorite"):
            ab = (a.get("team") or {}).get("abbreviation")
            if ab:
                return ab, abs(sp)
    return None


def fetch_fav(args):
    key, gid = args
    js = get(BASE + LEAGUES[key]["path"] + "/summary?event=" + gid)
    if not js:
        return gid, None
    return gid, parse_favorite(js)


def pct(n, d):
    return "n/a" if d == 0 else str(round(100.0 * n / d, 1)) + "%"


def run_league(key, a, b):
    cfg = LEAGUES[key]
    min_thr = min(cfg["thr"])
    days = list(daterange(a, b))
    with ThreadPoolExecutor(THREADS) as ex:
        per_day = list(ex.map(day_games, [(key, d) for d in days]))
    games = [g for day in per_day for g in day]
    seen, uniq = set(), []
    for g in games:
        if g["id"] not in seen:
            seen.add(g["id"])
            uniq.append(g)
    print(key + ": " + str(len(uniq)) + " completed games found", flush=True)

    cand = []
    for g in uniq:
        for k in cfg["cps"]:
            t = trailing_at(g, k)
            if t and t[1] >= min_thr:
                cand.append(g)
                break
    print(key + ": " + str(len(cand)) + " games where a team trailed by " + str(min_thr) + "+ at a checkpoint", flush=True)

    favs = {}
    with ThreadPoolExecutor(THREADS) as ex:
        for gid, fav in ex.map(fetch_fav, [(key, g["id"]) for g in cand]):
            favs[gid] = fav
    no_odds = sum(1 for g in cand if not favs.get(g["id"]))
    print(key + ": no odds found for " + str(no_odds) + " of " + str(len(cand)) + " candidate games", flush=True)

    rows = []  # one row per (game, checkpoint) where the favorite trailed
    unmatched = 0
    for g in cand:
        fav = favs.get(g["id"])
        if not fav:
            continue
        fav_abbr, spread = fav
        if spread <= cfg["min_spread"]:
            continue
        side = None
        for s in ("home", "away"):
            if g[s]["abbr"] and g[s]["abbr"].upper() == fav_abbr.upper():
                side = s
        if side is None:
            unmatched += 1
            continue
        other = "away" if side == "home" else "home"
        fav_won = g[side]["score"] > g[other]["score"]
        for k, label in cfg["cps"].items():
            t = trailing_at(g, k)
            if t and t[0] == side and t[1] >= min_thr:
                rows.append(dict(league=key, cp=label, deficit=t[1], spread=spread, won=fav_won, date=g["date"], game=g["away"]["abbr"] + "@" + g["home"]["abbr"]))
    print(key + ": " + str(len(rows)) + " favorite-trailing situations; " + str(unmatched) + " games with unmatched team names", flush=True)
    return rows, len(uniq), no_odds


def table(rows, cfg, key):
    lines = []
    lines.append("### " + key + " (favorite favored by more than " + str(cfg["min_spread"]) + ")")
    lines.append("")
    lines.append("| When | Favorite trailing by at least | Situations | Favorite won outright | Win rate |")
    lines.append("|---|---|---|---|---|")
    for k, label in cfg["cps"].items():
        for t in cfg["thr"]:
            sel = [r for r in rows if r["cp"] == label and r["deficit"] >= t]
            w = sum(1 for r in sel if r["won"])
            lines.append("| " + label + " | " + str(t) + " | " + str(len(sel)) + " | " + str(w) + " | " + pct(w, len(sel)) + " |")
    lines.append("")
    # by favorite size, at the main alert threshold
    main_t = cfg["thr"][0]
    sizes = sorted(set([cfg["min_spread"], cfg["min_spread"] + 5, cfg["min_spread"] + 10, cfg["min_spread"] + 20]))
    sizes.append(10000)
    lines.append("By how big the favorite was (trailing by at least " + str(main_t) + "):")
    lines.append("")
    lines.append("| Favorite favored by | Situations | Won outright | Win rate |")
    lines.append("|---|---|---|---|")
    for i in range(len(sizes) - 1):
        lo, hi = sizes[i], sizes[i + 1]
        sel = [r for r in rows if r["deficit"] >= main_t and lo < r["spread"] <= hi]
        w = sum(1 for r in sel if r["won"])
        name = (str(lo) + "-" + str(hi)) if hi < 10000 else (str(lo) + "+")
        lines.append("| " + name + " | " + str(len(sel)) + " | " + str(w) + " | " + pct(w, len(sel)) + " |")
    lines.append("")
    return lines


def main():
    a = datetime.strptime(START, "%Y-%m-%d").date()
    b = datetime.strptime(END, "%Y-%m-%d").date()
    keys = [k for k in LEAGUES if (not ONLY or k in ONLY)]
    all_rows = []
    md = ["# Favorite-trailing backtest", "", "Dates: " + START + " to " + END + ". Measures how often the pregame favorite WON OUTRIGHT after trailing at the end of a period. It does NOT measure Polymarket profit (no historical prices). Deficits are checked only at period ends, so a favorite that was down more mid-period but recovered before the period ended is not counted.", ""]
    for key in keys:
        t0 = time.time()
        rows, total, no_odds = run_league(key, a, b)
        all_rows += rows
        md += table(rows, LEAGUES[key], key)
        md.append("Games found: " + str(total) + ". Candidate games with no odds in ESPN: " + str(no_odds) + ". Run time: " + str(int(time.time() - t0)) + "s.")
        md.append("")
    md.append("Request problems: " + json.dumps(dict(stats)))
    os.makedirs("backtest", exist_ok=True)
    tag = START + "_to_" + END
    open("backtest/results_" + tag + ".md", "w").write("\n".join(md))
    json.dump(all_rows, open("backtest/rows_" + tag + ".json", "w"))
    print("\n".join(md), flush=True)


if __name__ == "__main__":
    main()
