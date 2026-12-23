# Multi-season study of favorites that fall behind early.
# ESPN: play-by-play, win odds, pregame spread. Polymarket: real price history (about the last 60 days).
import os, re, json, gzip, time, threading, unicodedata, difflib, requests
from datetime import date, datetime, timedelta, timezone
from concurrent.futures import ThreadPoolExecutor
S = "https://site.api.espn.com/apis/site/v2/sports/"
C = "https://sports.core.api.espn.com/v2/sports/"
G = "https://gamma-api.polymarket.com/"
L = {
    "NBA": dict(p="basketball/nba", q="", per=4, sec=720, maxp=2, D=[8, 10, 12, 15], s="10345", mon=[10, 11, 12, 1, 2, 3, 4, 5, 6]),
    "CBB": dict(p="basketball/mens-college-basketball", q="&groups=50", per=2, sec=1200, maxp=1, D=[8, 10, 12, 15], s="10470", mon=[11, 12, 1, 2, 3, 4]),
    "NFL": dict(p="football/nfl", q="", per=4, sec=900, maxp=2, D=[7, 10, 14], s="12185", mon=[9, 10, 11, 12, 1, 2]),
    "CFB": dict(p="football/college-football", q="&groups=80", per=4, sec=900, maxp=2, D=[7, 10, 14], s="12756", mon=[8, 9, 10, 11, 12, 1]),
}
LG = os.environ["LG"]
cfg = L[LG]
START = date.fromisoformat(os.environ.get("START") or "2021-08-25")
PM_START = date.fromisoformat("2026-10-23")
stat = {}
loc = threading.local()

def bump(k, n=1):
    stat[k] = stat.get(k, 0) + n

def get(url, tries=5):
    if not hasattr(loc, "s"):
        loc.s = requests.Session()
    host = url.split("/")[2]
    for i in range(tries):
        try:
            r = loc.s.get(url, timeout=40)
            if r.status_code == 200:
                return r.json()
            bump(host + str(r.status_code))
            if r.status_code in (400, 404, 410):
                return None
        except Exception:
            bump(host + " err")
        time.sleep(1.5 * (i + 1))
    return None

def day(d):
    js = get(S + cfg["p"] + "/scoreboard?dates=" + d.strftime("%Y%m%d") + "&limit=400" + cfg["q"])
    out = []
    for e in (js or {}).get("events", []):
        if e["status"]["type"].get("completed"):
            out.append((e["id"], e["date"]))
    return out

def secs(c):
    try:
        a = c.split(":")
        return float(a[0]) * 60 + float(a[1]) if len(a) == 2 else float(a[0])
    except Exception:
        return 0.0

