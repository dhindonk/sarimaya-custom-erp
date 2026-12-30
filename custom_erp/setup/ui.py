import frappe

ALLOWED_MODULES = {
    "Accounts",
    "Buying",
    "Core",
    "Desk",
    "Manufacturing",
    "Selling",
    "Setup",
    "Stock",
    "Custom ERP",
}


def setup_clean_module_profile(profile_name="Sarimaya Core"):
    """Create/update a Module Profile that hides all non-core ERPNext modules."""
    all_modules = frappe.get_all("Module Def", pluck="name")
    blocked = [{"module": m} for m in sorted(all_modules) if m not in ALLOWED_MODULES]

    if frappe.db.exists("Module Profile", profile_name):
        doc = frappe.get_doc("Module Profile", profile_name)
        doc.block_modules = []
        for row in blocked:
            doc.append("block_modules", row)
        doc.save(ignore_permissions=True)
    else:
        doc = frappe.get_doc(
            {
                "doctype": "Module Profile",
                "module_profile_name": profile_name,
                "block_modules": blocked,
            }
        )
        doc.insert(ignore_permissions=True)

    return {"profile": doc.name, "blocked_count": len(blocked), "allowed": sorted(ALLOWED_MODULES)}


def setup_sarimaya_workspace():
    """Create/update a clean, minimal Workspace 'Custom ERP Hub' with only core shortcuts."""
    ws_name = "Custom ERP Hub"
    shortcuts = [
        {"label": "POS Invoice", "type": "DocType", "link_to": "POS Invoice", "color": "Green"},
        {"label": "Sales Invoice", "type": "DocType", "link_to": "Sales Invoice", "color": "Blue"},
        {"label": "Sales Order (PO)", "type": "DocType", "link_to": "Sales Order", "color": "Cyan"},
        {"label": "Stock Entry", "type": "DocType", "link_to": "Stock Entry", "color": "Orange"},
        {"label": "Item / Produk", "type": "DocType", "link_to": "Item", "color": "Purple"},
        {"label": "Customer", "type": "DocType", "link_to": "Customer", "color": "Yellow"},
        {"label": "Purchase Invoice", "type": "DocType", "link_to": "Purchase Invoice", "color": "Red"},
        {"label": "BOM / Resep", "type": "DocType", "link_to": "BOM", "color": "Grey"},
        {"label": "Mutasi Kas Cabang", "type": "DocType", "link_to": "Branch Cash Mutation", "color": "Teal"},
        {"label": "QR Meja & Link WA", "type": "DocType", "link_to": "POS QR Channel", "color": "Green"},
        {"label": "Antrian Order QR", "type": "DocType", "link_to": "POS QR Order", "color": "Orange"},
        {"label": "Owner Dashboard", "type": "URL", "url": "/owner", "color": "Green"},
        {"label": "Laporan Kas", "type": "URL", "url": "/kasir", "color": "Blue"},
    ]

    content = [
        {"id": "hdr1", "type": "header", "data": {"text": "<span class=\"h4\"><b>Sarimaya Operations</b></span>", "col": 12}},
    ]
    for idx, sc in enumerate(shortcuts):
        content.append({"id": f"sc_{idx}", "type": "shortcut", "data": {"shortcut_name": sc["label"], "col": 4}})

    import json

    if frappe.db.exists("Workspace", ws_name):
        ws = frappe.get_doc("Workspace", ws_name)
        ws.shortcuts = []
    else:
        ws = frappe.new_doc("Workspace")
        ws.label = ws_name
        ws.title = ws_name
        ws.module = "Custom ERP"
        ws.public = 1
        ws.icon = "retail"

    ws.content = json.dumps(content)
    for sc in shortcuts:
        ws.append("shortcuts", sc)

    ws.save(ignore_permissions=True)
    return ws.name


def setup_desktop_icons():
    """Create/update /desk Desktop Icon tiles for /owner and /kasir."""
    if not frappe.db.exists("DocType", "Desktop Icon"):
        return []

    icons = [
        {
            "label": "Owner Dashboard",
            "link": "/owner",
            "icon": "chart",
            "bg_color": "blue",
            "idx": 1,
            "roles": ["System Manager", "Analytics"],
        },
        {
            "label": "Laporan Kas",
            "link": "/kasir",
            "icon": "income",
            "bg_color": "gray",
            "idx": 2,
            "roles": [],
        },
    ]
    saved = []
    for cfg in icons:
        if frappe.db.exists("Desktop Icon", cfg["label"]):
            doc = frappe.get_doc("Desktop Icon", cfg["label"])
        else:
            doc = frappe.new_doc("Desktop Icon")
            doc.label = cfg["label"]
        doc.icon_type = "App"
        doc.link_type = "External"
        doc.link = cfg["link"]
        doc.app = "custom_erp"
        doc.icon = cfg["icon"]
        doc.logo_url = "/assets/erpnext/images/erpnext-logo.svg"
        doc.bg_color = cfg["bg_color"]
        doc.hidden = 0
        doc.standard = 1
        doc.idx = cfg["idx"]
        doc.roles = []
        for r in cfg.get("roles") or []:
            doc.append("roles", {"role": r})
        doc.save(ignore_permissions=True)
        saved.append(doc.name)
    frappe.cache.delete_key("desktop_icons")
    return saved


def apply_clean_ui():
    """Apply clean Module Profile, Custom ERP Hub Workspace, and Desktop Icons."""
    mp = setup_clean_module_profile()
    ws = setup_sarimaya_workspace()
    di = setup_desktop_icons()
    frappe.db.commit()
    return {"module_profile": mp, "workspace": ws, "desktop_icons": di}
