# Rehearse Terraform state migration and lock contention on WSL2

This optional check complements the [local database rehearsal](infra-rehearsal.md).
It tests Terraform's built-in S3 backend against a disposable RustFS instance.
Use it before changing backend configuration. The input is a new synthetic
`terraform_data` resource that records the SHA-256 of the
[protected storage proposal](../infra/terraform/protected_storage/main.tf).
The proposal stays disabled.

## Run from the platform checkout

Use Terraform 1.10 or newer in the 1.x series, a local Docker daemon on
`/var/run/docker.sock` and the pinned RustFS image already in the local cache.
The example uses the scheduler Python with boto3. Run pytest in the development
environment. Set the executable variable to a different trusted Python if the
scheduler environment is elsewhere.

```bash
export PYTHONPATH="$PWD/src"
export LOCAL_TERRAFORM_S3_PYTHON="$PWD/.artifacts/automation/scheduler/bin/python"
"$LOCAL_TERRAFORM_S3_PYTHON" -B tools/terraform_s3_rehearsal.py
python -m pytest tests/unit/test_terraform_s3_rehearsal.py
```

The second command starts a separate disposable run when the executable
variable is set. Each run uses a temporary working directory, a new
loopback port, a fresh bucket in memory and a 900-second RustFS session.
The bootstrap client enables versioning, checks stored versions and grants
a session limited to listing the bucket, reading and updating the two backend
objects, and deleting the lock. Terraform receives only this temporary session,
a fresh home and explicit local endpoints. No existing state or credentials
are required. Cleanup stops the container and removes the working directory.

## Read the checks

1. Inspect and apply a saved creation plan for the one expected address.
   Read the state through Terraform and compare it to the local file.
2. Run `terraform init -migrate-state -force-copy` in the temporary directory.
   The driver compares the local state with the versioned S3 object and a fresh
   `terraform state pull`. Only a change of lineage is allowed during migration.
3. Use the same scoped credentials to try to delete the current state, delete
   its particular version and write an unrelated key. Each must return HTTP
   403 with `AccessDenied`.
4. Hold a changed apply open at its approval prompt. Read its native
   `.tflock` object. An overlapping plan must fail to acquire the lock and
   report the live owner's ID. Reject the pending apply and verify lock release.
5. Require a clean `plan -detailed-exitcode`. The lock history must gain one
   version and one delete marker while the state version remains unchanged.
6. Inspect and apply the saved destroy plan. Verify an empty resource list,
   a higher serial and the same S3 lineage. Reopen the migrated version to
   verify that the earlier snapshot remains available until cleanup.

In the WSL2 run with Terraform 1.13.5, the resource data and serial survived
migration. **The S3 backend assigned a new lineage.** The receipt records
`migration_preserved_lineage=false`. The destination lineage remained stable
through destruction, with the serial advancing from 1 to 2. This observation
matters for tooling that tracks state identity across backend moves. Review any
real migration against the expected destination identity and preserve a backup.

The S3 endpoint here uses HTTP on loopback. TLS enforcement, server-side
encryption, AWS account policies, cloud resource provisioning and recovery of
persistent production state remain outside the test. The state writer can
overwrite state and release a lock. Session restrictions and object versioning
alone cannot guarantee retention against the storage administrator.
