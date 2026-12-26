"""Shared helpers: JSON-RPC with retries, Explorer client, CKB hashing, constants, exact binomial CIs.
Python 3.10+ stdlib only (coincurve is needed only by scripts/validate.py)."""
import hashlib
import http.client
import json
import math
import os
import random
import struct
import threading
import time
import urllib.error
import urllib.request

RPC_URL = os.environ.get("CKB_RPC", "https://mainnet.ckb.dev/")
EXPLORER_API = os.environ.get("CKB_EXPLORER_API", "https://mainnet-api.explorer.nervos.org").rstrip("/")
UA = {"Content-Type": "application/json", "User-Agent": "ckb-qei-repro/1.0"}
EXPLORER_HEADERS = {
    "Accept": "application/vnd.api+json",
    "Content-Type": "application/vnd.api+json",
    "User-Agent": "ckb-qei-repro/1.0",
}

# Mainnet script identifiers. Sources: CCC packages/core/src/client/clientPublicMainnet.advanced.ts;
# nervosnetwork/quantum-resistant-lock-script README (SPHINCS+).
SECP256K1_BLAKE160 = ("0x9bd7e06f3ecf4be0f2fcd2188b23f1b9fcc88e5d4b65a8637b17723bbda3cce8", "type")
NERVOS_DAO = ("0x82d76d1b75fe2fd9a27dfbaa65a039221a380d76c926f378d3f81cf3e7e13f2e", "type")
SPHINCS_PLUS = ("0x302d35982f865ebcbedb9a9360e40530ed32adb8e10b42fbbe70d8312ff7cedf", "type")
LOCK_NAMES = {
    SECP256K1_BLAKE160[0]: "secp256k1_blake160",
    SPHINCS_PLUS[0]: "sphincs_plus",
    "0x5c5069eb0857efc65e1bca0c07df34c31663b3622fd3876c876320fc9634e2a8": "secp256k1_multisig_legacy",
    "0x36c971b8d41fbd94aabca77dc75e826729ac98447b46f91e00796155dddb0d29": "secp256k1_multisig_v2",
    "0x9b819793a64463aed77c615d6cb226eea5487ccfc0783043a587254cda2b6f26": "omnilock",
    "0xd00c84f0ec8fd441c38bc3f87a371f547190f2fcff88e642bc5bf54b9e318323": "joyid",
    "0xbf43c3602455798c1a61a596e0d95278864c552fafe231c063b3fabf97a8febc": "pw_lock",
    "0xd369597ff47f29fbc0d47d2e3775370d1250b85140c670e4718af712983a2354": "anyone_can_pay",
}
LOCK_CANONICAL_HASH_TYPES = {
    "secp256k1_multisig_v2": "data1",
}
SHANNONS = 10**8


def rpc(method, params, timeout=60, tries=6):
    body = json.dumps({"id": 1, "jsonrpc": "2.0", "method": method, "params": params}).encode()
    for i in range(tries):
        try:
            req = urllib.request.Request(RPC_URL, data=body, headers=UA)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                r = json.load(resp)
            if r.get("error"):
                raise RuntimeError(r["error"])
            return r["result"]
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503, 504) and i < tries - 1:
                retry_after = e.headers.get("Retry-After") if e.headers else None
                wait = (
                    float(retry_after)
                    if (retry_after and retry_after.isdigit())
                    else min(30, 2 ** (i + 1)) + random.uniform(0, 0.5)
                )
                time.sleep(wait)
                continue
            raise
        except (TimeoutError, OSError, http.client.HTTPException, json.JSONDecodeError):
            if i == tries - 1:
                raise
            time.sleep(min(30, 2 * (i + 1)) + random.uniform(0, 0.5))


def explorer_get(path, timeout=60, tries=6, raw_text=False):
    url = EXPLORER_API + path
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers=EXPLORER_HEADERS)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = resp.read().decode("utf-8")
                return data if raw_text else json.loads(data)
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503, 504) and i < tries - 1:
                retry_after = e.headers.get("Retry-After") if e.headers else None
                wait = (
                    float(retry_after)
                    if (retry_after and retry_after.isdigit())
                    else min(30, 2 ** (i + 1)) + random.uniform(0, 0.5)
                )
                time.sleep(wait)
                continue
            raise
        except (TimeoutError, OSError, http.client.HTTPException, json.JSONDecodeError):
            if i == tries - 1:
                raise
            time.sleep(min(30, 2 * (i + 1)) + random.uniform(0, 0.5))


def tip():
    h = rpc("get_tip_header", [])
    return {"number": int(h["number"], 16), "hash": h["hash"]}


def search_key(scr, kind="lock", mode="prefix", filt=None):
    sk = {"script": scr, "script_type": kind, "script_search_mode": mode}
    if filt:
        sk["filter"] = filt
    return sk


