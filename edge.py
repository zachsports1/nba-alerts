# Pregame test: Polymarket moneyline price vs sportsbook odds (vig removed), all games since late October.
import os, json, gzip
src = open("research.py").read()
exec(src[:src.rindex("\nmain()")])

def ml_of(o, side):
    t = o.get(side) or {}
    c = ((t.get("close") or {}).get("moneyLine") or {}).get("american")
    p = ((t.get("open") or {}).get("moneyLine") or {}).get("american")
    f = lambda v: None if v in (None, "", "OFF") else float(str(v).replace("+", "").replace("EVEN", "100"))
    return [f(t.get("moneyLine")), f(c), f(p)]

def one(a):
    e, g = a
    try:
        gid, t0 = g["id"], ts(g["t"])
        s, l = cfg["p"].split("/")
        o = get(C + s + "/leagues/" + l + "/events/" + gid + "/competitions/" + gid + "/odds?limit=30", 3) or {}
        bk = [dict(b=(x.get("provider") or {}).get("name"), h=ml_of(x, "homeTeamOdds"), a=ml_of(x, "awayTeamOdds")) for x in o.get("items", [])]
        m = next((m for m in e["ms"] if m["k"] == "moneyline"), None)
        if not bk or not m:
            bump("no odds" if not bk else "no ml")
            return None
        hn = e["tm"][g["hi"]]
        an = e["tm"][1 - g["hi"]]
        k = 0 if sim(m["o"][0], hn) - sim(m["o"][0], an) > sim(m["o"][1], hn) - sim(m["o"][1], an) else 1
        A = int(t0) - 6 * 3600
        s = series(m["tok"][k], A, int(t0) + 900)
        return dict(id=gid, t=g["t"], home=g["home"], away=g["away"], hs=g["hs"], as_=g["as"], v=round(m["v"]), bk=bk, A=A, h=s["h"], slug=e["slug"])
    except Exception as x:
        bump("err " + type(x).__name__ + str(x)[:50])
        return None

def games(d):
    js = get(S + cfg["p"] + "/scoreboard?dates=" + d.strftime("%Y%m%d") + "&limit=400" + cfg["q"])
    out = []
    for e in (js or {}).get("events", []):
        if e["status"]["type"].get("completed"):
            c = {x["homeAway"]: x for x in e["competitions"][0]["competitors"]}
            out.append(dict(id=e["id"], t=e["date"], home=c["home"]["team"]["displayName"], away=c["away"]["team"]["displayName"],
                            hs=int(c["home"]["score"]), **{"as": int(c["away"]["score"])}))
    return out

ds, d = [], PM_START
while d < date.today():
    ds.append(d)
    d += timedelta(days=1)
with ThreadPoolExecutor(8) as ex:
    gs = {g["id"]: g for r in ex.map(games, ds) for g in r}
    evs = [e for r in ex.map(pm_day, ds + [date.today()]) for e in r]
pairs = []
for g in gs.values():
    t0, best, bs = ts(g["t"]), None, 0
    for e in evs:
        if abs(e["st"] - t0) > 4 * 3600:
            continue
        for i in (0, 1):
            s1, s2 = sim(g["home"], e["tm"][i]), sim(g["away"], e["tm"][1 - i])
            if min(s1, s2) > .75 and s1 + s2 > bs:
                best, bs, hi = e, s1 + s2, i
    if best:
        pairs.append((best, dict(g, hi=hi)))
print(LG, "games", len(gs), "events", len(evs), "matched", len(pairs), flush=True)
with ThreadPoolExecutor(12) as ex:
    rows = [x for x in ex.map(one, pairs) if x]
os.makedirs("research", exist_ok=True)
with gzip.open("research/" + LG + "_edge.json.gz", "wt") as f:
    json.dump(dict(rows=rows, stat=stat), f, separators=(",", ":"))
print("rows", len(rows), json.dumps(stat), flush=True)
