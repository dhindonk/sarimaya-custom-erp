import json
import frappe


DEFAULT_MODES_OF_PAYMENT = [
    {"mode_of_payment": "Cash", "type": "Cash"},
    {"mode_of_payment": "QRIS", "type": "Bank"},
    {"mode_of_payment": "BCA", "type": "Bank"},
    {"mode_of_payment": "BSI", "type": "Bank"},
    {"mode_of_payment": "ShopeeFood", "type": "Bank"},
    {"mode_of_payment": "GoFood", "type": "Bank"},
    {"mode_of_payment": "GrabFood", "type": "Bank"},
]

UNUSED_MODES_OF_PAYMENT = [
    "Cheque",
    "Credit Card",
    "Wire Transfer",
    "Bank Draft",
]

DEFAULT_CUSTOMER_GROUPS = [
    "ShopeeFood",
    "GrabFood",
    "GoFood",
    "Dine In",
    "Takeaway",
]

CHANNEL_PRICE_LISTS = [
    "Standard Selling",
    "GoFood",
    "GrabFood",
    "ShopeeFood",
]

ERPNEXT_DEFAULT_ITEM_GROUPS = [
    "Products",
    "Raw Material",
    "Services",
    "Sub Assemblies",
    "Consumable",
]

ERPNEXT_DEFAULT_WAREHOUSES = [
    "Goods In Transit",
    "Finished Goods",
    "Work In Progress",
    "Stores",
]

UNUSED_STOCK_ENTRY_TYPES = [
    "Repack",
    "Disassemble",
    "Send to Subcontractor",
    "Subcontracting Delivery",
    "Subcontracting Return",
    "Receive from Customer",
    "Return Raw Material to Customer",
    "Material Transfer for Manufacture",
    "Material Consumption for Manufacture",
]


def _resolve_company(company=None):
    return (
        company
        or frappe.defaults.get_global_default("company")
        or frappe.db.get_value("Company", {}, "name")
    )


def cleanup_default_item_groups():
    """Remove unused ERPNext default Item Groups without touching any group that has items or children."""
    deleted = []
    for ig_name in ERPNEXT_DEFAULT_ITEM_GROUPS:
        if not frappe.db.exists("Item Group", ig_name):
            continue
        has_items = frappe.db.exists("Item", {"item_group": ig_name})
        has_children = frappe.db.exists("Item Group", {"parent_item_group": ig_name})
        if not has_items and not has_children:
            frappe.delete_doc("Item Group", ig_name, force=True, ignore_permissions=True)
            deleted.append(ig_name)
    return deleted


def cleanup_default_warehouses(company=None):
    """Remove unused ERPNext default leaf Warehouses (keeps 'All Warehouses' root if it has branch children)."""
    company = _resolve_company(company)
    if not company:
        return []

    abbr = frappe.db.get_value("Company", company, "abbr")
    deleted = []
    default_wh = frappe.db.get_single_value("Stock Settings", "default_warehouse")

    for wh_label in ERPNEXT_DEFAULT_WAREHOUSES:
        wh_name = f"{wh_label} - {abbr}" if abbr else wh_label
        if not frappe.db.exists("Warehouse", wh_name):
            continue
        has_sle = frappe.db.exists("Stock Ledger Entry", {"warehouse": wh_name})
        has_pos = frappe.db.exists("POS Profile", {"warehouse": wh_name})
        has_children = frappe.db.exists("Warehouse", {"parent_warehouse": wh_name})
        if has_sle or has_pos or has_children:
            continue
        if default_wh == wh_name:
            frappe.db.set_single_value("Stock Settings", "default_warehouse", None)
        frappe.delete_doc("Warehouse", wh_name, force=True, ignore_permissions=True)
        deleted.append(wh_name)

    return deleted


