import frappe
from custom_erp.setup.seed import (
    DEFAULT_MODES_OF_PAYMENT,
    ensure_pos_write_off_account,
    run as run_general_seed,
)

SARIMAYA_BRANCHES = ["Ciwaringin", "Merdeka", "Dramaga", "Sukahati"]

SARIMAYA_CASHIERS = {
    "Ciwaringin": {"email": "c-kasir@sarimaya.id", "first_name": "Kasir Ciwaringin"},
    "Merdeka": {"email": "m-kasir@sarimaya.id", "first_name": "Kasir Merdeka"},
    "Dramaga": {"email": "d-kasir@sarimaya.id", "first_name": "Kasir Dramaga"},
    "Sukahati": {"email": "s-kasir@sarimaya.id", "first_name": "Kasir Sukahati"},
}

SARIMAYA_EXTRA_USERS = [
    {"email": "owner@sarimaya.id", "first_name": "Owner Sarimaya", "role_profile_name": "Owner"},
    {"email": "kurir@sarimaya.id", "first_name": "Kurir Sarimaya", "role_profile_name": "Courier"},
]


def _ensure_user(email, first_name, role_profile_name, password=None):
    """Create or update a preset User with matching Role Profile (Module Profile auto-syncs via hook)."""
    if frappe.db.exists("User", email):
        user = frappe.get_doc("User", email)
        if user.role_profile_name != role_profile_name:
            user.role_profile_name = role_profile_name
            user.save(ignore_permissions=True)
        return email

    user = frappe.get_doc(
        {
            "doctype": "User",
            "email": email,
            "first_name": first_name,
            "enabled": 1,
            "user_type": "System User",
            "send_welcome_email": 0,
            "role_profile_name": role_profile_name,
            "new_password": password or "sarimaya123",
        }
    )
    user.insert(ignore_permissions=True)
    return user.name


def _configure_sarimaya_pos_profile(branch_name, company, cashier_email):
    """Configure standard Sarimaya POS Profile settings, payments, item_groups, and applicable_for_users."""
    pos_name = f"POS - {branch_name}"
    if not frappe.db.exists("POS Profile", pos_name):
        return None

    pos = frappe.get_doc("POS Profile", pos_name)
    write_off_acc = ensure_pos_write_off_account(company=company)
    if write_off_acc:
        pos.write_off_account = write_off_acc

    pos.write_off_limit = 1000.0
    pos.ignore_pricing_rule = 1
    pos.allow_rate_change = 1
    pos.allow_discount_change = 1
    pos.validate_stock_on_save = 0
    pos.hide_unavailable_items = 1
    pos.update_stock = 1

    # Ensure all standard payment methods are attached
    existing_payments = {p.mode_of_payment for p in (pos.payments or [])}
    for m in DEFAULT_MODES_OF_PAYMENT:
        mname = m["mode_of_payment"]
        if mname not in existing_payments and frappe.db.exists(
            "Mode of Payment Account", {"parent": mname, "company": company}
        ):
            pos.append(
                "payments",
                {
                    "mode_of_payment": mname,
                    "default": 1 if mname == "Cash" else 0,
                    "allow_in_returns": 1 if mname == "Cash" else 0,
                },
            )

    # Filter Item Groups matching "<Branch> - %" (excluding Bahan Baku)
    branch_item_groups = frappe.get_all(
        "Item Group",
        filters=[
            ["name", "like", f"{branch_name} - %"],
            ["name", "not like", "%Bahan Baku%"],
            ["is_group", "=", 0],
        ],
        order_by="name asc",
        pluck="name",
    )
    if branch_item_groups:
        pos.item_groups = []
        for ig in branch_item_groups:
            pos.append("item_groups", {"item_group": ig})

    # Register branch cashier, default courier (+ Administrator) in Applicable for Users
    existing_users = {u.user for u in (pos.applicable_for_users or [])}
    if cashier_email and cashier_email not in existing_users:
        pos.append("applicable_for_users", {"user": cashier_email, "default": 1})
    if frappe.db.exists("User", "kurir@sarimaya.id") and "kurir@sarimaya.id" not in existing_users:
        pos.append("applicable_for_users", {"user": "kurir@sarimaya.id", "default": 0})
    if "Administrator" not in existing_users:
        pos.append("applicable_for_users", {"user": "Administrator", "default": 0})

    pos.save(ignore_permissions=True)
    return {
        "pos_profile": pos.name,
        "cashier": cashier_email,
        "item_groups_count": len(pos.item_groups or []),
        "payments": [p.mode_of_payment for p in (pos.payments or [])],
    }


