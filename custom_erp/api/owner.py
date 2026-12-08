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
    page_size = min(100, max(1, int(frappe.form_dict.get("page_size") or 20)))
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
                "rate": flt(d.rate),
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
        "paid_amount": flt(doc.get("paid_amount")),
        "change_amount": flt(doc.get("change_amount")),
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
