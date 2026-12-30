import re
import frappe


CHANNEL_SUFFIX_MAP = {
    "-GFD": "gofood",
    "-GRB": "grabfood",
    "-SHP": "shopeefood",
    "-DIT": "dineIn",
    "-POS": "dineIn",
}

CHANNEL_SUFFIX_RE = re.compile(r"-(GFD|GRB|SHP|DIT|POS)$", re.IGNORECASE)
BRANCH_PREFIX_RE = re.compile(r"^[A-Z]{2,4}-")
CATEGORY_CHANNEL_SUFFIX_RE = re.compile(r"\s*-\s*(GFD|GRB|SHP|DIT|POS)$", re.IGNORECASE)


def _default_company():
    return (
        frappe.defaults.get_global_default("company")
        or frappe.db.get_value("Company", {}, "name")
        or ""
    )


def _default_warehouse(company=None):
    filters = {"is_group": 0, "disabled": 0}
    if company:
        filters["company"] = company
    return frappe.db.get_value("Warehouse", filters, "name") or ""


def _get_branch_names():
    """Collect branch names from POS Profiles (e.g. 'POS - Sukahati' -> 'Sukahati')."""
    names = set()
    for p in frappe.get_all("POS Profile", pluck="name"):
        if p.startswith("POS - "):
            names.add(p[6:].strip())
        else:
            names.add(p.strip())
    return sorted(names, key=len, reverse=True)


def _extract_order_source_type(item_code, override=None):
    if override:
        return override.strip()
    upper = (item_code or "").upper()
    for suffix, source in CHANNEL_SUFFIX_MAP.items():
        if upper.endswith(suffix):
            return source
    return "dineIn"


def _extract_base_item_code(item_code, override=None):
    if override:
        return override.strip()
    code = (item_code or "").strip()
    code = CHANNEL_SUFFIX_RE.sub("", code)
    code = BRANCH_PREFIX_RE.sub("", code)
    return code


def _clean_item_group(item_group, branch_names=None, override=None):
    if override:
        return override.strip()
    cat = (item_group or "").strip()
    for b in branch_names or []:
        prefix = f"{b} - "
        if cat.lower().startswith(prefix.lower()):
            cat = cat[len(prefix):].strip()
            break
    cat = CATEGORY_CHANNEL_SUFFIX_RE.sub("", cat).strip()
    return cat


@frappe.whitelist()
def get_user_profile():
    user = frappe.session.user
    if user == "Guest":
        return {"error": "Authentication required"}

    user_data = frappe.db.get_value(
        "User",
        user,
        ["full_name", "email", "role_profile_name"],
        as_dict=True,
    )

    roles_data = frappe.db.get_all("Has Role", filters={"parent": user}, pluck="role")
    is_administrator = user == "Administrator" or "System Manager" in roles_data

    assigned_profiles = frappe.db.sql(
        """
        SELECT pf.name, pf.warehouse, pf.cost_center, pfu.`default`
        FROM `tabPOS Profile User` pfu
        INNER JOIN `tabPOS Profile` pf ON pf.name = pfu.parent
        WHERE pfu.user = %s AND pf.disabled = 0
        ORDER BY pfu.`default` DESC, pf.name ASC
        """,
        (user,),
        as_dict=True,
    )

    pos_profiles = []
    default_pos_profile = None
    for profile in assigned_profiles:
        is_default = profile.get("default") or 0
        pos_profiles.append(
            {
                "name": profile.get("name"),
                "warehouse": profile.get("warehouse"),
                "cost_center": profile.get("cost_center"),
                "is_default": is_default,
            }
        )
        if is_default and not default_pos_profile:
            default_pos_profile = profile.get("name")

    return {
        "full_name": user_data.get("full_name") if user_data else None,
        "email": user_data.get("email") if user_data else None,
        "role_profile": user_data.get("role_profile_name") if user_data else None,
        "is_administrator": is_administrator,
        "pos_profiles": pos_profiles,
        "default_pos_profile": default_pos_profile,
    }


