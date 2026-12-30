import json
import secrets

import frappe

from custom_erp.api.qr_order import (
    _branch_label_from_pos_profile,
    is_branch_shift_open,
)

no_cache = 1


def _ensure_guest_cookie():
    req = getattr(frappe.local, "request", None)
    cid = (req.cookies.get("qr_cid", "") if req else "").strip()
    if not cid:
        cid = secrets.token_hex(12)
        cookie_mgr = getattr(frappe.local, "cookie_manager", None)
        if cookie_mgr:
            cookie_mgr.set_cookie("qr_cid", cid, max_age=86400 * 30, httponly=True, samesite="Lax")
    return cid


def get_context(context):
    _ensure_guest_cookie()

    qr_token = (frappe.form_dict.get("qr_token") or "").strip()
    qr_order_name = (frappe.form_dict.get("qr_order_name") or "").strip()

    context.csrf_token = frappe.sessions.get_csrf_token()
    context.qr_token = qr_token
    context.qr_order_name = qr_order_name
    context.mode = "status" if qr_order_name else "menu"
    context.today = frappe.utils.today()
    context.invalid_channel = False
    context.invalid_message = ""
    context.shift_open = False
    context.branch_label = ""
    context.title = "Pesan Menu - Sarimaya"

    channel = (
        frappe.db.get_value(
            "POS QR Channel",
            {"qr_token": qr_token},
            ["name", "title", "pos_profile", "channel_type", "table_no", "qr_token", "is_active"],
            as_dict=True,
        )
        if qr_token
        else None
    )

    if not channel:
        context.invalid_channel = True
        context.invalid_message = "Link QR tidak ditemukan atau sudah tidak berlaku."
        context.channel_json = "null"
        return

    if context.mode == "menu" and not channel.is_active:
        context.invalid_channel = True
        context.invalid_message = "Link QR ini sedang tidak aktif. Silakan hubungi staf kami."
        context.channel_json = "null"
        return

    branch_label = _branch_label_from_pos_profile(channel.pos_profile)
    shift_open = is_branch_shift_open(channel.pos_profile)

    context.branch_label = branch_label
    context.shift_open = shift_open
    context.title = (
        f"Meja {channel.table_no} - Sarimaya {branch_label}"
        if channel.channel_type == "Table"
        else f"Order - Sarimaya {branch_label}"
    )
    context.channel_json = json.dumps(
        {
            "title": channel.title,
            "pos_profile": channel.pos_profile,
            "branch_name": branch_label,
            "channel_type": channel.channel_type,
            "table_no": channel.table_no or "",
            "qr_token": channel.qr_token,
            "shift_open": bool(shift_open),
        }
    )
