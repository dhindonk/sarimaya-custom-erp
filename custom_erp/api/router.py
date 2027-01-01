import frappe

LEGACY_METHOD_MAP = {
    "get_user_profile": "custom_erp.api.pos.get_user_profile",
    "custom_get_products": "custom_erp.api.pos.custom_get_products",
    "owner_dashboard": "custom_erp.api.owner.owner_dashboard",
    "owner_product_detail": "custom_erp.api.owner.owner_product_detail",
    "owner_invoices": "custom_erp.api.owner.owner_invoices",
    "owner_invoice_detail": "custom_erp.api.owner.owner_invoice_detail",
    "owner_preorders": "custom_erp.api.owner.owner_preorders",
    "owner_preorder_detail": "custom_erp.api.owner.owner_preorder_detail",
    "owner_product_sales_report": "custom_erp.api.owner.owner_product_sales_report",
    "owner_raw_material_report": "custom_erp.api.owner.owner_raw_material_report",
    "owner_set_stock_kirim": "custom_erp.api.owner.owner_set_stock_kirim",
    "branch_daily_stock_report": "custom_erp.api.owner.branch_daily_stock_report",
    "save_branch_daily_stock": "custom_erp.api.owner.save_branch_daily_stock",
    "export_data": "custom_erp.api.owner.export_data",
    "export_owner_excel": "custom_erp.api.owner_export.export_owner_excel",
    "export_owner_pdf": "custom_erp.api.owner_export.export_owner_pdf",
    "export_product_sales_excel": "custom_erp.api.owner_export.export_product_sales_excel",
    "export_product_sales_pdf": "custom_erp.api.owner_export.export_product_sales_pdf",
    "export_raw_material_excel": "custom_erp.api.owner_export.export_raw_material_excel",
    "export_raw_material_print": "custom_erp.api.owner_export.export_raw_material_print",
    "get_courier_items": "custom_erp.api.stock.get_courier_items",
    "custom_create_stock_entry": "custom_erp.api.stock.custom_create_stock_entry",
    "get_stock_entry_history": "custom_erp.api.stock.get_stock_entry_history",
    "custom_stock_entry_detail": "custom_erp.api.stock.custom_stock_entry_detail",
    "custom_submit_stock_entry": "custom_erp.api.stock.custom_submit_stock_entry",
    "custom_reject_stock_entry": "custom_erp.api.stock.custom_reject_stock_entry",
    "get_menu_catalog": "custom_erp.api.menu.get_menu_catalog",
    "toggle_branch_menu": "custom_erp.api.menu.toggle_branch_menu",
    "save_menu_item": "custom_erp.api.menu.save_menu_item",
    "branch_cash_summary": "custom_erp.api.cash_ledger.branch_cash_summary",
    "branch_cash_mutations": "custom_erp.api.cash_ledger.branch_cash_mutations",
    "create_cash_mutation": "custom_erp.api.cash_ledger.create_cash_mutation",
    "update_cash_mutation": "custom_erp.api.cash_ledger.update_cash_mutation",
    "delete_cash_mutation": "custom_erp.api.cash_ledger.delete_cash_mutation",
    "verify_cash_mutation": "custom_erp.api.cash_ledger.verify_cash_mutation",
    "custom_get_qr_menu": "custom_erp.api.qr_order.custom_get_qr_menu",
    "custom_submit_qr_order": "custom_erp.api.qr_order.custom_submit_qr_order",
    "custom_submit_qr_preorder": "custom_erp.api.qr_order.custom_submit_qr_preorder",
    "custom_get_qr_order_status": "custom_erp.api.qr_order.custom_get_qr_order_status",
    "custom_accept_qr_order": "custom_erp.api.qr_order.custom_accept_qr_order",
    "custom_reject_qr_order": "custom_erp.api.qr_order.custom_reject_qr_order",
    "custom_regenerate_qr_token": "custom_erp.api.qr_order.custom_regenerate_qr_token",
    "custom_download_qr_sticker": "custom_erp.api.qr_order.custom_download_qr_sticker",
    "custom_download_qr_stickers_bulk": "custom_erp.api.qr_order.custom_download_qr_stickers_bulk",
    "custom_download_qr_menu_pdf": "custom_erp.api.qr_order.custom_download_qr_menu_pdf",
    "custom_rescan_qr_session": "custom_erp.api.qr_order.custom_rescan_qr_session",
    "custom_create_qr_group": "custom_erp.api.qr_order.custom_create_qr_group",
    "custom_get_qr_group": "custom_erp.api.qr_order.custom_get_qr_group",
    "custom_update_qr_group_item": "custom_erp.api.qr_order.custom_update_qr_group_item",
    "custom_submit_qr_group_order": "custom_erp.api.qr_order.custom_submit_qr_group_order",
    "custom_qr_group_svg": "custom_erp.api.qr_order.custom_qr_group_svg",
}


def rewrite_legacy_api_path():
    """Rewrite short /api/method/<name> paths to custom_erp Python endpoints."""
    req = getattr(frappe.local, "request", None)
    if not req:
        return

    path = req.path or ""
    if not path.startswith("/api/method/"):
        return

    method_name = path[len("/api/method/"):].strip("/")
    target = LEGACY_METHOD_MAP.get(method_name)
    if not target:
        return

    req.environ["PATH_INFO"] = f"/api/method/{target}"
    if frappe.form_dict.get("cmd") == method_name:
        frappe.form_dict["cmd"] = target
