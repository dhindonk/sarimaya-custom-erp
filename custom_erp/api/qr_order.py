import io
import json
import os
import re
import secrets
from xml.sax.saxutils import escape as xml_escape

import frappe
from frappe.utils import add_to_date, flt, get_datetime, getdate, now_datetime, today

from custom_erp.api.cash_ledger import _assert_branch_access
from custom_erp.api.firebase_rtdb import (
    branch_slug_from_warehouse,
    delete_table_order,
    push_table_order,
)
from custom_erp.api.pos import (
    _clean_item_group,
    _default_company,
    _extract_base_item_code,
    _extract_order_source_type,
    _get_branch_names,
)

RATE_LIMIT_MAX_PER_DEVICE = 3
RATE_LIMIT_MAX_PER_IP = 30
RATE_LIMIT_WINDOW_SEC = 600
PAID_LOCK_TTL_SEC = 7200
STALE_ORDER_MINUTES = 60
GROUP_TTL_SEC = 7200
GROUP_SUBMITTED_TTL_SEC = 3600
GROUP_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
IDEM_TTL_SEC = 600
MAX_ITEM_QTY = 999
MAX_GUEST_NAME_LEN = 100
MAX_NOTE_LEN = 200
ADMIN_QR_ROLES = {"System Manager", "Sales Manager", "Accounts Manager"}
DELIVERY_METHODS = {"Diambil", "Dikirim"}
TIME_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)(?::([0-5]\d))?$")
IDEM_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")


# ---------------------------------------------------------------------------
# Pure helpers (safe to import/test without a live Frappe DB)
# ---------------------------------------------------------------------------

def normalize_phone(raw_phone: str) -> str:
    """Validate and normalize Indonesian WhatsApp number: must start with '08' (9-15 digits)."""
    cleaned = re.sub(r"[\s\-().]", "", (raw_phone or "").strip())
    if not cleaned:
        raise ValueError("Nomor WhatsApp wajib diisi.")
    if not re.match(r"^08\d{7,13}$", cleaned):
        raise ValueError("Nomor WhatsApp harus diawali 08 (9–15 digit, tanpa +62).")
    return cleaned


def phone_lookup_variants(normalized_phone: str) -> list:
    """Return all common stored variants for an Indonesian phone number."""
    if not normalized_phone:
        return []
    if normalized_phone.startswith("0"):
        core = normalized_phone[1:]
        return [normalized_phone, f"62{core}", f"+62{core}"]
    return [normalized_phone]


def normalize_time_str(raw_time: str) -> str:
    """Normalize HH:MM or HH:MM:SS into HH:MM:SS."""
    match = TIME_RE.match((raw_time or "").strip())
    if not match:
        raise ValueError("Format jam tidak valid (gunakan HH:MM).")
    hh, mm, ss = match.group(1), match.group(2), match.group(3) or "00"
    return f"{int(hh):02d}:{int(mm):02d}:{int(ss):02d}"


# ---------------------------------------------------------------------------
# Channel, shift, URL, and stock helpers
# ---------------------------------------------------------------------------

def get_public_order_url(qr_token: str) -> str:
    base_url = (frappe.conf.get("qr_public_base_url") or frappe.utils.get_url()).rstrip("/")
    return f"{base_url}/q/{qr_token}"


def _branch_label_from_pos_profile(pos_profile: str) -> str:
    name = (pos_profile or "").strip()
    return name[6:].strip() if name.startswith("POS - ") else name


def _get_channel_and_profile(qr_token: str, require_active: bool = True):
    token = (qr_token or "").strip()
    if not token:
        frappe.local.response["http_status_code"] = 404
        frappe.throw("Link QR tidak valid.")

    channel = frappe.db.get_value(
        "POS QR Channel",
        {"qr_token": token},
        ["name", "title", "pos_profile", "channel_type", "table_no", "qr_token", "is_active"],
        as_dict=True,
    )
    if not channel:
        frappe.local.response["http_status_code"] = 404
        frappe.throw("Link QR tidak ditemukan.")
    if require_active and not channel.is_active:
        frappe.local.response["http_status_code"] = 404
        frappe.throw("Link QR ini sudah tidak aktif. Silakan hubungi staf kami.")

    profile = frappe.db.get_value(
        "POS Profile",
        channel.pos_profile,
        ["name", "company", "warehouse", "customer", "selling_price_list", "disabled"],
        as_dict=True,
    )
    if not profile or profile.disabled:
        frappe.local.response["http_status_code"] = 404
        frappe.throw("Cabang untuk QR ini sedang tidak aktif.")

    return channel, profile


def is_branch_shift_open(pos_profile: str) -> bool:
    """Return True if pos_profile has an Open submitted POS Opening Entry for today with no non-cancelled closing."""
    rows = frappe.db.sql(
        """
        SELECT poe.name
        FROM `tabPOS Opening Entry` poe
        LEFT JOIN `tabPOS Closing Entry` pce
            ON pce.pos_opening_entry = poe.name AND pce.docstatus != 2
        WHERE poe.pos_profile = %s
          AND poe.docstatus = 1
          AND poe.status = 'Open'
          AND poe.posting_date = %s
          AND pce.name IS NULL
        LIMIT 1
        """,
        (pos_profile, today()),
    )
    return bool(rows)


def _get_branch_stock_map(warehouse: str) -> dict:
    """Guest-safe stock map from Bin minus unconsolidated submitted POS Invoice reservations."""
    bins = frappe.get_all(
        "Bin",
        filters={"warehouse": warehouse},
        fields=["item_code", "actual_qty", "projected_qty", "stock_uom"],
    )
    stock_map = {
        b.item_code: {
            "actual_qty": flt(b.actual_qty),
            "projected_qty": flt(b.projected_qty),
            "reserved_pos": 0.0,
            "uom": b.stock_uom or "",
        }
        for b in bins
    }

    pos_reserved = frappe.db.sql(
        """
        SELECT pii.item_code, SUM(pii.stock_qty) AS reserved_qty
        FROM `tabPOS Invoice Item` pii
        INNER JOIN `tabPOS Invoice` pi ON pi.name = pii.parent
        WHERE pi.docstatus = 1
          AND IFNULL(pi.consolidated_invoice, '') = ''
          AND IFNULL(pi.is_return, 0) = 0
          AND pii.warehouse = %s
        GROUP BY pii.item_code
        """,
        (warehouse,),
        as_dict=True,
    )
    for row in pos_reserved:
        entry = stock_map.setdefault(
            row.item_code,
            {"actual_qty": 0.0, "projected_qty": 0.0, "reserved_pos": 0.0, "uom": ""},
        )
        entry["reserved_pos"] += flt(row.reserved_qty)

    # Include bundle component reservations stored in Packed Item on unconsolidated POS Invoices.
    if frappe.db.table_exists("Packed Item"):
        packed_reserved = frappe.db.sql(
            """
            SELECT pk.item_code, SUM(pk.qty) AS reserved_qty
            FROM `tabPacked Item` pk
            INNER JOIN `tabPOS Invoice` pi ON pi.name = pk.parent AND pk.parenttype = 'POS Invoice'
            WHERE pi.docstatus = 1
              AND IFNULL(pi.consolidated_invoice, '') = ''
              AND IFNULL(pi.is_return, 0) = 0
              AND pk.warehouse = %s
            GROUP BY pk.item_code
            """,
            (warehouse,),
            as_dict=True,
        )
        for row in packed_reserved:
            entry = stock_map.setdefault(
                row.item_code,
                {"actual_qty": 0.0, "projected_qty": 0.0, "reserved_pos": 0.0, "uom": ""},
            )
            entry["reserved_pos"] += flt(row.reserved_qty)

    for entry in stock_map.values():
        entry["projected_qty"] = flt(entry["projected_qty"]) - flt(entry["reserved_pos"])

    return stock_map


