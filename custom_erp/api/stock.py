import json
import frappe
from custom_erp.api.pos import _default_company, _default_warehouse


@frappe.whitelist()
def get_courier_items(warehouse=None, company=None):
    company = company or _default_company()
    warehouse = warehouse or _default_warehouse(company)

    report_res = frappe.call(
        "frappe.desk.query_report.run",
        report_name="Stock Projected Qty",
        filters={"company": company, "warehouse": warehouse},
    )

    stock_map = {}
    if report_res and "result" in report_res:
        for row in report_res["result"]:
            if isinstance(row, dict):
                stock_map[row.get("item_code")] = row

    items = frappe.db.sql(
        """
        SELECT
            name AS item_code,
            item_name,
            description,
            image,
            item_group,
            stock_uom AS uom
        FROM `tabItem`
        WHERE disabled = 0
          AND is_stock_item = 1
        ORDER BY item_name ASC
        """,
        as_dict=True,
    )

    final_list = []
    for i in items:
        code = i["item_code"]
        stok = stock_map.get(code, {})
        final_list.append(
            {
                "item_code": code,
                "item_name": i["item_name"],
                "description": i["description"] or "",
                "image_url": i["image"] or "",
                "item_group": i["item_group"],
                "uom": i["uom"],
                "actual_qty": stok.get("actual_qty") or 0,
                "projected_qty": stok.get("projected_qty") or 0,
                "reserved_pos": stok.get("reserved_qty_for_pos") or 0,
            }
        )

    return {"status": "success", "warehouse": warehouse, "items": final_list}


@frappe.whitelist()
def custom_create_stock_entry():
    data = frappe.form_dict
    purpose = data.get("purpose")
    from_wh = data.get("from_warehouse")
    to_wh = data.get("to_warehouse")
    items_raw = data.get("items")

    if not items_raw or not purpose:
        frappe.throw("Parameter 'items' dan 'purpose' wajib diisi.")

    items_list = json.loads(items_raw) if isinstance(items_raw, str) else items_raw

    se = frappe.get_doc(
        {
            "doctype": "Stock Entry",
            "purpose": purpose,
            "stock_entry_type": purpose,
            "from_warehouse": from_wh if purpose == "Material Transfer" else None,
            "to_warehouse": to_wh,
            "naming_series": "MAT-STE-.YYYY.-",
            "company": data.get("company") or _default_company(),
            "custom_courier_note": data.get("custom_courier_note") or "",
        }
    )

    for item in items_list:
        item_doc = frappe.get_cached_doc("Item", item.get("item_code"))
        se.append(
            "items",
            {
                "item_code": item.get("item_code"),
                "qty": item.get("qty"),
                "uom": item.get("uom") or item_doc.stock_uom,
                "conversion_factor": item.get("conversion_factor") or 1.0,
                "s_warehouse": from_wh if purpose == "Material Transfer" else None,
                "t_warehouse": to_wh,
                "allow_zero_valuation_rate": 1,
                "custom_courier_item_note": item.get("custom_courier_item_note") or "",
            },
        )

    se.insert()
    return {
        "status": "success",
        "name": se.name,
        "message": f"Draf {purpose} berhasil dibuat dengan nomor {se.name}",
    }


