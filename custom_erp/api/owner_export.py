import datetime
import io
import math
import re
from xml.sax.saxutils import escape as xml_escape

import frappe
from frappe.utils import flt

from custom_erp.api.owner import (
    DAY_NAMES_ID,
    _build_inv_filters,
    _build_item_channel_expr,
    _build_item_filters,
    _get_filter_params,
    _inv_channel_expr,
    _parse_date,
    _resolve_branch,
    require_owner_access,
    strip_channel_suffix,
)

MONTH_FULL_ID = (
    "", "Januari", "Februari", "Maret", "April", "Mei", "Juni",
    "Juli", "Agustus", "September", "Oktober", "November", "Desember",
)
MONTH_SHORT_ID = (
    "", "Jan", "Feb", "Mar", "Apr", "Mei", "Jun",
    "Jul", "Agu", "Sep", "Okt", "Nov", "Des",
)

EXCEL_CHANNELS = ("Dine In", "GoFood", "GrabFood", "ShopeeFood", "Takeaway")
PDF_CHANNELS = ("Dine In", "Takeaway", "ShopeeFood", "GoFood", "GrabFood")
CHANNEL_COLORS = {
    "Dine In": "#1F7489",
    "Takeaway": "#7123FD",
    "ShopeeFood": "#FF7A00",
    "GoFood": "#D81B21",
    "GrabFood": "#00B14F",
}
GROUP_SUFFIX_RE = re.compile(r"\s*-\s*(GRB|GFD|SHP)\s*$", re.IGNORECASE)
ITEM_SUFFIX_RE = re.compile(r"(?:\s*-\s*|-)(GFD|GRB|SHP)\s*$", re.IGNORECASE)


# ========================================
# FORMATTING HELPERS
# ========================================

def format_smart_date_str(start_str, end_str):
    s = _parse_date(start_str)
    e = _parse_date(end_str)
    if s == e:
        return f"{s.day} {MONTH_FULL_ID[s.month]} {s.year}"
    if s.year == e.year and s.month == e.month:
        return f"{s.day} - {e.day} {MONTH_FULL_ID[e.month]} {e.year}"
    if s.year == e.year:
        return f"{s.day} {MONTH_SHORT_ID[s.month]} - {e.day} {MONTH_FULL_ID[e.month]} {e.year}"
    return f"{s.day} {MONTH_SHORT_ID[s.month]} {s.year} - {e.day} {MONTH_FULL_ID[e.month]} {e.year}"


def format_excel_subtitle(start_str, end_str):
    s = _parse_date(start_str)
    e = _parse_date(end_str)
    return f"Tanggal {s.day} {MONTH_FULL_ID[s.month]} {s.year} \u2013 {e.day} {MONTH_FULL_ID[e.month]} {e.year}"


def format_idr(val):
    return f"Rp {round(flt(val)):,}".replace(",", ".")


def format_compact_idr(val):
    v = flt(val)
    if v >= 1_000_000:
        return f"{v / 1_000_000:.1f}jt"
    if v >= 1_000:
        return f"{round(v / 1_000)}rb"
    return str(round(v))


def _strip_group_suffix(group_name):
    return GROUP_SUFFIX_RE.sub("", (group_name or "Uncategorized").strip()) or "Uncategorized"


def _strip_item_suffix(name):
    return ITEM_SUFFIX_RE.sub("", (name or "").strip())


# ========================================
# DATA QUERIES (v16 POS Sales Invoice safe)
# ========================================

def _query_daily_by_channel(start_date, end_date, pos_profile, warehouse, order_source_filter):
    pi_cl, pi_p = _build_inv_filters(pos_profile, warehouse, order_source_filter, "pi", True)
    si_cl, si_p = _build_inv_filters(pos_profile, warehouse, order_source_filter, "si", False)
    pi_ch = _inv_channel_expr("pi", True)
    si_ch = _inv_channel_expr("si", False)

    rows = frappe.db.sql(f"""
        SELECT posting_date, channel, COUNT(name) AS order_count, IFNULL(SUM(grand_total), 0) AS total_revenue
        FROM (
            SELECT pi.name, pi.posting_date, ({pi_ch}) AS channel, pi.grand_total
            FROM `tabPOS Invoice` pi
            WHERE pi.posting_date BETWEEN %s AND %s AND pi.docstatus = 1{pi_cl}
            UNION ALL
            SELECT si.name, si.posting_date, ({si_ch}) AS channel, si.grand_total
            FROM `tabSales Invoice` si
            WHERE si.posting_date BETWEEN %s AND %s AND si.docstatus = 1 AND IFNULL(si.is_consolidated, 0) = 0{si_cl}
        ) combined
        GROUP BY posting_date, channel
        ORDER BY posting_date
    """, [start_date, end_date] + pi_p + [start_date, end_date] + si_p, as_dict=True)

    by_date = {}
    for r in rows:
        ds = str(r["posting_date"])
        by_date.setdefault(ds, {})[r["channel"]] = {
            "order_count": int(r["order_count"] or 0),
            "total_revenue": flt(r["total_revenue"]),
        }
    return by_date


def _query_product_export_rows(start_date, end_date, pos_profile, warehouse, order_source_filter):
    pi_cl, pi_p = _build_item_filters(pos_profile, warehouse, order_source_filter, "pii", "pi", True)
    si_cl, si_p = _build_item_filters(pos_profile, warehouse, order_source_filter, "sii", "si", False)
    pi_ch = _build_item_channel_expr("pii", "pi", "Dine In")
    si_ch = _build_item_channel_expr("sii", "si", "Takeaway")

    return frappe.db.sql(f"""
        SELECT
            item_code,
            IFNULL(NULLIF(item_name, ''), item_code) AS item_name,
            IFNULL(NULLIF(item_group, ''), 'Uncategorized') AS item_group,
            IFNULL(custom_base_item_code, '') AS custom_base_item_code,
            channel,
            SUM(qty) AS total_qty,
            SUM(rev_before) AS revenue_before_discount,
            SUM(rev_after) AS revenue_after_discount
        FROM (
            SELECT
                pii.item_code, i.item_name, i.item_group, i.custom_base_item_code,
                ({pi_ch}) AS channel,
                pii.qty,
                (pii.qty * pii.rate) AS rev_before,
                COALESCE(pii.qty * pii.rate * pi.grand_total / NULLIF(pi_tot.tot, 0), pii.qty * pii.rate) AS rev_after
            FROM `tabPOS Invoice Item` pii
            INNER JOIN `tabPOS Invoice` pi ON pi.name = pii.parent
            LEFT JOIN `tabItem` i ON i.name = pii.item_code
            LEFT JOIN (
                SELECT parent, SUM(qty * rate) AS tot FROM `tabPOS Invoice Item` GROUP BY parent
            ) pi_tot ON pi_tot.parent = pii.parent
            WHERE pi.posting_date BETWEEN %s AND %s AND pi.docstatus = 1{pi_cl}
            UNION ALL
            SELECT
                sii.item_code, i.item_name, i.item_group, i.custom_base_item_code,
                ({si_ch}) AS channel,
                sii.qty,
                (sii.qty * sii.rate) AS rev_before,
                COALESCE(sii.qty * sii.rate * si.grand_total / NULLIF(si_tot.tot, 0), sii.qty * sii.rate) AS rev_after
            FROM `tabSales Invoice Item` sii
            INNER JOIN `tabSales Invoice` si ON si.name = sii.parent
            LEFT JOIN `tabItem` i ON i.name = sii.item_code
            LEFT JOIN (
                SELECT parent, SUM(qty * rate) AS tot FROM `tabSales Invoice Item` GROUP BY parent
            ) si_tot ON si_tot.parent = sii.parent
            WHERE si.posting_date BETWEEN %s AND %s AND si.docstatus = 1 AND IFNULL(si.is_consolidated, 0) = 0{si_cl}
        ) combined
        GROUP BY item_code, item_name, item_group, custom_base_item_code, channel
        ORDER BY revenue_after_discount DESC
    """, [start_date, end_date] + pi_p + [start_date, end_date] + si_p, as_dict=True)


