"""Run two web releases in fresh processes using only synthetic local data."""
import argparse
from contextlib import closing
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys

from playwright.sync_api import sync_playwright

CURRENT = Path(__file__).resolve().parents[3]

def exercise(phase, folder, screens, version, account, seed, recover, tables):
    # Each subprocess loads exactly one revision. Only copy data produced here.
    sys.path.insert(0, str(Path.cwd() / "apps/server/scripts"))
    from browser_e2e import isolated_server
    from browser_ui import register

    work = folder / phase
    work.mkdir()
    if phase == "recover":
        for name in ("data", "config"):
            src = folder / "seed" / name
            if src.is_dir():
                shutil.copytree(src, work / name)

    with isolated_server(work) as base, sync_playwright() as pw, pw.chromium.launch(channel="chrome") as chrome:
        page = chrome.new_page(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True,
                               locale="zh-CN", service_workers="block")
        page.set_default_timeout(15000)
        problems, headers = [], {}
        page.on("pageerror", lambda e: problems.append(str(e)))
        page.on("request", lambda r: None if r.url.startswith((base + "/", "data:", "blob:"))
                else problems.append("external request"))

        def call(url, data=None, *, method=None, code=200, **opts):
            response = page.request.fetch(base + url, data=data, headers=headers,
                                          method=method or ("POST" if data is not None else "GET"), **opts)
            assert response.status == code, (url, response.status, code)
            return response.json()

        if phase == "seed":
            assert call("/api/health")["version"].startswith(version + ".")
            headers.update(register(page, base, account))
            seed(page, base, call, folder)
        else:
            recover(page, base, call, headers, folder, screens)
        assert not problems, problems
        page.context.close()

    with closing(sqlite3.connect(work / "data/lifeos.db")) as db:
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
        definitions = [row for row in db.execute(
            "SELECT tbl_name, name, sql FROM sqlite_master WHERE sql IS NOT NULL ORDER BY name"
        ) if not tables or row[0] in tables]
        schema = folder / "schema.json"
        if phase == "seed":
            schema.write_text(json.dumps(definitions), encoding="utf8")
        else:
            assert json.dumps(definitions) == schema.read_text(encoding="utf8")
            print("PASS table and index definitions unchanged, SQLite integrity and foreign keys clean")


def main(entry, description, version, account, seed, recover, tables=()):
    if len(sys.argv) == 5 and sys.argv[1] == "--phase" and sys.argv[2] in ("seed", "recover"):
        return exercise(sys.argv[2], Path(sys.argv[3]), Path(sys.argv[4]) if sys.argv[4] else None,
                        version, account, seed, recover, tables)

    from browser_e2e import browser_scratch

    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("--previous", type=Path, required=True, help=f"Trusted v{version} project root with built web assets")
    parser.add_argument("--screens", type=Path, help="Optional directory for synthetic screenshots")
    args = parser.parse_args()
    previous = args.previous.resolve(strict=True)
    if args.screens:
        args.screens.mkdir(parents=True, exist_ok=True)
    for build in (previous, CURRENT):
        for path in ("apps/web/dist/index.html", "apps/server/app/main.py",
                     "apps/server/scripts/browser_ui.py", "apps/server/scripts/browser_e2e.py"):
            if not (build / path).is_file():
                parser.error(f"Missing {path} in {build}")
    with browser_scratch(prefix="lifeos-web-upgrade-") as temp:
        for phase, build in (("seed", previous), ("recover", CURRENT)):
            command = [sys.executable, "-B", str(Path(entry).resolve()), "--phase", phase, temp,
                       str(args.screens.resolve()) if args.screens else ""]
            subprocess.run(command, cwd=build, check=True, timeout=145)
