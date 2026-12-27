# Inventory installed license evidence offline

Run this check on a trusted Python environment before a distribution review. It uses only standard library modules on Python 3.12 or 3.13. It does not activate the target environment, import its packages, follow linked evidence files or contact a registry. The report inventories every distribution in the selected `site-packages` directory, including packaging tools and separately installed projects.

Run these commands from Lifelong. Substitute the actual directories and Python minor versions. The SDK and scheduler can resolve different versions of shared dependencies.

```bash
work=$(mktemp -d)
python3 -ISB tools/license_inventory.py sdk .venv/lib/python3.13/site-packages > "$work/sdk.json"
python3 -ISB tools/license_inventory.py scheduler .artifacts/automation/scheduler/lib/python3.13/site-packages > "$work/scheduler.json"
python3 -m json.tool "$work/sdk.json"
```

The environment name labels the supplied directory. Verify the location before interpreting results. An empty environment, duplicate project, legacy egg metadata, invalid path, linked file or oversized evidence file terminates the scan. Run `python -m pytest tests/unit/test_license_inventory.py` for the offline fixtures.

## What to inspect

* Compare package, version and metadata hash with the actual artifacts being considered. The scanner looks in each distribution's `.dist-info` directory for declared files in both the `licenses/` and older root layouts. It records counts and SHA-256 digests. File contents stay local. It also records extra files named like LICENSE, LICENCE, NOTICE or COPYING directly under those directories.
* Check missing declarations, missing evidence, suppressed free text and multiple terms against the upstream release. `no-file-observed` means neither declared nor conventionally named files were located within this scope. License evidence may still exist elsewhere. A declared file can itself be a README, attribution list or changelog.
* The reported expressions, legacy labels and classifiers are metadata claims. The keyword flag draws attention to GPL, AGPL, LGPL or MPL tokens. It does not parse expressions or identify all restrictions. Inspect the files even for packages with no flags.
* Account separately for source checkouts, package contents outside those directories, native libraries, base images, datasets, article excerpts, documentation and models. The scan covers one Python installation directory at a time. No exit status, expression, fingerprint or match grants distribution clearance.

The [environment guide](replay-environment.md) covers runtime version checks and the direct dependency list.

## Connector 1.2.0 archive check

On 27 December 2026 a local read-only inspection of the [published aiohttp-asgi-connector 1.2.0 files](https://pypi.org/project/aiohttp-asgi-connector/1.2.0/#files) matched the SHA-256 digests from the [release metadata](https://pypi.org/pypi/aiohttp-asgi-connector/1.2.0/json). Both the wheel METADATA and the source PKG-INFO matched the previously installed metadata hash `a5aab7a212b5fabdba0f6bd27e5e65b0b090fcc6674bc544e85e61c5bc199aba`.

| File | SHA-256 |
| --- | --- |
| aiohttp_asgi_connector-1.2.0-py3-none-any.whl | `c831cf9e14b88d610656a1dd39a2bbe6ae8fa5777600bb27b19b5fae7fd68826` |
| aiohttp_asgi_connector-1.2.0.tar.gz | `d8b8bbd9b1e27f613dfd6a517e584674c6ad01f475f5b00144c1cd50f35d2932` |

Neither archive supplied the linked LICENSE file. Both metadata records declared `BSD-3-Clause-Clear` and referred in prose to BSD 3-Clause. Treat the version as unresolved for a redistribution review and keep the 1.1.2 notice separate. The standard-library demo requires neither archive.
