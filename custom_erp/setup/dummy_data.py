import datetime
import random
import frappe

DUMMY_TAG = "[DUMMY-OWNER-TEST]"
PREFERRED_BRANCHES = ("POS - Ciwaringin", "POS - Merdeka", "POS - Dramaga", "POS - Sukahati")
CHANNELS = ("Dine In", "Takeaway", "GoFood", "GrabFood", "ShopeeFood")
SUFFIX_TO_CHANNEL = {"-GFD": "GoFood", "-GRB": "GrabFood", "-SHP": "ShopeeFood"}

# Channel share & invoice count per day (total 8 invoices/day across 4 branches)
DAILY_CHANNEL_PLAN = (
    ("GrabFood", 0.40, 2),
    ("ShopeeFood", 0.28, 2),
    ("GoFood", 0.22, 2),
    ("Takeaway", 0.07, 1),
    ("Dine In", 0.03, 1),
)


def _resolve_company():
    return (
        frappe.defaults.get_global_default("company")
        or frappe.db.get_value("Company", {}, "name")
    )


def _ensure_customer():
    cust = frappe.db.get_value("Customer", {"disabled": 0}, "name")
    if cust:
        return cust
    group = frappe.db.get_value("Customer Group", {}, "name") or "All Customer Groups"
    territory = frappe.db.get_value("Territory", {}, "name") or "All Territories"
    doc = frappe.get_doc({
        "doctype": "Customer",
        "customer_name": "Pelanggan Dummy Owner",
        "customer_type": "Individual",
        "customer_group": group,
        "territory": territory,
    })
    doc.insert(ignore_permissions=True)
    return doc.name


def _ensure_items():
    item_group = frappe.db.get_value("Item Group", {"is_group": 0}, "name") or "All Item Groups"
    uom = frappe.db.get_value("UOM", "Pcs", "name") or frappe.db.get_value("UOM", {}, "name") or "Nos"

    def _create_fallback(code, name, rate, base_code=""):
        if not frappe.db.exists("Item", code):
            frappe.get_doc({
                "doctype": "Item",
                "item_code": code,
                "item_name": name,
                "item_group": item_group,
                "stock_uom": uom,
                "is_stock_item": 0,
                "is_sales_item": 1,
                "standard_rate": rate,
                "custom_base_item_code": base_code,
            }).insert(ignore_permissions=True)
        return {
            "name": code,
            "item_name": name,
            "standard_rate": rate,
            "custom_base_item_code": base_code,
        }

    raw_base = frappe.get_all(
        "Item",
        filters={"disabled": 0, "is_sales_item": 1, "has_variants": 0, "name": ["not like", "%-GFD"]},
        fields=["name", "item_name", "standard_rate", "custom_base_item_code"],
        limit=25,
    )
    base_items = [
        it for it in raw_base
        if not any(it["name"].endswith(suf) for suf in SUFFIX_TO_CHANNEL)
    ][:8]
    if not base_items:
        base_items = [
            _create_fallback("DUMMY-AYAM-BAKAR", "Nasi Ayam Bakar", 28000),
            _create_fallback("DUMMY-ES-TEH", "Es Teh Manis", 8000),
        ]

    buckets = {"Dine In": base_items, "Takeaway": base_items}
    fallback_defs = {
        "-GFD": ("DUMMY-AYAM-BAKAR-GFD", "Nasi Ayam Bakar", 34000, "DUMMY-AYAM-BAKAR"),
        "-GRB": ("DUMMY-AYAM-BAKAR-GRB", "Nasi Ayam Bakar", 34000, "DUMMY-AYAM-BAKAR"),
        "-SHP": ("DUMMY-AYAM-BAKAR-SHP", "Nasi Ayam Bakar", 33000, "DUMMY-AYAM-BAKAR"),
    }
    for suf, ch in SUFFIX_TO_CHANNEL.items():
        found = frappe.get_all(
            "Item",
            filters={"disabled": 0, "is_sales_item": 1, "has_variants": 0, "name": ["like", f"%{suf}"]},
            fields=["name", "item_name", "standard_rate", "custom_base_item_code"],
            limit=8,
        )
        if not found:
            found = [_create_fallback(*fallback_defs[suf])]
        buckets[ch] = found

    return buckets


def _bucket_items_by_channel(items):
    if isinstance(items, dict):
        return items
    buckets = {ch: [] for ch in CHANNELS}
    for it in items:
        code = it["name"]
        matched = False
        for suf, ch in SUFFIX_TO_CHANNEL.items():
            if code.endswith(suf):
                buckets[ch].append(it)
                matched = True
                break
        if not matched:
            buckets["Dine In"].append(it)
            buckets["Takeaway"].append(it)

    fallback = buckets["Dine In"] or items
    for ch in CHANNELS:
        if not buckets[ch]:
            buckets[ch] = fallback
    return buckets


