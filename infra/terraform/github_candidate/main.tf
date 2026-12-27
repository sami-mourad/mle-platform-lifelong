terraform {
  required_version = ">= 1.9.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }
}

variable "enabled" {
  type        = bool
  default     = false
  nullable    = false
  description = "Explicit opt-in. Turning this off after creation schedules removal."
}

variable "account_id" {
  type        = string
  nullable    = false
  description = "Existing AWS account containing the GitHub OIDC provider and data bucket."
  validation {
    condition     = can(regex("^[0-9]{12}$", var.account_id))
    error_message = "Supply a twelve-digit AWS account ID."
  }
}

variable "repository" {
  type        = string
  nullable    = false
  description = "Exact GitHub OIDC repository segment, including immutable IDs if emitted."
  validation {
    condition     = can(regex("^([A-Za-z0-9-]+/[A-Za-z0-9_.-]+|[A-Za-z0-9-]+@[0-9]+/[A-Za-z0-9_.-]+@[0-9]+)$", var.repository))
    error_message = "Use OWNER/REPO or OWNER@ID/REPO@ID without wildcards."
  }
}

variable "environment" {
  type        = string
  nullable    = false
  description = "Preconfigured protected GitHub environment for candidate jobs."
  validation {
    condition     = can(regex("^[A-Za-z0-9_-]{1,64}$", var.environment))
    error_message = "Use a single literal environment name."
  }
}

variable "bucket" {
  type        = string
  nullable    = false
  description = "Existing private, versioned S3 bucket. Dotted names are excluded."
  validation {
    condition     = can(regex("^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$", var.bucket))
    error_message = "Use a single plain bucket name without prefixes."
  }
}

variable "domain" {
  type        = string
  nullable    = false
  description = "Isolated data and candidate namespace."
  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{0,31}$", var.domain))
    error_message = "Use a lowercase domain without paths or wildcards."
  }
}

resource "aws_iam_role" "trainer" {
  count                = var.enabled ? 1 : 0
  name_prefix          = "fit-${var.domain}-"
  max_session_duration = 3600
  assume_role_policy = templatefile("${path.module}/trust.json.tftpl", {
    account_id  = var.account_id
    repository  = var.repository
    environment = var.environment
  })
}

resource "aws_iam_role_policy" "candidate" {
  count = var.enabled ? 1 : 0
  name  = "candidate-only"
  role  = aws_iam_role.trainer[0].id
  policy = templatefile("${path.module}/permissions.json.tftpl", {
    account_id = var.account_id
    bucket     = var.bucket
    domain     = var.domain
  })
}

output "trainer_role_arn" {
  value      = one(aws_iam_role.trainer[*].arn)
  depends_on = [aws_iam_role_policy.candidate]
}

output "requested_session_seconds" {
  description = "Recommended STS DurationSeconds for an independently reviewed workflow."
  value       = 900
}
