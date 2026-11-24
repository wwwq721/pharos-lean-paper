"""Prepare the pinned public writing reference for local use."""
from __future__ import annotations

import argparse
import hashlib
from pathlib import Path
import ssl
import urllib.request


URL = (
    "https://leanprover-community.github.io/archive/stream/509433-Brownian-motion/"
    "topic/Writing.20the.20blueprint.html"
)
SHA256 = "e9fdaff96ac48fc18e988bf6ca5904ed837ee28a28d401f56499195600c4f081"
ASSET = Path("agents/resources/writing-blueprint/Writing-the-blueprint.html")
MAX_BYTES = 512 * 1024


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--local", type=Path, help="Use an existing copy of the pinned page")
    parser.add_argument("--ca-file", type=Path, help="Optional trusted CA bundle for the download")
    args = parser.parse_args()
    destination = Path(__file__).resolve().parents[1] / ASSET
    if destination.exists():
        if hashlib.sha256(destination.read_bytes()).hexdigest() != SHA256:
            parser.error("An existing reference has a different fingerprint")
        print(destination)
        return
    if args.local:
        with args.local.open("rb") as handle:
            body = handle.read(MAX_BYTES + 1)
    else:
        request = urllib.request.Request(URL, headers={"User-Agent": "Pharos source setup"})
        context = ssl.create_default_context(cafile=str(args.ca_file) if args.ca_file else None)
        with urllib.request.urlopen(request, timeout=20, context=context) as response:
            body = response.read(MAX_BYTES + 1)
    if len(body) > MAX_BYTES or hashlib.sha256(body).hexdigest() != SHA256:
        parser.error("The reference differs from the pinned version. Supply the original with --local.")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination.open("xb") as handle:
        handle.write(body)
    print(destination)


if __name__ == "__main__":
    main()
