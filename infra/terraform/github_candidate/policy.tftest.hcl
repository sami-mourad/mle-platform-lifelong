mock_provider "aws" {}

variables {
  account_id  = "123456789012"
  repository  = "example/platform"
  environment = "reviewed"
  bucket      = "example-training"
  domain      = "alerts"
}

run "off_by_default" {
  command = plan
  assert {
    condition     = length(aws_iam_role.trainer) == 0 && length(aws_iam_role_policy.candidate) == 0
    error_message = "The module must be inert by default."
  }
}

run "protected_candidate" {
  command = plan
  variables {
    enabled = true
  }
  assert {
    condition     = jsondecode(aws_iam_role.trainer[0].assume_role_policy).Statement[0].Condition.StringEquals["token.actions.githubusercontent.com:sub"] == "repo:example/platform:environment:reviewed"
    error_message = "The trust policy must name exactly one environment."
  }
  assert {
    condition     = jsondecode(aws_iam_role_policy.candidate[0].policy).Statement[1].Resource == "arn:aws:s3:::example-training/candidates/alerts/*"
    error_message = "The candidate scope must bind bucket and domain."
  }
}

run "reject_path_and_subject_wildcards" {
  command = plan
  variables {
    repository  = "example/*"
    environment = "*"
    bucket      = "example-training/*"
    domain      = "../evidence"
  }
  expect_failures = [var.repository, var.environment, var.bucket, var.domain]
}

run "control_keys_never_belong_to_the_candidate" {
  command = plan
  variables {
    enabled = true
  }
  assert {
    condition = alltrue([
      for suffix in ["*.tfstate", "*.tflock", "head/*", "heads/*", "approvals/*", "evidence/*", "locks/*", "state/*"] :
      anytrue([
        for statement in jsondecode(aws_iam_role_policy.candidate[0].policy).Statement :
        statement.Effect == "Deny" && try(statement.Action == "s3:*" && contains(statement.Resource, "arn:aws:s3:::example-training/${suffix}"), false)
      ])
    ])
    error_message = "State, locks, heads, approvals and evidence require explicit refusal."
  }
}

run "immutable_repository_and_session_bounds" {
  command = plan
  variables {
    enabled    = true
    repository = "example@123/platform@456"
  }
  assert {
    condition = jsondecode(aws_iam_role.trainer[0].assume_role_policy).Statement == [{
      Effect    = "Allow"
      Action    = "sts:AssumeRoleWithWebIdentity"
      Principal = { Federated = "arn:aws:iam::123456789012:oidc-provider/token.actions.githubusercontent.com" }
      Condition = {
        StringEquals = {
          "token.actions.githubusercontent.com:aud" = "sts.amazonaws.com"
          "token.actions.githubusercontent.com:sub" = "repo:example@123/platform@456:environment:reviewed"
        }
      }
    }]
    error_message = "The sole trust grant must bind issuer, audience, repository IDs and environment."
  }
  assert {
    condition     = aws_iam_role.trainer[0].max_session_duration == 3600 && output.requested_session_seconds == 900
    error_message = "Preserve the distinct role maximum and requested workload lifetime."
  }
}

run "only_two_data_grants" {
  command = plan
  variables {
    enabled = true
    domain  = "ratings"
    bucket  = "example-ratings"
  }
  assert {
    condition = {
      for rule in jsondecode(aws_iam_role_policy.candidate[0].policy).Statement :
      rule.Sid => rule if rule.Effect == "Allow"
      } == {
      ReadVersionedInput = {
        Sid       = "ReadVersionedInput"
        Effect    = "Allow"
        Action    = "s3:GetObjectVersion"
        Resource  = "arn:aws:s3:::example-ratings/inputs/ratings/*"
        Condition = { StringEquals = { "s3:ResourceAccount" = "123456789012" } }
      }
      CreateCandidate = {
        Sid      = "CreateCandidate"
        Effect   = "Allow"
        Action   = "s3:PutObject"
        Resource = "arn:aws:s3:::example-ratings/candidates/ratings/*"
        Condition = {
          StringEquals = {
            "s3:ResourceAccount" = "123456789012"
            "s3:if-none-match"   = "*"
          }
        }
      }
    }
    error_message = "Allow only versioned reads and create-only candidate writes for the selected owner, bucket and domain."
  }
}