@frappe.whitelist()
def custom_get_products(
    pos_profile=None,
    warehouse=None,
    company=None,
    category=None,
    search=None,
    price_list=None,
    limit=None,
    offset=0,
):
    company = company or _default_company()

    profile_item_groups = []
    if pos_profile:
        pos_data = frappe.db.get_value(
            "POS Profile", pos_profile, ["warehouse", "selling_price_list", "company"], as_dict=True
        )
        if pos_data:
            warehouse = warehouse or pos_data.warehouse
            price_list = price_list or pos_data.selling_price_list
            company = pos_data.company or company

        profile_item_groups = frappe.get_all(
            "POS Item Group", filters={"parent": pos_profile}, pluck="item_group"
        )

    warehouse = warehouse or _default_warehouse(company)
    price_list = price_list or "Standard Selling"

    # Read warehouse stock directly from tabBin (faster and avoids report permission quirks in v16)
    bin_cols = set(frappe.db.get_table_columns("Bin") or [])
    reserved_col = "reserved_qty_for_pos" if "reserved_qty_for_pos" in bin_cols else "0"
    bin_rows = frappe.db.sql(
        f"""
        SELECT
            item_code,
            IFNULL(actual_qty, 0) AS actual_qty,
            IFNULL(projected_qty, 0) AS projected_qty,
            IFNULL({reserved_col}, 0) AS reserved_pos
        FROM `tabBin`
        WHERE warehouse = %s
        """,
        (warehouse,),
        as_dict=True,
    )
    accurate_stock_map = {
        r["item_code"]: {
            "actual_qty": float(r["actual_qty"] or 0),
            "projected_qty": float(r["projected_qty"] or 0),
            "reserved_pos": float(r["reserved_pos"] or 0),
        }
        for r in bin_rows
    }

    # Batch-fetch active selling prices across channel Price Lists
    target_price_lists = list({price_list, "Standard Selling", "GoFood", "GrabFood", "ShopeeFood"})
    price_rows = frappe.db.sql(
        """
        SELECT item_code, price_list, price_list_rate
        FROM `tabItem Price`
        WHERE selling = 1
          AND price_list IN %s
          AND (valid_from IS NULL OR valid_from <= CURDATE())
          AND (valid_upto IS NULL OR valid_upto >= CURDATE())
        ORDER BY valid_from ASC, modified ASC
        """,
        (tuple(target_price_lists),),
        as_dict=True,
    )
    price_map = {}
    for pr in price_rows:
        price_map.setdefault(pr["item_code"], {})[pr["price_list"]] = float(pr["price_list_rate"] or 0)

    query = """
        SELECT
            i.name AS item_code,
            i.item_name,
            i.description,
            i.image,
            i.item_group,
            i.is_stock_item,
            i.stock_uom,
            i.custom_base_item_code,
            i.custom_order_source_type,
            i.custom_display_category
        FROM `tabItem` i
        WHERE i.disabled = 0
          AND i.is_sales_item = 1
          AND IFNULL(i.item_group, '') NOT LIKE '%%Bahan Baku%%'
    """

    conditions = []
    values = []

    if profile_item_groups:
        if len(profile_item_groups) == 1:
            conditions.append("i.item_group = %s")
            values.append(profile_item_groups[0])
        else:
            conditions.append("i.item_group IN %s")
            values.append(tuple(profile_item_groups))

    if search:
        conditions.append("(i.item_name LIKE %s OR i.name LIKE %s)")
        search_term = f"%{search}%"
        values.extend([search_term, search_term])

    if conditions:
        query += " AND " + " AND ".join(conditions)

    query += " ORDER BY i.item_group ASC, i.item_name ASC"
    products = frappe.db.sql(query, values, as_dict=True)

    bundle_rows = frappe.get_all(
        "Product Bundle Item",
        fields=["parent as bundle_item", "item_code as component_code", "qty as qty_needed"],
    )
    bundle_map = {}
    for row in bundle_rows:
        bundle_map.setdefault(row.bundle_item, []).append(row)

    branch_disabled = set()
    if pos_profile:
        branch_disabled = set(
            frappe.get_all(
                "Branch Menu Status",
                filters={"pos_profile": pos_profile, "is_disabled": 1},
                pluck="item_code",
            )
        )

    branch_names = _get_branch_names()
    all_categories = set()
    final_products = []

    for p in products:
        item_code = p["item_code"]
        if item_code in branch_disabled:
            continue
        clean_group = _clean_item_group(
            p["item_group"], branch_names=branch_names, override=p.get("custom_display_category")
        )
        if clean_group:
            all_categories.add(clean_group)

        if category and clean_group != category and p["item_group"] != category:
            continue

        order_source_type = _extract_order_source_type(
            item_code, override=p.get("custom_order_source_type")
        )
        base_item_code = _extract_base_item_code(
            item_code, override=p.get("custom_base_item_code")
        )

        item_prices = price_map.get(item_code, {})
        base_price = float(item_prices.get(price_list, item_prices.get("Standard Selling", 0.0)) or 0.0)
        channel_prices = {
            "dineIn": base_price,
            "takeaway": base_price,
            "gofood": float(item_prices.get("GoFood", base_price) or 0.0),
            "grabfood": float(item_prices.get("GrabFood", base_price) or 0.0),
            "shopeefood": float(item_prices.get("ShopeeFood", base_price) or 0.0),
        }

        if item_code in bundle_map:
            portions = []
            for comp in bundle_map[item_code]:
                comp_stock = accurate_stock_map.get(comp.component_code, {}).get("projected_qty", 0)
                if comp.qty_needed > 0:
                    portions.append(comp_stock / comp.qty_needed)
            projected_qty = int(min(portions)) if portions else 0
            actual_qty = projected_qty
            reserved_pos = 0
            uom = ""
        else:
            stock_data = accurate_stock_map.get(item_code, {})
            actual_qty = stock_data.get("actual_qty", 0)
            projected_qty = stock_data.get("projected_qty", 0)
            reserved_pos = stock_data.get("reserved_pos", 0)
            uom = p.get("stock_uom") or ""

        final_products.append(
            {
                "item_code": item_code,
                "base_item_code": base_item_code,
                "item_name": p["item_name"],
                "description": p["description"] or "",
                "image_url": p["image"] or "",
                "item_group": clean_group,
                "order_source_type": order_source_type,
                "is_default_variant": order_source_type == "dineIn",
                "selling_price": base_price,
                "channel_prices": channel_prices,
                "actual_qty": float(actual_qty or 0),
                "projected_qty": float(projected_qty or 0),
                "reserved_pos": float(reserved_pos or 0),
                "uom": uom,
                "is_bundle": item_code in bundle_map,
                "in_stock": projected_qty > 0,
            }
        )

    total_count = len(final_products)
    offset_int = int(offset or 0)
    if limit is not None and str(limit).strip() != "":
        limit_int = int(limit)
        paginated_products = final_products[offset_int : offset_int + limit_int]
    elif offset_int > 0:
        paginated_products = final_products[offset_int:]
    else:
        paginated_products = final_products

    return {
        "status": "success",
        "warehouse": warehouse,
        "count": total_count,
        "categories": sorted(all_categories),
        "products": paginated_products,
    }