def cleanup_stock_entry_types():
    """Remove unused Stock Entry Types, keeping Material Receipt, Material Transfer, Material Issue, Manufacture."""
    deleted = []
    for st_name in UNUSED_STOCK_ENTRY_TYPES:
        if not frappe.db.exists("Stock Entry Type", st_name):
            continue
        if frappe.db.exists("Stock Entry", {"stock_entry_type": st_name}):
            continue
        frappe.delete_doc("Stock Entry Type", st_name, force=True, ignore_permissions=True)
        deleted.append(st_name)
    return deleted


def ensure_pos_write_off_account(company=None, account_name="Beban Selisih Pembayaran POS"):
    """Ensure 'Beban Selisih Pembayaran POS - <ABBR>' exists under Expenses and return its name."""
    company = _resolve_company(company)
    if not company:
        return None

    abbr = frappe.db.get_value("Company", company, "abbr")
    full_name = f"{account_name} - {abbr}" if abbr else account_name

    if not frappe.db.exists("Account", full_name):
        parent_account = (
            frappe.db.get_value(
                "Account",
                {"company": company, "account_name": ["like", "%Indirect Expenses%"], "is_group": 1},
                "name",
            )
            or frappe.db.get_value(
                "Account",
                {"company": company, "root_type": "Expense", "is_group": 1},
                "name",
            )
        )
        if parent_account:
            acc = frappe.get_doc(
                {
                    "doctype": "Account",
                    "account_name": account_name,
                    "parent_account": parent_account,
                    "company": company,
                    "root_type": "Expense",
                    "account_type": "Expense Account",
                    "is_group": 0,
                }
            )
            acc.insert(ignore_permissions=True)
            full_name = acc.name
        else:
            full_name = frappe.db.get_value(
                "Account", {"company": company, "root_type": "Expense", "is_group": 0}, "name"
            )

    if full_name and not frappe.db.get_value("Company", company, "write_off_account"):
        frappe.db.set_value("Company", company, "write_off_account", full_name)

    return full_name


def ensure_shipping_fee_account(company=None, account_name="Biaya Ongkos Kirim"):
    """Ensure 'Biaya Ongkos Kirim - <ABBR>' exists under Income and return its name."""
    company = _resolve_company(company)
    if not company:
        return None

    abbr = frappe.db.get_value("Company", company, "abbr")
    full_name = f"{account_name} - {abbr}" if abbr else account_name

    if not frappe.db.exists("Account", full_name):
        parent_account = (
            frappe.db.get_value(
                "Account",
                {"company": company, "account_name": ["like", "%Indirect Income%"], "is_group": 1},
                "name",
            )
            or frappe.db.get_value(
                "Account",
                {"company": company, "root_type": "Income", "is_group": 1},
                "name",
            )
        )
        if parent_account:
            acc = frappe.get_doc(
                {
                    "doctype": "Account",
                    "account_name": account_name,
                    "parent_account": parent_account,
                    "company": company,
                    "root_type": "Income",
                    "account_type": "Income Account",
                    "is_group": 0,
                }
            )
            acc.insert(ignore_permissions=True)
            full_name = acc.name
        else:
            full_name = frappe.db.get_value(
                "Account", {"company": company, "root_type": "Income", "is_group": 0}, "name"
            )

    return full_name


def cleanup_unused_modes_of_payment():
    """Remove unused default ERPNext Modes of Payment."""
    deleted = []
    for name in UNUSED_MODES_OF_PAYMENT:
        if not frappe.db.exists("Mode of Payment", name):
            continue
        if frappe.db.exists("Sales Invoice Payment", {"mode_of_payment": name}):
            continue
        if frappe.db.exists("Payment Entry", {"mode_of_payment": name}):
            continue
        frappe.delete_doc("Mode of Payment", name, force=True, ignore_permissions=True)
        deleted.append(name)
    return deleted


