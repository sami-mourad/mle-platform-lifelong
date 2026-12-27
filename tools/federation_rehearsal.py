"""Check the candidate trust and permissions fixtures using ephemeral signed assertions."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import secrets
import time
from importlib import import_module
from importlib.metadata import version
from pathlib import Path
from types import ModuleType
from typing import Any

jwt = import_module("jwt")
keys = import_module("cryptography.hazmat.primitives.asymmetric.ed25519")

MODULE = Path(__file__).resolve().parents[1] / "infra/terraform/github_candidate"
ISSUER = "https://fixture.invalid/ci"
REPO = "example/app"
CONTEXT = dict(
    repository=REPO,
    repository_id="1042",
    environment="reviewed",
    event_name="push",
    ref="refs/heads/main",
    workflow_ref=f"{REPO}/.github/workflows/fit.yml@refs/heads/main",
)
SUBJECT = f"repo:{REPO}:environment:reviewed"
AUDIENCE = "sts.amazonaws.com"
MAX_LIFE = 60
Claims = dict[str, Any]


def require(condition: object, reason: str) -> None:
    if not condition:
        raise ValueError(reason)


def fixture() -> ModuleType:
    spec = importlib.util.spec_from_file_location("candidate_fixture", MODULE / "test_policy.py")
    if spec is None or spec.loader is None:
        raise RuntimeError("missing policy fixture")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def trust_requirements(policy: ModuleType) -> dict[str, str]:
    (rule,) = policy.statements("trust", repository=REPO, environment="reviewed")
    prefix = "token.actions.githubusercontent.com"
    expected = {prefix + ":sub": SUBJECT, prefix + ":aud": AUDIENCE}
    require(
        rule
        == dict(
            Effect="Allow",
            Action="sts:AssumeRoleWithWebIdentity",
            Principal={"Federated": f"arn:aws:iam::{policy.ACCOUNT}:oidc-provider/{prefix}"},
            Condition={"StringEquals": expected},
        ),
        "wrong trust fixture",
    )
    return {key.split(":")[-1]: value for key, value in expected.items()}


def sign(key: Any, **changes: object) -> str:
    now = int(time.time())
    payload = dict(
        iss=ISSUER,
        aud=AUDIENCE,
        sub=SUBJECT,
        iat=now,
        nbf=now,
        exp=now + MAX_LIFE,
        jti=secrets.token_hex(16),
        **CONTEXT,
    )
    payload.update(changes)
    encoded: str = jwt.encode(payload, key, algorithm="EdDSA")
    return encoded


def verify(token: str, key: Any, expected: dict[str, str]) -> Claims:
    claims: Claims = jwt.decode(
        token,
        key,
        algorithms=["EdDSA"],
        issuer=ISSUER,
        audience=expected["aud"],
        subject=expected["sub"],
        options={
            "require": ["iss", "aud", "sub", "iat", "exp", "nbf", "jti", *CONTEXT],
            "strict_aud": True,
        },
    )
    require(
        all(type(claims[k]) is int for k in ("iat", "nbf", "exp"))
        and claims["iat"] <= claims["nbf"] < claims["exp"] <= claims["iat"] + MAX_LIFE,
        "lifetime",
    )
    # Extra local admission criteria are deliberately stronger than aud/sub alone.
    require(all(claims[name] == value for name, value in CONTEXT.items()), "deployment context")
    return claims


def principal(claims: Claims) -> str:
    return hashlib.sha256(
        json.dumps([claims[k] for k in ("iss", "sub", "repository_id", "workflow_ref")]).encode()
    ).hexdigest()


def audit(*, wait: int = 3) -> Claims:
    policy = fixture()
    expected = trust_requirements(policy)
    private = keys.Ed25519PrivateKey.generate()
    key = private.public_key()
    require(2 <= wait <= MAX_LIFE, "expected 2 to 60 second fixture lifetime")
    trusted = verify(sign(private), key, expected)
    accepted = principal(trusted)
    denials = {}
    controls: dict[str, Claims] = {
        "fork_subject": {"sub": "repo:fork/app:environment:reviewed"},
        "foreign_repository": {"repository": "fork/app"},
        "renamed_repository_id": {"repository_id": "1079"},
        "direct_ref": {"sub": f"repo:{REPO}:ref:refs/heads/main"},
        "different_branch_same_environment": {"ref": "refs/heads/other"},
        "untrusted_event": {"event_name": "pull_request"},
        "other_workflow": {
            "workflow_ref": f"{REPO}/.github/workflows/unreviewed.yml@refs/heads/main"
        },
        "missing_environment": {"environment": None},
        "other_audience": {"aud": "unrelated.invalid"},
        "wrong_issuer": {"iss": "https://foreign.invalid"},
        "not_yet_valid": {"nbf": int(time.time()) + 30},
        "lifetime_over_cap": {"exp": int(time.time()) + MAX_LIFE + 120},
        "other_signer": {},
    }
    for name, changes in controls.items():
        candidate = sign(
            keys.Ed25519PrivateKey.generate() if name == "other_signer" else private, **changes
        )
        try:
            verify(candidate, key, expected)
        except (jwt.InvalidTokenError, ValueError) as exc:
            denials[name] = type(exc).__name__
        else:
            raise RuntimeError("accepted " + name)
    permissions = {}
    for label, action, path, header, expected_result in (
        ("pinned_read", policy.READ, "inputs/alerts/v1", None, "Allow"),
        ("candidate_create", policy.WRITE, "candidates/alerts/v1", "*", "Allow"),
        ("unpinned_read", "s3:GetObject", "inputs/alerts/v1", None, "Deny"),
        ("foreign_domain", policy.READ, "inputs/orders/v1", None, "Deny"),
        ("candidate_overwrite", policy.WRITE, "candidates/alerts/v1", None, "Deny"),
        ("head_write", policy.WRITE, "head/alerts/current", "*", "Deny"),
        ("approval_write", policy.WRITE, "approvals/alerts/v1", "*", "Deny"),
        ("state_read", policy.READ, "state/terraform.tfstate", None, "Deny"),
        ("lock_delete", "s3:DeleteObject", "state/terraform.tfstate.tflock", None, "Deny"),
        ("evidence_delete", "s3:DeleteObjectVersion", "evidence/alerts/v1", None, "Deny"),
        ("retention_bypass", "s3:BypassGovernanceRetention", "evidence/alerts/v1", None, "Deny"),
    ):
        decision = policy.decision(action, path, header=header)
        require(decision == expected_result, label)
        permissions[label] = decision

    expires = int(time.time()) + wait
    token = sign(private, exp=expires)
    before = verify(token, key, expected)
    require(principal(before) == accepted, "audit identity changed")
    time.sleep(max(0.0, min(wait + 0.25, expires - time.time() + 0.1)))
    try:
        verify(token, key, expected)
    except jwt.ExpiredSignatureError:
        denials["same_assertion_after_expiry"] = "ExpiredSignatureError"
    else:
        raise RuntimeError("did not reject expired assertion")
    return dict(
        scope="Local signed fixture, extra environment checks and offline IAM rule interpreter. No GitHub issuer, AWS session or deployed IAM.",
        audit_identity=accepted,
        accepted_context=CONTEXT,
        template_checks=["aud", "sub"],
        extra_checks=sorted(CONTEXT),
        real_elapsed_expiry=True,
        ttl_seconds=expires - before["iat"],
        denials=denials,
        permissions=permissions,
        versions={package: version(package) for package in ["PyJWT", "cryptography"]},
        fixtures={
            p: hashlib.sha256((MODULE / p).read_bytes()).hexdigest()
            for p in ("trust.json.tftpl", "permissions.json.tftpl", "test_policy.py")
        },
    )


if __name__ == "__main__":
    print(json.dumps(audit(), indent=2, sort_keys=True))