@frappe.whitelist()
def get_stock_entry_history(
    role_type=None, warehouse=None, time_filter=None, from_date=None, to_date=None
):
    filters = {}

    if role_type == "cashier":
        if not warehouse:
            frappe.throw("Parameter warehouse wajib diisi")
        filters["docstatus"] = 0
        filters["to_warehouse"] = warehouse
    else:
        filters["owner"] = frappe.session.user

    current_date = frappe.utils.nowdate()
    today_date = frappe.utils.getdate()

    if from_date and to_date:
        filters["creation"] = ["between", [from_date, to_date]]
    elif time_filter == "today":
        filters["creation"] = ["like", f"{current_date}%"]
    elif time_filter == "yesterday":
        yesterday = frappe.utils.add_days(current_date, -1)
        filters["creation"] = ["like", f"{yesterday}%"]
    elif time_filter == "this_week":
        start_week = frappe.utils.add_days(today_date, -today_date.weekday())
        filters["creation"] = ["between", [start_week, current_date]]
    elif time_filter == "this_month":
        start_month = f"{current_date[:7]}-01"
        filters["creation"] = ["between", [start_month, current_date]]
    elif time_filter == "tanggal1_15":
        filters["creation"] = ["between", [today_date.replace(day=1), today_date.replace(day=15)]]
    elif time_filter == "tanggal16_end":
        start_date = today_date.replace(day=16)
        end_date = frappe.utils.get_last_day(today_date)
        filters["creation"] = ["between", [start_date, end_date]]

    stock_entries = frappe.get_all(
        "Stock Entry",
        filters=filters,
        fields=[
            "name",
            "purpose",
            "posting_date",
            "docstatus",
            "total_outgoing_value",
            "from_warehouse",
            "to_warehouse",
            "custom_courier_note",
            "custom_cashier_note",
            "creation",
            "modified",
        ],
        order_by="creation desc",
        limit_page_length=100,
    )

    history = []
    for entry in stock_entries:
        items = frappe.get_all(
            "Stock Entry Detail",
            filters={"parent": entry.name},
            fields=[
                "item_name",
                "item_code",
                "qty",
                "uom",
                "custom_courier_item_note",
                "custom_cashier_item_note",
            ],
        )
        entry_dict = dict(entry)
        entry_dict["items"] = items
        history.append(entry_dict)

    return history


@frappe.whitelist()
def custom_stock_entry_detail(doc_name=None):
    if not doc_name:
        frappe.throw("Parameter 'doc_name' wajib diisi.")

    doc = frappe.get_doc("Stock Entry", doc_name)
    items = [
        {
            "item_code": d.item_code,
            "item_name": d.item_name,
            "qty": d.qty,
            "uom": d.uom,
            "custom_courier_item_note": d.get("custom_courier_item_note") or "",
            "custom_cashier_item_note": d.get("custom_cashier_item_note") or "",
        }
        for d in doc.items
    ]

    return {
        "status": "success",
        "name": doc.name,
        "purpose": doc.purpose,
        "docstatus": doc.docstatus,
        "posting_date": doc.posting_date,
        "from_warehouse": doc.from_warehouse,
        "to_warehouse": doc.to_warehouse,
        "custom_courier_note": doc.get("custom_courier_note") or "",
        "custom_cashier_note": doc.get("custom_cashier_note") or "",
        "creation": doc.creation,
        "modified": doc.modified,
        "items": items,
    }


@frappe.whitelist()
def custom_submit_stock_entry():
    data = frappe.form_dict
    doc_name = data.get("doc_name")
    cashier_note = data.get("custom_cashier_note")
    items_raw = data.get("items")

    if not doc_name:
        frappe.throw("Parameter 'doc_name' wajib diisi.")

    items_list = []
    if items_raw:
        items_list = json.loads(items_raw) if isinstance(items_raw, str) else items_raw

    doc = frappe.get_doc("Stock Entry", doc_name)
    if doc.docstatus != 0:
        frappe.throw(f"Stock Entry {doc_name} sudah divalidasi atau dibatalkan.")

    if cashier_note is not None:
        doc.custom_cashier_note = cashier_note

    if items_list:
        update_map = {it.get("item_code"): it for it in items_list if it.get("item_code")}
        for d in doc.items:
            if d.item_code in update_map:
                item_data = update_map[d.item_code]
                if item_data.get("custom_cashier_item_note") is not None:
                    d.custom_cashier_item_note = item_data.get("custom_cashier_item_note")
                if item_data.get("qty") is not None:
                    new_qty = float(item_data.get("qty"))
                    d.qty = new_qty
                    d.transfer_qty = new_qty * d.conversion_factor

    for d in doc.items:
        if not d.get("basic_rate"):
            d.allow_zero_valuation_rate = 1

    doc.save()
    doc.submit()

    return {
        "status": "success",
        "message": f"Stock Entry {doc_name} berhasil divalidasi dengan penyesuaian stok dan di-submit.",
    }
