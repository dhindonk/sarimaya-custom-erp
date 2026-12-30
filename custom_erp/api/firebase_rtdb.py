import json
import re
import time

import frappe
import requests

TOKEN_CACHE_KEY = "custom_erp:firebase_oauth_token"
TOKEN_CACHE_TTL_SEC = 3000  # 50 minutes (tokens expire in 60 minutes)
OAUTH_SCOPE = (
    "https://www.googleapis.com/auth/firebase.database "
    "https://www.googleapis.com/auth/userinfo.email"
)
REQUEST_TIMEOUT_SEC = 8


def branch_slug_from_warehouse(warehouse: str) -> str:
    """Convert warehouse name into RTDB branch slug matching Flutter PosBranch.branchSlugFromWarehouse.

    Examples:
        'WH - Sukahati - IBS'   -> 'wh_sukahati'
        'WH - Merdeka - IBS'    -> 'wh_merdeka'
        'WH - Dramaga - IBS'    -> 'wh_dramaga'
        'WH - Ciwaringin - IBS' -> 'wh_ciwaringin'
    """
    s = re.sub(r"^wh\s*-\s*", "", (warehouse or "").strip(), flags=re.IGNORECASE)
    s = re.sub(r"\s*-\s*ibs$", "", s, flags=re.IGNORECASE)
    s = re.sub(r"[^a-z0-9]+", "_", s.lower()).strip("_")
    return f"wh_{s}" if s else "wh_unknown"


def _load_service_account():
    raw = frappe.conf.get("firebase_service_account")
    if not raw:
        return None
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        with open(raw, encoding="utf-8") as f:
            return json.load(f)
    return None


def _get_auth_params() -> dict:
    sa = _load_service_account()
    if sa:
        cached = frappe.cache().get_value(TOKEN_CACHE_KEY)
        if cached:
            return {"access_token": cached}

        import jwt

        now = int(time.time())
        token_uri = sa.get("token_uri") or "https://oauth2.googleapis.com/token"
        assertion = jwt.encode(
            {
                "iss": sa["client_email"],
                "scope": OAUTH_SCOPE,
                "aud": token_uri,
                "iat": now,
                "exp": now + 3600,
            },
            sa["private_key"],
            algorithm="RS256",
        )
        resp = requests.post(
            token_uri,
            data={
                "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                "assertion": assertion,
            },
            timeout=REQUEST_TIMEOUT_SEC,
        )
        resp.raise_for_status()
        access_token = resp.json()["access_token"]
        frappe.cache().set_value(TOKEN_CACHE_KEY, access_token, expires_in_sec=TOKEN_CACHE_TTL_SEC)
        return {"access_token": access_token}

    secret = (frappe.conf.get("firebase_rtdb_secret") or "").strip()
    if secret:
        return {"auth": secret}

    return {}


def _rtdb_base_url() -> str:
    return (frappe.conf.get("firebase_rtdb_url") or "").strip().rstrip("/")


def push_table_order(branch_slug: str, qr_order_name: str, payload: dict) -> dict:
    """Push a Pending Cashier QR order node to Firebase RTDB."""
    base_url = _rtdb_base_url()
    if not base_url:
        frappe.logger().warning(
            f"firebase_rtdb_url unset; skipping RTDB push for {qr_order_name}"
        )
        return {"skipped": True}

    url = f"{base_url}/table_orders/{branch_slug}/{qr_order_name}.json"
    resp = requests.put(url, params=_get_auth_params(), json=payload, timeout=REQUEST_TIMEOUT_SEC)
    resp.raise_for_status()
    return {"pushed": True, "path": f"/table_orders/{branch_slug}/{qr_order_name}"}


def delete_table_order(branch_slug: str, qr_order_name: str) -> dict:
    """Best-effort delete of a processed QR order node from Firebase RTDB."""
    base_url = _rtdb_base_url()
    if not base_url:
        return {"skipped": True}

    url = f"{base_url}/table_orders/{branch_slug}/{qr_order_name}.json"
    try:
        resp = requests.delete(url, params=_get_auth_params(), timeout=REQUEST_TIMEOUT_SEC)
        resp.raise_for_status()
        return {"deleted": True}
    except Exception:
        frappe.log_error(
            frappe.get_traceback(),
            f"Firebase RTDB delete failed: {qr_order_name}",
        )
        return {"deleted": False}
