# ADR 0003 · Reconcile one local historical cycle per UTC date

**Scope** is the opt-in, single-account WSL2 rehearsal. Production authority and remote job submission remain separate.

## Problem

An interactive machine can be asleep at midnight. Docker Desktop and the Linux user manager become ready at different times. A process can die after reserving a trial, while a container still exists, or after committing a result but before recording a successful task. A simple scheduled re-run can duplicate an exposure or consume an additional budget.

## Decision

The Windows sign-in task holds one WSL session. A user service owns an exclusive Dagster daemon and one queue slot. The sensor evaluates the UTC clock, high-water mark, readiness, failure history and pending state. Reserve by date and frozen source. Serialize local writers with file locks. Bind a pending date to its prior result, random container label and sequential research index. Count failed attempts separately from logical settlements.

Complete an interrupted date first. Coalesce other missed dates, since the input archive is immutable and the next research interval is determined by the last successful result. Preserve a new due date even if the source bytes are unchanged. Stop on clock regression or unverified evidence. Never substitute a host clock for historical label availability.

Publish the result after rechecking model bytes, lab receipts, control decisions and spending records. When the controller loses a Docker response, reconcile the recorded worker before allowing another submission. Use read-only scoped mounts for local identity exercises. The tested emulator returned forbidden object versions, so it cannot support an isolation claim.

## Consequences and tests

The owner must keep the local home, checkout and images trusted. Replaying an interrupted computation can cost additional time. A single ledger charge does not imply exactly one execution. This arrangement has no before-login guarantee, multi-host consensus, durable off-machine recovery, unattended remote export or production authority.

The [scheduler tests](../../../tests/unit/test_automatic_replay.py) cover coalescing, pause, unavailable prerequisites, backwards clock, duplicate ownership and interrupted publication. [Worker tests](../../../tests/unit/test_edge_worker.py) exercise controller loss, immutable input and stale returns. The [operator guide](../../automatic-replay.md) documents verification and removal.
