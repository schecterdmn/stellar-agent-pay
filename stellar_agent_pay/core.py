"""Core logic: invoices, validation, payment submission, verification.

Design notes
------------
- Testnet by default. Mainnet requires an explicit --network mainnet flag.
- Secrets are never stored in the repo or in invoice/receipt files. The payer
  secret is read from the STELLAR_SECRET environment variable at pay time.
- Every claim ("paid") is backed by a Horizon transaction hash that anyone
  can re-check with `verify`. No hash, no claim.
"""
from __future__ import annotations

import json
import os
import time
import uuid
from dataclasses import asdict, dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path

from stellar_sdk import Asset, Keypair, Network, Server, TransactionBuilder
from stellar_sdk.exceptions import NotFoundError
from stellar_sdk.strkey import StrKey

HORIZON_URLS = {
    "testnet": "https://horizon-testnet.stellar.org",
    "mainnet": "https://horizon.stellar.org",
}
NETWORK_PASSPHRASES = {
    "testnet": Network.TESTNET_NETWORK_PASSPHRASE,
    "mainnet": Network.PUBLIC_NETWORK_PASSPHRASE,
}
FRIENDBOT_URL = "https://friendbot.stellar.org"
MAX_MEMO_BYTES = 28  # Stellar text memo limit
MAX_AMOUNT = Decimal("1000000")  # sanity cap for an agent micro-payment tool


class ValidationError(ValueError):
    pass


def validate_address(address: str) -> str:
    if not isinstance(address, str) or not StrKey.is_valid_ed25519_public_key(address):
        raise ValidationError(f"invalid Stellar public key: {address!r}")
    return address


def validate_amount(amount: str) -> Decimal:
    try:
        value = Decimal(str(amount))
    except InvalidOperation:
        raise ValidationError(f"invalid amount: {amount!r}") from None
    if not value.is_finite():  # NaN comparisons raise; Infinity is not an amount
        raise ValidationError(f"invalid amount: {amount!r}")
    if value <= 0:
        raise ValidationError("amount must be > 0")
    if value > MAX_AMOUNT:
        raise ValidationError(f"amount exceeds sanity cap {MAX_AMOUNT} XLM")
    # Stellar amounts carry at most 7 decimal places (1 stroop = 1e-7 XLM).
    if -value.as_tuple().exponent > 7:
        raise ValidationError("amount has more than 7 decimal places")
    return value


def validate_memo(memo: str) -> str:
    if len(memo.encode("utf-8")) > MAX_MEMO_BYTES:
        raise ValidationError(f"memo exceeds {MAX_MEMO_BYTES} bytes (Stellar text memo limit)")
    return memo


@dataclass
class Invoice:
    id: str
    payee: str
    amount_xlm: str
    memo: str
    description: str = ""
    status: str = "pending"  # pending | paid
    tx_hash: str | None = None
    network: str = "testnet"
    created_at: int = field(default_factory=lambda: int(time.time()))

    @classmethod
    def create(cls, payee: str, amount_xlm: str, description: str = "",
               network: str = "testnet", invoice_id: str | None = None) -> "Invoice":
        validate_address(payee)
        amount = validate_amount(amount_xlm)
        if network not in HORIZON_URLS:
            raise ValidationError(f"unknown network: {network!r}")
        inv_id = invoice_id or uuid.uuid4().hex[:12]
        # Memo carries the invoice id so the on-chain payment is self-describing
        # and `verify` can match a tx to an invoice without trusting a database.
        memo = validate_memo(f"inv:{inv_id}")
        return cls(id=inv_id, payee=payee, amount_xlm=format(amount.normalize(), "f"),
                   memo=memo, description=description, network=network)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "Invoice":
        return cls(**data)


class InvoiceStore:
    """Tiny JSON-file store. One file, human-readable, diff-friendly."""

    def __init__(self, path: str | Path):
        self.path = Path(path)

    def _load(self) -> dict:
        if not self.path.exists():
            return {}
        return json.loads(self.path.read_text() or "{}")

    def _save(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(data, indent=2) + "\n")

    def add(self, invoice: Invoice) -> Invoice:
        data = self._load()
        if invoice.id in data:
            raise ValidationError(f"invoice {invoice.id} already exists")
        data[invoice.id] = invoice.to_dict()
        self._save(data)
        return invoice

    def get(self, invoice_id: str) -> Invoice:
        data = self._load()
        if invoice_id not in data:
            raise ValidationError(f"invoice {invoice_id} not found")
        return Invoice.from_dict(data[invoice_id])

    def list(self) -> list[Invoice]:
        return [Invoice.from_dict(v) for v in self._load().values()]

    def update(self, invoice: Invoice) -> None:
        data = self._load()
        data[invoice.id] = invoice.to_dict()
        self._save(data)