def script(code_hash_type, args="0x"):
    return {"code_hash": code_hash_type[0], "hash_type": code_hash_type[1], "args": args}


def get_cells_all(sk, page=1000):
    cur, out = None, []
    while True:
        p = [sk, "asc", hex(page)] + ([cur] if cur else [])
        r = rpc("get_cells", p)
        objs = r["objects"]
        out.extend(objs)
        cur = r.get("last_cursor")
        if len(objs) < page or not cur or cur == "0x":
            return out


def enumerate_cells_by_prefix(code_hash_type, prefix, kind="lock", filt=None, page=1000, max_prefix_len=8):
    """Enumerate all cells matching a byte-aligned args prefix.
    If the indexer times out, falls back to exact(prefix) + 256 byte-aligned sub-prefixes
    so exact-length args are never skipped and all sub-prefixes stay valid even-length hex."""
    out = []

    def q(p):
        try:
            out.extend(get_cells_all(search_key(script(code_hash_type, p), kind, "prefix", filt), page=page))
        except RuntimeError as e:
            if "timeout" in str(e).lower() and len(p) < max_prefix_len:
                out.extend(get_cells_all(search_key(script(code_hash_type, p), kind, "exact", filt), page=page))
                for i in range(256):
                    q(p + format(i, "02x"))
            else:
                raise

    q(prefix)
    return out


def capacity(sk):
    r = rpc("get_cells_capacity", [sk])
    return int(r["capacity"], 16), int(r["block_number"], 16)


def capacity_split(code_hash_type, kind="lock"):
    """get_cells_capacity over all args, split by 1-byte args prefix (plus exact '0x' so
    0-byte args locks are not skipped). Splits byte-aligned on timeout."""
    total, heights = 0, []

    c0, h0 = capacity(search_key(script(code_hash_type, "0x"), kind, "exact"))
    total += c0
    heights.append(h0)

    def q(prefix):
        nonlocal total
        try:
            c, h = capacity(search_key(script(code_hash_type, prefix), kind, "prefix"))
            total += c
            heights.append(h)
        except RuntimeError as e:
            if "timeout" in str(e).lower() and len(prefix) < 8:
                ce, he = capacity(search_key(script(code_hash_type, prefix), kind, "exact"))
                total += ce
                heights.append(he)
                for i in range(256):
                    q(prefix + format(i, "02x"))
            else:
                raise

    for i in range(256):
        q("0x" + format(i, "02x"))
    return total, min(heights), max(heights)


def _tx_pos(obj):
    bn = obj.get("block_number")
    ti = obj.get("tx_index")
    if bn is None or ti is None:
        return None
    return (int(bn, 16), int(ti, 16))


def lock_has_spent(lock, max_pages=40, max_seconds=120.0):
    """Level-1 test: True if any transaction consumed a cell under this exact lock
    (indexer io_type == 'input'). Pages from both ends and stops early if they meet;
    None if undetermined (max_pages exhausted, indexer repeatedly times out or hits
    transient errors on this lock, or per-lock wall-clock budget exceeded)."""
    sk = search_key(lock, "lock", "exact")
    cur = {"desc": None, "asc": None}
    asc_high = None
    desc_low = None
    deadline = time.monotonic() + max_seconds
    for _ in range(max_pages):
        for order in ("desc", "asc"):
            if time.monotonic() >= deadline:
                return None
            p = [sk, order, "0x3e8"] + ([cur[order]] if cur[order] else [])
            r = None
            for attempt in range(2):
                try:
                    r = rpc("get_transactions", p, timeout=30, tries=3)
                    break
                except urllib.error.HTTPError as e:
                    if e.code in (429, 500, 502, 503, 504):
                        if attempt == 1 or time.monotonic() >= deadline:
                            return None
                        time.sleep(2 * (attempt + 1) + random.uniform(0, 0.5))
                    else:
                        raise
                except (TimeoutError, OSError, http.client.HTTPException):
                    if attempt == 1 or time.monotonic() >= deadline:
                        return None
                    time.sleep(2 * (attempt + 1) + random.uniform(0, 0.5))
                except RuntimeError as e:
                    if "timeout" in str(e).lower():
                        if attempt == 1 or time.monotonic() >= deadline:
                            return None
                        time.sleep(2 * (attempt + 1) + random.uniform(0, 0.5))
                    else:
                        raise
            objs = r["objects"]
            if any(o.get("io_type") == "input" for o in objs):
                return True
            last_cur = r.get("last_cursor")
            if len(objs) < 1000 or not last_cur or last_cur == "0x":
                return False
            pos = _tx_pos(objs[-1])
            if pos is not None:
                if order == "asc":
                    asc_high = pos
                else:
                    desc_low = pos
                if asc_high is not None and desc_low is not None and asc_high >= desc_low:
                    return False
            cur[order] = last_cur
    return None


