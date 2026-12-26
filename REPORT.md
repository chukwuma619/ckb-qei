# CKB Quantum Exposure Index — Phase 1 Report

Snapshot window: CKB mainnet blocks **21,360,480** to **21,361,864** (generated `2026-12-26T17:15:03+00:00`, public RPC `https://mainnet.ckb.dev/`).

**What "exposed" means in this report:** a lock is labelled *exposed* if at least one committed transaction on CKB mainnet has consumed a cell under that exact lock, which publishes its compressed secp256k1 public key recoverably in the witness. **Exposed means public key published on-chain. It does not mean stolen, at risk today, or breakable with any computer that exists now.** All observations come first; the conditional quantum interpretation is kept in a separate section below.

---

## 1. Observed On-Chain Figures

### Headline Summary

| Metric | Value | Source File |
|---|---:|---|
| Default lock (`secp256k1_blake160`) total CKB (census) | 47,041,050,486 CKB (93.79% of Explorer circulating supply) | `data/census.json` |
| Default lock total enumerated (full count, no sampling) | 47,041,062,757 CKB across 850,422 cells and 111,310 locks | `data/level1.json` |
| **Default lock CKB under locks that have spent (Level-1)** | **32,896,379,046 CKB (69.93%)** across 61,648 locks (55.38% of locks) | `data/level1.json` |
| Default lock undetermined locks | 1 lock (1,250 CKB) | `data/level1.json` |
| Large cells (>= 1M CKB) exposed | 30,603,232,731 / 42,827,415,597 CKB (71.46%); 344/1,291 locks | `data/level1.json` |
| Small cells (< 1M CKB) exposed (full count) | 2,293,146,315 / 4,213,647,160 CKB (54.42%); 61,538/110,382 locks | `data/level1.json` |
| Nervos DAO total CKB (all locks) | 9,397,617,071 CKB (22,326 cells) | `data/census.json` |
| Nervos DAO deposit cross-check | 8,523,735,492.43 CKB (RPC) vs 8,523,735,492.43 CKB (CKB Explorer `total_deposit`, diff +0.00 CKB) | `data/census.json` |
| Default-lock Nervos DAO exposed (full count) | 2,219,049,236 / 8,753,182,700 CKB (25.35%); 2,168/16,697 locks | `data/level1.json` |
| SPHINCS+ lock adoption | 273,479,826 CKB (0.55% of supply), 146 cells, 51 distinct locks; 92.80% in Nervos DAO | `data/census.json` |

### Census Reconciliation

Census capacity total (blocks 21,360,480–21,360,482): **47,041,050,485.80 CKB**. Full enumeration total (blocks 21,360,485–21,360,505): **47,041,062,756.63 CKB** (difference: +12,270.83 CKB, +0.0000%, attributable to live UTXO changes between block heights).

### Comparison with the 17 Dec 2026 Sample-Based Preview

The 17 Dec 2026 preview (blocks 21,281,331–21,281,423) estimated **72.69%** (34.16B CKB) with a 95% bootstrap interval of **70.44%–74.35%** (assumption-free bounds 67.86%–76.73%). This full count measures **69.93%** (32.90B CKB), which falls **outside** the preview bootstrap interval (delta: -2.75 percentage points). For small cells (< 1M CKB), the preview sample share was 54.41% versus 54.42% in the full count.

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

Independent checks against raw transactions (sighash-all secp256k1 public-key recovery for *exposed*) and the CKB Explorer API (separate database for *not exposed*), seeded with `seed=20261217` (`data/validation.json`, blocks 21,361,810–21,361,864):