def get_branch_qr_menu(pos_profile: str, include_out_of_stock: bool = False) -> dict:
    """Return dineIn menu catalog for a branch, reusing pos.py naming/channel helpers."""
    pos_data = frappe.db.get_value(
        "POS Profile",
        pos_profile,
        ["warehouse", "selling_price_list", "company"],
        as_dict=True,
    )
    warehouse = pos_data.warehouse if pos_data else ""
    price_list = (pos_data.selling_price_list if pos_data else None) or "Standard Selling"
    profile_item_groups = frappe.get_all(
        "POS Item Group", filters={"parent": pos_profile}, pluck="item_group"
    )

    stock_map = _get_branch_stock_map(warehouse) if warehouse else {}

    query = """
        SELECT
            i.name AS item_code,
            i.item_name,
            i.description,
            i.image,
            i.item_group,
            i.is_stock_item,
            i.custom_base_item_code,
            i.custom_order_source_type,
            i.custom_display_category,
            COALESCE(ip.price_list_rate, 0) AS selling_price
        FROM `tabItem` i
        LEFT JOIN `tabItem Price` ip
            ON ip.item_code = i.name
            AND ip.price_list = %s
            AND ip.selling = 1
            AND (ip.valid_from IS NULL OR ip.valid_from <= CURDATE())
            AND (ip.valid_upto IS NULL OR ip.valid_upto >= CURDATE())
        WHERE i.disabled = 0
          AND i.is_sales_item = 1
          AND IFNULL(i.item_group, '') NOT LIKE '%%Bahan Baku%%'
    """
    values = [price_list]
    if profile_item_groups:
        if len(profile_item_groups) == 1:
            query += " AND i.item_group = %s"
            values.append(profile_item_groups[0])
        else:
            query += " AND i.item_group IN %s"
            values.append(tuple(profile_item_groups))

    query += " ORDER BY i.item_group ASC, i.item_name ASC"
    rows = frappe.db.sql(query, values, as_dict=True)

    bundle_rows = frappe.get_all(
        "Product Bundle Item",
        fields=["parent as bundle_item", "item_code as component_code", "qty as qty_needed"],
    )
    bundle_map = {}
    for row in bundle_rows:
        bundle_map.setdefault(row.bundle_item, []).append(row)

    branch_names = _get_branch_names()
    categories = set()
    products = []
    seen_codes = set()

    for p in rows:
        item_code = p["item_code"]
        if item_code in seen_codes:
            continue

        order_source_type = _extract_order_source_type(
            item_code, override=p.get("custom_order_source_type")
        )
        if order_source_type != "dineIn":
            continue

        if item_code in bundle_map:
            portions = []
            for comp in bundle_map[item_code]:
                comp_stock = stock_map.get(comp.component_code, {}).get("projected_qty", 0.0)
                if flt(comp.qty_needed) > 0:
                    portions.append(comp_stock / flt(comp.qty_needed))
            projected_qty = int(min(portions)) if portions else 0
        else:
            projected_qty = flt(stock_map.get(item_code, {}).get("projected_qty", 0.0))

        in_stock = projected_qty > 0
        if not include_out_of_stock and not in_stock:
            continue

        clean_group = _clean_item_group(
            p["item_group"], branch_names=branch_names, override=p.get("custom_display_category")
        )
        if clean_group:
            categories.add(clean_group)

        seen_codes.add(item_code)
        products.append(
            {
                "item_code": item_code,
                "base_item_code": _extract_base_item_code(
                    item_code, override=p.get("custom_base_item_code")
                ),
                "item_name": p["item_name"],
                "description": p["description"] or "",
                "image_url": p["image"] or "",
                "item_group": clean_group,
                "selling_price": float(p["selling_price"] or 0),
                "projected_qty": float(projected_qty),
                "in_stock": in_stock,
            }
        )

    return {
        "categories": sorted(categories),
        "products": products,
    }


# ---------------------------------------------------------------------------
# Customer resolution & rate limiting
# ---------------------------------------------------------------------------

def _pick_customer_group(preferred: str) -> str:
    for candidate in (preferred, "Individual"):
        if candidate and frappe.db.exists("Customer Group", candidate):
            return candidate
    return frappe.db.get_value("Customer Group", {"is_group": 0}, "name") or "All Customer Groups"


def _pick_default_territory() -> str:
    return (
        frappe.defaults.get_global_default("territory")
        or frappe.db.get_value("Territory", {"is_group": 0}, "name")
        or "All Territories"
    )


def _find_customer_by_phone(variants: list):
    if not variants:
        return None
    placeholders = ", ".join(["%s"] * len(variants))
    rows = frappe.db.sql(
        f"""
        SELECT name
        FROM `tabCustomer`
        WHERE REPLACE(REPLACE(REPLACE(REPLACE(IFNULL(mobile_no, ''), ' ', ''), '-', ''), '(', ''), ')', '')
              IN ({placeholders})
        LIMIT 1
        """,
        variants,
    )
    if rows:
        return rows[0][0]

    contact_rows = frappe.db.sql(
        f"""
        SELECT dl.link_name
        FROM `tabContact Phone` cp
        INNER JOIN `tabDynamic Link` dl
            ON dl.parent = cp.parent AND dl.parenttype = 'Contact' AND dl.link_doctype = 'Customer'
        WHERE REPLACE(REPLACE(REPLACE(REPLACE(IFNULL(cp.phone, ''), ' ', ''), '-', ''), '(', ''), ')', '')
              IN ({placeholders})
        LIMIT 1
        """,
        variants,
    )
    return contact_rows[0][0] if contact_rows else None


def resolve_customer(guest_name: str, guest_phone, pos_profile: str, order_source: str) -> tuple:
    """Resolve ERPNext Customer without polluting master data for phone-less walk-in guests.

    Returns (customer_id, normalized_phone_or_empty).
    """
    raw_phone = (guest_phone or "").strip()
    if raw_phone:
        try:
            norm_phone = normalize_phone(raw_phone)
        except ValueError as exc:
            frappe.throw(str(exc))

        existing = _find_customer_by_phone(phone_lookup_variants(norm_phone))
        if existing:
            return existing, norm_phone

        cust_doc = frappe.get_doc(
            {
                "doctype": "Customer",
                "customer_name": guest_name,
                "customer_type": "Individual",
                "customer_group": _pick_customer_group(order_source),
                "territory": _pick_default_territory(),
                "custom_pos_profile": pos_profile,
                "mobile_no": norm_phone,
            }
        )
        cust_doc.insert(ignore_permissions=True)

        contact = frappe.get_doc(
            {
                "doctype": "Contact",
                "first_name": guest_name,
                "phone_nos": [{"phone": norm_phone, "is_primary_mobile_no": 1}],
                "links": [{"link_doctype": "Customer", "link_name": cust_doc.name}],
            }
        )
        contact.insert(ignore_permissions=True)
        frappe.db.set_value(
            "Customer",
            cust_doc.name,
            {"mobile_no": norm_phone, "customer_primary_contact": contact.name},
            update_modified=False,
        )
        return cust_doc.name, norm_phone

    pos_customer = frappe.db.get_value("POS Profile", pos_profile, "customer")
    if pos_customer and frappe.db.exists("Customer", pos_customer):
        return pos_customer, ""

    fallback_name = "Walk-in Customer"
    if not frappe.db.exists("Customer", fallback_name):
        walk_in = frappe.get_doc(
            {
                "doctype": "Customer",
                "customer_name": fallback_name,
                "customer_type": "Individual",
                "customer_group": _pick_customer_group("Dine In"),
                "territory": _pick_default_territory(),
            }
        )
        walk_in.insert(ignore_permissions=True)
        return walk_in.name, ""
    return fallback_name, ""


def _get_client_ip() -> str:
    req = getattr(frappe.local, "request", None)
    xff = (req.headers.get("X-Forwarded-For", "") if req else "").split(",")[0].strip()
    return xff or getattr(frappe.local, "request_ip", None) or "unknown"


def _get_client_cid(create_if_missing: bool = False) -> str:
    req = getattr(frappe.local, "request", None)
    cid = (req.cookies.get("qr_cid", "") if req else "").strip()
    if not cid and create_if_missing:
        cid = secrets.token_hex(12)
        cookie_mgr = getattr(frappe.local, "cookie_manager", None)
        if cookie_mgr:
            cookie_mgr.set_cookie("qr_cid", cid, max_age=86400 * 30, httponly=True, samesite="Lax")
    return cid


def _enforce_rate_limit():
    cache = frappe.cache()
    ip_key = f"qr_rl:ip:{_get_client_ip()}"
    if int(cache.get_value(ip_key) or 0) >= RATE_LIMIT_MAX_PER_IP:
        frappe.local.response["http_status_code"] = 429
        frappe.throw(
            "Terlalu banyak pesanan dari jaringan ini dalam 10 menit terakhir. "
            "Silakan tunggu beberapa menit atau hubungi staf kami."
        )
    cid = _get_client_cid(create_if_missing=False)
    if cid:
        cid_key = f"qr_rl:cid:{cid}"
        if int(cache.get_value(cid_key) or 0) >= RATE_LIMIT_MAX_PER_DEVICE:
            frappe.local.response["http_status_code"] = 429
            frappe.throw(
                "Perangkat Anda sudah mengirim 3 pesanan dalam 10 menit terakhir. "
                "Silakan tunggu sebentar atau hubungi staf kami."
            )


