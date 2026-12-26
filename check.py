"""One pass: check today's bets on FotMob and send ntfy pings (kick-off, WIN, game over).
Runs in GitHub Actions every 5 min during match hours, or on the laptop.
Never repeats a ping: it reads the topic's recent history first.
Config: bets.json (decrypted from bets.json.enc in the workflow). NTFY_TOPIC env var.
"""
import datetime as dt, json, os, re, sys, time, urllib.request, pathlib
sys.stdout.reconfigure(encoding="utf-8")

HERE = pathlib.Path(__file__).parent
TOPIC = os.environ.get("NTFY_TOPIC") or (HERE / ".ntfy-topic").read_text().strip()
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131 Safari/537.36"}
CFG = json.loads((HERE / "bets.json").read_text(encoding="utf-8"))


def get(url):
    return urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=30).read().decode("utf-8", "replace")


def fetch(slug):
    # 26 Dec fix: "#id" is ignored by the server and both games between two teams share one slug, so load the exact game by id
    path = f"match/{slug.split('#')[1]}" if "#" in slug else f"matches/{slug}"
    h = get(f"https://www.fotmob.com/en-GB/{path}?t={int(time.time())}")
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', h, re.S)
    return json.loads(m.group(1))["props"]["pageProps"]


def players(p):
    out = {}
    for pl in (p.get("content", {}).get("playerStats") or {}).values():
        flat = {}
        for g in pl.get("stats") or []:
            for k, v in (g.get("stats") or {}).items():
                flat[k] = (v.get("stat") or {}).get("value")
        out[pl.get("name", "")] = flat
    return out


def team_stat(p, title):
    for g in (((p.get("content", {}).get("stats") or {}).get("Periods") or {}).get("All") or {}).get("stats") or []:
        for s in g.get("stats") or []:
            if s.get("title") == title and s.get("stats"):
                return [float(x or 0) for x in s["stats"][:2]]
    return None


def side(p, rx):
    return 0 if re.search(rx, p["header"]["teams"][0].get("name", ""), re.I) else 1


def leg_state(leg, P):
    """leg = [kind, match, ...]. Returns hit | miss | void | open."""
    kind, p = leg[0], P[leg[1]]
    st = p["header"]["status"]
    fin = bool(st.get("finished"))
    sc = [int(t.get("score") or 0) for t in p["header"]["teams"]]
    if kind == "p":  # ["p", match, player_regex, [stat keys], n]
        hits = [v for k, v in players(p).items() if re.search(leg[2], k, re.I)]
        if not hits:
            return "void" if fin else "open"
        val = next((hits[0][k] for k in leg[3] if hits[0].get(k) is not None), 0) or 0
        return "hit" if float(val) >= leg[4] else ("miss" if fin else "open")
    if kind == "t":  # ["t", match, team_regex, stat title, n]
        v = team_stat(p, leg[3])
        return "hit" if v and v[side(p, leg[2])] >= leg[4] else ("miss" if fin else "open")
    if kind == "tu":  # ["tu", match, null, stat title, limit]  total must stay under limit
        v = team_stat(p, leg[3])
        return "miss" if v and sum(v) >= leg[4] else ("hit" if fin else "open")
    if kind == "goals_over":  # ["goals_over", match, n]
        return "hit" if sum(sc) >= leg[2] else ("miss" if fin else "open")
    if kind == "btts":
        return "hit" if min(sc) > 0 else ("miss" if fin else "open")
    if kind == "btts_no":
        return "miss" if min(sc) > 0 else ("hit" if fin else "open")
    if kind == "win":  # ["win", match, team_regex]
        if not fin:
            return "open"
        s = side(p, leg[2]); return "hit" if sc[s] > sc[1 - s] else "miss"
    if kind == "dc":  # double chance: ["dc", match, team_regex] team wins or draws
        if not fin:
            return "open"
        s = side(p, leg[2]); return "hit" if sc[s] >= sc[1 - s] else "miss"
    if kind == "h1shot":  # ["h1shot", match, player_regex]
        shots = (p.get("content", {}).get("shotmap") or {}).get("shots") or []
        if any(re.search(leg[2], s.get("playerName", ""), re.I) and s.get("period") == "FirstHalf" for s in shots):
            return "hit"
        ev = ((p.get("content", {}).get("matchFacts") or {}).get("events") or {}).get("events") or []
        return "miss" if fin or any(e.get("type") == "Half" for e in ev) else "open"
    return "open"


def history():
    try:
        raw = get(f"https://ntfy.sh/{TOPIC}/json?poll=1&since=12h")
        return [json.loads(l).get("message", "") for l in raw.splitlines() if l.strip()]
    except Exception as e:
        print("history failed:", e)
        return None


def notify(msg, title, tags, priority="default"):
    req = urllib.request.Request(f"https://ntfy.sh/{TOPIC}", data=msg.encode("utf-8"),
                                 headers={"Title": title, "Tags": tags, "Priority": priority})
    urllib.request.urlopen(req, timeout=20)
    print("SENT:", msg)


def main():
    hist = history()
    if hist is None:
        return  # can't check for repeats, so send nothing this pass
    seen = lambda key: any(key in m for m in hist)
    P = {}
    for k, slug in CFG["matches"].items():
        try:
            P[k] = fetch(slug)
        except Exception as e:
            print("fetch failed", k, e)
    for k, label in CFG.get("games", {}).items():
        if k not in P:
            continue
        st = P[k]["header"]["status"]
        mins = re.sub(r"\D", "", str((st.get("liveTime") or {}).get("short") or ""))
        early = mins != "" and int(mins) <= 20  # no stale "kicked off" ping if the check starts late
        if st.get("started") and not st.get("finished") and early and not seen(f"{label} has kicked off"):
            notify(f"{label} has kicked off. Bets are on. Close the app, I'll ping you if one wins.", "Kick-off", "soccer")
        try:  # 24 Dec fix: history only covers 12h, so old finished games re-pinged every day
            ko = dt.datetime.fromisoformat(str(st.get("utcTime")).replace("Z", "+00:00"))
            recent = dt.datetime.now(dt.timezone.utc) - ko < dt.timedelta(hours=6)
        except Exception:
            recent = False
        if st.get("finished") and recent and not seen(f"{label} has finished"):
            notify(f"{label} has finished. Bets settled. Come back and say 'results' to review.", "Game over", "checkered_flag")
    for b in CFG["bets"]:
        if b.get("placed") is False or any(l[1] not in P for l in b["legs"]):
            continue
        states = [leg_state(l, P) for l in b["legs"]]
        live = [s for s in states if s != "void"]
        print(b["name"], states)
        if live and all(s == "hit" for s in live) and not seen(f"{b['name']} has WON"):
            notify(f"{b['name']} has WON: {b['ret']}. Check your app!", "BET WON", "moneybag", "high")


if __name__ == "__main__":
    main()
