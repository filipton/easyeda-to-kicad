"""Fetch pinned public EasyEDA Pro fixtures and optionally convert every board headlessly."""

import argparse
import hashlib
import json
import subprocess
import sys
import urllib.parse
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent


def fetch(entry, cache):
    name = Path(entry["path"]).name
    path = cache / name
    if path.exists():
        data = path.read_bytes()
    else:
        url = (f"https://raw.githubusercontent.com/{entry['repo']}/{entry['revision']}/"
               + urllib.parse.quote(entry["path"]))
        with urllib.request.urlopen(url, timeout=120) as response:
            data = response.read()
    if hashlib.sha256(data).hexdigest() != entry["sha256"]:
        raise ValueError(f"{path} differs from the pinned file. Check the cache.")
    if not path.exists():
        path.write_bytes(data)
    return path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cache", type=Path, help="directory outside the source tree")
    parser.add_argument("--out", type=Path, help="also convert into a new directory and save JSON results")
    args = parser.parse_args()
    args.cache = args.cache.resolve()
    args.cache.mkdir(parents=True, exist_ok=True)
    if args.out:
        args.out = args.out.resolve()
        args.out.mkdir(parents=True)
    fixtures = json.loads((HERE / "public_projects.json").read_text(encoding="utf-8"))
    failed = []
    for entry in fixtures:
        path = fetch(entry, args.cache)
        print(path.name, flush=True)
        if not args.out or "boards" not in entry:
            continue
        dest = args.out / path.stem
        result = subprocess.run([sys.executable, "-m", "epro2kicad", str(path), "-o", str(dest), "--json"],
                                cwd=HERE.parent, stdout=subprocess.PIPE)
        dest.with_suffix(".json").write_bytes(result.stdout)
        if result.returncode:
            failed.append(path.name)
            continue
        boards = json.loads(result.stdout)["boards"]
        if len(boards) != entry["boards"]:
            failed.append(f"{path.name} — got {len(boards)} boards, expected {entry['boards']}")
        for board in boards:
            checks = board["checks"]
            if board["stats"].get("tracks") and checks["drc"] is None:
                failed.append(f"{path.name} — PCB check missing")
            if board["stats"].get("sch_pages") and checks["erc"] is None:
                failed.append(f"{path.name} — schematic check missing")
            if board["name"] == "Avaota Pi A":
                con = checks["connectivity"] or {}
                if not con.get("identical") or con.get("nets_checked") != 452 or board["stats"].get("free_pads") != 5:
                    failed.append("Avaota A1 — check the embedded processor footprint and its nets")
    for failure in failed:
        print(failure, file=sys.stderr)
    return int(bool(failed))


if __name__ == "__main__":
    sys.exit(main())