def run(company=None, branches=None, default_password=None):
    """Sarimaya Preset seed: General seed + 4 branches, POS config, Item Group filters, & branch Users.

    Does NOT touch or delete any imported Item, Item Group, Product Bundle, or Item Price.
    """
    target_branches = branches or SARIMAYA_BRANCHES
    result = run_general_seed(company=company, branches=target_branches, cleanup_item_groups=True)

    resolved_company = (
        company
        or frappe.defaults.get_global_default("company")
        or frappe.db.get_value("Company", {}, "name")
    )

    users_created = []
    pos_configured = []

    for extra in SARIMAYA_EXTRA_USERS:
        users_created.append(
            _ensure_user(
                extra["email"], extra["first_name"], extra["role_profile_name"], password=default_password
            )
        )

    for branch in target_branches:
        cashier_info = SARIMAYA_CASHIERS.get(branch)
        cashier_email = None
        if cashier_info:
            cashier_email = _ensure_user(
                cashier_info["email"],
                cashier_info["first_name"],
                "Cashier",
                password=default_password,
            )
            users_created.append(cashier_email)

        cfg = _configure_sarimaya_pos_profile(branch, resolved_company, cashier_email)
        if cfg:
            pos_configured.append(cfg)

    frappe.db.commit()
    result["users"] = users_created
    result["pos_configured"] = pos_configured
    result["images"] = seed_item_images(only_default_variant=True, overwrite=False, dry_run=False)
    return result


def seed_stock(target_menu_qty=100, branches=None, company=None, top_up=True, dry_run=False):
    """Create Material Receipt Stock Entry per branch so every menu has at least `target_menu_qty` portions.

    For Product Bundles, computes component_qty = target_menu_qty * max(bundle_item.qty)
    so components with qty > 1 (e.g. 4 pcs per portion) receive 100 * 4 = 400.
    """
    target_qty = float(target_menu_qty or 100)
    target_branches = branches or SARIMAYA_BRANCHES
    if isinstance(target_branches, str):
        import json
        target_branches = json.loads(target_branches)

    resolved_company = (
        company
        or frappe.defaults.get_global_default("company")
        or frappe.db.get_value("Company", {}, "name")
    )
    abbr = frappe.db.get_value("Company", resolved_company, "abbr") if resolved_company else None

    # Preload all Product Bundle items
    bundle_rows = frappe.get_all(
        "Product Bundle Item",
        fields=["parent", "item_code", "qty"],
    )
    bundle_map = {}
    for row in bundle_rows:
        bundle_map.setdefault(row.parent, []).append(row)

    results = []
    for branch in target_branches:
        wh_name = f"WH - {branch} - {abbr}" if abbr else f"WH - {branch}"
        if not frappe.db.exists("Warehouse", wh_name):
            results.append({"branch": branch, "status": "skipped", "reason": f"Warehouse {wh_name} not found"})
            continue

        # Collect branch items from POS Profile item_groups or "<Branch> - %" item groups
        pos_name = f"POS - {branch}"
        item_groups = []
        if frappe.db.exists("POS Profile", pos_name):
            item_groups = frappe.get_all("POS Item Group", filters={"parent": pos_name}, pluck="item_group")
        if not item_groups:
            item_groups = frappe.get_all(
                "Item Group", filters=[["name", "like", f"{branch} - %"]], pluck="name"
            )

        branch_items = []
        if item_groups:
            branch_items = frappe.get_all(
                "Item",
                filters={"disabled": 0, "item_group": ["in", item_groups]},
                fields=["name", "is_stock_item", "stock_uom"],
            )

        required_qty = {}
        for it in branch_items:
            code = it.name
            if code in bundle_map:
                for comp in bundle_map[code]:
                    comp_code = comp.item_code
                    if not frappe.db.get_value("Item", comp_code, "is_stock_item"):
                        continue
                    needed = target_qty * float(comp.qty or 1)
                    if needed > required_qty.get(comp_code, 0):
                        required_qty[comp_code] = needed
            elif it.is_stock_item:
                if target_qty > required_qty.get(code, 0):
                    required_qty[code] = target_qty

        # Check current Bin stock if top_up=True
        bin_map = {}
        if top_up and required_qty:
            bins = frappe.get_all(
                "Bin",
                filters={"warehouse": wh_name, "item_code": ["in", list(required_qty.keys())]},
                fields=["item_code", "actual_qty"],
            )
            bin_map = {b.item_code: float(b.actual_qty or 0) for b in bins}

        items_to_receive = []
        for comp_code, needed in sorted(required_qty.items()):
            current = bin_map.get(comp_code, 0.0) if top_up else 0.0
            add_qty = max(0.0, needed - current)
            if add_qty > 0:
                uom = frappe.db.get_value("Item", comp_code, "stock_uom") or "Nos"
                items_to_receive.append(
                    {
                        "item_code": comp_code,
                        "qty": add_qty,
                        "uom": uom,
                        "conversion_factor": 1.0,
                        "t_warehouse": wh_name,
                        "allow_zero_valuation_rate": 1,
                    }
                )

        if dry_run or not items_to_receive:
            results.append(
                {
                    "branch": branch,
                    "warehouse": wh_name,
                    "status": "dry_run" if dry_run else "up_to_date",
                    "items_count": len(items_to_receive),
                    "sample": items_to_receive[:5],
                }
            )
            continue

        se = frappe.get_doc(
            {
                "doctype": "Stock Entry",
                "purpose": "Material Receipt",
                "stock_entry_type": "Material Receipt",
                "to_warehouse": wh_name,
                "company": resolved_company,
                "remarks": f"Initial stock seed ({int(target_qty)} menu portions) for {branch}",
                "items": items_to_receive,
            }
        )
        se.insert(ignore_permissions=True)
        se.submit()
        results.append(
            {
                "branch": branch,
                "warehouse": wh_name,
                "status": "submitted",
                "stock_entry": se.name,
                "items_count": len(items_to_receive),
            }
        )

    if not dry_run:
        frappe.db.commit()
    return results


