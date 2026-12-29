"""Unit tests. Horizon is mocked — no network, no funds, deterministic."""
import json

import pytest
from stellar_sdk import Account, Keypair

from stellar_agent_pay.core import (Invoice, InvoiceStore, ValidationError,
                                    pay_invoice, validate_amount,
                                    validate_memo, verify_payment)

PAYEE = Keypair.random().public_key
PAYER = Keypair.random()


# ---------- validation ----------

def test_amount_validation():
    assert str(validate_amount("1.5000000")) == "1.5000000"
    for bad in ["0", "-1", "abc", "0.00000001", "999999999"]:
        with pytest.raises(ValidationError):
            validate_amount(bad)


def test_memo_limit():
    assert validate_memo("x" * 28)
    with pytest.raises(ValidationError):
        validate_memo("x" * 29)


def test_invoice_create_memo_carries_id():
    inv = Invoice.create(PAYEE, "2.5", "logo task")
    assert inv.memo == f"inv:{inv.id}"
    assert inv.amount_xlm == "2.5"
    assert inv.status == "pending"


def test_invoice_rejects_bad_payee():
    with pytest.raises(ValidationError):
        Invoice.create("not-a-key", "1")


def test_store_roundtrip(tmp_path):
    store = InvoiceStore(tmp_path / "invoices.json")
    inv = store.add(Invoice.create(PAYEE, "1"))
    assert store.get(inv.id).payee == PAYEE
    assert len(store.list()) == 1
    with pytest.raises(ValidationError):
        store.add(inv)  # duplicate id
    with pytest.raises(ValidationError):
        store.get("missing")


# ---------- mocked Horizon ----------

class FakeCall:
    def __init__(self, payload):
        self._payload = payload

    def call(self):
        return self._payload


class FakeBuilder:
    """Mimics server.transactions() / server.operations() chaining."""

    def __init__(self, payload):
        self._payload = payload

    def transaction(self, _hash):
        return FakeCall(self._payload)

    def for_transaction(self, _hash):
        return FakeCall(self._payload)


class FakeServer:
    def __init__(self, invoice, tx_hash="abc123"):
        self.invoice = invoice
        self.tx_hash = tx_hash
        self.submitted = None

    def load_account(self, public_key):
        return Account(public_key, 100)

    def submit_transaction(self, tx):
        self.submitted = tx
        return {"hash": self.tx_hash}

    def transactions(self):
        return FakeBuilder({"successful": True, "memo": self.invoice.memo,
                            "ledger": 42, "created_at": "2026-12-13T00:00:00Z"})

    def operations(self):
        return FakeBuilder({"_embedded": {"records": [{
            "type": "payment", "to": self.invoice.payee,
            "amount": self.invoice.amount_xlm, "asset_type": "native",
        }]}})


def test_pay_and_verify_with_mocked_horizon():
    inv = Invoice.create(PAYEE, "1.5", "demo")
    server = FakeServer(inv)
    receipt = pay_invoice(inv, PAYER.secret, server=server)
    assert receipt["tx_hash"] == "abc123"
    assert receipt["payee"] == PAYEE
    assert receipt["memo"] == inv.memo
    assert "stellar.expert/explorer/testnet/tx/abc123" in receipt["explorer"]
    # The signed tx really contains one payment op for the right amount.
    ops = server.submitted.transaction.operations
    assert len(ops) == 1

    result = verify_payment(inv, "abc123", server=server)
    assert result["ok"] is True
    assert all(result["checks"].values())


def test_verify_catches_amount_mismatch():
    inv = Invoice.create(PAYEE, "1.5")
    server = FakeServer(inv)
    # Tamper: on-chain amount differs from the invoice.
    server.invoice = Invoice.create(PAYEE, "9.9", invoice_id=inv.id)
    result = verify_payment(inv, "abc123", server=server)
    assert result["ok"] is False
    assert result["checks"]["amount_matches"] is False


def test_pay_refuses_double_pay_and_self_pay():
    inv = Invoice.create(PAYEE, "1")
    inv.status = "paid"
    inv.tx_hash = "deadbeef"
    with pytest.raises(ValidationError):
        pay_invoice(inv, PAYER.secret, server=FakeServer(inv))

    own = Invoice.create(PAYER.public_key, "1")
    with pytest.raises(ValidationError):
        pay_invoice(own, PAYER.secret, server=FakeServer(own))


def test_receipt_is_json_serialisable():
    inv = Invoice.create(PAYEE, "0.1")
    receipt = pay_invoice(inv, PAYER.secret, server=FakeServer(inv))
    json.dumps(receipt)  # must not raise; receipts are logged as JSONL


# ---------- audit 29 Dec 2026: composite-tx receipt forgery + NaN ----------

def test_amount_rejects_non_finite():
    for bad in ["NaN", "Infinity", "-Infinity"]:
        with pytest.raises(ValidationError):
            validate_amount(bad)


class CompositeServer(FakeServer):
    """Tx whose ops split the invoice fields across two payments:
    op1 pays the right payee the wrong amount, op2 pays someone else
    the right amount. No single op pays the invoice."""

    def operations(self):
        other = Keypair.random().public_key
        return FakeBuilder({"_embedded": {"records": [
            {"type": "payment", "to": self.invoice.payee,
             "amount": "0.0000001", "asset_type": "native"},
            {"type": "payment", "to": other,
             "amount": self.invoice.amount_xlm, "asset_type": "native"},
        ]}})


def test_verify_rejects_composite_tx():
    inv = Invoice.create(PAYEE, "1.5")
    result = verify_payment(inv, "abc123", server=CompositeServer(inv))
    assert result["checks"]["payee_matches"] is True
    assert result["checks"]["amount_matches"] is True
    assert result["checks"]["single_payment_matches_all"] is False
    assert result["ok"] is False
