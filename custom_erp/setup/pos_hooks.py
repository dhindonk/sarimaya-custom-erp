import frappe
from frappe.utils import flt

CHANNEL_MAP = {
    "dinein": ("Dine In", "Standard Selling"),
    "dine in": ("Dine In", "Standard Selling"),
    "dine_in": ("Dine In", "Standard Selling"),
    "dine-in": ("Dine In", "Standard Selling"),
    "takeaway": ("Takeaway", "Standard Selling"),
    "take away": ("Takeaway", "Standard Selling"),
    "take_away": ("Takeaway", "Standard Selling"),
    "take-away": ("Takeaway", "Standard Selling"),
    "gofood": ("GoFood", "GoFood"),
    "go food": ("GoFood", "GoFood"),
    "go_food": ("GoFood", "GoFood"),
    "go-food": ("GoFood", "GoFood"),
    "grabfood": ("GrabFood", "GrabFood"),
    "grab food": ("GrabFood", "GrabFood"),
    "grab_food": ("GrabFood", "GrabFood"),
    "grab-food": ("GrabFood", "GrabFood"),
    "shopeefood": ("ShopeeFood", "ShopeeFood"),
    "shopee food": ("ShopeeFood", "ShopeeFood"),
    "shopee_food": ("ShopeeFood", "ShopeeFood"),
    "shopee-food": ("ShopeeFood", "ShopeeFood"),
}


def _normalize_order_source(raw_source):
    key = (raw_source or "").strip().lower()
    if key in CHANNEL_MAP:
        return CHANNEL_MAP[key]
    return None, None


def _get_official_item_price(item_code, price_list, posting_date=None):
    """Look up active selling Item Price for (item_code, price_list), falling back to Standard Selling."""
    if not item_code:
        return 0.0

    candidates = [price_list] if price_list else []
    if "Standard Selling" not in candidates:
        candidates.append("Standard Selling")

    date_val = str(posting_date or frappe.utils.today())[:10]
    for pl in candidates:
        row = frappe.db.sql(
            """
            SELECT price_list_rate
            FROM `tabItem Price`
            WHERE item_code = %s
              AND price_list = %s
              AND selling = 1
              AND (valid_from IS NULL OR valid_from <= %s)
              AND (valid_upto IS NULL OR valid_upto >= %s)
            ORDER BY valid_from DESC, modified DESC
            LIMIT 1
            """,
            (item_code, pl, date_val, date_val),
            as_dict=True,
        )
        if row and flt(row[0]["price_list_rate"]) > 0:
            return flt(row[0]["price_list_rate"])
    return 0.0


def sync_channel_price_list_and_override(doc, method=None):
    """Keep selling_price_list synced to custom_order_source and preserve price_list_rate vs rate override audit."""
    if doc.get("is_return") or doc.docstatus == 2:
        return

    canonical_source, target_pl = _normalize_order_source(doc.get("custom_order_source"))
    if canonical_source:
        doc.custom_order_source = canonical_source

    if target_pl and frappe.db.exists("Price List", {"name": target_pl, "enabled": 1, "selling": 1}):
        current_pl = doc.get("selling_price_list") or ""
        if not current_pl or (current_pl == "Standard Selling" and target_pl != "Standard Selling"):
            doc.selling_price_list = target_pl

    active_pl = doc.get("selling_price_list") or "Standard Selling"
    posting_date = doc.get("posting_date")

    has_override = False
    for d in doc.get("items") or []:
        if not d.get("item_code"):
            continue
        official = _get_official_item_price(d.item_code, active_pl, posting_date=posting_date)
        if official <= 0:
            continue

        provided_rate = flt(d.get("rate"))
        if provided_rate <= 0:
            d.price_list_rate = official
            d.base_price_list_rate = official
            d.discount_amount = 0.0
            d.discount_percentage = 0.0
            d.margin_type = ""
            d.margin_rate_or_amount = 0.0
            d.rate = official
        elif abs(provided_rate - official) < 0.01:
            d.price_list_rate = official
            d.discount_amount = 0.0
            d.discount_percentage = 0.0
            d.margin_type = ""
            d.margin_rate_or_amount = 0.0
        elif provided_rate < official:
            diff = flt(official - provided_rate)
            d.price_list_rate = official
            d.discount_amount = diff
            d.discount_percentage = flt((diff / official) * 100.0, 4)
            d.margin_type = ""
            d.margin_rate_or_amount = 0.0
            d.rate = provided_rate
            has_override = True
        else:
            markup = flt(provided_rate - official)
            d.price_list_rate = official
            d.discount_amount = 0.0
            d.discount_percentage = 0.0
            d.margin_type = "Amount"
            d.margin_rate_or_amount = markup
            d.rate = provided_rate
            has_override = True

    if has_override:
        doc.ignore_pricing_rule = 1

    sync_shipping_fee_charge(doc)


