"""Run inside the disposable container, against its own new site only."""

import datetime
import json
import os
import traceback
from copy import deepcopy
from decimal import Decimal

import erpnext
import frappe

from erpnext_lab.links import evaluate

SITE = "ps-test.localhost"
COMPANY = "ProcessShift Lab"
ITEM = "PS-BOLT"
POLICY = "Buying Settings"
INVOICE = "Purchase Invoice"
RECEIPT = "Purchase Receipt"
ORDER = "Purchase Order"
os.chdir("/home/frappe/frappe-bench/sites")


def check(ok, message):
    if not ok:
        raise RuntimeError(message)


def connect():
    frappe.init(site=SITE)
    check(frappe.conf.db_host == "ps-db", "Unexpected database host")
    frappe.connect()
    frappe.set_user("Administrator")
    frappe.local.lang = "en"


def flush():
    # A new connection avoids local caches and proves that inserts persisted.
    frappe.db.commit()
    frappe.destroy()
    connect()


def create(doctype, **fields):
    return frappe.get_doc(dict(doctype=doctype, **fields)).insert()


def group(doctype):
    leaf = frappe.db.get_value(doctype, {"is_group": 0}, "name")
    check(leaf, "No leaf in " + doctype)
    return leaf


def setup():
    from frappe.desk.page.setup_wizard.setup_wizard import setup_complete

    year = datetime.date.today().year
    check(not frappe.db.count("Company"), "Expected an empty site")
    result = setup_complete(
        {
            "language": "English",
            "country": "Austria",
            "currency": "EUR",
            "timezone": "Europe/Vienna",
            "company_name": COMPANY,
            "company_abbr": "PSL",
            "chart_of_accounts": "Standard",
            "fy_start_date": f"{year}-01-01",
            "fy_end_date": f"{year}-12-31",
            "setup_demo": 0,
            "enable_telemetry": 0,
            "full_name": "ProcessShift Lab",
            "email": "lab@example.com",
        }
    )
    if isinstance(result, dict):
        check(
            result.get("status") in (None, "ok", "success"),
            "Setup wizard failed: " + str(result.get("message", "")),
        )
    flush()
    co = frappe.get_doc("Company", COMPANY)
    check(co.default_currency == "EUR" and co.default_payable_account, "Company defaults missing")
    wh = frappe.db.get_value(
        "Warehouse", {"company": COMPANY, "is_group": 0, "disabled": 0}, "name"
    )
    check(wh, "Warehouse missing")
    vendor = create(
        "Supplier",
        supplier_name="PS Vendor",
        supplier_type="Company",
        supplier_group=group("Supplier Group"),
        country="Austria",
        allow_purchase_invoice_creation_without_purchase_receipt=0,
    )
    create(
        "Item",
        item_code=ITEM,
        item_name="PS Bolt",
        item_group=group("Item Group"),
        stock_uom="Nos",
        is_stock_item=1,
        is_purchase_item=1,
        is_sales_item=0,
        item_defaults=[dict(company=COMPANY, default_warehouse=wh)],
    )
    flush()
    check(frappe.db.get_value("Item", ITEM, "is_stock_item") == 1, "Expected stock item")
    check(
        not frappe.db.get_value(
            "Supplier", vendor.name, "allow_purchase_invoice_creation_without_purchase_receipt"
        ),
        "Supplier bypass active",
    )
    return vendor.name, wh, co.default_payable_account


def set_policy(value):
    frappe.db.set_single_value(POLICY, "pr_required", value)
    flush()
    check(frappe.db.get_single_value(POLICY, "pr_required") == value, "Policy did not persist")


def line():
    return dict(
        item_code=ITEM,
        item_name="PS Bolt",
        description="PS Bolt",
        warehouse=warehouse,
        uom="Nos",
        stock_uom="Nos",
        conversion_factor=1,
        qty=10,
        rate=5,
        price_list_rate=5,
    )


def submit(doctype, **fields):
    doc = create(doctype, **base, **fields)
    doc.submit()
    flush()
    doc = frappe.get_doc(doctype, doc.name)
    check(doc.docstatus == 1 and len(doc.items) == 1, "Expected one submitted line")
    check(doc.items[0].item_code == ITEM and doc.items[0].qty == 10, "Wrong submitted item")
    return doc


def order():
    return submit(
        ORDER,
        transaction_date=today,
        schedule_date=today,
        items=[dict(line(), schedule_date=today)],
    )


def receipt(po):
    row = dict(
        line(), received_qty=10, purchase_order=po.name, purchase_order_item=po.items[0].name
    )
    doc = submit(RECEIPT, posting_date=today, items=[row])
    check(
        doc.items[0].purchase_order == po.name
        and doc.items[0].purchase_order_item == po.items[0].name,
        "Wrong receipt to order link",
    )
    return doc


def snapshot(key, required, po, pr, draft):
    """Capture only the inputs available to the importer before doc.insert()."""

    def document(d):
        item = d.items[0]
        return dict(
            name=d.name,
            line=item.name,
            docstatus=int(d.docstatus),
            company=d.company,
            supplier=d.supplier,
            item_code=item.item_code,
        )

    receipts = []
    if pr is not None:
        receipts.append(
            dict(
                document(pr),
                purchase_order=pr.items[0].purchase_order,
                purchase_order_item=pr.items[0].purchase_order_item,
            )
        )
    line = draft.items[0]
    invoice = dict(
        company=draft.company,
        supplier=draft.supplier,
        bill=draft.bill_no,
        item_code=line.item_code,
        purchase_order=line.purchase_order,
        po_detail=line.po_detail,
        purchase_receipt=line.purchase_receipt or None,
        pr_detail=line.pr_detail or None,
    )
    return dict(
        attempt=key,
        required=required,
        scope="standard_stock",
        order=document(po),
        receipts=receipts,
        invoice=invoice,
    )


