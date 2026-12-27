# Offline review of state and evidence storage

This optional child module defaults to disabled. It has no root provider configuration, live backend, workflow or identity attachment. The adjacent [candidate role](../github_candidate/README.md) requires a separate training bucket. Use distinct identities for training, infrastructure state and publication. Neither module provides release authority.

| Scope | Proposed guard |
| --- | --- |
| Both buckets | Versioning, AES256 encryption, all four public access blocks and explicit refusal of the named candidate principal. |
| State | One default-workspace key. The [S3 backend](https://developer.hashicorp.com/terraform/language/backend/s3) proposal uses native file locking. Only the matching `.tflock` is deletable through the unattached backend policy. The state file and its versions have a separate delete denial. |
| Evidence | [Governance retention](https://docs.aws.amazon.com/AmazonS3/latest/userguide/object-lock.html) for a caller-reviewed 1–365 whole days, with policy denials of delete, retention changes and bypass. Single-part [conditional puts](https://docs.aws.amazon.com/AmazonS3/latest/userguide/conditional-writes-enforce.html) require `If-None-Match: *`. The module grants no writer access. |

## Reproduce the checks

Use a fresh scratch copy, Terraform 1.10+ and a trusted provider mirror for offline initialization. The mock fixtures use reserved example inputs. Only the plan command runs in the test file.

```bash
terraform fmt -check
terraform init -backend=false -input=false
terraform validate
terraform test -filter=storage.tftest.hcl
```

The mock plans check configuration and policy structure. They cannot establish effective IAM permissions, lock contention, billing or durability. Before any deployment, separately review the candidate role ARN, retention, lifecycle, log destination, account controls and cost. The persistent delete denial outlives the retention window. Version accumulation can continue indefinitely. Bucket replacement and removal are blocked by `prevent_destroy` while the resource configuration remains. State bootstrap, authorization changes and teardown each need separate review. No deployment or teardown has been exercised.
