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


def fmt_pct(x, decimals=2):
    if x is None:
        return "n/a"
    return f"{x * 100:.{decimals}f}%"


def fmt_int(x):
    if x is None:
        return "n/a"
    return f"{int(x):,}"


def read_csv_rows(path):
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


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


def build_all(data_dir, out_root, allow_non_final=False):
    census = json.load(open(os.path.join(data_dir, "census.json"), encoding="utf-8"))
    level1 = json.load(open(os.path.join(data_dir, "level1.json"), encoding="utf-8"))
    validation = json.load(open(os.path.join(data_dir, "validation.json"), encoding="utf-8"))
    dao_rows = read_csv_rows(os.path.join(data_dir, "dao_by_lock.csv"))
    tier_rows = read_csv_rows(os.path.join(data_dir, "balance_tiers.csv"))
    band_rows = read_csv_rows(os.path.join(data_dir, "stratum_a_bands.csv"))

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
            "Do not publish as final Phase 1 results.\n\n"
        )
        banner_html = (
            '<div class="banner warn"><strong>NON-FINAL BUILD:</strong> Built from a non-final snapshot '
            f'(<code>mode={html.escape(str(level1.get("mode")))}</code>). Do not publish as final Phase 1 results.</div>'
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
            val_rows_md.append(
                f"| {cls_label} | {lab_label} | {fmt_int(s.get('passed'))}/{fmt_int(s.get('conclusive_n'))} | "
                f"{fmt_int(s.get('failed'))} | {fmt_int(s.get('inconclusive_or_skipped'))} | {ci_str} |"
            )
            val_rows_html.append(
                f"<tr><td>{html.escape(cls_label)}</td><td>{html.escape(lab_label)}</td>"
                f"<td class='num'>{fmt_int(s.get('passed'))}/{fmt_int(s.get('conclusive_n'))}</td>"
                f"<td class='num'>{fmt_int(s.get('failed'))}</td>"
                f"<td class='num'>{fmt_int(s.get('inconclusive_or_skipped'))}</td>"
                f"<td>{html.escape(ci_str)}</td></tr>"
            )

    tx_cmp = validation.get("overall", {}).get("tx_count_comparison", {})
    tx_cmp_str = ", ".join(f"{k}: {v}" for k, v in sorted(tx_cmp.items())) if tx_cmp else "n/a"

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
        cross_run_md = "No earlier full-run exposure cache was present in this directory; cross-run monotonicity check activates automatically when a prior run exists."

    if prev_cmp:
        in_ci = "inside" if prev_cmp["within_preview_bootstrap_95"] else "outside"
        prev_md = (
            f"The 17 Dec 2026 preview (blocks {prev_cmp['preview_tip_range'][0]:,}–{prev_cmp['preview_tip_range'][1]:,}) "
            f"estimated **{fmt_pct(prev_cmp['preview_estimate_exposed_share'])}** "
            f"({fmt_b(prev_cmp['preview_estimate_exposed_ckb'])} CKB) with a 95% bootstrap interval of "
            f"**{fmt_pct(prev_cmp['preview_bootstrap_95'][0])}–{fmt_pct(prev_cmp['preview_bootstrap_95'][1])}** "
            f"(assumption-free bounds {fmt_pct(prev_cmp['preview_assumption_free_bounds'][0])}–"
            f"{fmt_pct(prev_cmp['preview_assumption_free_bounds'][1])}). "
            f"This full count measures **{fmt_pct(prev_cmp['full_count_exposed_share'])}** "
            f"({fmt_b(prev_cmp['full_count_exposed_ckb'])} CKB), which falls **{in_ci}** the preview bootstrap interval "
            f"(delta: {prev_cmp['delta_share_vs_preview_estimate'] * 100:+.2f} percentage points). "
            f"For small cells (< 1M CKB), the preview sample share was {fmt_pct(prev_cmp['preview_stratum_b_sample_exposed_share'])} "
            f"versus {fmt_pct(prev_cmp['full_count_stratum_b_exposed_share'])} in the full count."
        )
    else:
        prev_md = "Preview comparison not available for this run."

    if recon:
        recon_md = (
            f"Census capacity total (blocks {recon['census_heights'][0]:,}–{recon['census_heights'][1]:,}): "
            f"**{fmt_ckb(recon['census_total_ckb'], 2)} CKB**. "
            f"Full enumeration total (blocks {recon['enumeration_heights'][0]:,}–{recon['enumeration_heights'][1]:,}): "
            f"**{fmt_ckb(recon['enumerated_total_ckb'], 2)} CKB** "
            f"(difference: {recon['diff_ckb']:+,.2f} CKB, {recon['diff_share'] * 100:+.4f}%, attributable to live UTXO changes between block heights)."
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
        f"# CKB Quantum Exposure Index — Phase 1 Report\n\n{banner_md}"
        f"Snapshot window: CKB mainnet blocks **{h_start:,}** to **{h_end:,}** (generated {BT}{generated_utc}{BT}, public RPC {BT}{census['rpc']}{BT}).\n\n"
        "**What \"exposed\" means in this report:** a lock is labelled *exposed* if at least one committed transaction on CKB mainnet has consumed a cell under that exact lock, which publishes its compressed secp256k1 public key recoverably in the witness. **Exposed means public key published on-chain. It does not mean stolen, at risk today, or breakable with any computer that exists now.** All observations come first; the conditional quantum interpretation is kept in a separate section below.\n\n---\n\n"
        "## 1. Observed On-Chain Figures\n\n### Headline Summary\n\n"
        "| Metric | Value | Source File |\n|---|---:|---|\n"
        f"| Default lock ({BT}secp256k1_blake160{BT}) total CKB (census) | {fmt_ckb(census['secp256k1_blake160_total_ckb'])} CKB ({fmt_pct(census.get('secp_share_of_circulating'))} of Explorer circulating supply) | {BT}data/census.json{BT} |\n"
        f"| Default lock total enumerated (full count, no sampling) | {fmt_ckb(tot['capacity_ckb'])} CKB across {fmt_int(tot['cells'])} cells and {fmt_int(tot['locks'])} locks | {BT}data/level1.json{BT} |\n"
        f"| **Default lock CKB under locks that have spent (Level-1)** | **{fmt_ckb(tot['exposed_capacity_ckb'])} CKB ({fmt_pct(tot['exposed_share'])})** across {fmt_int(tot['exposed_locks'])} locks ({fmt_pct(tot['exposed_lock_share'])} of locks) | {BT}data/level1.json{BT} |\n"
        f"| Default lock undetermined locks | {fmt_int(tot['undetermined_locks'])} locks ({fmt_ckb(tot['undetermined_capacity_ckb'])} CKB) | {BT}data/level1.json{BT} |\n"
        f"| Large cells (>= 1M CKB) exposed | {fmt_ckb(sa['exposed_capacity_ckb'])} / {fmt_ckb(sa['capacity_ckb'])} CKB ({fmt_pct(sa['exposed_share'])}); {fmt_int(sa['exposed_locks'])}/{fmt_int(sa['locks'])} locks | {BT}data/level1.json{BT} |\n"
        f"| Small cells (< 1M CKB) exposed (full count) | {fmt_ckb(sb['exposed_capacity_ckb'])} / {fmt_ckb(sb['capacity_ckb'])} CKB ({fmt_pct(sb['exposed_share'])}); {fmt_int(sb['exposed_locks'])}/{fmt_int(sb['locks'])} locks | {BT}data/level1.json{BT} |\n"
        f"| Nervos DAO total CKB (all locks) | {fmt_ckb(census['dao_total_ckb'])} CKB ({fmt_int(census['dao_cells'])} cells) | {BT}data/census.json{BT} |\n"
        f"| Nervos DAO deposit cross-check | {dao_xcheck_md} | {BT}data/census.json{BT} |\n"
        f"| Default-lock Nervos DAO exposed (full count) | {fmt_ckb(dao['exposed_capacity_ckb'])} / {fmt_ckb(dao['capacity_ckb'])} CKB ({fmt_pct(dao['exposed_share'])}); {fmt_int(dao['exposed_locks'])}/{fmt_int(dao['locks'])} locks | {BT}data/level1.json{BT} |\n"
        f"| SPHINCS+ lock adoption | {fmt_ckb(census['sphincs_plus_total_ckb'])} CKB ({fmt_pct(census.get('sphincs_plus_share_of_circulating'))} of supply), {fmt_int(census.get('sphincs_plus_cells'))} cells, {fmt_int(census.get('sphincs_plus_distinct_locks'))} distinct locks; {fmt_pct(census.get('sphincs_plus_share_in_dao'))} in Nervos DAO | {BT}data/census.json{BT} |\n\n"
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
        f"Independent checks against raw transactions (sighash-all secp256k1 public-key recovery for *exposed*) and the CKB Explorer API (separate database for *not exposed*), seeded with {BT}seed={validation['seed']}{BT} ({BT}data/validation.json{BT}, blocks {validation['tip_at_start']['number']:,}–{validation['tip_at_end']['number']:,}):\n\n"
        "| Class | Label & Check | Passed / Conclusive | Failed | Inconclusive / Skipped | 95% Misclassification Interval |\n|---|---|---:|---:|---:|---|\n"
        + nl.join(val_rows_md) + "\n\n"
        f"- **Explorer vs RPC transaction-count comparison:** {tx_cmp_str}.\n"
        f"- **Cross-run monotonicity:** {cross_run_md}\n"
        f"- **Undetermined locks (reported separately, never folded in):** large cells = {fmt_int(validation.get('undetermined_locks_by_class', {}).get('large_cells'))}, small cells = {fmt_int(validation.get('undetermined_locks_by_class', {}).get('small_cells'))}, DAO = {fmt_int(validation.get('undetermined_locks_by_class', {}).get('dao'))}.\n\n---\n\n"
        "## 3. Conditional Quantum Interpretation\n\n"
        "Everything above is a factual measurement of which default locks have already published a recoverable secp256k1 public key on-chain.\n\n"
        "**If** a cryptographically relevant quantum computer capable of running Shor's algorithm against secp256k1 existed, the public keys already published on-chain would be the ones it could target offline without waiting for a spend to appear in the mempool. This report makes **no claim** about whether or when such a computer will exist.\n\n"
        "Level-1 is strictly a **lower bound** on CKB behind revealed keys:\n"
        "- A key revealed on CKB through a different lock script (e.g. multisig, Omnilock, ACP) is not caught by an exact default-lock scan.\n"
        "- A key shared off-chain (xpub, co-signer, payment channel open, or another chain) is invisible on-chain.\n"
        "- An unspent default lock is still protected only by secp256k1 at the moment it spends unless it migrates to a post-quantum lock.\n\n---\n\n"
        "## 4. Scope, Privacy, and Reproduction\n\n"
        f"- **In scope (Phase 1):** {BT}secp256k1_blake160{BT} default lock ({BT}hash_type = type{BT}), Nervos DAO cells by lock and phase, and SPHINCS+ adoption metrics.\n"
        "- **Out of scope (deferred):** other lock classes, key-level (Level-2) witness scans, issuer/upgrade authorities, RGB++, live dashboards, Rust CLI, and wallet/migration tools.\n"
        f"- **Privacy:** only aggregates are published. Per-lock working files stay in local gitignored {BT}cache/{BT}.\n"
        f"- **Reproduction:** see {BT}REPRODUCTION.md{BT} and {BT}METHODOLOGY.md{BT}. Every figure above links directly to the JSON/CSV snapshot files in {BT}data/{BT}.\n"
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

    tier_svg = svg_horizontal_bars(
        [
            {
                "label": r["lock_balance_tier_ckb"] + " CKB",
                "share": float(r["exposed_share"]),
                "detail": f"{fmt_pct(float(r['exposed_share']), 1)} ({fmt_int(r['locks'])} locks)",
                "color": "#0f766e",
            }
            for r in tier_rows
        ],
        "Default-Lock Exposure Share by Lock Balance Tier (Full Count)",
    )
    dao_total_val = sum(float(r["capacity_ckb"]) for r in dao_rows) or 1.0
    dao_svg = svg_horizontal_bars(
        [
            {
                "label": r["lock"],
                "share": float(r["capacity_ckb"]) / dao_total_val,
                "detail": f"{fmt_ckb(float(r['capacity_ckb']))} CKB ({fmt_pct(float(r['capacity_ckb']) / dao_total_val, 1)})",
                "color": "#0369a1" if r["lock"] != "sphincs_plus" else "#16a34a",
            }
            for r in dao_rows[:8]
        ],
        "Nervos DAO Capacity by Lock Family",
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

    index_html = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>CKB Quantum Exposure Index — Phase 1 Snapshot</title>
  <style>
    :root {{ color-scheme: light; --bg: #f8fafc; --card: #ffffff; --ink: #0f172a; --muted: #475569; --line: #e2e8f0; --accent: #0f766e; }}
    * {{ box-sizing: border-box; }}
    body {{ margin: 0; background: var(--bg); color: var(--ink); font: 15px/1.6 system-ui, -apple-system, Segoe UI, Roboto, sans-serif; }}
    main {{ max-width: 960px; margin: 0 auto; padding: 32px 20px 64px; }}
    h1 {{ font-size: 1.9rem; margin: 0 0 8px; letter-spacing: -0.02em; }}
    h2 {{ font-size: 1.25rem; margin: 36px 0 12px; border-bottom: 1px solid var(--line); padding-bottom: 6px; }}
    h3 {{ font-size: 1.02rem; margin: 22px 0 8px; }}
    p.lead {{ color: var(--muted); margin: 0 0 18px; }}
    .banner {{ padding: 12px 16px; border-radius: 8px; margin: 16px 0; border: 1px solid var(--line); background: #f1f5f9; }}
    .banner.warn {{ background: #fef3c7; border-color: #f59e0b; color: #78350f; }}
    .grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(210px, 1fr)); gap: 14px; margin: 20px 0; }}
    .card {{ background: var(--card); border: 1px solid var(--line); border-radius: 10px; padding: 16px; }}
    .card .k {{ font-size: 0.8rem; text-transform: uppercase; letter-spacing: 0.04em; color: var(--muted); }}
    .card .v {{ font-size: 1.55rem; font-weight: 700; margin: 4px 0; color: var(--ink); }}
    .card .s {{ font-size: 0.85rem; color: var(--muted); }}
    .panel {{ background: var(--card); border: 1px solid var(--line); border-radius: 10px; padding: 18px; margin: 16px 0; overflow-x: auto; }}
    table {{ width: 100%; border-collapse: collapse; font-size: 0.9rem; }}
    th, td {{ padding: 8px 10px; border-bottom: 1px solid var(--line); text-align: left; }}
    th {{ font-weight: 600; color: var(--muted); background: #f8fafc; }}
    td.num, th.num {{ text-align: right; font-variant-numeric: tabular-nums; }}
    code {{ background: #f1f5f9; padding: 1px 5px; border-radius: 4px; font-size: 0.88em; }}
    a {{ color: var(--accent); }}
    footer {{ margin-top: 48px; padding-top: 16px; border-top: 1px solid var(--line); font-size: 0.85rem; color: var(--muted); }}
  </style>
</head>
<body>
<main>
  <h1>CKB Quantum Exposure Index — Phase 1</h1>
  <p class="lead">One-off static snapshot of CKB mainnet blocks <strong>{h_start:,}–{h_end:,}</strong> (generated <code>{html.escape(generated_utc)}</code>, public RPC <code>{html.escape(census["rpc"])}</code>). Aggregates only; no address lists.</p>
  {banner_html}
  <div class="banner"><strong>Definition of "exposed":</strong> the lock's secp256k1 public key has been published on-chain because at least one committed transaction consumed a cell under that exact lock. It does <strong>not</strong> mean stolen, at risk today, or breakable with any computer that exists now. Level-1 is a lower bound.</div>
  <div class="grid">
    <div class="card"><div class="k">Default-Lock Exposed (Full Count)</div><div class="v">{fmt_pct(tot["exposed_share"])}</div><div class="s">{fmt_b(tot["exposed_capacity_ckb"])} of {fmt_b(tot["capacity_ckb"])} CKB<br/>{fmt_int(tot["exposed_locks"])} of {fmt_int(tot["locks"])} locks</div></div>
    <div class="card"><div class="k">Nervos DAO (Default Lock)</div><div class="v">{fmt_pct(dao["exposed_share"])}</div><div class="s">{fmt_b(dao["exposed_capacity_ckb"])} of {fmt_b(dao["capacity_ckb"])} CKB<br/>{fmt_int(dao["exposed_locks"])} of {fmt_int(dao["locks"])} locks</div></div>
    <div class="card"><div class="k">SPHINCS+ Adoption</div><div class="v">{fmt_ckb(census["sphincs_plus_total_ckb"])} CKB</div><div class="s">{fmt_pct(census.get("sphincs_plus_share_of_circulating"))} of supply &middot; {fmt_int(census.get("sphincs_plus_cells"))} cells &middot; {fmt_int(census.get("sphincs_plus_distinct_locks"))} locks<br/>{fmt_pct(census.get("sphincs_plus_share_in_dao"))} in Nervos DAO</div></div>
    <div class="card"><div class="k">Validation Checks</div><div class="v">{fmt_int(validation.get("total_checks_planned"))} checks</div><div class="s">3 classes &times; 2 labels (seed {validation["seed"]})<br/>Undetermined locks: {fmt_int(tot["undetermined_locks"])}</div></div>
  </div>
  <h2>1. Observed On-Chain Measurements</h2>
  <div class="panel">{tier_svg}</div>
  <div class="panel">
    <h3>Default-Lock Exposure by Balance Tier (Full Count, No Sampling)</h3>
    <table><thead><tr><th>Lock Balance Tier (CKB)</th><th class="num">Locks</th><th class="num">Exposed Locks</th><th class="num">Undetermined</th><th class="num">Total CKB</th><th class="num">Exposed CKB</th><th class="num">Exposed Share</th></tr></thead><tbody>{tier_html_rows}</tbody></table>
    <p style="font-size:0.86rem;color:#475569;margin-top:10px;">Large cells (&ge; 1M CKB): {fmt_pct(sa["exposed_share"])} exposed ({fmt_ckb(sa["exposed_capacity_ckb"])} / {fmt_ckb(sa["capacity_ckb"])} CKB; {fmt_int(sa["exposed_locks"])}/{fmt_int(sa["locks"])} locks). Small cells (&lt; 1M CKB): {fmt_pct(sb["exposed_share"])} exposed ({fmt_ckb(sb["exposed_capacity_ckb"])} / {fmt_ckb(sb["capacity_ckb"])} CKB; {fmt_int(sb["exposed_locks"])}/{fmt_int(sb["locks"])} locks).</p>
  </div>
  <div class="panel"><h3>Comparison with 17 Dec 2026 Preview &amp; Census Reconciliation</h3><p>{html.escape(prev_md)}</p><p>{html.escape(recon_md)}</p><p><strong>DAO deposit cross-check:</strong> {html.escape(dao_xcheck_md)}</p></div>
  <h2>2. Nervos DAO by Lock Family and Phase</h2>
  <div class="panel">{dao_svg}</div>
  <div class="panel"><table><thead><tr><th>Lock Family</th><th class="num">Cells</th><th class="num">Distinct Locks</th><th class="num">Total CKB</th><th class="num">Deposited CKB</th><th class="num">Withdrawing CKB</th></tr></thead><tbody>{dao_html_rows}</tbody></table></div>
  <h2>3. Classification Validation</h2>
  <div class="panel"><table><thead><tr><th>Class</th><th>Label &amp; Check</th><th class="num">Passed / Conclusive</th><th class="num">Failed</th><th class="num">Inconclusive</th><th>95% Error Interval</th></tr></thead><tbody>{"".join(val_rows_html)}</tbody></table><p style="font-size:0.88rem;color:#475569;margin-top:10px;"><strong>Explorer vs RPC tx counts:</strong> {html.escape(tx_cmp_str)}<br/><strong>Cross-run consistency:</strong> {html.escape(cross_run_md)}</p></div>
  <h2>4. Conditional Quantum Interpretation</h2>
  <div class="panel"><p>The figures above are observed facts about on-chain spend history and recoverable secp256k1 signatures. <strong>If</strong> a cryptographically relevant quantum computer capable of running Shor's algorithm against secp256k1 ever existed, public keys already published on-chain would be the ones it could target offline. This snapshot makes no timeline claim and does not mean any funds are at risk today.</p><p>Level-1 is strictly a lower bound: keys revealed through other locks on CKB, on other chains, or off-chain (such as xpubs, co-signers, or channel opens) are not counted here.</p></div>
  <h2>5. Snapshot Files</h2>
  <div class="panel"><ul><li><a href="./data/report.json">data/report.json</a> &mdash; combined aggregate report JSON</li><li><a href="./data/census.json">data/census.json</a> &mdash; capacity census, SPHINCS+ metrics, and Explorer DAO cross-check</li><li><a href="./data/level1.json">data/level1.json</a> &mdash; full Level-1 exposure counts and preview comparison</li><li><a href="./data/validation.json">data/validation.json</a> &mdash; per-class validation counts and 95% error intervals</li><li><a href="./data/balance_tiers.csv">data/balance_tiers.csv</a> &mdash; exposure by lock balance tier</li><li><a href="./data/dao_by_lock.csv">data/dao_by_lock.csv</a> &mdash; Nervos DAO breakdown by lock family and phase</li></ul></div>
  <footer>CKB Quantum Exposure Index (Phase 1) &middot; Static one-off snapshot built directly from repository JSON/CSV files. No server, no tracking, no address lists.</footer>
</main>
</body>
</html>"""
    with open(os.path.join(docs_dir, "index.html"), "w", encoding="utf-8") as f:
        f.write(index_html)

    talk_draft = (
        f"{banner_md}Phase 1 of the CKB Quantum Exposure Index is done. Here are the full-count results and validation summary from CKB mainnet blocks {h_start:,} to {h_end:,}.\n\n"
        "Just to be clear on terminology up front: \"exposed\" here only means the lock has spent at least once on-chain, so its compressed secp256k1 public key is recoverable from a witness. It does not mean funds are stolen or breakable today.\n\n"
        "**Headline numbers (full count, no sampling)**\n\n"
        f"- Default lock ({BT}secp256k1_blake160{BT}): {fmt_ckb(tot['capacity_ckb'])} CKB across {fmt_int(tot['locks'])} locks ({fmt_int(tot['cells'])} cells). Of that, **{fmt_ckb(tot['exposed_capacity_ckb'])} CKB ({fmt_pct(tot['exposed_share'])})** across {fmt_int(tot['exposed_locks'])} locks ({fmt_pct(tot['exposed_lock_share'])} of locks) sits under locks that have spent before. Undetermined locks: {fmt_int(tot['undetermined_locks'])}.\n"
        f"- Large cells (>= 1M CKB): {fmt_pct(sa['exposed_share'])} exposed ({fmt_ckb(sa['exposed_capacity_ckb'])} / {fmt_ckb(sa['capacity_ckb'])} CKB; {fmt_int(sa['exposed_locks'])}/{fmt_int(sa['locks'])} locks).\n"
        f"- Small cells (< 1M CKB): {fmt_pct(sb['exposed_share'])} exposed ({fmt_ckb(sb['exposed_capacity_ckb'])} / {fmt_ckb(sb['capacity_ckb'])} CKB; {fmt_int(sb['exposed_locks'])}/{fmt_int(sb['locks'])} locks).\n"
        f"- Nervos DAO: {fmt_ckb(census['dao_total_ckb'])} CKB total ({fmt_int(census['dao_cells'])} cells). Deposit total cross-check against CKB Explorer: {dao_xcheck_md}. Under the default lock specifically, {fmt_pct(dao['exposed_share'])} of DAO CKB ({fmt_ckb(dao['exposed_capacity_ckb'])} / {fmt_ckb(dao['capacity_ckb'])} CKB; {fmt_int(dao['exposed_locks'])}/{fmt_int(dao['locks'])} locks) is under locks that have spent before.\n"
        f"- SPHINCS+: {fmt_ckb(census['sphincs_plus_total_ckb'])} CKB ({fmt_pct(census.get('sphincs_plus_share_of_circulating'))} of circulating supply) across {fmt_int(census.get('sphincs_plus_cells'))} cells and {fmt_int(census.get('sphincs_plus_distinct_locks'))} distinct locks, with {fmt_pct(census.get('sphincs_plus_share_in_dao'))} of it in Nervos DAO.\n\n"
        f"**Comparison with the 17 Dec preview**\n\n{prev_md}\n\n"
        "**Validation**\n\n"
        f"We checked {fmt_int(validation.get('total_checks_planned'))} sampled locks across all three classes (large cells, small cells, and default-lock DAO) and both labels (seed {BT}{validation['seed']}{BT}): raw-transaction signature recovery for exposed locks, CKB Explorer history for not-exposed locks, and Explorer vs RPC transaction-count comparisons. Full counts and 95% error intervals are in {BT}data/validation.json{BT} and {BT}REPORT.md{BT}.\n\n"
        "**Conditional quantum note**\n\n"
        "If a cryptographically relevant quantum computer running Shor's algorithm ever existed, public keys already published on-chain would be the ones it could target offline. This report makes no timeline claim, and Level-1 is strictly a lower bound since keys shared through other locks or off-chain are not visible in a default-lock spend scan.\n\n"
        "**Repo, static report page, and reproduction**\n\n"
        "- Full report, methodology v1, scripts, and aggregate JSON/CSV files: <repo-link>\n"
        "- Static report page (GitHub Pages): <pages-link>\n"
        f"- Anyone with Python 3.10+ can reproduce every figure against the public RPC with {BT}./reproduce.sh{BT} (see {BT}REPRODUCTION.md{BT}), or check a single lock locally with {BT}lock_has_spent{BT} in {BT}qei/common.py{BT}. Only aggregates are published; per-lock working files stay local in {BT}cache/{BT}.\n"
    )
    with open(os.path.join(out_root, "TALK_POST_DRAFT.md"), "w", encoding="utf-8") as f:
        f.write(talk_draft)

    print(f"Built report.json, REPORT.md, docs/index.html, and TALK_POST_DRAFT.md (status={report_json['status']})")


def main():
    ap = argparse.ArgumentParser(description="Build public aggregate report, static HTML page, and Talk post draft")
    ap.add_argument("--data-dir", default="data", help="Directory containing census.json, level1.json, validation.json")
    ap.add_argument("--out-root", default=".", help="Repo root for REPORT.md, docs/index.html, TALK_POST_DRAFT.md")
    ap.add_argument("--allow-non-final", action="store_true", help="Allow building watermarked outputs from non-final snapshots")
    args = ap.parse_args()
    build_all(args.data_dir, args.out_root, allow_non_final=args.allow_non_final)


if __name__ == "__main__":
    main()
