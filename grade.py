# Grades each type of ping on real Polymarket prices and fits the comeback win-rate model.
# Writes grades.json (used by alert.py) and texts a weekly summary.
import os, json, gzip, math
from datetime import datetime
import numpy as np
T = dict(NBA=2880, CBB=2400, NFL=3600, CFB=3600)
TH = dict(NBA=10, CBB=10, NFL=7, CFB=10)
LIVE = "2026-12-24"   # games from here on were not used to pick the plays
MIN_N = 40   # below this, use the all-league group of the same size instead
fee = lambda p: .05 * p * (1 - p)
ts = lambda s: datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()

def load(n):
    return json.load(gzip.open("research/" + n + ".json.gz"))["rows"]

def feats(sp, d, f):
    return [1, sp, sp * f, d, d * (1 - f), f]

def fit(l, rows, before="9999"):
    X, y = [], []
    for r in rows:
        if r["t"][:10] >= before:
            continue
        for s in r["sn"]:
            if s["rem"] > 0:
                X.append(feats(r["sp"], s["d"], s["rem"] / T[l]))
                y.append(r["fm"] > 0)
    X, y = np.array(X, float), np.array(y, float)
    w = np.zeros(X.shape[1])
    for _ in range(30):
        p = 1 / (1 + np.exp(-X @ w))
        w += np.linalg.solve(X.T @ (X * (p * (1 - p))[:, None]) + 1e-3 * np.eye(len(w)), X.T @ (y - p) - 1e-3 * w)
    return [round(float(v), 6) for v in w]

def ret(b, tp=None):
    c = b["p"] + .01
    c += fee(c)
    if tp:
        for q in b["path"][1:]:
            if q >= min(.97, b["p"] + tp):
                return (q - c) / c      # resting limit sell: no fee
    return (b["win"] - c) / c

def bets(l, rows):
    R, out = {r["id"]: r for r in rows}, []
    for x in load(l + "_prices"):
        r = R.get(x["id"])
        s = next((s for s in r["sn"] if s["D"] == TH[l]), None) if r else None
        if not s or not s["wall"]:
            continue
        t, sp = ts(s["wall"]) - x["A"] + 60, None
        for m in x["m"]:
            h = [q for q in m["h"] if q[0] >= t]
            if len(h) < 3 or h[0][0] > t + 420:
                continue
            b = dict(l=l, size="big" if r["sp"] > 5 else "small", k=m["k"], p=h[0][1], date=r["t"][:10], path=[q[1] for q in h], win=r["fm"] + (m["line"] or 0) > 0)
            if m["k"] == "m" and .1 < b["p"] < .9:
                out.append(b)
            if m["k"] == "s" and l in ("NBA", "NFL") and .35 <= b["p"] <= .65 and (sp is None or abs(b["p"] - .5) < abs(sp["p"] - .5)):
                sp = b
        if sp:
            out.append(sp)
    return out

def stat(bs):
    n = len(bs)
    if n < 5:
        return dict(n=n, g="C")
    h, c = np.array([ret(b) for b in bs]), np.array([ret(b, .15) for b in bs])
    hm, hs, cm, cs = h.mean(), h.std() / n ** .5, c.mean(), c.std() / n ** .5
    if n >= 150 and cm - 2 * cs > 0 and hm > 0:
        g = "A"
    elif hm + 2 * hs < 0 or (cm + 2 * cs < 0 and hm < 0):
        g = "D"
    elif hm > 0 and cm > 0:
        g = "B"
    else:
        g = "C"
    return dict(n=n, g=g, price=round(100 * float(np.mean([b["p"] for b in bs])), 1), win=round(100 * float(np.mean([b["win"] for b in bs])), 1),
                hold=round(100 * hm, 1), hold_se=round(100 * hs, 1), cash15=round(100 * cm, 1), cash15_se=round(100 * cs, 1))

