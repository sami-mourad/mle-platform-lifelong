"""Collect offline declaration and file evidence from one Python environment."""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter
from email import policy
from email.parser import BytesHeaderParser
from hashlib import sha256
from pathlib import Path
from typing import Any

type Record = dict[str, Any]

# Free-text headers can include complete licenses, contact details or installation paths.
LABELS = {
    "MIT",
    "MIT License",
    "MIT license",
    "Apache-2.0",
    "Apache 2.0",
    "Apache License 2.0",
    "Apache License, Version 2.0",
    "Apache License Version 2.0",
    "Apache 2",
    "BSD",
    "BSD-3-Clause",
    "BSD-2-Clause",
    "BSD 3-Clause License",
    "2-clause BSD",
    "BSD License",
    "MIT OR Apache-2.0",
    "PSFL",
    "PSF-2.0",
    "MPL-2.0",
    "MPL-2.0 AND MIT",
    "Dual License",
    "ISC License",
}
SAFE_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._+-]*")
SAFE_EXPRESSION = re.compile(r"[a-zA-Z0-9(). +_-]{1,240}")
FILE_HINTS = ("LICENSE", "LICENCE", "NOTICE", "COPYING")


def _bytes(path: Path) -> bytes:
    if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= 8 * 1024**2:
        raise ValueError("invalid or oversized metadata file")
    return path.read_bytes()


def _declared(root: Path, name: str) -> str | None:
    # Modern wheels put declared files below licenses/. Older ones used the dist-info root.
    pieces = name.split("/")
    if any(not SAFE_NAME.fullmatch(part) for part in pieces):
        raise ValueError("unsafe License-File reference")
    for relative in (["licenses", *pieces], pieces):
        candidate = root
        for part in relative:
            candidate = candidate / part
            if candidate.is_symlink():
                raise ValueError("linked license evidence")
        if candidate.is_file():
            return sha256(_bytes(candidate)).hexdigest()
    return None


def distribution(root: Path) -> Record:
    if root.is_symlink() or not root.is_dir():
        raise ValueError("invalid metadata directory")
    raw = _bytes(root / "METADATA")
    meta = BytesHeaderParser(policy=policy.default).parsebytes(raw)
    name = meta.get("Name", "")
    version = meta.get("Version", "")
    if not SAFE_NAME.fullmatch(name) or not SAFE_NAME.fullmatch(version):
        raise ValueError("invalid distribution identity")
    flags = []
    expression = meta.get("License-Expression", "")
    if expression and not SAFE_EXPRESSION.fullmatch(expression):
        flags.append("inspect-expression")
        expression = ""
    legacy = meta.get("License", "").strip()
    label = legacy if legacy in LABELS else None
    if legacy and not label:
        flags.append("legacy-free-text")
    classifiers = []
    for item in meta.get_all("Classifier", []):
        if item.startswith("License ::"):
            leaf = item.split("::")[-1].strip()
            if leaf != "OSI Approved" and SAFE_EXPRESSION.fullmatch(leaf):
                classifiers.append(leaf)
    if not (expression or legacy or classifiers):
        flags.append("no-named-declaration")
    combined = " ".join([expression, label or "", *classifiers])
    if re.search(r"\b(?:A?GPL|LGPL|MPL)\b", combined, flags=re.IGNORECASE):
        flags.append("GPL-or-MPL-token")
    if any(word in combined.split() for word in ("AND", "OR", "WITH", "Dual")):
        flags.append("multiple-terms")
    declared = meta.get_all("License-File", [])
    fingerprints = [_declared(root, n) for n in declared]
    if None in fingerprints:
        flags.append("declared-file-missing")
    if not declared:
        flags.append("no-file-declaration")
    # Inventory visible, undeclared conventional top-level files separately.
    extras = []
    for base in (root, root / "licenses"):
        if base.is_symlink():
            raise ValueError("linked license evidence")
        if base.is_dir():
            for f in base.iterdir():
                if f.name.upper().startswith(FILE_HINTS) and f.is_file():
                    fingerprint = sha256(_bytes(f)).hexdigest()
                    if fingerprint not in fingerprints:
                        extras.append(fingerprint)
    if not any(fingerprints) and not extras:
        flags.append("no-file-observed")
    return dict(
        name=name,
        version=version,
        metadata_sha256=sha256(raw).hexdigest(),
        expression=expression or None,
        legacy_label=label,
        classifiers=sorted(classifiers),
        declared_files=len(declared),
        declared_sha256=sorted(x for x in fingerprints if x),
        extra_sha256=sorted(extras),
        review=sorted(flags),
    )


def inventory(site: Path, environment: str) -> Record:
    if not site.is_dir() or any(site.glob("*.egg-info")):
        raise ValueError("expected site-packages with dist-info distributions only")
    rows = [distribution(folder) for folder in sorted(site.glob("*.dist-info"))]
    names = {re.sub(r"[-_.]+", "-", r["name"].lower()) for r in rows}
    if len(names) != len(rows) or not rows:
        raise ValueError("empty or duplicate distribution inventory")
    return dict(
        schema="license-inventory/v1",
        environment=environment,
        scope="Offline Python dist-info metadata and observed file hashes only. No clearance.",
        packages=len(rows),
        expressions=sum(bool(r["expression"]) for r in rows),
        declaring_files=sum(bool(r["declared_files"]) for r in rows),
        declared_files=sum(r["declared_files"] for r in rows),
        observed_declared_files=sum(len(r["declared_sha256"]) for r in rows),
        review_counts=Counter(flag for row in rows for flag in row["review"]),
        distributions=rows,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("environment", choices=["sdk", "scheduler"])
    parser.add_argument("site_packages", type=Path)
    args = parser.parse_args()
    try:
        result = inventory(args.site_packages, args.environment)
        print(json.dumps(result, sort_keys=True, indent=2, allow_nan=False))
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