def seed_item_images(only_default_variant=True, overwrite=False, dry_run=False):
    """Assign bundled Item images from sarimaya_item_images.json by exact base_item_code or item_name.

    By default, only updates default/Dine-In variants (-DIT or no channel suffix), skipping -GFD/-GRB/-SHP.
    """
    import json
    import os
    from custom_erp.api.pos import _extract_base_item_code, _extract_order_source_type

    map_path = os.path.join(os.path.dirname(__file__), "sarimaya_item_images.json")
    if not os.path.exists(map_path):
        frappe.throw("sarimaya_item_images.json tidak ditemukan.")

    with open(map_path, encoding="utf-8") as f:
        mappings = json.load(f)

    by_base = {}
    by_name = {}
    for m in mappings:
        fname = m.get("filename")
        if not fname:
            continue
        if m.get("base_item_code"):
            by_base.setdefault(m["base_item_code"].upper(), fname)
        if m.get("prod_code"):
            by_base.setdefault(m["prod_code"].upper(), fname)
        if m.get("item_name"):
            by_name.setdefault(m["item_name"].strip().lower(), fname)

    items = frappe.get_all(
        "Item",
        filters={"disabled": 0, "is_sales_item": 1},
        fields=["name", "item_name", "image"],
    )

    matched = []
    skipped_channel = 0
    already_has_image = 0
    unmatched = 0

    for it in items:
        source_type = _extract_order_source_type(it.name)
        if only_default_variant and source_type != "dineIn":
            skipped_channel += 1
            continue

        if it.image and not overwrite:
            already_has_image += 1
            continue

        base = _extract_base_item_code(it.name).upper()
        fname = by_base.get(it.name.upper()) or by_base.get(base) or by_name.get((it.item_name or "").strip().lower())
        if not fname:
            unmatched += 1
            continue

        img_url = f"/assets/custom_erp/images/items/{fname}"
        matched.append({"item_code": it.name, "item_name": it.item_name, "image": img_url})
        if not dry_run:
            frappe.db.set_value("Item", it.name, "image", img_url, update_modified=False)

    if not dry_run and matched:
        frappe.db.commit()

    return {
        "status": "dry_run" if dry_run else "updated",
        "matched_count": len(matched),
        "skipped_channel_variants": skipped_channel,
        "already_has_image": already_has_image,
        "unmatched_count": unmatched,
        "sample": matched[:15],
    }
