import frappe
from custom_erp.api.owner import is_owner_authorized

no_cache = 1


def get_context(context):
    if frappe.session.user == "Guest":
        frappe.local.flags.redirect_location = "/login?redirect-to=/owner"
        raise frappe.Redirect

    if not is_owner_authorized():
        frappe.local.flags.redirect_location = "/app"
        raise frappe.Redirect

    context.user_fullname = frappe.utils.get_fullname(frappe.session.user)
    context.csrf_token = frappe.sessions.get_csrf_token()
    context.branches = frappe.get_all(
        "POS Profile", filters={"disabled": 0}, fields=["name", "warehouse"], order_by="name asc"
    )
    context.company = (
        frappe.defaults.get_global_default("company")
        or frappe.db.get_value("Company", {}, "name")
        or "Sarimaya"
    )
