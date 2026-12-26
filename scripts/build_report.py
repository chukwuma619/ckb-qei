"""Build public aggregate report (data/report.json, REPORT.md), one-off static HTML page
(docs/index.html, suitable for GitHub Pages with zero external dependencies), and plain-language
Nervos Talk post draft (TALK_POST_DRAFT.md) directly from the aggregate snapshot files in data/.

Never fabricates numbers. Refuses to treat partial/preview data as a final full-count report unless
--allow-non-final is explicitly passed (in which case all outputs are watermarked as non-final)."""
import argparse
import csv
import datetime
import html
import json
import os
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from qei.common import write_json


def fmt_ckb(x, decimals=0):
    if x is None:
        return "n/a"
    return f"{x:,.{decimals}f}"


def fmt_b(x):
    if x is None:
        return "n/a"
    return f"{x / 1e9:.2f}B"


def fmt_compact_ckb(x):
    if x is None:
        return "n/a"
    if x >= 1e9:
        return f"{x / 1e9:.2f}B"
    if x >= 1e6:
        return f"{x / 1e6:.1f}M"
    return fmt_ckb(x)


def fmt_share_precise(x):
    if x is None:
        return "n/a"
    if 0 < x < 0.001:
        return f"{x * 100:.2f}%"
    return f"{x * 100:.1f}%"


def fmt_pct(x, decimals=2):
    if x is None:
        return "n/a"
    return f"{x * 100:.{decimals}f}%"


def fmt_int(x):
    if x is None:
        return "n/a"
    return f"{int(x):,}"


def read_csv_rows(path, int_cols=(), float_cols=()):
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    if not int_cols and not float_cols:
        return rows
    typed = []
    for r in rows:
        out = dict(r)
        for k in int_cols:
            if k in out and out[k] != "":
                out[k] = int(out[k])
        for k in float_cols:
            if k in out and out[k] != "":
                out[k] = float(out[k])
        typed.append(out)
    return typed


def html_horizontal_bars(items, title, chart_id):
    """Build a responsive, accessible HTML/CSS horizontal bar chart (no JS/SVG text scaling issues)."""
    if not items:
        return ""
    rows = []
    for item in items:
        pct = max(0.0, min(1.0, float(item["share"])))
        pct_val = pct * 100.0
        tone = item.get("tone", "teal")
        fill_cls = f"bar-fill bar-{tone}" + (" bar-nonzero" if pct > 0 else "")
        rows.append(
            f'<div class="bar-row" role="listitem">'
            f'<span class="bar-label">{html.escape(item["label"])}</span>'
            f'<span class="bar-track" aria-hidden="true">'
            f'<span class="{fill_cls}" style="--pct:{pct_val:.3f}%"></span>'
            f'</span>'
            f'<span class="bar-value">{html.escape(item["detail"])}</span>'
            f'</div>'
        )
    return (
        f'<section class="chart" aria-labelledby="{html.escape(chart_id)}">'
        f'<h3 id="{html.escape(chart_id)}">{html.escape(title)}</h3>'
        f'<div class="bar-list" role="list">'
        + "\n".join(rows)
        + "</div></section>"
    )


def svg_horizontal_bars(items, title, width=680, bar_h=24, gap=10):
    """Build a crisp, self-contained inline SVG horizontal bar chart (no JS/external deps)."""
    if not items:
        return ""
    label_w = 190
    val_w = 175
    plot_w = width - label_w - val_w - 20
    top_pad = 34
    height = top_pad + len(items) * (bar_h + gap) + 12
    parts = [
        f'<svg viewBox="0 0 {width} {height}" width="100%" role="img" aria-label="{html.escape(title)}" '
        f'style="max-width:{width}px;height:auto;display:block;font-family:system-ui,-apple-system,sans-serif;">',
        f'<text x="0" y="20" font-size="13" font-weight="600" fill="#1e293b">{html.escape(title)}</text>',
    ]
    for idx, item in enumerate(items):
        y = top_pad + idx * (bar_h + gap)
        pct = max(0.0, min(1.0, float(item["share"])))
        bw = round(pct * plot_w, 1)
        color = item.get("color", "#0f766e")
        parts.append(
            f'<text x="{label_w - 8}" y="{y + bar_h * 0.68:.1f}" text-anchor="end" '
            f'font-size="12" fill="#334155">{html.escape(item["label"])}</text>'
        )
        parts.append(
            f'<rect x="{label_w}" y="{y}" width="{plot_w}" height="{bar_h}" rx="4" fill="#e2e8f0" />'
        )
        if bw > 0:
            parts.append(
                f'<rect x="{label_w}" y="{y}" width="{bw}" height="{bar_h}" rx="4" fill="{color}" />'
            )
        parts.append(
            f'<text x="{label_w + plot_w + 10}" y="{y + bar_h * 0.68:.1f}" '
            f'font-size="12" fill="#0f172a">{html.escape(item["detail"])}</text>'
        )
    parts.append("</svg>")
    return "\n".join(parts)



TX_CMP_LABELS = {
    "exact_match": "Explorer and RPC transaction counts matched",
    "exact_tx_set_explorer_meta_diff": "Explorer's pagination counter differed from the RPC count, but enumerating both ends confirmed the exact same transaction set",
    "rpc_capped_high_tx_address": "not compared because the RPC indexer listing hit its page cap for a high-activity address",
    "diff_partially_unresolved_raw": "counts differed and the difference could not be fully resolved from raw transactions",
    "diff_count_high_tx_unenumerated": "counts differed and the Explorer list was too long to enumerate",
    "diff_resolved_raw_spend_found": "counts differed and a raw-transaction check found a spend",
    "diff_resolved_raw_rpc_ahead_no_impact": "counts differed; raw transactions showed the RPC was ahead, with no effect on the label",
    "diff_resolved_raw_explorer_extra_no_impact": "counts differed; raw transactions showed extra Explorer entries, with no effect on the label",
    "diff_resolved_raw_both_sides_no_impact": "counts differed on both sides; raw transactions showed no effect on the label",
}


def describe_tx_cmp(tx_cmp):
    """Human-readable Explorer vs RPC transaction-count comparison (no raw internal labels)."""
    if not tx_cmp:
        return "n/a"
    parts = []
    for k, n in sorted(tx_cmp.items(), key=lambda kv: (kv[0] != "exact_match", kv[0])):
        label = TX_CMP_LABELS.get(k)
        if label is None:
            label = "comparison errored" if k.startswith("error_") else k.replace("_", " ")
        parts.append(f"{fmt_int(n)} {'check' if n == 1 else 'checks'}: {label}")
    return "; ".join(parts)


def strip_md(text):
    """Remove the small Markdown markers used in report paragraphs, for the HTML page."""
    return text.replace("**", "").replace("`", "")


def _tally_original_non_conclusive(orig_by_class):
    """Tally actual non-conclusive outcome keys from validation.original_sample.by_class."""
    import collections
    counts = collections.Counter()
    for cls in ("large_cells", "small_cells", "dao"):
        for lab in ("exposed", "not_exposed"):
            o = orig_by_class.get(cls, {}).get(lab, {})
            for k, c in o.get("outcomes", {}).items():
                if k == "pass" or k.startswith("fail_"):
                    continue
                counts[k] += c
    return counts


def _describe_non_conclusive_reasons(counts):
    labels = {
        "skipped_large_tx": "skipped because the spending transaction found had more than 300 inputs",
        "inconclusive_truncated_inputs": "inconclusive because the Explorer showed only part of the input list of some transactions and the raw-transaction lookup gave up on transactions with more than 1,000 inputs",
        "inconclusive_too_many_txs": "inconclusive because the Explorer transaction listing exceeded the page cap",
        "inconclusive_no_txs_in_explorer": "inconclusive because the Explorer returned no transactions for the address",
        "inconclusive_no_input_in_window": "inconclusive because no spending transaction appeared within the RPC scan window",
    }
    parts = []
    for k, c in sorted(counts.items()):
        if c <= 0:
            continue
        desc = labels.get(k)
        if desc is None:
            if k.startswith("error_"):
                desc = f"errored ({k})"
            else:
                desc = k.replace("_", " ")
        noun = "check was" if c == 1 else "checks were"
        parts.append(f"{fmt_int(c)} {noun} {desc}")
    return "; ".join(parts)


