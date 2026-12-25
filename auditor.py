#!/usr/bin/env python3
"""Agent Invoice Auditor on Stellar (testnet prototype).

Audits an AI-agent payment request (amount, per-invoice limit, memo,
destination, duplicate check) and, only if the audit passes, settles it
as a real payment on the Stellar TESTNET, logging the transaction hash
as an audit trail.

Testnet only. This tool never touches mainnet or real funds: the Horizon
endpoint and network passphrase are hard-coded to testnet, and the payer
account is funded by friendbot (free test XLM).

Usage:
    python3 auditor.py demo                 # fund accounts, audit + settle a sample invoice
    python3 auditor.py audit  '<json>'      # audit only, no settlement
    python3 auditor.py settle '<json>'      # audit, then settle on testnet if approved
    python3 auditor.py                      # same as `demo`

Invoice JSON fields:
    amount       number, XLM amount, > 0 and <= limit (default 1000)
    memo         string, required, <= 28 bytes (Stellar text-memo limit)
    destination  Stellar public key (G...); optional for demo (a stored
                 testnet payee account is used)
    invoice_id   string, optional; part of the duplicate-check hash
    limit        number, optional per-invoice limit override

Local state (never committed):
    .keys.json       testnet keypairs, mode 600, gitignored
    audit_log.jsonl  one JSON line per audit/settlement (public data only:
                     invoice hash, public keys, tx hash)
"""

import hashlib
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from decimal import Decimal, InvalidOperation

HORIZON_URL = "https://horizon-testnet.stellar.org"
FRIENDBOT_URL = "https://friendbot.stellar.org"
EXPLORER_TX = "https://stellar.expert/explorer/testnet/tx/{}"

HERE = os.path.dirname(os.path.abspath(__file__))
KEYS_PATH = os.path.join(HERE, ".keys.json")
LOG_PATH = os.path.join(HERE, "audit_log.jsonl")
DEFAULT_LIMIT = Decimal("1000")
MEMO_MAX_BYTES = 28  # Stellar text memo limit
USER_AGENT = "stellar-agent-auditor/0.1 (testnet prototype)"


def http_get(url, timeout=30):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    return urllib.request.urlopen(req, timeout=timeout)


# ---------------------------------------------------------------- audit ---

def invoice_hash(req):
    """Stable hash of the canonical invoice, used for duplicate detection."""
    canonical = {
        "amount": str(req.get("amount")),
        "memo": req.get("memo"),
        "destination": req.get("destination"),
        "invoice_id": req.get("invoice_id"),
    }
    return hashlib.sha256(
        json.dumps(canonical, sort_keys=True).encode()
    ).hexdigest()


def valid_public_key(key):
    if not isinstance(key, str):
        return False
    try:
        from stellar_sdk import StrKey

        return StrKey.is_valid_ed25519_public_key(key)
    except ImportError:  # audit-only use without the SDK installed
        return len(key) == 56 and key.startswith("G") and key.isalnum()


def seen_hashes():
    seen = set()
    if os.path.exists(LOG_PATH):
        with open(LOG_PATH) as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    entry = json.loads(line)
                except json.JSONDecodeError:
                    continue
                # Only settled/approved invoices block a resubmission.
                if entry.get("approved") and entry.get("hash"):
                    seen.add(entry["hash"])
    return seen


def audit(req, seen=None):
    """Pure audit: returns {hash, approved, issues}. No network, no keys."""
    if seen is None:
        seen = seen_hashes()
    issues = []

    try:
        amount = Decimal(str(req.get("amount")))
    except (InvalidOperation, TypeError):
        amount = None
        issues.append("amount is not a number")
    if amount is not None:
        if amount <= 0:
            issues.append("non-positive amount")
        try:
            limit = Decimal(str(req.get("limit", DEFAULT_LIMIT)))
        except InvalidOperation:
            limit = DEFAULT_LIMIT
            issues.append("limit is not a number")
        if amount > limit:
            issues.append(f"over limit {limit} XLM")

    memo = req.get("memo")
    if not memo or not isinstance(memo, str):
        issues.append("missing memo")
    elif len(memo.encode()) > MEMO_MAX_BYTES:
        issues.append(f"memo exceeds {MEMO_MAX_BYTES} bytes (Stellar text memo)")

    destination = req.get("destination")
    if destination is not None and not valid_public_key(destination):
        issues.append("destination is not a valid Stellar public key")

    h = invoice_hash(req)
    if h in seen:
        issues.append("duplicate invoice (hash already approved/settled)")

    return {"hash": h, "approved": not issues, "issues": issues}


def log_entry(entry):
    entry = {"ts": int(time.time()), **entry}
    with open(LOG_PATH, "a") as fh:
        fh.write(json.dumps(entry, sort_keys=True) + "\n")
    return entry


# ------------------------------------------------------- testnet accounts ---

