"""Measure local notebook reads and filing choices using a disposable synthetic account."""
import argparse
from contextlib import closing
import datetime as dt
import json
from pathlib import Path
import sqlite3
import statistics
import time

import httpx

from browser_e2e import browser_scratch, isolated_server


def populate(root, size, length):
    start = dt.datetime(2026, 1, 1)
    stamp = start.isoformat(" ", timespec="microseconds")
    text = "访谈正文" + "a" * (length - 12)
    with closing(sqlite3.connect(root / "data/lifeos.db")) as db:
        uid, = db.execute("SELECT id FROM users WHERE username='book-measure'").fetchone()
        area = db.execute("INSERT INTO knowledge_domains(user_id,name,created_at) VALUES (?,?,?)",
                          (uid, "城市观察", stamp)).lastrowid
        books = [db.execute("INSERT INTO knowledge_folders(user_id,domain_id,name,created_at) VALUES (?,?,?,?)",
                            (uid, area, f"访谈 {i:02d}", stamp)).lastrowid for i in range(8)]
        # Ties exercise the row ID tiebreaker. Order is intentionally independent of folder order.
        rows = ((uid, books[i % len(books)], f"采访提纲 {i:05d}", text + ("旧城孤例" if not i else ""),
                 (start + dt.timedelta(seconds=(i * 3499 % size) // 3)).isoformat(" ", timespec="microseconds"))
                for i in range(size))
        db.executemany("""INSERT INTO knowledge_notes(user_id,folder_id,title,content_md,created_at,updated_at)
                          VALUES (?1,?2,?3,?4,?5,?5)""", rows)
        db.commit()
        pages = db.execute("PRAGMA page_count").fetchone()[0]
        page_size = db.execute("PRAGMA page_size").fetchone()[0]
        return area, books[0], pages * page_size


def measure(client, root, args):
    auth = client.post("/api/auth/register", json={
        "username": "book-measure", "password": "Synthetic-test-210",
    }).raise_for_status().json()
    client.headers["Authorization"] = "Bearer " + auth["token"]
    area, book, size = populate(root, args.rows, args.length)
    base = "/api/knowledge"
    cases = {
        "pick": (base + ("/tree" if args.legacy else "/folders"), None),
        "library": (base + "/library", None),
        "folder": (base + f"/notes?folder_id={book}", None),
        **{key: ("/api/search/quick", {"scope": "notes", "q": term})
           for key, term in [("titles", "采访提纲"), ("bodies", "访谈正文"),
                             ("rare", "旧城孤例"), ("absent", "没有此词")]},
        **{key: (base + f"/search?q={term}&limit=40", None) if args.legacy else (base + "/search", {"q": term, "limit": 40})
           for key, term in [("snippets", "访谈正文"), ("empty", "没有此词"), ("heading", "采访提纲")]},
    }
    if not args.legacy:
        cases.update({
            "preview": (base + f"/domains/{area}/delete-preview", {}),
            "scoped": (base + "/search", {"q": "访谈正文", "folder_id": book,
                                          "folder_created_at": "2026-01-01T00:00:00"}),
            "heading_only": (base + "/search", {"q": "采访提纲", "title_only": True}),
            "titles_only": (base + "/search", {"q": "访谈正文", "title_only": True}),
            "scoped_absent": (base + "/search", {"q": "没有此词", "folder_id": book}),
        })
    samples = {name: [] for name in cases}
    for repetition in range(args.repeats + 1):
        for key in list(cases)[::1 if repetition % 2 == 0 else -1]:
            url, body = cases[key]
            start = time.perf_counter()
            response = client.request("POST" if body is not None else "GET", url, json=body)
            ms = round(1000 * (time.perf_counter() - start), 3)
            data = response.raise_for_status().json()
            if key == "pick":
                options = [f for d in data for f in d["folders"]] if args.legacy else data
                assert len(options) == 8
                if not args.legacy:
                    assert all("notes" not in item for item in options)
            elif key == "preview":
                assert data["note_count"] == args.rows and len(data["recent"]) == 3
            else:
                expected = {"library": 50, "folder": 50, "absent": 0, "rare": 1, "empty": 0, "snippets": 40,
                            "heading": 40, "heading_only": 40, "scoped": 40, "titles_only": 0,
                            "scoped_absent": 0}.get(key, 12)
                assert len(data["notes"]) == expected and not data.get("failed")
                if key == "scoped":
                    assert all(item["folder_id"] == book for item in data["notes"])
                if key == "heading_only":
                    assert all(not item["snippet"] for item in data["notes"])
                if key == "rare":
                    assert data["notes"][0]["title"].endswith("00000")
            if repetition:
                samples[key].append({"ms": ms, "bytes": len(response.content)})
    # These requests run separately to keep tracing out of the timed samples.
    # Uvicorn and httpx share this process. SQLite native buffers are not traced.
    peak_bytes = {}
    if args.trace:
        import tracemalloc
        for key in ("pick", "snippets", "heading", "heading_only", "preview"):
            if key not in cases:
                continue
            url, body = cases[key]
            peak_bytes[key] = []
            for _ in range(3):
                tracemalloc.start()
                try:
                    client.request("POST" if body is not None else "GET", url, json=body).raise_for_status()
                    peak_bytes[key].append(tracemalloc.get_traced_memory()[1])
                finally:
                    tracemalloc.stop()
    return {"rows": args.rows, "body_bytes": args.length, "db_bytes": size, "legacy": args.legacy,
            "traced_peak_bytes": peak_bytes,
            "median_ms": {key: statistics.median(item["ms"] for item in values) for key, values in samples.items()},
            "samples": samples}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=int, default=10000)
    parser.add_argument("--length", type=int, default=4096)
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--trace", action="store_true", help="Trace Python peak allocation after timing")
    parser.add_argument("--legacy", action="store_true", help="Use the v2.9 filing picker and skip deletion preview")
    args = parser.parse_args()
    if (not 400 <= args.rows <= 10000 or not 16 <= args.length <= 131072 or not 1 <= args.repeats <= 20
            or args.rows * args.length > 163840000):
        parser.error("Use 400..10000 rows, 16..131072 bytes, at most 163840000 bytes total and 1..20 repetitions")
    with browser_scratch(prefix="lifeos-library-") as folder:
        root = Path(folder).resolve()
        with isolated_server(root) as url, httpx.Client(base_url=url, trust_env=False, timeout=45) as client:
            print(json.dumps(measure(client, root, args), indent=2))
