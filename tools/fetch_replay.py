"""Explicit, checksum-verified public research data acquisition for the optional SDK replays."""

from __future__ import annotations

import argparse
import os
import tempfile
from hashlib import sha256
from pathlib import Path
from urllib.request import urlopen

SOURCES = {
    "snap": (
        "https://snap.stanford.edu/data/soc-sign-bitcoinalpha.csv.gz",
        "soc-sign-bitcoinalpha.csv.gz",
        "3a178611b9c2f39c9a0dc75936f28557317f1733319b49da4838232b3757cd76",
    ),
    "gas": (
        "https://archive.ics.uci.edu/static/public/270/gas+sensor+array+drift+dataset+at+different+concentrations.zip",
        "uci270.zip",
        "98fe3a30981a222dd4518fbcc3dddd45d5c0ce9b03ef6dc6fe5cf7a04cfbff5e",
    ),
}


def fetch(name: str, directory: Path) -> Path:
    url, filename, expected = SOURCES[name]
    directory.mkdir(exist_ok=True, parents=True)
    path = directory / filename
    if path.exists():
        if sha256(path.read_bytes()).hexdigest() != expected:
            raise ValueError(f"existing file differs, refusing to overwrite {path}")
        return path
    with urlopen(url, timeout=45) as response:
        raw = response.read(12_000_000)
    if sha256(raw).hexdigest() != expected:
        raise ValueError(f"unexpected archive digest for {name}")
    with tempfile.NamedTemporaryFile(dir=directory) as stream:
        stream.write(raw)
        stream.flush()
        os.link(stream.name, path)
    return path


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", choices=sorted(SOURCES))
    parser.add_argument(
        "--directory", type=Path, default=Path(__file__).resolve().parents[1] / ".data"
    )
    args = parser.parse_args()
    print(fetch(args.dataset, args.directory))
