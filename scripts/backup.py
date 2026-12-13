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
        if ym >= cur or ym in winners:
            continue
        winners[ym] = {g: month_winner(players, matches, ym, g) for g in ("8", "9")}
        print("locked winners for", ym, winners[ym])
    with open("winners.json", "w", encoding="utf-8") as f:
        json.dump(dict(sorted(winners.items())), f, indent=1, ensure_ascii=False)
    print(f"backed up {len(players)} players, {len(matches)} matches")


if __name__ == "__main__":
    main()
