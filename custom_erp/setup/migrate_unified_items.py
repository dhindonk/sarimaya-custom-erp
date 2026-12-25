import re
import frappe
from frappe.utils import flt

from custom_erp.api.pos import (
    BRANCH_PREFIX_RE,
    CATEGORY_CHANNEL_SUFFIX_RE,
    _clean_item_group,
    _extract_base_item_code,
    _extract_order_source_type,
    _get_branch_names,
)
from custom_erp.setup.sarimaya_preset import SARIMAYA_BRANCHES, seed_item_images
from custom_erp.setup.seed import _resolve_company, seed_channel_price_lists

SOURCE_TO_PRICE_LIST = {
    "dineIn": "Standard Selling",
    "takeaway": "Standard Selling",
    "gofood": "GoFood",
    "grabfood": "GrabFood",
    "shopeefood": "ShopeeFood",
}

BRANCH_PREFIX_MAP = {
    "Ciwaringin": "CWR-",
    "Merdeka": "MRD-",
    "Dramaga": "DRM-",
    "Sukahati": "SKH-",
}

ITEM_NAME_CHANNEL_SUFFIX_RE = re.compile(r"\s*-\s*(DIT|POS|GFD|GRB|SHP)\s*$", re.IGNORECASE)


def _clean_item_name(name):
    return ITEM_NAME_CHANNEL_SUFFIX_RE.sub("", (name or "").strip()).strip()


def _has_prefix(code, branch_name):
    prefix = BRANCH_PREFIX_MAP.get(branch_name, "")
    return bool(prefix and (code or "").upper().startswith(prefix.upper()))


def _is_bahan_baku(item_row):
    ig = (item_row.get("item_group") or "").lower()
    if "bahan baku" in ig:
        return True
    code = (item_row.get("name") or "").upper()
    if "-BB-" in code or code.startswith("BB-"):
        return not item_row.get("is_sales_item")
    return not item_row.get("is_sales_item") and bool(item_row.get("is_stock_item"))


def _normalize_v2_category(group_name):
    """Drop 'Menu ' prefix from Paket Komplit & Paket WOW, keep Menu Satuan as-is."""
    g = (group_name or "").strip()
    if g.lower() == "menu paket komplit":
        return "Paket Komplit"
    if g.lower() == "menu paket wow":
        return "Paket WOW"
    return g


def _ensure_item_group(group_name, parent="All Item Groups", dry_run=False):
    if not group_name or group_name == "All Item Groups":
        return group_name
    if frappe.db.exists("Item Group", group_name):
        return group_name
    if not dry_run:
        root_parent = frappe.db.get_value("Item Group", {"is_group": 1, "name": parent}, "name")
        if not root_parent:
            root_parent = frappe.db.get_value("Item Group", {"is_group": 1}, "name")
        payload = {
            "doctype": "Item Group",
            "item_group_name": group_name,
            "is_group": 0,
        }
        if root_parent:
            payload["parent_item_group"] = root_parent
        doc = frappe.get_doc(payload)
        doc.insert(ignore_permissions=True)
    return group_name


def _upsert_item(code, payload, dry_run=False):
    existed = bool(frappe.db.exists("Item", code))
    if dry_run:
        return "updated" if existed else "created"

    if existed:
        doc = frappe.get_doc("Item", code)
        changed = False
        for k, v in payload.items():
            if k in ("item_code", "doctype"):
                continue
            if v is not None and doc.get(k) != v:
                doc.set(k, v)
                changed = True
        if doc.disabled:
            doc.disabled = 0
            changed = True
        if changed:
            doc.save(ignore_permissions=True)
        return "updated"

    doc = frappe.get_doc({"doctype": "Item", "item_code": code, **payload})
    doc.insert(ignore_permissions=True)
    return "created"