| Class | Label & Check | Passed / Conclusive | Failed | Original inconclusive / skipped | Resolved with another transaction | Supplemental checks | Final inconclusive / skipped | 95% Misclassification Interval |
|---|---|---:|---:|---:|---:|---:|---:|---|
| Large cells (>= 1M CKB) | Exposed (sig recovery) | 100/100 | 0 | 1 | 1 | 0 | 0 | [0.00%, 3.62%] (rule of three <= 3.00%) |
| Large cells (>= 1M CKB) | Not exposed (Explorer) | 100/100 | 0 | 2 | 0 | 2 | 2 | [0.00%, 3.62%] (rule of three <= 3.00%) |
| Small cells (< 1M CKB) | Exposed (sig recovery) | 100/100 | 0 | 0 | 0 | 0 | 0 | [0.00%, 3.62%] (rule of three <= 3.00%) |
| Small cells (< 1M CKB) | Not exposed (Explorer) | 100/100 | 0 | 1 | 0 | 1 | 1 | [0.00%, 3.62%] (rule of three <= 3.00%) |
| Nervos DAO (default lock) | Exposed (sig recovery) | 100/100 | 0 | 1 | 1 | 0 | 0 | [0.00%, 3.62%] (rule of three <= 3.00%) |
| Nervos DAO (default lock) | Not exposed (Explorer) | 100/100 | 0 | 0 | 0 | 0 | 0 | [0.00%, 3.62%] (rule of three <= 3.00%) |

- **Explorer vs RPC transaction-count comparison:** 600 checks: Explorer and RPC transaction counts matched; 1 check: counts differed and the difference could not be fully resolved from raw transactions; 2 checks: not compared because the RPC indexer listing hit its page cap for a high-activity address.
- **Cross-run monotonicity:** Not run: no earlier full-count exposure cache was available to compare against. The check runs automatically when an earlier full run exists.
- The original seeded sample had 100 locks in each of the six groups. 5 of those checks did not reach a result: 2 exposed locks were skipped because the first spending transaction found had more than 300 inputs, and 3 not-exposed locks were inconclusive because the Explorer showed only part of the input list of some of their transactions and the raw-transaction lookup gave up on transactions with more than 1,000 inputs. That left 4 groups short of 100 conclusive checks (large cells, exposed: 99; large cells, not exposed: 98; small cells, not exposed: 99; Nervos DAO, exposed: 99).
- The 2 skipped exposed checks (Nervos DAO exposed, large cells exposed) were then resolved with another spending transaction of the same lock that had fewer inputs. Signature recovery on those transactions passed for 2 of 2.
- The 3 not-exposed checks that were inconclusive were left as inconclusive; they were not retried. To bring every group to at least 100 conclusive checks, supplemental locks were drawn: 2 for large cells not exposed (2 pass); 1 for small cells not exposed (1 pass). Supplemental locks were drawn from the same class/label population, excluding that group's original sample, using the same seeded RNG (seed 20261217) continued after the six original draws, groups in the order large cells, small cells, Nervos DAO, and within each class exposed then not exposed. Each draw was checked with the same functions as the original checks, and drawing continued until the group reached 100 conclusive checks.
- Sampling note: supplements were only added to groups that fell short, and only because some original checks were inconclusive. So those groups ended up with slightly more than 100 checks, and the choice to add supplements depended on the original outcomes. The supplemental locks themselves were picked at random from the rest of the same group, not by hand. Inconclusive checks have no pass or fail result, so the error intervals only count conclusive checks. The original inconclusive results are kept in the table and in data/validation.json under original_sample.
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

- **In scope (Phase 1):** `secp256k1_blake160` default lock (`hash_type = type`), Nervos DAO cells by lock and phase, and SPHINCS+ adoption metrics.
- **Out of scope (deferred):** other lock classes, key-level (Level-2) witness scans, issuer/upgrade authorities, RGB++, live dashboards, Rust CLI, and wallet/migration tools.
- **Privacy:** only aggregates are published. Per-lock working files stay in local gitignored `cache/`.
- **Reproduction:** see `REPRODUCTION.md` and `METHODOLOGY.md`. Every figure above links directly to the JSON/CSV snapshot files in `data/`.
