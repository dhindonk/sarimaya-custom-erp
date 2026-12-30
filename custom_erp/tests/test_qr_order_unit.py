"""Pure-Python self-check for QR ordering helpers & JSON definitions (no live Frappe DB required)."""

import datetime
import json
import os
import sys
import types


def _install_frappe_stubs():
    if "frappe" in sys.modules:
        return
    frappe_mod = types.ModuleType("frappe")
    frappe_mod.whitelist = lambda *a, **kw: (lambda fn: fn)
    frappe_mod.utils = types.SimpleNamespace(
        add_to_date=lambda d, **kw: d,
        flt=float,
        get_datetime=lambda x: x if isinstance(x, datetime.datetime) else datetime.datetime.fromisoformat(str(x)),
        getdate=lambda x: x,
        now_datetime=lambda: datetime.datetime(2026, 12, 29, 3, 30, 0),
        today=lambda: "2026-12-29",
    )
    frappe_mod.defaults = types.SimpleNamespace(get_global_default=lambda k: None)
    frappe_mod.conf = {}
    frappe_mod.PermissionError = PermissionError
    sys.modules["frappe"] = frappe_mod
    sys.modules["frappe.utils"] = frappe_mod.utils

    model_mod = types.ModuleType("frappe.model")
    doc_mod = types.ModuleType("frappe.model.document")
    doc_mod.Document = object
    sys.modules["frappe.model"] = model_mod
    sys.modules["frappe.model.document"] = doc_mod

    if "requests" not in sys.modules:
        sys.modules["requests"] = types.ModuleType("requests")


