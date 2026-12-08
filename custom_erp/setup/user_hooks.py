import frappe

ROLE_TO_MODULE_PROFILE = {
    "Cashier": "Module - Cashier",
    "Courier": "Module - Courier",
    "Owner": "Module - Owner",
}


def sync_module_profile(doc, method=None):
    """Automatically assign matching Module Profile when Role Profile is set on a User."""
    if not doc.role_profile_name:
        return
    target_mp = ROLE_TO_MODULE_PROFILE.get(doc.role_profile_name)
    if target_mp and frappe.db.exists("Module Profile", target_mp):
        doc.module_profile = target_mp