def validation_followup_notes(validation):
    """Plain sentences describing resolutions, supplemental samples and the original inconclusive checks."""
    fu = validation.get("follow_up")
    if not fu:
        return []
    names = {"large_cells": "large cells", "small_cells": "small cells", "dao": "Nervos DAO"}
    target = validation.get("target_n_per_class_and_label", 100)
    notes = []
    orig = validation.get("original_sample", {}).get("by_class", {})
    short = []
    for cls in ("large_cells", "small_cells", "dao"):
        for lab in ("exposed", "not_exposed"):
            o = orig.get(cls, {}).get(lab, {})
            if not o:
                continue
            if o.get("conclusive_n", 0) < target:
                short.append(f"{names[cls]}, {lab.replace('_', ' ')}: {o['conclusive_n']}")
    nc_counts = _tally_original_non_conclusive(orig)
    n_orig_nc = sum(nc_counts.values())
    reasons_str = _describe_non_conclusive_reasons(nc_counts)
    notes.append(
        f"The original seeded sample had up to {target} locks in each of the six groups. "
        f"{fmt_int(n_orig_nc)} of those checks did not reach a result"
        + (f": {reasons_str}. " if reasons_str else ". ")
        + (f"That left {len(short)} {'group' if len(short) == 1 else 'groups'} short of {target} conclusive checks (" + "; ".join(short) + ")." if short else "")
    )
    resolved = fu.get("resolved_original_checks", [])
    if resolved:
        grp = ", ".join(sorted({names[r["group"].split("/")[0]] + " " + r["group"].split("/")[1].replace("_", " ") for r in resolved}))
        passed = sum(1 for r in resolved if r["resolved_outcome"] == "pass")
        notes.append(
            f"The {len(resolved)} resolved original {'check' if len(resolved) == 1 else 'checks'} ({grp}) "
            f"{'was' if len(resolved) == 1 else 'were'} checked via an alternative raw transaction of the same lock. "
            f"That check passed for {passed} of {len(resolved)}."
        )
    supp = fu.get("supplemental_samples", {})
    if supp:
        bits = []
        for g, d in sorted(supp.items()):
            c, l = g.split("/")
            oc = ", ".join(f"{v} {k.replace('_', ' ')}" for k, v in d["outcomes"].items())
            bits.append(f"{d['drawn']} for {names[c]} {l.replace('_', ' ')} ({oc})")
        n_unresolved_orig = n_orig_nc - len(resolved)
        notes.append(
            (f"The remaining {n_unresolved_orig} inconclusive {'check was' if n_unresolved_orig == 1 else 'checks were'} left as inconclusive. " if n_unresolved_orig > 0 else "")
            + f"To bring every group to at least {target} conclusive checks, supplemental locks were drawn: " + "; ".join(bits) + ". "
            + fu.get("supplement_rule", "")
        )
        notes.append(
            f"Sampling note: supplements were only added to groups that fell short, and only because some original checks "
            f"were inconclusive. So those groups ended up with slightly more than {target} checks, and the choice to add "
            "supplements depended on the original outcomes. The supplemental locks themselves were picked at random from "
            "the rest of the same group, not by hand. Inconclusive checks have no pass or fail result, so the error "
            "intervals only count conclusive checks. The original inconclusive results are kept in the table and in "
            "data/validation.json under original_sample."
        )
    return notes


