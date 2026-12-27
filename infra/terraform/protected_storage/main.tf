terraform {
  required_version = ">= 1.10.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }
}

variable "enabled" {
  type     = bool
  default  = false
  nullable = false
}

variable "prefix" {
  type     = string
  nullable = false
  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{1,49}[a-z0-9]$", var.prefix))
    error_message = "Choose a literal private bucket prefix."
  }
}

variable "candidate_role_arn" {
  type     = string
  nullable = false
  validation {
    condition     = can(regex("^arn:aws:iam::[0-9]{12}:role/[a-zA-Z0-9+=,.@_-]{1,64}$", var.candidate_role_arn))
    error_message = "Use one candidate IAM role ARN without wildcards or a role path."
  }
}

variable "retention_days" {
  type     = number
  nullable = false
  validation {
    condition     = var.retention_days == floor(var.retention_days) && var.retention_days >= 1 && var.retention_days <= 365
    error_message = "Declare the reviewed governance duration in whole days from 1 to 365."
  }
}

locals {
  names        = var.enabled ? { state = "${var.prefix}-state", evidence = "${var.prefix}-evidence" } : {}
  state_bucket = "arn:aws:s3:::${var.prefix}-state"
  state_key    = "state/terraform.tfstate"
  state        = "${local.state_bucket}/${local.state_key}"
  lock         = "${local.state}.tflock"
  evidence     = "arn:aws:s3:::${var.prefix}-evidence/*"
  by_store = {
    evidence = [
      {
        Sid       = "DenyDestructiveEvidenceAccess"
        Effect    = "Deny"
        Principal = "*"
        Action    = ["s3:DeleteObject", "s3:DeleteObjectVersion", "s3:PutObjectRetention", "s3:BypassGovernanceRetention"]
        Resource  = local.evidence
      },
      {
        Sid       = "RequireCreateOnly"
        Effect    = "Deny"
        Principal = "*"
        Action    = "s3:PutObject"
        Resource  = local.evidence
        Condition = { StringNotEquals = { "s3:if-none-match" = "*" } }
      }
    ]
    state = [
      {
        Sid       = "PreserveState"
        Effect    = "Deny"
        Principal = "*"
        Action    = ["s3:DeleteObject", "s3:DeleteObjectVersion"]
        Resource  = local.state
      }
    ]
  }
}

resource "aws_s3_bucket" "private" {
  for_each            = local.names
  bucket              = each.value
  force_destroy       = false
  object_lock_enabled = each.key == "evidence"
  lifecycle { prevent_destroy = true }
}

resource "aws_s3_bucket_public_access_block" "private" {
  for_each                = local.names
  bucket                  = aws_s3_bucket.private[each.key].id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_versioning" "private" {
  for_each = local.names
  bucket   = aws_s3_bucket.private[each.key].id
  versioning_configuration { status = "Enabled" }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "private" {
  for_each = local.names
  bucket   = aws_s3_bucket.private[each.key].id
  rule {
    apply_server_side_encryption_by_default { sse_algorithm = "AES256" }
  }
}

resource "aws_s3_bucket_object_lock_configuration" "evidence" {
  count      = var.enabled ? 1 : 0
  bucket     = aws_s3_bucket.private["evidence"].id
  depends_on = [aws_s3_bucket_versioning.private]
  rule {
    default_retention {
      mode = "GOVERNANCE"
      days = var.retention_days
    }
  }
}

resource "aws_s3_bucket_policy" "private" {
  for_each   = local.names
  bucket     = aws_s3_bucket.private[each.key].id
  depends_on = [aws_s3_bucket_public_access_block.private]
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = concat([
      {
        Sid       = "DenyCandidate"
        Effect    = "Deny"
        Principal = "*"
        Action    = "s3:*"
        Resource  = ["arn:aws:s3:::${each.value}", "arn:aws:s3:::${each.value}/*"]
        Condition = { ArnEquals = { "aws:PrincipalArn" = var.candidate_role_arn } }
      },
      {
        Sid       = "RequireTLS"
        Effect    = "Deny"
        Principal = "*"
        Action    = "s3:*"
        Resource  = ["arn:aws:s3:::${each.value}", "arn:aws:s3:::${each.value}/*"]
        Condition = { Bool = { "aws:SecureTransport" = "false" } }
      }
    ], local.by_store[each.key])
  })
}

output "backend_settings" {
  description = "Proposed single-workspace settings. No backend is initialized here."
  value = var.enabled ? {
    bucket       = local.names.state
    key          = local.state_key
    use_lockfile = true
    encrypt      = true
  } : null
}

output "backend_identity_policy" {
  description = "Unattached policy for a dedicated backend identity."
  value = var.enabled ? jsonencode({
    Version = "2012-10-17"
    Statement = [
      { Effect = "Allow", Action = ["s3:ListBucket"], Resource = local.state_bucket, Condition = { StringEquals = { "s3:prefix" = local.state_key } } },
      { Effect = "Allow", Action = ["s3:GetObject", "s3:PutObject"], Resource = local.state },
      { Effect = "Allow", Action = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"], Resource = local.lock }
    ]
  }) : null
}
