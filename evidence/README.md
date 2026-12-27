# Check two local revisions and a feature snapshot

Run from a trusted Lifelong checkout with the [SDK dependencies](../README.md#sdk-and-development-setup), Git metadata and the sibling Temporal checkout. Generate [Temporal’s candidate fixture](https://github.com/sami-mourad/temporal-mle-data-contract/blob/main/docs/policy.md) first. The direct shell command in the Temporal root is `bash tools/run_candidate_demo.sh data/demo/candidate-01` with an unused output directory.

## Working candidate

```bash
make release-evidence
```

The default snapshot is `../temporal-mle-data-contract/data/demo/candidate-01/data/13_final_feature_snapshot_table.parquet`. Use `REPO1` and `SYNTHAML_SNAPSHOT` to bind different trusted inputs. A temporary directory under `.artifacts/release-evidence` holds the run. If you set `RELEASE_EVIDENCE`, use a **new** directory outside both checkouts or within the ignored artifact area. A failed run leaves its private outputs for inspection. Choose a fresh destination on retry.

The wrapper checks the two package names, their versions, the Lifelong runtime version declaration and each Git HEAD. It checksums the input file, runs the offline commands and all integration gates, then rechecks the pins. A changed snapshot or failed gate prevents the final report. This check reads ordinary Git status. For local changes a dirty flag cannot identify the full source. Keep the corresponding patches separately.

## Existing local tags

For a release review, check out the trusted target revisions before running the following commands. They derive the version from the Lifelong project metadata and do not create or move a tag.

```bash
version=$(python3 -ISB -c 'import tomllib; print(tomllib.load(open("pyproject.toml","rb"))["project"]["version"])')
make release-evidence RELEASE_VERSION="v$version"
```

Both checkouts must be clean. Each HEAD must have the local tag formed by prefixing its own package version with `v`. The requested version must match Lifelong’s declared version. The check compares local tag targets. Remote publication, signature checks and hosted branch protections remain separate. The old Lifelong tags lack this wrapper.

Read `review.json` in the printed directory. Review the recorded mode, source revisions, snapshot SHA-256, gate exits and replay digest. Only that small record is intended for review outside the working directory. The `private/` tree may include raw paths, model artifacts and SDK logs. Preserve earlier release records. No command here commits, uploads, activates or approves a model.