def _record_rate_limit():
    cache = frappe.cache()
    ip_key = f"qr_rl:ip:{_get_client_ip()}"
    cache.set_value(ip_key, int(cache.get_value(ip_key) or 0) + 1, expires_in_sec=RATE_LIMIT_WINDOW_SEC)
    cid = _get_client_cid(create_if_missing=False)
    if cid:
        cid_key = f"qr_rl:cid:{cid}"
        cache.set_value(cid_key, int(cache.get_value(cid_key) or 0) + 1, expires_in_sec=RATE_LIMIT_WINDOW_SEC)


def _clean_idem_key(client_order_id) -> str:
    raw = (client_order_id or "").strip()
    if raw and IDEM_RE.match(raw):
        return f"qr_idem:{raw}"
    return ""


def _get_idempotent_response(client_order_id):
    key = _clean_idem_key(client_order_id)
    if not key:
        return None
    cached = frappe.cache().get_value(key)
    return cached if isinstance(cached, dict) else None


def _save_idempotent_response(client_order_id, response: dict):
    key = _clean_idem_key(client_order_id)
    if key:
        frappe.cache().set_value(key, response, expires_in_sec=IDEM_TTL_SEC)


def _paid_lock_key(pos_profile: str, table_no: str, cid: str) -> str:
    return f"qr_paid_lock:{pos_profile}:{table_no}:{cid}"


def _is_paid_locked(pos_profile: str, table_no: str, cid: str) -> bool:
    if not table_no or not cid:
        return False
    return bool(frappe.cache().get_value(_paid_lock_key(pos_profile, table_no, cid)))


def _enforce_paid_lock(pos_profile: str, table_no: str, cid: str):
    if _is_paid_locked(pos_profile, table_no, cid):
        frappe.local.response["http_status_code"] = 403
        frappe.throw(
            "Sesi meja Anda sebelumnya sudah selesai (tagihan lunas). "
            "Silakan scan QR di meja Anda saat ini atau hubungi staf kami."
        )


def lock_table_session_on_invoice_submit(doc, method=None):
    """POS Invoice on_submit hook: lock device cookie(s) tied to paid table orders for 2 hours."""
    pos_profile = getattr(doc, "pos_profile", None)
    table_no = (getattr(doc, "custom_table_no", None) or "").strip()
    if not pos_profile or not table_no:
        return

    rows = frappe.db.sql(
        """
        SELECT client_cid
        FROM `tabPOS QR Order`
        WHERE pos_profile = %s
          AND table_no = %s
          AND creation >= %s
          AND IFNULL(client_cid, '') != ''
        """,
        (pos_profile, table_no, f"{today()} 00:00:00"),
        as_dict=True,
    )
    cache = frappe.cache()
    for r in rows:
        for cid in (r.client_cid or "").split(","):
            cid_clean = cid.strip()
            if cid_clean:
                cache.set_value(
                    _paid_lock_key(pos_profile, table_no, cid_clean),
                    1,
                    expires_in_sec=PAID_LOCK_TTL_SEC,
                )


def expire_stale_qr_orders():
    """Scheduler job: reject Pending Cashier QR orders older than STALE_ORDER_MINUTES and clear RTDB."""
    cutoff = add_to_date(now_datetime(), minutes=-STALE_ORDER_MINUTES)
    stale = frappe.get_all(
        "POS QR Order",
        filters={"status": "Pending Cashier", "creation": ["<", cutoff]},
        fields=["name", "warehouse"],
    )
    if not stale:
        return {"expired": 0}

    reason = "Waktu konfirmasi kasir habis (otomatis dibatalkan)"
    now_ts = now_datetime()
    expired = 0
    for row in stale:
        frappe.db.sql(
            """
            UPDATE `tabPOS QR Order`
            SET status = 'Rejected', reject_reason = %s,
                modified = %s, modified_by = 'Administrator'
            WHERE name = %s AND status = 'Pending Cashier'
            """,
            (reason, now_ts, row.name),
        )
        if frappe.db.sql("SELECT ROW_COUNT()")[0][0]:
            expired += 1
            frappe.db.commit()
            delete_table_order(branch_slug_from_warehouse(row.warehouse), row.name)

    return {"expired": expired}


def _parse_and_validate_items(items_input, catalog_map: dict) -> list:
    if isinstance(items_input, str):
        try:
            items = json.loads(items_input)
        except Exception:
            frappe.throw("Format daftar pesanan tidak valid.")
    else:
        items = items_input

    if not isinstance(items, list) or not items:
        frappe.throw("Keranjang pesanan masih kosong.")

    validated = []
    for raw in items:
        if not isinstance(raw, dict):
            frappe.throw("Format item pesanan tidak valid.")
        code = (raw.get("item_code") or "").strip()
        if code not in catalog_map:
            frappe.throw(f"Menu '{code}' tidak tersedia atau sudah habis.")

        try:
            qty = float(raw.get("qty") or 0)
        except (TypeError, ValueError):
            frappe.throw("Jumlah item tidak valid.")
        if qty <= 0 or qty > MAX_ITEM_QTY or qty != int(qty):
            frappe.throw(f"Jumlah '{catalog_map[code]['item_name']}' harus antara 1 dan {MAX_ITEM_QTY}.")

        prod = catalog_map[code]
        rate = flt(prod["selling_price"])
        if rate <= 0:
            frappe.throw(f"Harga menu '{prod['item_name']}' belum dikonfigurasi.")

        item_note = (raw.get("item_note") or "").strip()[:MAX_NOTE_LEN]
        validated.append(
            {
                "item_code": code,
                "item_name": prod["item_name"],
                "qty": int(qty),
                "rate": rate,
                "amount": int(qty) * rate,
                "item_note": item_note,
            }
        )
    return validated


def _build_rtdb_payload(doc) -> dict:
    created_dt = get_datetime(doc.creation) if doc.creation else now_datetime()
    created_iso = created_dt.strftime("%Y-%m-%dT%H:%M:%S+07:00")
    return {
        "qr_order_name": doc.name,
        "pos_profile": doc.pos_profile,
        "warehouse": doc.warehouse,
        "channel_type": doc.channel_type,
        "order_source": doc.order_source,
        "table_no": doc.table_no or "",
        "customer_id": doc.resolved_customer,
        "guest_name": doc.guest_name,
        "guest_phone": doc.guest_phone or "",
        "order_note": doc.order_note or "",
        "grand_total": float(flt(doc.grand_total)),
        "created_at": created_iso,
        "items": [
            {
                "item_code": r.item_code,
                "item_name": r.item_name,
                "qty": int(r.qty) if flt(r.qty) == int(flt(r.qty)) else float(flt(r.qty)),
                "rate": float(flt(r.rate)),
                "custom_item_note": r.item_note or "",
            }
            for r in (doc.items or [])
        ],
    }


def _atomic_transition_status(qr_order_name: str, target_status: str, reject_reason: str = ""):
    doc = frappe.get_doc("POS QR Order", qr_order_name)
    _assert_branch_access(doc.pos_profile)

    now_ts = now_datetime()
    user = frappe.session.user
    if target_status == "Accepted":
        frappe.db.sql(
            """
            UPDATE `tabPOS QR Order`
            SET status = 'Accepted', accepted_by = %s, accepted_on = %s,
                modified = %s, modified_by = %s
            WHERE name = %s AND status = 'Pending Cashier'
            """,
            (user, now_ts, now_ts, user, qr_order_name),
        )
    else:
        frappe.db.sql(
            """
            UPDATE `tabPOS QR Order`
            SET status = 'Rejected', reject_reason = %s,
                modified = %s, modified_by = %s
            WHERE name = %s AND status = 'Pending Cashier'
            """,
            (reject_reason, now_ts, user, qr_order_name),
        )

    affected = frappe.db.sql("SELECT ROW_COUNT()")[0][0]
    if not affected:
        cur = frappe.db.get_value(
            "POS QR Order", qr_order_name, ["status", "accepted_by"], as_dict=True
        )
        frappe.local.response["http_status_code"] = 409
        if cur and cur.status == "Accepted":
            return None, {"status": "already_accepted", "accepted_by": cur.accepted_by}
        return None, {"status": "already_rejected"}

    frappe.db.commit()
    delete_table_order(branch_slug_from_warehouse(doc.warehouse), doc.name)
    doc.reload()
    return doc, None


# ---------------------------------------------------------------------------
# Guest Whitelisted Endpoints
# ---------------------------------------------------------------------------

