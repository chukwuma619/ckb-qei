# CKB Quantum Exposure Index: Methodology (v1.0)

Scope of this document: the CKB default lock (`secp256k1_blake160_sighash_all`, `hash_type = type`),
Nervos DAO cells (by lock family and phase), and the SPHINCS+ lock. Other locks (multisig, Omnilock,
JoyID, PW-lock, ACP, RGB++), issuer and upgrade-authority analysis, key-level (Level-2) witness scans,
live dashboards, and wallet or migration tools are out of scope here.

## 1. What "exposed" means here

**"Exposed" means only that the public key has been published on-chain.** It does not mean the funds are
stolen, at risk today, or breakable with any computer that exists now. Every report separates observed
on-chain facts from conditional quantum interpretation ("if a cryptographically relevant quantum computer
running Shor's algorithm ever existed, public keys already published on-chain would be the ones it could
target offline"). This methodology makes no timeline claim.

Separately, **"not exposed"** means "no committed spend of this exact lock is visible on CKB". It does not
prove the key is secret: the same public key may have been revealed through another lock script, on another
chain, or off-chain (see Section 6).

## 2. The default lock and how its args map to a public key

Default lock: `code_hash 0x9bd7e06f3ecf4be0f2fcd2188b23f1b9fcc88e5d4b65a8637b17723bbda3cce8`, `hash_type type`
(system script: `secp256k1_blake160_sighash_all.c`).

- `args` = `blake160(pubkey)` = first 20 bytes of blake2b-256 (personalization `ckb-default-hash`) of the
  33-byte compressed secp256k1 public key. A hash alone does not reveal the public key.
- To spend a cell under this lock, the first witness of the input group carries a `WitnessArgs` whose `lock`
  field is a 65-byte recoverable ECDSA signature `(r, s, recid)` over the sighash-all message. The script
  recovers the compressed public key from that signature and verifies `blake160(recovered) == args`.
- Therefore every committed spend of a default-lock cell publishes, recoverably, the public key hashing to
  its `args`. `scripts/validate.py` verifies this directly on raw transactions (Section 5).

## 3. Level-1 exposure rule

A lock (exact script: `code_hash`, `hash_type`, `args`) is **Level-1 exposed** if at least one committed
transaction on CKB mainnet has consumed a cell under that exact lock.

Implementation (`qei/common.py: lock_has_spent`):
- Query the RPC indexer's `get_transactions` with `script_search_mode = "exact"` for that lock.
- Page alternately from the newest (`desc`) and oldest (`asc`) ends, up to 40 pages of 1,000 entries each way,
  stopping early if both ends meet or cross without encountering an input.
- If any entry has `io_type == "input"`, return `True` (exposed).
- If history is exhausted (or both ends meet) with no input entry, return `False` (not exposed).
- If neither end exhausts history nor finds an input within the page/time cap (or transient errors persist),
  return `None` (**undetermined**). Undetermined locks are always reported separately and never folded into
  exposed or not exposed.

Both lock-level counts and capacity-level (CKB) totals are reported. Level-1 is strictly a lower bound
on CKB behind revealed keys (Section 6).

## 4. Full Count (replacing the preview sample)

### 4.1 Capacity Census (`scripts/census.py`)
- **Default lock total:** `get_cells_capacity` summed over exact `args = "0x"` (so 0-byte args cells are
  not skipped) plus all 256 1-byte prefixes (`"0x00"`..`"0xff"`), recursively splitting byte-aligned on
  indexer timeout while checking exact parent prefixes. Records min and max indexer block heights.
- **SPHINCS+ adoption:** enumerates all live cells under `SPHINCS_PLUS` (`0x302d3598...`, `hash_type = type`)
  to measure exact total capacity, cell count, distinct locks, and Nervos DAO share, with block heights.
- **Nervos DAO:** enumerates all live cells with the Nervos DAO type script (`0x82d76d1b...`, `hash_type = type`),
  grouped by lock family and phase (`output_data == 0x0000000000000000` = deposited; otherwise withdrawing).
  Cross-checks the deposit total against CKB Explorer's `contracts/nervos_dao` `total_deposit`.

### 4.2 Full Level-1 Enumeration and Classification (`scripts/level1.py`)
- **No sampling:** enumerates exact `args = "0x"` plus all 256 1-byte prefixes (`"0x00"`..`"0xff"`) of
  `secp256k1_blake160` (`hash_type = type`). Every byte-aligned args length (0 bytes, 1 byte, 20 bytes, >20 bytes)
  is covered disjointly with no short-args omissions.
- **Single-pass grouping:** cells are aggregated per unique lock into total capacity, large cells (>= 1M CKB),
  small cells (< 1M CKB), and Nervos DAO cells (deposited vs withdrawing). Each unique lock is checked once
  with `lock_has_spent` and the result is reused across all views.
- **Fresh-per-run cache & resumability:** each full scan writes checkpoints into `cache/runs/<run_id>/`.
  An interrupted run can be resumed without losing progress, while a new run starts with a fresh exposure
  cache so stale `False` (not exposed) results from earlier dates are never carried forward.
- **Reconciliation & preview comparison:** the enumerated total CKB is reconciled against the census total
  (recording start/end block heights to account for live UTXO drift), and the full-count exposure share is
  compared against the preserved 17 Dec 2026 sample-based preview (72.69%, 95% bootstrap interval 70.44%–74.35%).
- **Balance-tier breakdown:** all default locks are aggregated into balance tiers (`<1,000`, `1,000–10,000`,
  `10,000–100,000`, `100,000–1,000,000`, `1,000,000–10,000,000`, `10,000,000–100,000,000`, `>=100,000,000` CKB),
  with every published tier covering many locks.

## 5. Validation (classifications, transaction counts, cross-run monotonicity, and intervals)

Capacity totals can match the Explorer while individual classifications are wrong. `scripts/validate.py`
tests classifications independently of the indexer's `io_type` flag across all three lock classes:
- **Large cells** (locks holding at least one live cell >= 1,000,000 CKB)
- **Small cells** (locks holding at least one live cell < 1,000,000 CKB)
- **Nervos DAO** (default locks holding at least one live Nervos DAO cell)

For each class and each label (`exposed`, `not_exposed`), a seeded random sample of at least `N = 100`
locks is drawn (`6 x 100 = 600` checks in total, default seed `20261217`):

1. **Raw-transaction check of "exposed":** page `get_transactions` from both `desc` and `asc` (1,000 entries/page)
   to locate a spending transaction (skipping up to 10 transactions with > 300 inputs if a smaller spend exists),
   fetch the previous outputs of its inputs to identify the lock's input group, rebuild the sighash-all message
   from raw transaction bytes (tx hash, first group witness with `WitnessArgs.lock` zeroed, remaining group
   witnesses, trailing witnesses), recover the compressed secp256k1 public key from the 65-byte signature, and
   confirm `blake160(pubkey) == args`.
2. **Independent check of "not exposed":** list the address's transactions through the CKB Explorer API
   (a separate database from the RPC indexer), paginating both `time.desc` and `time.asc` for 501–1,000-tx
   addresses (with overlap check) to work around Explorer's 500-row per-direction cap, and filtering spend checks
   against `level1.py`'s `tip_at_end` block height. Confirm the address never appears in inputs; truncated
   `display_inputs` lists are resolved via Explorer's `/api/v1/transactions/{hash}` endpoint with raw RPC fallback.
3. **Explorer vs RPC transaction-count comparison:** for every sampled address, compare the Explorer's total
   transaction count (`meta.total`) against the RPC indexer's unique transaction count using
   `group_by_transaction = true` (up to 200 pages × 1,000 = 200,000 unique transactions). When counts differ,
   both sides are compared by tx hash (distinguishing `exact_tx_set_explorer_meta_diff` when the sets match
   despite Explorer's pagination counter), and any differing transactions are checked via Explorer's full-tx
   endpoint with raw RPC fallback.
4. **Cross-run monotonicity:** exposure is monotonic over time (`not_exposed -> exposed` is valid; `exposed -> not_exposed`
   is a bug by definition). When a prior completed run's exposure cache is available, all overlapping locks are
   checked and any regression is resolved from raw transactions.
5. **Error intervals:** for each `(class, label)` stratum and overall (deduplicated by unique lock per label
   across overlapping classes), exact two-sided Clopper-Pearson 95% confidence intervals are computed for the
   misclassification rate; when 0 failures occur in `n` conclusive checks, the rule-of-three 95% upper bound
   (`3 / n`) is also reported. Undetermined locks are reported separately per class.

## 6. Blind spots and limits

1. **Keys revealed through other locks:** the same secp256k1 public key can sign for ACP, Omnilock, or multisig.
   Its default lock looks "not exposed" under Level-1. Key-level (Level-2) analysis is deferred to future work.
2. **Keys revealed off CKB:** keys used on other chains or signed off-chain (xpubs, co-signers, channel opens,
   message signing) are invisible to an on-chain spend scan.
3. **Never-spent locks:** an unspent default lock is correctly classified as "not exposed" today, but its
   public key becomes exposed as soon as it spends unless it migrates to a post-quantum lock.
4. **Point in time & chain drift:** live UTXOs change continuously during a multi-hour scan. Every output
   records start and end block heights so drift is transparent.
5. **Non-standard args:** locks whose `args` are not 20 bytes cannot be spent by the default lock script;
   they are counted and reported separately (`non_20_byte_args_locks`).
6. **Heavy tails:** a small number of locks hold a large fraction of default-lock CKB (`top20_locks_share`).
7. **Only `hash_type = type`:** cells referencing the default lock code by data hash are not included.

## 7. Privacy: why only aggregates are published

Publishing per-lock results would produce a ranked target list of the largest exposed addresses. It adds
nothing needed to verify totals or methodology. Therefore `data/` and `docs/` contain aggregates only.
Per-lock working files and seeded validation sample lists are written only to `cache/` (gitignored).
Anyone can verify a lock they control locally with `lock_has_spent` in `qei/common.py`, or reproduce the
entire dataset from scratch with `./reproduce.sh`.