def _get_branches(company):
    profiles = frappe.get_all(
        "POS Profile",
        filters={"disabled": 0, "company": company},
        fields=["name", "warehouse"],
        order_by="name asc",
    )
    if not profiles:
        profiles = frappe.get_all(
            "POS Profile", filters={"disabled": 0}, fields=["name", "warehouse"], order_by="name asc"
        )
    preferred = [p for p in profiles if p["name"] in PREFERRED_BRANCHES]
    selected = preferred or profiles
    for p in selected:
        mop = frappe.db.get_value("POS Payment Method", {"parent": p["name"], "default": 1}, "mode_of_payment")
        if not mop:
            mop = frappe.db.get_value("POS Payment Method", {"parent": p["name"]}, "mode_of_payment")
        p["mode_of_payment"] = mop or frappe.db.get_value("Mode of Payment", {}, "name") or "Cash"
    return selected


def _build_dates(company):
    from erpnext.accounts.utils import get_fiscal_year

    today = datetime.date.today()
    start = datetime.date(2026, 1, 1)
    if start > today:
        start = today

    # Resolve active Fiscal Year bounds once instead of calling get_fiscal_year per day
    try:
        fy = get_fiscal_year(today.isoformat(), company=company, as_dict=True)
        fy_start = fy.year_start_date
        fy_end = fy.year_end_date
        if isinstance(fy_start, str):
            fy_start = datetime.date.fromisoformat(fy_start[:10])
        if isinstance(fy_end, str):
            fy_end = datetime.date.fromisoformat(fy_end[:10])
    except Exception:
        fy_start, fy_end = start, today

    cur = max(start, fy_start)
    end = min(today, fy_end)
    dates = []
    while cur <= end:
        dates.append(cur)
        cur += datetime.timedelta(days=1)
    return dates or [today]


def _pick_peak_time(rng):
    roll = rng.random()
    if roll < 0.40:
        hour = rng.randint(11, 13)
    elif roll < 0.80:
        hour = rng.randint(18, 20)
    else:
        hour = rng.randint(14, 16)
    return f"{hour:02d}:{rng.randint(0, 59):02d}:00"


def _build_invoice_items(rng, pool, target_amount):
    n_items = rng.randint(1, min(3, len(pool)))
    chosen = rng.sample(pool, n_items)
    per_item = target_amount / n_items
    items = []
    for i, it in enumerate(chosen):
        rate = float(it.get("standard_rate") or 25000) or 25000.0
        qty = max(3, min(15, round(per_item / rate)))
        items.append({
            "item_code": it["name"],
            "qty": qty,
            "rate": rate,
            "custom_item_note": "Pedas sedang" if i == 0 and rng.random() < 0.35 else "",
        })
    return items


def _ensure_pos_opening_entry(company, branch):
    existing = frappe.db.exists(
        "POS Opening Entry",
        {"pos_profile": branch["name"], "docstatus": 1, "status": "Open"},
    )
    if existing:
        return existing

    assigned_users = sorted(
        frappe.get_all("POS Profile User", filters={"parent": branch["name"]}, fields=["user", "default"]),
        key=lambda u: u.get("default") or 0,
        reverse=True,
    )
    cashier = None
    for u in assigned_users:
        if not frappe.db.exists("POS Opening Entry", {"user": u["user"], "docstatus": 1, "status": "Open"}):
            cashier = u["user"]
            break
    if not cashier:
        cashier = "Administrator"

    doc = frappe.get_doc({
        "doctype": "POS Opening Entry",
        "period_start_date": frappe.utils.now_datetime(),
        "company": company,
        "user": cashier,
        "pos_profile": branch["name"],
        "balance_details": [{"mode_of_payment": branch["mode_of_payment"], "opening_amount": 0}],
    })
    doc.insert(ignore_permissions=True)
    doc.submit()
    return doc.name