@frappe.whitelist(allow_guest=True)
def custom_get_qr_menu(qr_token, mode="now"):
    channel, profile = _get_channel_and_profile(qr_token, require_active=True)
    shift_open = is_branch_shift_open(profile.name)
    include_oos = mode == "preorder" and channel.channel_type == "External"
    menu = get_branch_qr_menu(profile.name, include_out_of_stock=include_oos)

    return {
        "status": "success",
        "channel": {
            "title": channel.title,
            "pos_profile": profile.name,
            "branch_name": _branch_label_from_pos_profile(profile.name),
            "channel_type": channel.channel_type,
            "table_no": channel.table_no or "",
            "shift_open": shift_open,
        },
        "categories": menu["categories"],
        "products": menu["products"],
    }


@frappe.whitelist(allow_guest=True)
def custom_submit_qr_order(
    qr_token,
    guest_name,
    items,
    guest_phone=None,
    order_note=None,
    client_order_id=None,
):
    cached = _get_idempotent_response(client_order_id)
    if cached:
        return cached

    channel, profile = _get_channel_and_profile(qr_token, require_active=True)
    if not is_branch_shift_open(profile.name):
        frappe.throw("Kasir cabang ini belum buka. Silakan hubungi staf kami.")

    cid = _get_client_cid(create_if_missing=True)
    if channel.channel_type == "Table":
        _enforce_paid_lock(profile.name, channel.table_no or "", cid)

    name = (guest_name or "").strip()[:MAX_GUEST_NAME_LEN]
    if not name:
        frappe.throw("Nama pemesan wajib diisi.")

    raw_phone = (guest_phone or "").strip()
    if channel.channel_type == "External" and not raw_phone:
        frappe.throw("No. WhatsApp wajib diisi untuk pesanan luar.")

    _enforce_rate_limit()

    menu = get_branch_qr_menu(profile.name, include_out_of_stock=False)
    catalog_map = {p["item_code"]: p for p in menu["products"]}
    validated_items = _parse_and_validate_items(items, catalog_map)

    order_source = "Dine In" if channel.channel_type == "Table" else "Takeaway"
    customer_id, norm_phone = resolve_customer(name, raw_phone, profile.name, order_source)

    note_clean = (order_note or "").strip()[:MAX_NOTE_LEN]
    if not norm_phone:
        prefix = f"[Pemesan: {name}]"
        final_note = f"{prefix} {note_clean}".strip() if note_clean else prefix
    else:
        final_note = note_clean

    _record_rate_limit()

    doc = frappe.get_doc(
        {
            "doctype": "POS QR Order",
            "qr_channel": channel.name,
            "pos_profile": profile.name,
            "warehouse": profile.warehouse,
            "channel_type": channel.channel_type,
            "table_no": channel.table_no or "",
            "order_source": order_source,
            "guest_name": name,
            "guest_phone": norm_phone,
            "client_cid": cid,
            "resolved_customer": customer_id,
            "order_note": final_note,
            "status": "Pending Cashier",
            "items": validated_items,
        }
    )
    doc.insert(ignore_permissions=True)

    payload = _build_rtdb_payload(doc)
    try:
        push_table_order(branch_slug_from_warehouse(profile.warehouse), doc.name, payload)
    except Exception:
        frappe.db.rollback()
        frappe.log_error(
            frappe.get_traceback(),
            f"Firebase RTDB push failed for {doc.name}",
        )
        frappe.throw("Gagal mengirim pesanan ke kasir. Silakan coba lagi atau hubungi staf kami.")

    frappe.db.commit()
    resp = {
        "status": "success",
        "qr_order_name": doc.name,
        "order_status": doc.status,
        "grand_total": float(flt(doc.grand_total)),
        "status_url": f"/q/{channel.qr_token}/status/{doc.name}",
    }
    _save_idempotent_response(client_order_id, resp)
    return resp


@frappe.whitelist(allow_guest=True)
def custom_submit_qr_preorder(
    qr_token,
    guest_name,
    guest_phone,
    delivery_date,
    delivery_time,
    items,
    delivery_method="Diambil",
    delivery_address=None,
    order_note=None,
    client_order_id=None,
):
    cached = _get_idempotent_response(client_order_id)
    if cached:
        return cached

    channel, profile = _get_channel_and_profile(qr_token, require_active=True)
    if channel.channel_type != "External":
        frappe.throw("Pre-Order hanya tersedia melalui link External / WhatsApp.")

    name = (guest_name or "").strip()[:MAX_GUEST_NAME_LEN]
    if not name:
        frappe.throw("Nama pemesan wajib diisi.")

    raw_phone = (guest_phone or "").strip()
    if not raw_phone:
        frappe.throw("No. WhatsApp wajib diisi untuk Pre-Order.")

    if not delivery_date:
        frappe.throw("Tanggal pengambilan/pengiriman wajib diisi.")
    deliv_dt = getdate(delivery_date)
    if deliv_dt < getdate(today()):
        frappe.throw("Tanggal Pre-Order tidak boleh di masa lalu.")

    try:
        norm_time = normalize_time_str(delivery_time)
    except ValueError as exc:
        frappe.throw(str(exc))

    method = (delivery_method or "Diambil").strip()
    if method not in DELIVERY_METHODS:
        frappe.throw("Metode pengambilan harus 'Diambil' atau 'Dikirim'.")

    address_clean = (delivery_address or "").strip()[:500]
    if method == "Dikirim" and not address_clean:
        frappe.throw("Alamat pengiriman wajib diisi jika memilih Dikirim.")
    final_address = address_clean or "Ambil di Cabang"

    _enforce_rate_limit()

    menu = get_branch_qr_menu(profile.name, include_out_of_stock=True)
    catalog_map = {p["item_code"]: p for p in menu["products"]}
    validated_items = _parse_and_validate_items(items, catalog_map)

    customer_id, norm_phone = resolve_customer(name, raw_phone, profile.name, "Takeaway")
    note_clean = (order_note or "").strip()[:MAX_NOTE_LEN]
    so_note = f"[VIA QR WA] {note_clean}".strip()
    so_phone = f"+62-{norm_phone[1:]}" if norm_phone.startswith("0") else norm_phone

    _record_rate_limit()

    so = frappe.get_doc(
        {
            "doctype": "Sales Order",
            "customer": customer_id,
            "company": profile.company or _default_company(),
            "set_warehouse": profile.warehouse,
            "selling_price_list": profile.selling_price_list or "Standard Selling",
            "transaction_date": today(),
            "delivery_date": str(deliv_dt),
            "custom_order_source": "Takeaway",
            "custom_delivery_method": method,
            "custom_recipient_name": name,
            "custom_recipient_phone": so_phone,
            "custom_delivery_time": norm_time,
            "custom_delivery_address": final_address,
            "custom_order_note": so_note,
            "items": [
                {
                    "item_code": it["item_code"],
                    "qty": it["qty"],
                    "rate": it["rate"],
                    "warehouse": profile.warehouse,
                    "delivery_date": str(deliv_dt),
                    "custom_item_note": it["item_note"],
                }
                for it in validated_items
            ],
        }
    )
    so.insert(ignore_permissions=True)
    frappe.db.commit()

    resp = {
        "status": "success",
        "sales_order": so.name,
        "grand_total": float(flt(so.grand_total)),
        "delivery_date": str(so.delivery_date),
        "delivery_time": str(so.custom_delivery_time),
        "delivery_method": so.custom_delivery_method,
    }
    _save_idempotent_response(client_order_id, resp)
    return resp


# ---------------------------------------------------------------------------
# Pesan Bareng (Shared Table Cart in Redis)
# ---------------------------------------------------------------------------

def _group_key(group_code: str) -> str:
    return f"qr_grp:{(group_code or '').strip().upper()}"


def _generate_group_code() -> str:
    cache = frappe.cache()
    for _ in range(12):
        code = "".join(secrets.choice(GROUP_CODE_ALPHABET) for _ in range(6))
        if not cache.get_value(_group_key(code)):
            return code
    frappe.throw("Gagal membuat kode grup. Silakan coba lagi.")


def _load_group_or_throw(qr_token: str, group_code: str) -> dict:
    code = (group_code or "").strip().upper()
    if not code:
        frappe.local.response["http_status_code"] = 404
        frappe.throw("Kode grup tidak valid.")
    group = frappe.cache().get_value(_group_key(code))
    if not isinstance(group, dict) or group.get("qr_token") != (qr_token or "").strip():
        frappe.local.response["http_status_code"] = 404
        frappe.throw("Grup pesan bareng tidak ditemukan atau sudah berakhir.")
    return group


def _save_group(group: dict, ttl: int = GROUP_TTL_SEC):
    frappe.cache().set_value(_group_key(group["group_code"]), group, expires_in_sec=ttl)


