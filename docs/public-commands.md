# Check a checkout before a first run

Choose the command by the files on disk. The working trees contain additions that were absent from the local release tags inspected in December 2026. A package version alone cannot identify those additions.

## Offline check of the working trees

From a trusted Lifelong checkout on Linux or WSL2 with Python 3.12 or 3.13 and the sibling Temporal directory, run

```bash
python3 -ISB tools/check_public_commands.py
```

The command uses a temporary directory and synthetic data. It reads the Temporal example, evaluates the paired fixture, runs the release drill, reopens its trace in a separate process and checks the command help for `watch` and `handoff`. Expect 32 eligible training cases, 16 later cases, four pending labels and five verified receipts over three generations. The standalone paired example has its own three cases. Help checks alone establish no service readiness.

With the reviewed BatchScope directory and Git metadata present, also run

```bash
python3 -ISB tools/check_public_commands.py --batchscope ../batchscope --tags
```

The optional check compares the full BatchScope output with its example and tests Temporal's chronological projection against the reviewed script digest. The standalone example has 409 eligible outcomes and retains 212. The bridge has a different fixture with 120 fit cases. Paths with spaces are supported. Use `--temporal PATH` for a different Temporal location.

The tag section reads local Git trees only. Its `base` is the checkout's HEAD. Uncommitted files may differ. A file listed in `missing` is absent at that tag. An empty list establishes file presence alone. A shallow clone may have no tags. The command does not fetch tags or execute their code. An absent companion launcher, a broken fixture or a failed verification exits nonzero.

## Historical tag checks

These observations used temporary Git archives and the already installed Python 3.13 SDK environment on one WSL2 host. The first restricted core run stalled. Fresh archives passed the core profile after running with local test-client support. No package installation, public release or external adoption is implied.

| Local tag | Peeled commit | Exercise | What was missing |
| --- | --- | --- | --- |
| Lifelong v0.1.0 | `7a52b6f75e5d` | `make synthaml-core` passed all six gates including 34 tests | `run_loop.py`, `run_real.py`, `operations.py` and `examples/paired.json` |
| Lifelong v0.1.1 | `2a0632d3cb26` | All 14 integration gates passed, including 34 core tests and both bridge gates | Same four files |
| Temporal v3.1.1 | `c715ff3140e1` | The smoke fixture produced four rows and 1,190 columns. All 48 historical and online Feast comparisons agreed. | `temporal_reference` module entry point and BatchScope bridge |
| BatchScope folder | Local files | The example and bridge matched under both Python versions. | Git tag and package version |

Both historical Lifelong README examples name a snapshot under `end_to_end_8`. Temporal v3.1.1's own smoke command writes `end_to_end`. After running the tagged Temporal fixture and feature pipeline, use the actual generated file. For adjacent archived checkouts named after the projects, the command from Lifelong is

```bash
make synthaml-bridge \
  REPO1=../temporal-mle-data-contract \
  SYNTHAML_SNAPSHOT=../temporal-mle-data-contract/data/demo/end_to_end/13_final_feature_snapshot_table.parquet
```

The current Makefile and SDK guide both select `data/demo/candidate-01/data/13_final_feature_snapshot_table.parquet` beneath Temporal. See [the paired release check](../evidence/README.md) for fresh summaries and strict checks of existing tags. Supply the file that belongs to the run being evaluated. The v0.1.1 tag reports package version 0.1.0 and its Makefile defaults to a v0.1.0 evidence path. Before publishing a new release, check the package metadata, tag, companion revision and destination together. Keep prior evidence intact.

## Distribution evidence

Two locally installed versions of `aiohttp-asgi-connector` differ. Version 1.1.2 supplies a LICENSE file and reports BSD-3-Clause. Version 1.2.0 reports BSD-3-Clause-Clear. Its description links to a BSD 3-Clause License, while that installed metadata directory contains no matching file. Keep these artifacts separate. The [archive comparison](license-inventory.md#connector-120-archive-check) reproduced that discrepancy in both the published wheel and source archive. Request upstream clarification before any redistribution decision. These SDK distributions are outside the standard-library demonstration.

The offline run does not answer whether a new user can complete it unaided. Use the [coordinator workflow](review-cohort.md) for independent evidence, including failures before the first command.