def build_all(data_dir, out_root, allow_non_final=False, site_url="https://chukwuma619.github.io/ckb-qei/"):
    with open(os.path.join(data_dir, "census.json"), encoding="utf-8") as f:
        census = json.load(f)
    with open(os.path.join(data_dir, "level1.json"), encoding="utf-8") as f:
        level1 = json.load(f)
    with open(os.path.join(data_dir, "validation.json"), encoding="utf-8") as f:
        validation = json.load(f)
    dao_rows = read_csv_rows(
        os.path.join(data_dir, "dao_by_lock.csv"),
        int_cols=("cells", "distinct_locks"),
        float_cols=("capacity_ckb", "deposit_ckb", "withdrawing_ckb"),
    )
    tier_rows = read_csv_rows(
        os.path.join(data_dir, "balance_tiers.csv"),
        int_cols=("cells", "locks", "exposed_locks", "not_exposed_locks", "undetermined_locks"),
        float_cols=("capacity_ckb", "exposed_capacity_ckb", "undetermined_capacity_ckb", "exposed_share"),
    )
    band_rows = read_csv_rows(
        os.path.join(data_dir, "stratum_a_bands.csv"),
        int_cols=("locks", "exposed_locks", "undetermined_locks"),
        float_cols=("capacity_ckb", "exposed_capacity_ckb"),
    )

    is_full = level1.get("mode") == "full_count"
    if not is_full and not allow_non_final:
        sys.exit(
            f"data/level1.json has mode={level1.get('mode')!r} (expected 'full_count'). "
            "Run the full scan first, or pass --allow-non-final to generate a watermarked non-final preview."
        )

    tot = level1["total_default_lock"]
    sa = level1["stratum_a_large_cells"]
    sb = level1["stratum_b_small_cells"]
    dao = level1["nervos_dao_default_lock"]
    prev_cmp = level1.get("comparison_with_preview_20261217")
    recon = level1.get("reconciliation_with_census")

    h_start = min(census["tip_at_start"]["number"], level1["tip_at_start"]["number"])
    h_end = max(census["tip_at_end"]["number"], level1["tip_at_end"]["number"], validation["tip_at_end"]["number"])
    generated_utc = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")

    report_json = {
        "schema_version": "1.0",
        "status": "final_full_count" if is_full else f"non_final_{level1.get('mode', 'unknown')}",
        "generated_utc": generated_utc,
        "block_height_range": [h_start, h_end],
        "definition": {
            "exposed": "Public key has been published on-chain (the exact default lock has consumed at least one cell in a committed transaction). Lower bound; does not mean stolen, at risk today, or breakable with any computer that exists now.",
            "not_exposed": "No committed spend of this exact lock is visible on CKB. Does not prove the key was never shared elsewhere.",
        },
        "census": census,
        "level1_full_count": level1,
        "validation": validation,
        "dao_by_lock": dao_rows,
        "balance_tiers": tier_rows,
        "stratum_a_bands": band_rows,
    }
    write_json(os.path.join(data_dir, "report.json"), report_json)

    BT = chr(96)
    banner_md = ""
    banner_html = ""
    if not is_full:
        banner_md = (
            f"> **NON-FINAL BUILD**: Built from a non-final snapshot ({BT}mode={level1.get('mode')}{BT}). "
            "Do not publish as final results.\n\n"
        )
        banner_html = (
            '<div class="banner warn"><strong>NON-FINAL BUILD:</strong> Built from a non-final snapshot '
            f'(<code>mode={html.escape(str(level1.get("mode")))}</code>). Do not publish as final results.</div>'
        )

    val_by_class = validation.get("by_class", {})
    val_rows_md = []
    val_rows_html = []
    for cls_key, cls_label in (("large_cells", "Large cells (>= 1M CKB)"), ("small_cells", "Small cells (< 1M CKB)"), ("dao", "Nervos DAO (default lock)")):
        c = val_by_class.get(cls_key, {})
        for lab_key, lab_label in (("exposed", "Exposed (sig recovery)"), ("not_exposed", "Not exposed (Explorer)")):
            s = c.get(lab_key, {})
            ci = s.get("error_interval", {})
            cp = ci.get("clopper_pearson_95", [None, None])
            r3 = ci.get("rule_of_three_95_upper")
            ci_str = f"[{fmt_pct(cp[0])}, {fmt_pct(cp[1])}]" + (f" (rule of three <= {fmt_pct(r3)})" if r3 is not None else "")
            supp_col = (f"{fmt_int(s.get('original_inconclusive_or_skipped', s.get('inconclusive_or_skipped')))} | "
                        f"{fmt_int(s.get('original_resolved_by_alternative_tx', 0))} | "
                        f"{fmt_int(s.get('supplemental_checks', 0))} | ") if validation.get("follow_up") else ""
            val_rows_md.append(
                f"| {cls_label} | {lab_label} | {fmt_int(s.get('passed'))}/{fmt_int(s.get('conclusive_n'))} | "
                f"{fmt_int(s.get('failed'))} | " + (supp_col + f"{fmt_int(s.get('inconclusive_or_skipped'))} | " if validation.get("follow_up") else f"{fmt_int(s.get('inconclusive_or_skipped'))} | ") + f"{ci_str} |"
            )
            val_rows_html.append(
                f"<tr><td>{html.escape(cls_label)}</td><td>{html.escape(lab_label)}</td>"
                f"<td class='num'>{fmt_int(s.get('passed'))}/{fmt_int(s.get('conclusive_n'))}</td>"
                f"<td class='num'>{fmt_int(s.get('failed'))}</td>"
                + ((f"<td class='num'>{fmt_int(s.get('original_inconclusive_or_skipped', s.get('inconclusive_or_skipped')))}</td>"
                    f"<td class='num'>{fmt_int(s.get('original_resolved_by_alternative_tx', 0))}</td>"
                    f"<td class='num'>{fmt_int(s.get('supplemental_checks', 0))}</td>") if validation.get("follow_up") else "")
                + f"<td class='num'>{fmt_int(s.get('inconclusive_or_skipped'))}</td>"
                + f"<td>{html.escape(ci_str)}</td></tr>"
            )

    tx_cmp = validation.get("overall", {}).get("tx_count_comparison", {})
    tx_cmp_str = describe_tx_cmp(tx_cmp)

    cross_run = validation.get("cross_run_consistency")
    if cross_run:
        cross_run_md = (
            f"Compared against earlier run ({BT}{cross_run['previous_exposure_file']}{BT}): "
            f"{fmt_int(cross_run['overlapping_locks'])} overlapping locks — "
            f"{fmt_int(cross_run['stays_exposed'])} stayed exposed, "
            f"{fmt_int(cross_run['stays_not_exposed'])} stayed not exposed, "
            f"{fmt_int(cross_run['newly_exposed'])} newly exposed, "
            f"{fmt_int(cross_run['regression_exposed_to_not_exposed'])} regressions (exposed -> not exposed)."
        )
    else:
        cross_run_md = "Not run: no earlier full-count exposure cache was available to compare against. The check runs automatically when an earlier full run exists."

    if prev_cmp:
        in_ci = "inside" if prev_cmp["within_preview_bootstrap_95"] else "outside"
        delta_exp = prev_cmp.get("preview_delta_explanation")
        has_delta_summary = bool(delta_exp and delta_exp.get("summary"))
        prev_md = (
            f"The 17 Dec 2026 preview (blocks {prev_cmp['preview_tip_range'][0]:,}–{prev_cmp['preview_tip_range'][1]:,}) "
            f"estimated **{fmt_pct(prev_cmp['preview_estimate_exposed_share'])}** "
            f"({fmt_b(prev_cmp['preview_estimate_exposed_ckb'])} CKB) with a 95% bootstrap interval of "
            f"**{fmt_pct(prev_cmp['preview_bootstrap_95'][0])}–{fmt_pct(prev_cmp['preview_bootstrap_95'][1])}** "
            f"(assumption-free bounds {fmt_pct(prev_cmp['preview_assumption_free_bounds'][0])}–"
            f"{fmt_pct(prev_cmp['preview_assumption_free_bounds'][1])}). "
            f"This full count measures **{fmt_pct(prev_cmp['full_count_exposed_share'])}** "
            f"({fmt_b(prev_cmp['full_count_exposed_ckb'])} CKB), which falls **{in_ci}** the preview bootstrap interval "
            f"(delta: {prev_cmp['delta_share_vs_preview_estimate'] * 100:+.2f} percentage points)."
        )
        if not has_delta_summary:
            prev_md += (
                f" For small cells (< 1M CKB), the preview sample share was {fmt_pct(prev_cmp['preview_stratum_b_sample_exposed_share'])} "
                f"versus {fmt_pct(prev_cmp['full_count_stratum_b_exposed_share'])} in the full count."
            )
        else:
            heading = (
                "Why the full count is outside the 17 Dec bootstrap interval:"
                if not prev_cmp.get("within_preview_bootstrap_95")
                else "Notes on the preview comparison:"
            )
            prev_md += f"\n\n**{heading}** " + delta_exp["summary"]
    else:
        prev_md = "Preview comparison not available for this run."

    if recon:
        ds = recon.get("diff_share")
        if ds is None:
            diff_share_str = "n/a"
        elif ds != 0 and abs(ds) < 1e-6:
            diff_share_str = f"{ds * 100:+.5f}%"
        else:
            diff_share_str = f"{ds * 100:+.4f}%"
        recon_md = (
            f"Census capacity total (blocks {recon['census_heights'][0]:,}–{recon['census_heights'][1]:,}): "
            f"**{fmt_ckb(recon['census_total_ckb'], 2)} CKB**. "
            f"Full enumeration total (blocks {recon['enumeration_heights'][0]:,}–{recon['enumeration_heights'][1]:,}): "
            f"**{fmt_ckb(recon['enumerated_total_ckb'], 2)} CKB** "
            f"(difference: {recon['diff_ckb']:+,.2f} CKB, {diff_share_str}, attributable to live UTXO changes between block heights)."
        )
    else:
        recon_md = "Census reconciliation not computed for this run."

    dao_xcheck = census.get("cross_check_explorer_dao_total_deposit_ckb")
    dao_xcheck_diff = census.get("cross_check_dao_deposit_diff_ckb")
    if dao_xcheck_diff is None and dao_xcheck is not None:
        dao_xcheck_diff = census["dao_deposit_ckb"] - dao_xcheck
    dao_xcheck_md = (
        f"{fmt_ckb(census['dao_deposit_ckb'], 2)} CKB (RPC) vs {fmt_ckb(dao_xcheck, 2)} CKB (CKB Explorer {BT}total_deposit{BT}, diff {dao_xcheck_diff:+,.2f} CKB)"
        if dao_xcheck is not None
        else f"{fmt_ckb(census['dao_deposit_ckb'], 2)} CKB (Explorer unavailable during run)"
    )

    tier_md_lines = [
        f"| {r['lock_balance_tier_ckb']} | {fmt_int(r['locks'])} | {fmt_int(r['exposed_locks'])} | "
        f"{fmt_int(r['undetermined_locks'])} | {fmt_ckb(float(r['capacity_ckb']))} | "
        f"{fmt_ckb(float(r['exposed_capacity_ckb']))} | {fmt_pct(float(r['exposed_share']))} |"
        for r in tier_rows
    ]
    dao_md_lines = [
        f"| {BT}{r['lock']}{BT} | {fmt_int(r['cells'])} | {fmt_int(r['distinct_locks'])} | "
        f"{fmt_ckb(float(r['capacity_ckb']))} | {fmt_ckb(float(r['deposit_ckb']))} | "
        f"{fmt_ckb(float(r['withdrawing_ckb']))} |"
        for r in dao_rows
    ]

    nl = "\n"
    report_md = (
        f"# CKB Quantum Exposure Index — Report\n\n{banner_md}"
        f"Snapshot window: CKB mainnet blocks **{h_start:,}** to **{h_end:,}** (generated {BT}{generated_utc}{BT}, public RPC {BT}{census['rpc']}{BT}).\n\n"
        "**What \"exposed\" means in this report:** a lock is labelled *exposed* if at least one committed transaction on CKB mainnet has consumed a cell under that exact lock, which publishes its compressed secp256k1 public key recoverably in the witness. **Exposed means public key published on-chain. It does not mean stolen, at risk today, or breakable with any computer that exists now.** All observations come first; the conditional quantum interpretation is kept in a separate section below.\n\n---\n\n"
        "## 1. Observed On-Chain Figures\n\n### Headline Summary\n\n"
        "| Metric | Value | Source File |\n|---|---:|---|\n"
        f"| Default lock ({BT}secp256k1_blake160{BT}) total CKB (census) | {fmt_ckb(census['secp256k1_blake160_total_ckb'])} CKB ({fmt_pct(census.get('secp_share_of_circulating'))} of Explorer circulating supply) | [data/census.json](data/census.json) |\n"
        f"| Default lock total enumerated (full count, no sampling) | {fmt_ckb(tot['capacity_ckb'])} CKB across {fmt_int(tot['cells'])} cells and {fmt_int(tot['locks'])} locks | [data/level1.json](data/level1.json) |\n"
        f"| **Default lock CKB under locks that have spent (Level-1)** | **{fmt_ckb(tot['exposed_capacity_ckb'])} CKB ({fmt_pct(tot['exposed_share'])})** across {fmt_int(tot['exposed_locks'])} locks ({fmt_pct(tot['exposed_lock_share'])} of locks) | [data/level1.json](data/level1.json) |\n"
        f"| Default lock undetermined locks | {fmt_int(tot['undetermined_locks'])} {'lock' if tot['undetermined_locks'] == 1 else 'locks'} ({fmt_ckb(tot['undetermined_capacity_ckb'])} CKB) | [data/level1.json](data/level1.json) |\n"
        f"| Large cells (>= 1M CKB) exposed | {fmt_ckb(sa['exposed_capacity_ckb'])} / {fmt_ckb(sa['capacity_ckb'])} CKB ({fmt_pct(sa['exposed_share'])}); {fmt_int(sa['exposed_locks'])}/{fmt_int(sa['locks'])} locks | [data/level1.json](data/level1.json) |\n"
        f"| Small cells (< 1M CKB) exposed (full count) | {fmt_ckb(sb['exposed_capacity_ckb'])} / {fmt_ckb(sb['capacity_ckb'])} CKB ({fmt_pct(sb['exposed_share'])}); {fmt_int(sb['exposed_locks'])}/{fmt_int(sb['locks'])} locks | [data/level1.json](data/level1.json) |\n"
        f"| Nervos DAO total CKB (all locks) | {fmt_ckb(census['dao_total_ckb'])} CKB ({fmt_int(census['dao_cells'])} cells) | [data/census.json](data/census.json) |\n"
        f"| Nervos DAO deposit cross-check | {dao_xcheck_md} | [data/census.json](data/census.json) |\n"
        f"| Default-lock Nervos DAO exposed (full count) | {fmt_ckb(dao['exposed_capacity_ckb'])} / {fmt_ckb(dao['capacity_ckb'])} CKB ({fmt_pct(dao['exposed_share'])}); {fmt_int(dao['exposed_locks'])}/{fmt_int(dao['locks'])} locks | [data/level1.json](data/level1.json) |\n"
        f"| SPHINCS+ lock adoption | {fmt_ckb(census['sphincs_plus_total_ckb'])} CKB ({fmt_pct(census.get('sphincs_plus_share_of_circulating'))} of supply), {fmt_int(census.get('sphincs_plus_cells'))} cells, {fmt_int(census.get('sphincs_plus_distinct_locks'))} distinct locks; {fmt_pct(census.get('sphincs_plus_share_in_dao'))} in Nervos DAO | [data/census.json](data/census.json) |\n\n"
        f"### Census Reconciliation\n\n{recon_md}\n\n"
        f"### Comparison with the 17 Dec 2026 Sample-Based Preview\n\n{prev_md}\n\n"
        "### Default-Lock Exposure by Lock Balance Tier (Full Count)\n\n"
        "| Lock Balance Tier (CKB) | Locks | Exposed Locks | Undetermined | Total CKB | Exposed CKB | Exposed Share |\n|---|---:|---:|---:|---:|---:|---:|\n"
        + nl.join(tier_md_lines) + "\n\n"
        "### Nervos DAO Breakdown by Lock Family and Phase\n\n"
        "| Lock Family | Cells | Distinct Locks | Total CKB | Deposited CKB | Withdrawing CKB |\n|---|---:|---:|---:|---:|---:|\n"
        + nl.join(dao_md_lines) + "\n\n"
        f"For default-lock Nervos DAO cells specifically: deposited phase is {fmt_pct(dao.get('deposit_exposed_share'))} exposed ({fmt_ckb(dao.get('deposit_exposed_capacity_ckb'))} / {fmt_ckb(dao.get('deposit_capacity_ckb'))} CKB), and withdrawing phase is {fmt_pct(dao.get('withdrawing_exposed_share'))} exposed ({fmt_ckb(dao.get('withdrawing_exposed_capacity_ckb'))} / {fmt_ckb(dao.get('withdrawing_capacity_ckb'))} CKB).\n\n---\n\n"
        "## 2. Classification Validation\n\n"
        f"Independent checks against raw transactions (sighash-all secp256k1 public-key recovery for *exposed*) and the CKB Explorer API (separate database for *not exposed*), seeded with {BT}seed={validation['seed']}{BT} ([data/validation.json](data/validation.json), blocks {validation['tip_at_start']['number']:,}–{validation['tip_at_end']['number']:,}):\n\n"
        + ("| Class | Label & Check | Passed / Conclusive | Failed | Original inconclusive / skipped | Resolved with another transaction | Supplemental checks | Final inconclusive / skipped | 95% Misclassification Interval |\n|---|---|---:|---:|---:|---:|---:|---:|---|\n" if validation.get("follow_up") else
         "| Class | Label & Check | Passed / Conclusive | Failed | Inconclusive / Skipped | 95% Misclassification Interval |\n|---|---|---:|---:|---:|---|\n")
        + nl.join(val_rows_md) + "\n\n"
        f"- **Explorer vs RPC transaction-count comparison:** {tx_cmp_str}.\n"
        f"- **Cross-run monotonicity:** {cross_run_md}\n"
        + "".join(f"- {n}\n" for n in validation_followup_notes(validation))
        + f"- **Undetermined locks (reported separately, never folded in):** large cells = {fmt_int(validation.get('undetermined_locks_by_class', {}).get('large_cells'))}, small cells = {fmt_int(validation.get('undetermined_locks_by_class', {}).get('small_cells'))}, DAO = {fmt_int(validation.get('undetermined_locks_by_class', {}).get('dao'))}.\n\n---\n\n"
        "## 3. Conditional Quantum Interpretation\n\n"
        "Everything above is a factual measurement of which default locks have already published a recoverable secp256k1 public key on-chain.\n\n"
        "**If** a cryptographically relevant quantum computer capable of running Shor's algorithm against secp256k1 existed, the public keys already published on-chain would be the ones it could target offline without waiting for a spend to appear in the mempool. This report makes **no claim** about whether or when such a computer will exist.\n\n"
        "Level-1 is strictly a **lower bound** on CKB behind revealed keys:\n"
        "- A key revealed on CKB through a different lock script (e.g. multisig, Omnilock, ACP) is not caught by an exact default-lock scan.\n"
        "- A key shared off-chain (xpub, co-signer, payment channel open, or another chain) is invisible on-chain.\n"
        "- An unspent default lock is still protected only by secp256k1 at the moment it spends unless it migrates to a post-quantum lock.\n\n---\n\n"
        "## 4. Scope, Privacy, and Reproduction\n\n"
        f"- **In scope:** {BT}secp256k1_blake160{BT} default lock ({BT}hash_type = type{BT}), Nervos DAO cells by lock and phase, and SPHINCS+ adoption metrics.\n"
        "- **Out of scope (deferred):** other lock classes, key-level (Level-2) witness scans, issuer/upgrade authorities, RGB++, live dashboards, Rust CLI, and wallet/migration tools.\n"
        f"- **Privacy:** only aggregates are published. Per-lock working files stay in local gitignored {BT}cache/{BT}.\n"
        f"- **Reproduction:** see [REPRODUCTION.md](REPRODUCTION.md) and [METHODOLOGY.md](METHODOLOGY.md). Every figure above links directly to the JSON/CSV snapshot files in `data/`.\n"
    )
    with open(os.path.join(out_root, "REPORT.md"), "w", encoding="utf-8") as f:
        f.write(report_md)

    docs_dir = os.path.join(out_root, "docs")
    docs_data_dir = os.path.join(docs_dir, "data")
    os.makedirs(docs_data_dir, exist_ok=True)
    for fn in ("census.json", "level1.json", "validation.json", "report.json", "dao_by_lock.csv", "balance_tiers.csv", "stratum_a_bands.csv"):
        src = os.path.join(data_dir, fn)
        if os.path.exists(src):
            shutil.copy2(src, os.path.join(docs_data_dir, fn))

    ov = validation.get("overall", {})
    tot_exp_pass = ov.get("exposed", {}).get("passed", 0)
    tot_exp_conc = ov.get("exposed", {}).get("conclusive_n", 0)
    tot_nexp_pass = ov.get("not_exposed", {}).get("passed", 0)
    tot_nexp_conc = ov.get("not_exposed", {}).get("conclusive_n", 0)
    tot_passed = tot_exp_pass + tot_nexp_pass
    tot_conc = tot_exp_conc + tot_nexp_conc
    tot_failed = ov.get("exposed", {}).get("failed", 0) + ov.get("not_exposed", {}).get("failed", 0)
    tot_inc = ov.get("exposed", {}).get("inconclusive_or_skipped", 0) + ov.get("not_exposed", {}).get("inconclusive_or_skipped", 0)

    tier_chart = html_horizontal_bars(
        [
            {
                "label": r["lock_balance_tier_ckb"] + " CKB",
                "share": float(r["exposed_share"]),
                "detail": f"{fmt_pct(float(r['exposed_share']), 1)} ({fmt_int(r['locks'])} locks)",
                "tone": "teal",
            }
            for r in tier_rows
        ],
        "Default-Lock Exposure Share by Lock Balance Tier",
        "chart-tiers",
    )
    dao_total_val = sum(float(r["capacity_ckb"]) for r in dao_rows) or 1.0
    dao_chart = html_horizontal_bars(
        [
            {
                "label": r["lock"],
                "share": float(r["capacity_ckb"]) / dao_total_val,
                "detail": f"{fmt_ckb(float(r['capacity_ckb']))} CKB ({fmt_share_precise(float(r['capacity_ckb']) / dao_total_val)})",
                "tone": "green" if r["lock"] == "sphincs_plus" else "blue",
            }
            for r in dao_rows[:8]
        ],
        "Nervos DAO Capacity by Lock Family",
        "chart-dao",
    )
    tier_html_rows = "\n".join(
        f"<tr><td>{html.escape(r['lock_balance_tier_ckb'])}</td>"
        f"<td class='num'>{fmt_int(r['locks'])}</td>"
        f"<td class='num'>{fmt_int(r['exposed_locks'])}</td>"
        f"<td class='num'>{fmt_int(r['undetermined_locks'])}</td>"
        f"<td class='num'>{fmt_ckb(float(r['capacity_ckb']))}</td>"
        f"<td class='num'>{fmt_ckb(float(r['exposed_capacity_ckb']))}</td>"
        f"<td class='num'>{fmt_pct(float(r['exposed_share']))}</td></tr>"
        for r in tier_rows
    )
    dao_html_rows = "\n".join(
        f"<tr><td><code>{html.escape(r['lock'])}</code></td>"
        f"<td class='num'>{fmt_int(r['cells'])}</td>"
        f"<td class='num'>{fmt_int(r['distinct_locks'])}</td>"
        f"<td class='num'>{fmt_ckb(float(r['capacity_ckb']))}</td>"
        f"<td class='num'>{fmt_ckb(float(r['deposit_ckb']))}</td>"
        f"<td class='num'>{fmt_ckb(float(r['withdrawing_ckb']))}</td></tr>"
        for r in dao_rows
    )

    total_checks_display = validation.get("total_checks_including_supplements") or validation.get("total_checks_planned")
    def _md_para_html(p):
        p = p.strip()
        if p.startswith("**"):
            end = p.find("**", 2)
            if end != -1:
                head = html.escape(strip_md(p[2:end]))
                rest = html.escape(strip_md(p[end + 2 :]))
                return f"<p><strong>{head}</strong>{rest}</p>"
        return f"<p>{html.escape(strip_md(p))}</p>"

    prev_html = "".join(_md_para_html(p) for p in prev_md.split("\n\n") if p.strip())
    repo_url = "https://github.com/chukwuma619/ckb-qei"
    secp_supply_note = (
        f" &middot; {fmt_pct(census.get('secp_share_of_circulating'))} of supply"
        if census.get("secp_share_of_circulating") is not None
        else ""
    )
    top20_note = ""
    if tot.get("top20_locks_share") is not None:
        top20_exp_part = (
            f" ({fmt_int(tot['top20_exposed'])}/20 exposed)"
            if tot.get("top20_exposed") is not None
            else ""
        )
        top20_note = f" Top 20 locks hold {fmt_pct(tot['top20_locks_share'])} of default-lock CKB{top20_exp_part}."
    undet_note = (
        f" Undetermined: {fmt_int(tot['undetermined_locks'])} "
        f"{'lock' if tot['undetermined_locks'] == 1 else 'locks'} "
        f"({fmt_ckb(tot['undetermined_capacity_ckb'])} CKB)."
    )
    dao_phase_note = ""
    if dao.get("deposit_capacity_ckb") is not None and dao.get("withdrawing_capacity_ckb") is not None:
        dao_phase_note = (
            f'<p class="note">Default-lock Nervos DAO phase split: deposited phase is '
            f'<strong>{fmt_pct(dao.get("deposit_exposed_share"))}</strong> exposed '
            f'({fmt_ckb(dao.get("deposit_exposed_capacity_ckb"))} / {fmt_ckb(dao.get("deposit_capacity_ckb"))} CKB); '
            f'withdrawing phase is <strong>{fmt_pct(dao.get("withdrawing_exposed_share"))}</strong> exposed '
            f'({fmt_ckb(dao.get("withdrawing_exposed_capacity_ckb"))} / {fmt_ckb(dao.get("withdrawing_capacity_ckb"))} CKB).</p>'
        )
    meta_desc = (
        f"Reproducible CKB mainnet snapshot (blocks {h_start:,}–{h_end:,}): "
        f"{fmt_pct(tot['exposed_share'])} of default-lock CKB sits under locks that have spent on-chain; "
        f"SPHINCS+ holds {fmt_compact_ckb(census['sphincs_plus_total_ckb'])} CKB."
    )
    val_fail_word = "failure" if tot_failed == 1 else "failures"
    val_extra_headers = (
        '<th class="num">Original inconclusive</th><th class="num">Resolved with another tx</th>'
        '<th class="num">Supplemental</th><th class="num">Final inconclusive</th>'
        if validation.get("follow_up")
        else '<th class="num">Inconclusive</th>'
    )
    val_notes_html = "".join(f'<p class="note">{html.escape(n)}</p>' for n in validation_followup_notes(validation))
    index_html = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <meta name="color-scheme" content="light dark" />
  <meta name="description" content="{html.escape(meta_desc)}" />
  <meta property="og:title" content="CKB Quantum Exposure Index" />
  <meta property="og:description" content="{html.escape(meta_desc)}" />
  <meta property="og:type" content="website" />
  <title>CKB Quantum Exposure Index — Snapshot</title>
  <style>
    :root {{
      --bg-light: #f8fafc; --bg-dark: #0b1120;
      --card-light: #ffffff; --card-dark: #111827;
      --ink-light: #0f172a; --ink-dark: #e5e7eb;
      --muted-light: #475569; --muted-dark: #9ca3af;
      --line-light: #e2e8f0; --line-dark: #1f2937;
      --soft-light: #f1f5f9; --soft-dark: #172033;
      --accent-light: #0f766e; --accent-dark: #2dd4bf;
      --blue-light: #0369a1; --blue-dark: #38bdf8;
      --green-light: #16a34a; --green-dark: #4ade80;
      --warn-bg-light: #fef3c7; --warn-bg-dark: #451a03;
      --warn-line-light: #f59e0b; --warn-line-dark: #b45309;
      --warn-ink-light: #78350f; --warn-ink-dark: #fde68a;

      --bg: var(--bg-light); --card: var(--card-light); --ink: var(--ink-light);
      --muted: var(--muted-light); --line: var(--line-light); --soft: var(--soft-light);
      --accent: var(--accent-light); --blue: var(--blue-light); --green: var(--green-light);
      --warn-bg: var(--warn-bg-light); --warn-line: var(--warn-line-light); --warn-ink: var(--warn-ink-light);
      color-scheme: light dark;
    }}
    @media (prefers-color-scheme: dark) {{
      :root {{
        --bg: var(--bg-dark); --card: var(--card-dark); --ink: var(--ink-dark);
        --muted: var(--muted-dark); --line: var(--line-dark); --soft: var(--soft-dark);
        --accent: var(--accent-dark); --blue: var(--blue-dark); --green: var(--green-dark);
        --warn-bg: var(--warn-bg-dark); --warn-line: var(--warn-line-dark); --warn-ink: var(--warn-ink-dark);
      }}
    }}
    @supports (color: light-dark(white, black)) {{
      :root {{
        --bg: light-dark(var(--bg-light), var(--bg-dark));
        --card: light-dark(var(--card-light), var(--card-dark));
        --ink: light-dark(var(--ink-light), var(--ink-dark));
        --muted: light-dark(var(--muted-light), var(--muted-dark));
        --line: light-dark(var(--line-light), var(--line-dark));
        --soft: light-dark(var(--soft-light), var(--soft-dark));
        --accent: light-dark(var(--accent-light), var(--accent-dark));
        --blue: light-dark(var(--blue-light), var(--blue-dark));
        --green: light-dark(var(--green-light), var(--green-dark));
        --warn-bg: light-dark(var(--warn-bg-light), var(--warn-bg-dark));
        --warn-line: light-dark(var(--warn-line-light), var(--warn-line-dark));
        --warn-ink: light-dark(var(--warn-ink-light), var(--warn-ink-dark));
      }}
    }}
    * {{ box-sizing: border-box; }}
    body {{ margin: 0; background: var(--bg); color: var(--ink); font: 15px/1.6 system-ui, -apple-system, Segoe UI, Roboto, sans-serif; }}
    .wrap {{ max-width: 980px; margin: 0 auto; padding: 28px 20px 64px; }}
    header.site-head {{ border-bottom: 1px solid var(--line); padding-bottom: 18px; margin-bottom: 20px; }}
    h1 {{ font-size: clamp(1.55rem, 3vw, 2rem); margin: 0 0 6px; letter-spacing: -0.02em; line-height: 1.2; }}
    h2 {{ font-size: 1.22rem; margin: 36px 0 12px; border-bottom: 1px solid var(--line); padding-bottom: 6px; scroll-margin-top: 16px; }}
    h3 {{ font-size: 1rem; margin: 0 0 12px; color: var(--ink); }}
    p.lead {{ color: var(--muted); margin: 0 0 14px; font-size: 0.94rem; }}
    nav.site-nav ul {{ list-style: none; display: flex; flex-wrap: wrap; gap: 8px 16px; margin: 0; padding: 0; font-size: 0.88rem; }}
    nav.site-nav a {{ text-decoration: none; font-weight: 500; }}
    nav.site-nav a:hover {{ text-decoration: underline; }}
    .banner {{ padding: 12px 16px; border-radius: 10px; margin: 16px 0; border: 1px solid var(--line); background: var(--soft); font-size: 0.93rem; }}
    .banner.warn {{ background: var(--warn-bg); border-color: var(--warn-line); color: var(--warn-ink); }}
    .grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(215px, 1fr)); gap: 14px; margin: 20px 0; }}
    .card {{ background: var(--card); border: 1px solid var(--line); border-radius: 12px; padding: 16px 18px; display: flex; flex-direction: column; gap: 4px; }}
    .card .k {{ font-size: 0.74rem; text-transform: uppercase; letter-spacing: 0.05em; color: var(--muted); font-weight: 600; }}
    .card .v {{ font-size: 1.5rem; font-weight: 700; color: var(--ink); line-height: 1.2; font-variant-numeric: tabular-nums; }}
    .card .s {{ font-size: 0.84rem; color: var(--muted); line-height: 1.45; }}
    .panel {{ background: var(--card); border: 1px solid var(--line); border-radius: 12px; padding: 18px 20px; margin: 16px 0; }}
    .panel p:first-child {{ margin-top: 0; }}
    .panel p:last-child {{ margin-bottom: 0; }}
    .note {{ font-size: 0.88rem; color: var(--muted); margin: 12px 0 0; }}
    .chart h3 {{ margin-bottom: 14px; }}
    .bar-list {{ display: flex; flex-direction: column; gap: 10px; }}
    .bar-row {{ display: grid; grid-template-columns: minmax(150px, 190px) minmax(80px, 1fr) minmax(150px, 210px); align-items: center; gap: 12px; font-size: 0.88rem; }}
    .bar-label {{ text-align: right; color: var(--ink); font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 0.82rem; overflow-wrap: anywhere; }}
    .bar-track {{ height: 18px; background: var(--soft); border-radius: 5px; overflow: hidden; display: block; }}
    .bar-fill {{ display: block; height: 100%; width: var(--pct, 0%); border-radius: 5px; }}
    .bar-nonzero {{ min-width: 3px; }}
    .bar-teal {{ background: var(--accent); }}
    .bar-blue {{ background: var(--blue); }}
    .bar-green {{ background: var(--green); }}
    .bar-value {{ color: var(--muted); font-variant-numeric: tabular-nums; white-space: nowrap; }}
    @media (max-width: 640px) {{
      .bar-row {{ grid-template-columns: 1fr auto; gap: 4px 10px; }}
      .bar-label {{ text-align: left; }}
      .bar-track {{ grid-column: 1 / -1; height: 14px; }}
      .bar-value {{ text-align: right; font-size: 0.83rem; }}
    }}
    .table-wrap {{ overflow-x: auto; max-inline-size: 100%; border-radius: 8px; }}
    table {{ width: 100%; border-collapse: separate; border-spacing: 0; font-size: 0.9rem; }}
    thead th {{ position: sticky; inset-block-start: 0; z-index: 1; background: var(--soft); color: var(--muted); font-weight: 600; }}
    th, td {{ padding: 9px 10px; border-bottom: 1px solid var(--line); text-align: left; }}
    tbody tr:last-child td {{ border-bottom: 0; }}
    td.num, th.num {{ text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }}
    code {{ background: var(--soft); padding: 1px 5px; border-radius: 4px; font-size: 0.87em; }}
    a {{ color: var(--accent); }}
    .file-list {{ margin: 0; padding-left: 18px; display: grid; gap: 6px; }}
    footer {{ margin-top: 44px; padding-top: 16px; border-top: 1px solid var(--line); font-size: 0.84rem; color: var(--muted); }}
  </style>
