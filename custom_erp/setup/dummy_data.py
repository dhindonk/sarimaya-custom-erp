import datetime
import random
import frappe

DUMMY_TAG = "[DUMMY-OWNER-TEST]"
PREFERRED_BRANCHES = ("POS - Ciwaringin", "POS - Merdeka", "POS - Dramaga", "POS - Sukahati")
CHANNELS = ("Dine In", "Takeaway", "GoFood", "GrabFood", "ShopeeFood")
SUFFIX_TO_CHANNEL = {"-GFD": "GoFood", "-GRB": "GrabFood", "-SHP": "ShopeeFood"}

CHANNEL_PRICE_LIST = {
    "Dine In": "Standard Selling",
    "Takeaway": "Standard Selling",
    "GoFood": "GoFood",
    "GrabFood": "GrabFood",
    "ShopeeFood": "ShopeeFood",
}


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
    raw_items = frappe.get_all(
        "Item",
        filters={"disabled": 0, "is_sales_item": 1, "has_variants": 0, "item_group": ["not in", ["Bahan Baku"]]},
        fields=["name", "item_name", "standard_rate"],
        limit_page_length=60,
    )
    if not raw_items:
        item_group = frappe.db.get_value("Item Group", {"is_group": 0}, "name") or "All Item Groups"
        uom = frappe.db.get_value("UOM", "Pcs", "name") or frappe.db.get_value("UOM", {}, "name") or "Nos"
        for code, name, rate in (
            ("DUMMY-AYAM-BAKAR", "Nasi Ayam Bakar", 28000),
            ("DUMMY-ES-TEH", "Es Teh Manis", 8000),
        ):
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
                }).insert(ignore_permissions=True)
            raw_items.append({"name": code, "item_name": name, "standard_rate": rate})

    price_rows = frappe.get_all(
        "Item Price",
        filters={"selling": 1},
        fields=["item_code", "price_list", "price_list_rate"],
        limit_page_length=1000,
    )
    price_map = {}
    for pr in price_rows:
        if pr["price_list_rate"]:
            price_map[(pr["item_code"], pr["price_list"])] = float(pr["price_list_rate"])

    buckets = {}
    for ch, pl in CHANNEL_PRICE_LIST.items():
        pool = []
        for it in raw_items:
            rate = (
                price_map.get((it["name"], pl))
                or price_map.get((it["name"], "Standard Selling"))
                or float(it.get("standard_rate") or 0)
                or 25000.0
            )
            pool.append({"name": it["name"], "item_name": it["item_name"], "rate": rate})
        buckets[ch] = pool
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
    if roll < 0.10:
        hour = rng.randint(9, 10)
    elif roll < 0.48:
        hour = rng.randint(11, 13)
    elif roll < 0.62:
        hour = rng.randint(14, 16)
    elif roll < 0.94:
        hour = rng.randint(17, 20)
    else:
        hour = 21
    return f"{hour:02d}:{rng.randint(0, 59):02d}:00"


def _build_invoice_items(rng, pool, target_amount):
    n_items = rng.randint(1, min(3, len(pool)))
    chosen = rng.sample(pool, n_items)
    per_item = target_amount / n_items
    items = []
    for i, it in enumerate(chosen):
        rate = float(it.get("rate") or it.get("standard_rate") or 25000) or 25000.0
        qty = max(1, min(12, round(per_item / rate)))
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


def _pick_mode_of_payment(channel, fallback_mop, existing_mops, rng):
    if channel in ("GrabFood", "ShopeeFood", "GoFood") and channel in existing_mops:
        return channel
    weighted = [("Cash", 0.55), ("QRIS", 0.30), ("BCA", 0.10), ("BSI", 0.05)]
    avail = [(m, w) for m, w in weighted if m in existing_mops]
    if not avail:
        return fallback_mop
    total_w = sum(w for _, w in avail)
    roll = rng.random() * total_w
    acc = 0.0
    for m, w in avail:
        acc += w
        if roll <= acc:
            return m
    return avail[0][0]


