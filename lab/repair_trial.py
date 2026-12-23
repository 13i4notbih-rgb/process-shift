"""Integration probe for one rejected draft on the disposable ERPNext site."""

import json
from copy import deepcopy
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

from processshift.links import check
from processshift.repair import Ledger, propose


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


class LabGateway:
    """Never accepts an arbitrary URL or a caller-provided ERP document."""

    def __init__(self, fields, snapshot, flush):
        import frappe

        self.f = frappe
        self.site = frappe.local.site
        require(
            self.site == "ps-test.localhost" and frappe.conf.db_host == "ps-db", "Wrong ERP site"
        )
        self.fields, self.build, self.flush = deepcopy(fields), snapshot, flush
        self.filters = {k: fields[k] for k in ("company", "supplier", "bill_no")}
        self.calls = 0

    def snapshot(self):
        self.flush()
        f = self.f
        doc = f.get_doc(deepcopy(self.fields))
        row = doc.items[0]
        po = f.get_doc("Purchase Order", row.purchase_order)
        names = f.get_all(
            "Purchase Receipt Item",
            filters={
                "docstatus": 1,
                "purchase_order": po.name,
                "purchase_order_item": row.po_detail,
            },
            pluck="parent",
        )
        require(len(names) == 1, "No unique submitted receipt")
        pr = f.get_doc("Purchase Receipt", names[0])
        require(len(po.items) == len(pr.items) == len(doc.items) == 1, "Unexpected line count")
        for document in (po, pr, doc):
            item = document.items[0]
            require(
                document.currency == "EUR"
                and item.qty == 10
                and item.rate == 5
                and item.warehouse == row.warehouse
                and item.uom == row.uom,
                "Unexpected purchase terms",
            )
        require(
            not any((doc.update_stock, doc.is_return, doc.is_paid, pr.is_return)),
            "Unsupported transaction",
        )
        require(
            not f.db.get_value(
                "Supplier", doc.supplier, "allow_purchase_invoice_creation_without_purchase_receipt"
            ),
            "Unsupported supplier override",
        )
        require(f.db.get_value("Item", row.item_code, "is_stock_item") == 1, "Not a stock item")
        policy = f.db.get_single_value("Buying Settings", "pr_required")
        require(policy in ("Yes", "No"), "Unknown policy")
        source = self.build("C", policy == "Yes", po, pr, doc)
        source["terms"] = dict(
            qty=10,
            unit_eur=5,
            total_eur=50,
            warehouse=row.warehouse,
            uom=row.uom,
            posting_date=str(doc.posting_date),
            order_version=str(po.modified),
            receipt_version=str(pr.modified),
        )
        return source

    def ids(self):
        return self.f.get_all("Purchase Invoice", filters=self.filters, pluck="name")

    def find(self, corrected):
        self.flush()
        names = self.ids()
        if len(names) != 1:
            return names
        bill = self.f.get_doc("Purchase Invoice", names[0])
        require(
            bill.docstatus == 0 and not (bill.is_return or bill.is_paid or bill.update_stock),
            "Existing invoice has conflicting status",
        )
        require(
            len(bill.items) == 1
            and bill.currency == "EUR"
            and Decimal(str(bill.grand_total)) == 50,
            "Unexpected saved total or line count",
        )
        row = bill.items[0]
        terms = corrected["terms"]
        require(
            row.qty == terms["qty"]
            and row.rate == terms["unit_eur"]
            and row.warehouse == terms["warehouse"]
            and row.uom == terms["uom"]
            and str(bill.posting_date) == terms["posting_date"],
            "Different saved line terms",
        )
        actual = dict(
            company=bill.company,
            supplier=bill.supplier,
            bill=bill.bill_no,
            item_code=row.item_code,
            purchase_order=row.purchase_order,
            po_detail=row.po_detail,
            purchase_receipt=row.purchase_receipt,
            pr_detail=row.pr_detail,
        )
        require(actual == corrected["invoice"], "Stored references differ from the approved patch")
        return names

    def insert(self, corrected):
        require(check(corrected).reason == "LINK_VERIFIED", "Preflight failed")
        fields = deepcopy(self.fields)
        for key in ("purchase_receipt", "pr_detail"):
            fields["items"][0][key] = corrected["invoice"][key]
        self.calls += 1
        self.f.get_doc(fields).insert()
        self.flush()


def trial(gateway, db_path, reviewer, decision):
    """The decision function must see the actual proposal before choosing."""
    plan = propose(gateway.snapshot(), gateway.site)
    require(plan is not None, "No safe repair")
    pid = plan["id"]
    store = Ledger(db_path)
    try:
        require(store.register(plan)["state"] == "PENDING", "Expected a new proposal")
        require(store.apply(pid, gateway) == "PENDING", "Approval gate failed")
        require(not gateway.ids() and gateway.calls == 0, "Draft created before approval")
        choice = decision(deepcopy(plan))
        store.decide(pid, choice, reviewer)
        if choice == "reject":
            require(
                store.apply(pid, gateway) == "REJECTED" and not gateway.ids(), "Rejection failed"
            )
            return dict(
                plan=plan, state="REJECTED", audit=store.history(pid), insert_calls=gateway.calls
            )
        require(store.apply(pid, gateway) == "APPLIED", "Correction did not save exactly one draft")
        first = store.get(pid)["draft"]
    finally:
        store.close()

    # Start a new connection to both databases before deliberately replaying.
    gateway.flush()
    store = Ledger(db_path)
    try:
        require(store.apply(pid, gateway) == "APPLIED", "Retry failed")
        from processshift.repair import preview

        names = gateway.find(preview(plan))
        require(
            names == [first] and gateway.calls == 1, "Duplicate or missing invoice after replay"
        )
        return dict(
            plan=plan,
            state="APPLIED",
            draft=first,
            drafts=len(names),
            insert_calls=gateway.calls,
            audit=store.history(pid),
        )
    finally:
        store.close()


def run_trial(fields, snapshot, flush, mode):
    gateway = LabGateway(fields, snapshot, flush)
    with TemporaryDirectory() as work:
        if mode == "fixture":
            actor = "ci:test-reviewer"

            def decide(plan):
                print("PS_PROPOSAL " + json.dumps(plan), flush=True)
                return "approve"
        elif mode == "interactive":
            actor = input("Reviewer name: ").strip()

            def decide(plan):
                print(json.dumps(plan, indent=2))
                return input("Type approve or reject: ").strip()
        else:
            raise ValueError("Select an explicit review mode")
        result = trial(gateway, Path(work) / "review.db", actor, decide)
        print("PS_REPAIR " + json.dumps(result), flush=True)
        return result