def load_or_create_keys():
    """Load stored testnet keypairs, creating them on first run.

    Secrets live only in .keys.json (mode 600, gitignored) and are never
    printed. Only public keys leave this module.
    """
    from stellar_sdk import Keypair

    if os.path.exists(KEYS_PATH):
        with open(KEYS_PATH) as fh:
            stored = json.load(fh)
        return {name: Keypair.from_secret(secret) for name, secret in stored.items()}

    keys = {"payer": Keypair.random(), "payee": Keypair.random()}
    fd = os.open(KEYS_PATH, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump({name: kp.secret for name, kp in keys.items()}, fh)
    os.chmod(KEYS_PATH, 0o600)
    return keys


def account_exists(public_key):
    url = f"{HORIZON_URL}/accounts/{public_key}"
    try:
        with http_get(url, timeout=30) as resp:
            return resp.status == 200
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return False
        raise


def fund_with_friendbot(public_key):
    """Fund a testnet account with free test XLM via friendbot."""
    if account_exists(public_key):
        return "already funded"
    url = FRIENDBOT_URL + "/?" + urllib.parse.urlencode({"addr": public_key})
    try:
        with http_get(url, timeout=60) as resp:
            resp.read()
    except urllib.error.HTTPError as exc:
        body = exc.read().decode(errors="replace")[:300]
        raise RuntimeError(f"friendbot funding failed ({exc.code}): {body}") from exc
    for _ in range(15):  # wait until Horizon sees the account
        if account_exists(public_key):
            return "funded by friendbot"
        time.sleep(2)
    raise RuntimeError("friendbot funded but account not visible on Horizon yet")


# ------------------------------------------------------------ settlement ---

def settle(req):
    """Audit, and if approved submit a real testnet payment. Returns result dict."""
    from stellar_sdk import Account, Asset, Network, TransactionBuilder

    keys = load_or_create_keys()
    payer = keys["payer"]
    if not req.get("destination"):
        req = {**req, "destination": keys["payee"].public_key}

    verdict = audit(req)
    result = {
        "invoice": req,
        "hash": verdict["hash"],
        "approved": verdict["approved"],
        "issues": verdict["issues"],
        "payer": payer.public_key,
        "network": "testnet",
    }
    if not verdict["approved"]:
        log_entry(result)
        return result

    print("funding payer/payee via friendbot if needed...", file=sys.stderr, flush=True)
    fund_with_friendbot(payer.public_key)
    fund_with_friendbot(req["destination"])

    # Pure-REST Horizon access (SDK is used only to build/sign locally),
    # so every network call carries an explicit timeout.
    with http_get(f"{HORIZON_URL}/accounts/{payer.public_key}", timeout=30) as resp:
        sequence = int(json.load(resp)["sequence"])
    source = Account(payer.public_key, sequence)
    amount = format(Decimal(str(req["amount"])).normalize(), "f")
    tx = (
        TransactionBuilder(
            source_account=source,
            network_passphrase=Network.TESTNET_NETWORK_PASSPHRASE,
            base_fee=100,
        )
        .append_payment_op(
            destination=req["destination"],
            asset=Asset.native(),
            amount=amount,
        )
        .add_text_memo(req["memo"])
        .set_timeout(60)
        .build()
    )
    tx.sign(payer)
    print("submitting signed transaction to Horizon testnet...", file=sys.stderr, flush=True)
    body = urllib.parse.urlencode({"tx": tx.to_xdr()}).encode()
    post = urllib.request.Request(
        f"{HORIZON_URL}/transactions",
        data=body,
        headers={"User-Agent": USER_AGENT},
    )
    try:
        with urllib.request.urlopen(post, timeout=60) as resp:
            response = json.load(resp)
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")[:500]
        raise RuntimeError(f"Horizon rejected transaction ({exc.code}): {detail}") from exc

    result["tx_hash"] = response["hash"]
    result["ledger"] = response.get("ledger")
    result["explorer"] = EXPLORER_TX.format(response["hash"])
    log_entry(result)
    return result


def verify_tx(tx_hash):
    """Fetch the transaction back from Horizon to prove it landed."""
    url = f"{HORIZON_URL}/transactions/{tx_hash}"
    with http_get(url, timeout=30) as resp:
        data = json.load(resp)
    return {
        "hash": data["hash"],
        "successful": data["successful"],
        "ledger": data["ledger"],
        "source_account": data["source_account"],
        "memo": data.get("memo"),
        "created_at": data.get("created_at"),
    }


def demo_invoice(payee_public_key):
    return {
        "invoice_id": f"demo-{int(time.time())}",
        "amount": "2.5",
        "memo": "agent task: invoice audit",
        "destination": payee_public_key,
    }


def main(argv):
    cmd = argv[1] if len(argv) > 1 else "demo"

    if cmd == "audit":
        req = json.loads(argv[2]) if len(argv) > 2 else demo_invoice(None)
        if req.get("destination") is None:
            req.pop("destination", None)
        print(json.dumps(audit(req), indent=2))
        return 0

    if cmd == "demo":
        keys = load_or_create_keys()
        req = demo_invoice(keys["payee"].public_key)
    elif cmd == "settle":
        if len(argv) < 3:
            print("usage: auditor.py settle '<invoice json>'", file=sys.stderr)
            return 2
        req = json.loads(argv[2])
    else:
        print(__doc__, file=sys.stderr)
        return 2

    result = settle(req)
    print(json.dumps(result, indent=2))
    if not result["approved"]:
        print("REJECTED by audit; nothing settled.", file=sys.stderr)
        return 1
    check = verify_tx(result["tx_hash"])
    print("Horizon verification:", json.dumps(check, indent=2))
    return 0 if check["successful"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