def _query_customer_menu_rows(start_date, end_date, pos_profile, warehouse, order_source_filter):
    pi_cl, pi_p = _build_item_filters(pos_profile, warehouse, order_source_filter, "pii", "pi", True)
    si_cl, si_p = _build_item_filters(pos_profile, warehouse, order_source_filter, "sii", "si", False)

    return frappe.db.sql(f"""
        SELECT posting_date, customer_name, item_name, SUM(qty) AS total_qty
        FROM (
            SELECT
                pi.posting_date,
                IFNULL(NULLIF(pi.customer_name, ''), IFNULL(NULLIF(pi.customer, ''), 'Tanpa Nama')) AS customer_name,
                IFNULL(NULLIF(i.item_name, ''), pii.item_code) AS item_name,
                pii.qty
            FROM `tabPOS Invoice Item` pii
            INNER JOIN `tabPOS Invoice` pi ON pi.name = pii.parent
            LEFT JOIN `tabItem` i ON i.name = pii.item_code
            WHERE pi.posting_date BETWEEN %s AND %s AND pi.docstatus = 1 AND pii.qty > 0{pi_cl}
            UNION ALL
            SELECT
                si.posting_date,
                IFNULL(NULLIF(si.customer_name, ''), IFNULL(NULLIF(si.customer, ''), 'Tanpa Nama')) AS customer_name,
                IFNULL(NULLIF(i.item_name, ''), sii.item_code) AS item_name,
                sii.qty
            FROM `tabSales Invoice Item` sii
            INNER JOIN `tabSales Invoice` si ON si.name = sii.parent
            LEFT JOIN `tabItem` i ON i.name = sii.item_code
            WHERE si.posting_date BETWEEN %s AND %s AND si.docstatus = 1 AND IFNULL(si.is_consolidated, 0) = 0 AND sii.qty > 0{si_cl}
        ) combined
        GROUP BY posting_date, customer_name, item_name
        ORDER BY posting_date ASC, customer_name ASC
    """, [start_date, end_date] + pi_p + [start_date, end_date] + si_p, as_dict=True)


def _query_hourly_orders(start_date, end_date, pos_profile, warehouse, order_source_filter):
    pi_cl, pi_p = _build_inv_filters(pos_profile, warehouse, order_source_filter, "pi", True)
    si_cl, si_p = _build_inv_filters(pos_profile, warehouse, order_source_filter, "si", False)

    rows = frappe.db.sql(f"""
        SELECT hr, COUNT(name) AS order_count, IFNULL(SUM(grand_total), 0) AS total_revenue
        FROM (
            SELECT
                CASE
                    WHEN pi.posting_time IS NULL OR pi.posting_time = '00:00:00' THEN HOUR(pi.creation)
                    ELSE HOUR(pi.posting_time)
                END AS hr,
                pi.name, pi.grand_total
            FROM `tabPOS Invoice` pi
            WHERE pi.posting_date BETWEEN %s AND %s AND pi.docstatus = 1{pi_cl}
            UNION ALL
            SELECT
                CASE
                    WHEN si.posting_time IS NULL OR si.posting_time = '00:00:00' THEN HOUR(si.creation)
                    ELSE HOUR(si.posting_time)
                END AS hr,
                si.name, si.grand_total
            FROM `tabSales Invoice` si
            WHERE si.posting_date BETWEEN %s AND %s AND si.docstatus = 1 AND IFNULL(si.is_consolidated, 0) = 0{si_cl}
        ) h
        GROUP BY hr
        ORDER BY hr
    """, [start_date, end_date] + pi_p + [start_date, end_date] + si_p, as_dict=True)
    return {int(r["hr"] or 0): {"count": int(r["order_count"] or 0), "sales": flt(r["total_revenue"])} for r in rows}


# ========================================
# EXCEL STYLING & 4 WORKBOOKS (Section 5 & 7)
# ========================================

def _make_excel_styles():
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

    fill_dark = PatternFill("solid", fgColor="2D6B47")
    fill_med = PatternFill("solid", fgColor="4CA771")
    fill_even = PatternFill("solid", fgColor="E8F5ED")
    fill_odd = PatternFill("solid", fgColor="FFFFFF")
    thin = Side(style="thin", color="A8D5B5")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)

    font_title = Font(name="Arial", size=12, bold=True, color="FFFFFF")
    font_hdr = Font(name="Arial", size=10, bold=True, color="FFFFFF")
    font_data = Font(name="Arial", size=10, bold=False, color="1A3328")

    align_c = Alignment(horizontal="center", vertical="center")
    align_l = Alignment(horizontal="left", vertical="center")
    idr = '"Rp"#,##0'

    def _s(fill, font, align, num_fmt="General"):
        return {"fill": fill, "font": font, "alignment": align, "border": border, "number_format": num_fmt}

    return {
        "title": _s(fill_dark, font_title, align_c),
        "subtitle": _s(fill_med, font_hdr, align_c),
        "header": _s(fill_dark, font_hdr, align_c),
        "text_even": _s(fill_even, font_data, align_c),
        "text_odd": _s(fill_odd, font_data, align_c),
        "text_l_even": _s(fill_even, font_data, align_l),
        "text_l_odd": _s(fill_odd, font_data, align_l),
        "num_even": _s(fill_even, font_data, align_c),
        "num_odd": _s(fill_odd, font_data, align_c),
        "curr_even": _s(fill_even, font_data, align_l, idr),
        "curr_odd": _s(fill_odd, font_data, align_l, idr),
        "curr_c_even": _s(fill_even, font_data, align_c, idr),
        "curr_c_odd": _s(fill_odd, font_data, align_c, idr),
        "total_label": _s(fill_dark, font_hdr, align_c),
        "total_num": _s(fill_dark, font_hdr, align_c),
        "total_curr": _s(fill_dark, font_hdr, align_c, idr),
    }


def _apply_style(cell, st):
    cell.fill = st["fill"]
    cell.font = st["font"]
    cell.alignment = st["alignment"]
    cell.border = st["border"]
    cell.number_format = st["number_format"]


def _style_range(ws, min_col, min_row, max_col, max_row, st):
    for r in range(min_row, max_row + 1):
        for c in range(min_col, max_col + 1):
            _apply_style(ws.cell(row=r, column=c), st)


def _set_header_banner(ws, st, title, subtitle, last_col):
    ws.row_dimensions[1].height = 26
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=last_col)
    ws.cell(row=1, column=1, value=title)
    _style_range(ws, 1, 1, last_col, 1, st["title"])

    ws.row_dimensions[2].height = 20
    ws.merge_cells(start_row=2, start_column=1, end_row=2, end_column=last_col)
    ws.cell(row=2, column=1, value=subtitle)
    _style_range(ws, 1, 2, last_col, 2, st["subtitle"])

    ws.row_dimensions[3].height = 8


