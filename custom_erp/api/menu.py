import json
import re
import frappe
from frappe.utils import flt

from custom_erp.api.cash_ledger import _assert_branch_access, _get_allowed_profiles, _is_owner_or_admin
from custom_erp.api.pos import _clean_item_group, _get_branch_names

CHANNEL_PRICE_LISTS = {
    "dineIn": "Standard Selling",
    "gofood": "GoFood",
    "grabfood": "GrabFood",
    "shopeefood": "ShopeeFood",
}


def _require_menu_user():
    if frappe.session.user == "Guest":
        frappe.throw("Authentication required.", frappe.PermissionError)
    if not _is_owner_or_admin() and not _get_allowed_profiles():
        frappe.throw("Anda tidak memiliki akses cabang POS.", frappe.PermissionError)


def _slugify_code(name):
    slug = re.sub(r"[^A-Z0-9]+", "-", (name or "").upper()).strip("-")
    base = f"MENU-{slug[:40] or 'ITEM'}"
    code = base
    idx = 2
    while frappe.db.exists("Item", code):
        code = f"{base}-{idx}"
        idx += 1
    return code


@frappe.whitelist()
def get_menu_catalog(pos_profile=None):
    _require_menu_user()
    allowed = _get_allowed_profiles()
    if not pos_profile:
        if not allowed:
            return {"pos_profile": "", "warehouse": "", "products": [], "categories": [], "raw_materials": []}
        pos_profile = allowed[0]["name"]
    _assert_branch_access(pos_profile)

    pos_data = frappe.db.get_value(
        "POS Profile", pos_profile, ["warehouse", "selling_price_list"], as_dict=True
    ) or {}
    warehouse = pos_data.get("warehouse") or ""
    price_list = pos_data.get("selling_price_list") or "Standard Selling"

    bin_map = {}
    if warehouse:
        for r in frappe.db.sql(
            "SELECT item_code, IFNULL(actual_qty, 0) AS actual_qty, IFNULL(projected_qty, 0) AS projected_qty FROM `tabBin` WHERE warehouse = %s",
            (warehouse,),
            as_dict=True,
        ):
            bin_map[r["item_code"]] = {
                "actual_qty": flt(r["actual_qty"]),
                "projected_qty": flt(r["projected_qty"]),
            }

    target_pls = tuple({price_list, "Standard Selling", "GoFood", "GrabFood", "ShopeeFood"})
    price_map = {}
    for pr in frappe.db.sql(
        """
        SELECT item_code, price_list, price_list_rate
        FROM `tabItem Price`
        WHERE selling = 1
          AND price_list IN %s
          AND (valid_from IS NULL OR valid_from <= CURDATE())
          AND (valid_upto IS NULL OR valid_upto >= CURDATE())
        ORDER BY valid_from ASC, modified ASC
        """,
        (target_pls,),
        as_dict=True,
    ):
        price_map.setdefault(pr["item_code"], {})[pr["price_list"]] = flt(pr["price_list_rate"])

    bundle_rows = frappe.db.sql(
        """
        SELECT pbi.parent AS bundle_item, pbi.item_code, pbi.qty,
               COALESCE(NULLIF(i.item_name, ''), pbi.item_code) AS item_name,
               IFNULL(i.stock_uom, 'Nos') AS uom
        FROM `tabProduct Bundle Item` pbi
        LEFT JOIN `tabItem` i ON i.name = pbi.item_code
        """,
        as_dict=True,
    )
    bundle_map = {}
    for br in bundle_rows:
        bundle_map.setdefault(br["bundle_item"], []).append(
            {
                "item_code": br["item_code"],
                "item_name": br["item_name"],
                "qty": flt(br["qty"]),
                "uom": br["uom"],
            }
        )

    disabled_set = set(
        frappe.get_all(
            "Branch Menu Status",
            filters={"pos_profile": pos_profile, "is_disabled": 1},
            pluck="item_code",
        )
    )

    profile_item_groups = frappe.get_all(
        "POS Item Group", filters={"parent": pos_profile}, pluck="item_group"
    )
    query = """
        SELECT name AS item_code, item_name, description, image, item_group,
               is_stock_item, stock_uom, custom_display_category
        FROM `tabItem`
        WHERE disabled = 0
          AND is_sales_item = 1
          AND IFNULL(item_group, '') NOT LIKE '%%Bahan Baku%%'
    """
    params = []
    if profile_item_groups:
        if len(profile_item_groups) == 1:
            query += " AND item_group = %s"
            params.append(profile_item_groups[0])
        else:
            query += " AND item_group IN %s"
            params.append(tuple(profile_item_groups))
    query += " ORDER BY item_group ASC, item_name ASC"

    items = frappe.db.sql(query, tuple(params), as_dict=True)

    branch_names = _get_branch_names()
    all_leaf_item_groups = frappe.db.sql_list(
        "SELECT name FROM `tabItem Group` WHERE is_group = 0 AND name NOT LIKE '%%Bahan Baku%%' ORDER BY name ASC"
    )
    cat_set = set()

    products = []
    for p in items:
        code = p["item_code"]
        clean_group = _clean_item_group(
            p["item_group"], branch_names=branch_names, override=p.get("custom_display_category")
        )
        if clean_group:
            cat_set.add(clean_group)

        ip = price_map.get(code, {})
        base_price = flt(ip.get(price_list, ip.get("Standard Selling", 0.0)))
        channel_prices = {
            "dineIn": base_price,
            "gofood": flt(ip.get("GoFood", 0.0)),
            "grabfood": flt(ip.get("GrabFood", 0.0)),
            "shopeefood": flt(ip.get("ShopeeFood", 0.0)),
        }

        b_items = bundle_map.get(code, [])
        is_bundle = code in bundle_map
        if is_bundle:
            portions = []
            for comp in b_items:
                cs = bin_map.get(comp["item_code"], {}).get("projected_qty", 0.0)
                if comp["qty"] > 0:
                    portions.append(cs / comp["qty"])
            projected_qty = int(min(portions)) if portions else 0
            actual_qty = projected_qty
            has_stock_tracking = True
        elif int(p.get("is_stock_item") or 0) == 1:
            st = bin_map.get(code, {})
            actual_qty = flt(st.get("actual_qty", 0.0))
            projected_qty = flt(st.get("projected_qty", 0.0))
            has_stock_tracking = True
        else:
            actual_qty = 0.0
            projected_qty = 0.0
            has_stock_tracking = False

        products.append(
            {
                "item_code": code,
                "item_name": p["item_name"] or code,
                "description": p.get("description") or "",
                "image_url": p.get("image") or "",
                "item_group": p["item_group"] or "",
                "display_category": clean_group or p["item_group"] or "",
                "uom": p.get("stock_uom") or "Nos",
                "channel_prices": channel_prices,
                "selling_price": base_price,
                "actual_qty": actual_qty,
                "projected_qty": projected_qty,
                "has_stock_tracking": has_stock_tracking,
                "in_stock": (projected_qty > 0) if has_stock_tracking else True,
                "is_bundle": is_bundle,
                "bundle_items": b_items,
                "is_disabled": code in disabled_set,
            }
        )

    raw_materials = frappe.db.sql(
        """
        SELECT name AS item_code, item_name, IFNULL(stock_uom, 'Nos') AS uom
        FROM `tabItem`
        WHERE disabled = 0
          AND is_stock_item = 1
          AND IFNULL(item_group, '') LIKE '%%Bahan Baku%%'
        ORDER BY item_name ASC
        """,
        as_dict=True,
    )

    return {
        "pos_profile": pos_profile,
        "warehouse": warehouse,
        "products": products,
        "categories": sorted(c for c in cat_set if c),
        "all_categories": sorted(c for c in all_leaf_item_groups if c),
        "raw_materials": raw_materials,
    }


