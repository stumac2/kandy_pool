#!/usr/bin/env python3
"""Send phone notifications when players' positions change on this month's
8 Ball Singles table (the prize table). Run every ~10 minutes by GitHub Actions.

Needs the FIREBASE_SERVICE_ACCOUNT secret (service account JSON). Set DRY_RUN=1 to
print what would be sent without credentials (reads public data, uses a local state file).
"""
import json, os, sys, urllib.request, urllib.error, urllib.parse, datetime
sys.path.insert(0, os.path.dirname(__file__))
from backup import fetch as fetch_public, match_date, KL, DAY_START_HOUR, MIN_GAMES, month_awards, month_winner, AWARDS

PROJECT = "kandy-pool"
BASE = f"https://firestore.googleapis.com/v1/projects/{PROJECT}/databases/(default)/documents"
APP_URL = "https://stumac2.github.io/kandy_pool/"
DRY = os.environ.get("DRY_RUN") == "1"


def auth_token():
    from google.oauth2 import service_account
    from google.auth.transport.requests import Request
    info = json.loads(os.environ["FIREBASE_SERVICE_ACCOUNT"])
    creds = service_account.Credentials.from_service_account_info(info, scopes=[
        "https://www.googleapis.com/auth/datastore",
        "https://www.googleapis.com/auth/firebase.messaging"])
    creds.refresh(Request())
    return creds.token


def call(url, token, data=None, method=None):
    req = urllib.request.Request(url, data=json.dumps(data).encode() if data is not None else None,
                                 headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                                 method=method)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def fetch_auth(coll, token):
    out, page = [], None
    while True:
        st, d = call(f"{BASE}/{coll}?pageSize=300" + (f"&pageToken={page}" if page else ""), token)
        if st == 429:
            print("::warning::Firebase read quota exhausted – skipping this run"); raise SystemExit(0)
        if st != 200:
            raise SystemExit(f"read {coll} failed: {st} {d}")
        for doc in d.get("documents", []):
            rec = {k: list(v.values())[0] for k, v in doc.get("fields", {}).items()}
            rec["id"] = doc["name"].rsplit("/", 1)[-1]
            out.append(rec)
        page = d.get("nextPageToken")
        if not page:
            return out


def standings(players, matches, ym):
    rows = []
    for p in players:
        ms = [m for m in matches if m.get("g") != "9" and not m.get("d")
              and p["id"] in (m.get("w"), m.get("l")) and (match_date(m) or "").startswith(ym)]
        if len(ms) < MIN_GAMES:
            continue
        w = sum(1 for m in ms if m.get("w") == p["id"])
        rows.append((p, w, len(ms) - w, w / len(ms)))
    rows.sort(key=lambda r: (-r[3], -r[1], r[2], (r[0].get("name") or "").lower()))
    return [r[0]["id"] for r in rows]


def ordinal(n):
    return f"{n}{'th' if 11 <= n % 100 <= 13 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def message(pid, prev_order, order, names, month):
    old = prev_order.index(pid) + 1 if pid in prev_order else None
    new = order.index(pid) + 1 if pid in order else None
    if not new or old == new:
        return None
    if not old:
        return f"🎉 You've qualified! You're {ordinal(new)} of {len(order)} on the {month} table."
    if new < old:
        tail = " Top of the table: the Tiger bucket is yours if you hold on! 🍺" if new == 1 else ""
        return f"📈 You're up to {ordinal(new)} on the {month} table (was {ordinal(old)}).{tail}"
    passed = [names.get(i, "Someone") for i in order[:new - 1] if i not in prev_order[:old - 1]]
    tail = f" {' & '.join(passed)} passed you." if passed else ""
    return f"📉 You've dropped to {ordinal(new)} on the {month} table (was {ordinal(old)}).{tail}"


def go_for(tag):
    if tag.startswith("cup-"): return "cup"
    if tag.startswith("pos-"): return "month"
    if tag.startswith(("live-", "follow-")): return "tonight"
    if tag.startswith("awards-"): return "awards"
    return "board"