def _build_wb_omset_channel(start_date, end_date, by_date):
    import openpyxl

    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    ws = wb.create_sheet("Omset per Channel")
    st = _make_excel_styles()

    _set_header_banner(ws, st, "LAPORAN PENJUALAN", format_excel_subtitle(start_date, end_date), 6)
    headers = ["Tanggal", "Channel", "Jumlah Pesanan", "Omset", "Subtotal Pesanan", "Total Omset"]
    widths = {"A": 15, "B": 15, "C": 18, "D": 22, "E": 18, "F": 22}
    ws.row_dimensions[4].height = 22
    for c_idx, h in enumerate(headers, 1):
        cell = ws.cell(row=4, column=c_idx, value=h)
        _apply_style(cell, st["header"])
    for col, w in widths.items():
        ws.column_dimensions[col].width = w

    cur = _parse_date(start_date)
    end_dt = _parse_date(end_date)
    row_num = 5
    date_idx = 0
    grand_orders = 0
    grand_revenue = 0.0

    while cur <= end_dt:
        ds = cur.isoformat()
        day_map = by_date.get(ds, {})
        day_orders = sum(day_map.get(ch, {}).get("order_count", 0) for ch in EXCEL_CHANNELS)
        day_revenue = sum(day_map.get(ch, {}).get("total_revenue", 0.0) for ch in EXCEL_CHANNELS)
        grand_orders += day_orders
        grand_revenue += day_revenue

        sfx = "even" if date_idx % 2 == 0 else "odd"
        first_row = row_num
        for ch in EXCEL_CHANNELS:
            ch_d = day_map.get(ch, {"order_count": 0, "total_revenue": 0.0})
            c1 = ws.cell(row=row_num, column=1, value=ds)
            c2 = ws.cell(row=row_num, column=2, value=ch)
            c3 = ws.cell(row=row_num, column=3, value=int(ch_d["order_count"]))
            c4 = ws.cell(row=row_num, column=4, value=flt(ch_d["total_revenue"]))
            c5 = ws.cell(row=row_num, column=5, value=int(day_orders))
            c6 = ws.cell(row=row_num, column=6, value=flt(day_revenue))
            _apply_style(c1, st[f"text_{sfx}"])
            c1.number_format = "yyyy-MM-dd"
            _apply_style(c2, st[f"text_l_{sfx}"])
            _apply_style(c3, st[f"num_{sfx}"])
            _apply_style(c4, st[f"curr_{sfx}"])
            _apply_style(c5, st[f"num_{sfx}"])
            _apply_style(c6, st[f"curr_c_{sfx}"])
            row_num += 1

        last_row = row_num - 1
        for m_col in (1, 5, 6):
            ws.merge_cells(start_row=first_row, start_column=m_col, end_row=last_row, end_column=m_col)
        date_idx += 1
        cur += datetime.timedelta(days=1)

    # 1 empty spacer row (default height), then Grand Total row (h=22)
    row_num += 1
    ws.row_dimensions[row_num].height = 22
    ws.merge_cells(start_row=row_num, start_column=1, end_row=row_num, end_column=4)
    ws.cell(row=row_num, column=1, value="TOTAL")
    _style_range(ws, 1, row_num, 4, row_num, st["total_label"])
    c_e = ws.cell(row=row_num, column=5, value=int(grand_orders))
    c_f = ws.cell(row=row_num, column=6, value=flt(grand_revenue))
    _apply_style(c_e, st["total_num"])
    _apply_style(c_f, st["total_curr"])

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _build_wb_ringkasan_produk(start_date, end_date, product_rows):
    import openpyxl

    # Aggregate by base item / item_name while keeping revenue_after_discount DESC order
    grouped = {}
    for r in product_rows:
        base_code = r["custom_base_item_code"] or strip_channel_suffix(r["item_code"])
        name = _strip_item_suffix(r["item_name"]) or r["item_name"] or "Unknown Item"
        key = name.strip().lower() or base_code.lower()
        if key not in grouped:
            grouped[key] = {
                "item_name": name,
                "item_group": _strip_group_suffix(r["item_group"]),
                "total_qty": 0,
                "revenue_before_discount": 0.0,
                "revenue_after_discount": 0.0,
            }
        g = grouped[key]
        g["total_qty"] += int(round(flt(r["total_qty"])))
        g["revenue_before_discount"] += flt(r["revenue_before_discount"])
        g["revenue_after_discount"] += flt(r["revenue_after_discount"])

    items = sorted(grouped.values(), key=lambda x: x["revenue_after_discount"], reverse=True)

    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    ws = wb.create_sheet("Ringkasan Produk")
    st = _make_excel_styles()

    _set_header_banner(ws, st, "LAPORAN PRODUK LENGKAP - GABUNGAN", format_excel_subtitle(start_date, end_date), 5)
    headers = ["Nama Item", "Grup Item", "Jumlah Terjual", "Harga Sebelum Diskon", "Total Omset"]
    widths = {"A": 40, "B": 20, "C": 20, "D": 25, "E": 25}
    ws.row_dimensions[4].height = 22
    for c_idx, h in enumerate(headers, 1):
        _apply_style(ws.cell(row=4, column=c_idx, value=h), st["header"])
    for col, w in widths.items():
        ws.column_dimensions[col].width = w

    row_num = 5
    tot_qty = 0
    tot_before = 0.0
    tot_after = 0.0

    for idx, it in enumerate(items):
        sfx = "even" if idx % 2 == 0 else "odd"
        qty = int(it["total_qty"])
        rb = flt(it["revenue_before_discount"])
        ra = flt(it["revenue_after_discount"])
        tot_qty += qty
        tot_before += rb
        tot_after += ra

        _apply_style(ws.cell(row=row_num, column=1, value=it["item_name"] or "Unknown Item"), st[f"text_l_{sfx}"])
        _apply_style(ws.cell(row=row_num, column=2, value=it["item_group"]), st[f"text_{sfx}"])
        _apply_style(ws.cell(row=row_num, column=3, value=qty), st[f"num_{sfx}"])
        _apply_style(ws.cell(row=row_num, column=4, value=rb), st[f"curr_{sfx}"])
        _apply_style(ws.cell(row=row_num, column=5, value=ra), st[f"curr_{sfx}"])
        row_num += 1

    # 2 empty spacer rows (2nd height = 8), then Grand Total row (h=22)
    row_num += 1
    ws.row_dimensions[row_num].height = 8
    row_num += 1
    ws.row_dimensions[row_num].height = 22
    ws.merge_cells(start_row=row_num, start_column=1, end_row=row_num, end_column=2)
    ws.cell(row=row_num, column=1, value="TOTAL")
    _style_range(ws, 1, row_num, 2, row_num, st["total_label"])
    _apply_style(ws.cell(row=row_num, column=3, value=tot_qty), st["total_num"])
    _apply_style(ws.cell(row=row_num, column=4, value=tot_before), st["total_curr"])
    _apply_style(ws.cell(row=row_num, column=5, value=tot_after), st["total_curr"])

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _build_wb_produk_lengkap(start_date, end_date, product_rows):
    import openpyxl

    by_item = {}
    for r in product_rows:
        name = _strip_item_suffix(r["item_name"]) or r["item_name"] or "Unknown Item"
        grp = _strip_group_suffix(r["item_group"])
        ch = r["channel"] or "Dine In"
        entry = by_item.setdefault(name, {"item_group": grp, "channels": {}})
        ch_d = entry["channels"].setdefault(ch, {"qty": 0, "rev": 0.0})
        ch_d["qty"] += int(round(flt(r["total_qty"])))
        ch_d["rev"] += flt(r["revenue_after_discount"])

    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    ws = wb.create_sheet("Produk Lengkap")
    st = _make_excel_styles()

    _set_header_banner(ws, st, "LAPORAN PRODUK LENGKAP - PER CHANNEL", format_excel_subtitle(start_date, end_date), 5)
    headers = ["Nama Item", "Grup Item", "Channel", "Jumlah Terjual", "Omset"]
    widths = {"A": 40, "B": 20, "C": 15, "D": 20, "E": 25}
    ws.row_dimensions[4].height = 22
    for c_idx, h in enumerate(headers, 1):
        _apply_style(ws.cell(row=4, column=c_idx, value=h), st["header"])
    for col, w in widths.items():
        ws.column_dimensions[col].width = w

    row_num = 5
    row_idx = 0
    tot_qty = 0
    tot_rev = 0.0

    for item_name in sorted(by_item.keys(), key=lambda s: s.lower()):
        info = by_item[item_name]
        for ch_i, ch in enumerate(EXCEL_CHANNELS):
            sfx = "even" if row_idx % 2 == 0 else "odd"
            ch_d = info["channels"].get(ch, {"qty": 0, "rev": 0.0})
            qty = int(ch_d["qty"])
            rev = flt(ch_d["rev"])
            tot_qty += qty
            tot_rev += rev

            _apply_style(ws.cell(row=row_num, column=1, value=item_name if ch_i == 0 else ""), st[f"text_l_{sfx}"])
            _apply_style(ws.cell(row=row_num, column=2, value=info["item_group"] if ch_i == 0 else ""), st[f"text_{sfx}"])
            _apply_style(ws.cell(row=row_num, column=3, value=ch), st[f"text_l_{sfx}"])
            _apply_style(ws.cell(row=row_num, column=4, value=qty), st[f"num_{sfx}"])
            _apply_style(ws.cell(row=row_num, column=5, value=rev), st[f"curr_{sfx}"])
            row_num += 1
            row_idx += 1

    # 2 empty spacer rows (2nd height = 8), then Grand Total row (h=22)
    row_num += 1
    ws.row_dimensions[row_num].height = 8
    row_num += 1
    ws.row_dimensions[row_num].height = 22
    ws.merge_cells(start_row=row_num, start_column=1, end_row=row_num, end_column=3)
    ws.cell(row=row_num, column=1, value="TOTAL")
    _style_range(ws, 1, row_num, 3, row_num, st["total_label"])
    _apply_style(ws.cell(row=row_num, column=4, value=tot_qty), st["total_num"])
    _apply_style(ws.cell(row=row_num, column=5, value=tot_rev), st["total_curr"])

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _build_wb_customer_menu(start_date, end_date, raw_rows):
    import openpyxl
    from openpyxl.utils import get_column_letter

    menus_set = set()
    by_date = {}
    for r in raw_rows:
        ds = str(r["posting_date"])
        cust = (r["customer_name"] or "").strip() or "Tanpa Nama"
        menu = _strip_item_suffix(r["item_name"]) or r["item_name"] or "Unknown"
        qty = int(round(flt(r["total_qty"])))
        if qty <= 0:
            continue
        menus_set.add(menu)
        d_entry = by_date.setdefault(ds, {})
        c_entry = d_entry.setdefault(cust, {})
        c_entry[menu] = c_entry.get(menu, 0) + qty

    menus = sorted(menus_set, key=lambda s: s.lower())
    n_menus = len(menus)
    t2_last_col = 7 + n_menus  # Col F=6, G..6+N=menus, 7+N=Subtotal Pesanan

    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    ws = wb.create_sheet("Customer & Menu")
    st = _make_excel_styles()

    # Title & Subtitle merged A1:D1 and A2:D2 ONLY
    _set_header_banner(ws, st, "LAPORAN PENJUALAN", format_excel_subtitle(start_date, end_date), 4)

    ws.row_dimensions[4].height = 22
    t1_headers = ["Tanggal", "Nama Customer", "Jumlah Pesanan", "Subtotal Pesanan"]
    for c_idx, h in enumerate(t1_headers, 1):
        _apply_style(ws.cell(row=4, column=c_idx, value=h), st["header"])

    # Col E (5) empty unstyled, width 4
    ws.column_dimensions["A"].width = 16
    ws.column_dimensions["B"].width = 24
    ws.column_dimensions["C"].width = 16
    ws.column_dimensions["D"].width = 18
    ws.column_dimensions["E"].width = 4

    t2_headers = ["Tanggal"] + menus + ["Subtotal Pesanan"]
    for offset, h in enumerate(t2_headers):
        col = 6 + offset
        _apply_style(ws.cell(row=4, column=col, value=h), st["header"])
        ws.column_dimensions[get_column_letter(col)].width = 16 if offset == 0 else 18

    row_num = 5
    row_idx = 0
    grand_total_orders = 0
    menu_totals = {m: 0 for m in menus}

    for ds in sorted(by_date.keys()):
        cust_map = by_date[ds]
        date_subtotal = sum(sum(m_map.values()) for m_map in cust_map.values())
        grand_total_orders += date_subtotal
        start_row = row_num

        for cust, m_map in cust_map.items():
            cust_orders = sum(m_map.values())
            sfx = "even" if row_idx % 2 == 0 else "odd"
            ws.row_dimensions[row_num].height = 20

            _apply_style(ws.cell(row=row_num, column=1, value=ds), st[f"text_{sfx}"])
            _apply_style(ws.cell(row=row_num, column=2, value=cust), st[f"text_l_{sfx}"])
            _apply_style(ws.cell(row=row_num, column=3, value=cust_orders), st[f"num_{sfx}"])
            _apply_style(ws.cell(row=row_num, column=4, value=date_subtotal), st[f"num_{sfx}"])

            _apply_style(ws.cell(row=row_num, column=6, value=ds), st[f"text_{sfx}"])
            for m_i, m_name in enumerate(menus):
                mq = int(m_map.get(m_name, 0))
                menu_totals[m_name] += mq
                _apply_style(ws.cell(row=row_num, column=7 + m_i, value=mq), st[f"num_{sfx}"])
            _apply_style(ws.cell(row=row_num, column=t2_last_col, value=date_subtotal), st[f"num_{sfx}"])

            row_num += 1
            row_idx += 1

        end_row = row_num - 1
        if end_row > start_row:
            for m_col in (1, 4, 6, t2_last_col):
                ws.merge_cells(start_row=start_row, start_column=m_col, end_row=end_row, end_column=m_col)

    # 1 spacer row (h=8), then Grand Total row (h=22)
    ws.row_dimensions[row_num].height = 8
    row_num += 1
    ws.row_dimensions[row_num].height = 22

    ws.merge_cells(start_row=row_num, start_column=1, end_row=row_num, end_column=2)
    ws.cell(row=row_num, column=1, value="TOTAL")
    _style_range(ws, 1, row_num, 2, row_num, st["total_label"])
    _apply_style(ws.cell(row=row_num, column=3, value=grand_total_orders), st["total_num"])
    _apply_style(ws.cell(row=row_num, column=4, value=""), st["total_label"])

    _apply_style(ws.cell(row=row_num, column=6, value="TOTAL"), st["total_label"])
    for m_i, m_name in enumerate(menus):
        _apply_style(ws.cell(row=row_num, column=7 + m_i, value=menu_totals[m_name]), st["total_num"])
    _apply_style(ws.cell(row=row_num, column=t2_last_col, value=grand_total_orders), st["total_num"])

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


