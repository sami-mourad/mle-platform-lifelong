# One attended synthetic GPU fit

This exercise checks an operator handoff. Only 32 synthetic training pairs from the pinned Temporal demo are eligible for upload. The 16 later cases, labels, evaluation code, registry, credentials and deployment authority stay on the local side. Use Python 3.12 or 3.13 in the trusted Lifelong checkout with its sibling `temporal-mle-data-contract`. No cloud account is needed for the local stages.

For a complete end-to-end run, start with preparation and continue to [the full rehearsal](#run-the-whole-local-rehearsal). An issued plan already has a workspace and skips preparation.

## Prepare in WSL2

Run these commands in Bash from the Lifelong repository root. Use one private WSL filesystem directory for a trial. The last command creates a fresh notebook locally.

```bash
umask 077
scratch=$(mktemp -d)
workspace="$scratch/job"
python3 -ISB tools/colab_job.py prepare "$workspace" | tee "$scratch/plan.json"
echo "$workspace"
```

Keep the workspace and record the printed `manifest` separately. Preparing a job never sends it anywhere. The trial expires after seven days. Each new preparation produces a different identity. Use one workspace throughout and keep the original checkout unchanged.

## Optional local CPU exercise

With PyTorch already installed in a trusted environment, run the same integer tensor computation on CPU. The first command needs PyTorch. The second needs the project test environment. The CPU result and GPU plan have separate identities. A CPU result cannot satisfy the Colab collection check.

```bash
python -IB tools/colab_job.py cpu "$scratch/local-cpu"
python -m pytest -q tests/unit/test_colab_job.py
```

The tensor function computes positive counts and totals for each binary signal value. The receiver independently recomputes both bins in standard Python. It adds one positive and one negative pseudo-observation per bin, compares against the smoothed constant baseline on 16 later cases, then checks the four simulated late labels. Expect an initial HOLD and a later RECOMMEND. This fixture deliberately has a simple signal. Its results say nothing about real-data quality, GPU throughput or provider identity.

## Run the whole local rehearsal

Use `tools/colab_flow.py` with a fresh `prepare` workspace or an issued, unused plan. Choose one workspace on the Linux filesystem. Use the same one every time. Start from Lifelong with the sibling Temporal checkout and the private stack cache from [the local stack](local-stack.md). Select the Python minor version that built the cache.

```bash
LOCAL_STACK_OFFLINE=1 python3 -ISB tools/colab_flow.py run "$workspace" --stack
```

1. The terminal prints the path to a synthetic notebook and its manifest. Review both. If you elect to use an account, confirm GPU availability and billing first. Upload only `synthetic.ipynb` to a fresh private Colab GPU runtime. Leave the other files in WSL.
2. Run the first **code** cell only. Paste the terminal manifest in Colab. Return the printed `colab-…` identifier to the WSL prompt. The first durable dispatch reserves one local trial credit and binds this runtime. A different runtime cannot reuse that assignment.
3. Run the second code cell once and supply the assignment from WSL. Preserve the printed result digest separately and paste it at the WSL prompt. Run the third cell to download the JSON. If the download fails, retry only that last cell. Give WSL the absolute path of the downloaded file, for example `/mnt/c/Users/USER/Downloads/result-TRIAL.json`. Do not compute the independent receipt from the download.
4. Note the GPU model. Once the file has been accepted, disconnect and release the runtime. Enter the accelerator model and reported charge in USD. Use `0` only for known zero cost, or `unknown` if the account has no current figure. The report keeps these as operator observations.
5. WSL reconstructs the model from the **returned counts** and independently checks every rate against a local reference fit. The collector’s screening policy and the release journal’s simulated policy are distinct. Both must hold on pending labels and recommend on mature labels. The synthetic journal records a baseline, a simulated challenger and a simulated recovery. Five prediction attempts include a missing vector and a request admitted before the change. The real deployment authority is never opened.
6. With `--stack`, the launcher pins the return and sends only local synthetic model data and digests into a new isolated stack. Dagster uses that return pin as its run key. Feast checks the fixture values. The worker reproduces the same release trace without asking for another provider fit. MinIO protects the trace version and verifies readback. The isolated services shut down. The local workspace and aggregate stack receipt remain.

The journal replays the synthetic timeline and uses fixture votes. The dispatch and result timestamps use the local wall clock. A receipt can verify the local handoff and replay, but cannot prove hardware identity independently of the attending operator. Do not connect this exercise to a live registry.

### Restart and verification

Rerun the same `run` command after an interruption. Before collection, resume only the original notebook runtime. After collection, the saved result drives the remaining local work. After a completed stack check, retries verify the existing report. If interruption occurs before the stack receipt is linked to the workspace, a new local check may run. No retry can submit to Colab. A lost runtime before return requires a new plan after checking the earlier activity. Keep the failed trial, its dispatch record and the corresponding costs.

```bash
python3 -ISB tools/colab_flow.py status "$workspace"
python3 -ISB tools/colab_flow.py verify "$workspace" --stack
python3 -ISB tools/operations_check.py "$workspace"
```

Verification uses the original acceptance timestamp to check expiry. Expiration blocks a new return and permits later replay of already accepted evidence. The stack check compares the workspace copy with the installation’s receipt for the same run. Preserve both. The [Windows acceptance check](windows-continuity.md) must independently succeed for the combined report to exit 0. A missing or incomplete observation returns 2. Inspect the individual commands if either check fails.

For local integration tests in an environment with PyTorch, use `python -IB tools/colab_flow.py cpu "$scratch/full-control" --stack`. The read-only check is `python3 -ISB tools/colab_flow.py verify-cpu "$scratch/full-control" --stack`. The CPU mode has a separate identity and cannot pass the GPU check.

## Standalone collection protocol

The lower-level steps below are for exercising the transport separately. Choose either these steps or the complete flow for a given trial. A standalone registration has no dispatch record for the full rehearsal.

1. If you choose to use Colab, check your account's GPU availability and cost limits first. Read the generated notebook. Upload only `synthetic.ipynb` to a fresh private runtime and select a GPU. Keep the notebook unshared. Run the first code cell alone, enter the manifest recorded at preparation, and retain the printed `colab-…` identifier. Lack of CUDA stops the worker. No CPU fallback is enabled.
2. In the original WSL shell, bind the displayed identifier and the original manifest before proceeding. The registration command persists the binding once. Copy the returned `assignment` digest.

```bash
read -r -p 'Runtime and trial ID from Colab: ' provider
read -r -p 'Manifest from local preparation: ' manifest
python3 -ISB tools/colab_job.py register "$workspace" "$provider" "$manifest"
```

3. Run the second code cell and paste that assignment digest. Record the printed receipt SHA-256 separately from the file. Run the last cell to download the JSON result. If downloading fails, repeat just the last cell in the same runtime. Disconnect and release the runtime when finished.
4. In WSL, use the absolute path to the downloaded JSON file. Copy the receipt from your separate console record. Computing it from the download would remove the independent transport check.

```bash
read -r -p 'Absolute WSL path to result JSON: ' result
read -r -p 'SHA-256 displayed in Colab: ' console
python3 -ISB tools/colab_job.py collect "$workspace" "$result" "$console"
```

The receiver reads bounded canonical JSON, verifies the job, runtime binding, receipt and usage, then checks the exact model before evaluating it locally. No returned Python or serialized model is loaded. Successful collection creates `accepted.json` once with `activated` false. If your terminal disconnects, inspect the private file before any retry. A duplicate collection fails. An expired trial or lost runtime requires a fresh plan after checking previous activity.

## Scope and limits

The provider job identifier combines the interactive kernel identity and the trial nonce under a digest. This is an operator-observed binding. It cannot authenticate a Google account or provide a managed batch-job receipt. The local controller trusts the original operator, local source tree and retained state. It cannot prevent copies of a notebook or ledger from being run elsewhere.

The worker accepts one attempt per trial in a fresh runtime, 32 rows, at most 60 measured seconds and 64 MiB of peak PyTorch CUDA allocations. The collector rejects excessive or malformed usage. These are post-computation checks. They cannot cap cloud fees or terminate a stalled runtime. Measurements exclude notebook setup, service queues, idle time, GPU driver overhead and downloads. Record any provider charges separately. A hosted pass requires an actual attended return and verified collection. The local CPU exercise and synthetic receipt tests cover only the protocol.
