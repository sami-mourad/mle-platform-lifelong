# Inspect the replay environment before a run

Use this offline check when [starting the signed-rating loop](signed-rating-loop.md)
or comparing two WSL2 installations. Run from Lifelong with Temporal alongside
it. The checker uses only Python 3.12 or 3.13 standard library modules. It
reads package metadata without importing the SDK, starting services or
contacting a registry.

```bash
evidence=$(mktemp -d)
python -IB tools/replay_environment.py sdk --strict > "$evidence/sdk.json"
.artifacts/automation/scheduler/bin/python -IB tools/replay_environment.py scheduler --strict > "$evidence/scheduler.json"
python -m json.tool "$evidence/sdk.json"
```

Use the actual Python executable for each environment. The example scheduler
path assumes the local automation setup. Run the scheduler check only if you
use that environment. Use the research interpreter with
`tools/replay_environment.py papers --strict` for the optional Qdrant and ONNX
exercise. The SDK and scheduler can resolve different versions of the same
library. Keep their evidence and constraints separate.

## Interpreting results

* Exit status 2 with a JSON report means strict mode found a missing source
  checkout, an absent selected package, an unsupported version string or a
  direct project version mismatch. Inspect `direct_issues` before the demo.
  The checker accepts simple numeric release bounds. Unsupported manifest
  formats produce a parser error. Running without `--strict` still records
  the issues.
* The SDK scope includes Lifelong base and `synthaml-sdk`, plus Temporal base
  and `platform`. The scheduler checks the Dagster declaration and records
  selected companion distributions. The papers scope records its ten selected
  packages. Exact optional versions appear separately. The SDK also compares
  installed packages against optional Lifelong infrastructure and Temporal
  PostgreSQL declarations. Inspect `optional_issues` before using those paths.
* The two source manifests, local LICENSE files and installed package
  metadata are recorded separately. A missing installed local distribution
  can be expected with source imports. Metadata alone cannot demonstrate
  successful imports, compatible native libraries or the selected source
  revision. Verify the actual release run afterward.
* This inventory omits hostnames, paths, credentials, arbitrary license text,
  repository URLs and unrelated packages. A license label is reported only
  for recognized declarations and classifiers. On the measured host
  `skops==0.14.0` lacked a specific recognized label. The installed
  `temporal-mle` distribution also lacked a label. Review the actual license
  files, bundled components, model terms and dataset terms before distribution.
  The report leaves license review pending.

## Reuse the observed versions

The measured WSL2 run used CPython 3.13.14 on x86-64. The SDK report contained
21 selected package versions, the scheduler reported seven and the separate
paper evaluation reported ten. All three checks passed direct requirements.
The SDK recorded cryptography 48.0.1 and Redis 6.4.0. The scheduler recorded
Dagster 1.13.35.

To compare with another environment, extract exact pins from the original,
trusted JSON report. The following command creates a constraints file from a
successful SDK check without installing anything.

```bash
python -I - "$evidence/sdk.json" > "$evidence/sdk-constraints.txt" <<'PY'
import json, sys
with open(sys.argv[1], encoding="utf-8") as stream:
    report = json.load(stream)
if report["direct_issues"] or report["profile"] != "sdk":
    raise SystemExit("Select a successful SDK inventory")
print(*report["observed_pins"], sep="\n")
PY
```

Pass that file to pip with `-c` when reproducing this subset in a dedicated
environment. Transitive dependencies, hashes, system libraries, containers
and data assets require separate tracking. The report does not establish
a full resolver lock or independent operator sign-off.