def _make_pos_invoice(
    company, customer, branch, items, posting_date, posting_time, channel, idx,
    submit=True, pos_doctype="POS Invoice", allowed_sources=None, discount=0.0, mode_of_payment=None
):
    mop = mode_of_payment or branch["mode_of_payment"]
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
        "selling_price_list": CHANNEL_PRICE_LIST.get(channel, "Standard Selling"),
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
    else:
        payload["payments"] = [{"mode_of_payment": mop, "amount": 0}]

    doc = frappe.get_doc(payload)
    doc.insert(ignore_permissions=True)
    if submit:
        if doc.payments:
            doc.payments[0].mode_of_payment = mop
            doc.payments[0].amount = doc.grand_total
        else:
            doc.append("payments", {
                "mode_of_payment": mop,
                "amount": doc.grand_total,
            })
        doc.save(ignore_permissions=True)
        doc.submit()
    return doc


def _make_sales_invoice(company, customer, branch, item, posting_date, posting_time, idx, paid=True):
    rate = float(item.get("rate") or item.get("standard_rate") or 30000) or 30000.0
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
    existing_mops = set(frappe.get_all("Mode of Payment", pluck="name"))
    pos_submitted, pos_draft, sales_created = 0, 0, 0
    idx = 0

    recent_cutoff = dates[-1] - datetime.timedelta(days=34)
    today_dt = dates[-1]
    for d_idx, dt in enumerate(dates):
        is_high = dt.weekday() in (4, 5, 6) or dt.day >= 25 or dt.day <= 5
        daily_target = rng.uniform(4_200_000, 6_000_000) if is_high else rng.uniform(3_000_000, 4_400_000)

        if dt == today_dt:
            weights = {"GrabFood": 0.48, "ShopeeFood": 0.24, "GoFood": 0.18, "Takeaway": 0.06, "Dine In": 0.04}
        else:
            raw_w = {
                "GrabFood": rng.uniform(0.28, 0.46),
                "ShopeeFood": rng.uniform(0.20, 0.36),
                "GoFood": rng.uniform(0.16, 0.32),
                "Takeaway": rng.uniform(0.05, 0.12),
                "Dine In": rng.uniform(0.02, 0.08),
            }
            w_sum = sum(raw_w.values())
            weights = {k: v / w_sum for k, v in raw_w.items()}

        total_day_inv = rng.randint(21, 28) if dt >= recent_cutoff else rng.randint(7, 9)
        day_plan = []
        allocated = 0
        for ch in ("GrabFood", "ShopeeFood", "GoFood", "Takeaway"):
            cnt = max(1, round(total_day_inv * weights[ch]))
            allocated += cnt
            day_plan.append((ch, weights[ch], cnt))
        day_plan.append(("Dine In", weights["Dine In"], max(1, total_day_inv - allocated)))

        for ch, share, count in day_plan:
            per_inv_target = (daily_target * share) / count
            for k in range(count):
                branch = branches[(d_idx + idx) % len(branches)]
                inv_items = _build_invoice_items(rng, buckets[ch], per_inv_target)
                discount = 2000.0 if (idx % 6 == 0) else 0.0
                _make_pos_invoice(
                    company, customer, branch, inv_items, dt, _pick_peak_time(rng), ch, idx,
                    submit=True, pos_doctype=pos_doctype, allowed_sources=allowed_sources, discount=discount,
                    mode_of_payment=_pick_mode_of_payment(ch, branch["mode_of_payment"], existing_mops, rng),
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


def fix_payment_methods():
    """Update existing [DUMMY-OWNER-TEST] payment rows so mode_of_payment matches channel."""
    existing_mops = set(frappe.get_all("Mode of Payment", pluck="name"))
    if not existing_mops:
        return {"status": "skipped", "reason": "No Mode of Payment found."}

    rows = frappe.db.sql(
        """
        SELECT sip.name AS pay_name,
               sip.mode_of_payment,
               COALESCE(NULLIF(pi.custom_order_source, ''), 'Dine In') AS channel
        FROM `tabSales Invoice Payment` sip
        INNER JOIN `tabPOS Invoice` pi ON pi.name = sip.parent AND sip.parenttype = 'POS Invoice'
        WHERE pi.custom_order_note LIKE %s
        UNION ALL
        SELECT sip.name AS pay_name,
               sip.mode_of_payment,
               COALESCE(NULLIF(si.custom_order_source, ''), 'Takeaway') AS channel
        FROM `tabSales Invoice Payment` sip
        INNER JOIN `tabSales Invoice` si ON si.name = sip.parent AND sip.parenttype = 'Sales Invoice'
        WHERE si.custom_order_note LIKE %s
        """,
        (f"%{DUMMY_TAG}%", f"%{DUMMY_TAG}%"),
        as_dict=True,
    )

    rng = random.Random(202604)
    updated = 0
    for i, r in enumerate(rows, 1):
        new_mop = _pick_mode_of_payment(r["channel"], r["mode_of_payment"] or "Cash", existing_mops, rng)
        if new_mop and new_mop != r["mode_of_payment"]:
            frappe.db.sql(
                "UPDATE `tabSales Invoice Payment` SET mode_of_payment = %s WHERE name = %s",
                (new_mop, r["pay_name"]),
            )
            updated += 1
            if updated % 200 == 0:
                frappe.db.commit()

    frappe.db.commit()
    return {"status": "updated", "checked": len(rows), "updated": updated}


def seed_stock_and_preorders():
    """Idempotently seed Stock Entries (Material Receipt/Issue) and upcoming Sales Order Pre-Orders."""
    company = _resolve_company()
    if not company:
        frappe.throw("No Company found.")
    branches = _get_branches(company)
    if not branches:
        frappe.throw("No active POS Profile found.")

    today = datetime.date.today()
    rng = random.Random(202605)
    result = {"stock_entries": 0, "sales_orders": 0}

    # (a) Stock Entries on stock items (prioritize Bahan Baku / Raw Material)
    if not frappe.db.exists("Stock Entry", {"remarks": ["like", f"%{DUMMY_TAG}%"]}):
        stock_items = frappe.db.sql(
            """
            SELECT name, item_name, stock_uom, valuation_rate, standard_rate
            FROM `tabItem`
            WHERE disabled = 0 AND is_stock_item = 1 AND has_variants = 0
            ORDER BY CASE
                WHEN item_group LIKE '%Bahan%' OR item_group LIKE '%Raw%' THEN 0
                ELSE 1
            END, name ASC
            LIMIT 12
            """,
            as_dict=True,
        )
        if stock_items:
            for b_idx, branch in enumerate(branches):
                wh = branch.get("warehouse")
                if not wh:
                    continue
                chosen = stock_items[: min(6, len(stock_items))]
                receipt_items = []
                issue_items = []
                for it in chosen:
                    rate = float(it.get("valuation_rate") or it.get("standard_rate") or 15000) or 15000.0
                    in_qty = rng.randint(25, 50)
                    out_qty = rng.randint(5, 15)
                    receipt_items.append({
                        "item_code": it["name"],
                        "t_warehouse": wh,
                        "qty": in_qty,
                        "basic_rate": rate,
                        "allow_zero_valuation_rate": 1,
                    })
                    issue_items.append({
                        "item_code": it["name"],
                        "s_warehouse": wh,
                        "qty": out_qty,
                        "allow_zero_valuation_rate": 1,
                    })

                se_in = frappe.get_doc({
                    "doctype": "Stock Entry",
                    "stock_entry_type": "Material Receipt",
                    "company": company,
                    "set_posting_time": 1,
                    "posting_date": (today - datetime.timedelta(days=2)).isoformat(),
                    "posting_time": "08:30:00",
                    "remarks": f"{DUMMY_TAG} Stok Masuk {branch['name']}",
                    "items": receipt_items,
                })
                se_in.insert(ignore_permissions=True)
                se_in.submit()
                result["stock_entries"] += 1

                se_out = frappe.get_doc({
                    "doctype": "Stock Entry",
                    "stock_entry_type": "Material Issue",
                    "company": company,
                    "set_posting_time": 1,
                    "posting_date": (today - datetime.timedelta(days=1)).isoformat(),
                    "posting_time": "17:00:00",
                    "remarks": f"{DUMMY_TAG} Stok Keluar {branch['name']}",
                    "items": issue_items,
                })
                se_out.insert(ignore_permissions=True)
                se_out.submit()
                result["stock_entries"] += 1

    # (b) 12 Upcoming Sales Order Pre-Orders across branches (tomorrow .. +7 days)
    if not frappe.db.exists("Sales Order", {"custom_order_note": ["like", f"%{DUMMY_TAG}%"]}):
        customer = _ensure_customer()
        buckets = _bucket_items_by_channel(_ensure_items())
        menu_pool = buckets["Takeaway"] or buckets["Dine In"]
        recipients = (
            "Ibu Rina Wulandari", "Pak Hendra Wijaya", "PT Maju Bersama", "Ibu Sari Dewi",
            "Kantor Kelurahan Bogor", "Pak Agus Pratama", "Ibu Maya Putri", "CV Berkah Mandiri",
            "Pak Dedi Kurniawan", "Ibu Nita Anggraini", "Klinik Sehat Sentosa", "Pak Bambang S.",
        )
        delivery_times = ("09:00:00", "11:00:00", "12:00:00", "15:00:00", "17:30:00")

        for i in range(12):
            branch = branches[i % len(branches)]
            deliv_date = today + datetime.timedelta(days=(i % 7) + 1)
            n_items = rng.randint(2, min(3, len(menu_pool)))
            chosen = rng.sample(menu_pool, n_items)
            so_items = [
                {
                    "item_code": it["name"],
                    "delivery_date": deliv_date.isoformat(),
                    "warehouse": branch["warehouse"],
                    "qty": rng.randint(3, 10),
                    "rate": float(it.get("standard_rate") or 28000) or 28000.0,
                    "custom_item_note": "Kemasan box rapi" if j == 0 else "",
                }
                for j, it in enumerate(chosen)
            ]
            so = frappe.get_doc({
                "doctype": "Sales Order",
                "company": company,
                "customer": customer,
                "transaction_date": today.isoformat(),
                "delivery_date": deliv_date.isoformat(),
                "set_warehouse": branch["warehouse"],
                "ignore_pricing_rule": 1,
                "custom_order_source": "Takeaway",
                "custom_delivery_method": "Dikirim" if i % 3 != 0 else "Diambil",
                "custom_recipient_name": recipients[i % len(recipients)],
                "custom_recipient_phone": f"+62-812{10000000 + i * 12345}",
                "custom_delivery_address": f"Jl. Pajajaran No. {20 + i}, Bogor",
                "custom_delivery_time": delivery_times[i % len(delivery_times)],
                "custom_order_note": f"{DUMMY_TAG} Pre-Order #{i + 1} @ {branch['name']}",
                "items": so_items,
            })
            so.insert(ignore_permissions=True)
            so.submit()
            result["sales_orders"] += 1

    frappe.db.commit()
    return {"status": "ok", **result}


def seed_today_stock(target_date=None):
    """Create today's Stock Entries (Material Receipt + Material Issue) for all stock items across branches."""
    company = _resolve_company()
    if not company:
        return {"status": "skipped", "reason": "No Company found."}
    branches = _get_branches(company)
    today_str = str(target_date or datetime.date.today().isoformat())
    stock_items = frappe.get_all(
        "Item",
        filters={"disabled": 0, "is_stock_item": 1, "has_variants": 0},
        fields=["name", "standard_rate", "valuation_rate"],
        limit_page_length=40,
    )
    if not stock_items:
        return {"status": "skipped", "reason": "No stock items found."}

    rng = random.Random(20261226)
    created = 0
    for branch in branches:
        wh = branch.get("warehouse")
        if not wh:
            continue
        tag = f"[DUMMY-TODAY-STOCK:{today_str}] {branch['name']}"
        if frappe.db.exists("Stock Entry", {"posting_date": today_str, "remarks": ["like", f"%{tag}%"], "docstatus": 1}):
            continue

        receipt_items = []
        issue_items = []
        for it in stock_items:
            rate = float(it.get("valuation_rate") or it.get("standard_rate") or 15000) or 15000.0
            in_qty = rng.randint(30, 60)
            out_qty = rng.randint(5, 18)
            receipt_items.append({
                "item_code": it["name"],
                "t_warehouse": wh,
                "qty": in_qty,
                "basic_rate": rate,
                "allow_zero_valuation_rate": 1,
            })
            issue_items.append({
                "item_code": it["name"],
                "s_warehouse": wh,
                "qty": out_qty,
                "allow_zero_valuation_rate": 1,
            })

        se_in = frappe.get_doc({
            "doctype": "Stock Entry",
            "stock_entry_type": "Material Receipt",
            "company": company,
            "set_posting_time": 1,
            "posting_date": today_str,
            "posting_time": "08:30:00",
            "remarks": f"{DUMMY_TAG} {tag} Stok Masuk",
            "items": receipt_items,
        })
        se_in.insert(ignore_permissions=True)
        se_in.submit()
        created += 1

        se_out = frappe.get_doc({
            "doctype": "Stock Entry",
            "stock_entry_type": "Material Issue",
            "company": company,
            "set_posting_time": 1,
            "posting_date": today_str,
            "posting_time": "11:00:00",
            "remarks": f"{DUMMY_TAG} {tag} Stok Keluar",
            "items": issue_items,
        })
        se_out.insert(ignore_permissions=True)
        se_out.submit()
        created += 1

    frappe.db.commit()
    return {"status": "ok", "posting_date": today_str, "items": len(stock_items), "stock_entries": created}


def cleanup():
    """Cancel and delete all invoices, pre-orders, and stock entries tagged with [DUMMY-OWNER-TEST]."""
    deleted = {"POS Invoice": 0, "Sales Invoice": 0, "Payment Entry": 0, "Sales Order": 0, "Stock Entry": 0}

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
        for dt, field in (
            ("POS Invoice", "custom_order_note"),
            ("Sales Invoice", "custom_order_note"),
            ("Sales Order", "custom_order_note"),
            ("Stock Entry", "remarks"),
        ):
            names = frappe.get_all(dt, filters={field: ["like", f"%{DUMMY_TAG}%"]}, pluck="name")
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


def seed_branch_range(
    branch_name="POS - Ciwaringin",
    from_date="2026-12-01",
    to_date="2026-12-26",
    max_daily_total=6_000_000,
    reset=False,
):
    """Seed POS Invoices, Sales Orders, and Sales Invoices for one branch across a date range."""
    if reset:
        cleanup()

    company = _resolve_company()
    if not company:
        frappe.throw("No Company found.")

    branches = [b for b in _get_branches(company) if b["name"] == branch_name]
    if not branches:
        frappe.throw(f"POS Profile {branch_name} not found.")
    branch = branches[0]

    start_dt = datetime.date.fromisoformat(str(from_date)[:10])
    end_dt = datetime.date.fromisoformat(str(to_date)[:10])
    if start_dt > end_dt:
        frappe.throw("from_date must be <= to_date.")

    existing = frappe.db.exists(
        "POS Invoice",
        {
            "pos_profile": branch["name"],
            "posting_date": ["between", [start_dt.isoformat(), end_dt.isoformat()]],
            "custom_order_note": ["like", f"%{DUMMY_TAG}%"],
        },
    )
    if existing:
        return {"status": "skipped", "reason": f"Dummy data for {branch['name']} in {start_dt}..{end_dt} already exists."}

    customer = _ensure_customer()
    buckets = _bucket_items_by_channel(_ensure_items())
    _ensure_pos_opening_entry(company, branch)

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
    existing_mops = set(frappe.get_all("Mode of Payment", pluck="name"))
    rng = random.Random(202612)

    dates = []
    cur = start_dt
    while cur <= end_dt:
        dates.append(cur)
        cur += datetime.timedelta(days=1)

    max_cap = float(max_daily_total or 6_000_000)
    pos_submitted, pos_draft, sales_orders, sales_invoices = 0, 0, 0, 0
    idx = 0

    for d_idx, dt in enumerate(dates):
        is_high = dt.weekday() in (4, 5, 6) or dt.day >= 25 or dt.day <= 5
        daily_target = rng.uniform(max_cap * 0.70, max_cap * 0.92) if is_high else rng.uniform(max_cap * 0.50, max_cap * 0.74)

        raw_w = {
            "GrabFood": rng.uniform(0.28, 0.44),
            "ShopeeFood": rng.uniform(0.20, 0.34),
            "GoFood": rng.uniform(0.16, 0.30),
            "Takeaway": rng.uniform(0.06, 0.14),
            "Dine In": rng.uniform(0.04, 0.10),
        }
        w_sum = sum(raw_w.values())
        weights = {k: v / w_sum for k, v in raw_w.items()}

        total_day_inv = rng.randint(18, 26)
        day_plan = []
        allocated = 0
        for ch in ("GrabFood", "ShopeeFood", "GoFood", "Takeaway"):
            cnt = max(1, round(total_day_inv * weights[ch]))
            allocated += cnt
            day_plan.append((ch, weights[ch], cnt))
        day_plan.append(("Dine In", weights["Dine In"], max(1, total_day_inv - allocated)))

        day_running_total = 0.0
        for ch, share, count in day_plan:
            per_inv_target = (daily_target * share) / count
            for _ in range(count):
                if day_running_total >= max_cap * 0.95:
                    break
                inv_items = _build_invoice_items(rng, buckets[ch], per_inv_target)
                est_total = sum(float(x["qty"]) * float(x["rate"]) for x in inv_items)
                if day_running_total + est_total > max_cap:
                    continue
                discount = 2000.0 if (idx % 6 == 0 and est_total > 30000) else 0.0
                doc = _make_pos_invoice(
                    company, customer, branch, inv_items, dt, _pick_peak_time(rng), ch, idx,
                    submit=True, pos_doctype=pos_doctype, allowed_sources=allowed_sources, discount=discount,
                    mode_of_payment=_pick_mode_of_payment(ch, branch["mode_of_payment"], existing_mops, rng),
                )
                day_running_total += float(doc.grand_total or 0)
                pos_submitted += 1
                idx += 1
                if pos_submitted % 50 == 0:
                    frappe.db.commit()

    # 1 Draft POS Invoice on end_dt
    draft_item = buckets["Dine In"][0]
    _make_pos_invoice(
        company, customer, branch,
        [{"item_code": draft_item["name"], "qty": 2, "rate": float(draft_item.get("rate") or 25000)}],
        end_dt, "14:15:00", "Dine In", idx,
        submit=False, pos_doctype=pos_doctype, allowed_sources=allowed_sources,
    )
    pos_draft += 1
    idx += 1

    # Sales Orders (10 pre-orders across the range + 2 upcoming)
    menu_pool = buckets["Takeaway"] or buckets["Dine In"]
    recipients = (
        "Ibu Rina Wulandari", "Pak Hendra Wijaya", "PT Maju Bersama", "Ibu Sari Dewi",
        "Kantor Kelurahan Ciwaringin", "Pak Agus Pratama", "Ibu Maya Putri", "CV Berkah Mandiri",
        "Pak Dedi Kurniawan", "Ibu Nita Anggraini", "Klinik Sehat Sentosa", "Pak Bambang S.",
    )
    for i in range(12):
        tx_dt = dates[min(len(dates) - 1, (i * 2) % len(dates))]
        deliv_dt = tx_dt + datetime.timedelta(days=1) if i < 10 else end_dt + datetime.timedelta(days=(i - 9))
        chosen = rng.sample(menu_pool, rng.randint(1, min(3, len(menu_pool))))
        so_items = [
            {
                "item_code": it["name"],
                "delivery_date": deliv_dt.isoformat(),
                "warehouse": branch["warehouse"],
                "qty": rng.randint(2, 6),
                "rate": float(it.get("rate") or 28000) or 28000.0,
                "custom_item_note": "Kemasan box rapi" if j == 0 else "",
            }
            for j, it in enumerate(chosen)
        ]
        so = frappe.get_doc({
            "doctype": "Sales Order",
            "company": company,
            "customer": customer,
            "transaction_date": tx_dt.isoformat(),
            "delivery_date": deliv_dt.isoformat(),
            "set_warehouse": branch["warehouse"],
            "ignore_pricing_rule": 1,
            "custom_order_source": "Takeaway",
            "custom_delivery_method": "Dikirim" if i % 3 != 0 else "Diambil",
            "custom_recipient_name": recipients[i % len(recipients)],
            "custom_recipient_phone": f"+62-812{10000000 + i * 12345}",
            "custom_delivery_address": f"Jl. Ciwaringin No. {10 + i}, Bogor",
            "custom_delivery_time": "12:00:00",
            "custom_order_note": f"{DUMMY_TAG} Pre-Order #{i + 1} @ {branch['name']}",
            "items": so_items,
        })
        so.insert(ignore_permissions=True)
        so.submit()
        sales_orders += 1

    # Sales Invoices (8 delivery invoices across the range: 6 Paid + 2 Unpaid)
    for i in range(8):
        si_dt = dates[min(len(dates) - 1, (i * 3 + 1) % len(dates))]
        it = menu_pool[i % len(menu_pool)]
        _make_sales_invoice(company, customer, branch, it, si_dt, "12:30:00", idx + i, paid=(i < 6))
        sales_invoices += 1

    frappe.db.commit()
    return {
        "status": "created",
        "branch": branch["name"],
        "warehouse": branch["warehouse"],
        "date_range": f"{start_dt.isoformat()}..{end_dt.isoformat()}",
        "days": len(dates),
        "pos_submitted": pos_submitted,
        "pos_draft": pos_draft,
        "sales_orders": sales_orders,
        "sales_invoices": sales_invoices,
    }
