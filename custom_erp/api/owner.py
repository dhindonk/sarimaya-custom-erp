import calendar
import datetime

import frappe
from frappe.utils import flt

CHANNEL_SUFFIXES = {
    "GoFood": "-GFD",
    "GrabFood": "-GRB",
    "ShopeeFood": "-SHP",
}
VALID_CHANNELS = ("Dine In", "Takeaway", "GoFood", "GrabFood", "ShopeeFood")
DAY_NAMES_ID = ("Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu")
MONTH_NAMES_ID = ("", "Jan", "Feb", "Mar", "Apr", "Mei", "Jun", "Jul", "Agu", "Sep", "Okt", "Nov", "Des")


# ========================================
# ACCESS CONTROL
# ========================================

def is_owner_authorized(user=None):
    user = user or frappe.session.user
    if not user or user == "Guest":
        return False
    if user == "Administrator":
        return True
    if "System Manager" in frappe.get_roles(user):
        return True
    return frappe.db.get_value("User", user, "role_profile_name") == "Owner"


def require_owner_access():
    if not is_owner_authorized():
        frappe.throw("Akses ditolak. Hanya Owner atau System Manager yang diizinkan.", frappe.PermissionError)


# ========================================
# PURE HELPERS (unit-testable)
# ========================================

def _parse_date(val, fallback=None):
    if isinstance(val, datetime.date) and not isinstance(val, datetime.datetime):
        return val
    if val:
        return datetime.date.fromisoformat(str(val)[:10])
    return fallback or datetime.date.today()


def _prev_month_year(year, month):
    return (year - 1, 12) if month == 1 else (year, month - 1)


def resolve_date_ranges(filter_type="daily", date=None, year=None, month=None, from_date=None, to_date=None):
    """Return (start_date, end_date, prev_start, prev_end) as YYYY-MM-DD strings."""
    base = _parse_date(date)
    ft = filter_type or "daily"

    if ft == "daily":
        start, end = base, base
        prev_start = prev_end = base - datetime.timedelta(days=1)

    elif ft == "yesterday":
        start = end = base - datetime.timedelta(days=1)
        prev_start = prev_end = start - datetime.timedelta(days=1)

    elif ft == "weekly":
        end = base
        start = base - datetime.timedelta(days=6)
        prev_end = start - datetime.timedelta(days=1)
        prev_start = prev_end - datetime.timedelta(days=6)

    elif ft == "tanggal1_15":
        y = int(year) if year else base.year
        m = int(month) if month else base.month
        start = datetime.date(y, m, 1)
        end = datetime.date(y, m, 15)
        py, pm = _prev_month_year(y, m)
        prev_start = datetime.date(py, pm, 16)
        prev_end = datetime.date(py, pm, calendar.monthrange(py, pm)[1])

    elif ft == "tanggal16_end":
        y = int(year) if year else base.year
        m = int(month) if month else base.month
        last_day = calendar.monthrange(y, m)[1]
        start = datetime.date(y, m, 16)
        end = datetime.date(y, m, last_day)
        prev_start = datetime.date(y, m, 1)
        prev_end = datetime.date(y, m, 15)

    elif ft == "monthly":
        y = int(year) if year else base.year
        m = int(month) if month else base.month
        start = datetime.date(y, m, 1)
        end = datetime.date(y, m, calendar.monthrange(y, m)[1])
        py, pm = _prev_month_year(y, m)
        prev_start = datetime.date(py, pm, 1)
        prev_end = datetime.date(py, pm, calendar.monthrange(py, pm)[1])

    elif ft == "yearly":
        y = int(year) if year else base.year
        start = datetime.date(y, 1, 1)
        end = datetime.date(y, 12, 31)
        prev_start = datetime.date(y - 1, 1, 1)
        prev_end = datetime.date(y - 1, 12, 31)

    elif ft == "range" and from_date and to_date:
        start = _parse_date(from_date)
        end = _parse_date(to_date)
        if start > end:
            start, end = end, start
        span = (end - start).days + 1
        prev_end = start - datetime.timedelta(days=1)
        prev_start = prev_end - datetime.timedelta(days=span - 1)

    else:
        start, end = base, base
        prev_start = prev_end = base - datetime.timedelta(days=1)

    return start.isoformat(), end.isoformat(), prev_start.isoformat(), prev_end.isoformat()


def strip_channel_suffix(item_code):
    if not item_code:
        return ""
    for suffix in CHANNEL_SUFFIXES.values():
        if item_code.endswith(suffix):
            return item_code[: -len(suffix)]
    return item_code


def detect_channel(item_code="", custom_order_source="", default_channel="Dine In"):
    if item_code:
        for ch, suffix in CHANNEL_SUFFIXES.items():
            if item_code.endswith(suffix):
                return ch
    if custom_order_source:
        return custom_order_source
    return default_channel


def _get_filter_params():
    fd = frappe.form_dict
    filter_type = fd.get("filter_type") or "daily"
    date = fd.get("date") or frappe.utils.today()
    year = fd.get("year")
    month = fd.get("month")
    from_date = fd.get("from_date")
    to_date = fd.get("to_date")
    branch_filter = fd.get("branch_filter") or "all"
    order_source_filter = fd.get("order_source_filter") or "all"
    start_date, end_date, prev_start, prev_end = resolve_date_ranges(
        filter_type, date, year, month, from_date, to_date
    )
    return {
        "filter_type": filter_type,
        "date": date,
        "year": year,
        "month": month,
        "from_date": from_date,
        "to_date": to_date,
        "branch_filter": branch_filter,
        "order_source_filter": order_source_filter,
        "start_date": start_date,
        "end_date": end_date,
        "prev_start": prev_start,
        "prev_end": prev_end,
    }


def _resolve_branch(branch_filter):
    if not branch_filter or branch_filter == "all":
        return None, None
    data = frappe.db.get_value("POS Profile", branch_filter, ["name", "warehouse"], as_dict=True)
    if not data:
        data = frappe.db.get_value("POS Profile", {"warehouse": branch_filter}, ["name", "warehouse"], as_dict=True)
    if not data:
        return None, None
    return data.name, data.warehouse


def _inv_channel_expr(alias, is_pos_invoice=True):
    item_tbl = "`tabPOS Invoice Item`" if is_pos_invoice else "`tabSales Invoice Item`"
    default_ch = "Dine In" if is_pos_invoice else "Takeaway"
    return (
        f"CASE "
        f"WHEN {alias}.custom_order_source IN ('GoFood', 'GrabFood', 'ShopeeFood') THEN {alias}.custom_order_source "
        f"WHEN {alias}.selling_price_list IN ('GoFood', 'GrabFood', 'ShopeeFood') THEN {alias}.selling_price_list "
        f"WHEN EXISTS (SELECT 1 FROM {item_tbl} ci WHERE ci.parent = {alias}.name AND ci.item_code LIKE '%%-GFD') THEN 'GoFood' "
        f"WHEN EXISTS (SELECT 1 FROM {item_tbl} ci WHERE ci.parent = {alias}.name AND ci.item_code LIKE '%%-GRB') THEN 'GrabFood' "
        f"WHEN EXISTS (SELECT 1 FROM {item_tbl} ci WHERE ci.parent = {alias}.name AND ci.item_code LIKE '%%-SHP') THEN 'ShopeeFood' "
        f"ELSE COALESCE(NULLIF({alias}.custom_order_source, ''), '{default_ch}') "
        f"END"
    )


def _build_inv_filters(pos_profile, warehouse, order_source_filter, alias, is_pos_invoice=True):
    """Return (sql_clause, params_list) for invoice-level queries."""
    clauses = []
    params = []
    if pos_profile:
        if is_pos_invoice:
            clauses.append(f"AND {alias}.pos_profile = %s")
            params.append(pos_profile)
        elif warehouse:
            clauses.append(f"AND ({alias}.pos_profile = %s OR {alias}.set_warehouse = %s)")
            params.extend([pos_profile, warehouse])
        else:
            clauses.append(f"AND {alias}.pos_profile = %s")
            params.append(pos_profile)
    if order_source_filter in VALID_CHANNELS:
        ch_expr = _inv_channel_expr(alias, is_pos_invoice)
        clauses.append(f"AND ({ch_expr}) = %s")
        params.append(order_source_filter)
    return (" " + " ".join(clauses)) if clauses else "", params


def _build_item_channel_expr(item_alias, inv_alias, default_ch):
    return (
        f"CASE "
        f"WHEN {inv_alias}.custom_order_source IN ('GoFood', 'GrabFood', 'ShopeeFood') THEN {inv_alias}.custom_order_source "
        f"WHEN {inv_alias}.selling_price_list IN ('GoFood', 'GrabFood', 'ShopeeFood') THEN {inv_alias}.selling_price_list "
        f"WHEN {item_alias}.item_code LIKE '%%-GFD' THEN 'GoFood' "
        f"WHEN {item_alias}.item_code LIKE '%%-GRB' THEN 'GrabFood' "
        f"WHEN {item_alias}.item_code LIKE '%%-SHP' THEN 'ShopeeFood' "
        f"ELSE COALESCE(NULLIF({inv_alias}.custom_order_source, ''), '{default_ch}') "
        f"END"
    )


def _build_item_filters(pos_profile, warehouse, order_source_filter, item_alias, inv_alias, is_pos_invoice=True):
    clauses = []
    params = []
    if pos_profile:
        if is_pos_invoice:
            clauses.append(f"AND {inv_alias}.pos_profile = %s")
            params.append(pos_profile)
        elif warehouse:
            clauses.append(f"AND ({inv_alias}.pos_profile = %s OR {inv_alias}.set_warehouse = %s)")
            params.extend([pos_profile, warehouse])
        else:
            clauses.append(f"AND {inv_alias}.pos_profile = %s")
            params.append(pos_profile)
    if order_source_filter in VALID_CHANNELS:
        default_ch = "Dine In" if is_pos_invoice else "Takeaway"
        ch_expr = _build_item_channel_expr(item_alias, inv_alias, default_ch)
        clauses.append(f"AND ({ch_expr}) = %s")
        params.append(order_source_filter)
    return (" " + " ".join(clauses)) if clauses else "", params


def _query_period_sales(start_date, end_date, pos_profile, warehouse, order_source_filter):
    pi_cl, pi_p = _build_inv_filters(pos_profile, warehouse, order_source_filter, "pi", True)
    si_cl, si_p = _build_inv_filters(pos_profile, warehouse, order_source_filter, "si", False)

    row = frappe.db.sql(f"""
        SELECT IFNULL(SUM(grand_total), 0) AS total_sales, COUNT(name) AS total_transaction
        FROM (
            SELECT pi.name, pi.grand_total
            FROM `tabPOS Invoice` pi
            WHERE pi.posting_date BETWEEN %s AND %s AND pi.docstatus = 1{pi_cl}
            UNION ALL
            SELECT si.name, si.grand_total
            FROM `tabSales Invoice` si
            WHERE si.posting_date BETWEEN %s AND %s AND si.docstatus = 1 AND IFNULL(si.is_consolidated, 0) = 0{si_cl}
        ) t
    """, [start_date, end_date] + pi_p + [start_date, end_date] + si_p, as_dict=True)[0]
    return flt(row["total_sales"]), int(row["total_transaction"] or 0)


def _query_items_sold(start_date, end_date, pos_profile, warehouse, order_source_filter):
    pi_cl, pi_p = _build_item_filters(pos_profile, warehouse, order_source_filter, "pii", "pi", True)
    si_cl, si_p = _build_item_filters(pos_profile, warehouse, order_source_filter, "sii", "si", False)

    row = frappe.db.sql(f"""
        SELECT IFNULL(SUM(qty), 0) AS total_items
        FROM (
            SELECT pii.qty
            FROM `tabPOS Invoice Item` pii
            INNER JOIN `tabPOS Invoice` pi ON pi.name = pii.parent
            WHERE pi.posting_date BETWEEN %s AND %s AND pi.docstatus = 1{pi_cl}
            UNION ALL
            SELECT sii.qty
            FROM `tabSales Invoice Item` sii
            INNER JOIN `tabSales Invoice` si ON si.name = sii.parent
            WHERE si.posting_date BETWEEN %s AND %s AND si.docstatus = 1 AND IFNULL(si.is_consolidated, 0) = 0{si_cl}
        ) t
    """, [start_date, end_date] + pi_p + [start_date, end_date] + si_p, as_dict=True)[0]
    return flt(row["total_items"])