@frappe.whitelist()
def export_owner_excel():
    require_owner_access()
    p = _get_filter_params()
    report_type = (frappe.form_dict.get("report_type") or "omset_channel").strip()
    start_date, end_date = p["start_date"], p["end_date"]
    order_source_filter = p["order_source_filter"]
    pos_profile, warehouse = _resolve_branch(p["branch_filter"])
    date_str = format_smart_date_str(start_date, end_date)

    if report_type == "omset_channel":
        by_date = _query_daily_by_channel(start_date, end_date, pos_profile, warehouse, order_source_filter)
        content = _build_wb_omset_channel(start_date, end_date, by_date)
        filename = f"Omset_{date_str}.xlsx"
    elif report_type == "ringkasan_produk":
        rows = _query_product_export_rows(start_date, end_date, pos_profile, warehouse, order_source_filter)
        content = _build_wb_ringkasan_produk(start_date, end_date, rows)
        filename = f"Ringkasan_Produk_{date_str}.xlsx"
    elif report_type == "produk_lengkap":
        rows = _query_product_export_rows(start_date, end_date, pos_profile, warehouse, order_source_filter)
        content = _build_wb_produk_lengkap(start_date, end_date, rows)
        filename = f"Produk_Lengkap_{date_str}.xlsx"
    elif report_type == "customer_menu":
        rows = _query_customer_menu_rows(start_date, end_date, pos_profile, warehouse, order_source_filter)
        content = _build_wb_customer_menu(start_date, end_date, rows)
        filename = f"Customer_Menu_{date_str}.xlsx"
    else:
        frappe.throw("Invalid report_type")

    frappe.local.response.filename = filename
    frappe.local.response.filecontent = content
    frappe.local.response.type = "binary"


# ========================================
# PDF EXPORT (6-Page WeasyPrint, Section 6)
# ========================================

def _pdf_header_html(date_label, printed_at):
    return f"""
    <div class="pdf-header">
      <div class="hdr-left">
        <div class="brand">Imah Bancakan Sarimaya</div>
        <div class="doc-sub">Laporan Analisis Penjualan</div>
      </div>
      <div class="hdr-right">
        <div class="date-lbl">{xml_escape(date_label)}</div>
        <div class="printed">Dicetak: {xml_escape(printed_at)}</div>
      </div>
    </div>
    <hr class="hdr-rule"/>
    """


def _build_trend_svg(dates, by_date, active_sources, metric="sales", height_pt=240):
    w, h = 760.0, float(height_pt)
    pad_l, pad_r, pad_t, pad_b = 54.0, 18.0, 14.0, 30.0
    plot_w = w - pad_l - pad_r
    plot_h = h - pad_t - pad_b
    n = len(dates)

    max_val = 0.0
    for d in dates:
        ds = d.isoformat()
        for ch in active_sources:
            v = by_date.get(ds, {}).get(ch, {}).get("total_revenue" if metric == "sales" else "order_count", 0)
            if v > max_val:
                max_val = float(v)

    if metric == "sales":
        y_max = max(max_val * 1.15, 1.0)
    else:
        y_max = float(max(math.ceil(max_val * 1.15 / 4.0) * 4, 4))

    parts = [f'<svg viewBox="0 0 {w:.0f} {h:.0f}" width="100%" height="{height_pt}pt" xmlns="http://www.w3.org/2000/svg">']

    # 4 horizontal gridlines (5 ticks: 0..4)
    for i in range(5):
        frac = i / 4.0
        y = pad_t + plot_h * (1.0 - frac)
        val = y_max * frac
        lbl = format_compact_idr(val) if metric == "sales" else str(int(round(val)))
        parts.append(f'<line x1="{pad_l:.1f}" y1="{y:.1f}" x2="{w - pad_r:.1f}" y2="{y:.1f}" stroke="#E0E0E0" stroke-width="0.5"/>')
        parts.append(f'<text x="{pad_l - 6:.1f}" y="{y + 3:.1f}" text-anchor="end" font-size="8" fill="#6B6B64">{xml_escape(lbl)}</text>')

    def _x_at(idx):
        return pad_l + (plot_w / 2.0 if n <= 1 else plot_w * idx / (n - 1))

    # Vertical gridlines & X-axis labels
    x_font = 6.5 if n > 15 else 8.0
    step = max(1, math.ceil(n / 18)) if n > 31 else 1
    for idx, d in enumerate(dates):
        x = _x_at(idx)
        parts.append(f'<line x1="{x:.1f}" y1="{pad_t:.1f}" x2="{x:.1f}" y2="{pad_t + plot_h:.1f}" stroke="#E0E0E0" stroke-width="0.5"/>')
        if idx == 0 or idx == n - 1 or idx % step == 0:
            parts.append(f'<text x="{x:.1f}" y="{h - 8:.1f}" text-anchor="middle" font-size="{x_font}" fill="#6B6B64">{d.strftime("%d/%m")}</text>')

    # Channel lines
    for ch in active_sources:
        color = CHANNEL_COLORS.get(ch, "#9E9E9E")
        pts = []
        for idx, d in enumerate(dates):
            v = flt(by_date.get(d.isoformat(), {}).get(ch, {}).get("total_revenue" if metric == "sales" else "order_count", 0))
            x = _x_at(idx)
            y = pad_t + plot_h * (1.0 - min(v, y_max) / y_max)
            pts.append((x, y))
        if len(pts) >= 2:
            d_attr = " ".join(f"{'M' if i == 0 else 'L'}{x:.1f},{y:.1f}" for i, (x, y) in enumerate(pts))
            parts.append(f'<path d="{d_attr}" fill="none" stroke="{color}" stroke-width="1.8" stroke-linejoin="round" stroke-linecap="round"/>')
        if n <= 31:
            for x, y in pts:
                parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="2.2" fill="{color}"/>')

    parts.append("</svg>")
    legend_items = "".join(
        f'<span class="leg-item"><span class="leg-dot" style="background:{CHANNEL_COLORS.get(ch, "#9E9E9E")}"></span>{xml_escape(ch)}</span>'
        for ch in active_sources
    )
    return "".join(parts) + f'<div class="legend">{legend_items}</div>'


