import frappe
from custom_erp.api.cash_ledger import _get_allowed_profiles, _is_owner_or_admin

no_cache = 1


def get_context(context):
    if frappe.session.user == "Guest":
        frappe.local.flags.redirect_location = "/login?redirect-to=/laporan"
        raise frappe.Redirect

    context.user_fullname = frappe.utils.get_fullname(frappe.session.user)
    context.csrf_token = frappe.sessions.get_csrf_token()
    context.is_owner_or_admin = _is_owner_or_admin()
    context.branches = _get_allowed_profiles()
    context.today = frappe.utils.today()
    context.company = (
        frappe.defaults.get_global_default("company")
        or frappe.db.get_value("Company", {}, "name")
        or "Sarimaya"
    )