def _serialize_group(group: dict, catalog_map: dict, my_cid: str) -> dict:
    members_out = []
    combined_items = []
    total_qty = 0
    grand_total = 0.0

    for cid, m in (group.get("members") or {}).items():
        m_name = (m.get("name") or "Tamu").strip()
        m_items = []
        m_subtotal = 0.0
        for item_code, raw in (m.get("items") or {}).items():
            qty = int(raw.get("qty") or 0)
            if qty <= 0:
                continue
            prod = catalog_map.get(item_code)
            rate = flt(prod["selling_price"]) if prod else flt(raw.get("rate") or 0)
            item_name = prod["item_name"] if prod else (raw.get("item_name") or item_code)
            amount = qty * rate
            note = (raw.get("item_note") or "").strip()[:MAX_NOTE_LEN]
            entry = {
                "item_code": item_code,
                "item_name": item_name,
                "qty": qty,
                "rate": float(rate),
                "amount": float(amount),
                "item_note": note,
                "member_name": m_name,
                "is_mine": cid == my_cid,
            }
            m_items.append(entry)
            combined_items.append(entry)
            m_subtotal += amount
            total_qty += qty
            grand_total += amount
        members_out.append(
            {
                "cid": cid,
                "name": m_name,
                "is_host": cid == group.get("host_cid"),
                "is_me": cid == my_cid,
                "subtotal": float(m_subtotal),
                "items": m_items,
            }
        )

    return {
        "group_code": group["group_code"],
        "status": group.get("status", "open"),
        "qr_order_name": group.get("qr_order_name") or "",
        "host_name": group.get("host_name") or "",
        "is_host": my_cid == group.get("host_cid"),
        "members": members_out,
        "combined_items": combined_items,
        "total_qty": total_qty,
        "grand_total": float(grand_total),
    }


@frappe.whitelist(allow_guest=True)
def custom_create_qr_group(qr_token, host_name):
    channel, profile = _get_channel_and_profile(qr_token, require_active=True)
    if channel.channel_type != "Table":
        frappe.throw("Pesan bareng hanya tersedia untuk QR Meja.")
    if not is_branch_shift_open(profile.name):
        frappe.throw("Kasir cabang ini belum buka. Silakan hubungi staf kami.")

    my_cid = _get_client_cid(create_if_missing=True)
    _enforce_paid_lock(profile.name, channel.table_no or "", my_cid)

    clean_host = (host_name or "").strip()[:MAX_GUEST_NAME_LEN]
    if not clean_host:
        frappe.throw("Nama Anda wajib diisi untuk membuat grup pesan bareng.")

    code = _generate_group_code()
    group = {
        "group_code": code,
        "qr_token": channel.qr_token,
        "pos_profile": profile.name,
        "table_no": channel.table_no or "",
        "host_cid": my_cid,
        "host_name": clean_host,
        "status": "open",
        "qr_order_name": "",
        "members": {my_cid: {"name": clean_host, "items": {}}},
    }
    _save_group(group, GROUP_TTL_SEC)

    menu = get_branch_qr_menu(profile.name, include_out_of_stock=False)
    catalog_map = {p["item_code"]: p for p in menu["products"]}
    share_url = f"{get_public_order_url(channel.qr_token)}?grp={code}"
    return {
        "status": "success",
        "group_code": code,
        "share_url": share_url,
        "qr_svg_url": f"/api/method/custom_qr_group_svg?qr_token={channel.qr_token}&group_code={code}",
        "group": _serialize_group(group, catalog_map, my_cid),
    }


@frappe.whitelist(allow_guest=True)
def custom_get_qr_group(qr_token, group_code):
    channel, profile = _get_channel_and_profile(qr_token, require_active=False)
    group = _load_group_or_throw(channel.qr_token, group_code)
    my_cid = _get_client_cid(create_if_missing=True)
    menu = get_branch_qr_menu(profile.name, include_out_of_stock=False)
    catalog_map = {p["item_code"]: p for p in menu["products"]}
    return {
        "status": "success",
        "share_url": f"{get_public_order_url(channel.qr_token)}?grp={group['group_code']}",
        "qr_svg_url": f"/api/method/custom_qr_group_svg?qr_token={channel.qr_token}&group_code={group['group_code']}",
        "group": _serialize_group(group, catalog_map, my_cid),
    }


@frappe.whitelist(allow_guest=True)
def custom_update_qr_group_item(qr_token, group_code, member_name, item_code, qty, item_note=""):
    channel, profile = _get_channel_and_profile(qr_token, require_active=True)
    group = _load_group_or_throw(channel.qr_token, group_code)
    if group.get("status") != "open":
        frappe.throw("Grup pesan bareng ini sudah dikirim ke kasir.")

    my_cid = _get_client_cid(create_if_missing=True)
    _enforce_paid_lock(profile.name, channel.table_no or "", my_cid)

    clean_name = (member_name or "").strip()[:MAX_GUEST_NAME_LEN]
    if not clean_name:
        frappe.throw("Nama Anda wajib diisi.")

    code = (item_code or "").strip()
    try:
        qty_num = float(qty)
    except (TypeError, ValueError):
        frappe.throw("Jumlah item tidak valid.")
    if qty_num < 0 or qty_num > MAX_ITEM_QTY or qty_num != int(qty_num):
        frappe.throw(f"Jumlah item harus antara 0 dan {MAX_ITEM_QTY}.")
    qty_int = int(qty_num)

    menu = get_branch_qr_menu(profile.name, include_out_of_stock=False)
    catalog_map = {p["item_code"]: p for p in menu["products"]}

    members = group.setdefault("members", {})
    member = members.setdefault(my_cid, {"name": clean_name, "items": {}})
    member["name"] = clean_name
    if my_cid == group.get("host_cid"):
        group["host_name"] = clean_name

    if qty_int == 0:
        member.get("items", {}).pop(code, None)
    else:
        if code not in catalog_map:
            frappe.throw(f"Menu '{code}' tidak tersedia atau sudah habis.")
        prod = catalog_map[code]
        member.setdefault("items", {})[code] = {
            "qty": qty_int,
            "item_name": prod["item_name"],
            "rate": float(flt(prod["selling_price"])),
            "item_note": (item_note or "").strip()[:MAX_NOTE_LEN],
        }

    _save_group(group, GROUP_TTL_SEC)
    return {"status": "success", "group": _serialize_group(group, catalog_map, my_cid)}


@frappe.whitelist(allow_guest=True)
def custom_submit_qr_group_order(
    qr_token,
    group_code,
    host_name=None,
    guest_phone=None,
    order_note=None,
    client_order_id=None,
):
    cached = _get_idempotent_response(client_order_id)
    if cached:
        return cached

    channel, profile = _get_channel_and_profile(qr_token, require_active=True)
    if channel.channel_type != "Table":
        frappe.throw("Pesan bareng hanya tersedia untuk QR Meja.")
    if not is_branch_shift_open(profile.name):
        frappe.throw("Kasir cabang ini belum buka. Silakan hubungi staf kami.")

    group = _load_group_or_throw(channel.qr_token, group_code)
    my_cid = _get_client_cid(create_if_missing=False)
    if my_cid != group.get("host_cid"):
        frappe.local.response["http_status_code"] = 403
        frappe.throw(f"Hanya {group.get('host_name') or 'host'} yang dapat mengirim pesanan grup ini.")
    if group.get("status") != "open":
        frappe.throw("Pesanan grup ini sudah dikirim.")

    _enforce_paid_lock(profile.name, channel.table_no or "", my_cid)
    _enforce_rate_limit()

    menu = get_branch_qr_menu(profile.name, include_out_of_stock=False)
    catalog_map = {p["item_code"]: p for p in menu["products"]}

    flat_items = []
    member_cids = []
    for cid, m in (group.get("members") or {}).items():
        if cid:
            member_cids.append(cid)
        m_name = (m.get("name") or "Tamu").strip()
        for item_code, raw in (m.get("items") or {}).items():
            qty = int(raw.get("qty") or 0)
            if qty <= 0:
                continue
            if item_code not in catalog_map:
                frappe.throw(f"Menu '{raw.get('item_name') or item_code}' sudah habis atau tidak tersedia.")
            prod = catalog_map[item_code]
            rate = flt(prod["selling_price"])
            if rate <= 0:
                frappe.throw(f"Harga menu '{prod['item_name']}' belum dikonfigurasi.")
            raw_note = (raw.get("item_note") or "").strip()[:MAX_NOTE_LEN]
            labeled_note = f"[{m_name}] {raw_note}".strip()[:MAX_NOTE_LEN]
            flat_items.append(
                {
                    "item_code": item_code,
                    "item_name": prod["item_name"],
                    "qty": qty,
                    "rate": rate,
                    "amount": qty * rate,
                    "item_note": labeled_note,
                }
            )

    if not flat_items:
        frappe.throw("Belum ada item di keranjang grup.")

    final_host_name = (host_name or group.get("host_name") or "").strip()[:MAX_GUEST_NAME_LEN] or "Host"
    raw_phone = (guest_phone or "").strip()
    customer_id, norm_phone = resolve_customer(final_host_name, raw_phone, profile.name, "Dine In")

    note_clean = (order_note or "").strip()[:MAX_NOTE_LEN]
    grp_tag = f"[Pesan Bareng {group['group_code']}]"
    if not norm_phone:
        final_note = f"{grp_tag} [Pemesan: {final_host_name}] {note_clean}".strip()
    else:
        final_note = f"{grp_tag} {note_clean}".strip()

    _record_rate_limit()

    doc = frappe.get_doc(
        {
            "doctype": "POS QR Order",
            "qr_channel": channel.name,
            "pos_profile": profile.name,
            "warehouse": profile.warehouse,
            "channel_type": channel.channel_type,
            "table_no": channel.table_no or "",
            "order_source": "Dine In",
            "guest_name": final_host_name,
            "guest_phone": norm_phone,
            "client_cid": ",".join(dict.fromkeys(member_cids)),
            "resolved_customer": customer_id,
            "order_note": final_note,
            "status": "Pending Cashier",
            "items": flat_items,
        }
    )
    doc.insert(ignore_permissions=True)

    payload = _build_rtdb_payload(doc)
    try:
        push_table_order(branch_slug_from_warehouse(profile.warehouse), doc.name, payload)
    except Exception:
        frappe.db.rollback()
        frappe.log_error(frappe.get_traceback(), f"Firebase RTDB push failed for {doc.name}")
        frappe.throw("Gagal mengirim pesanan ke kasir. Silakan coba lagi atau hubungi staf kami.")

    frappe.db.commit()
    group["status"] = "submitted"
    group["qr_order_name"] = doc.name
    _save_group(group, GROUP_SUBMITTED_TTL_SEC)

    resp = {
        "status": "success",
        "qr_order_name": doc.name,
        "order_status": doc.status,
        "grand_total": float(flt(doc.grand_total)),
        "items": flat_items,
        "status_url": f"/q/{channel.qr_token}/status/{doc.name}",
    }
    _save_idempotent_response(client_order_id, resp)
    return resp


