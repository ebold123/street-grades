"""Check that every locked dependency has a prebuilt macOS wheel for a Python version.

The tool runs on the newest Python for which every dependency publishes prebuilt
macOS wheels, so nothing compiles from source. Before raising the version:

    # in pyproject.toml, set requires-python = ">=3.NN" and .python-version to 3.NN
    uv lock
    python3 scripts/check_wheels.py uv.lock 3.NN

It checks Apple silicon and Intel. Exit status 1 lists the packages that would have
to build from source.
"""

from __future__ import annotations

import re
import sys
import tomllib

ARCHES = ("arm64", "x86_64")
WHEEL = re.compile(r".+?-[^-]+-(?P<py>[^-]+)-(?P<abi>[^-]+)-(?P<plat>[^-]+)\.whl$")


def installs(filename: str, minor: int, arch: str) -> bool:
    m = WHEEL.match(filename)
    if not m:
        return False
    pys, abis, plats = m["py"].split("."), m["abi"].split("."), m["plat"].split(".")
    if not any(p == "any" or (p.startswith("macosx") and p.endswith((arch, "universal2"))) for p in plats):
        return False
    for tag in pys:
        if tag in ("py3", f"py3{minor}") and "none" in abis:
            return True
        if tag == f"cp3{minor}" and f"cp3{minor}" in abis:
            return True
        stable = re.fullmatch(r"cp3(\d+)", tag)
        if stable and "abi3" in abis and int(stable[1]) <= minor:
            return True
    return False


def main(lock_path: str, version: str) -> int:
    minor = int(version.split(".")[1])
    lock = tomllib.load(open(lock_path, "rb"))
    missing = []
    for pkg in lock["package"]:
        if pkg.get("source", {}).get("editable") or pkg.get("source", {}).get("virtual"):
            continue
        names = [w["url"].rsplit("/", 1)[-1] for w in pkg.get("wheels", [])]
        lacking = [a for a in ARCHES if not any(installs(n, minor, a) for n in names)]
        if lacking:
            missing.append(f"{pkg['name']} {pkg['version']} ({', '.join(lacking)})")
    if missing:
        print(f"No macOS wheel for Python {version}:\n  " + "\n  ".join(missing))
        return 1
    print(f"Every locked package has a macOS wheel for Python {version} (arm64 and x86_64).")
    return 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:3]))