def _make_pos_invoice(
    company, customer, branch, items, posting_date, posting_time, channel, idx,
    submit=True, pos_doctype="POS Invoice", allowed_sources=None, discount=0.0
):
    platform_num = f"{channel[:2].upper()}-{1000 + idx}" if channel in ("GoFood", "GrabFood", "ShopeeFood") else ""
    order_source_val = (
        channel if (not allowed_sources or channel in allowed_sources)
        else ("Takeaway" if "Takeaway" in allowed_sources else allowed_sources[0])
    )

    payload = {
        "doctype": pos_doctype,
        "company": company,
        "customer": customer,
        "pos_profile": branch["name"],
        "set_warehouse": branch["warehouse"],
        "is_pos": 1,
        "update_stock": 0,
        "ignore_pricing_rule": 1,
        "set_posting_time": 1,
        "posting_date": posting_date.isoformat(),
        "posting_time": posting_time,
        "custom_order_source": order_source_val,
        "custom_number_platform": platform_num,
        "custom_pin_order": str((idx % 9) + 1),
        "custom_order_note": f"{DUMMY_TAG} {channel} @ {branch['name']}",
        "discount_amount": discount,
        "apply_discount_on": "Grand Total",
        "items": items,
    }
    if pos_doctype == "Sales Invoice":
        payload["due_date"] = posting_date.isoformat()

    doc = frappe.get_doc(payload)
    doc.insert(ignore_permissions=True)
    if submit:
        doc.append("payments", {
            "mode_of_payment": branch["mode_of_payment"],
            "amount": doc.grand_total,
        })
        doc.save(ignore_permissions=True)
        doc.submit()
    return doc


def _make_sales_invoice(company, customer, branch, item, posting_date, posting_time, idx, paid=True):
    rate = float(item.get("standard_rate") or 30000) or 30000.0
    doc = frappe.get_doc({
        "doctype": "Sales Invoice",
        "company": company,
        "customer": customer,
        "set_warehouse": branch["warehouse"],
        "is_pos": 0,
        "update_stock": 0,
        "ignore_pricing_rule": 1,
        "set_posting_time": 1,
        "posting_date": posting_date.isoformat(),
        "posting_time": posting_time,
        "due_date": posting_date.isoformat(),
        "custom_order_source": "Takeaway",
        "custom_delivery_method": "Dikirim",
        "custom_recipient_name": f"Budi Santoso {idx}",
        "custom_recipient_phone": "+62-81234567890",
        "custom_delivery_address": f"Jl. Merdeka No. {10 + idx}, Bogor",
        "custom_delivery_location": "-6.5971, 106.8060",
        "custom_delivery_time": "12:30:00",
        "custom_order_note": f"{DUMMY_TAG} Delivery Pre-order ({'Paid' if paid else 'Unpaid'})",
        "items": [{
            "item_code": item["name"],
            "qty": 2,
            "rate": rate,
            "custom_item_note": "Box terpisah",
        }],
    })
    doc.insert(ignore_permissions=True)
    doc.submit()

    if paid:
        try:
            from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry
            pe = get_payment_entry("Sales Invoice", doc.name)
            pe.posting_date = posting_date.isoformat()
            pe.reference_no = f"DUMMY-PE-{doc.name}"
            pe.reference_date = posting_date.isoformat()
            pe.insert(ignore_permissions=True)
            pe.submit()
        except Exception:
            pass
    return doc