def _build_hourly_svg(hourly_map, height_pt=150):
    active_hours = sorted(hr for hr, d in hourly_map.items() if d["count"] > 0)
    if not active_hours:
        return '<div class="empty-note">Tidak ada data transaksi pada periode ini.</div>'

    min_h, max_h = active_hours[0], active_hours[-1]
    hours = list(range(min_h, max_h + 1))
    counts = [hourly_map.get(hr, {}).get("count", 0) for hr in hours]
    total_orders = sum(counts)
    avg_orders = total_orders / len(active_hours)
    max_val = max(counts) if counts else 0
    y_max = float(max(math.ceil(max_val * 1.15 / 4.0) * 4, 4))

    w, h = 515.0, float(height_pt)
    pad_l, pad_r, pad_t, pad_b = 38.0, 16.0, 14.0, 26.0
    plot_w = w - pad_l - pad_r
    plot_h = h - pad_t - pad_b
    n = len(hours)

    parts = [f'<svg viewBox="0 0 {w:.0f} {h:.0f}" width="100%" height="{height_pt}pt" xmlns="http://www.w3.org/2000/svg">']
    for i in range(5):
        frac = i / 4.0
        y = pad_t + plot_h * (1.0 - frac)
        lbl = str(int(round(y_max * frac)))
        parts.append(f'<line x1="{pad_l:.1f}" y1="{y:.1f}" x2="{w - pad_r:.1f}" y2="{y:.1f}" stroke="#E0E0E0" stroke-width="0.5"/>')
        parts.append(f'<text x="{pad_l - 6:.1f}" y="{y + 3:.1f}" text-anchor="end" font-size="8" fill="#6B6B64">{lbl}</text>')

    pts = []
    for idx, (hr, cnt) in enumerate(zip(hours, counts)):
        x = pad_l + (plot_w / 2.0 if n <= 1 else plot_w * idx / (n - 1))
        y = pad_t + plot_h * (1.0 - cnt / y_max)
        pts.append((x, y, hr, cnt))
        if idx == 0 or idx == n - 1 or idx % 2 == 0:
            parts.append(f'<text x="{x:.1f}" y="{h - 6:.1f}" text-anchor="middle" font-size="8" fill="#6B6B64">{hr:02d}:00</text>')

    if len(pts) >= 2:
        d_attr = " ".join(f"{'M' if i == 0 else 'L'}{x:.1f},{y:.1f}" for i, (x, y, _, _) in enumerate(pts))
        parts.append(f'<path d="{d_attr}" fill="none" stroke="#2B8159" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/>')

    for x, y, _, cnt in pts:
        if cnt > avg_orders * 1.5:
            dot_color = "#EF4444"
        elif cnt < avg_orders * 0.5:
            dot_color = "#10B981"
        else:
            dot_color = "#2B8159"
        parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3.5" fill="{dot_color}"/>')

    parts.append("</svg>")
    legend = (
        '<div class="legend">'
        '<span class="leg-item"><span class="leg-dot" style="background:#EF4444"></span>Jam Ramai (Peak Hours)</span>'
        '<span class="leg-item"><span class="leg-dot" style="background:#10B981"></span>Jam Lambat (Slow Hours)</span>'
        '<span class="leg-item"><span class="leg-dot" style="background:#2B8159"></span>Jam Normal</span>'
        "</div>"
    )
    return "".join(parts) + legend


