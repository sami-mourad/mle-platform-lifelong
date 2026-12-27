# Direct identity controls on the cached emulator

This is a historical negative control. The daily loop now requires the [RustFS isolation checks](guarded-storage.md).

**Access isolation failed on the tested image.** The three identities could read one another's explicitly denied S3 versions. Keep the emulator confined to synthetic or otherwise permitted local test data. The application checks in [purchase retrieval](purchase-days.md) and the version journal in [local infrastructure](local-infrastructure.md) do not grant a storage-level isolation guarantee.

Run from the platform root with access to the local Docker socket and a cached `localstack/localstack:3` image.

```bash
python tools/local_identity_probe.py
```

The probe prints JSON. Exit 0 requires all positive controls and all requested denials. Exit 2 means the effective policy checks failed. An execution error also fails the check. An automated workflow requiring identity isolation must stop on either failure.

The wrapper pins the cached image ID, disables Docker networking and publishes no ports. It pipes the probe into the container's Python interpreter, then stops the disposable container. It mounts no host paths, pulls no images and accepts no credentials or endpoints. The SDK uses the container's loopback with fabricated bootstrap credentials and three fresh emulator-generated IAM users. Objects contain only synthetic marker bytes.

## Observed capability

Tested image `sha256:b279c01f4cfb8f985a482e4014cabc1e2697b9d7a6c8c8db2e40f4d9f93687c7` bundled boto3 1.35.34. The container requested `ENFORCE_IAM=1` and `IAM_SOFT_MODE=0`. One user per first-day purchase, all-week purchase and gas object received explicit denials for all other versioned reads and all unversioned reads. Each user was allowed versioned reads of just its own key. The client read back each policy, waited one second, checked caller identity through STS and requested S3 objects directly.

| Control | Expected | Observed |
| --- | --- | --- |
| Inline policy readback | 3 matches | 3 matches |
| Caller identity | 3 matches | 3 matches |
| User's own original version after overwrite | 3 correct payloads | 3 correct payloads |
| Other purchase target or domain | 6 access denials | 6 payloads returned |
| Latest version without a pin | 3 access denials | 3 payloads returned |

Only an HTTP 403 with the S3 error code `AccessDenied` counts as a denial. Other errors cannot satisfy the test. These observations apply to this local build and configuration. Cloud authorization and retention remain unverified.
