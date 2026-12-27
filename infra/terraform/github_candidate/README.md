# GitHub Actions candidate role for AWS

This optional child module is isolated from the adjacent AWS stack. It creates one role and one inline policy only when explicitly enabled. It has no provider configuration, backend, workflow, S3 bucket, deployment role or approval authority. All five string inputs are required. Setting `enabled` back to false after creation would schedule removal.

## Check locally

From this directory, run the policy tests without provider plugins, network access or credentials.

```bash
python -I -S test_policy.py -v
```

The tests render the two JSON templates with fixed values, assert the exact trust conditions and exercise the small subset of policy operators used here. They do not evaluate AWS IAM. With Terraform 1.9+ and a reviewed AWS 6.x provider available, check the Terraform configuration separately.

```bash
terraform fmt -check
terraform init -backend=false
terraform validate
terraform test -filter=policy.tftest.hcl
```

Initialization may download provider binaries. The native tests use a mock provider and plan only. No live AWS tests or deployment are included.

On WSL2, Terraform 1.13.5 with the signed HashiCorp AWS 6.75.0 plugin validated the module and passed six mock plans. The final two plans compare the entire rendered trust statement for a repository subject with immutable IDs and the exact two data grants for a second bucket and domain. To check the tests themselves, use disposable copies. Substituting a different audience in the trust template must fail `immutable_repository_and_session_bounds`. Changing the input grant to an unversioned read must fail `only_two_data_grants`. Both controls produced the expected single failure during rehearsal. The separate [protected storage module](../protected_storage/README.md) passed its three mock plans.

## Inputs for a future reviewed caller

```hcl
module "candidate" {
  source      = "./infra/terraform/github_candidate"
  enabled     = false
  account_id  = "123456789012"
  repository  = "example/platform"
  environment = "reviewed"
  bucket      = "example-training"
  domain      = "alerts"
}
```

* The account must already have the GitHub OIDC provider and a private, versioned general-purpose S3 bucket. Use the standard AWS partition. Confirm the emitted repository segment, including immutable IDs where applicable. The trust policy matches exactly one GitHub environment and the STS audience. A fork or direct ref subject differs. An environment subject alone does **not** attest a particular branch or workflow. Configure required reviewers, deployment branch restrictions and trusted workflow code in GitHub before considering activation. See [GitHub's AWS OIDC guide](https://docs.github.com/en/actions/how-tos/secure-your-work/security-harden-deployments/oidc-in-aws).
* The workflow should request the 900 seconds exposed by `requested_session_seconds`. The role caps a session at 3,600 seconds. The shorter request is advisory. See [AWS role limits](https://docs.aws.amazon.com/IAM/latest/APIReference/API_CreateRole.html) and [STS duration settings](https://docs.aws.amazon.com/STS/latest/APIReference/API_AssumeRoleWithWebIdentity.html).
* A worker can read a specified version under `inputs/<domain>/` and make single-part conditional writes under `candidates/<domain>/`. Supply `If-None-Match: *` and use TLS. The worker cannot list, delete, write evidence, update a release head, bypass retention or assume a second role. The application must independently bind an approved input version and validate candidate bytes. An [S3 conditional write](https://docs.aws.amazon.com/AmazonS3/latest/userguide/conditional-writes.html) checks the current version only. It cannot replace retention, Object Lock or lifecycle controls.
* Keep the approval principal, state and lock storage independent. This module supplies no KMS permissions, account-wide controls, bucket policy, evidence retention, logging or resource budget. Before adoption, independently exercise trusted and untrusted subjects, expiry, same-key races, cross-domain refusals and actual IAM decisions in an authorized test account. Record redacted audit events and review an unchanged second plan and teardown.

The offline refusal matrix covers state, lock, approval, head and evidence keys, including reserved `.tfstate` and `.tflock` suffixes inside training prefixes. The separate [protected storage proposal](../protected_storage/README.md) adds bucket-level refusals for the same candidate identity. A mock plan does not verify an issued OIDC token or actual AWS access.