def spread_of(js, gid):
    # home-side spread (negative = home favored), pregame only
    c = [(x.get("provider") or {}, x.get("spread")) for x in js.get("pickcenter") or []]
    ok = [s for p, s in c if s is not None and "live" not in (p.get("name") or "").lower()]
    if not ok:
        a, b = cfg["p"].split("/")
        o = get(C + a + "/leagues/" + b + "/events/" + gid + "/competitions/" + gid + "/odds?limit=30", 3) or {}
        ok = [x.get("spread") for x in o.get("items", []) if x.get("spread") is not None
              and "live" not in ((x.get("provider") or {}).get("name") or "").lower()]
        ok.sort()
        ok = [ok[len(ok) // 2]] if ok else []
    return float(ok[0]) if ok else None

XS = [10, 15, 20, 30]

def game(a):
    gid, when = a
    try:
        js = get(S + cfg["p"] + "/summary?event=" + gid)
        if not js:
            return None
        pl = js.get("plays")
        if not pl:
            pl = [x for d in (js.get("drives") or {}).get("previous", []) for x in d.get("plays", [])]
        if len(pl) < 60:
            bump("no plays")
            return None
        t = {c["homeAway"]: c for c in js["header"]["competitions"][0]["competitors"]}
        hs, as_ = int(t["home"]["score"]), int(t["away"]["score"])
        wp = {str(w["playId"]): w["homeWinPercentage"] for w in js.get("winprobability") or []}
        P = []
        for x in pl:
            if x.get("homeScore") is None or not x.get("period"):
                continue
            n = x["period"].get("number", 0)
            rem = max(0, cfg["per"] - n) * cfg["sec"] + (secs((x.get("clock") or {}).get("displayValue", "0")) if n <= cfg["per"] else 0)
            P.append((n, rem, x["homeScore"] - x["awayScore"], wp.get(str(x["id"])), x.get("wallclock")))
        half = [p for p in P if p[0] <= cfg["maxp"]]
        if not half or max(abs(p[2]) for p in half) < cfg["D"][0]:
            return None
        sp = spread_of(js, gid)
        if sp is None:
            bump("no spread")
            return None
        if sp == 0:
            return None
        sg = 1 if sp < 0 else -1
        fav, dog = ("home", "away") if sg == 1 else ("away", "home")
        snaps = []
        for D in cfg["D"]:
            i = next((k for k, p in enumerate(P) if p[0] <= cfg["maxp"] and -sg * p[2] >= D), None)
            if i is None:
                break
            j = i
            while j < len(P) - 1 and P[j][3] is None:
                j += 1
            w0 = P[j][3]
            up = dn = None
            if w0 is not None:
                f = [(p[3] if sg == 1 else 1 - p[3]) if p[3] is not None else None for p in P[j:]]
                w0 = f[0]
                up = [next((k for k, v in enumerate(f) if v is not None and v >= w0 + x / 100), -1) for x in XS]
                dn = [next((k for k, v in enumerate(f) if v is not None and v <= w0 - x / 100), -1) for x in XS]
                w0 = round(w0, 4)
            snaps.append(dict(D=D, d=-sg * P[i][2], per=P[i][0], rem=round(P[i][1]), wp=w0, wall=P[i][4],
                              up=up, dn=dn, best=max(sg * p[2] for p in P[i:])))
        if not snaps:
            return None
        nm = {k: t[k]["team"].get("displayName") or t[k]["team"].get("location") for k in t}
        return dict(id=gid, t=when, sp=abs(sp), home=sg == 1, fav=nm[fav], dog=nm[dog], fm=sg * (hs - as_), sn=snaps)
    except Exception as e:
        bump("game error " + type(e).__name__)
        return None

def norm(s):
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    return " ".join(re.sub(r"[^a-z0-9 ]", " ", re.sub(r"\(.*?\)", "", s)).split())

def names(t):
    a, b = norm(t.get("name")), norm(t.get("alias"))
    return {x for x in (a, b, (b + " " + a).strip()) if x}

def sim(espn, ns):
    e = norm(espn)
    return max([difflib.SequenceMatcher(None, e, n).ratio() for n in ns] + [0])

def ts(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00").replace(" ", "T")).timestamp()

def pm_day(d):
    out, off = [], 0
    while True:
        a = d.isoformat() + "T00:00:00Z"
        b = (d + timedelta(days=1)).isoformat() + "T00:00:00Z"
        js = get(G + "events?series_id=" + cfg["s"] + "&closed=true&limit=20&offset=" + str(off) + "&start_time_min=" + a + "&start_time_max=" + b)
        for e in js or []:
            tm = e.get("teams") or []
            if len(tm) != 2 or not e.get("startTime"):
                continue
            ms = []
            for m in e.get("markets", []):
                k = m.get("sportsMarketType")
                if k not in ("moneyline", "spreads") or not m.get("clobTokenIds"):
                    continue
                if k == "spreads" and (m.get("marketMetadata") or {}).get("line_family", "full.spread") != "full.spread":
                    continue
                ms.append(dict(k=k, line=m.get("line"), o=json.loads(m["outcomes"]), tok=json.loads(m["clobTokenIds"]),
                               res=json.loads(m.get("outcomePrices") or "[]"), v=float(m.get("volumeNum") or 0)))
            out.append(dict(slug=e["slug"], st=ts(e["startTime"]), tm=[names(x) for x in tm], ms=ms))
        if not js or len(js) < 20:
            return out
        off += 20

def series(tok, a, b):
    js = get("https://clob.polymarket.com/prices-history?market=" + tok + "&startTs=" + str(a) + "&endTs=" + str(b) + "&fidelity=1", 3)
    h = [(x["t"], x["p"]) for x in (js or {}).get("history", [])]
    src = 1
    if len(h) < 20:
        js = get("https://data-api.polymarket.com/v2/prices-history?token_id=" + tok + "&start=" + str(a) + "&end=" + str(b) + "&resolution_seconds=300", 3)
        h = [(x["timestamp"], x["price"]) for x in (js or {}).get("data", []) if x.get("resolution_seconds") == 300]
        src = 5
    return dict(src=src, h=[[int(t - a), round(float(p), 4)] for t, p in h])

def price(a):
    g, evs = a
    try:
        t0 = ts(g["t"])
        best, bs = None, 0
        for e in evs:
            if abs(e["st"] - t0) > 4 * 3600:
                continue
            for i in (0, 1):
                s1, s2 = sim(g["fav"], e["tm"][i]), sim(g["dog"], e["tm"][1 - i])
                if min(s1, s2) > .6 and s1 + s2 > bs:
                    best, bs, fi = e, s1 + s2, i
        if not best:
            bump("pm unmatched")
            return None
        w = g["sn"][0]["wall"]
        if not w:
            bump("no wallclock")
            return None
        A, B = int(ts(w)) - 900, int(ts(w)) + int(3.4 * 3600)
        fn, dn = best["tm"][fi], best["tm"][1 - fi]
        out = []
        ml = [m for m in best["ms"] if m["k"] == "moneyline"][:1]
        sps = sorted([m for m in best["ms"] if m["k"] == "spreads" and m["v"] >= 300], key=lambda m: -m["v"])[:9]
        for m in ml + sps:
            k = 0 if sim(m["o"][0], fn) - sim(m["o"][0], dn) > sim(m["o"][1], fn) - sim(m["o"][1], dn) else 1
            line = None
            if m["k"] == "spreads":
                line = m["line"] if k == 0 else -m["line"]
            s = series(m["tok"][k], A, B)
            if s["h"]:
                out.append(dict(k=m["k"][0], line=line, v=round(m["v"]), res=m["res"][k] if m["res"] else None, **s))
        return dict(id=g["id"], slug=best["slug"], score=round(bs, 2), A=A, m=out)
    except Exception as e:
        bump("price error " + type(e).__name__ + str(e)[:40])
        return None

def main():
    t0 = time.time()
    end = date.today() - timedelta(days=1)
    ds, d = [], START
    while d <= end:
        if d.month in cfg["mon"]:
            ds.append(d)
        d += timedelta(days=1)
    with ThreadPoolExecutor(16) as ex:
        ids = dict(x for r in ex.map(day, ds) for x in r)
    print(LG, "games", len(ids), int(time.time() - t0), flush=True)
    rows = []
    with ThreadPoolExecutor(24) as ex:
        for n, r in enumerate(ex.map(game, ids.items())):
            if r:
                rows.append(r)
            if n % 1000 == 0:
                print(n, len(rows), int(time.time() - t0), json.dumps(stat), flush=True)
    os.makedirs("research", exist_ok=True)
    with gzip.open("research/" + LG + ".json.gz", "wt") as f:
        json.dump(dict(games=len(ids), rows=rows, stat=stat), f, separators=(",", ":"))
    print("rows", len(rows), json.dumps(stat), flush=True)
    old = []
    try:
        old = json.load(gzip.open("research/" + LG + "_prices.json.gz"))["rows"]   # keep prices Polymarket no longer serves
    except Exception:
        pass
    have = {x["id"] for x in old}
    since = max(PM_START, date.today() - timedelta(days=55))
    rec = [r for r in rows if r["t"][:10] >= since.isoformat() and r["id"] not in have]
    ds, d = [], date.fromisoformat(min([r["t"][:10] for r in rec] or [date.today().isoformat()])) - timedelta(days=1)
    while d <= date.today():
        ds.append(d)
        d += timedelta(days=1)
    with ThreadPoolExecutor(6) as ex:
        evs = [e for r in ex.map(pm_day, ds) for e in r]
    print("polymarket events", len(evs), "recent pings", len(rec), int(time.time() - t0), flush=True)
    with ThreadPoolExecutor(8) as ex:
        pr = old + [x for x in ex.map(price, [(r, evs) for r in rec]) if x]
    with gzip.open("research/" + LG + "_prices.json.gz", "wt") as f:
        json.dump(dict(rows=pr, stat=stat), f, separators=(",", ":"))
    print("priced", len(pr), json.dumps(stat), int(time.time() - t0), flush=True)

main()