def send(token, t, body, tag):
    payload = {"message": {"token": t["token"],
                           "data": {"title": "Kandy Pool League", "body": body, "url": APP_URL, "tag": tag, "go": go_for(tag)},
                           "webpush": {"headers": {"Urgency": "high", "TTL": "21600"}}}}
    st, d = call(f"https://fcm.googleapis.com/v1/projects/{PROJECT}/messages:send", token, payload, "POST")
    if st == 200:
        return True
    if st in (404, 400) or "UNREGISTERED" in json.dumps(d):
        print("removing dead token for", t.get("player"), st)
        call(f"{BASE}/pushTokens/{urllib.parse.quote(t['id'], safe='')}", token, None, "DELETE")
    else:
        print("send failed", st, d)
    return False


def welcome_new(token, names):
    """Send a one-off confirmation to phones that just turned notifications on."""
    if DRY:
        return
    docs = run_query(token, {"from": [{"collectionId": "pushTokens"}],
        "where": {"fieldFilter": {"field": {"fieldPath": "welcomed"}, "op": "EQUAL", "value": {"booleanValue": False}}}})
    for d in docs:
        t = {k: list(v.values())[0] for k, v in d.get("fields", {}).items()}
        t["id"] = d["name"].rsplit("/", 1)[-1]
        name = names.get(t.get("player"), "")
        if send(token, t, f"🎱 Notifications are on{(' for ' + name) if name else ''}! We'll let you know what's happening at the Kandy Pool League.", "welcome"):
            doc = urllib.parse.quote(t["id"], safe="")
            call(f"{BASE}/pushTokens/{doc}?updateMask.fieldPaths=welcomed", token,
                 {"fields": {"welcomed": {"booleanValue": True}}}, "PATCH")
            print("welcomed", t.get("player"))


# ---- Kandy Cup (mirror of bracket() in index.html) ----
def seed_order(size):
    o = [1]
    while len(o) < size:
        n = len(o) * 2
        o = [y for x in o for y in (x, n + 1 - x)]
    return o


def round_name(r, R):
    left = R - r
    return {1: "Final", 2: "semi-final", 3: "quarter-final"}.get(left, f"round of {2 ** left}")


UNDECIDED = object()


