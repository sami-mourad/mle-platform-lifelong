# Rehearse a manual review in LocalStack

Two workers observe the same overdue model. Can they create two manual reviews, or change a release? This optional experiment uses one fabricated watch and the DynamoDB API. It runs separately from the scheduler and has no connection to a live model, release history or credentials.

## Run offline

Use the platform root, Python 3.12 or newer, a local Docker socket on Linux and the cached Linux amd64 image `localstack/localstack@sha256:b279c01f4cfb8f985a482e4014cabc1e2697b9d7a6c8c8db2e40f4d9f93687c7` (tested as `localstack/localstack:3`). The wrapper pins the image ID. The optional test command also requires a platform development install.

```bash
python3 -ISB tools/local_actions.py
LOCALSTACK_ACTIONS=1 python -m pytest tests/unit/test_local_actions.py
```

The wrapper starts one disposable, network-disabled container with one CPU and a 768 MiB memory limit. It publishes no ports, mounts no host paths and pulls no images. The image supplies boto3 1.35.34. Both Python clients use only container loopback and fake credentials. Exit 0 requires all checks to pass. Treat `unsupported` or any execution error as a failed rehearsal.

## What changed in the fixture

The [watch](../src/mle_platform/orchestration/release_watch.py) identifies a review by the digest of the ordered dataset, model, upgrade and enrollment time. The unit test compares this key directly with the watch for a 31-day deadline. A retry can carry a newer observation time or revision without changing that identifier.

A single conditional `UpdateItem` sets the manual review and increments the revision. The condition checks all four scope fields, the expected revision, a due date reached at the supplied observation time and the absence of a prior request. Only an HTTP 400 `ConditionalCheckFailedException` counts as a condition refusal.

| Experiment | Observed on the pinned image |
| --- | --- |
| Wrong dataset, model, upgrade, enrollment, stale revision or one second early | Six condition failures and an unchanged item |
| Two concurrent submissions at the deadline | One acceptance, one condition failure and revision 7 advanced to 8 |
| Fresh client after the first process exited | One manual review, unchanged release and approval |
| Retry after a lost response, then retry with revision 8 | Both refused, one review still stored |
| Attempt to train, approve, release or delete via this client | Four client-side refusals before the SDK call |

## Limits

DynamoDB evaluated the conditions supplied by this client. A writer with arbitrary update access could omit them or supply an untrusted time. The [direct IAM probe](local-identity.md) separately found that the same emulator allowed forbidden S3 reads. Keep [storage isolation](guarded-storage.md) and operator approval controls in place.

The experiment covers one watch cycle and a client restart while the same service runs. Docker removes its data at shutdown. It supplies no evidence for host restart durability, external delivery, cloud authorization or training eligibility. The actual watch checks for newer, unseen training content before staging a candidate.
