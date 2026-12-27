"""Build the participant-only offline exercise from a trusted replay and licensed XML."""

from __future__ import annotations

import argparse
import json
from hashlib import sha256
from pathlib import Path
from xml.etree.ElementTree import fromstring

from mle_platform.loop.evidence import Record, digest, require

PLATFORM = Path(__file__).resolve().parents[1]
TEMPORAL = PLATFORM.parent / "temporal-mle-data-contract"
START = """# Three offline review exercises

Use an extracted, trusted copy on Linux or WSL2 with Python 3.12 or 3.13 and SQLite.
Open a terminal in this folder. No installation, login, credentials or internet needed.
Run only your assigned command. For a first-use trial, start before reading other material.
Each command asks before saving a file. Press Ctrl+C to leave the exercise.

| Assignment | Command | What to do |
| --- | --- | --- |
| First use | `python3 -IS field_trial.py first` | Follow a synthetic release drill. Answer three questions and indicate any help. |
| Release review | `python3 -IS field_trial.py release` | Assess three historical snapshots independently of the draft policy's decisions. |
| Paper review | `python3 -IS field_trial.py papers` | Select exact answers within 22 short passages or abstain. The excerpts and their sources are credited in SOURCES.md. |

Allow enough uninterrupted time. Only completed exercises produce a response, except that a failed first-use probe records the failed step. Timing includes reading and interruptions. The first-use file includes the Python version, elapsed time, resource usage and trace digest. Release responses contain only question IDs, choices and elapsed seconds. Literature responses contain IDs, choices, character offsets, timing and the packet digest. Never paste personal information. No command sends data or approves a model.

Only share the response file if you want to participate. Inspect it first. A coordinator should record setup failures before launch separately. If your only task is a machine check, use `python3 -IS field_trial.py check` instead of a human exercise. That produces no response file.

The miniature source trees expose just the demonstration and verifier used here.
Both preserve their original licenses. These exercises use local, simulated approvals.
"""


def credits(sources: Path) -> str:
    from temporal_reference.paper_sources import ARTICLES, checked

    lines = [
        "# Passage attribution",
        "",
        "Excerpts from PLOS ONE articles under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). "
        "Questions were written for this trial. Selected paragraphs were normalized by joining inline text "
        "and collapsing whitespace. Equations may have lost formatting. Mark ambiguous passages as unsure.",
        "",
    ]
    for article in ARTICLES:
        xml = checked(sources / (article.suffix + ".xml"), article.sha256, 400_000)
        meta = fromstring(xml).find("front/article-meta")
        if meta is None:
            raise ValueError("missing author metadata")
        names = [
            f"{name.findtext('given-names')} {name.findtext('surname')}"
            for name in meta.findall("contrib-group/contrib[@contrib-type='author']/name")
        ]
        year = meta.findtext("permissions/copyright-year")
        title = meta.find("title-group/article-title")
        if title is None or not names or not year:
            raise ValueError("missing source attribution")
        lines.append(
            f"* {', '.join(names)} ({year}). [{''.join(title.itertext())}](https://doi.org/{article.doi})."
        )
    return "\n".join(lines) + "\n"


def build(destination: Path, case_packet: Record, sources: Path) -> Record:
    from temporal_reference.paper_reviewer import packet

    require(case_packet["study"] == "review-packet/v1", "wrong review type")
    visible = {
        "as_of",
        "lower",
        "upper",
        "pending",
        "policy",
        "support",
        "referrals",
        "n",
        "domain",
        "parent",
        "snapshot",
        "id",
    }
    questions = case_packet["questions"]
    require(
        len(questions) == 3 and len({q["id"] for q in questions}) == 3, "expected three questions"
    )
    for q in questions:
        require(
            set(q) == visible
            and set(q["policy"]) == {"capacity", "margin", "minimum_per_class", "threshold"}
            and q["id"] == digest({k: v for k, v in q.items() if k != "id"}),
            "unexpected review fields or changed view",
        )
    papers = packet(sources)
    attribution = credits(sources)
    files = {
        "field_trial.py": (PLATFORM / "tools/field_trial.py").read_bytes(),
        "START.md": START.encode(),
        "SOURCES.md": attribution.encode(),
        "review-packet.json": json.dumps(
            dict(study=case_packet["study"], questions=questions), indent=2, allow_nan=False
        ).encode(),
        "passages.json": json.dumps(papers, indent=2, allow_nan=False, ensure_ascii=False).encode(),
    }
    include = {
        PLATFORM: [
            "LICENSE",
            "run_loop.py",
            "src/mle_platform/__init__.py",
            *[
                f"src/mle_platform/loop/{module}.py"
                for module in (
                    "__init__",
                    "demo",
                    "evidence",
                    "journal",
                    "planner",
                    "storage",
                    "worker",
                )
            ],
        ],
        TEMPORAL: [
            "LICENSE",
            *[
                f"src/temporal_reference/{module}.py"
                for module in ("__init__", "records", "research", "snapshot")
            ],
        ],
    }
    for repo, paths in include.items():
        for member in paths:
            files[repo.name + "/" + member] = (repo / member).read_bytes()
    manifest = dict(
        format="field-kit/v1", files={k: sha256(b).hexdigest() for k, b in files.items()}
    )
    files["kit.json"] = json.dumps(manifest, sort_keys=True, indent=2).encode()
    destination.mkdir(parents=True, exist_ok=False)
    for name, data in files.items():
        path = destination / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as stream:
            stream.write(data)
    return dict(
        kit=digest(manifest),
        files=len(files),
        paper_queries=len(papers["questions"]),
        release_views=len(questions),
    )


if __name__ == "__main__":
    from mle_platform.projects.operating_study.advice import packet, reviews

    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("replay", type=Path)
    cli.add_argument("sources", type=Path)
    cli.add_argument("destination", type=Path)
    args = cli.parse_args()
    if any(
        args.destination.resolve().is_relative_to(p.resolve())
        for p in (PLATFORM, TEMPORAL, args.replay, args.sources)
    ):
        cli.error("choose a fresh destination outside repos and evidence folders")
    print(json.dumps(build(args.destination, packet(reviews(args.replay)), args.sources), indent=2))
