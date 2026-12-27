# Run the two checkouts together

Use this exercise for first use or an interview demonstration. It runs a synthetic Temporal snapshot through a local MinIO server, a Terraform provisioner, a Dagster sensor, a Feast registry and Lifelong's release replay. All approvals in this exercise are simulated. It leaves the installed daily service, release watch, registry and Windows startup task alone.

## Start

Use Linux x86-64 or WSL2 Ubuntu on the Linux filesystem. Start from the Lifelong root with the matching Temporal working tree at `../temporal-mle-data-contract`. Use trusted source checkouts with the files named below. Historical tags may lack these commands. Run as an ordinary account with GNU Make and Python 3.12 or 3.13 including `venv` and `ensurepip`. The first run needs internet access for dependencies and several GB for build files. No Docker daemon, cloud account or dataset download is required.

```bash
make up
```

This starts in the foreground. Wait for **Ready**. Compilation can take several minutes on first use. In a second terminal at the Lifelong root, run

```bash
make stack-status
make down
```

The status command requests a fresh read from the running owner. It starts a separate Feast reader, verifies the pinned release bytes from MinIO and checks the single successful Dagster dispatch. A stopped stack and a stale response cannot satisfy this request. Shutdown is asynchronous. Wait for **Stopped** in the first terminal. The aggregate JSON remains at `.artifacts/local-stack/receipts/<run>.json`. The private object server, Dagster instance, grant, Terraform state and fixture data are temporary.

For a single command that also tests readback and stops, use `make up-check`. With the initial cache populated, `LOCAL_STACK_OFFLINE=1 make up-check` refuses missing tools or SDK environments instead of installing them. If the interpreter or companion path differs, use `make up PYTHON=python3.13 REPO1=/path/to/temporal-mle-data-contract`. Use the same Python minor version on repeat runs.

## What the command checks

| Component | Evidence required before success |
| --- | --- |
| Temporal | The default snapshot has 32 eligible training alerts, 16 later alerts and four pending labels. The platform verifies its digest. |
| Terraform | A private local backend plans exactly one `terraform_data.evidence` creation. Its local provisioner creates a versioned bucket with Object Lock, writes the fixture and checks a short-lived read grant. A second plan must return zero. A matching destroy plan and empty state are checked at shutdown. |
| MinIO | The controller stores a second version at the same key and a separate gas object. The sensor's 900-second session can read the approved older version. Listing, reading the latest or another version, reading the gas object, overwriting, deleting and writing an authority head must each return an explicit access denial. |
| Dagster | The private daemon launches exactly one job from the startup sensor using the Temporal digest as its run key. The worker consumes only a scoped grant. A second invocation of the launcher fails while the first owns the local lock. |
| Feast | The two repositories' adapters materialize a local SQLite online store from Parquet. All 48 synthetic rows use unique identifiers. Both historical and online reads must match both original features for every row. |
| Release | A replay verifies five prediction receipts and three simulated generations, including recovery. MinIO must reject bypass deletion of both retained input and release versions. The controller rereads the release by version. |
| Extension | A second task exercises the same storage interface on MinIO and SQLite. Both must reproduce the same session-ranking receipt. |

The local Terraform module uses a Python provisioner to talk to the running MinIO process. No provider plugin or AWS environment is loaded. Terraform tracks a local resource with hashes of the controlling inputs. The driver inspects real permissions and reads actual data because a no-change plan cannot prove bucket health. The process owner stops the server and disposes of its private data directory. WORM controls apply to the running service's object API. Anyone controlling the filesystem or host can remove that service. Retained aggregate files are ordinary local files.

The MinIO adapter specifically scopes `s3:GetObject` with lowercase `s3:versionid`. The pinned server rejected the other adapter's `s3:VersionId` spelling and requires the GET action even for versioned reads. The checks fail if a forbidden operation succeeds. Keep the MinIO result separate from [the LocalStack probe](local-identity.md), [RustFS controls](guarded-storage.md) and any future provider evidence. Never transplant the MinIO policy to a cloud role.

## Add a third dataset

For a small example beyond alerts and gas, try session ranking with the standard library alone.

```bash
python3 -ISB tools/local_stack_extension.py
```

The ranking adapter receives two observations strictly before the cutoff. Events tied at the cutoff remain targets. Recall at one is 1 for carts and 0 for both clicks and orders. The unseen order item stays in the denominator. This tiny example tests adapter semantics. See [OTTO](otto.md) for the real session exercise and its limitations.

1. In Temporal, define the task schema, unit of observation, clock, allowed labels and cutoff policy. Use `temporal_reference/domains.py` as the example. Reject a row from another schema. Define what happens to corrected events, missing support and cold items.
2. In the platform, implement a callable matching `Ranker` in [the example](../tools/local_stack_extension.py). The example receives a detached prefix. Evaluation targets stay in the caller. Set a new revision for each scoring strategy and bind the catalog, vocabulary and index to the same cutoff. Return ordered, distinct catalog IDs. Incompatible results fail before storage.
3. Pass a fresh `Storage` implementation to `compare`. The [SQLite adapter](../src/mle_platform/loop/storage.py) and the [versioned object adapter](../src/mle_platform/loop/versioned_s3.py) share the interface. Check versioned readback, conditional creation, digest validation and cross-domain refusals separately. The synthetic example uses the exercise's disposable namespace. A real dataset needs its own approved scope and a separate operator decision.
4. To swap compute backends, keep the same callable interface and input boundary. For a remote candidate, use the [File worker contract](worker.md) as a design reference for revision pins, export authorization, job identity and cost checks. Its existing binary trainer accepts only the alert schema. A ranker needs its own worker and controller verification before remote use.

Try a different local ranking strategy from the Lifelong root. The second strategy ranks the first prefix item above the second, reducing cart recall to zero.

```bash
PYTHONPATH=src:tools:../temporal-mle-data-contract/src python3 -BS - <<'PY'
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from local_stack_extension import compare
from mle_platform.loop.storage import LocalStore

def first(prefix):
    return [prefix["events"][0][1]]

with TemporaryDirectory() as tmp, closing(LocalStore(Path(tmp) / "demo.db", domain="session")) as store:
    result = compare(store, first, "first-v1")
    print(result["scores"]["carts"])
PY
```

## Dependencies and recovery

The [bootstrap](../tools/local_stack.py) checks archive and executable SHA-256 digests for Terraform 1.13.5. It checks the Go 1.26.12 archive, builds the pinned upstream MinIO module with the Go checksum database enabled and checks the resulting executable digest. The build uses at most four Go threads and a soft memory limit. The [scheduler](../infra/local_stack/scheduler.txt) and [feature](../infra/local_stack/features.txt) environments use separate virtual environments with pinned direct requirements. Transitive Python dependencies still resolve at installation time. Commands use private homes at runtime and explicit local endpoints. The tool cache assumes a trusted owner.

* If Python cannot create an environment, select a supported interpreter with `venv` and `ensurepip` installed. On WSL use the Linux interpreter and checkout.
* If an artifact is missing, a checksum changes or an access test fails, inspect the failed stage. Avoid bypassing digest checks or changing policy to grant general reads. Resolve the specific issue and rerun with a fresh private cache if necessary.
* If the stack is already running, use the second terminal for status and shutdown. A fresh run has a new working directory, a new bucket and its own Dagster history. Never point this exercise at a live service.
* To test the fast controls in a development environment run `PYTHONPATH=src python -m pytest tests/unit/test_local_stack.py`. Only the two extension tests require the sibling Temporal checkout.