@frappe.whitelist(allow_guest=True)
def custom_qr_group_svg(qr_token, group_code):
    from werkzeug.wrappers import Response

    channel, _ = _get_channel_and_profile(qr_token, require_active=False)
    group = _load_group_or_throw(channel.qr_token, group_code)
    share_url = f"{get_public_order_url(channel.qr_token)}?grp={group['group_code']}"
    svg = _render_qr_svg(share_url)
    return Response(
        svg,
        status=200,
        mimetype="image/svg+xml",
        headers={
            "Content-Disposition": f'inline; filename="qr_group_{group["group_code"]}.svg"',
            "Cache-Control": "no-store",
        },
    )


@frappe.whitelist(allow_guest=True)
def custom_get_qr_order_status(qr_token, qr_order_name):
    channel, _ = _get_channel_and_profile(qr_token, require_active=False)
    order_name = (qr_order_name or "").strip()
    if not order_name or not frappe.db.exists("POS QR Order", order_name):
        frappe.local.response["http_status_code"] = 404
        frappe.throw("Pesanan tidak ditemukan.")

    doc = frappe.get_doc("POS QR Order", order_name)
    if doc.qr_channel != channel.name:
        frappe.local.response["http_status_code"] = 404
        frappe.throw("Pesanan tidak ditemukan.")

    cid = _get_client_cid(create_if_missing=False)
    session_expired = bool(
        doc.channel_type == "Table"
        and _is_paid_locked(doc.pos_profile, doc.table_no, cid)
    )

    return {
        "qr_order_name": doc.name,
        "status": doc.status,
        "session_expired": session_expired,
        "reject_reason": doc.reject_reason or "",
        "channel_type": doc.channel_type,
        "table_no": doc.table_no or "",
        "order_source": doc.order_source,
        "guest_name": doc.guest_name,
        "order_note": doc.order_note or "",
        "grand_total": float(flt(doc.grand_total)),
        "creation": str(doc.creation),
        "items": [
            {
                "item_code": r.item_code,
                "item_name": r.item_name,
                "qty": int(r.qty) if flt(r.qty) == int(flt(r.qty)) else float(flt(r.qty)),
                "rate": float(flt(r.rate)),
                "amount": float(flt(r.amount)),
                "item_note": r.item_note or "",
            }
            for r in (doc.items or [])
        ],
    }


@frappe.whitelist(allow_guest=True)
def custom_rescan_qr_session(qr_token):
    channel, profile = _get_channel_and_profile(qr_token, require_active=True)
    cid = _get_client_cid(create_if_missing=True)
    if channel.channel_type == "Table" and (channel.table_no or "").strip() and cid:
        frappe.cache().delete_value(_paid_lock_key(profile.name, channel.table_no.strip(), cid))
    return {"status": "ok"}


# ---------------------------------------------------------------------------
# Authenticated Cashier / Admin Endpoints
# ---------------------------------------------------------------------------

@frappe.whitelist()
def custom_accept_qr_order(qr_order_name):
    doc, conflict = _atomic_transition_status(qr_order_name, "Accepted")
    if conflict:
        return conflict
    return {"status": "accepted", "order": _build_rtdb_payload(doc)}


@frappe.whitelist()
def custom_reject_qr_order(qr_order_name, reason=None):
    reason_clean = (reason or "").strip()[:MAX_NOTE_LEN]
    doc, conflict = _atomic_transition_status(
        qr_order_name, "Rejected", reject_reason=reason_clean
    )
    if conflict:
        return conflict
    return {
        "status": "rejected",
        "qr_order_name": doc.name,
        "reject_reason": reason_clean,
    }


@frappe.whitelist()
def custom_regenerate_qr_token(name):
    user = frappe.session.user
    if user != "Administrator" and not (set(frappe.get_roles(user)) & ADMIN_QR_ROLES):
        frappe.throw("Anda tidak memiliki izin untuk mengubah token QR.", frappe.PermissionError)

    from custom_erp.custom_erp.doctype.pos_qr_channel.pos_qr_channel import (
        generate_unique_qr_token,
    )

    doc = frappe.get_doc("POS QR Channel", name)
    doc.qr_token = generate_unique_qr_token()
    doc.save(ignore_permissions=True)
    frappe.db.commit()
    return {
        "status": "success",
        "qr_token": doc.qr_token,
        "order_url": get_public_order_url(doc.qr_token),
    }


def _render_qr_svg(url: str) -> str:
    buf = io.BytesIO()
    try:
        import pyqrcode

        qr = pyqrcode.create(url, error="M")
        qr.svg(buf, scale=6, quiet_zone=2, xmldecl=False)
        svg_str = buf.getvalue().decode("utf-8").replace('stroke="#000"', 'stroke="#1C1F1D"')
        return re.sub(
            r'height="(\d+)"\s+width="(\d+)"',
            r'viewBox="0 0 \2 \1" width="\2" height="\1"',
            svg_str,
            count=1,
        )
    except ImportError:
        import qrcode
        import qrcode.image.svg

        img = qrcode.make(url, image_factory=qrcode.image.svg.SvgPathImage)
        img.save(buf)
        return buf.getvalue().decode("utf-8")


def _inter_font_faces_css(font_dir: str) -> str:
    if not font_dir or not os.path.isdir(font_dir):
        return ""
    base_uri = "file://" + font_dir.replace("\\", "/").rstrip("/")
    specs = (
        ("Inter-Medium.woff2", 500),
        ("Inter-SemiBold.woff2", 600),
        ("Inter-Bold.woff2", 700),
    )
    rules = []
    for filename, weight in specs:
        if os.path.isfile(os.path.join(font_dir, filename)):
            rules.append(
                f"@font-face {{ font-family: 'SarimayaSans'; "
                f"src: url('{base_uri}/{filename}') format('woff2'); "
                f"font-weight: {weight}; font-style: normal; }}"
            )
    return "\n  ".join(rules)


def _natural_table_sort_key(row: dict) -> tuple:
    raw_table = str(row.get("table_no") or "").strip()
    parts = [
        int(tok) if tok.isdigit() else tok.lower()
        for tok in re.split(r"(\d+)", raw_table)
        if tok
    ]
    return (
        str(row.get("pos_profile") or "").lower(),
        0 if row.get("channel_type") == "Table" else 1,
        parts,
        str(row.get("name") or "").lower(),
    )