def bracket(cup):
    import math
    seeds = cup.get("seeds") or []
    n = len(seeds)
    size = 2 ** math.ceil(math.log2(max(2, n)))
    R = int(math.log2(size))
    order = seed_order(size)
    rounds = []
    for r in range(R):
        lst = []
        for m in range(size // 2 ** (r + 1)):
            if r == 0:
                a = seeds[order[2 * m] - 1] if order[2 * m] <= n else None
                b = seeds[order[2 * m + 1] - 1] if order[2 * m + 1] <= n else None
            else:
                a, b = rounds[r - 1][2 * m]["winner"], rounds[r - 1][2 * m + 1]["winner"]
            key = f"{r}-{m}"
            sa, sb = ((cup.get("scores") or {}).get(key) or [0, 0])[:2]
            race = (cup.get("races") or [])[r] if r < len(cup.get("races") or []) else 2
            winner = UNDECIDED
            if a is None and b is not UNDECIDED:
                winner = b
            elif b is None and a is not UNDECIDED:
                winner = a
            elif a not in (None, UNDECIDED) and b not in (None, UNDECIDED):
                if sa >= race: winner = a
                elif sb >= race: winner = b
            ready = a not in (None, UNDECIDED) and b not in (None, UNDECIDED) and winner is UNDECIDED
            lst.append({"key": key, "r": r, "a": a, "b": b, "race": race, "winner": winner, "ready": ready})
        rounds.append(lst)
    return rounds, R


def cup_ready_alerts(names):
    """Return {player: message} for Kandy Cup matches that have become ready."""
    out = {}
    try:
        cups = fetch_public("cups")
    except Exception as e:   # e.g. rules not published yet
        print("::warning::could not read cups:", e)
        cups = []
    for cup in cups:
        if cup.get("status") != "live":
            continue
        rounds, R = bracket(cup)
        for rd in rounds:
            for m in rd:
                if m["ready"]:
                    for me_, opp in ((m["a"], m["b"]), (m["b"], m["a"])):
                        out.setdefault(me_, []).append((f'{cup["id"]}:{m["key"]}',
                            f"🏆 {cup.get('name', 'Kandy Cup')}: your {round_name(m['r'], R)} vs {names.get(opp, 'your opponent')} is ready (race to {m['race']}). Head to the table!"))
    return out


def send_month_end(pym, players, matches, names, token, tokens):
    """Month just finished: tell the champions and award winners."""
    y, mo = map(int, pym.split("-"))
    mname = datetime.date(y, mo, 1).strftime("%B")
    per = {}
    c8 = month_winner(players, matches, pym, "8")
    if c8:
        per.setdefault(c8["id"], []).append(f"🏆 You're the {mname} League Champion! Your free Tiger Beer bucket is waiting at the bar 🍺")
    c9 = month_winner(players, matches, pym, "9")
    if c9:
        per.setdefault(c9["id"], []).append(f"🎱 You're the {mname} 9 Ball Champion!")
    icons = {k: (ic, t) for k, ic, t in AWARDS}
    for a in month_awards(players, matches, pym):
        ic, t = icons[a["key"]]
        per.setdefault(a["id"], []).append(f"{ic} You won {t} for {mname}: {a['detail']}!")
    print("month-end:", json.dumps({names.get(k, k): v for k, v in per.items()}, ensure_ascii=False, indent=1))
    if DRY or not per:
        return
    if tokens is None:
        tokens = fetch_auth("pushTokens", token)
    n = 0
    for t in tokens:
        if t.get("awards", True) is False:
            continue
        msgs = per.get(t.get("player"))
        if msgs and send(token, t, " ".join(msgs) if len(msgs) <= 2 else f"🏅 You won {len(msgs)} awards for {mname}! " + " ".join(msgs[:3]), f"awards-{pym}"):
            n += 1
    print(f"sent {n} month-end notification(s)")


def load_state(token):
    if DRY:
        try:
            return json.load(open("/tmp/notify_state.json"))
        except FileNotFoundError:
            return {}
    st, d = call(f"{BASE}/meta/notifyState", token)
    if st == 429:
        print("::warning::Firebase read quota exhausted – skipping this run"); raise SystemExit(0)
    f = d.get("fields", {}) if st == 200 else {}
    arr = lambda k: [v.get("stringValue") for v in f.get(k, {}).get("arrayValue", {}).get("values", [])]
    return {"ym": f.get("ym", {}).get("stringValue"), "order": arr("order"), "liveDay": f.get("liveDay", {}).get("stringValue"),
            "seen": arr("seen"), "cupSent": arr("cupSent"),
            "lastTs": int(f.get("lastTs", {}).get("integerValue", 0) or 0), "cupStamp": f.get("cupStamp", {}).get("stringValue", "")}


def run_query(token, q):
    st, d = call(f"{BASE}:runQuery", token, {"structuredQuery": q}, "POST")
    if st == 429:
        print("::warning::Firebase read quota exhausted – skipping this run"); raise SystemExit(0)
    if st != 200:
        raise SystemExit(f"query failed: {st} {d}")
    return [r["document"] for r in d if "document" in r]


def quick_check(token, prev, ym):
    """A few cheap reads to decide whether anything changed since the last full run."""
    if not prev.get("ym") or prev.get("ym") != ym or not prev.get("lastTs"):
        return {"changed": True, "cupStamp": prev.get("cupStamp", "")}
    new_games = run_query(token, {"from": [{"collectionId": "matches"}], "limit": 1,
        "where": {"fieldFilter": {"field": {"fieldPath": "ts"}, "op": "GREATER_THAN", "value": {"integerValue": str(prev["lastTs"])}}}})
    live = run_query(token, {"from": [{"collectionId": "cups"}],
        "where": {"fieldFilter": {"field": {"fieldPath": "status"}, "op": "EQUAL", "value": {"stringValue": "live"}}}})
    stamp = ",".join(sorted(c["name"].rsplit("/", 1)[-1] + "@" + c.get("updateTime", "") for c in live))
    new_tokens = run_query(token, {"from": [{"collectionId": "pushTokens"}], "limit": 1,
        "where": {"fieldFilter": {"field": {"fieldPath": "welcomed"}, "op": "EQUAL", "value": {"booleanValue": False}}}})
    changed = bool(new_games) or stamp != prev.get("cupStamp", "") or bool(new_tokens)
    print(f"::notice::quick check: new games={bool(new_games)}, cup change={stamp != prev.get('cupStamp', '')}, new sign-ups={bool(new_tokens)}")
    return {"changed": changed, "cupStamp": stamp}


def main():
    now = datetime.datetime.now(KL) - datetime.timedelta(hours=DAY_START_HOUR)
    ym, month = f"{now:%Y-%m}", f"{now:%B}"
    token = None if DRY else auth_token()
    if not DRY:
        print("::notice::Signed in to Firebase with the service account")
    test = os.environ.get("TEST_PLAYER", "").strip()
    if test and not DRY:
        toks = fetch_auth("pushTokens", token)
        mine = [t for t in toks if test == "all" or t.get("player") == test]
        n = sum(1 for t in mine if send(token, t, "🧪 Test from the Kandy Pool League – notifications are working! 🎱", "test"))
        print(f"::notice::Test: {len(toks)} phone(s) signed up in total, {len(mine)} for '{test}', {n} test notification(s) sent")
        return
    # ---- cheap check first: only read the whole league when something changed ----
    prev = load_state(token)
    quick = None if DRY else quick_check(token, prev, ym)
    if quick is not None and not quick["changed"]:
        print("::notice::no new games, cup scores or sign-ups – nothing to do")
        return
    if not DRY: print("::notice::full read of the league")
    players = fetch_auth("players", token) if not DRY else fetch_public("players")
    matches = fetch_auth("matches", token) if not DRY else fetch_public("matches")
    names = {p["id"]: p.get("name", p["id"]) for p in players}
    order = standings(players, matches, ym)
    welcome_new(token, names)
    cup_alerts = cup_ready_alerts(names)

    state = {"liveDay": prev.get("liveDay") or "", "seen": prev.get("seen") or [], "cupSent": prev.get("cupSent") or [],
             "lastTs": max([int(m.get("ts") or 0) for m in matches] + [0]),
             "cupStamp": (quick or {}).get("cupStamp", prev.get("cupStamp") or "")}

    def save_state():
        if DRY:
            json.dump({"ym": ym, "order": order, "liveDay": state["liveDay"], "seen": state["seen"], "cupSent": state["cupSent"], "lastTs": state["lastTs"], "cupStamp": state["cupStamp"]}, open("/tmp/notify_state.json", "w"))
        else:
            body = {"fields": {"ym": {"stringValue": ym},
                               "liveDay": {"stringValue": state["liveDay"]},
                               "lastTs": {"integerValue": str(state["lastTs"])},
                               "cupStamp": {"stringValue": state["cupStamp"]},
                               "seen": {"arrayValue": {"values": [{"stringValue": i} for i in state["seen"]]}},
                               "cupSent": {"arrayValue": {"values": [{"stringValue": i} for i in state["cupSent"][-300:]]}},
                               "order": {"arrayValue": {"values": [{"stringValue": i} for i in order]}},
                               "updated": {"stringValue": datetime.datetime.now(KL).isoformat(timespec="seconds")}}}
            st, d = call(f"{BASE}/meta/notifyState", token, body, "PATCH")
            if st != 200:
                raise SystemExit(f"save state failed: {st} {d}")

    # Kandy Cup: "your match is ready" (sent once per player per match)
    tokens = None
    pending = {pid: [(k, msg) for k, msg in lst if f"{k}:{pid}" not in state["cupSent"]] for pid, lst in cup_alerts.items()}
    pending = {pid: v for pid, v in pending.items() if v}
    cup_changed = False
    if pending:
        tokens = [] if DRY else fetch_auth("pushTokens", token)
        n = 0
        for t in tokens:
            for k, msg in pending.get(t.get("player"), []):
                if send(token, t, msg, f"cup-{k}"):
                    n += 1
        for pid, lst in pending.items():
            for k, msg in lst:
                print("cup ready:", names.get(pid), "->", msg)
                state["cupSent"].append(f"{k}:{pid}")
        print(f"sent {n} cup alert(s)")
        cup_changed = True

    # "Pool's on at Kandy": once per league night, when the first games appear
    day = f"{now:%Y-%m-%d}"
    tonight = [m for m in matches if match_date(m) == day]
    live_sent = cup_changed
    if tonight and state["liveDay"] != day:
        playing = []
        for m in sorted(tonight, key=lambda m: m.get("ts") or 0):
            for k in ("w", "l", "w1", "w2", "l1", "l2"):
                if m.get(k) and m[k] not in playing:
                    playing.append(m[k])
        who = [names.get(i, "Someone") for i in playing]
        who_txt = " and ".join(who) if len(who) <= 2 else f"{', '.join(who[:2])} and {len(who) - 2} other{'s' if len(who) > 3 else ''}"
        body = f"🎱 Pool's on at Kandy! {who_txt} {'is' if len(who) == 1 else 'are'} playing. Come down and get a game in."
        print("live alert:", body)
        if tokens is None:
            tokens = [] if DRY else fetch_auth("pushTokens", token)
        n = 0
        for t in tokens:
            if t.get("live", True) is False or t.get("player") in playing:
                continue
            if send(token, t, body, f"live-{day}"):
                n += 1
        print(f"sent {n} live alert(s)")
        state["liveDay"] = day
        state["seen"] = []
        live_sent = True
        live_got = {t["id"] for t in tokens if t.get("live", True) is not False and t.get("player") not in playing}
    else:
        live_got = set()

    # Followed players: once per night per player, when they first appear tonight
    if tonight:
        if state["liveDay"] != day:
            state["liveDay"], state["seen"] = day, []
        playing_now = []
        for m in sorted(tonight, key=lambda m: m.get("ts") or 0):
            for k in ("w", "l", "w1", "w2", "l1", "l2"):
                if m.get(k) and m[k] not in playing_now:
                    playing_now.append(m[k])
        new_players = [p for p in playing_now if p not in state["seen"]]
        if new_players:
            if tokens is None:
                tokens = [] if DRY else fetch_auth("pushTokens", token)
            n = 0
            for t in tokens:
                fol = [p for p in new_players if p in (t.get("follow") or []) and p != t.get("player")]
                if not fol:
                    continue
                if t["id"] in live_got:
                    continue  # they just got the "pool's on" alert for tonight
                who = [names.get(p, "Someone") for p in fol]
                body = f"🎱 {' and '.join(who)} {'is' if len(who) == 1 else 'are'} playing at Kandy now."
                if send(token, t, body, f"follow-{day}-{'-'.join(fol)}"):
                    n += 1
            print(f"follow alerts: {n} sent for {[names.get(p) for p in new_players]}")
            state["seen"] = state["seen"] + new_players
            live_sent = True   # make sure state is saved

    if prev.get("ym") != ym:
        if prev.get("ym"):
            send_month_end(prev["ym"], players, matches, names, token, tokens)
        print(f"new month or first run: storing standings for {ym}: {order}")
        return save_state()
    if prev.get("order") == order:
        print("no table change")
        save_state()
        return

    msgs = {pid: message(pid, prev["order"], order, names, month) for pid in names}
    msgs = {k: v for k, v in msgs.items() if v}
    print("changes:", json.dumps(msgs, ensure_ascii=False, indent=1))
    if tokens is None:
        tokens = [] if DRY else fetch_auth("pushTokens", token)
    sent = 0
    for t in tokens:
        if t.get("pos", True) is False:
            continue
        body = msgs.get(t.get("player"))
        if body and send(token, t, body, f"pos-{ym}"):
            sent += 1
    print(f"sent {sent} notification(s)")
    save_state()


if __name__ == "__main__":
    import urllib.parse
    main()