def _query_product_intelligence(start_date, end_date, pos_profile, warehouse, order_source_filter, total_sales, docstatus_filter="all"):
    pi_cl, pi_p = _build_item_filters(pos_profile, warehouse, order_source_filter, "pii", "pi", True)
    si_cl, si_p = _build_item_filters(pos_profile, warehouse, order_source_filter, "sii", "si", False)
    doc_cond_pi = "AND pi.docstatus = 1" if docstatus_filter == "submitted" else "AND pi.docstatus IN (0, 1)"
    doc_cond_si = "AND si.docstatus = 1" if docstatus_filter == "submitted" else "AND si.docstatus IN (0, 1)"

    pi_ch = _build_item_channel_expr("pii", "pi", "Dine In")
    si_ch = _build_item_channel_expr("sii", "si", "Takeaway")

    rows = frappe.db.sql(f"""
        SELECT
            item_code,
            IFNULL(NULLIF(item_name, ''), item_code) AS item_name,
            IFNULL(NULLIF(item_group, ''), 'Uncategorized') AS item_group,
            IFNULL(custom_base_item_code, '') AS custom_base_item_code,
            channel,
            SUM(qty) AS total_qty,
            SUM(CASE WHEN docstatus = 1 THEN qty ELSE 0 END) AS submitted_qty,
            SUM(CASE WHEN docstatus = 0 THEN qty ELSE 0 END) AS draft_qty,
            SUM(qty * rate) AS total_revenue
        FROM (
            SELECT pii.item_code, i.item_name, i.item_group, i.custom_base_item_code,
                   ({pi_ch}) AS channel, pii.qty, pi.docstatus, pii.rate
            FROM `tabPOS Invoice Item` pii
            INNER JOIN `tabPOS Invoice` pi ON pi.name = pii.parent
            LEFT JOIN `tabItem` i ON i.name = pii.item_code
            WHERE pi.posting_date BETWEEN %s AND %s {doc_cond_pi}{pi_cl}
            UNION ALL
            SELECT sii.item_code, i.item_name, i.item_group, i.custom_base_item_code,
                   ({si_ch}) AS channel, sii.qty, si.docstatus, sii.rate
            FROM `tabSales Invoice Item` sii
            INNER JOIN `tabSales Invoice` si ON si.name = sii.parent
            LEFT JOIN `tabItem` i ON i.name = sii.item_code
            WHERE si.posting_date BETWEEN %s AND %s {doc_cond_si} AND IFNULL(si.is_consolidated, 0) = 0{si_cl}
        ) combined
        GROUP BY item_code, item_name, item_group, custom_base_item_code, channel
        ORDER BY total_revenue DESC
    """, [start_date, end_date] + pi_p + [start_date, end_date] + si_p, as_dict=True)

    is_aggregated = order_source_filter == "aggregated"
    is_all_branches = not pos_profile

    grouped = {}
    for r in rows:
        base_code = r["custom_base_item_code"] or strip_channel_suffix(r["item_code"])
        name_key = (r["item_name"] or base_code).strip().lower()
        ch = "All" if is_aggregated else r["channel"]

        if is_aggregated:
            key = ("agg", name_key or base_code.lower())
            out_code = base_code
        elif is_all_branches:
            key = ("branch_merge", name_key or r["item_code"].lower(), ch)
            out_code = r["item_code"]
        else:
            key = ("exact", r["item_code"], ch)
            out_code = r["item_code"]

        if key not in grouped:
            grouped[key] = {
                "item_code": out_code,
                "item_name": r["item_name"],
                "item_group": r["item_group"],
                "channel": ch,
                "total_qty": 0.0,
                "submitted_qty": 0.0,
                "draft_qty": 0.0,
                "total_revenue": 0.0,
            }

        g = grouped[key]
        g["total_qty"] += flt(r["total_qty"])
        g["submitted_qty"] += flt(r["submitted_qty"])
        g["draft_qty"] += flt(r["draft_qty"])
        g["total_revenue"] += flt(r["total_revenue"])

    result = list(grouped.values())
    denom = total_sales if total_sales > 0 else sum(x["total_revenue"] for x in result)
    for item in result:
        item["contribution_percentage"] = (item["total_revenue"] / denom * 100.0) if denom else 0.0
    result.sort(key=lambda x: x["total_revenue"], reverse=True)
    return result


# ========================================
# DASHBOARD ENDPOINT
# ========================================

@frappe.whitelist()
def owner_dashboard():
    require_owner_access()
    p = _get_filter_params()
    start_date, end_date = p["start_date"], p["end_date"]
    prev_start, prev_end = p["prev_start"], p["prev_end"]
    order_source_filter = p["order_source_filter"]
    pos_profile, warehouse = _resolve_branch(p["branch_filter"])

    # 1. Sales Summary & Growth
    total_sales, total_transaction = _query_period_sales(
        start_date, end_date, pos_profile, warehouse, order_source_filter
    )
    avg_transaction = (total_sales / total_transaction) if total_transaction else 0.0
    total_items_sold = _query_items_sold(
        start_date, end_date, pos_profile, warehouse, order_source_filter
    )
    prev_total_sales, _ = _query_period_sales(
        prev_start, prev_end, pos_profile, warehouse, order_source_filter
    )
    growth_pct = ((total_sales - prev_total_sales) / prev_total_sales * 100.0) if prev_total_sales else 0.0

    pi_cl, pi_p = _build_inv_filters(pos_profile, warehouse, order_source_filter, "pi", True)
    si_cl, si_p = _build_inv_filters(pos_profile, warehouse, order_source_filter, "si", False)
    pi_item_cl, pi_item_p = _build_item_filters(pos_profile, warehouse, order_source_filter, "pii", "pi", True)
    si_item_cl, si_item_p = _build_item_filters(pos_profile, warehouse, order_source_filter, "sii", "si", False)

    # 2. Branch Comparison
    branch_sales_rows = frappe.db.sql(f"""
        SELECT branch, IFNULL(SUM(grand_total), 0) AS total_sales, COUNT(name) AS total_transaction
        FROM (
            SELECT COALESCE(NULLIF(pi.pos_profile, ''), 'Tanpa Cabang') AS branch, pi.grand_total, pi.name
            FROM `tabPOS Invoice` pi
            WHERE pi.posting_date BETWEEN %s AND %s AND pi.docstatus = 1{pi_cl}
            UNION ALL
            SELECT COALESCE(NULLIF(si.pos_profile, ''), NULLIF(pp.name, ''), NULLIF(si.set_warehouse, ''), 'Online / Pusat') AS branch,
                   si.grand_total, si.name
            FROM `tabSales Invoice` si
            LEFT JOIN `tabPOS Profile` pp ON pp.warehouse = si.set_warehouse
            WHERE si.posting_date BETWEEN %s AND %s AND si.docstatus = 1 AND IFNULL(si.is_consolidated, 0) = 0{si_cl}
        ) b
        GROUP BY branch
        ORDER BY total_sales DESC
    """, [start_date, end_date] + pi_p + [start_date, end_date] + si_p, as_dict=True)

    branch_items_rows = frappe.db.sql(f"""
        SELECT branch, IFNULL(SUM(qty), 0) AS total_items_sold
        FROM (
            SELECT COALESCE(NULLIF(pi.pos_profile, ''), 'Tanpa Cabang') AS branch, pii.qty
            FROM `tabPOS Invoice Item` pii
            INNER JOIN `tabPOS Invoice` pi ON pi.name = pii.parent
            WHERE pi.posting_date BETWEEN %s AND %s AND pi.docstatus = 1{pi_item_cl}
            UNION ALL
            SELECT COALESCE(NULLIF(si.pos_profile, ''), NULLIF(pp.name, ''), NULLIF(si.set_warehouse, ''), 'Online / Pusat') AS branch, sii.qty
            FROM `tabSales Invoice Item` sii
            INNER JOIN `tabSales Invoice` si ON si.name = sii.parent
            LEFT JOIN `tabPOS Profile` pp ON pp.warehouse = si.set_warehouse
            WHERE si.posting_date BETWEEN %s AND %s AND si.docstatus = 1 AND IFNULL(si.is_consolidated, 0) = 0{si_item_cl}
        ) bi
        GROUP BY branch
    """, [start_date, end_date] + pi_item_p + [start_date, end_date] + si_item_p, as_dict=True)
    branch_items_map = {r["branch"]: flt(r["total_items_sold"]) for r in branch_items_rows}

    branch_comparison = []
    for r in branch_sales_rows:
        ts = flt(r["total_sales"])
        tt = int(r["total_transaction"] or 0)
        branch_comparison.append({
            "branch": r["branch"],
            "total_sales": ts,
            "total_transaction": tt,
            "total_items_sold": branch_items_map.get(r["branch"], 0.0),
            "avg_transaction": (ts / tt) if tt else 0.0,
        })

    # 3. Sales Trend (adaptive: monthly for yearly/long range, daily otherwise)
    s_dt = _parse_date(start_date)
    e_dt = _parse_date(end_date)
    use_monthly_trend = p["filter_type"] == "yearly" or (e_dt - s_dt).days > 62

    if use_monthly_trend:
        trend_rows = frappe.db.sql(f"""
            SELECT DATE_FORMAT(posting_date, '%%Y-%%m') AS bucket,
                   IFNULL(SUM(grand_total), 0) AS total_sales,
                   COUNT(name) AS total_transaction
            FROM (
                SELECT pi.posting_date, pi.grand_total, pi.name
                FROM `tabPOS Invoice` pi
                WHERE pi.posting_date BETWEEN %s AND %s AND pi.docstatus = 1{pi_cl}
                UNION ALL
                SELECT si.posting_date, si.grand_total, si.name
                FROM `tabSales Invoice` si
                WHERE si.posting_date BETWEEN %s AND %s AND si.docstatus = 1 AND IFNULL(si.is_consolidated, 0) = 0{si_cl}
            ) t
            GROUP BY bucket
            ORDER BY bucket
        """, [start_date, end_date] + pi_p + [start_date, end_date] + si_p, as_dict=True)
        t_map = {r["bucket"]: r for r in trend_rows}
        sales_trend = []
        cy, cm = s_dt.year, s_dt.month
        while (cy, cm) <= (e_dt.year, e_dt.month):
            key = f"{cy}-{cm:02d}"
            hit = t_map.get(key, {})
            sales_trend.append({
                "label": f"{MONTH_NAMES_ID[cm]} {str(cy)[2:]}",
                "date": key,
                "total_sales": flt(hit.get("total_sales")),
                "total_transaction": int(hit.get("total_transaction") or 0),
            })
            cm += 1
            if cm > 12:
                cm = 1
                cy += 1
    else:
        trend_rows = frappe.db.sql(f"""
            SELECT posting_date AS bucket,
                   IFNULL(SUM(grand_total), 0) AS total_sales,
                   COUNT(name) AS total_transaction
            FROM (
                SELECT pi.posting_date, pi.grand_total, pi.name
                FROM `tabPOS Invoice` pi
                WHERE pi.posting_date BETWEEN %s AND %s AND pi.docstatus = 1{pi_cl}
                UNION ALL
                SELECT si.posting_date, si.grand_total, si.name
                FROM `tabSales Invoice` si
                WHERE si.posting_date BETWEEN %s AND %s AND si.docstatus = 1 AND IFNULL(si.is_consolidated, 0) = 0{si_cl}
            ) t
            GROUP BY posting_date
            ORDER BY posting_date
        """, [start_date, end_date] + pi_p + [start_date, end_date] + si_p, as_dict=True)
        t_map = {str(r["bucket"]): r for r in trend_rows}
        sales_trend = []
        cur = s_dt
        while cur <= e_dt:
            key = cur.isoformat()
            hit = t_map.get(key, {})
            sales_trend.append({
                "label": f"{cur.day:02d} {MONTH_NAMES_ID[cur.month]}",
                "date": key,
                "total_sales": flt(hit.get("total_sales")),
                "total_transaction": int(hit.get("total_transaction") or 0),
            })
            cur += datetime.timedelta(days=1)

    # 3b. Sales Trend by Channel (for multi-line comparison chart & print tables)
    bucket_expr = "DATE_FORMAT(posting_date, '%%Y-%%m')" if use_monthly_trend else "posting_date"
    pi_ch_expr = _inv_channel_expr("pi", True)
    si_ch_expr = _inv_channel_expr("si", False)
    trend_ch_rows = frappe.db.sql(f"""
        SELECT {bucket_expr} AS bucket,
               channel,
               IFNULL(SUM(grand_total), 0) AS total_sales,
               COUNT(name) AS total_transaction
        FROM (
            SELECT pi.posting_date, ({pi_ch_expr}) AS channel, pi.grand_total, pi.name
            FROM `tabPOS Invoice` pi
            WHERE pi.posting_date BETWEEN %s AND %s AND pi.docstatus = 1{pi_cl}
            UNION ALL
            SELECT si.posting_date, ({si_ch_expr}) AS channel, si.grand_total, si.name
            FROM `tabSales Invoice` si
            WHERE si.posting_date BETWEEN %s AND %s AND si.docstatus = 1 AND IFNULL(si.is_consolidated, 0) = 0{si_cl}
        ) tc
        GROUP BY bucket, channel
        ORDER BY bucket
    """, [start_date, end_date] + pi_p + [start_date, end_date] + si_p, as_dict=True)

    ch_trend_map = {}
    for r in trend_ch_rows:
        b_key = str(r["bucket"])
        ch_trend_map.setdefault(b_key, {})[r["channel"]] = {
            "sales": flt(r["total_sales"]),
            "count": int(r["total_transaction"] or 0),
        }

    sales_trend_by_channel = [
        {
            "date": entry["date"],
            "label": entry["label"],
            "channels": {
                ch: ch_trend_map.get(entry["date"], {}).get(ch, {"sales": 0.0, "count": 0})
                for ch in VALID_CHANNELS
            },
            "total_sales": entry["total_sales"],
            "total_transaction": entry["total_transaction"],
        }
        for entry in sales_trend
    ]

    # 4. Hourly Breakdown
    hourly_rows = frappe.db.sql(f"""
        SELECT HOUR(posting_time) AS hour,
               IFNULL(SUM(grand_total), 0) AS total_sales,
               COUNT(name) AS total_transaction
        FROM (
            SELECT pi.posting_time, pi.grand_total, pi.name
            FROM `tabPOS Invoice` pi
            WHERE pi.posting_date BETWEEN %s AND %s AND pi.docstatus = 1{pi_cl}
            UNION ALL
            SELECT si.posting_time, si.grand_total, si.name
            FROM `tabSales Invoice` si
            WHERE si.posting_date BETWEEN %s AND %s AND si.docstatus = 1 AND IFNULL(si.is_consolidated, 0) = 0{si_cl}
        ) h
        GROUP BY HOUR(posting_time)
        ORDER BY hour
    """, [start_date, end_date] + pi_p + [start_date, end_date] + si_p, as_dict=True)
    hourly_breakdown = [
        {
            "hour": int(r["hour"] or 0),
            "total_sales": flt(r["total_sales"]),
            "total_transaction": int(r["total_transaction"] or 0),
        }
        for r in hourly_rows
    ]

    # 5. Daily (Day-of-Week) Breakdown
    daily_rows = frappe.db.sql(f"""
        SELECT WEEKDAY(posting_date) AS day_index,
               IFNULL(SUM(grand_total), 0) AS total_sales,
               COUNT(name) AS total_transaction
        FROM (
            SELECT pi.posting_date, pi.grand_total, pi.name
            FROM `tabPOS Invoice` pi
            WHERE pi.posting_date BETWEEN %s AND %s AND pi.docstatus = 1{pi_cl}
            UNION ALL
            SELECT si.posting_date, si.grand_total, si.name
            FROM `tabSales Invoice` si
            WHERE si.posting_date BETWEEN %s AND %s AND si.docstatus = 1 AND IFNULL(si.is_consolidated, 0) = 0{si_cl}
        ) d
        GROUP BY WEEKDAY(posting_date)
        ORDER BY day_index
    """, [start_date, end_date] + pi_p + [start_date, end_date] + si_p, as_dict=True)
    d_map = {int(r["day_index"]): r for r in daily_rows}
    daily_breakdown = [
        {
            "day_index": idx,
            "day_name": DAY_NAMES_ID[idx],
            "total_sales": flt(d_map.get(idx, {}).get("total_sales")),
            "total_transaction": int(d_map.get(idx, {}).get("total_transaction") or 0),
        }
        for idx in range(7)
    ]

    # 6. Payment Methods
    payment_rows = frappe.db.sql(f"""
        SELECT sip.mode_of_payment,
               IFNULL(SUM(sip.amount), 0) AS total_amount,
               COUNT(DISTINCT sip.parent) AS transaction_count
        FROM (
            SELECT sip.mode_of_payment, sip.amount, sip.parent
            FROM `tabSales Invoice Payment` sip
            INNER JOIN `tabPOS Invoice` pi ON pi.name = sip.parent AND sip.parenttype = 'POS Invoice'
            WHERE pi.posting_date BETWEEN %s AND %s AND pi.docstatus = 1{pi_cl}
            UNION ALL
            SELECT sip.mode_of_payment, sip.amount, sip.parent
            FROM `tabSales Invoice Payment` sip
            INNER JOIN `tabSales Invoice` si ON si.name = sip.parent AND sip.parenttype = 'Sales Invoice'
            WHERE si.posting_date BETWEEN %s AND %s AND si.docstatus = 1 AND IFNULL(si.is_consolidated, 0) = 0{si_cl}
        ) sip
        GROUP BY sip.mode_of_payment
        ORDER BY total_amount DESC
    """, [start_date, end_date] + pi_p + [start_date, end_date] + si_p, as_dict=True)
    payment_methods = [
        {
            "mode_of_payment": r["mode_of_payment"] or "Lainnya",
            "transaction_count": int(r["transaction_count"] or 0),
            "total_amount": flt(r["total_amount"]),
        }
        for r in payment_rows
    ]

    # 7. Channel Breakdown
    pi_ch_expr = _inv_channel_expr("pi", True)
    si_ch_expr = _inv_channel_expr("si", False)
    pi_item_ch_expr = _build_item_channel_expr("pii", "pi", "Dine In")
    si_item_ch_expr = _build_item_channel_expr("sii", "si", "Takeaway")
    channel_rows = frappe.db.sql(f"""
        SELECT channel,
               COUNT(name) AS transaction_count,
               IFNULL(SUM(grand_total), 0) AS total_sales
        FROM (
            SELECT ({pi_ch_expr}) AS channel, pi.name, pi.grand_total
            FROM `tabPOS Invoice` pi
            WHERE pi.posting_date BETWEEN %s AND %s AND pi.docstatus = 1{pi_cl}
            UNION ALL
            SELECT ({si_ch_expr}) AS channel, si.name, si.grand_total
            FROM `tabSales Invoice` si
            WHERE si.posting_date BETWEEN %s AND %s AND si.docstatus = 1 AND IFNULL(si.is_consolidated, 0) = 0{si_cl}
        ) c
        GROUP BY channel
        ORDER BY total_sales DESC
    """, [start_date, end_date] + pi_p + [start_date, end_date] + si_p, as_dict=True)

    channel_items_rows = frappe.db.sql(f"""
        SELECT channel, IFNULL(SUM(qty), 0) AS total_items
        FROM (
            SELECT ({pi_item_ch_expr}) AS channel, pii.qty
            FROM `tabPOS Invoice Item` pii
            INNER JOIN `tabPOS Invoice` pi ON pi.name = pii.parent
            WHERE pi.posting_date BETWEEN %s AND %s AND pi.docstatus = 1{pi_item_cl}
            UNION ALL
            SELECT ({si_item_ch_expr}) AS channel, sii.qty
            FROM `tabSales Invoice Item` sii
            INNER JOIN `tabSales Invoice` si ON si.name = sii.parent
            WHERE si.posting_date BETWEEN %s AND %s AND si.docstatus = 1 AND IFNULL(si.is_consolidated, 0) = 0{si_item_cl}
        ) ci
        GROUP BY channel
    """, [start_date, end_date] + pi_item_p + [start_date, end_date] + si_item_p, as_dict=True)
    channel_items_map = {r["channel"]: flt(r["total_items"]) for r in channel_items_rows}

    channel_breakdown = [
        {
            "channel": r["channel"],
            "transaction_count": int(r["transaction_count"] or 0),
            "total_items": channel_items_map.get(r["channel"], 0.0),
            "total_sales": flt(r["total_sales"]),
        }
        for r in channel_rows
    ]

    # 8. Product Intelligence
    product_intelligence = _query_product_intelligence(
        start_date, end_date, pos_profile, warehouse, order_source_filter, total_sales
    )

    return {
        "filter_type": p["filter_type"],
        "order_source_filter": order_source_filter,
        "branch_filter": p["branch_filter"] if pos_profile else "all",
        "date_range": {"start_date": start_date, "end_date": end_date},
        "sales_summary": {
            "total_sales": total_sales,
            "total_transaction": total_transaction,
            "avg_transaction": avg_transaction,
            "total_items_sold": total_items_sold,
        },
        "growth": {
            "previous_total_sales": prev_total_sales,
            "growth_percentage": growth_pct,
        },
        "branch_comparison": branch_comparison,
        "sales_trend": sales_trend,
        "sales_trend_by_channel": sales_trend_by_channel,
        "hourly_breakdown": hourly_breakdown,
        "daily_breakdown": daily_breakdown,
        "payment_methods": payment_methods,
        "channel_breakdown": channel_breakdown,
        "product_intelligence": product_intelligence,
    }


