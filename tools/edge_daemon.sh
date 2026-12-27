#!/usr/bin/env bash
# Foreground WSL/Linux launcher. A new sensor starts disabled until explicitly enabled.
set -euo pipefail
umask 077
cd -- "$(dirname -- "$0")/.."
export PYTHONPATH="$PWD/src:$PWD/../temporal-mle-data-contract/src"
export DAGSTER_HOME="${DAGSTER_HOME:-$PWD/.artifacts/edge-daemon}"
export EDGE_PYTHON="${EDGE_PYTHON:-$(command -v python)}"
export EDGE_FILE="${EDGE_FILE:-$PWD/.data/soc-sign-bitcoinalpha.csv.gz}"
[[ -f "$EDGE_FILE" && -x "$EDGE_PYTHON" ]] || { echo 'Supply EDGE_FILE and EDGE_PYTHON' >&2; exit 2; }
command -v dagster-daemon >/dev/null
mkdir -p -- "$DAGSTER_HOME"
exec 9>"$DAGSTER_HOME/edge-daemon.lock"
flock -n 9 || { echo "Dagster is already starting or running for this home" >&2; exit 3; }
if [[ ! -e "$DAGSTER_HOME/dagster.yaml" ]]; then
    printf 'telemetry:\n  enabled: false\n' > "$DAGSTER_HOME/dagster.yaml"
fi
"$EDGE_PYTHON" -I -c 'from importlib.util import find_spec
missing = [n for n in ("feast", "mlflow", "bentoml", "evidently", "skops", "polars") if not find_spec(n)]
if missing: raise SystemExit("Missing SDKs " + ", ".join(missing))'
if [[ "${EDGE_REQUIRE_DOCKER:-0}" == 1 ]]; then
    timeout 10 docker --host unix:///var/run/docker.sock info >/dev/null
fi
exec dagster-daemon run -m mle_platform.orchestration.edge_replay -a defs
