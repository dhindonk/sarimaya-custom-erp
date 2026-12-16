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
        {"label": "Owner Dashboard", "type": "URL", "url": "/owner", "color": "Green"},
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


def apply_clean_ui():
    """Apply clean Module Profile and Custom ERP Hub Workspace."""
    mp = setup_clean_module_profile()
    ws = setup_sarimaya_workspace()
    frappe.db.commit()
    return {"module_profile": mp, "workspace": ws}