@frappe.whitelist()
def toggle_branch_menu(pos_profile=None, item_codes=None, is_disabled=0):
    _require_menu_user()
    if not pos_profile:
        frappe.throw("Cabang (pos_profile) wajib dipilih.")
    _assert_branch_access(pos_profile)

    if isinstance(item_codes, str):
        stripped = item_codes.strip()
        if stripped.startswith("["):
            codes = json.loads(stripped)
        else:
            codes = [stripped] if stripped else []
    elif isinstance(item_codes, list):
        codes = [str(c).strip() for c in item_codes if str(c).strip()]
    else:
        codes = []

    if not codes:
        frappe.throw("Pilih minimal 1 menu.")

    flag = 1 if int(is_disabled or 0) else 0
    for code in codes:
        existing = frappe.db.get_value(
            "Branch Menu Status",
            {"pos_profile": pos_profile, "item_code": code},
            "name",
        )
        if existing:
            frappe.db.set_value("Branch Menu Status", existing, "is_disabled", flag)
        elif flag == 1:
            doc = frappe.get_doc(
                {
                    "doctype": "Branch Menu Status",
                    "pos_profile": pos_profile,
                    "item_code": code,
                    "is_disabled": 1,
                }
            )
            doc.insert(ignore_permissions=True)

    frappe.db.commit()
    return {"status": "ok", "count": len(codes), "is_disabled": flag}


