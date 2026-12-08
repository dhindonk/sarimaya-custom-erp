app_name = "custom_erp"
app_title = "Custom ERP"
app_publisher = "Sarimaya"
app_description = "Modular ERPNext template, POS API, and lightweight Owner Dashboard"
app_email = "dev@sarimaya.id"
app_license = "MIT"
required_apps = ["erpnext"]

# Rewrite legacy Server Script paths (/api/method/<short_name>) to custom_erp Python endpoints
before_request = ["custom_erp.api.router.rewrite_legacy_api_path"]

# Auto-sync Module Profile when Role Profile is selected on User
doc_events = {
    "User": {
        "validate": "custom_erp.setup.user_hooks.sync_module_profile",
    }
}

after_migrate = ["custom_erp.setup.ui.apply_clean_ui"]

# Fixtures automatically synced on install-app and bench migrate
fixtures = [
    {"dt": "Custom Field", "filters": [["fieldname", "like", "custom_%"]]},
    {"dt": "Property Setter"},
    {"dt": "Role Profile"},
    {"dt": "Module Profile"},
    {"dt": "Custom DocPerm"},
]