def run(reset=False):
    """Generate idempotent 2026 full-year realistic dummy data for /owner dashboard testing."""
    if reset:
        cleanup()

    existing_pi = frappe.db.exists("POS Invoice", {"custom_order_note": ["like", f"%{DUMMY_TAG}%"]})
    existing_si = frappe.db.exists("Sales Invoice", {"custom_order_note": ["like", f"%{DUMMY_TAG}%"]})
    if existing_pi or existing_si:
        return {"status": "skipped", "reason": "Dummy data already exists. Pass reset=True to recreate."}

    company = _resolve_company()
    if not company:
        frappe.throw("No Company found.")
    branches = _get_branches(company)
    if not branches:
        frappe.throw("No active POS Profile found.")

    customer = _ensure_customer()
    buckets = _bucket_items_by_channel(_ensure_items())
    dates = _build_dates(company)

    pos_doctype = (
        "Sales Invoice"
        if (frappe.db.get_single_value("POS Settings", "invoice_type") or "") == "Sales Invoice"
        else "POS Invoice"
    )
    allowed_sources = [
        o.strip()
        for o in (frappe.get_meta(pos_doctype).get_field("custom_order_source").options or "").splitlines()
        if o.strip()
    ]
    for branch in branches:
        _ensure_pos_opening_entry(company, branch)

    rng = random.Random(2026)
    pos_submitted, pos_draft, sales_created = 0, 0, 0
    idx = 0

    recent_cutoff = dates[-1] - datetime.timedelta(days=34)
    for d_idx, dt in enumerate(dates):
        is_high = dt.weekday() in (4, 5, 6) or dt.day >= 25 or dt.day <= 5
        daily_target = rng.uniform(3_900_000, 5_600_000) if is_high else rng.uniform(3_000_000, 3_800_000)

        if dt >= recent_cutoff:
            day_plan = [
                ("GrabFood", 0.40, rng.randint(9, 11) if is_high else rng.randint(8, 10)),
                ("ShopeeFood", 0.28, rng.randint(6, 8)),
                ("GoFood", 0.22, rng.randint(4, 6)),
                ("Takeaway", 0.07, 2),
                ("Dine In", 0.03, rng.randint(1, 2)),
            ]
        else:
            day_plan = [
                ("GrabFood", 0.40, 2),
                ("ShopeeFood", 0.28, 1),
                ("GoFood", 0.22, 1),
                ("Takeaway", 0.07, 1),
                ("Dine In", 0.03, 1),
            ]

        for ch, share, count in day_plan:
            per_inv_target = (daily_target * share) / count
            for k in range(count):
                branch = branches[(d_idx + idx) % len(branches)]
                inv_items = _build_invoice_items(rng, buckets[ch], per_inv_target)
                discount = 2000.0 if (idx % 6 == 0) else 0.0
                _make_pos_invoice(
                    company, customer, branch, inv_items, dt, _pick_peak_time(rng), ch, idx,
                    submit=True, pos_doctype=pos_doctype, allowed_sources=allowed_sources, discount=discount,
                )
                pos_submitted += 1
                idx += 1
                if pos_submitted % 50 == 0:
                    frappe.db.commit()

    today_dt = dates[-1]
    yesterday_dt = dates[-2] if len(dates) > 1 else today_dt
    for b_idx, branch in enumerate(branches):
        # Draft POS Invoice on today for draft_qty & Draft status
        draft_item = buckets["Dine In"][0]
        _make_pos_invoice(
            company, customer, branch,
            [{"item_code": draft_item["name"], "qty": 2, "rate": float(draft_item.get("standard_rate") or 25000)}],
            today_dt, "14:15:00", "Dine In", idx,
            submit=False, pos_doctype=pos_doctype, allowed_sources=allowed_sources,
        )
        pos_draft += 1
        idx += 1

        # Submitted Sales Invoices (Paid & Unpaid) with delivery/recipient metadata
        _make_sales_invoice(company, customer, branch, buckets["Takeaway"][0], today_dt, "12:15:00", idx, paid=True)
        sales_created += 1
        idx += 1

        if b_idx % 2 == 0:
            _make_sales_invoice(company, customer, branch, buckets["Takeaway"][0], yesterday_dt, "17:30:00", idx, paid=False)
            sales_created += 1
            idx += 1

    frappe.db.commit()
    return {
        "status": "created",
        "date_range": f"{dates[0].isoformat()}..{dates[-1].isoformat()}",
        "days": len(dates),
        "branches": [b["name"] for b in branches],
        "pos_submitted": pos_submitted,
        "pos_draft": pos_draft,
        "sales_invoices": sales_created,
    }


def cleanup():
    """Cancel and delete all invoices tagged with [DUMMY-OWNER-TEST]."""
    deleted = {"POS Invoice": 0, "Sales Invoice": 0, "Payment Entry": 0}

    si_names = frappe.get_all(
        "Sales Invoice",
        filters={"custom_order_note": ["like", f"%{DUMMY_TAG}%"]},
        pluck="name",
    )
    if si_names:
        pe_names = frappe.get_all(
            "Payment Entry Reference",
            filters={"reference_doctype": "Sales Invoice", "reference_name": ["in", si_names]},
            pluck="parent",
        )
        for pe_name in set(pe_names):
            pe = frappe.get_doc("Payment Entry", pe_name)
            if pe.docstatus == 1:
                pe.cancel()
            frappe.delete_doc("Payment Entry", pe_name, force=True, ignore_permissions=True)
            deleted["Payment Entry"] += 1

    count = 0
    prev_in_test = getattr(frappe, "in_test", False)
    frappe.in_test = True
    try:
        for dt in ("POS Invoice", "Sales Invoice"):
            names = frappe.get_all(dt, filters={"custom_order_note": ["like", f"%{DUMMY_TAG}%"]}, pluck="name")
            for name in names:
                doc = frappe.get_doc(dt, name)
                if doc.docstatus == 1:
                    doc.cancel()
                frappe.delete_doc(dt, name, force=True, ignore_permissions=True)
                deleted[dt] += 1
                count += 1
                if count % 50 == 0:
                    frappe.db.commit()
    finally:
        frappe.in_test = prev_in_test

    frappe.db.commit()
    return {"status": "cleaned", "deleted": deleted}