def ensure_pos_settings():
    """Set POS Settings 'Invoice Type Created via POS Screen' to 'POS Invoice'."""
    if frappe.db.exists("DocType", "POS Settings"):
        meta = frappe.get_meta("POS Settings")
        if meta.has_field("invoice_type"):
            frappe.db.set_single_value("POS Settings", "invoice_type", "POS Invoice")
            return "POS Invoice"
    return None


def ensure_pos_invoice_delete_permission():
    """Allow Cashier roles (Accounts User, Sales User) to delete draft POS Invoices (level 0)."""
    from frappe.permissions import update_permission_property

    updated = []
    for role in ("Accounts User", "Sales User"):
        if frappe.db.exists("Role", role):
            update_permission_property("POS Invoice", role, 0, "delete", 1)
            updated.append(role)
    return updated


def seed_modes_of_payment(modes=None, company=None):
    """Ensure standard payment methods exist and have a default account for the company."""
    company = _resolve_company(company)
    cash_acc = frappe.db.get_value("Company", company, "default_cash_account") if company else None
    bank_acc = frappe.db.get_value("Company", company, "default_bank_account") if company else None

    created = []
    for m in modes or DEFAULT_MODES_OF_PAYMENT:
        name = m["mode_of_payment"]
        mtype = m.get("type", "Bank")
        default_acc = cash_acc if mtype == "Cash" else (bank_acc or cash_acc)

        if not frappe.db.exists("Mode of Payment", name):
            doc = frappe.get_doc(
                {
                    "doctype": "Mode of Payment",
                    "mode_of_payment": name,
                    "type": mtype,
                    "enabled": 1,
                }
            )
            if company and default_acc:
                doc.append("accounts", {"company": company, "default_account": default_acc})
            doc.insert(ignore_permissions=True)
            created.append(name)
        elif company and default_acc:
            doc = frappe.get_doc("Mode of Payment", name)
            has_company = any(a.company == company for a in (doc.accounts or []))
            if not has_company:
                doc.append("accounts", {"company": company, "default_account": default_acc})
                doc.save(ignore_permissions=True)
    return created


def seed_channel_price_lists(company=None, price_lists=None):
    """Ensure Selling Price Lists for Dine In/Takeaway and online channels exist."""
    company = _resolve_company(company)
    currency = (frappe.db.get_value("Company", company, "default_currency") if company else None) or "IDR"
    created = []
    for pl_name in price_lists or CHANNEL_PRICE_LISTS:
        if not frappe.db.exists("Price List", pl_name):
            doc = frappe.get_doc(
                {
                    "doctype": "Price List",
                    "price_list_name": pl_name,
                    "currency": currency,
                    "selling": 1,
                    "buying": 0,
                    "enabled": 1,
                }
            )
            doc.insert(ignore_permissions=True)
            created.append(pl_name)
        else:
            vals = frappe.db.get_value("Price List", pl_name, ["selling", "enabled"], as_dict=True)
            if vals and (not vals.selling or not vals.enabled):
                frappe.db.set_value("Price List", pl_name, {"selling": 1, "enabled": 1})
    return created


def seed_customer_groups(groups=None):
    """Ensure order-channel Customer Groups exist (idempotent)."""
    parent_group = frappe.db.get_value("Customer Group", {"is_group": 1}, "name") or "All Customer Groups"
    created = []
    for name in groups or DEFAULT_CUSTOMER_GROUPS:
        if not frappe.db.exists("Customer Group", name):
            doc = frappe.get_doc(
                {
                    "doctype": "Customer Group",
                    "customer_group_name": name,
                    "parent_customer_group": parent_group,
                    "is_group": 0,
                }
            )
            doc.insert(ignore_permissions=True)
            created.append(name)
    return created


