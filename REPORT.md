# CKB Quantum Exposure Index — Report

Snapshot window: CKB mainnet blocks **21,360,480** to **21,362,259** (generated `2026-12-26T18:36:57+00:00`, public RPC `https://mainnet.ckb.dev/`).

**What "exposed" means in this report:** a lock is labelled *exposed* if at least one committed transaction on CKB mainnet has consumed a cell under that exact lock, which publishes its compressed secp256k1 public key recoverably in the witness. **Exposed means public key published on-chain. It does not mean stolen, at risk today, or breakable with any computer that exists now.** All observations come first; the conditional quantum interpretation is kept in a separate section below.

---

## 1. Observed On-Chain Figures

### Headline Summary

| Metric | Value | Source File |
|---|---:|---|
| Default lock (`secp256k1_blake160`) total CKB (census) | 47,041,050,486 CKB (93.79% of Explorer circulating supply) | [data/census.json](data/census.json) |
| Default lock total enumerated (full count, no sampling) | 47,041,062,757 CKB across 850,422 cells and 111,310 locks | [data/level1.json](data/level1.json) |
| **Default lock CKB under locks that have spent (Level-1)** | **32,896,379,046 CKB (69.93%)** across 61,648 locks (55.38% of locks) | [data/level1.json](data/level1.json) |
| Default lock undetermined locks | 1 lock (1,250 CKB) | [data/level1.json](data/level1.json) |
| Large cells (>= 1M CKB) exposed | 30,603,232,731 / 42,827,415,597 CKB (71.46%); 344/1,291 locks | [data/level1.json](data/level1.json) |
| Small cells (< 1M CKB) exposed (full count) | 2,293,146,315 / 4,213,647,160 CKB (54.42%); 61,538/110,382 locks | [data/level1.json](data/level1.json) |
| Nervos DAO total CKB (all locks) | 9,397,617,071 CKB (22,326 cells) | [data/census.json](data/census.json) |
| Nervos DAO deposit cross-check | 8,523,735,492.43 CKB (RPC) vs 8,523,735,492.43 CKB (CKB Explorer `total_deposit`, diff +0.00 CKB) | [data/census.json](data/census.json) |
| Default-lock Nervos DAO exposed (full count) | 2,219,049,236 / 8,753,182,700 CKB (25.35%); 2,168/16,697 locks | [data/level1.json](data/level1.json) |
| SPHINCS+ lock adoption | 273,479,826 CKB (0.55% of supply), 146 cells, 51 distinct locks; 92.80% in Nervos DAO | [data/census.json](data/census.json) |

### Census Reconciliation

Census capacity total (blocks 21,360,480–21,360,482): **47,041,050,485.80 CKB**. Full enumeration total (blocks 21,360,485–21,360,505): **47,041,062,756.63 CKB** (difference: +12,270.83 CKB, +0.00003%, attributable to live UTXO changes between block heights).

### Comparison with the 17 Dec 2026 Sample-Based Preview

The 17 Dec 2026 preview (blocks 21,281,331–21,281,423) estimated **72.69%** (34.16B CKB) with a 95% bootstrap interval of **70.44%–74.35%** (assumption-free bounds 67.86%–76.73%). This full count measures **69.93%** (32.90B CKB), which falls **outside** the preview bootstrap interval (delta: -2.75 percentage points).

**Why the full count is outside the 17 Dec bootstrap interval:** The 2.75 percentage-point drop from the 17 Dec preview (72.69%) to the 26 Dec full count (69.93%) is real on-chain movement between the two snapshots, not a sampling error or scanner bug. Small cells (< 1M CKB) were the only part sampled in the preview, and the sample estimate (54.41%) matched the full count (54.42%) to 0.01 percentage points. The whole gap came from large cells (>= 1M CKB), where exposed CKB fell by 1.29B CKB (from 74.46% to 71.46%). About two hours after the 17 Dec preview, a single 8-input consolidation moved 1.26B CKB (about 2.68% of default-lock supply) from a previously spent default lock to a fresh, never-spent default lock. Without that one transaction, the 26 Dec full count would be 72.61% (-0.08 pp from the preview, right inside its 70.44%–74.35% bootstrap interval). The preview bootstrap interval only measured small-cell sampling variance at the 17 Dec height while holding large cells fixed, so it couldn't account for large holders moving funds later.

### Default-Lock Exposure by Lock Balance Tier (Full Count)

| Lock Balance Tier (CKB) | Locks | Exposed Locks | Undetermined | Total CKB | Exposed CKB | Exposed Share |
|---|---:|---:|---:|---:|---:|---:|
| <1,000 | 78,460 | 54,458 | 0 | 11,555,209 | 5,879,995 | 50.89% |
| 1,000-10,000 | 12,812 | 2,836 | 1 | 48,513,567 | 10,454,266 | 21.55% |
| 10,000-100,000 | 12,179 | 2,304 | 0 | 422,145,820 | 82,377,857 | 19.51% |
| 100,000-1,000,000 | 6,243 | 1,481 | 0 | 1,741,028,392 | 463,438,108 | 26.62% |
| 1,000,000-10,000,000 | 1,295 | 451 | 0 | 3,445,219,622 | 1,138,825,271 | 33.06% |
| 10,000,000-100,000,000 | 280 | 89 | 0 | 6,953,147,187 | 2,707,426,138 | 38.94% |
| >=100,000,000 | 41 | 29 | 0 | 34,419,452,960 | 28,487,977,411 | 82.77% |