def _upsert_item_price(item_code, price_list, rate, currency="IDR", dry_run=False):
    rate = flt(rate)
    if rate <= 0:
        return None
    existing = frappe.db.get_value(
        "Item Price",
        {"item_code": item_code, "price_list": price_list, "selling": 1},
        ["name", "price_list_rate"],
        as_dict=True,
    )
    if dry_run:
        return "updated" if existing else "created"

    if existing:
        if abs(flt(existing.price_list_rate) - rate) >= 0.01:
            frappe.db.set_value("Item Price", existing.name, "price_list_rate", rate)
        return "updated"

    doc = frappe.get_doc(
        {
            "doctype": "Item Price",
            "item_code": item_code,
            "price_list": price_list,
            "price_list_rate": rate,
            "currency": currency,
            "selling": 1,
        }
    )
    doc.insert(ignore_permissions=True)
    return "created"


def _upsert_product_bundle(new_item_code, components, dry_run=False):
    """Create or update Product Bundle for `new_item_code` with deduplicated component rows."""
    if not components:
        return None
    # Deduplicate by component item_code keeping max qty
    dedup = {}
    for comp in components:
        cc = comp["item_code"]
        qty = flt(comp["qty"])
        if qty <= 0:
            continue
        if cc not in dedup or qty > dedup[cc]["qty"]:
            dedup[cc] = {"item_code": cc, "qty": qty, "uom": comp.get("uom") or ""}

    items_list = list(dedup.values())
    if not items_list:
        return None

    existed = bool(frappe.db.exists("Product Bundle", new_item_code))
    if dry_run:
        return "updated" if existed else "created"

    if existed:
        pb = frappe.get_doc("Product Bundle", new_item_code)
        pb.disabled = 0
        pb.items = []
        for row in items_list:
            pb.append("items", row)
        pb.save(ignore_permissions=True)
        return "updated"

    pb = frappe.get_doc(
        {
            "doctype": "Product Bundle",
            "new_item_code": new_item_code,
            "items": items_list,
        }
    )
    pb.insert(ignore_permissions=True)
    return "created"


def _is_item_referenced(item_code):
    """Return True if item_code appears in any transaction or stock ledger table."""
    checks = [
        ("POS Invoice Item", {"item_code": item_code}),
        ("Sales Invoice Item", {"item_code": item_code}),
        ("Stock Ledger Entry", {"item_code": item_code}),
        ("Stock Entry Detail", {"item_code": item_code}),
        ("Packed Item", {"item_code": item_code}),
    ]
    for dt, flt_dict in checks:
        if frappe.db.exists(dt, flt_dict):
            return True
    return False


def _rank_raw_candidate(row, reference_branch):
    code = row["name"]
    is_global = not bool(BRANCH_PREFIX_RE.match(code))
    is_ref = _has_prefix(code, reference_branch)
    has_val = flt(row.get("valuation_rate")) > 0
    return (1 if is_global else 0, 1 if is_ref else 0, 1 if has_val else 0, code)


def _rank_menu_candidate(row, reference_branch):
    code = row["name"]
    is_global = not bool(BRANCH_PREFIX_RE.match(code))
    is_ref = _has_prefix(code, reference_branch)
    source = _extract_order_source_type(code, override=row.get("custom_order_source_type"))
    is_default = source == "dineIn"
    has_img = bool(row.get("image"))
    return (1 if is_global else 0, 1 if is_default else 0, 1 if is_ref else 0, 1 if has_img else 0, code)


