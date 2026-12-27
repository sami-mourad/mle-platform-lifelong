# Check the storage boundary before publishing a receipt

The daily loop uses a private, disposable RustFS server on the Docker host. Every invocation starts with new credentials and an empty bucket. Only the final aggregate PostgreSQL and Redis receipt enters the bucket after the synthetic controls pass. The original payload and the check report stay together in the local sealed cycle. Keep private records, provider accounts and external endpoints out of this exercise.

## Run it in isolation

Use a trusted Linux checkout with Docker and the Python environment installed by the [automatic replay guide](automatic-replay.md). The first command needs the registry only if the image is missing. The check uses the cached digest exclusively. The Docker socket stays on the host.

```bash
docker pull rustfs/rustfs@sha256:2b7ab5b97481d4670de29826b09999ec809ad94e1825cec39642023477742620
export PYTHONPATH="$PWD/src"
sdk="$PWD/.artifacts/automation/scheduler/bin/python"
"$sdk" -B tools/live_storage.py
LIFELONG_STORAGE_PYTHON="$sdk" python -m pytest tests/unit/test_guarded_storage.py
```

For a standalone run, a virtual environment with boto3 1.45.8 also works. The last command needs pytest in the developer environment. Omit the receipt argument for synthetic bytes or pass `--receipt` followed by a trusted aggregate file of 1 byte through 16 MiB. Compare `payload_sha256` with `sha256sum` of the input. Use a new process for each repetition.

## What a pass means

| Check | Evidence required on every run |
| --- | --- |
| Read authority | Four 900-second STS sessions, one each for day, week, gas and ratings. Each can read the exact original version and bytes after a new version is written. |
| Domain separation | All 12 directed reads of another domain's known version return 403 AccessDenied. Requests go directly to S3. |
| Other access | Each session also gets 403 AccessDenied for the same key's other version, latest read, bucket listing, overwrite, head publication and version deletion. A separate reader can read the exact aggregate version and cannot retrieve latest. |
| Retention | Read back a future COMPLIANCE deadline on each original object. Even the bootstrap identity's delete with a governance bypass request must fail on those versions. |
| Concurrent writes | Reject duplicate create, allow exactly one of two writers with the same expected version, return to the original payload and reject the stale writer again. Inventory must contain the three expected versions. |
| Integrity | Require the returned version ID and the SHA-256 of the full envelope. An altered digest must fail. |

The [storage adapter](../src/mle_platform/loop/versioned_s3.py) uses If-None-Match for create and If-Match for update. A 16-byte random prefix changes the ETag when the same bytes are legitimately written again. Readers verify the envelope before removing this prefix. A missing key, credentials error, timeout or proxy error cannot stand in for a policy denial. The [calibration driver](../tools/live_storage.py) probes the S3 service itself. The [RustFS IAM guide](https://docs.rustfs.com/en/security-compliance/iam) gives background on the permissions model.

A new release requires the complete `local-s3/2` report, its exact image pin and the matching input hash. An earlier [LocalStack build](local-identity.md) allowed forbidden requests. Its original reports remain auditable as historical results with unverified IAM. It is never selected automatically.

## Trust and durability

The process creates the administrator and may see every test object. Docker administrators and the trusted local user can also inspect or remove the container. The server binds through a loopback port and uses a temporary data volume. Its one-hour retention applies only while the server exists. It is deleted after the run. SQLite remains the local job and credit ledger. The sealed files require separate backups. This check makes no claim about resisting host compromise, surviving host loss, or enforcing policy in a hosted account.