# ========================================
# PRODUCT DETAIL ENDPOINT
# ========================================

@frappe.whitelist()
def owner_product_detail():
    require_owner_access()
    p = _get_filter_params()
    item_code = frappe.form_dict.get("item_code")
    item_name_param = frappe.form_dict.get("item_name")
    if not item_code:
        frappe.throw("Item Code is required")

    start_date, end_date = p["start_date"], p["end_date"]
    order_source_filter = p["order_source_filter"]
    pos_profile, warehouse = _resolve_branch(p["branch_filter"])

    item_doc_name = frappe.db.get_value("Item", item_code, "item_name") or item_name_param or item_code
    base_code = frappe.db.get_value("Item", item_code, "custom_base_item_code") or strip_channel_suffix(item_code)

    if order_source_filter == "aggregated":
        candidate_codes = list({base_code, base_code + "-GFD", base_code + "-GRB", base_code + "-SHP", item_code})
        ph = ", ".join(["%s"] * len(candidate_codes))
        pi_match = f"(pii.item_code IN ({ph}) OR i.custom_base_item_code = %s OR i.item_name = %s)"
        si_match = f"(sii.item_code IN ({ph}) OR i.custom_base_item_code = %s OR i.item_name = %s)"
        match_params = candidate_codes + [base_code, item_doc_name]
    elif not pos_profile:
        pi_match = "(pii.item_code = %s OR i.item_name = %s)"
        si_match = "(sii.item_code = %s OR i.item_name = %s)"
        match_params = [item_code, item_doc_name]
    else:
        pi_match = "pii.item_code = %s"
        si_match = "sii.item_code = %s"
        match_params = [item_code]

    pi_cl, pi_p = _build_item_filters(pos_profile, warehouse, order_source_filter, "pii", "pi", True)
    si_cl, si_p = _build_item_filters(pos_profile, warehouse, order_source_filter, "sii", "si", False)

    rows = frappe.db.sql(f"""
        SELECT * FROM (
            SELECT
                pi.name,
                'POS Invoice' AS doctype,
                pi.posting_date,
                pi.posting_time,
                IFNULL(NULLIF(pi.customer_name, ''), IFNULL(pi.customer, '')) AS customer_name,
                IFNULL(pi.pos_profile, '') AS pos_profile,
                COALESCE(NULLIF(pi.custom_order_source, ''), 'Dine In') AS custom_order_source,
                IFNULL(pi.custom_number_platform, '') AS custom_number_platform,
                pi.grand_total,
                pi.docstatus,
                pii.qty,
                pii.rate
            FROM `tabPOS Invoice Item` pii
            INNER JOIN `tabPOS Invoice` pi ON pi.name = pii.parent
            LEFT JOIN `tabItem` i ON i.name = pii.item_code
            WHERE {pi_match} AND pi.posting_date BETWEEN %s AND %s AND pi.docstatus IN (0, 1){pi_cl}
            UNION ALL
            SELECT
                si.name,
                'Sales Invoice' AS doctype,
                si.posting_date,
                si.posting_time,
                IFNULL(NULLIF(si.customer_name, ''), IFNULL(si.customer, '')) AS customer_name,
                COALESCE(NULLIF(pp.name, ''), IFNULL(si.set_warehouse, '')) AS pos_profile,
                COALESCE(NULLIF(si.custom_order_source, ''), 'Takeaway') AS custom_order_source,
                '' AS custom_number_platform,
                si.grand_total,
                si.docstatus,
                sii.qty,
                sii.rate
            FROM `tabSales Invoice Item` sii
            INNER JOIN `tabSales Invoice` si ON si.name = sii.parent
            LEFT JOIN `tabItem` i ON i.name = sii.item_code
            LEFT JOIN `tabPOS Profile` pp ON pp.warehouse = si.set_warehouse
            WHERE {si_match} AND si.posting_date BETWEEN %s AND %s AND si.docstatus IN (0, 1) AND IFNULL(si.is_consolidated, 0) = 0{si_cl}
        ) combined
        ORDER BY posting_date DESC, posting_time DESC
    """, match_params + [start_date, end_date] + pi_p + match_params + [start_date, end_date] + si_p, as_dict=True)

    total_qty = sum(flt(r["qty"]) for r in rows)
    submitted_qty = sum(flt(r["qty"]) for r in rows if r["docstatus"] == 1)
    draft_qty = sum(flt(r["qty"]) for r in rows if r["docstatus"] == 0)
    total_revenue = sum(flt(r["qty"]) * flt(r["rate"]) for r in rows)
    avg_price = (total_revenue / total_qty) if total_qty else 0.0

    invoices = [
        {
            "name": r["name"] or "",
            "doctype": r["doctype"],
            "posting_date": str(r["posting_date"]) if r["posting_date"] else "",
            "posting_time": str(r["posting_time"]) if r["posting_time"] else "",
            "customer_name": r["customer_name"] or "",
            "pos_profile": r["pos_profile"] or "",
            "custom_order_source": r["custom_order_source"] or "",
            "custom_number_platform": r["custom_number_platform"] or "",
            "grand_total": flt(r["grand_total"]),
            "docstatus": int(r["docstatus"] or 0),
            "qty": flt(r["qty"]),
            "rate": flt(r["rate"]),
        }
        for r in rows
    ]

    return {
        "item_code": base_code if order_source_filter == "aggregated" else item_code,
        "item_name": item_doc_name,
        "order_source_filter": order_source_filter,
        "branch_filter": p["branch_filter"] if pos_profile else "all",
        "date_range": {"start_date": start_date, "end_date": end_date},
        "total_qty": total_qty,
        "submitted_qty": submitted_qty,
        "draft_qty": draft_qty,
        "total_revenue": total_revenue,
        "avg_price": avg_price,
        "invoice_count": len(invoices),
        "invoices": invoices,
    }


# ========================================
# INVOICES LIST & DETAIL ENDPOINTS
# ========================================

