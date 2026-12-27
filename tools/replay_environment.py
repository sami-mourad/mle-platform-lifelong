"""Offline inventory of selected replay distributions and local manifests."""

from __future__ import annotations

import argparse
import hashlib
import json
import platform
import re
import sys
import tomllib
from importlib.metadata import PackageNotFoundError, metadata
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SDK = [
    "fastapi",
    "joblib",
    "numpy",
    "pandas",
    "prometheus-client",
    "pydantic",
    "pydantic-settings",
    "pyyaml",
    "scikit-learn",
    "uvicorn",
    "bentoml",
    "cryptography",
    "evidently",
    "feast",
    "mlflow",
    "skops",
    "polars",
    "pyarrow",
    "scipy",
    "sqlalchemy",
    "redis",
]
SCHEDULER = [
    "dagster",
    "dagster-shared",
    "dagster-pipes",
    "grpcio",
    "protobuf",
    "sqlalchemy",
    "pydantic",
]
PAPERS = [
    "scikit-learn",
    "scipy",
    "numpy",
    "qdrant-client",
    "tokenizers",
    "onnxruntime",
    "grpcio",
    "protobuf",
    "portalocker",
    "flatbuffers",
]
PROFILES = {"sdk": SDK, "scheduler": SCHEDULER, "papers": PAPERS}
OPTIONAL = {
    "sdk": ["boto3", "psycopg", "psycopg-binary", "qdrant-client", "onnxruntime", "tokenizers"],
    "scheduler": ["dagster-postgres", "dagster-webserver", "boto3"],
    "papers": [],
}
# Restrict metadata to known names. Never copy descriptions, URLs, free text or paths.
LABELS = {
    "MIT",
    "MIT License",
    "Apache 2.0",
    "Apache License 2.0",
    "Apache-2.0",
    "3-Clause BSD License",
    "BSD-2-Clause",
    "BSD-3-Clause",
    "LGPL-3.0-only",
    "Apache-2.0 OR BSD-3-Clause",
    "Apache-2.0 AND BSD-2-Clause",
    "BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0",
}
CLASSIFIERS = {"BSD License", "Apache Software License", "MIT License"}
VERSION = r"\d{1,6}(?:\.\d{1,6}){0,3}"
BOUNDS = rf"(?:>=|<=|==|<|>){VERSION}(?:,(?:>=|<=|==|<|>){VERSION})*"
type Record = dict[str, Any]


def inspect_package(name: str) -> Record:
    try:
        meta = metadata(name)
    except PackageNotFoundError:
        return {
            "installed": False,
            "version": None,
            "license": None,
            "license_source": "unavailable",
        }
    version = meta.get("Version", "")
    result: Record = {
        "installed": True,
        "version": version if re.fullmatch(VERSION, version) else None,
        "license": None,
        "license_source": "missing",
        "license_files": len(meta.get_all("License-File", [])),
    }
    for field in ("License-Expression", "License"):
        value = meta.get(field)
        if value in LABELS:
            result.update(license=value, license_source=field)
            return result
        if value:
            result["license_source"] = "unreported free text"
    for value in meta.get_all("Classifier", []):
        label = value.removeprefix("License :: OSI Approved :: ")
        if label in CLASSIFIERS and label != value:
            result.update(license=label, license_source="Classifier")
            return result
    return result


def within(version: str, bounds: str) -> bool:
    """Only the simple comma-separated numeric release bounds in these two manifests."""
    if not re.fullmatch(VERSION, version) or not re.fullmatch(BOUNDS, bounds):
        raise ValueError("unsupported version format")

    def numbers(s: str) -> tuple[int, ...]:
        return tuple(map(int, s.split("."))) + (0,) * (3 - s.count("."))

    observed = numbers(version)
    for op, value in re.findall(rf"(>=|<=|==|<|>)({VERSION})", bounds):
        required = numbers(value)
        if not {
            ">=": observed >= required,
            "<=": observed <= required,
            "==": observed == required,
            "<": observed < required,
            ">": observed > required,
        }[op]:
            return False
    return True