def main():
    allb, out = [], dict(updated=datetime.utcnow().strftime("%Y-%m-%d"), model={}, groups={})
    for l in T:
        rows = load(l)
        out["model"][l] = fit(l, rows)
        allb += bets(l, rows)
    for k in "ms":
        for size in ("big", "small"):
            pool = stat([b for b in allb if b["k"] == k and b["size"] == size])
            out["groups"]["ALL_" + size + "_" + k] = pool
            for l in T:
                s = stat([b for b in allb if b["k"] == k and b["size"] == size and b["l"] == l])
                s["own"] = s["n"] >= MIN_N
                if not s["own"]:
                    s["g"] = pool["g"]
                out["groups"][l + "_" + size + "_" + k] = s
    lead = [dict(b, p=1 - b["p"], path=[1 - q for q in b["path"]], win=not b["win"]) for b in allb if b["l"] == "CBB" and b["size"] == "small" and b["k"] == "m"]
    favs = [b for b in allb if b["l"] == "NBA" and b["size"] == "big" and b["k"] == "m"]
    out["groups"]["CBB_lead_m"] = dict(stat(lead), own=True)
    for key, bs in (("CBB_lead_m", lead), ("NBA_big_m", favs)):   # no A until it wins on new games
        r = [ret(b, .15) for b in bs if b["date"] >= LIVE]
        if out["groups"][key]["g"] == "A" and (len(r) < 50 or sum(r) <= 0):
            out["groups"][key]["g"] = "B"
    old = {}
    try:
        old = json.load(open("grades.json"))["groups"]
    except Exception:
        pass
    json.dump(out, open("grades.json", "w"), indent=1)
    new = [b for b in favs + lead if b["date"] >= LIVE]
    lines = ["Weekly system check (" + out["updated"] + ")", "THE PLAYS since Dec 24 (new games, the real test):"]
    for nm, g in (("NBA favorites", favs), ("College leaders", lead)):
        r = [ret(b, .15) for b in g if b["date"] >= LIVE]
        lines.append(nm + ": " + (format(100 * sum(r) / len(r), "+.0f") + "% on " + str(len(r)) + " plays" if r else "no plays yet"))
    r = np.array([ret(b, .15) for b in new])
    n, avg = len(r), (100 * r.mean() if len(r) else 0)
    if n >= 50 and avg <= -5:
        v = "STOP. The plays are losing on new games."
    elif n >= 200 and avg >= 5:
        v = "Results support moving to $75."
    elif n >= 100 and avg >= 5:
        v = "Results support moving to $50."
    elif n >= 100:
        v = "Stay at $35. Not enough edge to size up."
    else:
        v = "Stay at $35. " + str(100 - n) + " more plays before sizing up."
    lines += ["Bet size: " + v, "", "All types since Oct 24, selling at +15c:"]
    for key, s in out["groups"].items():
        l, size, k = key.split("_")
        if l == "ALL" or not s.get("own"):
            continue
        was = old.get(key, {}).get("g")
        if size == "lead":
            lines.append(s["g"] + "  CBB leader over a favorite of 5 or less: " + format(s["cash15"], "+.0f") + "% on " + str(s["n"]) + " games")
            continue
        lines.append(s["g"] + (" (was " + was + ")" if was and was != s["g"] else "") + "  " + l + (" favorites over 5, " if size == "big" else " favorites 5 or less, ")
                     + ("moneyline" if k == "m" else "spread") + ": " + format(s["cash15"], "+.0f") + "% on " + str(s["n"]) + " games")
    lines.append("A = edge has held up. B = ahead, not proven. C = no edge found. D = loses money.")
    msg = "\n".join(lines)
    print(msg)
    if os.environ.get("TELEGRAM_TOKEN"):
        import requests
        requests.post("https://api.telegram.org/bot" + os.environ["TELEGRAM_TOKEN"] + "/sendMessage",
                      data={"chat_id": os.environ["TELEGRAM_CHAT_ID"], "text": msg}, timeout=15)

if __name__ == "__main__":
    main()