@frappe.whitelist()
def owner_invoices():
    require_owner_access()
    p = _get_filter_params()
    start_date, end_date = p["start_date"], p["end_date"]
    order_source_filter = p["order_source_filter"]
    pos_profile, warehouse = _resolve_branch(p["branch_filter"])

    page = max(1, int(frappe.form_dict.get("page") or 1))
    page_size = min(500, max(1, int(frappe.form_dict.get("page_size") or 20)))
    offset = (page - 1) * page_size
    search = (frappe.form_dict.get("search") or "").strip()

    pi_cl, pi_p = _build_inv_filters(pos_profile, warehouse, order_source_filter, "pi", True)
    si_cl, si_p = _build_inv_filters(pos_profile, warehouse, order_source_filter, "si", False)

    search_pi_cl, search_si_cl = "", ""
    search_pi_p, search_si_p = [], []
    if search:
        like = f"%{search}%"
        search_pi_cl = " AND (pi.name LIKE %s OR pi.customer_name LIKE %s OR pi.customer LIKE %s OR IFNULL(pi.custom_number_platform, '') LIKE %s)"
        search_si_cl = " AND (si.name LIKE %s OR si.customer_name LIKE %s OR si.customer LIKE %s)"
        search_pi_p = [like, like, like, like]
        search_si_p = [like, like, like]

    base_union = f"""
        SELECT
            pi.name,
            'POS Invoice' AS doctype,
            pi.posting_date,
            pi.posting_time,
            IFNULL(NULLIF(pi.customer_name, ''), IFNULL(pi.customer, '')) AS customer_name,
            COALESCE(NULLIF(u.full_name, ''), pi.owner) AS owner_name,
            IFNULL(pi.pos_profile, '') AS pos_profile,
            ({_inv_channel_expr("pi", True)}) AS custom_order_source,
            COALESCE(NULLIF(pi.status, ''), CASE WHEN pi.docstatus = 0 THEN 'Draft' ELSE 'Submitted' END) AS status,
            pi.grand_total,
            pi.docstatus
        FROM `tabPOS Invoice` pi
        LEFT JOIN `tabUser` u ON u.name = pi.owner
        WHERE pi.posting_date BETWEEN %s AND %s AND pi.docstatus IN (0, 1){pi_cl}{search_pi_cl}
        UNION ALL
        SELECT
            si.name,
            'Sales Invoice' AS doctype,
            si.posting_date,
            si.posting_time,
            IFNULL(NULLIF(si.customer_name, ''), IFNULL(si.customer, '')) AS customer_name,
            COALESCE(NULLIF(u.full_name, ''), si.owner) AS owner_name,
            COALESCE(NULLIF(si.pos_profile, ''), NULLIF(pp.name, ''), IFNULL(si.set_warehouse, '')) AS pos_profile,
            ({_inv_channel_expr("si", False)}) AS custom_order_source,
            COALESCE(NULLIF(si.status, ''), CASE WHEN si.docstatus = 0 THEN 'Draft' ELSE 'Submitted' END) AS status,
            si.grand_total,
            si.docstatus
        FROM `tabSales Invoice` si
        LEFT JOIN `tabUser` u ON u.name = si.owner
        LEFT JOIN `tabPOS Profile` pp ON pp.warehouse = si.set_warehouse
        WHERE si.posting_date BETWEEN %s AND %s AND si.docstatus IN (0, 1) AND IFNULL(si.is_consolidated, 0) = 0{si_cl}{search_si_cl}
    """
    union_params = [start_date, end_date] + pi_p + search_pi_p + [start_date, end_date] + si_p + search_si_p

    total_count = frappe.db.sql(f"SELECT COUNT(*) AS cnt FROM ({base_union}) t", union_params, as_dict=True)[0]["cnt"]
    rows = frappe.db.sql(
        f"SELECT * FROM ({base_union}) t ORDER BY posting_date DESC, posting_time DESC LIMIT %s OFFSET %s",
        union_params + [page_size, offset],
        as_dict=True,
    )

    invoices = [
        {
            "name": r["name"],
            "doctype": r["doctype"],
            "posting_date": str(r["posting_date"]) if r["posting_date"] else "",
            "posting_time": str(r["posting_time"]) if r["posting_time"] else "",
            "customer_name": r["customer_name"] or "",
            "owner_name": r["owner_name"] or "",
            "pos_profile": r["pos_profile"] or "",
            "custom_order_source": r["custom_order_source"] or "",
            "status": r["status"] or "",
            "grand_total": flt(r["grand_total"]),
            "docstatus": int(r["docstatus"] or 0),
        }
        for r in rows
    ]

    return {
        "invoices": invoices,
        "total_count": int(total_count or 0),
        "page": page,
        "page_size": page_size,
        "has_more": (offset + len(invoices)) < int(total_count or 0),
    }


@frappe.whitelist()
def owner_invoice_detail(doctype=None, name=None):
    require_owner_access()
    doctype = doctype or frappe.form_dict.get("doctype")
    name = name or frappe.form_dict.get("name")
    if doctype not in ("POS Invoice", "Sales Invoice") or not name:
        frappe.throw("Valid doctype and name are required")

    doc = frappe.get_doc(doctype, name)
    cashier = frappe.db.get_value("User", doc.owner, "full_name") or doc.owner
    phone = (
        doc.get("contact_mobile")
        or doc.get("contact_phone")
        or doc.get("custom_recipient_phone")
        or (frappe.db.get_value("Customer", doc.customer, "mobile_no") if doc.customer else "")
        or ""
    )

    return {
        "name": doc.name,
        "doctype": doc.doctype,
        "posting_date": str(doc.posting_date or ""),
        "posting_time": str(doc.posting_time or ""),
        "status": doc.status or ("Draft" if doc.docstatus == 0 else "Submitted"),
        "docstatus": int(doc.docstatus or 0),
        "customer": doc.customer or "",
        "customer_name": doc.customer_name or doc.customer or "",
        "phone": phone,
        "cashier": cashier,
        "pos_profile": doc.get("pos_profile") or doc.get("set_warehouse") or "",
        "selling_price_list": doc.get("selling_price_list") or "Standard Selling",
        "custom_order_source": doc.get("custom_order_source") or ("Dine In" if doctype == "POS Invoice" else "Takeaway"),
        "custom_number_platform": doc.get("custom_number_platform") or "",
        "custom_order_note": doc.get("custom_order_note") or "",
        "custom_delivery_method": doc.get("custom_delivery_method") or "",
        "custom_recipient_name": doc.get("custom_recipient_name") or "",
        "custom_recipient_phone": doc.get("custom_recipient_phone") or "",
        "custom_delivery_address": doc.get("custom_delivery_address") or doc.get("address_display") or "",
        "custom_delivery_location": doc.get("custom_delivery_location") or "",
        "custom_delivery_time": str(doc.get("custom_delivery_time") or ""),
        "items": [
            {
                "item_code": d.item_code,
                "item_name": d.item_name or d.item_code,
                "qty": flt(d.qty),
                "price_list_rate": flt(d.get("price_list_rate")),
                "discount_amount": flt(d.get("discount_amount")),
                "discount_percentage": flt(d.get("discount_percentage")),
                "margin_type": d.get("margin_type") or "",
                "margin_rate_or_amount": flt(d.get("margin_rate_or_amount")),
                "rate": flt(d.rate),
                "price_diff": (
                    flt(d.rate) - flt(d.get("price_list_rate"))
                    if flt(d.get("price_list_rate")) > 0 and abs(flt(d.rate) - flt(d.get("price_list_rate"))) >= 0.01
                    else 0.0
                ),
                "amount": flt(d.amount),
                "custom_item_note": d.get("custom_item_note") or "",
            }
            for d in doc.get("items", [])
        ],
        "payments": [
            {
                "mode_of_payment": pay.mode_of_payment,
                "amount": flt(pay.amount),
            }
            for pay in doc.get("payments", [])
        ],
        "subtotal": flt(doc.get("total") or doc.get("net_total") or sum(flt(d.amount) for d in doc.get("items", []))),
        "paid_amount": flt(doc.get("paid_amount")),
        "change_amount": flt(doc.get("change_amount")),
        "discount_amount": flt(doc.get("discount_amount")),
        "custom_shipping_fee": flt(
            doc.get("custom_shipping_fee")
            or sum(
                flt(t.get("tax_amount"))
                for t in (doc.get("taxes") or [])
                if (t.get("description") or "").strip().lower() == "ongkos kirim"
            )
        ),
        "grand_total": flt(doc.get("grand_total")),
    }


# ========================================
# PRE-ORDER & TAGIHAN ENDPOINTS
# ========================================

@frappe.whitelist()
def owner_preorders():
    require_owner_access()
    fd = frappe.form_dict
    view = (fd.get("view") or "orders").strip().lower()
    branch_filter = fd.get("branch_filter") or "all"
    from_date = (fd.get("from_date") or "").strip()
    to_date = (fd.get("to_date") or "").strip()
    status_filter = (fd.get("status_filter") or "").strip()
    search = (fd.get("search") or "").strip()
    page = max(1, int(fd.get("page") or 1))
    page_size = min(500, max(1, int(fd.get("page_size") or 20)))
    offset = (page - 1) * page_size

    _, warehouse = _resolve_branch(branch_filter)
    today_dt = datetime.date.today()
    today_str = today_dt.isoformat()

    if view == "invoices":
        clauses = ["IFNULL(si.is_pos, 0) = 0", "IFNULL(si.is_consolidated, 0) = 0", "si.docstatus IN (0, 1)"]
        params = []
        if from_date and to_date:
            clauses.append("si.posting_date BETWEEN %s AND %s")
            params.extend([from_date, to_date])
        elif from_date:
            clauses.append("si.posting_date >= %s")
            params.append(from_date)
        elif to_date:
            clauses.append("si.posting_date <= %s")
            params.append(to_date)
        if warehouse:
            clauses.append("si.set_warehouse = %s")
            params.append(warehouse)
        if status_filter and status_filter != "all":
            clauses.append("si.status = %s")
            params.append(status_filter)
        if search:
            like = f"%{search}%"
            clauses.append("(si.name LIKE %s OR si.customer_name LIKE %s OR si.customer LIKE %s)")
            params.extend([like, like, like])

        where_sql = " AND ".join(clauses)
        sum_row = frappe.db.sql(f"""
            SELECT
                COUNT(si.name) AS total_invoices,
                IFNULL(SUM(si.grand_total), 0) AS total_amount,
                IFNULL(SUM(CASE WHEN si.docstatus = 1 THEN IFNULL(si.outstanding_amount, 0) ELSE 0 END), 0) AS total_outstanding,
                SUM(CASE WHEN si.docstatus = 1 AND IFNULL(si.outstanding_amount, 0) > 0 THEN 1 ELSE 0 END) AS unpaid_count
            FROM `tabSales Invoice` si
            WHERE {where_sql}
        """, params, as_dict=True)[0]

        rows = frappe.db.sql(f"""
            SELECT
                si.name,
                si.posting_date,
                si.due_date,
                IFNULL(NULLIF(si.customer_name, ''), IFNULL(si.customer, '')) AS customer_name,
                COALESCE(NULLIF(pp.name, ''), NULLIF(si.set_warehouse, ''), '') AS branch,
                COALESCE(NULLIF(si.custom_order_source, ''), 'Takeaway') AS custom_order_source,
                COALESCE(NULLIF(si.status, ''), CASE WHEN si.docstatus = 0 THEN 'Draft' ELSE 'Submitted' END) AS status,
                si.grand_total,
                IFNULL(si.outstanding_amount, 0) AS outstanding_amount,
                si.docstatus
            FROM `tabSales Invoice` si
            LEFT JOIN `tabPOS Profile` pp ON pp.warehouse = si.set_warehouse
            WHERE {where_sql}
            ORDER BY si.posting_date DESC, si.creation DESC
            LIMIT %s OFFSET %s
        """, params + [page_size, offset], as_dict=True)

        total_count = int(sum_row["total_invoices"] or 0)
        invoices = [
            {
                "name": r["name"],
                "doctype": "Sales Invoice",
                "posting_date": str(r["posting_date"]) if r["posting_date"] else "",
                "due_date": str(r["due_date"]) if r["due_date"] else "",
                "customer_name": r["customer_name"] or "",
                "branch": r["branch"] or "",
                "custom_order_source": r["custom_order_source"] or "",
                "status": r["status"] or "",
                "grand_total": flt(r["grand_total"]),
                "outstanding_amount": flt(r["outstanding_amount"]),
                "docstatus": int(r["docstatus"] or 0),
            }
            for r in rows
        ]
        return {
            "view": "invoices",
            "date_range": {"from_date": from_date, "to_date": to_date},
            "summary": {
                "total_invoices": total_count,
                "total_amount": flt(sum_row["total_amount"]),
                "total_outstanding": flt(sum_row["total_outstanding"]),
                "unpaid_count": int(sum_row["unpaid_count"] or 0),
            },
            "invoices": invoices,
            "total_count": total_count,
            "page": page,
            "page_size": page_size,
            "has_more": (offset + len(invoices)) < total_count,
        }

    # Default view == "orders" (Sales Order Pre-Orders)
    if not from_date and not to_date:
        from_date = today_str
        to_date = (today_dt + datetime.timedelta(days=30)).isoformat()

    clauses = ["so.docstatus IN (0, 1)"]
    params = []
    if from_date and to_date:
        clauses.append("so.delivery_date BETWEEN %s AND %s")
        params.extend([from_date, to_date])
    elif from_date:
        clauses.append("so.delivery_date >= %s")
        params.append(from_date)
    elif to_date:
        clauses.append("so.delivery_date <= %s")
        params.append(to_date)
    if warehouse:
        clauses.append("so.set_warehouse = %s")
        params.append(warehouse)
    if status_filter and status_filter != "all":
        clauses.append("so.status = %s")
        params.append(status_filter)
    if search:
        like = f"%{search}%"
        clauses.append(
            "(so.name LIKE %s OR so.customer_name LIKE %s OR so.customer LIKE %s OR IFNULL(so.custom_recipient_name, '') LIKE %s)"
        )
        params.extend([like, like, like, like])

    where_sql = " AND ".join(clauses)
    sum_row = frappe.db.sql(f"""
        SELECT
            COUNT(so.name) AS total_orders,
            IFNULL(SUM(so.total_qty), 0) AS total_qty,
            IFNULL(SUM(so.grand_total), 0) AS total_amount,
            SUM(CASE WHEN so.delivery_date >= %s AND so.status NOT IN ('Completed', 'Closed', 'Cancelled') THEN 1 ELSE 0 END) AS upcoming_count
        FROM `tabSales Order` so
        WHERE {where_sql}
    """, [today_str] + params, as_dict=True)[0]

    recap_rows = frappe.db.sql(f"""
        SELECT
            soi.item_code,
            IFNULL(NULLIF(i.item_name, ''), IFNULL(NULLIF(soi.item_name, ''), soi.item_code)) AS item_name,
            IFNULL(NULLIF(i.item_group, ''), 'Uncategorized') AS item_group,
            IFNULL(SUM(soi.qty), 0) AS total_qty,
            COUNT(DISTINCT soi.parent) AS order_count
        FROM `tabSales Order Item` soi
        INNER JOIN `tabSales Order` so ON so.name = soi.parent
        LEFT JOIN `tabItem` i ON i.name = soi.item_code
        WHERE {where_sql}
        GROUP BY soi.item_code, item_name, item_group
        ORDER BY total_qty DESC
    """, params, as_dict=True)

    menu_recap = [
        {
            "item_code": r["item_code"],
            "item_name": r["item_name"],
            "item_group": r["item_group"],
            "total_qty": flt(r["total_qty"]),
            "order_count": int(r["order_count"] or 0),
        }
        for r in recap_rows
    ]

    order_rows = frappe.db.sql(f"""
        SELECT
            so.name,
            so.transaction_date,
            so.delivery_date,
            IFNULL(so.custom_delivery_time, '') AS custom_delivery_time,
            IFNULL(NULLIF(so.customer_name, ''), IFNULL(so.customer, '')) AS customer_name,
            COALESCE(NULLIF(pp.name, ''), NULLIF(so.set_warehouse, ''), '') AS branch,
            IFNULL(so.custom_delivery_method, '') AS custom_delivery_method,
            IFNULL(so.custom_recipient_name, '') AS custom_recipient_name,
            COALESCE(NULLIF(so.status, ''), CASE WHEN so.docstatus = 0 THEN 'Draft' ELSE 'Submitted' END) AS status,
            IFNULL(so.total_qty, 0) AS total_qty,
            so.grand_total,
            so.docstatus
        FROM `tabSales Order` so
        LEFT JOIN `tabPOS Profile` pp ON pp.warehouse = so.set_warehouse
        WHERE {where_sql}
        ORDER BY so.delivery_date ASC, so.custom_delivery_time ASC, so.creation DESC
        LIMIT %s OFFSET %s
    """, params + [page_size, offset], as_dict=True)

    total_count = int(sum_row["total_orders"] or 0)
    orders = [
        {
            "name": r["name"],
            "transaction_date": str(r["transaction_date"]) if r["transaction_date"] else "",
            "delivery_date": str(r["delivery_date"]) if r["delivery_date"] else "",
            "custom_delivery_time": str(r["custom_delivery_time"] or ""),
            "customer_name": r["customer_name"] or "",
            "branch": r["branch"] or "",
            "custom_delivery_method": r["custom_delivery_method"] or "",
            "custom_recipient_name": r["custom_recipient_name"] or "",
            "status": r["status"] or "",
            "total_qty": flt(r["total_qty"]),
            "grand_total": flt(r["grand_total"]),
            "docstatus": int(r["docstatus"] or 0),
        }
        for r in order_rows
    ]

    return {
        "view": "orders",
        "date_range": {"from_date": from_date, "to_date": to_date},
        "summary": {
            "total_orders": total_count,
            "total_qty": flt(sum_row["total_qty"]),
            "total_amount": flt(sum_row["total_amount"]),
            "upcoming_count": int(sum_row["upcoming_count"] or 0),
        },
        "menu_recap": menu_recap,
        "orders": orders,
        "total_count": total_count,
        "page": page,
        "page_size": page_size,
        "has_more": (offset + len(orders)) < total_count,
    }


