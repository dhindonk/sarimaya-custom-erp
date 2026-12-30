"""Self-check selisih Stok Kirim (tanpa DB Frappe): python tests/test_stock_sheet_unit.py"""

import os
import sys
import types
from unittest.mock import MagicMock

frappe = MagicMock()
frappe.whitelist = lambda *a, **kw: (lambda fn: fn)
utils = types.ModuleType("frappe.utils")
utils.flt = lambda v, p=None: round(float(v or 0), p) if p else float(v or 0)
utils.cint = lambda v: int(v or 0)
utils.__getattr__ = lambda name: MagicMock()
frappe.utils.today = lambda: "2026-12-30"
sys.modules.update({"frappe": frappe, "frappe.utils": utils})
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

from custom_erp.api import owner  # noqa: E402

owner.require_owner_access = lambda: None
owner._resolve_branch = lambda b: ("POS - A", "WH-A")


def entry(current, target, source=None):
    """Return (delta, dokumen Stock Entry yang dibuat)."""
    owner._kirim_map = lambda wh, date, codes: {"X": current}
    frappe.get_doc.reset_mock()
    res = owner.owner_set_stock_kirim("POS - A", "X", target, source)
    doc = frappe.get_doc.call_args[0][0] if frappe.get_doc.called else None
    return res["delta"], doc


def moved(doc):
    row = doc["items"][0]
    return doc["purpose"], row["qty"], row["s_warehouse"], row["t_warehouse"]


assert moved(entry(0, 10)[1]) == ("Material Receipt", 10, None, "WH-A")
assert moved(entry(10, 7)[1]) == ("Material Issue", 3, "WH-A", None)
assert moved(entry(0, 4, "WH-B")[1]) == ("Material Transfer", 4, "WH-B", "WH-A")
assert moved(entry(4, 1, "WH-B")[1]) == ("Material Transfer", 3, "WH-A", "WH-B")
assert entry(5, 5) == (0, None)
print("OK")