def _build_pdf_html(start_date, end_date, by_date, hourly_map):
    s_dt = _parse_date(start_date)
    e_dt = _parse_date(end_date)
    dates = []
    cur = s_dt
    while cur <= e_dt:
        dates.append(cur)
        cur += datetime.timedelta(days=1)

    date_label = format_smart_date_str(start_date, end_date)
    now_dt = datetime.datetime.now()
    printed_at = f"{now_dt.day:02d} {MONTH_SHORT_ID[now_dt.month]} {now_dt.year} {now_dt.strftime('%H:%M')}"
    hdr = _pdf_header_html(date_label, printed_at)

    # Channel totals in PDF order + any extra channels
    all_seen = set()
    for d_map in by_date.values():
        all_seen.update(d_map.keys())
    ordered_sources = list(PDF_CHANNELS) + sorted(c for c in all_seen if c not in PDF_CHANNELS)

    ch_totals = {}
    for ch in ordered_sources:
        ch_totals[ch] = {
            "count": sum(by_date.get(d.isoformat(), {}).get(ch, {}).get("order_count", 0) for d in dates),
            "sales": sum(by_date.get(d.isoformat(), {}).get(ch, {}).get("total_revenue", 0.0) for d in dates),
        }

    total_orders = sum(v["count"] for v in ch_totals.values())
    total_revenue = sum(v["sales"] for v in ch_totals.values())
    avg_order = round(total_revenue / total_orders) if total_orders else 0
    active_sources = [ch for ch in ordered_sources if ch_totals[ch]["count"] > 0 or ch_totals[ch]["sales"] > 0] or list(PDF_CHANNELS)

    # Page 1: Summary table rows
    p1_rows = []
    for ch in ordered_sources:
        cnt = ch_totals[ch]["count"]
        rev = ch_totals[ch]["sales"]
        pct_c = (cnt / total_orders * 100.0) if total_orders else 0.0
        pct_r = (rev / total_revenue * 100.0) if total_revenue else 0.0
        p1_rows.append(
            f"<tr>"
            f"<td>{xml_escape(ch)}</td>"
            f'<td class="num">{cnt}x</td>'
            f'<td class="num">{pct_c:.1f}%</td>'
            f'<td class="num">{format_idr(rev)}</td>'
            f'<td class="num">{pct_r:.1f}%</td>'
            f"</tr>"
        )
    p1_rows.append(
        f'<tr class="tot-row">'
        f"<td>Total Keseluruhan</td>"
        f'<td class="num">{total_orders}x</td>'
        f'<td class="num">100%</td>'
        f'<td class="num">{format_idr(total_revenue)}</td>'
        f'<td class="num">100%</td>'
        f"</tr>"
    )

    # Pages 4 & 5: Trend tables (Revenue & Order)
    def _trend_table(metric):
        th_cols = "".join(f'<th class="num">{xml_escape(ch)}</th>' for ch in active_sources)
        body_rows = []
        col_sums = {ch: 0.0 for ch in active_sources}
        grand = 0.0
        for d in dates:
            ds = d.isoformat()
            d_lbl = f"{DAY_NAMES_ID[d.weekday()]}, {d.strftime('%d/%m/%Y')}"
            row_sum = 0.0
            cells = []
            for ch in active_sources:
                v = by_date.get(ds, {}).get(ch, {}).get("total_revenue" if metric == "sales" else "order_count", 0)
                col_sums[ch] += flt(v)
                row_sum += flt(v)
                cells.append(f'<td class="num">{format_idr(v) if metric == "sales" else f"{int(v)}x"}</td>')
            grand += row_sum
            tot_cell = format_idr(row_sum) if metric == "sales" else f"{int(row_sum)}x"
            body_rows.append(f"<tr><td>{d_lbl}</td>{''.join(cells)}<td class=\"num bold\">{tot_cell}</td></tr>")

        sum_cells = "".join(
            f'<td class="num">{format_idr(col_sums[ch]) if metric == "sales" else f"{int(col_sums[ch])}x"}</td>'
            for ch in active_sources
        )
        grand_cell = format_idr(grand) if metric == "sales" else f"{int(grand)}x"
        body_rows.append(f'<tr class="tot-row"><td>Total</td>{sum_cells}<td class="num">{grand_cell}</td></tr>')
        return f"""
        <table class="trend-tbl">
          <thead><tr><th>Tanggal</th>{th_cols}<th class="num">Total</th></tr></thead>
          <tbody>{''.join(body_rows)}</tbody>
        </table>
        """

    svg_rev = _build_trend_svg(dates, by_date, active_sources, metric="sales", height_pt=240)
    svg_ord = _build_trend_svg(dates, by_date, active_sources, metric="count", height_pt=240)
    svg_hr = _build_hourly_svg(hourly_map, height_pt=150)

    return f"""<!DOCTYPE html>
<html lang="id">
<head>
<meta charset="utf-8"/>
<title>Laporan History Sarimaya</title>
<meta name="author" content="Sarimaya OPS"/>
<style>
  @page {{ size: A4 portrait; margin: 40pt; }}
  @page landscape_page {{ size: A4 landscape; margin: 40pt; }}
  * {{ box-sizing: border-box; }}
  body {{ font-family: 'Plus Jakarta Sans', Helvetica, Arial, sans-serif; color: #2A2A24; margin: 0; font-size: 10pt; }}
  .page-break {{ page-break-before: always; }}
  .landscape {{ page: landscape_page; }}
  .pdf-header {{ display: flex; justify-content: space-between; align-items: flex-start; }}
  .brand {{ font-size: 16pt; font-weight: 700; color: #2B8159; line-height: 1.25; }}
  .doc-sub {{ font-size: 14pt; font-weight: 400; color: #2A2A24; margin-top: 2pt; }}
  .hdr-right {{ text-align: right; }}
  .date-lbl {{ font-size: 14pt; font-weight: 700; color: #2A2A24; }}
  .printed {{ font-size: 10pt; font-weight: 400; color: #757575; margin-top: 2pt; }}
  .hdr-rule {{ border: none; border-top: 0.75pt solid #E0E0E0; margin: 24pt 0; }}
  .summary-strip {{ display: table; width: 100%; border: 0.75pt solid #E0E0E0; border-radius: 6pt; margin-bottom: 24pt; }}
  .summary-col {{ display: table-cell; width: 33.33%; padding: 14pt 12pt; border-right: 0.75pt solid #EEEEEE; vertical-align: middle; }}
  .summary-col:last-child {{ border-right: none; }}
  .sum-lbl {{ font-size: 8.5pt; text-transform: uppercase; color: #757575; letter-spacing: 0.4pt; margin-bottom: 4pt; }}
  .sum-val {{ font-size: 15pt; font-weight: 700; color: #2A2A24; }}
  .sum-val.primary {{ color: #2B8159; }}
  h2 {{ font-size: 16pt; font-weight: 700; color: #2A2A24; margin: 0 0 12pt 0; }}
  table.p1-tbl {{ width: 100%; border-collapse: collapse; font-size: 10pt; }}
  table.p1-tbl th {{ background: #2B8159; color: #FFFFFF; font-weight: 700; padding: 8pt; border: 0.5pt solid #E0E0E0; text-align: left; }}
  table.p1-tbl td {{ padding: 8pt; border: 0.5pt solid #E0E0E0; }}
  table.trend-tbl {{ width: 100%; border-collapse: collapse; font-size: 8pt; }}
  table.trend-tbl th {{ background: #2B8159; color: #FFFFFF; font-weight: 700; padding: 4pt 6pt; border: 0.5pt solid #E0E0E0; text-align: left; }}
  table.trend-tbl td {{ padding: 4pt 6pt; border: 0.5pt solid #E0E0E0; }}
  th.num, td.num {{ text-align: right; }}
  .bold {{ font-weight: 700; }}
  tr.tot-row td {{ font-weight: 700; background: #F4F4F1; }}
  .legend {{ text-align: center; margin-top: 10pt; font-size: 8.5pt; color: #48483F; }}
  .leg-item {{ display: inline-block; margin: 0 8pt; }}
  .leg-dot {{ display: inline-block; width: 6pt; height: 6pt; border-radius: 50%; margin-right: 4pt; vertical-align: middle; }}
  .empty-note {{ color: #757575; font-size: 10pt; padding: 20pt 0; text-align: center; }}
</style>
</head>
<body>
  <section class="page-1">
    {hdr}
    <div class="summary-strip">
      <div class="summary-col">
        <div class="sum-lbl">TOTAL PENDAPATAN</div>
        <div class="sum-val primary">{format_idr(total_revenue)}</div>
      </div>
      <div class="summary-col">
        <div class="sum-lbl">TOTAL PESANAN</div>
        <div class="sum-val">{total_orders}</div>
      </div>
      <div class="summary-col">
        <div class="sum-lbl">RATA-RATA / PESANAN</div>
        <div class="sum-val">{format_idr(avg_order)}</div>
      </div>
    </div>
    <h2>Rincian Sumber Order</h2>
    <table class="p1-tbl">
      <thead>
        <tr>
          <th>Sumber Order</th>
          <th class="num">Total Transaksi</th>
          <th class="num">% Transaksi</th>
          <th class="num">Total Revenue</th>
          <th class="num">% Revenue</th>
        </tr>
      </thead>
      <tbody>{''.join(p1_rows)}</tbody>
    </table>
  </section>

  <section class="landscape page-break">
    {hdr}
    <h2>Grafik Tren Pendapatan (Revenue)</h2>
    {svg_rev}
  </section>

  <section class="landscape page-break">
    {hdr}
    <h2>Grafik Tren Order / Transaksi</h2>
    {svg_ord}
  </section>

  <section class="page-break">
    {hdr}
    <h2>Tabel Tren Pendapatan (Revenue)</h2>
    {_trend_table("sales")}
  </section>

  <section class="page-break">
    {hdr}
    <h2>Tabel Tren Order / Transaksi</h2>
    {_trend_table("count")}
  </section>

  <section class="page-break">
    {hdr}
    <h2>Analisis Waktu Operasional</h2>
    {svg_hr}
  </section>
</body>
</html>"""


@frappe.whitelist()
def export_owner_pdf():
    require_owner_access()
    p = _get_filter_params()
    start_date, end_date = p["start_date"], p["end_date"]
    order_source_filter = p["order_source_filter"]
    pos_profile, warehouse = _resolve_branch(p["branch_filter"])

    by_date = _query_daily_by_channel(start_date, end_date, pos_profile, warehouse, order_source_filter)
    hourly_map = _query_hourly_orders(start_date, end_date, pos_profile, warehouse, order_source_filter)
    html = _build_pdf_html(start_date, end_date, by_date, hourly_map)

    import weasyprint
    pdf_bytes = weasyprint.HTML(string=html).write_pdf()

    date_str = format_smart_date_str(start_date, end_date)
    frappe.local.response.filename = f"Laporan_Sarimaya_{date_str}.pdf"
    frappe.local.response.filecontent = pdf_bytes
    frappe.local.response.type = "binary"


# ========================================
# REPORT B EXPORTS: QTY PRODUK TERJUAL
# ========================================

def _fmt_num_id(val):
    v = flt(val)
    if abs(v - round(v)) < 0.001:
        return f"{round(v):,}".replace(",", ".")
    return f"{v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