@frappe.whitelist()
def owner_preorder_detail(name=None):
    require_owner_access()
    name = name or frappe.form_dict.get("name")
    if not name:
        frappe.throw("Sales Order name is required")

    doc = frappe.get_doc("Sales Order", name)
    cashier = frappe.db.get_value("User", doc.owner, "full_name") or doc.owner
    branch = (
        (frappe.db.get_value("POS Profile", {"warehouse": doc.set_warehouse}, "name") if doc.get("set_warehouse") else "")
        or doc.get("set_warehouse")
        or ""
    )
    phone = (
        doc.get("contact_mobile")
        or doc.get("contact_phone")
        or doc.get("custom_recipient_phone")
        or (frappe.db.get_value("Customer", doc.customer, "mobile_no") if doc.customer else "")
        or ""
    )

    return {
        "name": doc.name,
        "doctype": doc.doctype,
        "transaction_date": str(doc.transaction_date or ""),
        "delivery_date": str(doc.delivery_date or ""),
        "custom_delivery_time": str(doc.get("custom_delivery_time") or ""),
        "status": doc.status or ("Draft" if doc.docstatus == 0 else "Submitted"),
        "docstatus": int(doc.docstatus or 0),
        "customer": doc.customer or "",
        "customer_name": doc.customer_name or doc.customer or "",
        "phone": phone,
        "branch": branch,
        "cashier": cashier,
        "custom_order_source": doc.get("custom_order_source") or "Takeaway",
        "custom_order_note": doc.get("custom_order_note") or "",
        "custom_delivery_method": doc.get("custom_delivery_method") or "",
        "custom_recipient_name": doc.get("custom_recipient_name") or "",
        "custom_recipient_phone": doc.get("custom_recipient_phone") or "",
        "custom_delivery_address": doc.get("custom_delivery_address") or doc.get("address_display") or "",
        "custom_delivery_location": doc.get("custom_delivery_location") or "",
        "items": [
            {
                "item_code": d.item_code,
                "item_name": d.item_name or d.item_code,
                "qty": flt(d.qty),
                "rate": flt(d.rate),
                "amount": flt(d.amount),
                "custom_item_note": d.get("custom_item_note") or "",
            }
            for d in doc.get("items", [])
        ],
        "net_total": flt(doc.get("total") or doc.get("net_total") or sum(flt(d.amount) for d in doc.get("items", []))),
        "discount_amount": flt(doc.get("discount_amount")),
        "grand_total": flt(doc.get("grand_total")),
    }


# ========================================
# EXPORT DATA & EXCEL ENDPOINTS
# ========================================

def _collect_export_payload():
    p = _get_filter_params()
    start_date, end_date = p["start_date"], p["end_date"]
    order_source_filter = p["order_source_filter"]
    pos_profile, warehouse = _resolve_branch(p["branch_filter"])

    pi_cl, pi_p = _build_inv_filters(pos_profile, warehouse, order_source_filter, "pi", True)
    si_cl, si_p = _build_inv_filters(pos_profile, warehouse, order_source_filter, "si", False)

    # 1. Daily sales by channel
    daily_sales_raw = frappe.db.sql(f"""
        SELECT posting_date, channel, COUNT(name) AS order_count, IFNULL(SUM(grand_total), 0) AS total_revenue
        FROM (
            SELECT pi.name, pi.posting_date,
                   COALESCE(NULLIF(pi.custom_order_source, ''), 'Dine In') AS channel, pi.grand_total
            FROM `tabPOS Invoice` pi
            WHERE pi.posting_date BETWEEN %s AND %s AND pi.docstatus = 1{pi_cl}
            UNION ALL
            SELECT si.name, si.posting_date,
                   COALESCE(NULLIF(si.custom_order_source, ''), 'Takeaway') AS channel, si.grand_total
            FROM `tabSales Invoice` si
            WHERE si.posting_date BETWEEN %s AND %s AND si.docstatus = 1 AND IFNULL(si.is_consolidated, 0) = 0{si_cl}
        ) combined
        GROUP BY posting_date, channel
        ORDER BY posting_date
    """, [start_date, end_date] + pi_p + [start_date, end_date] + si_p, as_dict=True)

    by_date = {}
    for row in daily_sales_raw:
        ds = str(row["posting_date"])
        entry = by_date.setdefault(ds, {"channels": {}, "total_orders": 0, "total_revenue": 0.0})
        entry["channels"][row["channel"]] = {
            "order_count": int(row["order_count"] or 0),
            "total_revenue": flt(row["total_revenue"]),
        }
        entry["total_orders"] += int(row["order_count"] or 0)
        entry["total_revenue"] += flt(row["total_revenue"])

    channel_order = ["Dine In", "GoFood", "GrabFood", "ShopeeFood", "Takeaway"]
    daily_sales_export = []
    cur = _parse_date(start_date)
    end_dt = _parse_date(end_date)
    while cur <= end_dt:
        ds = cur.isoformat()
        d_data = by_date.get(ds, {"channels": {}, "total_orders": 0, "total_revenue": 0.0})
        for ch in channel_order:
            ch_data = d_data["channels"].get(ch, {"order_count": 0, "total_revenue": 0.0})
            daily_sales_export.append({
                "date": ds,
                "channel": ch,
                "order_count": ch_data["order_count"],
                "total_revenue": ch_data["total_revenue"],
                "daily_total_orders": d_data["total_orders"],
                "daily_total_revenue": d_data["total_revenue"],
            })
        cur += datetime.timedelta(days=1)

    # 2. Product performance
    total_sales, _ = _query_period_sales(start_date, end_date, pos_profile, warehouse, order_source_filter)
    products = _query_product_intelligence(
        start_date, end_date, pos_profile, warehouse, order_source_filter, total_sales, docstatus_filter="submitted"
    )
    for prod in products:
        prod["revenue_before_discount"] = prod["total_revenue"]
        prod["revenue_after_discount"] = prod["total_revenue"]

    # 3. Category performance (from filtered products so order_source_filter applies)
    cat_map = {}
    for prod in products:
        grp = prod["item_group"] or "Uncategorized"
        cat_map[grp] = cat_map.get(grp, 0.0) + flt(prod["total_revenue"])
    category_performance = sorted(
        [{"item_group": k, "total_sales": v} for k, v in cat_map.items()],
        key=lambda x: x["total_sales"],
        reverse=True,
    )

    # 4. Stock analysis
    stock_where = "WHERE i.disabled = 0"
    stock_params = []
    if warehouse:
        stock_where += " AND b.warehouse = %s"
        stock_params.append(warehouse)
    stock_raw = frappe.db.sql(f"""
        SELECT b.item_code, i.item_name, b.warehouse, b.actual_qty, b.valuation_rate
        FROM `tabBin` b
        LEFT JOIN `tabItem` i ON i.name = b.item_code
        {stock_where}
        ORDER BY b.actual_qty ASC
    """, stock_params, as_dict=True)

    out_of_stock, low_stock = [], []
    for s in stock_raw:
        ch = detect_channel(s["item_code"])
        entry = {
            "item_code": s["item_code"],
            "item_name": f"{s['item_name']} ({ch})",
            "warehouse": s["warehouse"],
            "current_stock": flt(s["actual_qty"]),
            "channel": ch,
        }
        if flt(s["actual_qty"]) <= 0:
            out_of_stock.append(entry)
        elif flt(s["actual_qty"]) <= 5:
            low_stock.append(entry)

    # 5. Customer & menu breakdown
    pi_item_cl, pi_item_p = _build_item_filters(pos_profile, warehouse, order_source_filter, "pii", "pi", True)
    si_item_cl, si_item_p = _build_item_filters(pos_profile, warehouse, order_source_filter, "sii", "si", False)
    cust_raw = frappe.db.sql(f"""
        SELECT posting_date, customer_name, item_name, SUM(qty) AS total_qty
        FROM (
            SELECT pi.posting_date,
                   IFNULL(NULLIF(pi.customer_name, ''), IFNULL(NULLIF(pi.customer, ''), 'Tanpa Nama')) AS customer_name,
                   IFNULL(NULLIF(i.item_name, ''), pii.item_code) AS item_name, pii.qty
            FROM `tabPOS Invoice Item` pii
            INNER JOIN `tabPOS Invoice` pi ON pi.name = pii.parent
            LEFT JOIN `tabItem` i ON i.name = pii.item_code
            WHERE pi.posting_date BETWEEN %s AND %s AND pi.docstatus = 1{pi_item_cl}
            UNION ALL
            SELECT si.posting_date,
                   IFNULL(NULLIF(si.customer_name, ''), IFNULL(NULLIF(si.customer, ''), 'Tanpa Nama')) AS customer_name,
                   IFNULL(NULLIF(i.item_name, ''), sii.item_code) AS item_name, sii.qty
            FROM `tabSales Invoice Item` sii
            INNER JOIN `tabSales Invoice` si ON si.name = sii.parent
            LEFT JOIN `tabItem` i ON i.name = sii.item_code
            WHERE si.posting_date BETWEEN %s AND %s AND si.docstatus = 1 AND IFNULL(si.is_consolidated, 0) = 0{si_item_cl}
        ) combined
        GROUP BY posting_date, customer_name, item_name
        ORDER BY posting_date, customer_name, item_name
    """, [start_date, end_date] + pi_item_p + [start_date, end_date] + si_item_p, as_dict=True)

    customer_sales_breakdown = [
        {
            "posting_date": str(r["posting_date"]),
            "customer_name": r["customer_name"],
            "item_name": r["item_name"],
            "total_qty": int(r["total_qty"] or 0),
        }
        for r in cust_raw
    ]

    return {
        "filter_type": p["filter_type"],
        "order_source_filter": order_source_filter,
        "branch_filter": p["branch_filter"] if pos_profile else "all",
        "date_range": {"start_date": start_date, "end_date": end_date},
        "daily_sales_export": daily_sales_export,
        "product_intelligence": products,
        "category_performance": category_performance,
        "stock_analysis": {
            "out_of_stock_items": out_of_stock,
            "low_stock_items": low_stock,
        },
        "customer_sales_breakdown": customer_sales_breakdown,
    }


