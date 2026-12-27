mock_provider "aws" {}

variables {
  prefix             = "example-mle-drill"
  candidate_role_arn = "arn:aws:iam::123456789012:role/fit-alerts"
  retention_days     = 14
}

run "disabled" {
  command = plan
  assert {
    condition     = length(aws_s3_bucket.private) == 0 && length(aws_s3_bucket_policy.private) == 0 && output.backend_identity_policy == null
    error_message = "No default provisioning."
  }
}

run "isolated_storage" {
  command = plan
  variables { enabled = true }
  assert {
    condition = length(aws_s3_bucket.private) == 2 && alltrue([
      for k, bucket in aws_s3_bucket.private : !bucket.force_destroy &&
      aws_s3_bucket_versioning.private[k].versioning_configuration[0].status == "Enabled" &&
      aws_s3_bucket_public_access_block.private[k].block_public_policy &&
      aws_s3_bucket_public_access_block.private[k].block_public_acls &&
      aws_s3_bucket_public_access_block.private[k].ignore_public_acls &&
      aws_s3_bucket_public_access_block.private[k].restrict_public_buckets &&
      one(aws_s3_bucket_server_side_encryption_configuration.private[k].rule).apply_server_side_encryption_by_default[0].sse_algorithm == "AES256"
    ])
    error_message = "Both stores require versioning, encryption and all four public access controls."
  }
  assert {
    condition = (aws_s3_bucket.private["evidence"].object_lock_enabled && !aws_s3_bucket.private["state"].object_lock_enabled &&
      aws_s3_bucket_object_lock_configuration.evidence[0].rule[0].default_retention[0].days == 14 &&
    aws_s3_bucket_object_lock_configuration.evidence[0].rule[0].default_retention[0].mode == "GOVERNANCE")
    error_message = "Only evidence receives default retention."
  }
  assert {
    condition = alltrue([
      for k, policy in aws_s3_bucket_policy.private : anytrue([
        for s in jsondecode(policy.policy).Statement : try(
          s.Effect == "Deny" && s.Principal == "*" && s.Action == "s3:*" &&
          s.Condition.ArnEquals["aws:PrincipalArn"] == var.candidate_role_arn &&
          contains(s.Resource, "arn:aws:s3:::example-mle-drill-${k}") &&
        contains(s.Resource, "arn:aws:s3:::example-mle-drill-${k}/*"), false)
      ])
    ])
    error_message = "Both buckets must deny candidate access at bucket and object scope."
  }
  assert {
    condition = alltrue([for action in ["s3:DeleteObject", "s3:DeleteObjectVersion", "s3:PutObjectRetention", "s3:BypassGovernanceRetention"] : anytrue([
      for s in jsondecode(aws_s3_bucket_policy.private["evidence"].policy).Statement :
      try(s.Effect == "Deny" && s.Resource == "arn:aws:s3:::example-mle-drill-evidence/*" && contains(s.Action, action), false)
    ])])
    error_message = "A destructive operation was omitted from the evidence refusal."
  }
  assert {
    condition = anytrue([for s in jsondecode(aws_s3_bucket_policy.private["evidence"].policy).Statement :
    try(s.Effect == "Deny" && s.Action == "s3:PutObject" && s.Condition.StringNotEquals["s3:if-none-match"] == "*", false)])
    error_message = "Evidence puts must require create-only semantics."
  }
  assert {
    condition = anytrue([
      for s in jsondecode(aws_s3_bucket_policy.private["state"].policy).Statement :
      try(s.Effect == "Deny" && s.Resource == "arn:aws:s3:::example-mle-drill-state/state/terraform.tfstate" &&
      contains(s.Action, "s3:DeleteObject") && contains(s.Action, "s3:DeleteObjectVersion"), false)
    ])
    error_message = "The state file and its versions need deletion protection."
  }
  assert {
    condition = alltrue([for s in jsondecode(output.backend_identity_policy).Statement :
      s.Effect == "Allow" && startswith(s.Resource, "arn:aws:s3:::example-mle-drill-state") &&
      alltrue([for action in s.Action : contains(["s3:ListBucket", "s3:GetObject", "s3:PutObject", "s3:DeleteObject"], action)])
    ])
    error_message = "Backend permissions exceeded the storage-only action set."
  }
  assert {
    condition = (output.backend_settings.use_lockfile && output.backend_settings.encrypt &&
      output.backend_settings.bucket == "example-mle-drill-state" &&
      output.backend_settings.key == "state/terraform.tfstate" &&
    [for s in jsondecode(output.backend_identity_policy).Statement : s.Resource if contains(s.Action, "s3:DeleteObject")] == ["arn:aws:s3:::example-mle-drill-state/state/terraform.tfstate.tflock"])
    error_message = "Only the exact lock file may be deleted by the proposed backend role."
  }
}

run "invalid_inputs" {
  command = plan
  variables {
    prefix             = "../evidence"
    retention_days     = 0
    candidate_role_arn = "arn:aws:iam::123456789012:role/*"
  }
  expect_failures = [var.prefix, var.candidate_role_arn, var.retention_days]
}