def rpc_tx_hashes(lock, max_pages=200, page_size=1000, timeout=60, tries=6):
    """Return (set_of_unique_tx_hashes, truncated_bool) from RPC indexer get_transactions (exact lock, grouped by tx)."""
    sk = search_key(lock, "lock", "exact")
    sk["group_by_transaction"] = True
    cur = None
    tx_hashes = set()
    for _ in range(max_pages):
        p = [sk, "asc", hex(page_size)] + ([cur] if cur else [])
        r = rpc("get_transactions", p, timeout=timeout, tries=tries)
        objs = r["objects"]
        for o in objs:
            tx_hashes.add(o["tx_hash"])
        last_cur = r.get("last_cursor")
        if len(objs) < page_size or not last_cur or last_cur == "0x":
            return tx_hashes, False
        cur = last_cur
    return tx_hashes, True


def ckb_hash(b):
    return hashlib.blake2b(b, digest_size=32, person=b"ckb-default-hash").digest()


def blake160(b):
    return ckb_hash(b)[:20]


_HT = {"data": 0, "type": 1, "data1": 2, "data2": 4}


def write_json(path, obj):
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, indent=2, sort_keys=True)
        f.write("\n")
    os.replace(tmp, path)


# --- Exact binomial (Clopper-Pearson) 95% confidence interval, stdlib only ---
def _binom_cdf(k, n, p):
    if p <= 0.0:
        return 1.0
    if p >= 1.0:
        return 1.0 if k >= n else 0.0
    # Sum exact probabilities in log-space for numerical stability
    total = 0.0
    log_p = math.log(p)
    log_q = math.log(1.0 - p)
    lg_n1 = math.lgamma(n + 1)
    for i in range(0, k + 1):
        lp = lg_n1 - math.lgamma(i + 1) - math.lgamma(n - i + 1) + i * log_p + (n - i) * log_q
        total += math.exp(lp)
    return min(1.0, max(0.0, total))


def _binom_sf(k, n, p):
    """P(X >= k) for X ~ Binomial(n, p)."""
    if k <= 0:
        return 1.0
    if k > n:
        return 0.0
    return 1.0 - _binom_cdf(k - 1, n, p)


def binomial_ci_95(k, n, alpha=0.05):
    """Exact two-sided Clopper-Pearson (1 - alpha) CI for k successes in n trials,
    plus rule-of-three 95% upper bound when k == 0."""
    if n <= 0:
        return {
            "errors": k,
            "n": n,
            "rate": None,
            "clopper_pearson_95": [None, None],
            "rule_of_three_95_upper": None,
        }
    if k < 0 or k > n:
        raise ValueError(f"k must be in [0, n], got k={k}, n={n}")
    if k == 0:
        lo = 0.0
    else:
        a, b = 0.0, k / n
        for _ in range(80):
            m = 0.5 * (a + b)
            if _binom_sf(k, n, m) > alpha / 2.0:
                b = m
            else:
                a = m
        lo = 0.5 * (a + b)

    if k == n:
        hi = 1.0
    else:
        a, b = k / n, 1.0
        for _ in range(80):
            m = 0.5 * (a + b)
            if _binom_cdf(k, n, m) > alpha / 2.0:
                a = m
            else:
                b = m
        hi = 0.5 * (a + b)

    return {
        "errors": k,
        "n": n,
        "rate": k / n,
        "clopper_pearson_95": [lo, hi],
        "rule_of_three_95_upper": min(1.0, 3.0 / n) if k == 0 else None,
    }


# --- CKB full address (bech32m, RFC 0021) ---
_CS = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"


def _polymod(v):
    g = [0x3B6A57B2, 0x26508E6D, 0x1EA119FA, 0x3D4233DD, 0x2A1462B3]
    c = 1
    for x in v:
        b = c >> 25
        c = (c & 0x1FFFFFF) << 5 ^ x
        for i in range(5):
            c ^= g[i] if (b >> i) & 1 else 0
    return c


def full_address(s, hrp="ckb"):
    payload = bytes([0]) + bytes.fromhex(s["code_hash"][2:]) + bytes([_HT[s["hash_type"]]]) + bytes.fromhex(s["args"][2:])
    acc = bits = 0
    data = []
    for x in payload:
        acc = acc << 8 | x
        bits += 8
        while bits >= 5:
            bits -= 5
            data.append(acc >> bits & 31)
    if bits:
        data.append(acc << (5 - bits) & 31)
    hv = [ord(x) >> 5 for x in hrp] + [0] + [ord(x) & 31 for x in hrp]
    pm = _polymod(hv + data + [0] * 6) ^ 0x2BC830A3
    return hrp + "1" + "".join(_CS[d] for d in data + [pm >> 5 * (5 - i) & 31 for i in range(6)])