@frappe.whitelist()
def export_data():
    require_owner_access()
    return _collect_export_payload()


# ========================================
# REPORT B: QTY PRODUK TERJUAL
# REPORT A: PENJUALAN BERDASARKAN BAHAN BAKU
# ========================================

ONLINE_CHANNELS = ("GoFood", "GrabFood", "ShopeeFood")


def _load_bundle_map():
    rows = frappe.get_all("Product Bundle Item", fields=["parent", "item_code", "qty", "uom"])
    bundle_map = {}
    for r in rows:
        bundle_map.setdefault(r["parent"], []).append(
            {"item_code": r["item_code"], "qty": flt(r["qty"]), "uom": r.get("uom") or ""}
        )
    return bundle_map


def _get_item_buying_cost_map(item_codes, bundle_map=None):
    """Resolve buying cost: Standard Buying Item Price -> valuation_rate -> last_purchase_rate -> bundle sum -> 0."""
    needed = set(item_codes or [])
    if bundle_map:
        for code in list(needed):
            for comp in bundle_map.get(code, []):
                needed.add(comp["item_code"])
    if not needed:
        return {}

    codes_tuple = tuple(needed)
    buying_price_rows = frappe.db.sql(
        """
        SELECT item_code, price_list_rate
        FROM `tabItem Price`
        WHERE buying = 1
          AND price_list = 'Standard Buying'
          AND item_code IN %s
          AND (valid_from IS NULL OR valid_from <= CURDATE())
          AND (valid_upto IS NULL OR valid_upto >= CURDATE())
        ORDER BY valid_from ASC, modified ASC
        """,
        (codes_tuple,),
        as_dict=True,
    )
    bp_map = {r["item_code"]: flt(r["price_list_rate"]) for r in buying_price_rows if flt(r["price_list_rate"]) > 0}

    meta_rows = frappe.db.sql(
        """
        SELECT name, IFNULL(valuation_rate, 0) AS valuation_rate, IFNULL(last_purchase_rate, 0) AS last_purchase_rate
        FROM `tabItem`
        WHERE name IN %s
        """,
        (codes_tuple,),
        as_dict=True,
    )
    meta_map = {r["name"]: r for r in meta_rows}

    def _unit_cost(code):
        if bp_map.get(code, 0) > 0:
            return bp_map[code]
        m = meta_map.get(code) or {}
        if flt(m.get("valuation_rate")) > 0:
            return flt(m.get("valuation_rate"))
        if flt(m.get("last_purchase_rate")) > 0:
            return flt(m.get("last_purchase_rate"))
        return 0.0

    costs = {}
    for code in item_codes or []:
        c = _unit_cost(code)
        if c <= 0 and bundle_map and code in bundle_map:
            bundle_sum = sum(flt(comp["qty"]) * _unit_cost(comp["item_code"]) for comp in bundle_map[code])
            c = flt(bundle_sum)
        costs[code] = flt(c)
    return costs


def _query_product_sales_report_data(start_date, end_date, pos_profile, warehouse, order_source_filter):
    from custom_erp.api.pos import _clean_item_group, _extract_base_item_code, _get_branch_names

    pi_cl, pi_p = _build_item_filters(pos_profile, warehouse, order_source_filter, "pii", "pi", True)
    si_cl, si_p = _build_item_filters(pos_profile, warehouse, order_source_filter, "sii", "si", False)
    pi_ch = _build_item_channel_expr("pii", "pi", "Dine In")
    si_ch = _build_item_channel_expr("sii", "si", "Takeaway")

    raw_rows = frappe.db.sql(f"""
        SELECT
            item_code,
            IFNULL(NULLIF(item_name, ''), item_code) AS item_name,
            IFNULL(NULLIF(item_group, ''), 'Uncategorized') AS item_group,
            IFNULL(custom_base_item_code, '') AS custom_base_item_code,
            IFNULL(custom_display_category, '') AS custom_display_category,
            channel,
            SUM(qty) AS qty,
            SUM(qty * rate) AS revenue,
            SUM(CASE WHEN price_list_rate > 0 AND ABS(rate - price_list_rate) >= 0.01
                     THEN (rate - price_list_rate) * qty ELSE 0 END) AS override_diff
        FROM (
            SELECT
                pii.item_code,
                COALESCE(NULLIF(i.item_name, ''), pii.item_name, pii.item_code) AS item_name,
                i.item_group,
                i.custom_base_item_code,
                i.custom_display_category,
                ({pi_ch}) AS channel,
                pii.qty,
                pii.rate,
                IFNULL(pii.price_list_rate, 0) AS price_list_rate
            FROM `tabPOS Invoice Item` pii
            INNER JOIN `tabPOS Invoice` pi ON pi.name = pii.parent
            LEFT JOIN `tabItem` i ON i.name = pii.item_code
            WHERE pi.posting_date BETWEEN %s AND %s AND pi.docstatus = 1{pi_cl}
            UNION ALL
            SELECT
                sii.item_code,
                COALESCE(NULLIF(i.item_name, ''), sii.item_name, sii.item_code) AS item_name,
                i.item_group,
                i.custom_base_item_code,
                i.custom_display_category,
                ({si_ch}) AS channel,
                sii.qty,
                sii.rate,
                IFNULL(sii.price_list_rate, 0) AS price_list_rate
            FROM `tabSales Invoice Item` sii
            INNER JOIN `tabSales Invoice` si ON si.name = sii.parent
            LEFT JOIN `tabItem` i ON i.name = sii.item_code
            WHERE si.posting_date BETWEEN %s AND %s AND si.docstatus = 1 AND IFNULL(si.is_consolidated, 0) = 0{si_cl}
        ) combined
        GROUP BY item_code, item_name, item_group, custom_base_item_code, custom_display_category, channel
    """, [start_date, end_date] + pi_p + [start_date, end_date] + si_p, as_dict=True)

    branch_names = _get_branch_names()
    bundle_map = _load_bundle_map()
    all_codes = {r["item_code"] for r in raw_rows}
    for r in raw_rows:
        bc = _extract_base_item_code(r["item_code"], override=r.get("custom_base_item_code"))
        if bc:
            all_codes.add(bc)
    cost_map = _get_item_buying_cost_map(all_codes, bundle_map=bundle_map)

    grouped = {}
    for r in raw_rows:
        base_code = _extract_base_item_code(r["item_code"], override=r.get("custom_base_item_code")) or r["item_code"]
        clean_group = _clean_item_group(
            r["item_group"], branch_names=branch_names, override=r.get("custom_display_category")
        ) or "Uncategorized"
        key = base_code.strip().upper()
        if key not in grouped:
            unit_buy = cost_map.get(base_code) or cost_map.get(r["item_code"]) or 0.0
            grouped[key] = {
                "item_code": base_code,
                "item_name": r["item_name"] or base_code,
                "item_group": clean_group,
                "qty_sold": 0.0,
                "buying_price": flt(unit_buy),
                "online_qty": 0.0,
                "online_revenue": 0.0,
                "store_qty": 0.0,
                "store_revenue": 0.0,
                "override_diff_total": 0.0,
            }
        g = grouped[key]
        qty = flt(r["qty"])
        rev = flt(r["revenue"])
        g["qty_sold"] += qty
        g["override_diff_total"] += flt(r["override_diff"])
        if r["channel"] in ONLINE_CHANNELS:
            g["online_qty"] += qty
            g["online_revenue"] += rev
        else:
            g["store_qty"] += qty
            g["store_revenue"] += rev

    rows = []
    total_qty = 0.0
    total_buying_cost = 0.0
    total_online_sales = 0.0
    total_store_sales = 0.0

    for g in grouped.values():
        qty_sold = flt(g["qty_sold"])
        buying_price = flt(g["buying_price"])
        subtotal = flt(qty_sold * buying_price)
        online_unit_price = flt(g["online_revenue"] / g["online_qty"]) if g["online_qty"] > 0 else 0.0
        store_unit_price = flt(g["store_revenue"] / g["store_qty"]) if g["store_qty"] > 0 else 0.0
        total_qty += qty_sold
        total_buying_cost += subtotal
        total_online_sales += g["online_revenue"]
        total_store_sales += g["store_revenue"]
        rows.append(
            {
                "item_code": g["item_code"],
                "item_name": g["item_name"],
                "item_group": g["item_group"],
                "qty_sold": qty_sold,
                "buying_price": buying_price,
                "subtotal": subtotal,
                "online_qty": flt(g["online_qty"]),
                "online_revenue": flt(g["online_revenue"]),
                "online_unit_price": online_unit_price,
                "store_qty": flt(g["store_qty"]),
                "store_revenue": flt(g["store_revenue"]),
                "store_unit_price": store_unit_price,
                "total_revenue": flt(g["online_revenue"] + g["store_revenue"]),
                "override_diff_total": flt(g["override_diff_total"]),
            }
        )

    rows.sort(key=lambda x: (x["item_name"] or "").lower())
    return {
        "date_range": {"start_date": start_date, "end_date": end_date},
        "summary": {
            "total_qty": total_qty,
            "total_buying_cost": total_buying_cost,
            "total_online_sales": total_online_sales,
            "total_store_sales": total_store_sales,
            "total_revenue": total_online_sales + total_store_sales,
            "product_count": len(rows),
        },
        "rows": rows,
    }


@frappe.whitelist()
def owner_product_sales_report():
    require_owner_access()
    p = _get_filter_params()
    pos_profile, warehouse = _resolve_branch(p["branch_filter"])
    return _query_product_sales_report_data(
        p["start_date"], p["end_date"], pos_profile, warehouse, p["order_source_filter"]
    )


