"""Standalone, aggregate-only presentation generated from one verified replay."""

from html import escape

from mle_platform.loop.evidence import Record, require

STYLE = """
:root{color-scheme:light dark;--paper:#f5f5ee;--ink:#142d35;--sea:#006650;--line:#b6c9c1;--alert:#944516;--card:#fff}
@media(prefers-color-scheme:dark){:root{--paper:#0f252a;--ink:#edf3ea;--sea:#8ae1c4;--line:#456367;--alert:#ffb77a;--card:#183238}}
*{box-sizing:border-box}body{margin:0;background:var(--paper);color:var(--ink);font:17px/1.52 system-ui,sans-serif;font-variant-numeric:tabular-nums}
main{max-width:1050px;padding:clamp(16px,4vw,58px);margin:auto}header,footer{display:flex;flex-wrap:wrap;justify-content:space-between;gap:10px;align-items:center}
header,small,footer,b{font:600 13px/1.4 ui-monospace,monospace;letter-spacing:.04em;text-transform:uppercase}header{border-bottom:2px solid;padding-bottom:14px}
h1{font:normal clamp(36px,5.8vw,68px)/1.04 Georgia,serif;letter-spacing:-.045em;max-width:18em;margin:36px 0 20px}h2{font:normal 30px/1.1 Georgia,serif;margin:30px 0 14px}
p{max-width:78ch;margin:8px 0 18px}strong,small,b{color:var(--sea)}.flag{color:var(--alert)}.chain{display:grid;grid-template-columns:repeat(3,1fr);gap:2px;margin:26px 0;background:var(--line)}
article{padding:20px;background:var(--card)}article p{font-size:16px}article strong{display:block;font-size:28px;letter-spacing:-.04em}code{overflow-wrap:anywhere;font-size:14px}
details{border-top:1px solid var(--line);padding:14px 0}summary{font-weight:600;cursor:pointer}summary:focus-visible{outline:2px solid var(--sea)}summary+p{margin-top:16px}
footer{border-top:2px solid;padding-top:14px;margin-top:25px}table{width:100%;border-collapse:collapse}th,td{text-align:left;padding:9px 5px;border-bottom:1px solid var(--line)}td{text-align:right}
@media(max-width:700px){.chain{grid-template-columns:1fr}article{padding:14px}table{font-size:14px}}@media print{body{font-size:12pt}article,details{break-inside:avoid}}
"""


def render(report: Record) -> str:
    require(report["status"] == "verified", "verify before presenting")
    start, change, end = report["releases"]
    require(start["artifact"] == end["artifact"] != change["artifact"], "unexpected fallback")
    audit = report["audit"]
    ev = change["evidence"]
    watch = report["monitor"]
    now = watch["current"]
    done = watch["completed"]
    start_id = escape(start["artifact"][:16])
    model_id = escape(change["artifact"][:16])
    rows = "".join(
        f'<tr><th scope="row">{title}</th><td>{watch["reference"][key]:.3f}</td><td>{now[key]:.3f}</td></tr>'
        for key, title in (
            ("brier_score", "Brier loss"),
            ("average_precision", "Average precision"),
            ("precision", "Precision"),
            ("recall", "Recall"),
        )
    )
    versions = " · ".join(
        f"{escape(key)} {escape(v)}" for key, v in sorted(report["versions"].items())
    )
    reviewer = (
        "Scripted review" if change["owner"] == "scripted-local-review" else "Operator review"
    )
    return f"""<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>What did rollback restore? • Signed ratings</title><style>{STYLE}</style>
<main><header><span>Temporal + Lifelong &nbsp; / &nbsp; WSL2</span><strong>Verified replay · {reviewer}</strong></header>
<h1>What did rollback restore?</h1>
<p>The earlier model returned with identical bytes in a new release. Its replacement had already scored <strong>{done["n"]:,} pairs</strong>. Every one still needs review in this simulated incident.</p>
<div class="chain">
<article><small>01 &nbsp; Baseline</small><strong>Version {int(start["version"])}</strong>
<p>The initial prevalence model passed the bootstrap gate on {sum(start["evidence"]["support"]):,} mature ratings.</p><code>{start_id}…</code></article>
<article><small>02 &nbsp; Challenger</small><strong>Version {int(change["version"])}</strong>
<p>Paired Brier loss fell by {abs(ev["upper"]):.4f} on {ev["n"]:,} ratings. The model referred {ev["referrals"]} cases for review.</p><code>{model_id}…</code></article>
<article><small>03 &nbsp; Recovery</small><strong>Version {int(end["version"])}</strong>
<p>After an injected withdrawal the baseline passed a fresh check with Brier loss {end["evidence"]["brier"]:.4f}.</p><code>{start_id}…</code></article>
</div>
<h2>Where performance changed</h2>
<p>At the monitoring cut, {now["matured_prediction_count"]:,} labels had arrived and {now["pending_prediction_count"]} were pending. The challenger caught only <strong class="flag">{now["recall"]:.1%} of negative ratings</strong> at the review threshold. Evidently flagged {int(watch["drift"]["count"])} of seven features for drift.</p>
<table><thead><tr><th scope="col">Challenger</th><td>Review</td><td>Later period</td></tr></thead><tbody>{rows}</tbody></table>
<h2>Inspect the decision</h2>
<details open><summary>Why wait for {ev["early"]["pending"]} labels?</summary>
<p>Across all completions, the candidate&rsquo;s change in loss lay between {ev["early"]["lower"]:.5f} and {ev["early"]["upper"]:.5f}. Our policy required complete feedback even though the ranking was already stable. Reversing the comparison after disclosure failed the gate.</p></details>
<details><summary>What could the model know?</summary><p>Stanford SNAP supplies {audit["cases"]:,} Bitcoin Alpha ratings. This exercise assumes disclosure of the ordered pair before learning the sign, with a simulated one-to-seven-day delay. At fit time {audit["eligible_train"]:,} signs were available. We excluded {audit["pending_train"]} pending responses. All ties used the same earlier history. The target is a negative rating.</p></details>
<details><summary>Did performance trigger the rollback?</summary><p>No. With all labels joined, the challenger still reduced loss by {abs(done["upper"]):.5f}. We injected a withdrawal to test recovery. The authority committed generation 3 and tracked {report["remedies"]:,} affected attempts. No real user intervention occurred.</p></details>
<details><summary>How was recovery checked?</summary><p>The local SQLite journal selected each generation and MLflow mirrored it. The cold verifier loaded pinned BentoML models, checked the stored vectors and clocks, and reproduced {report["receipts"]:,} recorded scores and actions. The independent HTTP outage test is a separate exercise.</p><code>{versions}</code></details>
<footer><span>SNAP Bitcoin Alpha · Historical simulation</span><span>Input {escape(report["input_digest"][:16])}…</span></footer></main></html>"""
