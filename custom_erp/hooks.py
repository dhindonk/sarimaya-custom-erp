app_name = "custom_erp"
app_title = "Custom ERP"
app_publisher = "Sarimaya"
app_description = "Modular ERPNext template, POS API, and lightweight Owner Dashboard"
app_email = "dev@sarimaya.id"
app_license = "MIT"
required_apps = ["erpnext"]

# Rewrite legacy Server Script paths (/api/method/<short_name>) to custom_erp Python endpoints
before_request = ["custom_erp.api.router.rewrite_legacy_api_path"]

# Public QR table & external WA ordering routes (specific route before general route)
website_route_rules = [
    {"from_route": "/q/<qr_token>/status/<qr_order_name>", "to_route": "q"},
    {"from_route": "/q/<qr_token>", "to_route": "q"},
]

# Auto-sync Module Profile when Role Profile is selected on User
# Sync POS Invoice Price List from custom_order_source and audit manual rate overrides
doc_events = {
    "User": {
        "validate": "custom_erp.setup.user_hooks.sync_module_profile",
    },
    "POS Invoice": {
        "before_validate": "custom_erp.setup.pos_hooks.sync_channel_price_list_and_override",
        "validate": "custom_erp.setup.pos_hooks.enforce_channel_price_list",
        "on_submit": "custom_erp.api.qr_order.lock_table_session_on_invoice_submit",
    },
    "Sales Invoice": {
        "before_validate": "custom_erp.setup.pos_hooks.sync_shipping_fee_charge",
    },
}

after_migrate = ["custom_erp.setup.ui.apply_clean_ui"]

scheduler_events = {
    "cron": {
        "*/15 * * * *": [
            "custom_erp.api.qr_order.expire_stale_qr_orders",
        ]
    }
}

# Fixtures automatically synced on install-app and bench migrate
fixtures = [
    {"dt": "Custom Field", "filters": [["fieldname", "like", "custom_%"]]},
    {"dt": "Property Setter"},
    {"dt": "Role Profile"},
    {"dt": "Module Profile"},
    {"dt": "Custom DocPerm"},
]