def _render_sticker_section_html(
    company: str,
    branch: str,
    channel_type: str,
    table_no: str,
    qr_svg: str,
) -> str:
    is_table = channel_type == "Table" and bool((table_no or "").strip())
    table_pill_html = (
        f'<div class="table-pill">Meja {xml_escape(str(table_no).strip())}</div>'
        if is_table
        else ""
    )
    return f"""  <section class="sticker-page">
    <div class="header">
      <div class="company">{xml_escape(company)}</div>
      <div class="branch">Cabang {xml_escape(branch)}</div>
    </div>
    <div class="center-stage">
      {table_pill_html}
      <div class="qr-box">{qr_svg}</div>
    </div>
    <div class="cta-bar">
      <div class="cta-main">Scan QR untuk Pesan Menu</div>
    </div>
  </section>"""


def _build_qr_stickers_pdf_html(stickers: list, font_dir: str = "") -> str:
    font_faces = _inter_font_faces_css(font_dir)
    pages_html = "\n".join(
        _render_sticker_section_html(
            company=item["company"],
            branch=item["branch"],
            channel_type=item["channel_type"],
            table_no=item.get("table_no") or "",
            qr_svg=item["qr_svg"],
        )
        for item in stickers
    )

    return f"""<!DOCTYPE html>
<html lang="id">
<head>
<meta charset="utf-8" />
<style>
  {font_faces}
  :root {{
    --bg: #F5F6F4;
    --surface: #FFFFFF;
    --ink: #1C1F1D;
    --accent: #1B6B46;
    --box-w: 68mm;
  }}
  @page {{ size: 105mm 148mm; margin: 0; }}
  * {{ box-sizing: border-box; }}
  html, body {{
    margin: 0;
    padding: 0;
    font-family: 'SarimayaSans', -apple-system, 'Segoe UI', Arial, sans-serif;
    background: var(--bg);
    color: var(--ink);
  }}
  .sticker-page {{
    width: 105mm;
    height: 148mm;
    padding: 13mm 10mm;
    background: var(--bg);
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: space-between;
    text-align: center;
  }}
  .sticker-page + .sticker-page {{
    break-before: page;
    page-break-before: always;
  }}
  .header {{
    width: 100%;
  }}
  .company {{
    font-size: 13pt;
    font-weight: 700;
    color: var(--ink);
    letter-spacing: -0.02em;
    line-height: 1.25;
  }}
  .branch {{
    font-size: 9.5pt;
    font-weight: 600;
    color: var(--accent);
    margin-top: 1.4mm;
    line-height: 1.3;
  }}
  .center-stage {{
    display: flex;
    flex-direction: column;
    align-items: center;
  }}
  .table-pill {{
    display: inline-block;
    white-space: nowrap;
    background: var(--accent);
    color: var(--surface);
    font-size: 14pt;
    font-weight: 700;
    letter-spacing: -0.015em;
    line-height: 1.1;
    padding: 2.8mm 7.5mm;
    border-radius: 999pt;
    margin-bottom: 5mm;
  }}
  .qr-box {{
    width: var(--box-w);
    height: var(--box-w);
    background: var(--surface);
    border-radius: 18pt;
    padding: 5.5mm;
    display: flex;
    align-items: center;
    justify-content: center;
  }}
  .qr-box svg {{
    width: 100%;
    height: 100%;
    display: block;
  }}
  .cta-bar {{
    width: var(--box-w);
    background: var(--surface);
    border-radius: 12pt;
    padding: 3.6mm 4mm;
  }}
  .cta-main {{
    font-size: 10.5pt;
    font-weight: 700;
    color: var(--ink);
    letter-spacing: -0.01em;
    line-height: 1.2;
  }}
</style>
</head>
<body>
{pages_html}
</body>
</html>"""


def _build_qr_sticker_html(
    company: str,
    branch: str,
    channel_type: str,
    table_no: str,
    qr_svg: str,
    font_dir: str = "",
) -> str:
    return _build_qr_stickers_pdf_html(
        [
            {
                "company": company,
                "branch": branch,
                "channel_type": channel_type,
                "table_no": table_no,
                "qr_svg": qr_svg,
            }
        ],
        font_dir=font_dir,
    )


def _resolve_inter_font_dir() -> str:
    try:
        return frappe.get_app_path("frappe", "public", "css", "fonts", "inter")
    except Exception:
        return ""


def _sticker_dict_from_row(row: dict, company_cache: dict, default_comp: str) -> dict:
    pos_prof = row.get("pos_profile") or ""
    if pos_prof not in company_cache:
        company_cache[pos_prof] = (
            frappe.db.get_value("POS Profile", pos_prof, "company")
            or default_comp
            or "Imah Bancakan Sarimaya"
        )
    return {
        "company": company_cache[pos_prof],
        "branch": _branch_label_from_pos_profile(pos_prof),
        "channel_type": row.get("channel_type") or "Table",
        "table_no": row.get("table_no") or "",
        "qr_svg": _render_qr_svg(get_public_order_url(row.get("qr_token") or "")),
    }


@frappe.whitelist()
def custom_download_qr_sticker(name):
    if not frappe.has_permission("POS QR Channel", "read", doc=name):
        frappe.throw("Anda tidak memiliki izin untuk mengunduh stiker QR ini.", frappe.PermissionError)

    doc = frappe.get_doc("POS QR Channel", name)
    company_cache = {}
    item = _sticker_dict_from_row(doc.as_dict(), company_cache, _default_company())
    html = _build_qr_stickers_pdf_html([item], font_dir=_resolve_inter_font_dir())

    import weasyprint

    pdf_bytes = weasyprint.HTML(string=html).write_pdf()
    file_tag = (
        f"Meja_{doc.table_no}"
        if (doc.channel_type == "Table" and (doc.table_no or "").strip())
        else "Online"
    )
    safe_name = re.sub(r"[^A-Za-z0-9_-]+", "_", f"{item['branch']}_{file_tag}").strip("_")
    frappe.local.response.filename = f"QR_{safe_name}.pdf"
    frappe.local.response.filecontent = pdf_bytes
    frappe.local.response.type = "binary"


@frappe.whitelist()
def custom_download_qr_stickers_bulk(names=None, pos_profile=None, only_active=1):
    if not frappe.has_permission("POS QR Channel", "read"):
        frappe.throw("Anda tidak memiliki izin untuk mengunduh stiker QR.", frappe.PermissionError)

    parsed_names = []
    if isinstance(names, str):
        raw = names.strip()
        if raw.startswith("["):
            try:
                parsed_names = [str(x).strip() for x in json.loads(raw) if str(x).strip()]
            except Exception:
                parsed_names = []
        elif raw:
            parsed_names = [x.strip() for x in raw.split(",") if x.strip()]
    elif isinstance(names, (list, tuple)):
        parsed_names = [str(x).strip() for x in names if str(x).strip()]

    filters = {}
    if parsed_names:
        filters["name"] = ["in", parsed_names]
    else:
        if (pos_profile or "").strip():
            filters["pos_profile"] = pos_profile.strip()
        if str(only_active).strip() not in ("0", "false", "False", ""):
            filters["is_active"] = 1

    rows = frappe.get_list(
        "POS QR Channel",
        filters=filters,
        fields=["name", "pos_profile", "channel_type", "table_no", "qr_token", "is_active"],
        limit_page_length=500,
    )
    rows = [r for r in rows if (r.get("qr_token") or "").strip()]
    if not rows:
        frappe.throw("Tidak ada data QR Channel yang sesuai untuk diunduh.")

    rows.sort(key=_natural_table_sort_key)

    company_cache = {}
    default_comp = _default_company()
    stickers = [_sticker_dict_from_row(r, company_cache, default_comp) for r in rows]
    html = _build_qr_stickers_pdf_html(stickers, font_dir=_resolve_inter_font_dir())

    import weasyprint

    pdf_bytes = weasyprint.HTML(string=html).write_pdf()
    label = (
        _branch_label_from_pos_profile(pos_profile)
        if (pos_profile or "").strip() and not parsed_names
        else f"{len(stickers)}_Channel"
    )
    safe_label = re.sub(r"[^A-Za-z0-9_-]+", "_", label).strip("_") or "All"
    frappe.local.response.filename = f"QR_Bulk_{safe_label}.pdf"
    frappe.local.response.filecontent = pdf_bytes
    frappe.local.response.type = "binary"


def _format_rupiah_plain(val) -> str:
    n = int(round(flt(val)))
    return "Rp " + f"{n:,}".replace(",", ".")