def migrate_to_unified_items(
    dry_run=True,
    reference_branch="Sukahati",
    migrate_stock=True,
    cleanup_legacy=True,
    company=None,
):
    """Consolidate branch-prefixed & channel-suffixed Items into 1 global Item + 4 Selling Price Lists.

    Idempotent and safe:
    - Legacy items WITH transaction/stock history are only disabled (never deleted).
    - Legacy items WITHOUT history are deleted along with unused Product Bundles, Item Prices, and Item Groups.
    - Warehouse stock balances are replicated to global items via Material Receipt delta entries.
    """
    if isinstance(dry_run, str):
        dry_run = dry_run.strip().lower() in ("1", "true", "yes")
    if isinstance(migrate_stock, str):
        migrate_stock = migrate_stock.strip().lower() in ("1", "true", "yes")
    if isinstance(cleanup_legacy, str):
        cleanup_legacy = cleanup_legacy.strip().lower() in ("1", "true", "yes")

    resolved_company = _resolve_company(company)
    currency = (
        (frappe.db.get_value("Company", resolved_company, "default_currency") if resolved_company else None)
        or "IDR"
    )
    abbr = frappe.db.get_value("Company", resolved_company, "abbr") if resolved_company else None

    branch_names = sorted(set(_get_branch_names()) | set(SARIMAYA_BRANCHES), key=len, reverse=True)

    # 1. Ensure 4 Selling Price Lists exist
    price_lists_created = []
    if not dry_run:
        price_lists_created = seed_channel_price_lists(company=resolved_company)
    else:
        for pl in ("Standard Selling", "GoFood", "GrabFood", "ShopeeFood"):
            if not frappe.db.exists("Price List", pl):
                price_lists_created.append(pl)

    # 2. Load current Items, Item Prices, and Product Bundles
    all_items = frappe.get_all(
        "Item",
        fields=[
            "name",
            "item_name",
            "item_group",
            "description",
            "image",
            "stock_uom",
            "is_stock_item",
            "is_sales_item",
            "valuation_rate",
            "disabled",
            "custom_base_item_code",
            "custom_order_source_type",
            "custom_display_category",
        ],
    )
    item_by_code = {it["name"]: it for it in all_items}

    price_rows = frappe.get_all(
        "Item Price",
        filters={"selling": 1},
        fields=["item_code", "price_list", "price_list_rate"],
    )
    selling_prices = {}
    for pr in price_rows:
        selling_prices.setdefault(pr["item_code"], {})[pr["price_list"]] = flt(pr["price_list_rate"])

    bundle_rows = frappe.get_all(
        "Product Bundle Item",
        fields=["parent", "item_code", "qty", "uom"],
    )
    bundle_map = {}
    for br in bundle_rows:
        bundle_map.setdefault(br["parent"], []).append(
            {"item_code": br["item_code"], "qty": flt(br["qty"]), "uom": br.get("uom") or ""}
        )

    # 3. Partition into raw materials vs sales menu items
    raw_groups = {}
    menu_groups = {}
    for it in all_items:
        code = it["name"]
        if _is_bahan_baku(it):
            global_code = BRANCH_PREFIX_RE.sub("", code).strip()
            raw_groups.setdefault(global_code, []).append(it)
        elif it.get("is_sales_item"):
            global_code = _extract_base_item_code(code, override=it.get("custom_base_item_code")).strip()
            menu_groups.setdefault(global_code, []).append(it)

    # Detect potential collisions (distinct cleaned item_names mapping to same global_code)
    name_collisions = []
    for gcode, rows in menu_groups.items():
        distinct_names = sorted({_clean_item_name(r["item_name"]).lower() for r in rows if r.get("item_name")})
        if len(distinct_names) > 1:
            name_collisions.append({"global_code": gcode, "names": distinct_names, "codes": [r["name"] for r in rows]})

    # 4. Ensure clean global Item Groups
    clean_groups_needed = {"Bahan Baku"}
    for gcode, rows in menu_groups.items():
        best = max(rows, key=lambda r: _rank_menu_candidate(r, reference_branch))
        cg = _normalize_v2_category(
            _clean_item_group(best["item_group"], branch_names=branch_names, override=best.get("custom_display_category"))
        )
        if cg:
            clean_groups_needed.add(cg)

    item_groups_ensured = []
    for cg in sorted(clean_groups_needed):
        if not frappe.db.exists("Item Group", cg):
            item_groups_ensured.append(cg)
        _ensure_item_group(cg, dry_run=dry_run)

    # 5. Consolidate Raw Materials (Bahan Baku)
    legacy_to_global = {}
    raw_created = 0
    raw_updated = 0
    for gcode, rows in sorted(raw_groups.items()):
        best = max(rows, key=lambda r: _rank_raw_candidate(r, reference_branch))
        payload = {
            "item_name": _clean_item_name(best["item_name"]) or gcode,
            "item_group": "Bahan Baku",
            "stock_uom": best.get("stock_uom") or "Nos",
            "is_stock_item": 1,
            "is_sales_item": 0,
            "description": best.get("description") or "",
            "image": best.get("image") or "",
            "valuation_rate": flt(best.get("valuation_rate")),
        }
        status = _upsert_item(gcode, payload, dry_run=dry_run)
        if status == "created":
            raw_created += 1
        else:
            raw_updated += 1
        for r in rows:
            legacy_to_global[r["name"]] = gcode

    # 6. Consolidate Sales Menu Items + 4 Channel Price Lists + Global Product Bundles
    menu_created = 0
    menu_updated = 0
    prices_upserted = 0
    bundles_upserted = 0
    sample_menus = []

    for gcode, rows in sorted(menu_groups.items()):
        best = max(rows, key=lambda r: _rank_menu_candidate(r, reference_branch))
        cg = _normalize_v2_category(
            _clean_item_group(
                best["item_group"], branch_names=branch_names, override=best.get("custom_display_category")
            )
        ) or "Menu Satuan"

        # Check if any row in this menu group is a Product Bundle
        bundle_candidates = [r for r in rows if r["name"] in bundle_map]
        is_bundle = bool(bundle_candidates)

        # Pick best image across variants if default variant lacks one
        best_image = best.get("image") or next((r.get("image") for r in rows if r.get("image")), "")

        payload = {
            "item_name": _clean_item_name(best["item_name"]) or gcode,
            "item_group": cg,
            "stock_uom": best.get("stock_uom") or "Nos",
            "is_stock_item": 0 if is_bundle else int(best.get("is_stock_item") or 0),
            "is_sales_item": 1,
            "description": best.get("description") or "",
            "image": best_image or "",
            "valuation_rate": flt(best.get("valuation_rate")),
            "custom_base_item_code": gcode,
            "custom_order_source_type": "dineIn",
            "custom_display_category": cg,
        }
        status = _upsert_item(gcode, payload, dry_run=dry_run)
        if status == "created":
            menu_created += 1
        else:
            menu_updated += 1

        # Gather prices per channel Price List (prefer reference_branch when multiple branches exist)
        channel_price_candidates = {}
        for r in rows:
            rcode = r["name"]
            r_is_ref = 1 if _has_prefix(rcode, reference_branch) else (2 if rcode == gcode else 0)
            src = _extract_order_source_type(rcode, override=r.get("custom_order_source_type"))
            r_prices = selling_prices.get(rcode, {})

            # If item already has explicit channel Price Lists (GoFood/GrabFood/ShopeeFood), copy them
            for pl in ("Standard Selling", "GoFood", "GrabFood", "ShopeeFood"):
                if r_prices.get(pl, 0) > 0:
                    target_pl = pl
                    if pl == "Standard Selling" and src in SOURCE_TO_PRICE_LIST:
                        target_pl = SOURCE_TO_PRICE_LIST[src]
                    prev = channel_price_candidates.get(target_pl)
                    if not prev or r_is_ref >= prev[0]:
                        channel_price_candidates[target_pl] = (r_is_ref, r_prices[pl])

        resolved_channel_prices = {}
        for pl, (_, rate) in channel_price_candidates.items():
            _upsert_item_price(gcode, pl, rate, currency=currency, dry_run=dry_run)
            resolved_channel_prices[pl] = rate
            prices_upserted += 1

        # Remap canonical Product Bundle to global raw materials
        remapped_components = []
        if is_bundle:
            best_b = max(bundle_candidates, key=lambda r: _rank_menu_candidate(r, reference_branch))
            for comp in bundle_map[best_b["name"]]:
                old_cc = comp["item_code"]
                new_cc = legacy_to_global.get(old_cc) or BRANCH_PREFIX_RE.sub("", old_cc).strip()
                if not dry_run and not frappe.db.exists("Item", new_cc):
                    # Ensure target component exists if it was missing from raw_groups
                    old_meta = item_by_code.get(old_cc) or {}
                    _upsert_item(
                        new_cc,
                        {
                            "item_name": _clean_item_name(old_meta.get("item_name")) or new_cc,
                            "item_group": "Bahan Baku",
                            "stock_uom": old_meta.get("stock_uom") or comp.get("uom") or "Nos",
                            "is_stock_item": 1,
                            "is_sales_item": 0,
                        },
                        dry_run=False,
                    )
                    legacy_to_global[old_cc] = new_cc
                remapped_components.append(
                    {"item_code": new_cc, "qty": comp["qty"], "uom": comp.get("uom") or ""}
                )
            _upsert_product_bundle(gcode, remapped_components, dry_run=dry_run)
            bundles_upserted += 1

        for r in rows:
            legacy_to_global[r["name"]] = gcode

        if len(sample_menus) < 10:
            sample_menus.append(
                {
                    "global_code": gcode,
                    "item_name": payload["item_name"],
                    "item_group": cg,
                    "variants_merged": len(rows),
                    "is_bundle": is_bundle,
                    "prices": resolved_channel_prices,
                }
            )

    # 7. Replicate/migrate positive warehouse stock balances from legacy items to global items
    stock_entries_created = []
    if migrate_stock and resolved_company:
        bin_rows = frappe.db.sql(
            """
            SELECT item_code, warehouse, actual_qty
            FROM `tabBin`
            WHERE actual_qty > 0
            """,
            as_dict=True,
        )
        legacy_stock_by_wh = {}
        global_stock_by_wh = {}
        for b in bin_rows:
            code = b["item_code"]
            wh = b["warehouse"]
            qty = flt(b["actual_qty"])
            gcode = legacy_to_global.get(code)
            if not gcode:
                continue
            if code == gcode:
                global_stock_by_wh.setdefault(wh, {})[gcode] = qty
            else:
                # For same global code across multiple legacy codes in same warehouse, keep max (avoid double counting duplicates)
                prev = legacy_stock_by_wh.setdefault(wh, {}).get(gcode, 0.0)
                if qty > prev:
                    legacy_stock_by_wh[wh][gcode] = qty

        for wh, gcode_qty_map in sorted(legacy_stock_by_wh.items()):
            items_to_receive = []
            for gcode, leg_qty in sorted(gcode_qty_map.items()):
                cur_qty = global_stock_by_wh.get(wh, {}).get(gcode, 0.0)
                delta = flt(leg_qty - cur_qty)
                if delta <= 0:
                    continue
                is_stock = (
                    frappe.db.get_value("Item", gcode, "is_stock_item")
                    if not dry_run
                    else (0 if gcode in menu_groups and any(r["name"] in bundle_map for r in menu_groups[gcode]) else 1)
                )
                if not is_stock:
                    continue
                uom = (frappe.db.get_value("Item", gcode, "stock_uom") if not dry_run else None) or "Nos"
                items_to_receive.append(
                    {
                        "item_code": gcode,
                        "qty": delta,
                        "uom": uom,
                        "conversion_factor": 1.0,
                        "t_warehouse": wh,
                        "allow_zero_valuation_rate": 1,
                    }
                )
            if items_to_receive:
                if dry_run:
                    stock_entries_created.append({"warehouse": wh, "status": "dry_run", "items_count": len(items_to_receive)})
                else:
                    se = frappe.get_doc(
                        {
                            "doctype": "Stock Entry",
                            "purpose": "Material Receipt",
                            "stock_entry_type": "Material Receipt",
                            "to_warehouse": wh,
                            "company": resolved_company,
                            "remarks": "Unified item migration stock sync",
                            "items": items_to_receive,
                        }
                    )
                    se.insert(ignore_permissions=True)
                    se.submit()
                    stock_entries_created.append(
                        {"warehouse": wh, "stock_entry": se.name, "items_count": len(items_to_receive)}
                    )

    # 8. Safe cleanup of legacy items & legacy Item Groups
    legacy_disabled = 0
    legacy_deleted = 0
    legacy_bundles_deleted = 0
    legacy_prices_deleted = 0
    legacy_groups_deleted = []

    if cleanup_legacy:
        # First pass: clean redundant legacy Item Prices & unused Product Bundles, disable or delete Items
        legacy_codes = sorted(code for code, gcode in legacy_to_global.items() if code != gcode)
        for old_code in legacy_codes:
            referenced = _is_item_referenced(old_code)
            if referenced:
                if not dry_run:
                    frappe.db.set_value("Item", old_code, "disabled", 1)
                    # Remove redundant selling Item Prices so legacy items don't clutter price lists
                    old_ips = frappe.get_all("Item Price", filters={"item_code": old_code, "selling": 1}, pluck="name")
                    for ip_name in old_ips:
                        frappe.delete_doc("Item Price", ip_name, force=True, ignore_permissions=True)
                        legacy_prices_deleted += 1
                legacy_disabled += 1
            else:
                if not dry_run:
                    if frappe.db.exists("Product Bundle", old_code):
                        frappe.delete_doc("Product Bundle", old_code, force=True, ignore_permissions=True)
                        legacy_bundles_deleted += 1
                    old_ips = frappe.get_all("Item Price", filters={"item_code": old_code}, pluck="name")
                    for ip_name in old_ips:
                        frappe.delete_doc("Item Price", ip_name, force=True, ignore_permissions=True)
                        legacy_prices_deleted += 1
                    if frappe.db.exists("Item", old_code):
                        frappe.delete_doc("Item", old_code, force=True, ignore_permissions=True)
                legacy_deleted += 1

        # Second pass: delete empty legacy "<Branch> - ..." Item Groups
        branch_prefixes = tuple(f"{b.lower()} - " for b in branch_names)
        all_igs = frappe.get_all("Item Group", filters={"is_group": 0}, pluck="name")
        for ig in all_igs:
            if not ig.lower().startswith(branch_prefixes):
                continue
            has_items = frappe.db.exists("Item", {"item_group": ig})
            has_children = frappe.db.exists("Item Group", {"parent_item_group": ig})
            if has_items or has_children:
                continue
            if not dry_run:
                # Also remove references from POS Item Group child table before deleting
                frappe.db.delete("POS Item Group", {"item_group": ig})
                frappe.delete_doc("Item Group", ig, force=True, ignore_permissions=True)
            legacy_groups_deleted.append(ig)

    # 9. Update POS Profiles to clean global sales Item Groups & refresh images
    pos_profiles_updated = []
    if not dry_run:
        clean_sales_groups = sorted(g for g in clean_groups_needed if g != "Bahan Baku" and frappe.db.exists("Item Group", g))
        for pos_name in frappe.get_all("POS Profile", pluck="name"):
            pos = frappe.get_doc("POS Profile", pos_name)
            pos.item_groups = []
            for cg in clean_sales_groups:
                pos.append("item_groups", {"item_group": cg})
            pos.save(ignore_permissions=True)
            pos_profiles_updated.append(pos_name)

        seed_item_images(only_default_variant=True, overwrite=False, dry_run=False)
        frappe.db.commit()

    return {
        "dry_run": dry_run,
        "reference_branch": reference_branch,
        "price_lists_created": price_lists_created,
        "item_groups_ensured": item_groups_ensured,
        "raw_materials": {"total": len(raw_groups), "created": raw_created, "updated": raw_updated},
        "menus": {"total": len(menu_groups), "created": menu_created, "updated": menu_updated},
        "prices_upserted": prices_upserted,
        "bundles_upserted": bundles_upserted,
        "name_collisions": name_collisions,
        "stock_entries": stock_entries_created,
        "cleanup": {
            "legacy_disabled_with_history": legacy_disabled,
            "legacy_deleted_unused": legacy_deleted,
            "legacy_bundles_deleted": legacy_bundles_deleted,
            "legacy_prices_deleted": legacy_prices_deleted,
            "legacy_item_groups_deleted": len(legacy_groups_deleted),
        },
        "pos_profiles_updated": pos_profiles_updated,
        "sample_menus": sample_menus,
        "note_abbr": abbr,
    }
