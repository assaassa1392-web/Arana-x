#!/usr/bin/env python3
"""ARENA X data sync. Runs in GitHub Actions (daily).
Sources: IGDB (Twitch API) for cover/summary/release/platforms/critic aggregate score,
Steam Web API (no key) for current players and official game news.
Secrets needed: TWITCH_CLIENT_ID, TWITCH_CLIENT_SECRET (set as GitHub repository secrets)."""
import json, os, re, sys, time, urllib.request, urllib.parse, datetime, pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent
OUT = ROOT / "data"; OUT.mkdir(exist_ok=True)
CID = os.environ.get("TWITCH_CLIENT_ID", ""); CSEC = os.environ.get("TWITCH_CLIENT_SECRET", "")

def http(url, data=None, headers=None, tries=3):
    for i in range(tries):
        try:
            req = urllib.request.Request(url, data=data, headers=headers or {})
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read().decode("utf8"))
        except Exception as e:
            if i == tries - 1:
                print("  fail", url[:90], e, file=sys.stderr); return None
            time.sleep(1.5 * (i + 1))

def load_catalog():
    s = (ROOT / "index.html").read_text(encoding="utf8")
    m = re.search(r"const CAT_RAW=`(.*?)`;", s, re.S)
    games = []
    for i, line in enumerate(m.group(1).strip().split("\n")):
        p = line.split("|"); games.append({"id": f"g{i}", "name": p[0]})
    return games

def norm(n): return re.sub(r"[^a-z0-9]", "", n.lower())

def igdb_token():
    r = http("https://id.twitch.tv/oauth2/token?" + urllib.parse.urlencode(
        {"client_id": CID, "client_secret": CSEC, "grant_type": "client_credentials"}), data=b"")
    return r["access_token"] if r else None

PLAT = {"M": ("android", "ios"), "P": ("pc", "win", "mac", "linux", "ubuntu"),
        "S": ("playstation", "ps4", "ps5", "ps vita", "psp", "ps3", "ps2", "ps1", "psx"),
        "X": ("xbox", "xone", "xsx", "x360", "series"), "N": ("switch", "nintendo switch")}
def plat_letters(plats):
    out = set()
    for p in plats or []:
        t = ((p.get("abbreviation") or "") + " " + (p.get("name") or "")).lower()
        for L, keys in PLAT.items():
            if any(k in t for k in keys): out.add(L)
    return "".join(L for L in "MPSXN" if L in out)

FIELDS = ("name,summary,first_release_date,cover.image_id,platforms.abbreviation,platforms.name,"
          "aggregated_rating,aggregated_rating_count,rating,rating_count,websites.url")

def igdb_post(tok, body):
    return http("https://api.igdb.com/v4/games", data=body.encode(),
                headers={"Client-ID": CID, "Authorization": "Bearer " + tok, "Accept": "application/json"})

def shape(d):
    steam = None
    for w in d.get("websites") or []:
        m = re.search(r"store\.steampowered\.com/app/(\d+)", w.get("url", ""))
        if m: steam = int(m.group(1)); break
    return {"igdb": d["id"], "cover": (d.get("cover") or {}).get("image_id"),
            "summary": (d.get("summary") or "")[:700],
            "released": d.get("first_release_date"),
            "plats": plat_letters(d.get("platforms")),
            "critic": round(d["aggregated_rating"], 1) if d.get("aggregated_rating") else None,
            "criticN": d.get("aggregated_rating_count") or 0,
            "steam": steam}

def main():
    games = load_catalog()
    prev = {}
    f = OUT / "games.json"
    if f.exists():
        try: prev = json.load(open(f, encoding="utf8")).get("games", {})
        except Exception: prev = {}
    res = {}
    if CID and CSEC:
        tok = igdb_token()
        if not tok: print("IGDB token failed", file=sys.stderr)
        else:
            known = {g["id"]: prev[g["id"]]["igdb"] for g in games if g["id"] in prev and prev[g["id"]].get("igdb")}
            # refresh known ids in batches
            ids = list(known.items())
            for i in range(0, len(ids), 100):
                chunk = ids[i:i + 100]
                body = f"fields {FIELDS}; where id = ({','.join(str(v) for _, v in chunk)}); limit 100;"
                r = igdb_post(tok, body); time.sleep(0.3)
                by = {d["id"]: d for d in (r or [])}
                for gid, iid in chunk:
                    if iid in by: res[gid] = shape(by[iid])
            # search the rest
            for g in games:
                if g["id"] in res: continue
                name = g["name"].replace('"', '')
                r = igdb_post(tok, f'search "{name}"; fields {FIELDS}; limit 8;'); time.sleep(0.28)
                if not r: continue
                best = next((d for d in r if norm(d.get("name", "")) == norm(g["name"])), None)
                if best: res[g["id"]] = shape(best)   # only exact name matches are accepted
            print("igdb matched", len(res), "of", len(games))
    else:
        print("No Twitch secrets: keeping previous IGDB data", file=sys.stderr)
        res = {k: {kk: vv for kk, vv in v.items() if kk not in ("players", "news")} for k, v in prev.items()}

    # Steam: players + news
    month = datetime.date.today().strftime("%Y-%m")
    hf = OUT / "steam_history.json"
    hist = json.load(open(hf, encoding="utf8")) if hf.exists() else {}
    hm = hist.setdefault(month, {})
    for g in games:
        d = res.get(g["id"])
        if not d or not d.get("steam"): continue
        a = d["steam"]
        r = http(f"https://api.steampowered.com/ISteamUserStats/GetNumberOfCurrentPlayers/v1/?appid={a}")
        if r and r.get("response", {}).get("result") == 1:
            n = r["response"]["player_count"]; d["players"] = n
            e = hm.setdefault(g["id"], {"s": 0, "n": 0, "peak": 0}); e["s"] += n; e["n"] += 1; e["peak"] = max(e.get("peak", 0), n)
        r = http(f"https://api.steampowered.com/ISteamNews/GetNewsForApp/v2/?appid={a}&count=3&maxlength=280&feeds=steam_community_announcements")
        items = (r or {}).get("appnews", {}).get("newsitems", [])
        if not items:
            r = http(f"https://api.steampowered.com/ISteamNews/GetNewsForApp/v2/?appid={a}&count=3&maxlength=280")
            items = (r or {}).get("appnews", {}).get("newsitems", [])
        d["news"] = [{"title": x.get("title", ""), "url": x.get("url", ""), "date": x.get("date"),
                      "src": x.get("feedlabel", ""), "text": re.sub(r"\[/?[a-z0-9=_ ]+\]|<[^>]+>", "", x.get("contents", ""))[:280]} for x in items]
        time.sleep(0.15)
    # keep only the last 14 months of history
    for k in sorted(hist)[:-14]: del hist[k]
    json.dump({"updated": int(time.time()), "games": res}, open(f, "w", encoding="utf8"), ensure_ascii=False, separators=(",", ":"))
    json.dump(hist, open(hf, "w", encoding="utf8"), separators=(",", ":"))
    print("done", len(res))

if __name__ == "__main__": main()