def sync_shipping_fee_charge(doc, method=None):
    """Sync custom_shipping_fee (> 0) into Sales Taxes and Charges (Actual) so Grand Total includes shipping."""
    if doc.get("is_return") or doc.docstatus == 2:
        return

    from custom_erp.setup.seed import ensure_shipping_fee_account

    shipping = flt(doc.get("custom_shipping_fee"))
    existing_rows = doc.get("taxes") or []
    shipping_rows = [
        r for r in existing_rows
        if (r.get("description") or "").strip().lower() == "ongkos kirim"
    ]

    if shipping <= 0:
        if shipping_rows:
            doc.taxes = [
                r for r in existing_rows
                if (r.get("description") or "").strip().lower() != "ongkos kirim"
            ]
        return

    account_head = ensure_shipping_fee_account(company=doc.get("company"))
    if not account_head:
        return

    if shipping_rows:
        row = shipping_rows[0]
        row.charge_type = "Actual"
        row.account_head = account_head
        row.description = "Ongkos Kirim"
        row.tax_amount = shipping
        row.included_in_print_rate = 0
        if len(shipping_rows) > 1:
            kept_others = [
                r for r in existing_rows
                if (r.get("description") or "").strip().lower() != "ongkos kirim"
            ]
            doc.taxes = kept_others + [row]
    else:
        doc.append(
            "taxes",
            {
                "charge_type": "Actual",
                "account_head": account_head,
                "description": "Ongkos Kirim",
                "tax_amount": shipping,
                "included_in_print_rate": 0,
            },
        )


def validate_pos_profile_item_groups(doc):
    """Reject POS Invoice items whose Item Group is outside POS Profile > Item Groups."""
    if doc.get("is_return") or doc.docstatus == 2 or not doc.get("pos_profile"):
        return

    configured_groups = frappe.get_all(
        "POS Item Group", filters={"parent": doc.pos_profile}, pluck="item_group"
    )
    if not configured_groups:
        return

    from frappe.utils.nestedset import get_descendants_of

    allowed_groups = set(configured_groups)
    for ig in configured_groups:
        allowed_groups.update(get_descendants_of("Item Group", ig) or [])

    item_codes = list({d.item_code for d in (doc.get("items") or []) if d.get("item_code")})
    if not item_codes:
        return

    item_rows = frappe.get_all(
        "Item",
        filters={"name": ["in", item_codes]},
        fields=["name", "item_name", "item_group", "is_sales_item"],
    )
    item_meta = {r["name"]: r for r in item_rows}

    invalid = []
    for d in doc.get("items") or []:
        meta = item_meta.get(d.get("item_code"))
        if not meta:
            continue
        if not meta.get("is_sales_item") or meta.get("item_group") not in allowed_groups:
            invalid.append(
                f"{meta['name']} ({meta.get('item_name') or meta['name']} - {meta.get('item_group')})"
            )

    if invalid:
        frappe.throw(
            frappe._(
                "Item berikut tidak terdaftar pada POS Profile '{0}': {1}"
            ).format(doc.pos_profile, ", ".join(invalid)),
            frappe.ValidationError,
        )


def enforce_channel_price_list(doc, method=None):
    """Ensure POSInvoice.set_missing_values() did not reset selling_price_list back to Standard Selling."""
    if doc.get("is_return") or doc.docstatus == 2:
        return

    validate_pos_profile_item_groups(doc)

    canonical_source, target_pl = _normalize_order_source(doc.get("custom_order_source"))
    if canonical_source:
        doc.custom_order_source = canonical_source
    if target_pl and target_pl != "Standard Selling":
        if frappe.db.exists("Price List", {"name": target_pl, "enabled": 1, "selling": 1}):
            doc.selling_price_list = target_pl

    for d in doc.get("items") or []:
        plr = flt(d.get("price_list_rate"))
        disc = flt(d.get("discount_amount"))
        if plr > 0 and disc > 0 and not flt(d.get("discount_percentage")):
            d.discount_percentage = flt((disc / plr) * 100.0, 2)