def main():
    root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
    sys.path.insert(0, root)
    _install_frappe_stubs()

    from custom_erp.api.firebase_rtdb import branch_slug_from_warehouse
    from custom_erp.api.qr_order import (
        _build_qr_menu_pdf_html,
        _build_qr_sticker_html,
        _build_qr_stickers_pdf_html,
        _build_rtdb_payload,
        _natural_table_sort_key,
        normalize_phone,
        normalize_time_str,
        phone_lookup_variants,
    )

    # 1. Exact branch slug parity with Flutter PosBranch.branchSlugFromWarehouse
    assert branch_slug_from_warehouse("WH - Sukahati - IBS") == "wh_sukahati"
    assert branch_slug_from_warehouse("WH - Merdeka - IBS") == "wh_merdeka"
    assert branch_slug_from_warehouse("WH - Dramaga - IBS") == "wh_dramaga"
    assert branch_slug_from_warehouse("WH - Ciwaringin - IBS") == "wh_ciwaringin"
    assert branch_slug_from_warehouse("  wh - Tanah Baru - ibs ") == "wh_tanah_baru"
    assert branch_slug_from_warehouse("") == "wh_unknown"

    # 2. Phone validation (must start with 08, reject +62 / 62 / 8) & lookup variants
    assert normalize_phone("0812-3456-7890") == "081234567890"
    assert normalize_phone("0812 3456 7890") == "081234567890"
    assert normalize_phone("081234567890") == "081234567890"
    assert phone_lookup_variants("081234567890") == [
        "081234567890",
        "6281234567890",
        "+6281234567890",
    ]
    for bad in ("", "abc", "12345", "+6281234567890", "6281234567890", "81234567890", "02112345678"):
        try:
            normalize_phone(bad)
            raise AssertionError(f"Expected ValueError for {bad!r}")
        except ValueError:
            pass

    # 3. Time normalization
    assert normalize_time_str("9:05") == "09:05:00"
    assert normalize_time_str("12:30") == "12:30:00"
    assert normalize_time_str("18:45:12") == "18:45:12"
    for bad_time in ("25:00", "9:5", "abc"):
        try:
            normalize_time_str(bad_time)
            raise AssertionError(f"Expected ValueError for invalid time {bad_time!r}")
        except ValueError:
            pass

    # 4. _build_rtdb_payload handles both str and datetime doc.creation
    for created_val in (
        "2026-12-29 03:30:12.123456",
        datetime.datetime(2026, 12, 29, 3, 30, 12),
    ):
        fake_doc = types.SimpleNamespace(
            name="QR-ORD-2026-00001",
            pos_profile="POS - Sukahati",
            warehouse="WH - Sukahati - IBS",
            channel_type="Table",
            order_source="Dine In",
            table_no="05",
            resolved_customer="Walk-in Customer",
            guest_name="Budi",
            guest_phone="",
            order_note="[Pemesan: Budi]",
            grand_total=36000,
            creation=created_val,
            items=[
                types.SimpleNamespace(
                    item_code="TEST-ITEM",
                    item_name="Ayam Bakar",
                    qty=1,
                    rate=36000,
                    item_note="",
                )
            ],
        )
        payload = _build_rtdb_payload(fake_doc)
        assert payload["created_at"] == "2026-12-29T03:30:12+07:00"
        assert payload["grand_total"] == 36000.0

    # 5. QR Sticker HTML layout & copy contract (no outer card/border, equal box width, bulk pages)
    table_html = _build_qr_sticker_html(
        company="Imah Bancakan Sarimaya",
        branch="Merdeka",
        channel_type="Table",
        table_no="101",
        qr_svg="<svg viewBox='0 0 10 10'></svg>",
    )
    assert "Imah Bancakan Sarimaya" in table_html
    assert "Cabang Merdeka" in table_html
    assert "Meja 101" in table_html
    assert "Scan QR untuk Pesan Menu" in table_html
    assert "kasir" not in table_html.lower()
    assert 'class="card"' not in table_html
    assert "border:" not in table_html
    assert "box-shadow:" not in table_html
    assert table_html.count("width: var(--box-w);") == 2

    bulk_html = _build_qr_stickers_pdf_html(
        [
            {
                "company": "Imah Bancakan Sarimaya",
                "branch": "Merdeka",
                "channel_type": "Table",
                "table_no": "1D-01",
                "qr_svg": "<svg viewBox='0 0 10 10'></svg>",
            },
            {
                "company": "Imah Bancakan Sarimaya",
                "branch": "Sukahati",
                "channel_type": "External",
                "table_no": "",
                "qr_svg": "<svg viewBox='0 0 10 10'></svg>",
            },
        ]
    )
    assert bulk_html.count('class="sticker-page"') == 2
    assert "Meja 1D-01" in bulk_html

    sample_rows = [
        {"name": "QRC-3", "pos_profile": "POS - Merdeka", "channel_type": "External", "table_no": ""},
        {"name": "QRC-2", "pos_profile": "POS - Merdeka", "channel_type": "Table", "table_no": "1D-10"},
        {"name": "QRC-1", "pos_profile": "POS - Merdeka", "channel_type": "Table", "table_no": "1D-2"},
    ]
    sample_rows.sort(key=_natural_table_sort_key)
    assert [r["name"] for r in sample_rows] == ["QRC-1", "QRC-2", "QRC-3"]

    # 6. Shareable Menu PDF HTML builder
    menu_html = _build_qr_menu_pdf_html(
        company="Imah Bancakan Sarimaya",
        branch="Merdeka",
        categories=["Ayam", "Minuman"],
        products=[
            {"item_group": "Ayam", "item_name": "Ayam Bakar", "selling_price": 25000},
            {"item_group": "Minuman", "item_name": "Es Teh", "selling_price": 6000},
        ],
        order_url="https://example.com/q/abc123",
        qr_svg="<svg viewBox='0 0 10 10'></svg>",
    )
    assert "Imah Bancakan Sarimaya" in menu_html
    assert "Cabang Merdeka" in menu_html
    assert "Daftar Menu" in menu_html
    assert "Ayam Bakar" in menu_html
    assert "Rp 25.000" in menu_html
    assert "Es Teh" in menu_html
    assert "Rp 6.000" in menu_html
    assert menu_html.index("Ayam") < menu_html.index("Minuman")

    # 7. JSON fixture & DocType validation
    json_paths = [
        "custom_erp/fixtures/custom_field.json",
        "custom_erp/custom_erp/doctype/pos_qr_channel/pos_qr_channel.json",
        "custom_erp/custom_erp/doctype/pos_qr_order/pos_qr_order.json",
        "custom_erp/custom_erp/doctype/pos_qr_order_item/pos_qr_order_item.json",
    ]
    for rel in json_paths:
        with open(os.path.join(root, rel), encoding="utf-8") as f:
            data = json.load(f)
        if rel.endswith("custom_field.json"):
            names = {d["name"] for d in data}
            assert "POS Invoice-custom_table_no" in names
            assert "Sales Invoice-custom_table_no" in names

    print("ALL QR ORDER UNIT CHECKS PASSED")


if __name__ == "__main__":
    main()
