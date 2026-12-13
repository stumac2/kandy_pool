#!/usr/bin/env python3
"""Nightly backup of the Kandy Pool League (Firestore -> JSON in this repo).

- backups/latest.json and backups/YYYY-MM-DD.json: full copy of players and matches
- winners.json: monthly winners, locked in once a month has finished (never overwritten)

Uses only the Python standard library and Firestore's public read access.
"""
import json, os, urllib.request, datetime

PROJECT = "kandy-pool"
BASE = f"https://firestore.googleapis.com/v1/projects/{PROJECT}/databases/(default)/documents"
KL = datetime.timezone(datetime.timedelta(hours=8))
DAY_START_HOUR = 4          # league day runs 4am-4am
MIN_GAMES = 10              # same rule as the app's prize / monthly winners


def val(v):
    (t, x), = v.items()
    if t == "integerValue": return int(x)
    if t == "doubleValue": return float(x)
    if t == "booleanValue": return bool(x)
    if t == "nullValue": return None
    if t == "mapValue": return {k: val(y) for k, y in x.get("fields", {}).items()}
    if t == "arrayValue": return [val(y) for y in x.get("values", [])]
    return x


def fetch(coll):
    out, token = [], None
    while True:
        url = f"{BASE}/{coll}?pageSize=300" + (f"&pageToken={token}" if token else "")
        with urllib.request.urlopen(url, timeout=60) as r:
            data = json.load(r)
        for d in data.get("documents", []):
            rec = {k: val(v) for k, v in d.get("fields", {}).items()}
            rec["id"] = d["name"].rsplit("/", 1)[-1]
            out.append(rec)
        token = data.get("nextPageToken")
        if not token:
            return out


def league_date(ts_ms):
    t = datetime.datetime.fromtimestamp(ts_ms / 1000, KL) - datetime.timedelta(hours=DAY_START_HOUR)
    return t.strftime("%Y-%m-%d")


def match_date(m):
    """Mirror of matchDate() in index.html."""
    ts = m.get("ts")
    if ts:
        cal = datetime.datetime.fromtimestamp(ts / 1000, KL).strftime("%Y-%m-%d")
        if m.get("date") in (cal, league_date(ts)):
            return league_date(ts)
    return m.get("date")


def month_winner(players, matches, ym, game):
    rows = []
    for p in players:
        ms = [m for m in matches
              if (m.get("g") == "9") == (game == "9") and not m.get("d")
              and p["id"] in (m.get("w"), m.get("l")) and (match_date(m) or "").startswith(ym)]
        if len(ms) < MIN_GAMES:
            continue
        w = sum(1 for m in ms if m.get("w") == p["id"])
        rows.append((w / len(ms), w, -(len(ms) - w), p, len(ms)))
    if not rows:
        return None
    rows.sort(key=lambda r: (r[0], r[1], r[2]), reverse=True)
    ratio, w, negl, p, g = rows[0]
    return {"id": p["id"], "name": p.get("name"), "wins": w, "losses": -negl, "games": g}


# ---------- Monthly awards (mirror of monthAwards() in index.html) ----------
AWARDS = [("giant", "🗡️", "Giant Killer"), ("upset", "😱", "Upset of the Month"), ("streak", "🔥", "Hot Streak"),
          ("improved", "📈", "Most Improved"), ("iron", "🎱", "Iron Man"), ("rookie", "🌟", "Rookie of the Month")]


def is_d(m): return bool(m.get("d"))
def game_of(m): return "9" if m.get("g") == "9" else "8"
def win_ids(m): return [m.get("w1"), m.get("w2")] if is_d(m) else [m.get("w")]
def lose_ids(m): return [m.get("l1"), m.get("l2")] if is_d(m) else [m.get("l")]


def sorted_matches(matches):
    return sorted(matches, key=lambda m: (match_date(m) or "", m.get("ts") or 0))


def fmt_day(d):
    y, mo, dd = map(int, d.split("-"))
    return datetime.date(y, mo, dd).strftime("%b %-d, %Y")