@frappe.whitelist()
def export_product_sales_excel():
    import openpyxl
    from custom_erp.api.owner import _query_product_sales_report_data

    require_owner_access()
    p = _get_filter_params()
    start_date, end_date = p["start_date"], p["end_date"]
    pos_profile, warehouse = _resolve_branch(p["branch_filter"])
    data = _query_product_sales_report_data(
        start_date, end_date, pos_profile, warehouse, p["order_source_filter"]
    )
    summary = data["summary"]
    rows = data["rows"]

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Qty Produk Terjual"
    st = _make_excel_styles()

    branch_lbl = pos_profile or "Semua Cabang"
    _set_header_banner(
        ws,
        st,
        "QTY PRODUK TERJUAL",
        f"{format_excel_subtitle(start_date, end_date)} | {branch_lbl}",
        7,
    )

    # Summary strip
    sum_headers = ["Qty Terjual", "Total Harga Beli", "Total Harga Jual Online", "Total Harga Jual di Toko"]
    sum_vals = [
        summary["total_qty"],
        summary["total_buying_cost"],
        summary["total_online_sales"],
        summary["total_store_sales"],
    ]
    spans = [(1, 1), (2, 3), (4, 5), (6, 7)]
    ws.row_dimensions[4].height = 20
    ws.row_dimensions[5].height = 22
    for (c1, c2), h, val in zip(spans, sum_headers, sum_vals):
        if c2 > c1:
            ws.merge_cells(start_row=4, start_column=c1, end_row=4, end_column=c2)
            ws.merge_cells(start_row=5, start_column=c1, end_row=5, end_column=c2)
        ws.cell(row=4, column=c1, value=h)
        _style_range(ws, c1, 4, c2, 4, st["subtitle"])
        ws.cell(row=5, column=c1, value=val)
        _style_range(ws, c1, 5, c2, 5, st["num_odd"] if c1 == 1 else st["curr_c_odd"])

    ws.row_dimensions[6].height = 8

    headers = [
        "Produk",
        "Kategori",
        "Qty Terjual",
        "Harga Beli",
        "Subtotal",
        "Harga Jual Online",
        "Harga Jual di Toko",
    ]
    widths = {"A": 34, "B": 24, "C": 13, "D": 15, "E": 16, "F": 18, "G": 18}
    ws.row_dimensions[7].height = 22
    for c_idx, h in enumerate(headers, 1):
        _apply_style(ws.cell(row=7, column=c_idx, value=h), st["header"])
    for col, w in widths.items():
        ws.column_dimensions[col].width = w

    row_num = 8
    for idx, r in enumerate(rows):
        sfx = "even" if idx % 2 == 0 else "odd"
        _apply_style(ws.cell(row=row_num, column=1, value=r["item_name"]), st[f"text_l_{sfx}"])
        _apply_style(ws.cell(row=row_num, column=2, value=r["item_group"]), st[f"text_l_{sfx}"])
        _apply_style(ws.cell(row=row_num, column=3, value=r["qty_sold"]), st[f"num_{sfx}"])
        _apply_style(ws.cell(row=row_num, column=4, value=r["buying_price"]), st[f"curr_{sfx}"])
        _apply_style(ws.cell(row=row_num, column=5, value=r["subtotal"]), st[f"curr_{sfx}"])
        _apply_style(ws.cell(row=row_num, column=6, value=r["online_unit_price"]), st[f"curr_{sfx}"])
        _apply_style(ws.cell(row=row_num, column=7, value=r["store_unit_price"]), st[f"curr_{sfx}"])
        row_num += 1

    ws.row_dimensions[row_num].height = 22
    ws.merge_cells(start_row=row_num, start_column=1, end_row=row_num, end_column=2)
    ws.cell(row=row_num, column=1, value="TOTAL")
    _style_range(ws, 1, row_num, 2, row_num, st["total_label"])
    _apply_style(ws.cell(row=row_num, column=3, value=summary["total_qty"]), st["total_num"])
    _apply_style(ws.cell(row=row_num, column=4, value=""), st["total_label"])
    _apply_style(ws.cell(row=row_num, column=5, value=summary["total_buying_cost"]), st["total_curr"])
    _apply_style(ws.cell(row=row_num, column=6, value=summary["total_online_sales"]), st["total_curr"])
    _apply_style(ws.cell(row=row_num, column=7, value=summary["total_store_sales"]), st["total_curr"])

    buf = io.BytesIO()
    wb.save(buf)
    date_str = format_smart_date_str(start_date, end_date)
    frappe.local.response.filename = f"Qty_Produk_Terjual_{date_str}.xlsx"
    frappe.local.response.filecontent = buf.getvalue()
    frappe.local.response.type = "binary"


@frappe.whitelist()
def export_product_sales_pdf():
    import weasyprint
    from custom_erp.api.owner import _query_product_sales_report_data

    require_owner_access()
    p = _get_filter_params()
    start_date, end_date = p["start_date"], p["end_date"]
    pos_profile, warehouse = _resolve_branch(p["branch_filter"])
    data = _query_product_sales_report_data(
        start_date, end_date, pos_profile, warehouse, p["order_source_filter"]
    )
    summary = data["summary"]
    rows = data["rows"]
    branch_lbl = xml_escape(pos_profile or "Semua Cabang")
    period_lbl = xml_escape(format_smart_date_str(start_date, end_date))

    tr_html = []
    for r in rows:
        tr_html.append(
            "<tr>"
            f"<td><strong>{xml_escape(r['item_name'])}</strong></td>"
            f"<td>{xml_escape(r['item_group'])}</td>"
            f"<td class='num'>{_fmt_num_id(r['qty_sold'])}</td>"
            f"<td class='num'>{_fmt_num_id(r['buying_price'])}</td>"
            f"<td class='num'>{_fmt_num_id(r['subtotal'])}</td>"
            f"<td class='num'>{_fmt_num_id(r['online_unit_price'])}</td>"
            f"<td class='num'>{_fmt_num_id(r['store_unit_price'])}</td>"
            "</tr>"
        )

    html = f"""<!DOCTYPE html>
<html lang="id"><head><meta charset="utf-8" />
<style>
  @page {{ size: A4 landscape; margin: 12mm; }}
  body {{ font-family: Arial, sans-serif; color: #171717; font-size: 9pt; margin: 0; }}
  h1 {{ font-size: 14pt; margin: 0 0 2pt 0; }}
  .sub {{ font-size: 9pt; color: #525252; margin-bottom: 10pt; }}
  .sum-box {{ border: 1px solid #E2E2E2; margin-bottom: 10pt; width: 100%; border-collapse: collapse; }}
  .sum-box th {{ background: #F5F5F5; text-align: left; padding: 6pt 8pt; font-size: 8pt; color: #525252; border: 1px solid #E2E2E2; }}
  .sum-box td {{ padding: 7pt 8pt; font-size: 11pt; font-weight: 700; border: 1px solid #E2E2E2; }}
  table.data {{ width: 100%; border-collapse: collapse; }}
  table.data th {{ background: #F3F3F3; padding: 6pt 7pt; text-align: left; font-size: 8.5pt; border: 1px solid #E2E2E2; }}
  table.data td {{ padding: 5pt 7pt; border: 1px solid #EDEDED; }}
  table.data th.num, table.data td.num {{ text-align: right; }}
  tr.tot td {{ font-weight: 700; background: #F5F5F5; border-top: 1.5pt solid #171717; }}
</style></head><body>
  <h1>Qty Produk Terjual</h1>
  <div class="sub">{period_lbl} · {branch_lbl}</div>
  <table class="sum-box">
    <tr><th>Qty Terjual</th><th>Total Harga Beli</th><th>Total Harga Jual Online</th><th>Total Harga Jual di Toko</th></tr>
    <tr>
      <td>{_fmt_num_id(summary['total_qty'])}</td>
      <td>{_fmt_num_id(summary['total_buying_cost'])}</td>
      <td>{_fmt_num_id(summary['total_online_sales'])}</td>
      <td>{_fmt_num_id(summary['total_store_sales'])}</td>
    </tr>
  </table>
  <table class="data">
    <thead>
      <tr>
        <th>Produk</th><th>Kategori</th><th class="num">Qty Terjual</th>
        <th class="num">Harga Beli</th><th class="num">Subtotal</th>
        <th class="num">Harga Jual Online</th><th class="num">Harga Jual di Toko</th>
      </tr>
    </thead>
    <tbody>
      {''.join(tr_html) or "<tr><td colspan='7' style='text-align:center;color:#7C7C7C;padding:12pt;'>Belum ada data penjualan.</td></tr>"}
      <tr class="tot">
        <td colspan="2">TOTAL</td>
        <td class="num">{_fmt_num_id(summary['total_qty'])}</td>
        <td class="num">-</td>
        <td class="num">{_fmt_num_id(summary['total_buying_cost'])}</td>
        <td class="num">{_fmt_num_id(summary['total_online_sales'])}</td>
        <td class="num">{_fmt_num_id(summary['total_store_sales'])}</td>
      </tr>
    </tbody>
  </table>
</body></html>"""

    pdf_bytes = weasyprint.HTML(string=html).write_pdf()
    date_str = format_smart_date_str(start_date, end_date)
    frappe.local.response.filename = f"Qty_Produk_Terjual_{date_str}.pdf"
    frappe.local.response.filecontent = pdf_bytes
    frappe.local.response.type = "binary"


# ========================================
# REPORT A EXPORTS: BAHAN BAKU TERJUAL
# ========================================