def seed_branch(branch_name, company=None, create_pos_profile=True):
    """Create a Warehouse (and optional POS Profile) for a branch."""
    company = _resolve_company(company)
    if not company:
        frappe.throw("Company belum dibuat. Selesaikan Setup Wizard atau buat Company terlebih dahulu.")

    abbr = frappe.db.get_value("Company", company, "abbr")
    wh_label = f"WH - {branch_name}"
    wh_name = f"{wh_label} - {abbr}" if abbr else wh_label

    if not frappe.db.exists("Warehouse", wh_name):
        parent_wh = frappe.db.get_value(
            "Warehouse", {"company": company, "is_group": 1}, "name"
        )
        wh = frappe.get_doc(
            {
                "doctype": "Warehouse",
                "warehouse_name": wh_label,
                "company": company,
                "parent_warehouse": parent_wh,
                "is_group": 0,
            }
        )
        wh.insert(ignore_permissions=True)
        wh_name = wh.name

    pos_profile_name = None
    if create_pos_profile:
        pos_profile_name = f"POS - {branch_name}"
        if not frappe.db.exists("POS Profile", pos_profile_name):
            write_off_account = ensure_pos_write_off_account(company=company)
            write_off_cc = (
                frappe.db.get_value("Company", company, "cost_center")
                or frappe.db.get_value("Cost Center", {"company": company, "is_group": 0}, "name")
            )
            payments = []
            for m in DEFAULT_MODES_OF_PAYMENT:
                mname = m["mode_of_payment"]
                if frappe.db.exists("Mode of Payment Account", {"parent": mname, "company": company}):
                    payments.append({"mode_of_payment": mname, "default": 1 if mname == "Cash" else 0})
            if not payments:
                payments = [{"mode_of_payment": "Cash", "default": 1}]

            pos = frappe.get_doc(
                {
                    "doctype": "POS Profile",
                    "__newname": pos_profile_name,
                    "company": company,
                    "warehouse": wh_name,
                    "selling_price_list": "Standard Selling",
                    "currency": frappe.db.get_value("Company", company, "default_currency") or "IDR",
                    "write_off_account": write_off_account,
                    "write_off_cost_center": write_off_cc,
                    "payments": payments,
                }
            )
            pos.insert(ignore_permissions=True)
            pos_profile_name = pos.name

    return {"warehouse": wh_name, "pos_profile": pos_profile_name}


def run(company=None, branches=None, cleanup_item_groups=True):
    """General Company Template seed (idempotent, no Sarimaya-specific items).

    Usage:
        bench --site <site> execute custom_erp.setup.seed.run --kwargs '{"branches": ["Pusat"]}'
    """
    if isinstance(branches, str):
        branches = json.loads(branches)

    deleted_item_groups = cleanup_default_item_groups() if cleanup_item_groups else []
    deleted_warehouses = cleanup_default_warehouses(company=company)
    deleted_stock_entry_types = cleanup_stock_entry_types()
    deleted_modes = cleanup_unused_modes_of_payment()
    pos_invoice_type = ensure_pos_settings()
    pos_delete_roles = ensure_pos_invoice_delete_permission()
    write_off_account = ensure_pos_write_off_account(company=company)
    shipping_fee_account = ensure_shipping_fee_account(company=company)
    modes = seed_modes_of_payment(company=company)
    price_lists = seed_channel_price_lists(company=company)
    customer_groups = seed_customer_groups()
    branch_results = [seed_branch(b, company=company) for b in (branches or [])]

    frappe.db.commit()
    return {
        "deleted_default_item_groups": deleted_item_groups,
        "deleted_default_warehouses": deleted_warehouses,
        "deleted_stock_entry_types": deleted_stock_entry_types,
        "deleted_modes_of_payment": deleted_modes,
        "pos_settings_invoice_type": pos_invoice_type,
        "pos_invoice_delete_roles": pos_delete_roles,
        "write_off_account": write_off_account,
        "shipping_fee_account": shipping_fee_account,
        "modes_created": modes,
        "price_lists_created": price_lists,
        "customer_groups_created": customer_groups,
        "branches": branch_results,
    }