</head>
<body>
<div class="wrap">
  <header class="site-head">
    <h1>CKB Quantum Exposure Index</h1>
    <p class="lead">Static snapshot of CKB mainnet blocks <strong>{h_start:,}–{h_end:,}</strong> &middot; Generated <code>{html.escape(generated_utc)}</code> &middot; Public RPC <code>{html.escape(census["rpc"])}</code></p>
    <nav class="site-nav" aria-label="Page navigation">
      <ul>
        <li><a href="#measurements">Measurements</a></li>
        <li><a href="#dao">Nervos DAO</a></li>
        <li><a href="#validation">Validation</a></li>
        <li><a href="#interpretation">Interpretation</a></li>
        <li><a href="#files">Data files</a></li>
        <li><a href="{repo_url}">GitHub</a></li>
        <li><a href="{repo_url}/blob/main/METHODOLOGY.md">Methodology</a></li>
        <li><a href="{repo_url}/blob/main/REPRODUCTION.md">Reproduction</a></li>
      </ul>
    </nav>
  </header>
  <main>
    {banner_html}
    <div class="banner"><strong>What &ldquo;exposed&rdquo; means:</strong> the lock's secp256k1 public key has been published on-chain because at least one committed transaction consumed a cell under that exact lock. It does <strong>not</strong> mean stolen, at risk today, or breakable with any computer that exists now. Level-1 is a lower bound.</div>
    <div class="grid">
      <div class="card"><div class="k">Default-Lock Exposed</div><div class="v">{fmt_pct(tot["exposed_share"])}</div><div class="s">{fmt_b(tot["exposed_capacity_ckb"])} of {fmt_b(tot["capacity_ckb"])} CKB<br/>{fmt_int(tot["exposed_locks"])} of {fmt_int(tot["locks"])} locks{secp_supply_note}</div></div>
      <div class="card"><div class="k">Nervos DAO &middot; Default Lock</div><div class="v">{fmt_pct(dao["exposed_share"])}</div><div class="s">{fmt_b(dao["exposed_capacity_ckb"])} of {fmt_b(dao["capacity_ckb"])} CKB<br/>{fmt_int(dao["exposed_locks"])} of {fmt_int(dao["locks"])} locks</div></div>
      <div class="card"><div class="k">SPHINCS+ Adoption</div><div class="v">{fmt_compact_ckb(census["sphincs_plus_total_ckb"])} CKB</div><div class="s">{fmt_pct(census.get("sphincs_plus_share_of_circulating"))} of supply &middot; {fmt_int(census.get("sphincs_plus_cells"))} cells &middot; {fmt_int(census.get("sphincs_plus_distinct_locks"))} locks<br/>{fmt_pct(census.get("sphincs_plus_share_in_dao"))} in Nervos DAO</div></div>
      <div class="card"><div class="k">Validation</div><div class="v">{fmt_int(tot_passed)}/{fmt_int(tot_conc)}</div><div class="s">{fmt_int(total_checks_display)} checks &middot; {fmt_int(tot_failed)} {val_fail_word} &middot; {fmt_int(tot_inc)} inconclusive<br/>3 classes &times; 2 labels (seed {validation["seed"]})</div></div>
    </div>
    <h2 id="measurements">1. Observed On-Chain Measurements</h2>
    <div class="panel">{tier_chart}</div>
    <div class="panel">
      <h3 id="tier-table-title">Default-Lock Exposure by Balance Tier (Full Count, No Sampling)</h3>
      <div class="table-wrap" tabindex="0" role="region" aria-labelledby="tier-table-title">
        <table><thead><tr><th>Lock Balance Tier (CKB)</th><th class="num">Locks</th><th class="num">Exposed Locks</th><th class="num">Undetermined</th><th class="num">Total CKB</th><th class="num">Exposed CKB</th><th class="num">Exposed Share</th></tr></thead><tbody>{tier_html_rows}</tbody></table>
      </div>
      <p class="note">Large cells (&ge; 1M CKB): {fmt_pct(sa["exposed_share"])} exposed ({fmt_ckb(sa["exposed_capacity_ckb"])} / {fmt_ckb(sa["capacity_ckb"])} CKB; {fmt_int(sa["exposed_locks"])}/{fmt_int(sa["locks"])} locks). Small cells (&lt; 1M CKB): {fmt_pct(sb["exposed_share"])} exposed ({fmt_ckb(sb["exposed_capacity_ckb"])} / {fmt_ckb(sb["capacity_ckb"])} CKB; {fmt_int(sb["exposed_locks"])}/{fmt_int(sb["locks"])} locks).{top20_note}{undet_note}</p>
    </div>
    <div class="panel"><h3>Comparison with 17 Dec 2026 Preview &amp; Census Reconciliation</h3>{prev_html}<p>{html.escape(strip_md(recon_md))}</p><p><strong>DAO deposit cross-check:</strong> {html.escape(strip_md(dao_xcheck_md))}</p></div>
    <h2 id="dao">2. Nervos DAO by Lock Family and Phase</h2>
    <div class="panel">{dao_chart}</div>
    <div class="panel">
      <h3 id="dao-table-title">Nervos DAO Breakdown</h3>
      <div class="table-wrap" tabindex="0" role="region" aria-labelledby="dao-table-title">
        <table><thead><tr><th>Lock Family</th><th class="num">Cells</th><th class="num">Distinct Locks</th><th class="num">Total CKB</th><th class="num">Deposited CKB</th><th class="num">Withdrawing CKB</th></tr></thead><tbody>{dao_html_rows}</tbody></table>
      </div>
      {dao_phase_note}
    </div>
    <h2 id="validation">3. Classification Validation</h2>
    <div class="panel">
      <h3 id="val-table-title">Per-Class Validation Results</h3>
      <div class="table-wrap" tabindex="0" role="region" aria-labelledby="val-table-title">
        <table><thead><tr><th>Class</th><th>Label &amp; Check</th><th class="num">Passed / Conclusive</th><th class="num">Failed</th>{val_extra_headers}<th>95% Error Interval</th></tr></thead><tbody>{"".join(val_rows_html)}</tbody></table>
      </div>
      <p class="note"><strong>Explorer vs RPC tx counts:</strong> {html.escape(tx_cmp_str)}.<br/><strong>Cross-run consistency:</strong> {html.escape(cross_run_md)}</p>
      {val_notes_html}
    </div>
    <h2 id="interpretation">4. Conditional Quantum Interpretation</h2>
    <div class="panel"><p>The figures above are observed facts about on-chain spend history and recoverable secp256k1 signatures. <strong>If</strong> a cryptographically relevant quantum computer capable of running Shor's algorithm against secp256k1 ever existed, public keys already published on-chain would be the ones it could target offline. This snapshot makes no timeline claim and does not mean any funds are at risk today.</p><p>Level-1 is strictly a lower bound: keys revealed through other locks on CKB, on other chains, or off-chain (such as xpubs, co-signers, or channel opens) are not counted here.</p></div>
    <h2 id="files">5. Snapshot Files</h2>
    <div class="panel"><ul class="file-list"><li><a href="./data/report.json">data/report.json</a> &mdash; combined aggregate report JSON</li><li><a href="./data/census.json">data/census.json</a> &mdash; capacity census, SPHINCS+ metrics, and Explorer DAO cross-check</li><li><a href="./data/level1.json">data/level1.json</a> &mdash; full Level-1 exposure counts and preview comparison</li><li><a href="./data/validation.json">data/validation.json</a> &mdash; per-class validation counts and 95% error intervals</li><li><a href="./data/balance_tiers.csv">data/balance_tiers.csv</a> &mdash; exposure by lock balance tier</li><li><a href="./data/stratum_a_bands.csv">data/stratum_a_bands.csv</a> &mdash; large-cell (&ge; 1M CKB) locks by balance band</li><li><a href="./data/dao_by_lock.csv">data/dao_by_lock.csv</a> &mdash; Nervos DAO breakdown by lock family and phase</li></ul></div>
  </main>
  <footer>CKB Quantum Exposure Index &middot; Aggregates only; no tracking, no server, no address lists.</footer>