def _query_raw_material_report_data(start_date, end_date, pos_profile, warehouse, order_source_filter):
    from custom_erp.api.pos import BRANCH_PREFIX_RE

    pi_cl, pi_p = _build_item_filters(pos_profile, warehouse, order_source_filter, "pii", "pi", True)
    si_cl, si_p = _build_item_filters(pos_profile, warehouse, order_source_filter, "sii", "si", False)

    inv_items = frappe.db.sql(f"""
        SELECT
            parent,
            doctype,
            branch,
            item_code,
            COALESCE(NULLIF(item_name, ''), item_code) AS item_name,
            IFNULL(is_stock_item, 0) AS is_stock_item,
            SUM(qty) AS qty
        FROM (
            SELECT
                pi.name AS parent,
                'POS Invoice' AS doctype,
                IFNULL(pi.pos_profile, '') AS branch,
                pii.item_code,
                COALESCE(NULLIF(i.item_name, ''), pii.item_name, pii.item_code) AS item_name,
                IFNULL(i.is_stock_item, 0) AS is_stock_item,
                pii.qty
            FROM `tabPOS Invoice Item` pii
            INNER JOIN `tabPOS Invoice` pi ON pi.name = pii.parent
            LEFT JOIN `tabItem` i ON i.name = pii.item_code
            WHERE pi.posting_date BETWEEN %s AND %s AND pi.docstatus = 1{pi_cl}
            UNION ALL
            SELECT
                si.name AS parent,
                'Sales Invoice' AS doctype,
                COALESCE(NULLIF(si.pos_profile, ''), NULLIF(pp.name, ''), IFNULL(si.set_warehouse, '')) AS branch,
                sii.item_code,
                COALESCE(NULLIF(i.item_name, ''), sii.item_name, sii.item_code) AS item_name,
                IFNULL(i.is_stock_item, 0) AS is_stock_item,
                sii.qty
            FROM `tabSales Invoice Item` sii
            INNER JOIN `tabSales Invoice` si ON si.name = sii.parent
            LEFT JOIN `tabPOS Profile` pp ON pp.warehouse = si.set_warehouse
            LEFT JOIN `tabItem` i ON i.name = sii.item_code
            WHERE si.posting_date BETWEEN %s AND %s AND si.docstatus = 1 AND IFNULL(si.is_consolidated, 0) = 0{si_cl}
        ) combined
        GROUP BY parent, doctype, branch, item_code, item_name, is_stock_item
    """, [start_date, end_date] + pi_p + [start_date, end_date] + si_p, as_dict=True)

    # Fetch packed items grouped ONCE per (parent, parent_item, item_code) to avoid duplicate inflation
    inv_names = list({r["parent"] for r in inv_items})
    packed_map = {}
    if inv_names:
        chunk_size = 500
        for i in range(0, len(inv_names), chunk_size):
            chunk = tuple(inv_names[i : i + chunk_size])
            p_rows = frappe.db.sql(
                """
                SELECT parent, parent_item, item_code, SUM(qty) AS qty
                FROM `tabPacked Item`
                WHERE parent IN %s
                GROUP BY parent, parent_item, item_code
                """,
                (chunk,),
                as_dict=True,
            )
            for pr in p_rows:
                packed_map.setdefault((pr["parent"], pr["parent_item"]), []).append(
                    {"item_code": pr["item_code"], "qty": flt(pr["qty"])}
                )

    bundle_map = _load_bundle_map()

    materials = {}
    total_menus_sold = 0.0

    def _ensure_material(raw_code, normalize=True):
        code = (raw_code or "").strip()
        norm_code = (BRANCH_PREFIX_RE.sub("", code) or code) if normalize else code
        entry = materials.setdefault(
            norm_code,
            {
                "item_code": norm_code,
                "raw_codes": set(),
                "opening_stock": 0.0,
                "qty_used": 0.0,
                "stock_in": 0.0,
                "stock_out": 0.0,
                "branch_used": {},
                "branch_sle_out": {},
                "menus": {},
            },
        )
        entry["raw_codes"].add(code)
        return entry

    def _add_material(raw_code, used_qty, menu_name, menu_qty, branch=""):
        entry = _ensure_material(raw_code)
        entry["qty_used"] += flt(used_qty)
        if branch:
            entry["branch_used"][branch] = entry["branch_used"].get(branch, 0.0) + flt(used_qty)
        mkey = (menu_name or "").strip() or "Menu"
        m_entry = entry["menus"].setdefault(mkey, {"item_name": mkey, "menu_qty": 0.0, "material_qty": 0.0})
        m_entry["menu_qty"] += flt(menu_qty)
        m_entry["material_qty"] += flt(used_qty)

    for row in inv_items:
        parent = row["parent"]
        code = row["item_code"]
        branch = row.get("branch") or ""
        menu_name = row["item_name"] or code
        sold_qty = flt(row["qty"])
        if sold_qty <= 0:
            continue
        total_menus_sold += sold_qty

        packed_comps = packed_map.get((parent, code))
        if packed_comps:
            for comp in packed_comps:
                _add_material(comp["item_code"], comp["qty"], menu_name, sold_qty, branch)
        elif code in bundle_map:
            for comp in bundle_map[code]:
                _add_material(comp["item_code"], sold_qty * flt(comp["qty"]), menu_name, sold_qty, branch)
        elif int(row.get("is_stock_item") or 0) == 1:
            _add_material(code, sold_qty, menu_name, sold_qty, branch)

    # Stock Ledger Entry movements (Stok Masuk / Stok Keluar from Stock Entries, etc.)
    wh_to_branch = {}
    for bp in frappe.get_all("POS Profile", filters={"disabled": 0}, fields=["name", "warehouse"]):
        if bp.get("warehouse"):
            wh_to_branch[bp["warehouse"]] = bp["name"]

    sle_where = "sle.is_cancelled = 0 AND sle.posting_date BETWEEN %s AND %s"
    sle_params = [start_date, end_date]
    if warehouse:
        sle_where += " AND sle.warehouse = %s"
        sle_params.append(warehouse)
    sle_rows = frappe.db.sql(
        f"""
        SELECT
            sle.item_code,
            sle.warehouse,
            IFNULL(SUM(CASE WHEN sle.voucher_type = 'Stock Entry' OR sle.actual_qty > 0 THEN sle.actual_qty ELSE 0 END), 0) AS stock_in,
            IFNULL(SUM(CASE WHEN sle.actual_qty < 0 THEN ABS(sle.actual_qty) ELSE 0 END), 0) AS stock_out
        FROM `tabStock Ledger Entry` sle
        WHERE {sle_where}
        GROUP BY sle.item_code, sle.warehouse
        """,
        sle_params,
        as_dict=True,
    )
    for sr in sle_rows:
        s_in = flt(sr["stock_in"])
        s_out = flt(sr["stock_out"])
        if s_in == 0 and s_out == 0:
            continue
        entry = _ensure_material(sr["item_code"])
        entry["stock_in"] += s_in
        entry["stock_out"] += s_out
        b_name = wh_to_branch.get(sr.get("warehouse"))
        if b_name and s_out > 0:
            entry["branch_sle_out"][b_name] = entry["branch_sle_out"].get(b_name, 0.0) + s_out

    # Opening Stock (Stok Kemarin: net SLE qty strictly before start_date)
    op_where = "sle.is_cancelled = 0 AND sle.posting_date < %s"
    op_params = [start_date]
    if warehouse:
        op_where += " AND sle.warehouse = %s"
        op_params.append(warehouse)
    op_rows = frappe.db.sql(
        f"""
        SELECT sle.item_code, IFNULL(SUM(sle.actual_qty), 0) AS qty
        FROM `tabStock Ledger Entry` sle
        INNER JOIN `tabWarehouse` w ON w.name = sle.warehouse AND w.is_group = 0
        WHERE {op_where}
        GROUP BY sle.item_code
        """,
        op_params,
        as_dict=True,
    )
    for op in op_rows:
        op_qty = flt(op["qty"])
        if op_qty == 0:
            continue
        entry = _ensure_material(op["item_code"])
        entry["opening_stock"] += op_qty

    # Stok Sebelumnya = Real Stok kemarin (hitungan kasir); kalau belum diisi, angka sistem
    from_real = set()
    if pos_profile:
        yesterday = _parse_date(start_date) - datetime.timedelta(days=1)
        prev_real = {}
        for br in frappe.get_all(
            "Branch Daily Stock",
            filters={"posting_date": yesterday.isoformat(), "pos_profile": pos_profile, "has_real_stock": 1},
            fields=["item_code", "real_stock"],
        ):
            code = _norm_code(br["item_code"])
            prev_real[code] = prev_real.get(code, 0.0) + flt(br["real_stock"])
        for code, qty in prev_real.items():
            _ensure_material(code, normalize=False)["opening_stock"] = qty
            from_real.add(code)

    # Manual daily stock opname entries (Real Stok, Stok Rusak, Stok Terbuang, Catatan)
    bds_where = "posting_date = %s"
    bds_params = [end_date]
    if pos_profile:
        bds_where += " AND pos_profile = %s"
        bds_params.append(pos_profile)
    bds_rows = frappe.db.sql(
        f"""
        SELECT item_code, pos_profile, real_stock, has_real_stock, damaged_qty, wasted_qty, notes
        FROM `tabBranch Daily Stock`
        WHERE {bds_where}
        ORDER BY pos_profile ASC
        """,
        bds_params,
        as_dict=True,
    )
    bds_map = {}
    for br in bds_rows:
        raw_bds_code = (br["item_code"] or "").strip()
        if raw_bds_code in materials:
            entry = materials[raw_bds_code]
        else:
            stripped = BRANCH_PREFIX_RE.sub("", raw_bds_code) or raw_bds_code
            if stripped in materials:
                entry = materials[stripped]
            else:
                entry = _ensure_material(raw_bds_code, normalize=False)
        norm_code = entry["item_code"]
        agg = bds_map.setdefault(
            norm_code,
            {"has_real_stock": False, "real_stock": 0.0, "damaged_qty": 0.0, "wasted_qty": 0.0, "notes_list": []},
        )
        if int(br.get("has_real_stock") or 0) == 1:
            agg["has_real_stock"] = True
            agg["real_stock"] += flt(br.get("real_stock"))
        agg["damaged_qty"] += flt(br.get("damaged_qty"))
        agg["wasted_qty"] += flt(br.get("wasted_qty"))
        note_txt = (br.get("notes") or "").strip()
        if note_txt:
            if pos_profile:
                agg["notes_list"].append(note_txt)
            else:
                b_lbl = (br.get("pos_profile") or "").replace("POS - ", "").strip() or br.get("pos_profile") or ""
                agg["notes_list"].append(f"{b_lbl}: {note_txt}" if b_lbl else note_txt)

    if not materials:
        return {
            "date_range": {"start_date": start_date, "end_date": end_date},
            "branches": [],
            "summary": {
                "total_materials": 0,
                "total_opening_stock": 0.0,
                "total_qty_used": 0.0,
                "total_stock_in": 0.0,
                "total_stock_out": 0.0,
                "total_system_stock": 0.0,
                "total_damaged_qty": 0.0,
                "total_wasted_qty": 0.0,
                "filled_real_count": 0,
                "total_menus_sold": 0.0,
                "total_material_cost": 0.0,
            },
            "rows": [],
        }

    all_mat_codes = set(materials.keys())
    for m in materials.values():
        all_mat_codes.update(m["raw_codes"])

    branches_meta = []
    if not warehouse:
        active_profiles = frappe.get_all(
            "POS Profile", filters={"disabled": 0}, fields=["name", "warehouse"], order_by="name asc"
        )
        branches_meta = [
            {
                "pos_profile": bp["name"],
                "label": bp["name"].replace("POS - ", "").strip() or bp["name"],
                "warehouse": bp["warehouse"],
            }
            for bp in active_profiles
            if bp.get("warehouse")
        ]

    meta_map = {}
    stock_map = {}
    wh_stock_map = {}
    if all_mat_codes:
        codes_tuple = tuple(all_mat_codes)
        for it in frappe.db.sql(
            "SELECT name, item_name, stock_uom FROM `tabItem` WHERE name IN %s",
            (codes_tuple,),
            as_dict=True,
        ):
            meta_map[it["name"]] = it

        if warehouse:
            bin_rows = frappe.db.sql(
                """
                SELECT item_code, SUM(actual_qty) AS qty
                FROM `tabBin`
                WHERE warehouse = %s AND item_code IN %s
                GROUP BY item_code
                """,
                (warehouse, codes_tuple),
                as_dict=True,
            )
            stock_map = {b["item_code"]: flt(b["qty"]) for b in bin_rows}
        else:
            bin_rows = frappe.db.sql(
                """
                SELECT b.item_code, b.warehouse, SUM(b.actual_qty) AS qty
                FROM `tabBin` b
                INNER JOIN `tabWarehouse` w ON w.name = b.warehouse AND w.is_group = 0
                WHERE b.item_code IN %s
                GROUP BY b.item_code, b.warehouse
                """,
                (codes_tuple,),
                as_dict=True,
            )
            for b in bin_rows:
                ic = b["item_code"]
                q = flt(b["qty"])
                stock_map[ic] = stock_map.get(ic, 0.0) + q
                wh_stock_map.setdefault(ic, {})[b["warehouse"]] = wh_stock_map.get(ic, {}).get(b["warehouse"], 0.0) + q

    cost_map = _get_item_buying_cost_map(all_mat_codes)

    rows = []
    total_opening_stock = 0.0
    total_qty_used = 0.0
    total_stock_in = 0.0
    total_stock_out = 0.0
    total_system_stock = 0.0
    total_damaged_qty = 0.0
    total_wasted_qty = 0.0
    filled_real_count = 0
    total_material_cost = 0.0
    for norm_code, data in materials.items():
        meta = meta_map.get(norm_code) or next(
            (meta_map[rc] for rc in data["raw_codes"] if rc in meta_map), {}
        )
        buying_price = cost_map.get(norm_code) or next(
            (cost_map[rc] for rc in data["raw_codes"] if cost_map.get(rc, 0) > 0), 0.0
        )
        current_stock = stock_map.get(norm_code, 0.0)
        if current_stock == 0.0:
            current_stock = sum(stock_map.get(rc, 0.0) for rc in data["raw_codes"] if rc != norm_code)

        branch_stocks = {}
        branch_out = {}
        if branches_meta:
            for bm in branches_meta:
                bp_name = bm["pos_profile"]
                wh = bm["warehouse"]
                b_qty = wh_stock_map.get(norm_code, {}).get(wh, 0.0)
                if b_qty == 0.0:
                    b_qty = sum(
                        wh_stock_map.get(rc, {}).get(wh, 0.0)
                        for rc in data["raw_codes"]
                        if rc != norm_code
                    )
                branch_stocks[bp_name] = flt(b_qty)
                b_used = flt(data["branch_used"].get(bp_name, 0.0))
                branch_out[bp_name] = b_used

        opening_stock = flt(data["opening_stock"])
        qty_used = flt(data["qty_used"])
        stock_in = flt(data["stock_in"])
        stock_out = qty_used
        system_stock = flt(opening_stock + stock_in - stock_out)

        bds = bds_map.get(norm_code) or {
            "has_real_stock": False,
            "real_stock": 0.0,
            "damaged_qty": 0.0,
            "wasted_qty": 0.0,
            "notes_list": [],
        }
        has_real_stock = bool(bds["has_real_stock"])
        real_stock = flt(bds["real_stock"]) if has_real_stock else None
        variance = flt(system_stock - real_stock) if has_real_stock else None
        damaged_qty = flt(bds["damaged_qty"])
        wasted_qty = flt(bds["wasted_qty"])
        notes = "; ".join(bds["notes_list"])

        total_cost = flt(qty_used * buying_price)
        total_opening_stock += opening_stock
        total_qty_used += qty_used
        total_stock_in += stock_in
        total_stock_out += stock_out
        total_system_stock += system_stock
        total_damaged_qty += damaged_qty
        total_wasted_qty += wasted_qty
        if has_real_stock:
            filled_real_count += 1
        total_material_cost += total_cost

        menu_breakdown = sorted(
            data["menus"].values(), key=lambda x: x["material_qty"], reverse=True
        )
        rows.append(
            {
                "item_code": norm_code,
                "item_name": meta.get("item_name") or norm_code,
                "uom": meta.get("stock_uom") or "Nos",
                "opening_stock": opening_stock,
                "opening_from_real": norm_code in from_real,
                "qty_used": qty_used,
                "stock_in": stock_in,
                "stock_out": stock_out,
                "system_stock": system_stock,
                "real_stock": real_stock,
                "has_real_stock": has_real_stock,
                "variance": variance,
                "damaged_qty": damaged_qty,
                "wasted_qty": wasted_qty,
                "notes": notes,
                "buying_price": flt(buying_price),
                "total_cost": total_cost,
                "current_stock": flt(current_stock),
                "branch_stocks": branch_stocks,
                "branch_out": branch_out,
                "menu_count": len(menu_breakdown),
                "menu_breakdown": menu_breakdown,
            }
        )

    rows.sort(key=lambda x: (x["stock_out"], x["stock_in"], x["opening_stock"]), reverse=True)
    return {
        "date_range": {"start_date": start_date, "end_date": end_date},
        "branches": branches_meta,
        "summary": {
            "total_materials": len(rows),
            "total_opening_stock": total_opening_stock,
            "total_qty_used": total_qty_used,
            "total_stock_in": total_stock_in,
            "total_stock_out": total_stock_out,
            "total_system_stock": total_system_stock,
            "total_damaged_qty": total_damaged_qty,
            "total_wasted_qty": total_wasted_qty,
            "filled_real_count": filled_real_count,
            "total_menus_sold": total_menus_sold,
            "total_material_cost": total_material_cost,
        },
        "rows": rows,
    }


