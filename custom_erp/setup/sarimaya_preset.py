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

    # Prefer clean global sales Item Groups (no branch prefix); fall back to legacy "<Branch> - %"
    all_leaf_groups = frappe.get_all(
        "Item Group",
        filters=[
            ["is_group", "=", 0],
            ["name", "!=", "All Item Groups"],
            ["name", "not like", "%Bahan Baku%"],
        ],
        order_by="name asc",
        pluck="name",
    )
    branch_prefixes = tuple(f"{b.lower()} - " for b in SARIMAYA_BRANCHES)
    global_sales_groups = [
        ig for ig in all_leaf_groups if not ig.lower().startswith(branch_prefixes)
    ]
    legacy_branch_groups = [
        ig for ig in all_leaf_groups if ig.lower().startswith(f"{branch_name.lower()} - ")
    ]
    selected_groups = global_sales_groups or legacy_branch_groups
    if selected_groups:
        pos.item_groups = []
        for ig in selected_groups:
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


def seed_sarimaya_master_data(company=None, dry_run=False):
    """Idempotently load Sarimaya V2 master data from setup/data/*.xlsx (7 Item Groups, 93 Items, 48 Bundles, Prices)."""
    import os
    import openpyxl
    from custom_erp.setup.seed import seed_channel_price_lists

    data_dir = os.path.join(os.path.dirname(__file__), "data")
    ig_path = os.path.join(data_dir, "Item_Group_V2.xlsx")
    item_path = os.path.join(data_dir, "Item_V2.xlsx")
    pb_path = os.path.join(data_dir, "Product_Bundle_V2.xlsx")
    price_path = os.path.join(data_dir, "Item_Price_V2.xlsx")

    for p in (ig_path, item_path, pb_path, price_path):
        if not os.path.exists(p):
            frappe.throw(f"File master data Sarimaya tidak ditemukan: {p}")

    if isinstance(dry_run, str):
        dry_run = dry_run.strip().lower() in ("1", "true", "yes")

    # 1. Ensure root Item Group 'All Item Groups' exists
    if not dry_run and not frappe.db.exists("Item Group", "All Item Groups"):
        if not frappe.db.exists("Item Group", {"is_group": 1}):
            root = frappe.get_doc(
                {"doctype": "Item Group", "item_group_name": "All Item Groups", "is_group": 1}
            )
            root.insert(ignore_permissions=True)

    root_parent = frappe.db.get_value("Item Group", {"is_group": 1, "name": "All Item Groups"}, "name")
    if not root_parent:
        root_parent = frappe.db.get_value("Item Group", {"is_group": 1}, "name")

    # 2. Item Groups
    wb_ig = openpyxl.load_workbook(ig_path, read_only=True, data_only=True)
    ig_rows = list(wb_ig["Item Group"].iter_rows(min_row=2, values_only=True))
    ig_created = 0
    for name, parent, is_group in ig_rows:
        if not name:
            continue
        name = str(name).strip()
        if not frappe.db.exists("Item Group", name):
            if not dry_run:
                payload = {
                    "doctype": "Item Group",
                    "item_group_name": name,
                    "is_group": int(is_group or 0),
                }
                if root_parent:
                    payload["parent_item_group"] = root_parent
                frappe.get_doc(payload).insert(ignore_permissions=True)
            ig_created += 1

    # 3. Ensure 4 Selling Price Lists exist
    price_lists_created = [] if dry_run else seed_channel_price_lists(company=company)

    # 4. Items
    wb_it = openpyxl.load_workbook(item_path, read_only=True, data_only=True)
    it_rows = list(wb_it["Item"].iter_rows(min_row=2, values_only=True))
    items_created = 0
    items_updated = 0
    for code, item_name, group, uom, maintain_stock, allow_sales, val_rate in it_rows:
        if not code:
            continue
        code = str(code).strip()
        item_name = str(item_name or code).strip()
        group = str(group).strip()
        uom = str(uom or "Nos").strip()
        ms = int(maintain_stock or 0)
        als = int(allow_sales or 0)
        vr = float(val_rate or 0)
        if not frappe.db.exists("Item", code):
            if not dry_run:
                doc = frappe.get_doc(
                    {
                        "doctype": "Item",
                        "item_code": code,
                        "item_name": item_name,
                        "item_group": group,
                        "stock_uom": uom,
                        "is_stock_item": ms,
                        "is_sales_item": als,
                        "valuation_rate": vr,
                        "custom_base_item_code": code if als else "",
                        "custom_order_source_type": "dineIn" if als else "",
                        "custom_display_category": group if als else "",
                    }
                )
                doc.insert(ignore_permissions=True)
            items_created += 1
        else:
            if not dry_run:
                frappe.db.set_value(
                    "Item",
                    code,
                    {
                        "item_name": item_name,
                        "item_group": group,
                        "stock_uom": uom,
                        "is_stock_item": ms,
                        "is_sales_item": als,
                        "disabled": 0,
                        "custom_base_item_code": code if als else "",
                        "custom_order_source_type": "dineIn" if als else "",
                        "custom_display_category": group if als else "",
                    },
                )
            items_updated += 1

    # 5. Product Bundles
    wb_pb = openpyxl.load_workbook(pb_path, read_only=True, data_only=True)
    pb_rows = list(wb_pb["Product Bundle"].iter_rows(min_row=2, values_only=True))
    bundles = {}
    current_parent = None
    for rid, parent, comp, qty in pb_rows:
        if parent and str(parent).strip():
            current_parent = str(parent).strip()
            bundles.setdefault(current_parent, [])
        if current_parent and comp:
            bundles[current_parent].append(
                {"item_code": str(comp).strip(), "qty": float(qty or 1)}
            )

    bundles_created = 0
    bundles_updated = 0
    for parent_code, comps in bundles.items():
        if not comps:
            continue
        if not frappe.db.exists("Product Bundle", parent_code):
            if not dry_run:
                pb = frappe.get_doc(
                    {
                        "doctype": "Product Bundle",
                        "new_item_code": parent_code,
                        "items": comps,
                    }
                )
                pb.insert(ignore_permissions=True)
            bundles_created += 1
        else:
            if not dry_run:
                pb = frappe.get_doc("Product Bundle", parent_code)
                pb.disabled = 0
                pb.items = []
                for c in comps:
                    pb.append("items", c)
                pb.save(ignore_permissions=True)
            bundles_updated += 1

    # 6. Item Prices
    wb_pr = openpyxl.load_workbook(price_path, read_only=True, data_only=True)
    pr_rows = list(wb_pr["Item Price"].iter_rows(min_row=2, values_only=True))
    prices_created = 0
    prices_updated = 0
    for code, pl_name, rate, selling, currency in pr_rows:
        if not code or not pl_name:
            continue
        code = str(code).strip()
        pl_name = str(pl_name).strip()
        rate = float(rate or 0)
        if rate <= 0:
            continue
        existing = frappe.db.get_value(
            "Item Price",
            {"item_code": code, "price_list": pl_name, "selling": 1},
            ["name", "price_list_rate"],
            as_dict=True,
        )
        if not existing:
            if not dry_run:
                frappe.get_doc(
                    {
                        "doctype": "Item Price",
                        "item_code": code,
                        "price_list": pl_name,
                        "price_list_rate": rate,
                        "selling": int(selling or 1),
                        "currency": str(currency or "IDR").strip(),
                    }
                ).insert(ignore_permissions=True)
            prices_created += 1
        else:
            if not dry_run and abs(float(existing.price_list_rate or 0) - rate) >= 0.01:
                frappe.db.set_value("Item Price", existing.name, "price_list_rate", rate)
            prices_updated += 1

    if not dry_run:
        frappe.db.commit()

    return {
        "dry_run": dry_run,
        "item_groups_created": ig_created,
        "price_lists_created": price_lists_created,
        "items": {"total": len(it_rows), "created": items_created, "updated": items_updated},
        "bundles": {"total": len(bundles), "created": bundles_created, "updated": bundles_updated},
        "prices": {"total": len(pr_rows), "created": prices_created, "updated": prices_updated},
    }


def run(company=None, branches=None, default_password=None, include_master_data=True, include_stock=False):
    """Sarimaya Preset seed: General seed + optional V2 master data + 4 branches, POS config, Users, images, & optional stock."""
    if isinstance(include_master_data, str):
        include_master_data = include_master_data.strip().lower() in ("1", "true", "yes")
    if isinstance(include_stock, str):
        include_stock = include_stock.strip().lower() in ("1", "true", "yes")

    target_branches = branches or SARIMAYA_BRANCHES
    result = run_general_seed(company=company, branches=target_branches, cleanup_item_groups=True)

    resolved_company = (
        company
        or frappe.defaults.get_global_default("company")
        or frappe.db.get_value("Company", {}, "name")
    )

    if include_master_data:
        result["master_data"] = seed_sarimaya_master_data(company=resolved_company, dry_run=False)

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
    if include_stock:
        result["stock"] = seed_stock(target_menu_qty=100, branches=target_branches, company=resolved_company)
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
        if not branch_items:
            branch_items = frappe.get_all(
                "Item",
                filters=[
                    ["disabled", "=", 0],
                    ["is_sales_item", "=", 1],
                    ["item_group", "not like", "%Bahan Baku%"],
                ],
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
