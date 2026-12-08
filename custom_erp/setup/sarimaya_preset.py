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

    # Register branch cashier (+ Administrator) in Applicable for Users
    existing_users = {u.user for u in (pos.applicable_for_users or [])}
    if cashier_email and cashier_email not in existing_users:
        pos.append("applicable_for_users", {"user": cashier_email, "default": 1})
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
    return result