@frappe.whitelist()
def save_menu_item(
    item_code=None,
    item_name=None,
    item_group=None,
    image=None,
    description=None,
    prices=None,
    is_bundle=0,
    bundle_items=None,
):
    _require_menu_user()
    item_name = (item_name or "").strip()
    if not item_name:
        frappe.throw("Nama Menu wajib diisi.")

    item_group = (item_group or "").strip() or "Menu Satuan"
    if not frappe.db.exists("Item Group", item_group):
        fallback_group = frappe.db.get_value(
            "Item Group", {"is_group": 0, "name": ["not like", "%Bahan Baku%"]}, "name"
        )
        if fallback_group:
            item_group = fallback_group

    is_bundle_flag = 1 if int(is_bundle or 0) else 0
    parsed_prices = json.loads(prices) if isinstance(prices, str) else (prices or {})
    parsed_bundle = json.loads(bundle_items) if isinstance(bundle_items, str) else (bundle_items or [])
    valid_bundle = [
        {"item_code": str(b.get("item_code") or "").strip(), "qty": flt(b.get("qty") or 0)}
        for b in (parsed_bundle or [])
        if isinstance(b, dict) and str(b.get("item_code") or "").strip() and flt(b.get("qty") or 0) > 0
    ]

    if is_bundle_flag and not valid_bundle:
        frappe.throw("Tambahkan minimal 1 bahan baku untuk menu Bundle.")

    item_code = (item_code or "").strip()
    is_new = not item_code or not frappe.db.exists("Item", item_code)
    if is_new:
        code = _slugify_code(item_name)
        item_doc = frappe.get_doc(
            {
                "doctype": "Item",
                "item_code": code,
                "item_name": item_name,
                "item_group": item_group,
                "stock_uom": "Nos",
                "is_sales_item": 1,
                "is_stock_item": 0 if is_bundle_flag else 1,
                "image": (image or "").strip() if image is not None else "",
                "description": (description or "").strip() if description is not None else "",
            }
        )
        item_doc.insert(ignore_permissions=True)
        item_code = item_doc.name
    else:
        item_doc = frappe.get_doc("Item", item_code)
        item_doc.item_name = item_name
        item_doc.item_group = item_group
        if image is not None:
            item_doc.image = (image or "").strip()
        if description is not None:
            item_doc.description = (description or "").strip()
        has_sle = bool(frappe.db.exists("Stock Ledger Entry", {"item_code": item_code, "is_cancelled": 0}))
        if is_bundle_flag and not has_sle and item_doc.is_stock_item:
            item_doc.is_stock_item = 0
        item_doc.save(ignore_permissions=True)

    # Upsert Item Prices per channel
    for key, pl_name in CHANNEL_PRICE_LISTS.items():
        if key not in parsed_prices:
            continue
        if not frappe.db.exists("Price List", pl_name):
            continue
        rate = flt(parsed_prices.get(key))
        existing_ip = frappe.db.get_value(
            "Item Price",
            {"item_code": item_code, "price_list": pl_name, "selling": 1},
            "name",
        )
        if rate > 0:
            if existing_ip:
                frappe.db.set_value("Item Price", existing_ip, "price_list_rate", rate)
            else:
                ip_doc = frappe.get_doc(
                    {
                        "doctype": "Item Price",
                        "item_code": item_code,
                        "price_list": pl_name,
                        "price_list_rate": rate,
                        "selling": 1,
                    }
                )
                ip_doc.insert(ignore_permissions=True)
        elif existing_ip and key != "dineIn":
            frappe.delete_doc("Item Price", existing_ip, ignore_permissions=True)

    # Upsert / remove Product Bundle
    existing_bundle = frappe.db.exists("Product Bundle", item_code)
    if is_bundle_flag:
        if existing_bundle:
            pb_doc = frappe.get_doc("Product Bundle", existing_bundle)
            pb_doc.set("items", [])
            for b in valid_bundle:
                pb_doc.append("items", {"item_code": b["item_code"], "qty": b["qty"]})
            pb_doc.save(ignore_permissions=True)
        else:
            pb_doc = frappe.get_doc(
                {
                    "doctype": "Product Bundle",
                    "new_item_code": item_code,
                    "items": [{"item_code": b["item_code"], "qty": b["qty"]} for b in valid_bundle],
                }
            )
            pb_doc.insert(ignore_permissions=True)
    elif existing_bundle:
        frappe.delete_doc("Product Bundle", existing_bundle, ignore_permissions=True)

    frappe.db.commit()
    return {"status": "saved", "item_code": item_code, "item_name": item_name, "is_new": is_new}
