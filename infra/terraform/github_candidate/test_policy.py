"""Offline checks of the rendered policy documents. No AWS SDK or credentials."""

import json
import unittest
from fnmatch import fnmatchcase
from pathlib import Path
from string import Template

HERE = Path(__file__).parent
ACCOUNT = "123456789012"
BUCKET = "arn:aws:s3:::example-training"
READ = "s3:GetObjectVersion"
WRITE = "s3:PutObject"


def statements(name, **values):
    template = Template((HERE / f"{name}.json.tftpl").read_text())
    return json.loads(template.substitute(account_id=ACCOUNT, **values))["Statement"]


def decision(action, key, *, header=None, owner=ACCOUNT, tls=True, bucket=BUCKET):
    """Exercise the exact IAM subset used here, with explicit deny precedence."""
    context = {
        "s3:ResourceAccount": owner,
        "s3:if-none-match": header,
        "aws:SecureTransport": str(tls).lower(),
    }
    result = "implicit"
    for rule in statements("permissions", bucket="example-training", domain="alerts"):
        if "NotAction" in rule:
            if action in rule["NotAction"]:
                continue
        elif not fnmatchcase(action, rule["Action"]):
            continue
        resource = f"{bucket}/{key}"
        if "NotResource" in rule:
            if fnmatchcase(resource, rule["NotResource"]):
                continue
        else:
            resources = rule["Resource"]
            if isinstance(resources, str):
                resources = [resources]
            if not any(fnmatchcase(resource, pattern) for pattern in resources):
                continue
        matches = True
        for operator, conditions in rule.get("Condition", {}).items():
            if operator not in {"StringEquals", "StringNotEquals", "Bool"}:
                raise ValueError(operator)
            for field, expected in conditions.items():
                if (context[field] == expected) == (operator == "StringNotEquals"):
                    matches = False
        if matches:
            result = rule["Effect"]
            if result == "Deny":
                return result
    return result


class CandidatePolicyTests(unittest.TestCase):
    def test_trust_is_exact(self):
        for repo in ("example/app", "example@123/app@456"):
            (rule,) = statements("trust", repository=repo, environment="reviewed")
            self.assertEqual(rule["Effect"], "Allow")
            self.assertEqual(rule["Action"], "sts:AssumeRoleWithWebIdentity")
            self.assertEqual(
                rule["Principal"],
                {
                    "Federated": f"arn:aws:iam::{ACCOUNT}:oidc-provider/token.actions.githubusercontent.com"
                },
            )
            self.assertEqual(
                rule["Condition"],
                {
                    "StringEquals": {
                        "token.actions.githubusercontent.com:aud": "sts.amazonaws.com",
                        "token.actions.githubusercontent.com:sub": f"repo:{repo}:environment:reviewed",
                    }
                },
            )

    def test_only_versioned_reads_and_conditional_writes(self):
        self.assertEqual(decision(READ, "inputs/alerts/v1"), "Allow")
        self.assertEqual(decision(WRITE, "candidates/alerts/v2", header="*"), "Allow")
        for action, key in (
            (READ, "inputs/orders/v1"),
            (READ, "candidates/alerts/v2"),
            ("s3:GetObject", "inputs/alerts/v1"),
            (WRITE, "inputs/alerts/v1"),
            (WRITE, "candidates/alerts-other/v1"),
            (WRITE, "evidence/alerts/v1"),
            (WRITE, "head/alerts/current"),
            (WRITE, "approvals/alerts/v1"),
            ("s3:DeleteObjectVersion", "candidates/alerts/v1"),
            ("s3:BypassGovernanceRetention", "candidates/alerts/v1"),
            ("sts:AssumeRole", "unused"),
        ):
            with self.subTest(action=action, key=key):
                self.assertEqual(decision(action, key, header="*"), "Deny")

    def test_control_objects_and_dedicated_storage_are_explicitly_denied(self):
        keys = [
            "candidates/alerts/backend.tfstate.tflock",
            "inputs/alerts/backend.tfstate",
            "state/terraform.tfstate",
            "state/terraform.tfstate.tflock",
            "locks/run",
            "head/alerts/current",
            "heads/alerts/current",
            "evidence/run",
            "approvals/run",
        ]
        cases = [(BUCKET, key) for key in keys]
        for suffix in ("state", "evidence"):
            for key in (*keys, "inputs/alerts/run", "candidates/alerts/run"):
                cases.append((f"arn:aws:s3:::example-{suffix}", key))
        for bucket, key in cases:
            for action in (
                READ,
                WRITE,
                "s3:GetObject",
                "s3:DeleteObject",
                "s3:DeleteObjectVersion",
                "s3:BypassGovernanceRetention",
            ):
                with self.subTest(bucket=bucket, key=key, action=action):
                    self.assertEqual(decision(action, key, bucket=bucket, header="*"), "Deny")

    def test_subject_binding_excludes_fork_ref_and_other_audience(self):
        (rule,) = statements("trust", repository="example/app", environment="reviewed")
        expected = rule["Condition"]["StringEquals"]
        subject = "token.actions.githubusercontent.com:sub"
        audience = "token.actions.githubusercontent.com:aud"
        trusted = {subject: "repo:example/app:environment:reviewed", audience: "sts.amazonaws.com"}

        def accepted(claims):
            return all(claims.get(k) == v for k, v in expected.items())

        self.assertTrue(accepted(trusted))
        for key, value in (
            (subject, "repo:fork/app:environment:reviewed"),
            (subject, "repo:example/app:ref:refs/heads/main"),
            (subject, "repo:example/app:pull_request"),
            (audience, "other.example"),
        ):
            self.assertFalse(accepted({**trusted, key: value}))

    def test_require_tls_owner_and_create_only_header(self):
        key = "candidates/alerts/v1"
        for header in (None, "", "other"):
            self.assertEqual(decision(WRITE, key, header=header), "Deny")
        self.assertEqual(decision(WRITE, key, header="*", owner="987654321098"), "Deny")
        self.assertEqual(decision(READ, "inputs/alerts/v1", tls=False), "Deny")

    def test_disabled_and_session_configuration(self):
        module = (HERE / "main.tf").read_text()
        self.assertRegex(module, r'variable "enabled"\s*\{[^}]*default\s*=\s*false')
        self.assertEqual(module.count("var.enabled ? 1 : 0"), 2)
        self.assertRegex(module, r"max_session_duration\s*=\s*3600")
        self.assertRegex(module, r'output "requested_session_seconds"\s*\{[^}]*value\s*=\s*900')


if __name__ == "__main__":
    unittest.main()
