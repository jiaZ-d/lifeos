"""Recreate the measured v2.6 application sources for local comparison only."""
import argparse
import gzip
import hashlib
import io
import os
from pathlib import Path
import shutil
import subprocess
import tarfile

ROOT = Path(__file__).resolve().parents[2]
REV = "660b9ef0ba234cdffae66d3416527cce8966f8a6"
PATCH = "e05f7d521188d5f47f2368f535b24a0d92e1511a91422e050bac3f96265bc971"
FILES = ("apps/server/app", "apps/server/pyproject.toml", "apps/web/src", "apps/web/public",
         "apps/web/package.json", "apps/web/package-lock.json", "apps/web/vite.config.js",
         "apps/web/scripts/copy-vditor.mjs", "apps/web/index.html")


def prepare(destination):
    delta = Path(__file__).with_name("v2.6-runtime.patch.gz").read_bytes()
    if hashlib.sha256(delta).hexdigest() != PATCH:
        raise ValueError("Baseline patch checksum mismatch")
    sources = subprocess.check_output(
        ["git", "-c", "core.autocrlf=false", "archive", "--format=tar", REV, *FILES], cwd=ROOT)
    destination.mkdir(parents=True, exist_ok=False)
    with tarfile.open(fileobj=io.BytesIO(sources)) as archive:
        for f in archive:
            if f.isfile() and "tests" not in Path(f.name).parts:
                archive.extract(f, destination, filter="data")
    # The destination can be under a checkout. Do not inherit its index or prefix.
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env["GIT_CEILING_DIRECTORIES"] = str(destination.parent)
    subprocess.run(["git", "-c", "core.autocrlf=false", "apply", "--no-index", "--whitespace=nowarn"],
                   env=env, cwd=destination, input=gzip.decompress(delta), check=True)
    # The measured Windows checkout used CRLF for these two unbundled
    # inputs. Vite's HTML transformation retains that difference.
    for relative in ("apps/web/index.html", "apps/web/public/sw.js"):
        source = destination / relative
        source.write_text(source.read_text(encoding="utf-8"), encoding="utf-8", newline="\r\n")
    scripts = Path("apps/server/scripts")
    (destination / scripts).mkdir(parents=True)
    for task in ("browser_e2e", "browser_performance", "browser_editor_paint", "browser_typing",
                 "browser_retention", "performance_audit"):
        shutil.copyfile(ROOT / scripts / f"{task}.py", destination / scripts / f"{task}.py")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path, help="New directory, must not exist")
    prepare(parser.parse_args().destination.resolve())
