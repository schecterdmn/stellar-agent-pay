"""CLI: stellar-agent-pay

Examples (testnet):
  stellar-agent-pay keygen --secret-file ./my-secret.json
  stellar-agent-pay fund --address G...
  stellar-agent-pay invoice create --payee G... --amount 1.5 --description "logo task"
  stellar-agent-pay invoice list
  STELLAR_SECRET=S... stellar-agent-pay pay --invoice <id>
  stellar-agent-pay verify --invoice <id> --tx <hash>
  stellar-agent-pay balance --address G...
"""
from __future__ import annotations

import argparse
import json
import os
import stat
import sys
import urllib.request

from stellar_sdk import Keypair

from .core import (FRIENDBOT_URL, Invoice, InvoiceStore, ValidationError,
                   account_balance, append_receipt, pay_invoice, secret_from_env,
                   validate_address, verify_payment)

DEFAULT_STORE = os.environ.get("STELLAR_AGENT_PAY_STORE", "invoices.json")
DEFAULT_RECEIPTS = os.environ.get("STELLAR_AGENT_PAY_RECEIPTS", "receipts.jsonl")


def _print(obj) -> None:
    print(json.dumps(obj, indent=2))


def cmd_keygen(args) -> int:
    kp = Keypair.random()
    if args.secret_file:
        path = args.secret_file
        if os.path.exists(path):
            print(f"refusing to overwrite existing {path}", file=sys.stderr)
            return 2
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as fh:
            json.dump({"public_key": kp.public_key, "secret": kp.secret,
                       "network": "testnet"}, fh, indent=2)
        os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
        _print({"public_key": kp.public_key, "secret_file": path,
                "note": "secret written mode 600; never commit this file"})
    else:
        _print({"public_key": kp.public_key,
                "note": "no --secret-file given; secret not saved anywhere"})
    return 0


def cmd_fund(args) -> int:
    validate_address(args.address)
    url = f"{FRIENDBOT_URL}/?addr={args.address}"
    req = urllib.request.Request(url, headers={"User-Agent": "stellar-agent-pay/0.1"})
    with urllib.request.urlopen(req, timeout=30) as resp:  # noqa: S310 (fixed host)
        body = json.loads(resp.read().decode())
    _print({"funded": args.address, "friendbot_tx": body.get("hash"),
            "note": "testnet only; friendbot XLM has no monetary value"})
    return 0


def cmd_balance(args) -> int:
    _print({"address": args.address, "network": args.network,
            "balances": account_balance(args.address, args.network)})
    return 0


def cmd_invoice_create(args) -> int:
    store = InvoiceStore(args.store)
    invoice = Invoice.create(args.payee, args.amount, args.description, args.network)
    store.add(invoice)
    _print(invoice.to_dict())
    return 0


def cmd_invoice_list(args) -> int:
    _print([inv.to_dict() for inv in InvoiceStore(args.store).list()])
    return 0


def cmd_pay(args) -> int:
    store = InvoiceStore(args.store)
    invoice = store.get(args.invoice)
    receipt = pay_invoice(invoice, secret_from_env())
    # Receipt first: if the store update then fails, the tx hash is still
    # durably logged and the invoice can be reconciled instead of re-paid.
    append_receipt(args.receipts, receipt)
    invoice.status = "paid"
    invoice.tx_hash = receipt["tx_hash"]
    store.update(invoice)
    _print(receipt)
    return 0


def cmd_verify(args) -> int:
    invoice = InvoiceStore(args.store).get(args.invoice)
    result = verify_payment(invoice, args.tx)
    _print(result)
    return 0 if result["ok"] else 1


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="stellar-agent-pay",
                                description="Invoice, pay and verify XLM payments for AI agents (testnet by default).")
    sub = p.add_subparsers(dest="command", required=True)

    k = sub.add_parser("keygen", help="generate a keypair (secret only to --secret-file, mode 600)")
    k.add_argument("--secret-file")
    k.set_defaults(func=cmd_keygen)

    f = sub.add_parser("fund", help="fund a testnet account via friendbot")
    f.add_argument("--address", required=True)
    f.set_defaults(func=cmd_fund)

    b = sub.add_parser("balance", help="show account balances from Horizon")
    b.add_argument("--address", required=True)
    b.add_argument("--network", default="testnet", choices=["testnet", "mainnet"])
    b.set_defaults(func=cmd_balance)

    inv = sub.add_parser("invoice", help="create/list invoices")
    inv_sub = inv.add_subparsers(dest="invoice_command", required=True)
    c = inv_sub.add_parser("create")
    c.add_argument("--payee", required=True)
    c.add_argument("--amount", required=True, help="amount in XLM, e.g. 1.5")
    c.add_argument("--description", default="")
    c.add_argument("--network", default="testnet", choices=["testnet", "mainnet"])
    c.add_argument("--store", default=DEFAULT_STORE)
    c.set_defaults(func=cmd_invoice_create)
    lst = inv_sub.add_parser("list")
    lst.add_argument("--store", default=DEFAULT_STORE)
    lst.set_defaults(func=cmd_invoice_list)

    pay = sub.add_parser("pay", help="pay an invoice (secret from STELLAR_SECRET env)")
    pay.add_argument("--invoice", required=True)
    pay.add_argument("--store", default=DEFAULT_STORE)
    pay.add_argument("--receipts", default=DEFAULT_RECEIPTS)
    pay.set_defaults(func=cmd_pay)

    v = sub.add_parser("verify", help="verify a tx hash against an invoice on Horizon")
    v.add_argument("--invoice", required=True)
    v.add_argument("--tx", required=True)
    v.add_argument("--store", default=DEFAULT_STORE)
    v.set_defaults(func=cmd_verify)
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except ValidationError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