def _resolve_menu_image_uri(image_url: str) -> str:
    raw = (image_url or "").strip()
    if not raw:
        return ""
    if raw.startswith(("http://", "https://", "data:", "file://")):
        return raw
    if raw.startswith("/assets/"):
        rel = raw[len("/assets/"):]
        parts = rel.split("/", 1)
        if len(parts) == 2:
            app_name, subpath = parts
            try:
                disk_path = frappe.get_app_path(app_name, "public", *subpath.split("/"))
                if os.path.isfile(disk_path):
                    return "file://" + disk_path.replace("\\", "/")
            except Exception:
                pass
    if raw.startswith("/files/"):
        try:
            disk_path = frappe.get_site_path("public", "files", raw[len("/files/"):])
            if os.path.isfile(disk_path):
                return "file://" + disk_path.replace("\\", "/")
        except Exception:
            pass
    return ""


def _build_qr_menu_pdf_html(
    company: str,
    branch: str,
    categories: list,
    products: list,
    order_url: str,
    qr_svg: str,
    font_dir: str = "",
) -> str:
    font_faces = _inter_font_faces_css(font_dir)
    grouped = {}
    for p in products or []:
        cat = (p.get("item_group") or "Menu Lainnya").strip() or "Menu Lainnya"
        grouped.setdefault(cat, []).append(p)

    ordered_cats = []
    for c in categories or []:
        if c in grouped and c not in ordered_cats:
            ordered_cats.append(c)
    for c in grouped:
        if c not in ordered_cats:
            ordered_cats.append(c)

    sections_html = []
    for cat in ordered_cats:
        row_parts = []
        for item in grouped[cat]:
            name = str(item.get("item_name") or "")
            initial = (name.strip()[:1] or "S").upper()
            img_uri = item.get("pdf_image_uri") or ""
            thumb_html = (
                f'<img class="thumb-img" src="{xml_escape(img_uri)}" alt="" />'
                if img_uri
                else f'<div class="thumb-fallback">{xml_escape(initial)}</div>'
            )
            row_parts.append(
                f'<div class="menu-row">'
                f'{thumb_html}'
                f'<div class="item-name">{xml_escape(name)}</div>'
                f'<div class="item-price">{xml_escape(_format_rupiah_plain(item.get("selling_price") or 0))}</div>'
                f'</div>'
            )
        rows_html = "\n".join(row_parts)
        sections_html.append(
            f'<section class="cat-block">'
            f'<h2 class="cat-title">{xml_escape(cat)}</h2>'
            f'<div class="cat-list">{rows_html}</div>'
            f'</section>'
        )

    body_html = (
        "\n".join(sections_html)
        if sections_html
        else '<p class="empty">Belum ada menu tersedia saat ini.</p>'
    )

    return f"""<!DOCTYPE html>
<html lang="id">
<head>
<meta charset="utf-8" />
<style>
  {font_faces}
  :root {{
    --bg: #F5F6F4;
    --surface: #FFFFFF;
    --ink: #1C1F1D;
    --muted: #6C726E;
    --accent: #1B6B46;
    --accent-soft: #EBF5EF;
    --line: #E6E9E6;
  }}
  @page {{
    size: A4 portrait;
    margin: 10mm 12mm 11mm;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0;
    font-family: 'SarimayaSans', -apple-system, 'Segoe UI', Arial, sans-serif;
    background: var(--surface);
    color: var(--ink);
    font-size: 9.2pt;
    line-height: 1.3;
  }}
  .doc-header {{
    background: var(--bg);
    border-radius: 11pt;
    padding: 9pt 14pt;
    margin-bottom: 11pt;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12pt;
  }}
  .brand-company {{
    font-size: 14.5pt;
    font-weight: 700;
    color: var(--ink);
    letter-spacing: -0.02em;
    line-height: 1.18;
  }}
  .brand-branch {{
    font-size: 9.5pt;
    font-weight: 600;
    color: var(--accent);
    margin-top: 1.5pt;
  }}
  .doc-subtitle {{
    font-size: 9.5pt;
    font-weight: 700;
    color: var(--ink);
    background: var(--surface);
    padding: 4.5pt 11pt;
    border-radius: 999pt;
    white-space: nowrap;
  }}
  .cat-block {{
    margin-bottom: 10pt;
  }}
  .cat-title {{
    margin: 0 0 4pt;
    padding-bottom: 3pt;
    border-bottom: 1.5pt solid var(--accent);
    font-size: 10pt;
    font-weight: 700;
    color: var(--accent);
    letter-spacing: -0.01em;
    break-after: avoid;
    page-break-after: avoid;
  }}
  .cat-list {{
    display: block;
  }}
  .menu-row {{
    display: flex;
    align-items: center;
    gap: 9pt;
    padding: 3.5pt 2pt;
    border-bottom: 0.6pt solid var(--line);
    break-inside: avoid;
    page-break-inside: avoid;
  }}
  .menu-row:last-child {{
    border-bottom: 0;
  }}
  .thumb-img,
  .thumb-fallback {{
    width: 11mm;
    height: 11mm;
    border-radius: 4.5pt;
    flex-shrink: 0;
  }}
  .thumb-img {{
    object-fit: cover;
    display: block;
    background: var(--bg);
  }}
  .thumb-fallback {{
    background: var(--accent-soft);
    color: var(--accent);
    font-weight: 700;
    font-size: 9.5pt;
    display: flex;
    align-items: center;
    justify-content: center;
  }}
  .item-name {{
    flex: 1 1 auto;
    min-width: 0;
    font-size: 9.2pt;
    font-weight: 500;
    color: var(--ink);
  }}
  .item-price {{
    flex: 0 0 auto;
    font-size: 9.2pt;
    font-weight: 700;
    color: var(--ink);
    white-space: nowrap;
    font-variant-numeric: tabular-nums;
  }}
  .empty {{
    color: var(--muted);
    text-align: center;
    padding: 24pt 0;
  }}
  .doc-footer {{
    margin-top: 10pt;
    padding: 8pt 10pt;
    background: var(--bg);
    border-radius: 10pt;
    display: flex;
    align-items: center;
    gap: 10pt;
    break-inside: avoid;
    page-break-inside: avoid;
  }}
  .footer-qr {{
    width: 16mm;
    height: 16mm;
    background: var(--surface);
    border-radius: 5pt;
    padding: 1.2mm;
    flex-shrink: 0;
  }}
  .footer-qr svg {{
    width: 100%;
    height: 100%;
    display: block;
  }}
  .footer-copy {{
    font-size: 9pt;
    color: var(--ink);
    font-weight: 600;
  }}
  .footer-url {{
    font-size: 7.5pt;
    color: var(--muted);
    margin-top: 2pt;
    word-break: break-all;
  }}
</style>
</head>
<body>
  <header class="doc-header">
    <div>
      <div class="brand-company">{xml_escape(company)}</div>
      <div class="brand-branch">Cabang {xml_escape(branch)}</div>
    </div>
    <div class="doc-subtitle">Daftar Menu</div>
  </header>
  <main>
    {body_html}
  </main>
  <footer class="doc-footer">
    <div class="footer-qr">{qr_svg}</div>
    <div>
      <div class="footer-copy">Scan QR untuk lihat menu terbaru &amp; pesan</div>
      <div class="footer-url">{xml_escape(order_url)}</div>
    </div>
  </footer>
</body>
</html>"""


@frappe.whitelist(allow_guest=True)
def custom_download_qr_menu_pdf(qr_token):
    from werkzeug.wrappers import Response

    channel, profile = _get_channel_and_profile(qr_token, require_active=True)
    menu = get_branch_qr_menu(profile.name, include_out_of_stock=False)
    products = []
    for p in menu.get("products") or []:
        row = dict(p)
        row["pdf_image_uri"] = _resolve_menu_image_uri(row.get("image_url") or "")
        products.append(row)

    branch = _branch_label_from_pos_profile(profile.name)
    company = profile.company or _default_company() or "Imah Bancakan Sarimaya"
    order_url = get_public_order_url(channel.qr_token)
    qr_svg = _render_qr_svg(order_url)

    html = _build_qr_menu_pdf_html(
        company=company,
        branch=branch,
        categories=menu.get("categories") or [],
        products=products,
        order_url=order_url,
        qr_svg=qr_svg,
        font_dir=_resolve_inter_font_dir(),
    )

    import weasyprint

    pdf_bytes = weasyprint.HTML(string=html).write_pdf()
    safe_branch = re.sub(r"[^A-Za-z0-9_-]+", "_", branch).strip("_") or "Cabang"
    return Response(
        pdf_bytes,
        status=200,
        mimetype="application/pdf",
        headers={
            "Content-Disposition": f'inline; filename="Menu_Sarimaya_{safe_branch}.pdf"',
            "Cache-Control": "no-store",
        },
    )
