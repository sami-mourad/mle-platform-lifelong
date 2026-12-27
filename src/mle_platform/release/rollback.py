"""A durable admission barrier between the POSIX pointer and its MLflow mirror."""

from __future__ import annotations

import os

from pydantic import BaseModel, ConfigDict, Field

from mle_platform.contracts.synthaml import ModelReleaseManifest
from mle_platform.registry.interface import ModelRegistryPort

from .release_manifest import AtomicReleaseManifestRepository


class _Version(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)
    release_id: str
    version: int = Field(ge=1)

    @classmethod
    def of(cls, manifest: ModelReleaseManifest) -> _Version:
        return cls(release_id=manifest.release_id, version=manifest.model_version)


class _Change(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)
    model: str
    alias: str
    prior: _Version | None
    proposed: _Version


class ReleaseController:
    """One trusted release directory and writer protocol per model and alias.

    The active pointer determines the outcome after a lost acknowledgement.
    A file remains durable across either external write. Readers fail closed
    until the alias matches the pointer. A new process can repeat recover().
    """

    def __init__(
        self,
        *,
        registry: ModelRegistryPort,
        manifests: AtomicReleaseManifestRepository,
        champion_alias: str = "champion",
    ) -> None:
        self.registry = registry
        self.manifests = manifests
        self.champion_alias = champion_alias

    def _pointer(self) -> ModelReleaseManifest | None:
        try:
            return self.manifests._read_pointer()
        except FileNotFoundError:
            if os.path.lexists(self.manifests.active):
                raise
            return None

    def _alias(self, change: _Change) -> int | None:
        return self.registry.alias_version(model_name=change.model, alias=change.alias)

    def _recover_locked(self) -> ModelReleaseManifest | None:
        raw = self.manifests.transition()
        pointer = self._pointer()
        if raw is None:
            if (
                pointer
                and self.registry.alias_version(
                    model_name=pointer.registered_model_name, alias=self.champion_alias
                )
                != pointer.model_version
            ):
                raise RuntimeError("unmanaged registry drift")
            return pointer
        change = _Change.model_validate_json(raw)
        head = _Version.of(pointer) if pointer else None
        if (
            change.alias != self.champion_alias
            or head not in (change.prior, change.proposed)
            or (pointer and pointer.registered_model_name != change.model)
        ):
            raise RuntimeError("unexpected release state")
        current = self._alias(change)
        prior = change.prior.version if change.prior else None
        if current not in (prior, change.proposed.version):
            raise RuntimeError("unexpected registry version")
        expected = head.version if head else None
        if current != expected:
            if expected is None:
                self.registry.clear_alias(model_name=change.model, alias=change.alias)
            else:
                self.registry.set_alias(
                    model_name=change.model, alias=change.alias, model_version=expected
                )
        if self._alias(change) != expected:
            raise RuntimeError("alias recovery not confirmed")
        if pointer is not None:
            self.manifests.confirm(pointer)
        self.manifests.finish_transition()
        return pointer

    def recover(self) -> ModelReleaseManifest | None:
        with self.manifests.writer():
            return self._recover_locked()

    def activate(self, manifest: ModelReleaseManifest) -> ModelReleaseManifest:
        with self.manifests.writer():
            proposed = ModelReleaseManifest.model_validate_json(self.manifests.preflight(manifest))
            expected_uri = f"models:/{proposed.registered_model_name}/{proposed.model_version}"
            if proposed.mlflow_model_uri != expected_uri:
                raise ValueError("registered model URI does not match release identity")
            previous = self._recover_locked()
            if previous and previous.registered_model_name != proposed.registered_model_name:
                raise ValueError("cannot switch registered models on this release pointer")

            change = _Change(
                model=proposed.registered_model_name,
                alias=self.champion_alias,
                prior=_Version.of(previous) if previous else None,
                proposed=_Version.of(proposed),
            )
            if previous is None and self._alias(change) is not None:
                raise RuntimeError("alias already exists without a local pointer")
            self.manifests.bind_registry(change.model, change.alias)
            if previous is not None:
                self.manifests.confirm(previous)
                if previous == proposed:
                    return proposed
            self.manifests.begin_transition(change.model_dump_json().encode())
            try:
                self.registry.set_alias(
                    model_name=change.model,
                    alias=change.alias,
                    model_version=proposed.model_version,
                )
                if self._alias(change) != proposed.model_version:
                    raise RuntimeError("alias move not confirmed")
                self.manifests._publish_locked(proposed)
            except Exception:
                # A timeout can follow either write. Reread both systems before compensation.
                self._recover_locked()
                raise
            result = self._recover_locked()
            if result != proposed:
                raise RuntimeError("unexpected publication result")
            return proposed

    def rollback(self, *, release_id: str) -> ModelReleaseManifest:
        return self.activate(self.manifests.confirmed(release_id))