@frappe.whitelist()
def owner_raw_material_report():
    require_owner_access()
    p = _get_filter_params()
    pos_profile, warehouse = _resolve_branch(p["branch_filter"])
    data = _query_raw_material_report_data(
        p["start_date"], p["end_date"], pos_profile, warehouse, p["order_source_filter"]
    )
    return _build_stock_sheet(data, str(p["start_date"]), str(p["end_date"]), warehouse)


def _norm_code(code):
    from custom_erp.api.pos import BRANCH_PREFIX_RE

    return BRANCH_PREFIX_RE.sub("", code) or code


def _kirim_map(warehouse, date, codes):
    """Net qty dari Stock Entry per item di satu gudang pada satu tanggal."""
    if not codes:
        return {}
    # FOR UPDATE: baca data terbaru, supaya dua simpan beruntun tidak tercatat dobel
    rows = frappe.db.sql(
        """
        SELECT item_code, actual_qty FROM `tabStock Ledger Entry`
        WHERE is_cancelled = 0 AND voucher_type = 'Stock Entry'
          AND warehouse = %s AND posting_date = %s AND item_code IN %s
        FOR UPDATE
        """,
        (warehouse, date, tuple(codes)),
        as_dict=True,
    )
    out = {}
    for r in rows:
        out[r["item_code"]] = out.get(r["item_code"], 0.0) + flt(r["actual_qty"])
    return out


def _preorder_qty(date_from, date_to, warehouse):
    """Pre-order per bahan (menu bundle dipecah) menurut tanggal kirim. Return {kode: [qty, qty_pepes]}."""
    wh_clause = " AND so.set_warehouse = %s" if warehouse else ""
    params = [date_from, date_to] + ([warehouse] if warehouse else [])
    items = frappe.db.sql(
        f"""
        SELECT soi.item_code, soi.item_name, SUM(soi.qty) AS qty
        FROM `tabSales Order Item` soi
        INNER JOIN `tabSales Order` so ON so.name = soi.parent
        WHERE so.docstatus IN (0, 1) AND so.status NOT IN ('Cancelled', 'Closed')
          AND so.delivery_date BETWEEN %s AND %s{wh_clause}
        GROUP BY soi.item_code, soi.item_name
        """,
        params,
        as_dict=True,
    )
    bundle_map = _load_bundle_map()
    out = {}
    for it in items:
        # ponytail: Pepes Ikan dikenali dari nama; pakai field di Item kalau nanti ada menu H-2 lain
        is_pepes = "pepes ikan" in (it["item_name"] or "").lower()
        for comp in bundle_map.get(it["item_code"]) or [{"item_code": it["item_code"], "qty": 1}]:
            entry = out.setdefault(_norm_code(comp["item_code"]), [0.0, 0.0])
            qty = flt(it["qty"]) * flt(comp["qty"])
            entry[0] += qty
            if is_pepes:
                entry[1] += qty
    return out


def _build_stock_sheet(data, start_date, end_date, warehouse):
    """Lengkapi laporan jadi lembar isian: semua bahan baku tampil, Stok Kirim, dan Pre-Order."""
    group_filter = "item_group = 'Bahan Baku'"
    args = []
    if not frappe.db.exists("Item", {"disabled": 0, "is_stock_item": 1, "item_group": "Bahan Baku"}):
        group_filter = "item_group LIKE %s"
        parts = (warehouse or "").split(" - ")
        args = [f"{parts[1]} - Bahan Baku" if len(parts) > 1 else "% - Bahan Baku"]
    catalog = frappe.db.sql(
        f"SELECT name, item_name, stock_uom FROM `tabItem` WHERE disabled = 0 AND is_stock_item = 1 AND {group_filter}",
        args,
        as_dict=True,
    )

    rows = {r["item_code"]: r for r in data["rows"]}
    for it in catalog:
        code = _norm_code(it["name"])
        row = rows.get(code)
        if not row:
            row = rows[code] = {
                "item_code": code, "item_name": it["item_name"], "uom": it["stock_uom"],
                "opening_stock": 0.0, "stock_in": 0.0, "stock_out": 0.0, "system_stock": 0.0,
                "has_real_stock": False, "real_stock": None, "variance": None,
                "damaged_qty": 0.0, "wasted_qty": 0.0, "menu_breakdown": [], "menu_count": 0,
            }
        row["kirim_code"] = it["name"]

    single_day = start_date == end_date
    editable = bool(warehouse) and single_day and start_date == str(frappe.utils.today())
    for r in rows.values():
        r.setdefault("kirim_code", r["item_code"] if frappe.db.exists("Item", r["item_code"]) else None)

    kirim = _kirim_map(warehouse, start_date, [r["kirim_code"] for r in rows.values() if r["kirim_code"]]) if editable else {}
    po = _preorder_qty(start_date, end_date, warehouse)
    lusa = str(_parse_date(start_date) + datetime.timedelta(days=2))
    po_lusa = _preorder_qty(lusa, lusa, warehouse) if single_day else {}

    for code, r in rows.items():
        r["kirim"] = kirim.get(r["kirim_code"], 0.0) if editable else r["stock_in"]
        r["po_qty"] = po.get(code, [0.0, 0.0])[0]
        later = po_lusa.get(code, [0.0, 0.0])
        r["po_lusa_qty"] = later[0] if "pepes ikan" in (r["item_name"] or "").lower() else later[1]

    data["rows"] = sorted(rows.values(), key=lambda r: (r["item_name"] or "").lower())
    data["editable"] = editable
    return data


@frappe.whitelist()
def owner_set_stock_kirim(pos_profile=None, item_code=None, qty=None, from_warehouse=None):
    """Owner mengetik total Stok Kirim hari ini; yang dicatat ke Stock Entry hanya selisihnya."""
    require_owner_access()
    _, warehouse = _resolve_branch(pos_profile)
    if not warehouse:
        frappe.throw("Pilih satu cabang terlebih dahulu.")
    if from_warehouse and from_warehouse == warehouse:
        frappe.throw("Gudang asal dan tujuan harus berbeda.")
    target = flt(qty)
    if target < 0:
        frappe.throw("Stok Kirim tidak boleh negatif.")
    if not frappe.db.get_value("Item", item_code, "name", for_update=True):
        frappe.throw(f"Item {item_code} tidak ditemukan.")

    today = frappe.utils.today()
    delta = flt(target - _kirim_map(warehouse, today, [item_code]).get(item_code, 0.0), 6)
    if not delta:
        return {"qty": target, "delta": 0}

    if from_warehouse:
        purpose = "Material Transfer"
        source, dest = (from_warehouse, warehouse) if delta > 0 else (warehouse, from_warehouse)
    else:
        purpose = "Material Receipt" if delta > 0 else "Material Issue"
        source, dest = (None, warehouse) if delta > 0 else (warehouse, None)

    se = frappe.get_doc({
        "doctype": "Stock Entry",
        "purpose": purpose,
        "stock_entry_type": purpose,
        "company": frappe.db.get_value("Warehouse", warehouse, "company"),
        "remarks": "Isian Stok Kirim dari dashboard owner",
        "items": [{
            "item_code": item_code,
            "qty": abs(delta),
            "s_warehouse": source,
            "t_warehouse": dest,
            "allow_zero_valuation_rate": 1,
        }],
    })
    se.flags.ignore_permissions = True
    se.insert()
    se.submit()
    return {"qty": target, "delta": delta, "name": se.name}


@frappe.whitelist()
def branch_daily_stock_report(branch_filter=None, date=None, filter_type="daily", from_date=None, to_date=None):
    from custom_erp.api.cash_ledger import _assert_branch_access, _get_allowed_profiles, _is_owner_or_admin

    if frappe.session.user == "Guest":
        frappe.throw("Authentication required.", frappe.PermissionError)

    is_admin = _is_owner_or_admin()
    allowed = _get_allowed_profiles()
    if not is_admin:
        if not allowed:
            return {
                "date_range": {"start_date": str(date or frappe.utils.today()), "end_date": str(date or frappe.utils.today())},
                "branches": [],
                "summary": {
                    "total_materials": 0,
                    "total_opening_stock": 0.0,
                    "total_qty_used": 0.0,
                    "total_stock_in": 0.0,
                    "total_stock_out": 0.0,
                    "total_system_stock": 0.0,
                    "total_damaged_qty": 0.0,
                    "filled_real_count": 0,
                    "total_menus_sold": 0.0,
                    "total_material_cost": 0.0,
                },
                "rows": [],
            }
        if not branch_filter or branch_filter == "all":
            branch_filter = allowed[0]["name"]
        _assert_branch_access(branch_filter)

    pos_profile, warehouse = _resolve_branch(branch_filter)
    if date:
        start_date = end_date = str(date)[:10]
    else:
        start_date, end_date, _, _ = resolve_date_ranges(
            filter_type=filter_type, from_date=from_date, to_date=to_date
        )
    data = _query_raw_material_report_data(start_date, end_date, pos_profile, warehouse, "all")
    return _build_stock_sheet(data, str(start_date), str(end_date), warehouse)


@frappe.whitelist()
def save_branch_daily_stock(pos_profile=None, posting_date=None, entries=None):
    from custom_erp.api.cash_ledger import _assert_branch_access

    if frappe.session.user == "Guest":
        frappe.throw("Authentication required.", frappe.PermissionError)
    if not pos_profile:
        frappe.throw("Cabang (pos_profile) wajib dipilih.")
    _assert_branch_access(pos_profile)

    posting_date = str(posting_date or frappe.utils.today())[:10]
    parsed = frappe.parse_json(entries) if isinstance(entries, str) else (entries or [])
    if not isinstance(parsed, list):
        frappe.throw("Format entries tidak valid.")

    saved_count = 0
    for e in parsed:
        if not isinstance(e, dict):
            continue
        item_code = (e.get("item_code") or "").strip()
        if not item_code:
            continue

        raw_real = e.get("real_stock")
        has_real = 0 if (raw_real is None or str(raw_real).strip() == "") else 1
        real_val = flt(raw_real) if has_real else 0.0
        dmg_val = flt(e.get("damaged_qty") or 0)
        waste_val = flt(e.get("wasted_qty") or 0)
        notes_val = (e.get("notes") or "").strip()

        existing_name = frappe.db.get_value(
            "Branch Daily Stock",
            {
                "posting_date": posting_date,
                "pos_profile": pos_profile,
                "item_code": item_code,
            },
            "name",
        )
        if existing_name:
            doc = frappe.get_doc("Branch Daily Stock", existing_name)
            doc.real_stock = real_val
            doc.has_real_stock = has_real
            doc.damaged_qty = dmg_val
            doc.wasted_qty = waste_val
            doc.notes = notes_val
            doc.save(ignore_permissions=True)
            saved_count += 1
        elif has_real or dmg_val > 0 or waste_val > 0 or notes_val:
            doc = frappe.get_doc(
                {
                    "doctype": "Branch Daily Stock",
                    "posting_date": posting_date,
                    "pos_profile": pos_profile,
                    "item_code": item_code,
                    "real_stock": real_val,
                    "has_real_stock": has_real,
                    "damaged_qty": dmg_val,
                    "wasted_qty": waste_val,
                    "notes": notes_val,
                }
            )
            doc.insert(ignore_permissions=True)
            saved_count += 1

    frappe.db.commit()
    return {
        "status": "saved",
        "count": saved_count,
        "posting_date": posting_date,
        "pos_profile": pos_profile,
    }