def month_awards(players, matches, ym):
    names = {p["id"]: p.get("name", p["id"]) for p in players}
    nm = lambda i: names.get(i, "?")
    allm = sorted_matches(matches)
    R, pre, post = {}, {}, {}
    for m in allm:
        if game_of(m) != "8" or is_d(m):
            continue
        a, b = R.get(m["w"], 1000), R.get(m["l"], 1000)
        ea = 1 / (1 + 10 ** ((b - a) / 400))
        pre[m["id"]] = {"w": a, "l": b}
        R[m["w"]], R[m["l"]] = a + 32 * (1 - ea), b - 32 * (1 - ea)
        post[m["id"]] = {"w": R[m["w"]], "l": R[m["l"]]}
    in_month = lambda m: (match_date(m) or "")[:7] == ym
    M8 = [m for m in allm if game_of(m) == "8" and not is_d(m) and in_month(m)]
    out = {}
    # Giant Killer
    gk = {}
    for m in M8:
        g = pre[m["id"]]["l"] - pre[m["id"]]["w"]
        if g >= 50:
            e = gk.setdefault(m["w"], [0, 0]); e[0] += 1; e[1] += g
    if gk:
        top = sorted(gk, key=lambda i: (-gk[i][0], -gk[i][1], nm(i).lower()))[0]
        out["giant"] = (top, f"{gk[top][0]} win{'' if gk[top][0] == 1 else 's'} over higher-rated players")
    # Upset
    up = None
    for m in M8:
        g = pre[m["id"]]["l"] - pre[m["id"]]["w"]
        if g > 0 and (not up or g > up[1]):
            up = (m, g)
    if up:
        out["upset"] = (up[0]["w"], f"beat {nm(up[0]['l'])} ({round(up[1])} Elo higher) on {fmt_day(match_date(up[0]))}")
    # Hot Streak
    st = {}
    for m in M8:
        for i in (m["w"], m["l"]):
            e = st.setdefault(i, {"cur": 0, "best": 0, "wins": 0})
            if m["w"] == i:
                e["cur"] += 1; e["wins"] += 1; e["best"] = max(e["best"], e["cur"])
            else:
                e["cur"] = 0
    c = [i for i in st if st[i]["best"] >= 3]
    if c:
        top = sorted(c, key=lambda i: (-st[i]["best"], -st[i]["wins"], nm(i).lower()))[0]
        out["streak"] = (top, f"{st[top]['best']} wins in a row")
    # Most Improved
    games, first, last = {}, {}, {}
    for m in M8:
        for i in (m["w"], m["l"]):
            games[i] = games.get(i, 0) + 1
            side = "w" if m["w"] == i else "l"
            first.setdefault(i, pre[m["id"]][side]); last[i] = post[m["id"]][side]
    imp = [(i, last[i] - first[i]) for i in games if games[i] >= MIN_GAMES and last[i] - first[i] > 0]
    if imp:
        top = sorted(imp, key=lambda x: (-x[1], nm(x[0]).lower()))[0]
        out["improved"] = (top[0], f"+{round(top[1])} Elo this month")
    # Iron Man (all league games)
    iron, iron_w = {}, {}
    for m in allm:
        if not in_month(m):
            continue
        for i in win_ids(m) + lose_ids(m):
            iron[i] = iron.get(i, 0) + 1
        for i in win_ids(m):
            iron_w[i] = iron_w.get(i, 0) + 1
    if iron:
        top = sorted(iron, key=lambda i: (-iron[i], -iron_w.get(i, 0), nm(i).lower()))[0]
        out["iron"] = (top, f"{iron[top]} games played")
    # Rookie
    first_seen = {}
    for m in allm:
        for i in win_ids(m) + lose_ids(m):
            first_seen.setdefault(i, match_date(m) or "")
    rk = []
    for i in games:
        if first_seen.get(i, "")[:7] == ym and games[i] >= 5:
            w = sum(1 for m in M8 if m["w"] == i)
            rk.append((i, w, games[i], w / games[i]))
    if rk:
        top = sorted(rk, key=lambda x: (-x[3], -x[1], nm(x[0]).lower()))[0]
        out["rookie"] = (top[0], f"{round(top[3] * 100)}% win rate from {top[2]} games, first month at Kandy")
    return [{"key": k, "id": out[k][0], "name": nm(out[k][0]), "detail": out[k][1]} for k, _, _ in AWARDS if k in out]


def main():
    players, matches = fetch("players"), fetch("matches")
    now = datetime.datetime.now(KL) - datetime.timedelta(hours=DAY_START_HOUR)
    snap = {"saved_at": datetime.datetime.now(KL).isoformat(timespec="seconds"),
            "players": sorted(players, key=lambda p: p["id"]),
            "matches": sorted(matches, key=lambda m: (m.get("ts") or 0, m["id"]))}
    os.makedirs("backups", exist_ok=True)
    body = json.dumps(snap, indent=1, ensure_ascii=False)
    for name in ("latest.json", f"{now:%Y-%m-%d}.json"):
        with open(os.path.join("backups", name), "w", encoding="utf-8") as f:
            f.write(body)

    # Lock in winners for every finished month that isn't already recorded
    try:
        with open("winners.json", encoding="utf-8") as f:
            winners = json.load(f)
    except FileNotFoundError:
        winners = {}
    cur = f"{now:%Y-%m}"
    months = sorted({(match_date(m) or "")[:7] for m in matches if match_date(m)})
    for ym in months:
        if ym < cur and ym in winners and "awards" not in winners[ym]:
            winners[ym]["awards"] = month_awards(players, matches, ym)
        if ym >= cur or ym in winners:
            continue
        winners[ym] = {g: month_winner(players, matches, ym, g) for g in ("8", "9")}
        winners[ym]["awards"] = month_awards(players, matches, ym)
        print("locked winners for", ym, winners[ym])
    with open("winners.json", "w", encoding="utf-8") as f:
        json.dump(dict(sorted(winners.items())), f, indent=1, ensure_ascii=False)
    print(f"backed up {len(players)} players, {len(matches)} matches")


if __name__ == "__main__":
    main()