### Nervos DAO Breakdown by Lock Family and Phase

| Lock Family | Cells | Distinct Locks | Total CKB | Deposited CKB | Withdrawing CKB |
|---|---:|---:|---:|---:|---:|
| `secp256k1_blake160` | 19,039 | 16,697 | 8,753,182,700 | 7,901,169,912 | 852,012,787 |
| `sphincs_plus` | 59 | 10 | 253,789,908 | 253,751,908 | 38,000 |
| `pw_lock` | 2,595 | 1,087 | 171,630,298 | 157,360,892 | 14,269,406 |
| `joyid` | 282 | 137 | 167,566,675 | 164,833,283 | 2,733,392 |
| `omnilock` | 137 | 90 | 48,056,812 | 43,461,398 | 4,595,414 |
| `other` | 214 | 2 | 3,390,678 | 3,158,098 | 232,580 |

For default-lock Nervos DAO cells specifically: deposited phase is 17.30% exposed (1,367,036,448 / 7,901,169,912 CKB), and withdrawing phase is 100.00% exposed (852,012,787 / 852,012,787 CKB).

---

## 2. Classification Validation

Independent checks against raw transactions (sighash-all secp256k1 public-key recovery for *exposed*) and the CKB Explorer API (separate database for *not exposed*), seeded with `seed=20261217` ([data/validation.json](data/validation.json), blocks 21,362,245–21,362,259):

| Class | Label & Check | Passed / Conclusive | Failed | Inconclusive / Skipped | 95% Misclassification Interval |
|---|---|---:|---:|---:|---|
| Large cells (>= 1M CKB) | Exposed (sig recovery) | 100/100 | 0 | 0 | [0.00%, 3.62%] (rule of three <= 3.00%) |
| Large cells (>= 1M CKB) | Not exposed (Explorer) | 100/100 | 0 | 0 | [0.00%, 3.62%] (rule of three <= 3.00%) |
| Small cells (< 1M CKB) | Exposed (sig recovery) | 100/100 | 0 | 0 | [0.00%, 3.62%] (rule of three <= 3.00%) |
| Small cells (< 1M CKB) | Not exposed (Explorer) | 100/100 | 0 | 0 | [0.00%, 3.62%] (rule of three <= 3.00%) |
| Nervos DAO (default lock) | Exposed (sig recovery) | 100/100 | 0 | 0 | [0.00%, 3.62%] (rule of three <= 3.00%) |
| Nervos DAO (default lock) | Not exposed (Explorer) | 100/100 | 0 | 0 | [0.00%, 3.62%] (rule of three <= 3.00%) |

- **Explorer vs RPC transaction-count comparison:** 599 checks: Explorer and RPC transaction counts matched; 1 check: Explorer's pagination counter differed from the RPC count, but enumerating both ends confirmed the exact same transaction set.
- **Cross-run monotonicity:** Not run: no earlier full-count exposure cache was available to compare against. The check runs automatically when an earlier full run exists.
- **Undetermined locks (reported separately, never folded in):** large cells = 0, small cells = 1, DAO = 0.

---

## 3. Conditional Quantum Interpretation

Everything above is a factual measurement of which default locks have already published a recoverable secp256k1 public key on-chain.

**If** a cryptographically relevant quantum computer capable of running Shor's algorithm against secp256k1 existed, the public keys already published on-chain would be the ones it could target offline without waiting for a spend to appear in the mempool. This report makes **no claim** about whether or when such a computer will exist.

Level-1 is strictly a **lower bound** on CKB behind revealed keys:
- A key revealed on CKB through a different lock script (e.g. multisig, Omnilock, ACP) is not caught by an exact default-lock scan.
- A key shared off-chain (xpub, co-signer, payment channel open, or another chain) is invisible on-chain.
- An unspent default lock is still protected only by secp256k1 at the moment it spends unless it migrates to a post-quantum lock.

---

## 4. Scope, Privacy, and Reproduction

- **In scope:** `secp256k1_blake160` default lock (`hash_type = type`), Nervos DAO cells by lock and phase, and SPHINCS+ adoption metrics.
- **Out of scope (deferred):** other lock classes, key-level (Level-2) witness scans, issuer/upgrade authorities, RGB++, live dashboards, Rust CLI, and wallet/migration tools.
- **Privacy:** only aggregates are published. Per-lock working files stay in local gitignored `cache/`.
- **Reproduction:** see [REPRODUCTION.md](REPRODUCTION.md) and [METHODOLOGY.md](METHODOLOGY.md). Every figure above links directly to the JSON/CSV snapshot files in `data/`.
