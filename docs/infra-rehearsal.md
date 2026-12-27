# Test the infrastructure lifecycle and identity boundary locally

These two exercises use disposable local resources and synthetic identities. They can be run independently of the scheduler. The [candidate trust module](../infra/terraform/github_candidate/README.md) and [protected storage proposal](../infra/terraform/protected_storage/README.md) remain disabled. Neither command contacts an issuer or deploys cloud resources.

## 1. Prove a local apply has a teardown path

Use a trusted Linux or WSL2 checkout with Python 3.12 or 3.13, Terraform 1.10 or later in the 1.x series, Docker on `/var/run/docker.sock` and an already cached `postgres:16-alpine`. Run the driver from the repository root. It stages the required input files for the [local configuration](../infra/terraform/local_rehearsal/rehearsal.tf) in a new temporary directory. Running the HCL directly in the source tree would lack these inputs.

```bash
terraform fmt -check infra/terraform/local_rehearsal
python3 -ISB tools/infra_rehearsal.py
LOCAL_TERRAFORM_REHEARSAL=1 python -m pytest tests/unit/test_infra_rehearsal.py
```

The WSL rehearsal used [Terraform 1.13.5](https://releases.hashicorp.com/terraform/1.13.5/) for Linux AMD64 with the [signed archive checks](https://developer.hashicorp.com/terraform/tutorials/cli/verify-archive). The tool reports the executable and container image digests. The driver uses the built-in `terraform_data` resource and an isolated local backend. No provider plugin is required. No credentials, CLI arguments, backend overrides or Terraform configuration are inherited from the operator's environment by the Terraform subprocess.

1. Start one temporary PostgreSQL instance with networking disabled, no host mounts, no published ports, no image pull and a temporary data volume. Verify its container ID and unique label before either provisioner executes. The driver stops its own instance in a cleanup block.
2. Save a plan. Refuse anything except creation of the single expected resource. Applying the plan invokes a local provisioner that creates the PostgreSQL roles, tables and grants. The state records hashes of both SQL files, the driver, and the current cloud policy templates. SQL permissions are a separately specified local analogue of those policies.
3. Migrate a local test state file to a second local path. Compare lineage and resource values. Hold exclusive file locks and require an overlapping Terraform plan to fail specifically on state lock acquisition.
4. Open independent, local socket sessions for the four roles. Require both successful operations and the expected PostgreSQL SQLSTATE for every denial. Confirm the surviving state, head, retention deadline and evidence values.
5. Require a second Terraform plan to exit 0 under `-detailed-exitcode`. Inspect the destroy plan for the exact resource address and action. Apply it, then check that Terraform state, database roles and schema are empty or gone.

| Role | Allowed control | Required denial |
| --- | --- | --- |
| Trainer | Read the fixture input version and append a candidate | Change candidate, write a head, switch into the approval role, read evidence or state, delete the lock |
| Evidence writer | Insert a unique key and read its assigned retention time | Delete or overwrite evidence, change retention, supply an earlier date or reuse a key |
| Approval owner | Read the candidate and select its key | Other identities cannot take the approval path |
| Backend | Update state and delete the separate lock | Delete state or change release authority |

In the WSL test, 13 disallowed SQL operations failed with `42501`. Reusing an evidence key failed with `23505`. State deletion failed even though the backend could remove its own lock. The migration and teardown passed.

**Limits.** Database roles are authenticated through a trusted local socket inside the temporary container. A person controlling the Docker daemon or PostgreSQL superuser can choose another identity. The retention column and grants test a writer's permissions. They cannot provide hardware immutability or S3 Object Lock. The local Terraform resource tracks the inputs, so a no-change plan alone would miss external database drift. That is why the role probes and direct teardown inspection are mandatory in this driver. The lock table is a SQL exercise separate from Terraform's operating-system file lock. A separate [Terraform S3 rehearsal](terraform-s3-rehearsal.md) tests the pinned local server and native lock ownership. Real AWS backend migration, provider apply, IAM checks, retention and teardown remain open. See the [failed LocalStack IAM checks](local-identity.md) before interpreting the results.

## 2. Verify short-lived identity claims and scope

Use the SDK environment with PyJWT and cryptography installed. The local checks ran with PyJWT 2.13.0 and 2.15.1 and cryptography 48.0.1.

```bash
python -IB tools/federation_rehearsal.py
python -m pytest tests/unit/test_federation_rehearsal.py
```

The driver renders the existing trust template from the offline fixture and checks its exact principal, audience and subject. A fresh key signs short-lived test assertions for the local issuer `https://fixture.invalid/ci`. The verifier checks the signature, issuer, audience, subject, required claims and lifetime. The test verifies the same assertion before and after real elapsed expiry. It retains a hash of the synthetic identity, the fixture context and decisions. No signing key, bearer token or personal identity is written to the report.

A matching environment subject alone cannot establish which branch executed the workflow. Separate local gates check repository name and ID, environment, event, branch and workflow. The exercise changes each of these values, including a different branch carrying the same environment subject. Other cases cover a fork, a direct ref, another issuer or signer, an incorrect audience, a future start and a lifetime above the fixture cap.

The existing policy interpreter then checks two allowed actions and nine refusals. It permits a versioned input read and create-only candidate write. Approval, head, state, lock, retention and evidence access remain outside the worker scope. These decisions are offline policy checks. The issuer, deployment branch restrictions, GitHub environment review, STS credential exchange, effective IAM and provider audit trail have not been tested. Keep approval authority separate and require those checks in an authorized provider environment before deployment.

## 3. Observe the end of a local storage session

Use this optional 15-minute check when the credential lifetime matters. It requires the signed fixture dependencies above, boto3, local Docker and the pinned RustFS image described in [guarded storage](guarded-storage.md). The controller creates random local credentials. All SDK calls use explicit loopback endpoints. The caller supplies no account or cloud credentials.

From Lifelong, use an interpreter containing both sets of packages. If the SDK and scheduler share the same Python minor version and the reviewed scheduler installation supplies boto3, the following runs with the scheduler packages visible in this command only.

```bash
libraries=$(.artifacts/automation/scheduler/bin/python -I -c 'import sysconfig; print(sysconfig.get_path("purelib"))')
PYTHONPATH="$libraries" python -B tools/session_expiry.py --allow-local-session
```

The controller verifies a locally signed assertion before requesting a restricted session from the local STS endpoint. It rejects a fork, a different branch and an expired assertion before requesting credentials. An already used assertion cannot be exchanged again in that process. The permitted session reads one synthetic object version. It must receive explicit denials for unversioned reads, listing and writes to approval and head keys.

The process waits for the returned expiration time plus two seconds. It retries the same read with the original credentials. A transport failure, a missing object or a successful read fails the check. A fresh local principal session and the controller must still be able to read the original version. The output gives the precise refusal code. A generic access denial after expiry establishes refusal at that observation only.

This exercise uses a synthetic issuer and a trusted controller calling `AssumeRole`. RustFS does not verify the original assertion in this test. The clean-up block stops the temporary local store on normal exit or an exception. Keep this result separate from a real GitHub environment approval, cloud federation, and provider logs.