@frappe.whitelist()
def export_raw_material_excel():
    import openpyxl
    from custom_erp.api.owner import _query_raw_material_report_data

    require_owner_access()
    p = _get_filter_params()
    start_date, end_date = p["start_date"], p["end_date"]
    pos_profile, warehouse = _resolve_branch(p["branch_filter"])
    data = _query_raw_material_report_data(
        start_date, end_date, pos_profile, warehouse, p["order_source_filter"]
    )
    summary = data["summary"]
    rows = data["rows"]

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Bahan Baku Terjual"
    st = _make_excel_styles()

    branch_lbl = pos_profile or "Semua Cabang"
    _set_header_banner(
        ws,
        st,
        "PENJUALAN BERDASARKAN BAHAN BAKU",
        f"{format_excel_subtitle(start_date, end_date)} | {branch_lbl}",
        7,
    )

    sum_headers = ["Jenis Bahan", "Total Qty Terpakai", "Total Menu Terjual", "Estimasi HPP Bahan"]
    sum_vals = [
        summary["total_materials"],
        summary["total_qty_used"],
        summary["total_menus_sold"],
        summary["total_material_cost"],
    ]
    spans = [(1, 2), (3, 4), (5, 5), (6, 7)]
    ws.row_dimensions[4].height = 20
    ws.row_dimensions[5].height = 22
    for (c1, c2), h, val in zip(spans, sum_headers, sum_vals):
        if c2 > c1:
            ws.merge_cells(start_row=4, start_column=c1, end_row=4, end_column=c2)
            ws.merge_cells(start_row=5, start_column=c1, end_row=5, end_column=c2)
        ws.cell(row=4, column=c1, value=h)
        _style_range(ws, c1, 4, c2, 4, st["subtitle"])
        ws.cell(row=5, column=c1, value=val)
        _style_range(ws, c1, 5, c2, 5, st["curr_c_odd"] if c1 == 6 else st["num_odd"])

    ws.row_dimensions[6].height = 8

    headers = ["Bahan Baku", "Kode", "Satuan", "Qty Terpakai", "Harga Beli", "Total Nilai", "Stok Saat Ini"]
    widths = {"A": 32, "B": 24, "C": 10, "D": 14, "E": 15, "F": 16, "G": 14}
    ws.row_dimensions[7].height = 22
    for c_idx, h in enumerate(headers, 1):
        _apply_style(ws.cell(row=7, column=c_idx, value=h), st["header"])
    for col, w in widths.items():
        ws.column_dimensions[col].width = w

    row_num = 8
    for idx, r in enumerate(rows):
        sfx = "even" if idx % 2 == 0 else "odd"
        _apply_style(ws.cell(row=row_num, column=1, value=r["item_name"]), st[f"text_l_{sfx}"])
        _apply_style(ws.cell(row=row_num, column=2, value=r["item_code"]), st[f"text_l_{sfx}"])
        _apply_style(ws.cell(row=row_num, column=3, value=r["uom"]), st[f"text_{sfx}"])
        _apply_style(ws.cell(row=row_num, column=4, value=r["qty_used"]), st[f"num_{sfx}"])
        _apply_style(ws.cell(row=row_num, column=5, value=r["buying_price"]), st[f"curr_{sfx}"])
        _apply_style(ws.cell(row=row_num, column=6, value=r["total_cost"]), st[f"curr_{sfx}"])
        _apply_style(ws.cell(row=row_num, column=7, value=r["current_stock"]), st[f"num_{sfx}"])
        row_num += 1

    ws.row_dimensions[row_num].height = 22
    ws.merge_cells(start_row=row_num, start_column=1, end_row=row_num, end_column=3)
    ws.cell(row=row_num, column=1, value="TOTAL")
    _style_range(ws, 1, row_num, 3, row_num, st["total_label"])
    _apply_style(ws.cell(row=row_num, column=4, value=summary["total_qty_used"]), st["total_num"])
    _apply_style(ws.cell(row=row_num, column=5, value=""), st["total_label"])
    _apply_style(ws.cell(row=row_num, column=6, value=summary["total_material_cost"]), st["total_curr"])
    _apply_style(ws.cell(row=row_num, column=7, value=""), st["total_label"])

    buf = io.BytesIO()
    wb.save(buf)
    date_str = format_smart_date_str(start_date, end_date)
    frappe.local.response.filename = f"Bahan_Baku_Terjual_{date_str}.xlsx"
    frappe.local.response.filecontent = buf.getvalue()
    frappe.local.response.type = "binary"


@frappe.whitelist()
def export_raw_material_pdf():
    import weasyprint
    from custom_erp.api.owner import _query_raw_material_report_data

    require_owner_access()
    p = _get_filter_params()
    start_date, end_date = p["start_date"], p["end_date"]
    pos_profile, warehouse = _resolve_branch(p["branch_filter"])
    data = _query_raw_material_report_data(
        start_date, end_date, pos_profile, warehouse, p["order_source_filter"]
    )
    summary = data["summary"]
    rows = data["rows"]
    branch_lbl = xml_escape(pos_profile or "Semua Cabang")
    period_lbl = xml_escape(format_smart_date_str(start_date, end_date))

    tr_html = []
    for r in rows:
        tr_html.append(
            "<tr>"
            f"<td><strong>{xml_escape(r['item_name'])}</strong></td>"
            f"<td>{xml_escape(r['item_code'])}</td>"
            f"<td>{xml_escape(r['uom'])}</td>"
            f"<td class='num'>{_fmt_num_id(r['qty_used'])}</td>"
            f"<td class='num'>{_fmt_num_id(r['buying_price'])}</td>"
            f"<td class='num'>{_fmt_num_id(r['total_cost'])}</td>"
            f"<td class='num'>{_fmt_num_id(r['current_stock'])}</td>"
            "</tr>"
        )

    html = f"""<!DOCTYPE html>
<html lang="id"><head><meta charset="utf-8" />
<style>
  @page {{ size: A4 landscape; margin: 12mm; }}
  body {{ font-family: Arial, sans-serif; color: #171717; font-size: 9pt; margin: 0; }}
  h1 {{ font-size: 14pt; margin: 0 0 2pt 0; }}
  .sub {{ font-size: 9pt; color: #525252; margin-bottom: 10pt; }}
  .sum-box {{ border: 1px solid #E2E2E2; margin-bottom: 10pt; width: 100%; border-collapse: collapse; }}
  .sum-box th {{ background: #F5F5F5; text-align: left; padding: 6pt 8pt; font-size: 8pt; color: #525252; border: 1px solid #E2E2E2; }}
  .sum-box td {{ padding: 7pt 8pt; font-size: 11pt; font-weight: 700; border: 1px solid #E2E2E2; }}
  table.data {{ width: 100%; border-collapse: collapse; }}
  table.data th {{ background: #F3F3F3; padding: 6pt 7pt; text-align: left; font-size: 8.5pt; border: 1px solid #E2E2E2; }}
  table.data td {{ padding: 5pt 7pt; border: 1px solid #EDEDED; }}
  table.data th.num, table.data td.num {{ text-align: right; }}
  tr.tot td {{ font-weight: 700; background: #F5F5F5; border-top: 1.5pt solid #171717; }}
</style></head><body>
  <h1>Penjualan Berdasarkan Bahan Baku</h1>
  <div class="sub">{period_lbl} · {branch_lbl}</div>
  <table class="sum-box">
    <tr><th>Jenis Bahan</th><th>Total Qty Terpakai</th><th>Total Menu Terjual</th><th>Estimasi HPP Bahan</th></tr>
    <tr>
      <td>{_fmt_num_id(summary['total_materials'])}</td>
      <td>{_fmt_num_id(summary['total_qty_used'])}</td>
      <td>{_fmt_num_id(summary['total_menus_sold'])}</td>
      <td>{_fmt_num_id(summary['total_material_cost'])}</td>
    </tr>
  </table>
  <table class="data">
    <thead>
      <tr>
        <th>Bahan Baku</th><th>Kode</th><th>Satuan</th>
        <th class="num">Qty Terpakai</th><th class="num">Harga Beli</th>
        <th class="num">Total Nilai</th><th class="num">Stok Saat Ini</th>
      </tr>
    </thead>
    <tbody>
      {''.join(tr_html) or "<tr><td colspan='7' style='text-align:center;color:#7C7C7C;padding:12pt;'>Belum ada data pemakaian bahan baku.</td></tr>"}
      <tr class="tot">
        <td colspan="3">TOTAL</td>
        <td class="num">{_fmt_num_id(summary['total_qty_used'])}</td>
        <td class="num">-</td>
        <td class="num">{_fmt_num_id(summary['total_material_cost'])}</td>
        <td class="num">-</td>
      </tr>
    </tbody>
  </table>
</body></html>"""

    pdf_bytes = weasyprint.HTML(string=html).write_pdf()
    date_str = format_smart_date_str(start_date, end_date)
    frappe.local.response.filename = f"Bahan_Baku_Terjual_{date_str}.pdf"
    frappe.local.response.filecontent = pdf_bytes
    frappe.local.response.type = "binary"