def append_receipt(path: str | Path, receipt: dict) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a") as fh:
        fh.write(json.dumps(receipt) + "\n")


def get_server(network: str) -> Server:
    if network not in HORIZON_URLS:
        raise ValidationError(f"unknown network: {network!r}")
    return Server(HORIZON_URLS[network])


def explorer_url(network: str, tx_hash: str) -> str:
    net = "testnet" if network == "testnet" else "public"
    return f"https://stellar.expert/explorer/{net}/tx/{tx_hash}"


def pay_invoice(invoice: Invoice, secret: str, server=None,
                base_fee: int = 100) -> dict:
    """Sign and submit the XLM payment for `invoice`. Returns a receipt dict.

    `server` is injectable so tests can run against a mocked Horizon.
    """
    if invoice.status == "paid":
        raise ValidationError(f"invoice {invoice.id} already paid (tx {invoice.tx_hash})")
    validate_address(invoice.payee)
    validate_amount(invoice.amount_xlm)
    validate_memo(invoice.memo)
    payer = Keypair.from_secret(secret)  # raises on a malformed secret
    if payer.public_key == invoice.payee:
        raise ValidationError("payer and payee are the same account")
    server = server or get_server(invoice.network)
    source = server.load_account(payer.public_key)
    tx = (
        TransactionBuilder(source, NETWORK_PASSPHRASES[invoice.network], base_fee=base_fee)
        .append_payment_op(invoice.payee, Asset.native(), invoice.amount_xlm)
        .add_text_memo(invoice.memo)
        .set_timeout(60)
        .build()
    )
    tx.sign(payer)
    response = server.submit_transaction(tx)
    tx_hash = response["hash"]
    return {
        "invoice_id": invoice.id,
        "network": invoice.network,
        "payer": payer.public_key,
        "payee": invoice.payee,
        "amount_xlm": invoice.amount_xlm,
        "memo": invoice.memo,
        "tx_hash": tx_hash,
        "explorer": explorer_url(invoice.network, tx_hash),
        "paid_at": int(time.time()),
    }


def _safe_decimal(value) -> Decimal | None:
    try:
        return Decimal(str(value))
    except InvalidOperation:
        return None


def verify_payment(invoice: Invoice, tx_hash: str, server=None) -> dict:
    """Re-check a tx on Horizon and match it against the invoice.

    Returns {ok: bool, checks: {...}, ...}. This is the anti-fake-receipt
    gate: amount, destination and memo must all match the invoice on-chain.
    """
    server = server or get_server(invoice.network)
    try:
        tx = server.transactions().transaction(tx_hash).call()
    except NotFoundError:
        return {"ok": False, "tx_hash": tx_hash, "error": "transaction not found on Horizon"}
    ops = server.operations().for_transaction(tx_hash).call()
    records = ops.get("_embedded", {}).get("records", [])
    payments = [r for r in records if r.get("type") == "payment"]
    # One single payment op must match payee + amount + asset together.
    # Checking each field with any() across ops would let a composite tx
    # (right payee in one op, right amount in another) fake a receipt.
    def _op_matches(p: dict) -> bool:
        try:
            amount_ok = Decimal(str(p.get("amount", "0"))) == Decimal(invoice.amount_xlm)
        except InvalidOperation:
            amount_ok = False
        return (p.get("to") == invoice.payee and amount_ok
                and p.get("asset_type") == "native")

    checks = {
        "tx_successful": bool(tx.get("successful")),
        "memo_matches": tx.get("memo") == invoice.memo,
        "payment_found": len(payments) > 0,
        "payee_matches": any(p.get("to") == invoice.payee for p in payments),
        "amount_matches": any(
            _safe_decimal(p.get("amount")) == Decimal(invoice.amount_xlm)
            for p in payments
        ),
        "asset_is_native_xlm": any(p.get("asset_type") == "native" for p in payments),
        "single_payment_matches_all": any(_op_matches(p) for p in payments),
    }
    return {
        "ok": all(checks.values()),
        "tx_hash": tx_hash,
        "explorer": explorer_url(invoice.network, tx_hash),
        "checks": checks,
        "ledger": tx.get("ledger"),
        "created_at": tx.get("created_at"),
    }


def account_balance(address: str, network: str = "testnet", server=None) -> list[dict]:
    validate_address(address)
    server = server or get_server(network)
    account = server.accounts().account_id(address).call()
    return account.get("balances", [])


def secret_from_env() -> str:
    secret = os.environ.get("STELLAR_SECRET", "").strip()
    if not secret:
        raise ValidationError(
            "STELLAR_SECRET env var is not set (secret is never read from the repo)")
    return secret
