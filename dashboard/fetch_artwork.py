"""fetch_artwork.py — cache each real game's Steam cover-art URL.

The dashboard shows a game's header image from Steam's CDN, keyed by AppID.
The old flat path (…/steam/apps/{id}/header.jpg) only resolves for OLDER apps;
newer titles (e.g. Train Sim World 6, AppID 3656800) serve their art from a
content-hashed path that can't be derived from the AppID, so that URL 404s.

The only reliable source of the correct URL is Steam's store API:
    https://store.steampowered.com/api/appdetails?appids={id}&filters=basic
    -> data.header_image

This script resolves those URLs once and caches them in a Game_Art table inside
steam.db. That table is NOT one of the four schema.sql drops, so it SURVIVES a
make_db.py rebuild (AppIDs are stable). app.py reads it at startup; anything not
cached falls back to the legacy flat URL, and the browser swaps a still-missing
image for a placeholder tile.

The run is idempotent and resumable: each row is committed as it resolves, rows
already resolved are skipped, and only transient errors are retried next time.

Usage (from the dashboard/ folder):
    python fetch_artwork.py                 # resolve all games (slow: ~1/sec)
    python fetch_artwork.py --limit 25      # just the first 25 pending (a taste)
    python fetch_artwork.py --only 3656800  # one or more specific AppIDs
    python fetch_artwork.py --delay 1.5     # be gentler on the API
    python fetch_artwork.py --force         # re-resolve even cached rows
    python fetch_artwork.py --status        # print cache coverage and exit

Network calls carry a generic User-Agent only — never any personal detail.
"""

import argparse
import json
import os
import sqlite3
import sys
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(HERE, "steam.db")

API = "https://store.steampowered.com/api/appdetails?appids={}&filters=basic"
# A generic client name — deliberately carries no user or project identity.
USER_AGENT = "steam-dashboard-artwork-fetch/1.0 (+local tool)"

# status values stored per game:
#   ok      -> header_url holds the resolved CDN URL
#   no_app  -> API answered success=false (delisted / not a public app)
#   error   -> a transient failure; retried on the next run


def ensure_table(conn):
    """Create the persistent art cache if it isn't there yet. Kept separate from
    the four schema.sql tables so a make_db.py rebuild doesn't wipe it."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS Game_Art (
            game_id     INTEGER PRIMARY KEY,
            header_url  TEXT,
            status      TEXT NOT NULL,
            fetched_at  TEXT NOT NULL
        )""")
    conn.commit()


def _now():
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def upsert(conn, gid, url, status):
    conn.execute(
        "INSERT INTO Game_Art (game_id, header_url, status, fetched_at) "
        "VALUES (?,?,?,?) ON CONFLICT(game_id) DO UPDATE SET "
        "header_url=excluded.header_url, status=excluded.status, "
        "fetched_at=excluded.fetched_at",
        (int(gid), url, status, _now()))
    conn.commit()


def fetch_one(gid, retries=3, backoff=5.0):
    """Resolve one AppID to (header_url, status). On an HTTP 429 or transient
    network error, back off and retry; give up as status='error' so the next
    run picks it up again."""
    url = API.format(int(gid))
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    for attempt in range(retries):
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                payload = json.load(resp)
            entry = payload.get(str(gid)) or {}
            if not entry.get("success"):
                return None, "no_app"
            header = (entry.get("data") or {}).get("header_image")
            if header:
                return header, "ok"
            return None, "no_app"
        except urllib.error.HTTPError as e:
            if e.code == 429 and attempt < retries - 1:
                wait = backoff * (attempt + 1)
                print(f"    rate-limited (429); waiting {wait:.0f}s", flush=True)
                time.sleep(wait)
                continue
            return None, "error"
        except (urllib.error.URLError, TimeoutError, ValueError, OSError):
            if attempt < retries - 1:
                time.sleep(backoff)
                continue
            return None, "error"
    return None, "error"


def pending_ids(conn, force, only):
    """The game_ids to resolve this run, popular (most-reviewed) first so the
    games most likely to be featured get art soonest."""
    if only:
        return [int(x) for x in only]
    done = set()
    if not force:
        # Skip anything already settled; retry only 'error' rows.
        done = {r[0] for r in conn.execute(
            "SELECT game_id FROM Game_Art WHERE status != 'error'")}
    rows = conn.execute(
        "SELECT game_id FROM Game ORDER BY total_reviews DESC").fetchall()
    return [gid for (gid,) in rows if gid not in done]


def print_status(conn):
    total = conn.execute("SELECT COUNT(*) FROM Game").fetchone()[0]
    rows = dict(conn.execute(
        "SELECT status, COUNT(*) FROM Game_Art GROUP BY status").fetchall())
    print(f"Games: {total}")
    print("Art cache:", ", ".join(f"{k}={v}" for k, v in sorted(rows.items())) or "empty")
    print(f"Games with resolved art: {rows.get('ok', 0)}/{total}")


def main(argv=None):
    ap = argparse.ArgumentParser(description="Cache Steam cover-art URLs into steam.db.")
    ap.add_argument("--db", default=DB_PATH)
    ap.add_argument("--limit", type=int, default=0, help="stop after N network fetches")
    ap.add_argument("--only", nargs="*", help="resolve only these AppIDs")
    ap.add_argument("--delay", type=float, default=1.0, help="seconds between fetches")
    ap.add_argument("--force", action="store_true", help="re-resolve cached rows")
    ap.add_argument("--status", action="store_true", help="print coverage and exit")
    args = ap.parse_args(argv)

    conn = sqlite3.connect(args.db, timeout=30)
    conn.execute("PRAGMA busy_timeout=10000")
    ensure_table(conn)

    if args.status:
        print_status(conn)
        return 0

    todo = pending_ids(conn, args.force, args.only)
    if not todo:
        print("Nothing to do — every game is already cached.")
        print_status(conn)
        return 0

    fetched = ok = failed = 0
    print(f"{len(todo)} game(s) to resolve"
          + (f" (cap {args.limit})" if args.limit else "") + " ...", flush=True)
    for gid in todo:
        if args.limit and fetched >= args.limit:
            break
        url, status = fetch_one(gid)
        upsert(conn, gid, url, status)
        fetched += 1
        if status == "ok":
            ok += 1
        elif status == "error":
            failed += 1
        tag = "ok " if status == "ok" else status
        print(f"  [{fetched}] {gid}: {tag}"
              + (f"  {url.split('?')[0]}" if url else ""), flush=True)
        time.sleep(max(0.0, args.delay))

    print(f"\nDone. fetched={fetched} ok={ok} failed={failed}")
    print_status(conn)
    return 0


if __name__ == "__main__":
    sys.exit(main())