</div>
</body>
</html>
"""
    with open(os.path.join(docs_dir, "index.html"), "w", encoding="utf-8") as f:
        f.write(index_html)

    fu = validation.get("follow_up")
    target = validation.get("target_n_per_class_and_label", 100)
    planned = validation.get("total_checks_planned", 0)
    tx_total = sum(tx_cmp.values()) if tx_cmp else 0
    if fu:
        orig_by_cls = validation.get("original_sample", {}).get("by_class", {})
        nc_counts = _tally_original_non_conclusive(orig_by_cls)
        n_orig_nc = sum(nc_counts.values())
        reasons_str = _describe_non_conclusive_reasons(nc_counts)
        resolved = fu.get("resolved_original_checks", [])
        n_resolved = len(resolved)
        n_resolved_pass = sum(1 for r in resolved if r.get("resolved_outcome") == "pass")
        supp_map = fu.get("supplemental_samples", {})
        n_supp = sum(d["drawn"] for d in supp_map.values())
        n_supp_groups = len(supp_map)
        supp_pass = sum(c for d in supp_map.values() for k, c in d["outcomes"].items() if k == "pass")
        orig_short = []
        names = {"large_cells": "large cells", "small_cells": "small cells", "dao": "DAO"}
        for cls in ("large_cells", "small_cells", "dao"):
            for lab in ("exposed", "not_exposed"):
                o = orig_by_cls.get(cls, {}).get(lab, {})
                if o and o.get("conclusive_n", 0) < target:
                    orig_short.append(f"{names[cls]} {'exposed' if lab == 'exposed' else 'not exposed'} {o['conclusive_n']}")
        min_conc = min(
            validation["by_class"][c][l]["conclusive_n"]
            for c in ("large_cells", "small_cells", "dao")
            for l in ("exposed", "not_exposed")
        )
        n_unresolved_orig = n_orig_nc - n_resolved
        supp_para = ""
        if n_resolved > 0:
            supp_para += (
                f"For the {fmt_int(n_resolved)} resolved original {'check' if n_resolved == 1 else 'checks'}, "
                f"an alternative raw transaction of the same lock was checked and {fmt_int(n_resolved_pass)} of {fmt_int(n_resolved)} passed. "
            )
        if n_supp > 0:
            supp_para += (
                (f"The remaining {fmt_int(n_unresolved_orig)} inconclusive {'check was' if n_unresolved_orig == 1 else 'checks were'} left as they were, and " if n_unresolved_orig > 0 else "")
                + f"{fmt_int(n_supp)} extra {'lock was' if n_supp == 1 else 'locks were'} drawn at random from the same "
                f"{'group' if n_supp_groups == 1 else f'{n_supp_groups} groups'}, using the same seed, until each group reached {fmt_int(target)} conclusive checks. "
                f"{fmt_int(supp_pass)} of those {fmt_int(n_supp)} passed. "
                f"Because the extras were only added where checks came back inconclusive, "
                f"{'that group' if n_supp_groups == 1 else f'those {n_supp_groups} groups'} ended up with more than {fmt_int(target)} checks. "
                f"The extra locks were still chosen at random, not by hand."
            )
        if tot_failed == 0 and min_conc > 0:
            bound_sentence = f"With no failures in {fmt_int(min_conc)} conclusive checks, the 95% rule-of-three upper bound on the misclassification rate in each group is about {fmt_pct(3.0 / min_conc, 2)}."
        else:
            bound_sentence = f"Per-group 95% Clopper-Pearson misclassification intervals are reported in {BT}data/validation.json{BT} and {BT}REPORT.md{BT}."
        val_text = (
            f"The proposal asks for at least {fmt_int(target)} checked locks in each of six groups: large cells, small cells and default-lock DAO, "
            f"each split into exposed and not exposed. The first seeded sample (seed {validation['seed']}) drew up to {fmt_int(target)} locks per group, "
            f"{fmt_int(planned)} in total. "
            + (
                f"{fmt_int(n_orig_nc)} of those checks didn't reach a result: {reasons_str}. "
                + (f"That left {len(orig_short)} {'group' if len(orig_short) == 1 else 'groups'} under {fmt_int(target)} conclusive checks ({', '.join(orig_short)})." if orig_short else "")
                if n_orig_nc > 0
                else "All original checks reached a conclusive result."
            )
            + (f"\n\n{supp_para.strip()}" if supp_para.strip() else "")
            + f"\n\nIn the end, the smallest group has {fmt_int(min_conc)} conclusive checks. "
            f"{fmt_int(tot_exp_pass)} of {fmt_int(tot_exp_conc)} exposed checks passed "
            f"signature recovery from the raw transaction, and {fmt_int(tot_nexp_pass)} of {fmt_int(tot_nexp_conc)} "
            f"not-exposed checks passed the Explorer check, with {fmt_int(tot_failed)} {'failure' if tot_failed == 1 else 'failures'}. "
            f"{bound_sentence} "
            f"The Explorer and RPC transaction counts matched for {fmt_int(tx_cmp.get('exact_match', 0))} of the {fmt_int(tx_total)} checks. "
            f"The per-group numbers, including the original inconclusive results, are in {BT}data/validation.json{BT} and {BT}REPORT.md{BT}."
        )
    else:
        tot_inc = ov.get("exposed", {}).get("inconclusive_or_skipped", 0) + ov.get("not_exposed", {}).get("inconclusive_or_skipped", 0)
        tot_conc = tot_exp_conc + tot_nexp_conc
        tx_exact = tx_cmp.get("exact_match", 0)
        tx_meta_diff = tx_cmp.get("exact_tx_set_explorer_meta_diff", 0)
        if tx_meta_diff and tx_exact + tx_meta_diff == tx_total:
            tx_sentence = (
                f"Explorer and RPC transaction counts matched exactly for {fmt_int(tx_exact)} of the {fmt_int(tx_total)} checks; "
                f"for the remaining {fmt_int(tx_meta_diff)}, Explorer's pagination counter differed from the RPC count, "
                f"but listing transactions from both ends confirmed the exact same transaction set."
            )
        elif tx_cmp:
            tx_sentence = f"Explorer vs RPC transaction counts: {describe_tx_cmp(tx_cmp)}."
        else:
            tx_sentence = "Explorer vs RPC transaction-count comparison was not available."
        if tot_inc == 0:
            conc_sentence = f"Every check reached a conclusive result ({fmt_int(tot_inc)} inconclusive, {fmt_int(tot_failed)} {'failure' if tot_failed == 1 else 'failures'}):"
        else:
            conc_sentence = f"{fmt_int(tot_conc)} checks reached a conclusive result ({fmt_int(tot_inc)} inconclusive, {fmt_int(tot_failed)} {'failure' if tot_failed == 1 else 'failures'}):"
        group_stats = [
            validation.get("by_class", {}).get(c, {}).get(l, {})
            for c in ("large_cells", "small_cells", "dao")
            for l in ("exposed", "not_exposed")
        ]
        group_conc = [g.get("conclusive_n", 0) for g in group_stats if g]
        min_group_conc = min(group_conc) if group_conc else 0
        if tot_failed == 0 and min_group_conc > 0:
            cp_uppers = [
                g.get("error_interval", {}).get("clopper_pearson_95", [None, None])[1]
                for g in group_stats
                if g.get("error_interval", {}).get("clopper_pearson_95", [None, None])[1] is not None
            ]
            r3_uppers = [
                g.get("error_interval", {}).get("rule_of_three_95_upper")
                for g in group_stats
                if g.get("error_interval", {}).get("rule_of_three_95_upper") is not None
            ]
            worst_cp = max(cp_uppers) if cp_uppers else None
            worst_r3 = max(r3_uppers) if r3_uppers else (3.0 / min_group_conc)
            ov_cp_vals = [
                ov.get(l, {}).get("error_interval", {}).get("clopper_pearson_95", [None, None])[1]
                for l in ("exposed", "not_exposed")
                if ov.get(l, {}).get("error_interval", {}).get("clopper_pearson_95", [None, None])[1] is not None
            ]
            ov_conc_vals = [ov.get(l, {}).get("conclusive_n", 0) for l in ("exposed", "not_exposed")]
            ov_note = ""
            if ov_cp_vals and len(set(ov_conc_vals)) == 1:
                ov_note = f"; overall 0.00%–{fmt_pct(max(ov_cp_vals), 2)} across {fmt_int(ov_conc_vals[0])} checks per label"
            elif ov_cp_vals:
                ov_note = f"; overall upper bound {fmt_pct(max(ov_cp_vals), 2)}"
            cp_part = f" (exact Clopper-Pearson 0.00%–{fmt_pct(worst_cp, 2)}{ov_note})" if worst_cp is not None else ""
            bound_sentence = (
                f"With 0 failures in at least {fmt_int(min_group_conc)} conclusive checks per group, "
                f"the 95% rule-of-three upper bound on the misclassification rate in each group is about {fmt_pct(worst_r3, 2)}{cp_part}."
            )
        else:
            bound_sentence = f"Per-group 95% Clopper-Pearson misclassification intervals are reported in {BT}data/validation.json{BT} and {BT}REPORT.md{BT}."
        val_text = (
            f"The methodology calls for up to {fmt_int(target)} checked locks in each of six groups: large cells, small cells, and default-lock DAO, each split into exposed and not exposed "
            f"({fmt_int(planned)} checks total, seed {validation['seed']}). "
            f"{conc_sentence} "
            f"{fmt_int(tot_exp_pass)} of {fmt_int(tot_exp_conc)} exposed checks passed secp256k1 signature recovery on a raw spending transaction, and "
            f"{fmt_int(tot_nexp_pass)} of {fmt_int(tot_nexp_conc)} not-exposed checks passed the independent CKB Explorer check "
            f"(resolving truncated input lists through Explorer's full transaction endpoint). "
            f"{bound_sentence} "
            f"{tx_sentence} Per-group numbers are in {BT}data/validation.json{BT} and {BT}REPORT.md{BT}."
        )
    undet_n = tot["undetermined_locks"]
    undet_word = "lock" if undet_n == 1 else "locks"
    if dao_xcheck is None:
        dao_xcheck_sentence = f"The Explorer {BT}total_deposit{BT} cross-check was unavailable during this run."
    elif dao_xcheck_diff is not None and abs(dao_xcheck_diff) < 1e-6:
        dao_xcheck_sentence = (
            f"The DAO deposit total from the RPC ({fmt_ckb(census['dao_deposit_ckb'], 2)} CKB) matches the Explorer's {BT}total_deposit{BT} "
            f"({fmt_ckb(dao_xcheck, 2)} CKB)."
        )
    else:
        dao_xcheck_sentence = (
            f"The DAO deposit total from the RPC ({fmt_ckb(census['dao_deposit_ckb'], 2)} CKB) differed from the Explorer's {BT}total_deposit{BT} "
            f"({fmt_ckb(dao_xcheck, 2)} CKB) by {dao_xcheck_diff:+,.2f} CKB."
        )

    inside_free = prev_cmp.get("within_preview_assumption_free_bounds") if prev_cmp else None
    talk_draft = (
        f"{banner_md}The CKB Quantum Exposure Index full count is finished. Below are the results from CKB mainnet, "
        f"taken between blocks {h_start:,} and {h_end:,}.\n\n"
        "\"Exposed\" here only means the lock has spent at least once on-chain, so its compressed secp256k1 public key can be "
        "recovered from the witness. It doesn't mean the funds were stolen or that anyone can break them today.\n\n"
        "Results\n\n"
        f"Every default lock was counted, with no sampling. There are {fmt_ckb(tot['capacity_ckb'])} CKB under the default lock "
        f"({BT}secp256k1_blake160{BT}), spread over {fmt_int(tot['locks'])} locks and {fmt_int(tot['cells'])} cells. "
        f"Of that, {fmt_ckb(tot['exposed_capacity_ckb'])} CKB ({fmt_pct(tot['exposed_share'])}) sits under locks that have spent before. "
        f"That's {fmt_int(tot['exposed_locks'])} locks, or {fmt_pct(tot['exposed_lock_share'])} of all default locks. "
        f"{fmt_int(undet_n)} {undet_word} ({fmt_ckb(tot['undetermined_capacity_ckb'])} CKB) couldn't be classified and is reported separately.\n\n"
        f"- Large cells (locks holding at least one cell of 1M CKB or more): {fmt_pct(sa['exposed_share'])} exposed, "
        f"{fmt_ckb(sa['exposed_capacity_ckb'])} of {fmt_ckb(sa['capacity_ckb'])} CKB ({fmt_int(sa['exposed_locks'])} of {fmt_int(sa['locks'])} locks).\n"
        f"- Small cells (locks holding at least one cell under 1M CKB): {fmt_pct(sb['exposed_share'])} exposed, "
        f"{fmt_ckb(sb['exposed_capacity_ckb'])} of {fmt_ckb(sb['capacity_ckb'])} CKB ({fmt_int(sb['exposed_locks'])} of {fmt_int(sb['locks'])} locks).\n"
        f"- Nervos DAO holds {fmt_ckb(census['dao_total_ckb'])} CKB in total across {fmt_int(census['dao_cells'])} cells. "
        f"{dao_xcheck_sentence} For DAO cells under the default lock, {fmt_pct(dao['exposed_share'])} of the CKB is under locks that have spent before "
        f"({fmt_ckb(dao['exposed_capacity_ckb'])} of {fmt_ckb(dao['capacity_ckb'])} CKB, {fmt_int(dao['exposed_locks'])} of {fmt_int(dao['locks'])} locks).\n"
        f"- SPHINCS+ locks hold {fmt_ckb(census['sphincs_plus_total_ckb'])} CKB, which is {fmt_pct(census.get('sphincs_plus_share_of_circulating'))} of circulating supply, "
        f"in {fmt_int(census.get('sphincs_plus_cells'))} cells under {fmt_int(census.get('sphincs_plus_distinct_locks'))} distinct locks. "
        f"{fmt_pct(census.get('sphincs_plus_share_in_dao'))} of that is in Nervos DAO.\n\n"
        "A lock can hold both large and small cells, so the large-cell and small-cell groups overlap and their lock counts don't add up to the total.\n\n"
        "Compared with the 17 Dec preview\n\n"
        f"{strip_md(prev_md)}"
        + (" The full count is still inside the preview's assumption-free bounds." if inside_free else "")
        + "\n\n"
        f"Validation\n\n{val_text}\n\n"
        "What this means for quantum risk\n\n"
        "If a quantum computer able to run Shor's algorithm against secp256k1 ever exists, the public keys already on-chain are the ones "
        "it could attack offline. I'm not making any claim about if or when that will happen. The figure is also a lower bound, because a key "
        "revealed through another lock type, or off-chain, won't show up in a scan of default-lock spends.\n\n"
        "Code, report and reproduction\n\n"
        "- Code, full report, methodology, and the aggregate JSON/CSV files: https://github.com/chukwuma619/ckb-qei\n"
        f"- Static report page: {site_url}\n"
        f"- {BT}./reproduce.sh{BT} reruns the whole thing against the public RPC (see {BT}REPRODUCTION.md{BT}), and {BT}lock_has_spent{BT} in "
        f"{BT}qei/common.py{BT} checks a single lock locally. A rerun reads the chain as it is at that time, so the numbers will move a bit as cells are "
        f"created and spent. Only aggregates are published. The per-lock working files stay local in {BT}cache/{BT}.\n"
    )
    with open(os.path.join(out_root, "TALK_POST_DRAFT.md"), "w", encoding="utf-8") as f:
        f.write(talk_draft)

    print(f"Built report.json, REPORT.md, docs/index.html, and TALK_POST_DRAFT.md (status={report_json['status']})")


def main():
    ap = argparse.ArgumentParser(description="Build public aggregate report, static HTML page, and Talk post draft")
    ap.add_argument("--data-dir", default="data", help="Directory containing census.json, level1.json, validation.json")
    ap.add_argument("--out-root", default=".", help="Repo root for REPORT.md, docs/index.html, TALK_POST_DRAFT.md")
    ap.add_argument("--allow-non-final", action="store_true", help="Allow building watermarked outputs from non-final snapshots")
    ap.add_argument("--site-url", default="https://chukwuma619.github.io/ckb-qei/", help="Published static report URL for TALK_POST_DRAFT.md")
    args = ap.parse_args()
    build_all(args.data_dir, args.out_root, allow_non_final=args.allow_non_final, site_url=args.site_url)


if __name__ == "__main__":
    main()
