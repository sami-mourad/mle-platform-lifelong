# Recover a running two-rank CPU learner

The signed-rating counter drill in `tools/live_rating_recovery.py` exercises a small deterministic checkpoint. This companion adds a model whose predictions depend on stochastic replay, momentum and the order of feedback. It runs two Python worker processes and a synchronous coordinator in a temporary directory on one host.

Use the local archive from the [signed rating replay](signed-rating-loop.md) and both sibling repositories. Run from the platform root.

```bash
export PYTHONPATH="$PWD/src:$PWD/../temporal-mle-data-contract/src"
python tools/live_learning_recovery.py .data/soc-sign-bitcoinalpha.csv.gz
python -m pytest tests/unit/test_learning_recovery.py
```

The command reads the local archive, prints aggregate JSON and removes the temporary databases when it finishes. All failures are injected into its own disposable workers or copies. It has no registry or traffic role.

## Consistent cut

The training split contains 19,413 ratings whose simulated disclosures have matured. The source identifier determines rank by parity. Consecutive groups of 14 distinct feedback timestamps form one update. Ties stay together. Each rank computes a binary logistic loss gradient using new arrivals and up to 16 draws from its prior replay buffer. The coordinator combines the gradient sums in rank order, divides by the total number of examples, updates velocity with momentum 0.8 and takes a step of size 0.04.

Before each update, the current model assigns replay eligibility. Scores at least 0.1 qualify and lower scores enter with probability 0.25. Each rank stores up to 128 eligible examples by reservoir sampling. Entries older than eight updates expire before sampling. Expiry resets the reservoir counter to the surviving count. This policy controls training replay only.

At two barriers the coordinator waits for both gradients and completes the update. Each rank persists both its local state and the shared optimizer state in a primary and a mirror SQLite database with full synchronization. Each part includes the input digest, generation, writer token, model, velocity, stream offsets, policy, replay indices and admission probabilities, sampler counters and random generator state. A separate SQLite transaction publishes the ordered inventory of hashes only after both copies agree on the entire cut. A newer lease fences an older writer. Restoration checks the trusted ledger floor, verifies an entire copy, then checks the offsets against the immutable input before spawning ranks.

## Failure observations

An uninterrupted 74-update run made 2,331 replay draws, evicted 567 expired entries and took 414 ms on one WSL run. All three interrupted runs reproduced the complete final state digest and all 1,847 held-out probabilities exactly. The timings below include spawning replacement workers, restoration and finishing the remaining training. They vary with host contention.

| Rank-one exit | Restored generation | Updates left | Reprocessed arrivals | Expiries after restart | Restart through finish |
| --- | ---: | ---: | ---: | ---: | ---: |
| During staging, after writing only the primary | 1 | 50 | 5,883 | 443 | 296 ms |
| After both copies and the ledger committed | 2 | 25 | 0 | 129 | 252 ms |
| During restore, after loading RNG state and before joining | 2 | 25 | 0 | 129 | 283 ms |

After a rank exit the coordinator retires both workers and starts a new pair from the published cut. Uncommitted parts stay invisible. Replacing one primary rank with an older version selected the complete mirror. Removing the complementary rank from the mirror then stopped restore, even with a usable rank in each copy. A stale writer could not publish.

The copies share a filesystem, a coordinator and a ledger. Independent storage, machine loss, ledger recovery and power loss remain untested. Exact equality applies to a single local runtime and fixed reduction order. The drill measures recovery correctness and makes no claim about model quality.