def attempt(key, po, pr=None, link=False):
    policy = frappe.db.get_single_value(POLICY, "pr_required")
    check(policy == ("No" if key == "D" else "Yes"), "Unexpected policy")
    expected = "BLOCK" if key in ("B1", "C") else "DRAFT"
    bill = "PS-" + key[0]
    filters = dict(company=COMPANY, supplier=supplier, bill_no=bill)
    check(not frappe.db.count(INVOICE, filters), "Supplier bill already exists")
    actual_receipts = frappe.get_all(
        "Purchase Receipt Item",
        filters={
            "docstatus": 1,
            "purchase_order": po.name,
            "purchase_order_item": po.items[0].name,
        },
        pluck="parent",
    )
    check(actual_receipts == ([pr.name] if pr else []), "Receipt history mismatch")
    row = dict(line(), purchase_order=po.name, po_detail=po.items[0].name)
    if link:
        row.update(purchase_receipt=pr.name, pr_detail=pr.items[0].name)
    fields = dict(
        doctype=INVOICE,
        **base,
        bill_no=bill,
        bill_date=today,
        posting_date=today,
        due_date=today,
        credit_to=payable,
        is_paid=0,
        is_return=0,
        update_stock=0,
        items=[row],
    )
    doc = frappe.get_doc(deepcopy(fields))
    entry = snapshot(key, policy == "Yes", po, pr, doc)
    print("PS_INPUT " + json.dumps(entry), flush=True)
    print("PS_PREDICT " + json.dumps(evaluate([entry])[0]), flush=True)
    evidence = dict(
        case=key,
        required=policy,
        order=po.name,
        receipt=pr.name if pr else None,
        input_link=link,
        bill=bill,
        expected=expected,
    )
    try:
        doc.insert()
    except frappe.ValidationError as exc:
        frames = traceback.extract_tb(exc.__traceback__)
        if not (
            any(f.name == "pr_required" for f in frames)
            and "purchase receipt" in str(exc).casefold()
        ):
            raise
        frappe.db.rollback()
        flush()
        check(not frappe.db.count(INVOICE, filters), "Rejected bill exists in the database")
        evidence.update(actual="BLOCK", reason="PurchaseInvoice.pr_required", drafts=0)
    else:
        flush()
        saved = frappe.get_doc(INVOICE, doc.name)
        check(
            frappe.db.count(INVOICE, filters) == 1 and saved.docstatus == 0,
            "Expected exactly one draft",
        )
        check(
            saved.bill_no == bill
            and saved.company == COMPANY
            and saved.supplier == supplier
            and saved.currency == "EUR"
            and Decimal(str(saved.grand_total)) == 50,
            "Wrong bill, company, supplier or total",
        )
        check(not (saved.update_stock or saved.is_return or saved.is_paid), "Wrong invoice flags")
        check(len(saved.items) == 1, "Expected one invoice line")
        item = saved.items[0]
        check(
            item.item_code == ITEM
            and item.qty == 10
            and item.rate == 5
            and item.purchase_order == po.name
            and item.po_detail == po.items[0].name,
            "Wrong invoice to order link or line amount",
        )
        check(
            (item.purchase_receipt or None) == row.get("purchase_receipt")
            and (item.pr_detail or None) == row.get("pr_detail"),
            "Receipt link changed during save",
        )
        evidence.update(actual="DRAFT", invoice=saved.name, drafts=1, total_eur=50)
    print("PS_CASE " + json.dumps(evidence))
    check(evidence["actual"] == expected, "Policy mismatch in " + key)
    return fields


connect()
try:
    print(
        "PS_VERSION " + json.dumps({"erpnext": erpnext.__version__, "frappe": frappe.__version__})
    )
    supplier, warehouse, payable = setup()
    today = frappe.utils.nowdate()
    base = dict(
        company=COMPANY,
        supplier=supplier,
        currency="EUR",
        conversion_rate=1,
        set_warehouse=warehouse,
        ignore_pricing_rule=1,
    )
    set_policy("Yes")
    a = order()
    attempt("A", a, receipt(a), link=True)
    b = order()
    attempt("B1", b)
    attempt("B2", b, receipt(b), link=True)
    c = order()
    failed_c = attempt("C", c, receipt(c), link=False)
    d = order()
    try:
        set_policy("No")
        attempt("D", d)
    finally:
        frappe.db.rollback()
        set_policy("Yes")
    check(frappe.db.count(INVOICE, {"company": COMPANY}) == 3, "Unexpected invoice count")
    check(frappe.db.count(INVOICE, {"company": COMPANY, "docstatus": 0}) == 3, "Unexpected posting")
    from erpnext_lab.repair_trial import run_trial

    outcome = run_trial(failed_c, snapshot, flush, os.environ.get("PS_REVIEW_MODE", "interactive"))
    expected_count = 4 if outcome["state"] == "APPLIED" else 3
    check(
        frappe.db.count(INVOICE, {"company": COMPANY}) == expected_count,
        "Unexpected invoice count after repair",
    )
    check(
        frappe.db.count(INVOICE, {"company": COMPANY, "docstatus": 0}) == expected_count,
        "Unexpected posting after repair",
    )
    print("PS_COMPLETE")
finally:
    frappe.destroy()