def local(folder: Path, name: str, profile: str) -> Record:
    pyproject = folder / "pyproject.toml"
    if not pyproject.is_file():
        return {"present": False}
    content = pyproject.read_bytes()
    config = tomllib.loads(content.decode())
    requirements: dict[str, str] = {}
    optional: dict[str, str] = {}
    if name == "mle-platform-lifelong":
        info = config["project"]
        declarations = info["optional-dependencies"]
        specs = info["dependencies"] + declarations["synthaml-sdk"] if profile == "sdk" else []
        if profile == "scheduler":
            specs = [s for s in declarations["orchestration"] if re.match(r"dagster[<=>]", s)]
            if len(specs) != 1:
                raise ValueError("expected one dagster declaration")
        extra = declarations["infra"] if profile == "sdk" else []
        for spec in specs + extra:
            parsed = re.fullmatch(rf"([\w.-]+)(?:\[[\w-]+\])?({BOUNDS})", spec)
            allowed = PROFILES[profile] + OPTIONAL[profile] if spec in extra else PROFILES[profile]
            if not parsed or parsed[1] not in allowed:
                raise ValueError("unreviewed replay dependency")
            group = optional if spec in extra else requirements
            group[parsed[1]] = parsed[2]
        python = info["requires-python"]
    else:
        info = config["tool"]["poetry"]
        dependencies = info["dependencies"]
        python = dependencies["python"]
        if profile == "sdk":
            for dep in info["extras"]["postgres"]:
                spec = dependencies[dep]["version"]
                if dep not in OPTIONAL["sdk"] or not re.fullmatch(BOUNDS, spec):
                    raise ValueError("unreviewed postgres dependency")
                optional[dep] = spec
            for dep, value in dependencies.items():
                if dep == "python" or (
                    isinstance(value, dict)
                    and value.get("optional")
                    and dep not in info["extras"]["platform"]
                ):
                    continue
                spec = value["version"] if isinstance(value, dict) else value
                if dep not in SDK or not re.fullmatch(BOUNDS, spec):
                    raise ValueError("unreviewed temporal dependency")
                requirements[dep] = spec
    if (
        info["name"] != name
        or not re.fullmatch(VERSION, info["version"])
        or not re.fullmatch(BOUNDS, python)
    ):
        raise ValueError("unrecognized local project")
    license_path = folder / "LICENSE"
    return {
        "present": True,
        "version": info["version"],
        "python": python,
        "manifest_sha256": hashlib.sha256(content).hexdigest(),
        "license_file_sha256": hashlib.sha256(license_path.read_bytes()).hexdigest()
        if license_path.is_file()
        else None,
        "installed_metadata": inspect_package(name),
        "direct": dict(sorted(requirements.items())),
        "optional_direct": dict(sorted(optional.items())),
    }


def inventory(profile: str, root: Path = ROOT) -> Record:
    local_projects = {
        "mle-platform-lifelong": local(root, "mle-platform-lifelong", profile),
        "temporal-mle": local(root.parent / "temporal-mle-data-contract", "temporal-mle", profile),
    }
    names = sorted(PROFILES[profile])
    packages = {n: inspect_package(n) for n in names}
    optional = {n: inspect_package(n) for n in sorted(OPTIONAL[profile])}
    python = platform.python_version()
    issues = []
    optional_issues = []
    for name, package in packages.items():
        if not package["version"]:
            issues.append(f"{name} unavailable or version unsupported")
    for project, info in local_projects.items():
        if not info["present"]:
            issues.append(f"{project} source missing")
            continue
        if not within(python, info["python"]):
            issues.append(f"python outside {project} range")
        for dep, bounds in info["optional_direct"].items():
            version = (packages | optional)[dep]["version"]
            if version and not within(version, bounds):
                optional_issues.append(f"{dep} outside {project} optional range {bounds}")
        for dep, bounds in info["direct"].items():
            version = packages[dep]["version"]
            if version and not within(version, bounds):
                issues.append(f"{dep} outside {project} range {bounds}")
    machine = platform.machine()
    return {
        "schema": "replay-inventory/v1",
        "profile": profile,
        "runtime": {
            "python": python,
            "implementation": platform.python_implementation(),
            "os": sys.platform,
            "machine": machine if machine in {"aarch64", "x86_64", "arm64", "AMD64"} else "other",
            "wsl_kernel": "microsoft" in platform.release().lower(),
        },
        "local": local_projects,
        "selected": packages,
        "optional": optional,
        "observed_pins": [f"{n}=={p['version']}" for n, p in packages.items() if p["version"]],
        "missing_license_labels": sorted(
            n for n, p in {**packages, **optional}.items() if p["installed"] and not p["license"]
        ),
        "direct_issues": issues,
        "optional_issues": optional_issues,
        "resolver_lock": False,
        "license_review": "pending",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profile", choices=sorted(PROFILES))
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Return 2 for missing sources or direct version issues",
    )
    args = parser.parse_args()
    try:
        report = inventory(args.profile)
    except (KeyError, ValueError, TypeError, OSError):
        parser.error("could not verify replay metadata")
    print(json.dumps(report, sort_keys=True, indent=2))
    return 2 if args.strict and report["direct_issues"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
