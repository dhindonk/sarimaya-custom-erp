"""Seeder data uji untuk POS Merdeka (pra-produksi).

Jalankan:  bench --site pos.sarimaya.id execute custom_erp.setup.seed_demo.run
Hapus:     custom_erp.setup.wipe_transactions.wipe  (menghapus SEMUA transaksi, bukan hanya seed)

Semua dokumen seed diberi tanda "[SEED]" (remarks / catatan) atau po_no = "SEED".
Skenario yang dicakup ada di docs/SEED_MERDEKA.md.
"""
import datetime as dt
import random

import frappe
from frappe.utils import add_days, flt, getdate, now_datetime, today

BRANCH = "POS - Merdeka"
TAG = "[SEED]"
rng = random.Random(20270102)

NOTES = ["Tanpa sambal", "Pedas level 2", "Nasi dipisah", "Bungkus rapi", "Tambah kerupuk", "Tanpa lalapan", "Extra sambal"]
CUSTOMERS = {
    "Tamu": "Dine In",
    "Walk-in Customer": "Takeaway",
    "GoFood Customer": "GoFood",
    "GrabFood Customer": "GrabFood",
    "ShopeeFood Customer": "ShopeeFood",
}
PREORDER_CUSTOMERS = [
    "PT Maju Bersama", "Bu Ratna Catering", "Yayasan Al-Hikmah", "Kantor Kelurahan Merdeka", "CV Karya Mandiri",
    "Pak Hendra", "Ibu Siti Arisan", "Rapat RT 05", "Pak Dedi Ulang Tahun", "Pengajian Al-Barkah", "PT Sinar Jaya",
    "Bu Lilis Syukuran", "Komunitas Sepeda Bogor", "Kantor Pos Bogor", "Pak RW 03", "Wedding Organizer Harmoni",
    "Arisan Dasawisma", "Ibu Tini", "Hotel Pakuan", "Toko Sembako Berkah",
]


def _set(doc, **kw):
    meta = frappe.get_meta(doc.doctype)
    for k, v in kw.items():
        if meta.has_field(k):
            doc.set(k, v)


def _log(msg):
    print("SEED", msg, flush=True)


def _ctx():
    prof = frappe.get_doc("POS Profile", BRANCH)
    return frappe._dict(prof=prof, company=prof.company, wh=prof.warehouse, d0=getdate(today()))


def _customers():
    for name, group in list(CUSTOMERS.items()) + [(n, "Individual") for n in PREORDER_CUSTOMERS]:
        if frappe.db.exists("Customer", name):
            continue
        frappe.get_doc({
            "doctype": "Customer", "customer_name": name, "customer_type": "Individual",
            "customer_group": group, "territory": "All Territories",
        }).insert(ignore_permissions=True)


def _menus():
    rows = frappe.db.sql(
        """
        SELECT i.name, i.item_name, i.item_group, ip.price_list_rate AS rate
        FROM tabItem i JOIN `tabItem Price` ip ON ip.item_code = i.name AND ip.price_list = 'Standard Selling'
        WHERE i.is_stock_item = 0 AND i.disabled = 0 AND i.item_group IN ('Menu Satuan', 'Paket Komplit', 'Paket WOW')
          AND ip.price_list_rate > 0
        ORDER BY i.name
        """,
        as_dict=True,
    )
    for r in rows:
        r["w"] = {"Paket Komplit": 5, "Menu Satuan": 3, "Paket WOW": 2}[r["item_group"]] * rng.uniform(0.4, 1.6)
    return rows


def _bahan_baku():
    return frappe.db.sql_list("SELECT name FROM tabItem WHERE item_group='Bahan Baku' AND disabled=0 AND is_stock_item=1 ORDER BY name")


# ---------------------------------------------------------------- stok
def _receipt(ctx, date, items, remarks, time="07:00:00"):
    se = frappe.get_doc({
        "doctype": "Stock Entry", "purpose": "Material Receipt", "stock_entry_type": "Material Receipt",
        "company": ctx.company, "set_posting_time": 1, "posting_date": str(date), "posting_time": time,
        "remarks": remarks,
        "items": [{"item_code": c, "qty": q, "t_warehouse": ctx.wh, "allow_zero_valuation_rate": 1} for c, q in items.items()],
    })
    se.flags.ignore_permissions = True
    se.insert()
    se.submit()


def _stock(ctx, bb):
    start = add_days(ctx.d0, -32)
    _receipt(ctx, start, {c: 800 for c in bb}, f"{TAG} Stok awal cabang")
    for off in (-20, -12):
        _receipt(ctx, add_days(ctx.d0, off), {c: rng.choice([30, 40, 60]) for c in rng.sample(bb, 25)}, f"{TAG} Kirim mingguan")
    for off in range(-8, 0):
        _receipt(ctx, add_days(ctx.d0, off), {c: rng.choice([10, 15, 20, 30, 40]) for c in rng.sample(bb, rng.randint(12, 20))}, f"{TAG} Kirim harian")
    # Kirim hari ini: satu entry dengan keterangan yang dipakai dashboard owner (bisa diedit dari halaman Bahan Baku)
    remarks = f"Isian Stok Kirim dari dashboard owner · {ctx.wh}"
    _receipt(ctx, ctx.d0, {c: rng.choice([10, 20, 30]) for c in rng.sample(bb, 18)}, remarks, time="06:30:00")


def _real_stock(ctx, bb):
    from custom_erp.api.owner import save_branch_daily_stock

    notes = ["Stok cukup", "Perlu tambah besok", "Sebagian layu", "Kemasan sobek", "Hitung ulang", "Dikirim ke cabang lain"]
    for off in range(-8, 1):
        day = add_days(ctx.d0, off)
        items = bb if off < 0 else rng.sample(bb, 14)  # hari ini baru sebagian yang dihitung kasir
        entries = []
        for i, c in enumerate(items):
            norm = c.split("-", 1)[1] if c.startswith("BB-") else c
            e = {"item_code": norm, "real_stock": rng.randint(15, 90)}
            if rng.random() < 0.15:
                e["damaged_qty"] = rng.randint(1, 3)
            if rng.random() < 0.12:
                e["wasted_qty"] = rng.randint(1, 2)
            if rng.random() < 0.2:
                e["notes"] = rng.choice(notes)
            if off == 0 and i % 5 == 4:
                e["real_stock"] = ""  # belum dihitung
            entries.append(e)
        save_branch_daily_stock(pos_profile=BRANCH, posting_date=str(day), entries=entries)


# ---------------------------------------------------------------- POS
def _opening(ctx, at, amount, start=None):
    """`start`: ERPNext hanya menerima POS Invoice bila period_start_date = hari ini, jadi untuk pengisian
    data lama kas dibuka 'hari ini' dulu, lalu diubah ke jam buka sebenarnya sebelum ditutup."""
    user = "m-kasir@sarimaya.id"
    doc = frappe.get_doc({
        "doctype": "POS Opening Entry", "pos_profile": BRANCH, "company": ctx.company, "user": user,
        "period_start_date": start or at, "posting_date": str(getdate(at)),
        "balance_details": [{"mode_of_payment": "Cash", "opening_amount": amount}],
    })
    doc.flags.ignore_permissions = True
    doc.insert()
    doc.submit()
    # kasir pemilik shift: ERPNext mengisi user/owner dengan user sesi, padahal penutupan kas mencocokkan keduanya
    frappe.db.sql("UPDATE `tabPOS Opening Entry` SET creation=%s, `user`=%s, owner=%s WHERE name=%s", (at, user, user, doc.name))
    return frappe.get_doc("POS Opening Entry", doc.name)


def _pos_invoice(ctx, menus, date, time, source, draft=False):
    weights = [m["w"] for m in menus]
    lines = {}
    for m in rng.choices(menus, weights=weights, k=rng.choices([1, 2, 3, 4], [4, 4, 2, 1])[0]):
        lines[m["name"]] = lines.get(m["name"], 0) + rng.choices([1, 2, 3], [7, 2, 1])[0]
    cust = {"Dine In": "Tamu", "Takeaway": "Walk-in Customer"}.get(source, f"{source} Customer")
    doc = frappe.new_doc("POS Invoice")
    doc.update({
        "pos_profile": BRANCH, "company": ctx.company, "customer": cust, "posting_date": str(date),
        "posting_time": time, "set_posting_time": 1, "custom_order_source": source, "remarks": f"{TAG} {source}",
    })
    doc.set_missing_values()
    if source == "Dine In":
        _set(doc, custom_table_no=str(rng.randint(1, 12)))
    elif source in ("GoFood", "GrabFood", "ShopeeFood"):
        _set(doc, custom_number_platform=f"{source[:2].upper()}-{rng.randint(10000, 99999)}")
    if rng.random() < 0.2:
        _set(doc, custom_order_note=rng.choice(NOTES))
    if source == "Takeaway" and rng.random() < 0.15:
        _set(doc, custom_shipping_fee=rng.choice([5000, 10000]))
    for code, qty in lines.items():
        doc.append("items", {"item_code": code, "qty": qty})
    from custom_erp.setup.pos_hooks import sync_channel_price_list_and_override

    sync_channel_price_list_and_override(doc)  # isi harga sesuai price list channel (sama dengan saat validate)
    if rng.random() < 0.08 and doc.items:  # harga diturunkan kasir (override)
        doc.items[0].rate = max(1000, flt(doc.items[0].rate) - 2000)
    if rng.random() < 0.07 and flt(doc.total) > 30000:
        doc.apply_discount_on = "Grand Total"
        doc.discount_amount = rng.choice([2000, 3000, 5000])
    doc.calculate_taxes_and_totals()
    total = flt(doc.grand_total)
    if source in ("GoFood", "GrabFood", "ShopeeFood"):
        mode = source
    else:
        mode = rng.choices(["Cash", "QRIS", "BCA", "BSI"], [50, 35, 10, 5])[0]
    for p in doc.payments:
        p.amount = 0
    row = next(p for p in doc.payments if p.mode_of_payment == mode)
    if mode == "Cash" and rng.random() < 0.6:
        row.amount = -(-total // 50000) * 50000  # bayar pecahan, ada kembalian
        doc.account_for_change_amount = doc.account_for_change_amount or frappe.db.get_value("Mode of Payment Account", {"parent": "Cash"}, "default_account")
    else:
        row.amount = total
    doc.flags.ignore_permissions = True
    doc.insert()
    if not draft:
        doc.submit()
    return doc


def _day_counts(ctx):
    out = {}
    for off in range(-32, 1):
        d = add_days(ctx.d0, off)
        wd = d.weekday()
        base = 8 + (5 if wd >= 4 else 0) + int((off + 32) / 8)
        out[d] = max(5, base + rng.randint(-2, 3))
    return out


def _pos_invoices(ctx, menus, until):
    """Buat semua invoice sampai tanggal `until` (inklusif) yang belum dibuat. Dine In 25%, Takeaway 15%, ojol 20% masing-masing."""
    counts = _day_counts(ctx)
    now_h = now_datetime().hour
    made = []
    for d, n in counts.items():
        if d > until or frappe.db.exists("POS Invoice", {"posting_date": d, "remarks": ["like", f"{TAG}%"]}):
            continue
        _log(f"hari {d}: opening={frappe.db.sql('select status from `tabPOS Opening Entry` where pos_profile=%s', BRANCH)}")
        hours = sorted(rng.choices(range(9, 22), weights=[2, 3, 6, 9, 6, 3, 2, 3, 5, 8, 6, 3, 1], k=n))
        if d == ctx.d0:
            hours = [min(h, max(now_h - 1, 9)) for h in hours]
        for h in hours:
            src = rng.choices(["Dine In", "Takeaway", "GoFood", "GrabFood", "ShopeeFood"], [25, 15, 20, 20, 20])[0]
            t = f"{h:02d}:{rng.randint(0, 59):02d}:{rng.randint(0, 59):02d}"
            frappe.db.savepoint("inv")
            try:
                made.append(_pos_invoice(ctx, menus, d, t, src))
            except Exception as e:  # satu invoice gagal tidak boleh menghentikan seluruh seed
                frappe.db.rollback(save_point="inv")
                _log(f"skip invoice {d} {src}: {str(e)[:140]}")
        frappe.db.commit()
    return made


def _returns(ctx, invoices):
    """Retur penuh atas 5 invoice tunai Dine In/Takeaway tanpa diskon (tanggal sama, malam hari)."""
    from erpnext.controllers.sales_and_purchase_return import make_return_doc

    docs = [frappe.get_doc("POS Invoice", n) for n in rng.sample(invoices, min(60, len(invoices)))]
    picks = [
        i for i in docs
        if i.custom_order_source in ("Dine In", "Takeaway") and not flt(i.discount_amount)
        and not flt(i.get("custom_shipping_fee")) and getdate(i.posting_date) < ctx.d0
        and any(p.mode_of_payment == "Cash" and flt(p.amount) > 0 for p in i.payments) and not flt(i.change_amount)
    ]
    made = 0
    for inv in picks:
        if made >= 5:
            break
        frappe.db.savepoint("ret")
        try:
            r = make_return_doc("POS Invoice", inv.name)
            r.posting_date, r.set_posting_time = inv.posting_date, 1
            r.posting_time = f"{min(23, int(str(inv.posting_time)[:2]) + 1):02d}:{str(inv.posting_time)[3:5]}:00"
            r.remarks = f"{TAG} Retur"
            r.calculate_taxes_and_totals()
            r.set("payments", [])
            r.append("payments", {
                "mode_of_payment": "Cash", "amount": r.grand_total,
                "account": frappe.db.get_value("Mode of Payment Account", {"parent": "Cash", "company": ctx.company}, "default_account"),
            })
            r.flags.ignore_permissions = True
            r.insert()
            r.submit()
            made += 1
        except Exception as e:
            frappe.db.rollback(save_point="ret")
            _log(f"skip retur {inv.name}: {str(e)[:140]}")
    _log(f"{made} retur")


def _drafts(ctx, menus):
    for _ in range(3):
        _pos_invoice(ctx, menus, ctx.d0, "13:00:00", "Dine In", draft=True)


# ---------------------------------------------------------------- pre-order & tagihan
def _rate(code):
    from custom_erp.setup.pos_hooks import _get_official_item_price

    return _get_official_item_price(code, "Standard Selling")


def _so(ctx, customer, trans_off, deliv_off, items, time=None, note=None, submit=True):
    so = frappe.new_doc("Sales Order")
    so.update({
        "customer": customer, "company": ctx.company, "order_type": "Sales", "po_no": f"SEED-{frappe.generate_hash(length=6)}",
        "transaction_date": str(add_days(ctx.d0, trans_off)), "delivery_date": str(add_days(ctx.d0, deliv_off)),
        "set_warehouse": ctx.wh, "selling_price_list": "Standard Selling",
    })
    _set(so, custom_delivery_time=time, custom_order_note=note)
    for code, qty in items.items():
        so.append("items", {"item_code": code, "qty": qty, "rate": _rate(code), "price_list_rate": _rate(code),
                            "delivery_date": so.delivery_date, "warehouse": ctx.wh})
    so.set_missing_values()
    for it in so.items:
        it.rate = it.price_list_rate = _rate(it.item_code)
    so.calculate_taxes_and_totals()
    so.flags.ignore_permissions = True
    so.insert()
    if submit:
        so.submit()
    return so


def _pay(ref_doctype, ref_name, amount, date, mode="Cash"):
    from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry

    pe = get_payment_entry(ref_doctype, ref_name, party_amount=amount)
    pe.posting_date = str(date)
    pe.mode_of_payment = mode
    pe.reference_no = f"SEED-{ref_name}"
    pe.reference_date = str(date)
    pe.remarks = f"{TAG} {mode}"
    pe.flags.ignore_permissions = True
    pe.insert()
    pe.submit()
    return pe


def _bill(ctx, so, date, due_off):
    from erpnext.selling.doctype.sales_order.sales_order import make_sales_invoice

    si = make_sales_invoice(so.name)
    si.posting_date, si.set_posting_time = str(date), 1
    si.due_date = str(add_days(ctx.d0, due_off))
    si.update_stock = 0
    si.remarks = f"{TAG} Tagihan Pre-Order"
    _set(si, custom_order_source="Takeaway")
    for it in si.items:
        it.warehouse = ctx.wh
    si.flags.ignore_permissions = True
    si.insert()
    si.submit()
    return si


def _preorders(ctx, menus):
    by = {m["name"]: m for m in menus}
    paket = [m["name"] for m in menus if m["item_group"] == "Paket Komplit"]
    satuan = [m["name"] for m in menus if m["item_group"] == "Menu Satuan"]
    pepes = next((m["name"] for m in menus if "pepes ikan" in (m["item_name"] or "").lower()), paket[0])

    def basket(n, with_pepes=False):
        it = {c: rng.choice([10, 15, 20, 25, 30]) for c in rng.sample(paket, min(n, len(paket)))}
        it.update({c: rng.choice([10, 20, 40]) for c in rng.sample(satuan, 2)})
        if with_pepes:
            it[pepes] = rng.choice([15, 25])
        return it

    C = PREORDER_CUSTOMERS
    # ---- sudah ditagihkan (riwayat Sales Invoice)
    so = _so(ctx, C[0], -21, -18, basket(3), "10:00:00"); si = _bill(ctx, so, add_days(ctx.d0, -18), -4); _pay("Sales Invoice", si.name, si.grand_total, add_days(ctx.d0, -17), "BSI")
    so = _so(ctx, C[1], -16, -13, basket(2), "11:00:00"); _pay("Sales Order", so.name, flt(so.grand_total) * 0.5, add_days(ctx.d0, -15), "Cash"); si = _bill(ctx, so, add_days(ctx.d0, -13), -2); _pay("Sales Invoice", si.name, flt(si.outstanding_amount) * 0.5, add_days(ctx.d0, -10), "BSI")
    so = _so(ctx, C[2], -12, -10, basket(3), "12:00:00"); _bill(ctx, so, add_days(ctx.d0, -10), -5)  # belum bayar, lewat jatuh tempo
    so = _so(ctx, C[3], -8, -6, basket(2), "09:00:00"); si = _bill(ctx, so, add_days(ctx.d0, -6), 7); _pay("Sales Invoice", si.name, si.outstanding_amount, add_days(ctx.d0, -5), "Cash")
    so = _so(ctx, C[4], -5, -3, basket(3), "13:00:00"); si = _bill(ctx, so, add_days(ctx.d0, -3), 3); _pay("Sales Invoice", si.name, flt(si.outstanding_amount) * 0.3, add_days(ctx.d0, -2), "BCA")
    # ---- lunas di muka, belum ditagihkan (sudah dikirim)
    so = _so(ctx, C[5], -3, -1, basket(2), "11:30:00"); _pay("Sales Order", so.name, so.grand_total, add_days(ctx.d0, -3), "BSI")
    # ---- hari ini dan ke depan
    so = _so(ctx, C[6], -2, 0, basket(2, True), "11:00:00", "Antar ke rumah"); _pay("Sales Order", so.name, flt(so.grand_total) * 0.5, add_days(ctx.d0, -1), "Cash")
    _so(ctx, C[7], -1, 0, basket(2), "12:30:00")
    so = _so(ctx, C[8], -1, 1, basket(3), "10:00:00", "Ulang tahun anak"); _pay("Sales Order", so.name, flt(so.grand_total) * 0.3, ctx.d0, "BSI")
    so = _so(ctx, C[9], -1, 2, basket(3, True), "08:00:00", "Pengajian"); _pay("Sales Order", so.name, so.grand_total, ctx.d0, "BSI")
    _so(ctx, C[10], 0, 2, basket(2), "12:00:00")
    so = _so(ctx, C[11], 0, 3, basket(3), "11:00:00", "Syukuran"); _pay("Sales Order", so.name, flt(so.grand_total) * 0.5, ctx.d0, "Cash")
    _so(ctx, C[12], 0, 4, basket(2), "09:30:00")
    so = _so(ctx, C[13], 0, 5, basket(3), "12:00:00"); _pay("Sales Order", so.name, flt(so.grand_total) * 0.25, ctx.d0, "BSI")
    _so(ctx, C[14], 0, 6, basket(2), "10:30:00")
    so = _so(ctx, C[15], 0, 7, {**basket(4), **{c: 60 for c in satuan[:3]}}, "11:00:00", "Resepsi pernikahan"); _pay("Sales Order", so.name, flt(so.grand_total) * 0.4, ctx.d0, "BSI")
    so = _so(ctx, C[16], 0, 8, basket(2), "12:00:00"); _pay("Sales Order", so.name, so.grand_total, ctx.d0, "Cash")
    _so(ctx, C[17], 0, 1, basket(2), "10:00:00", submit=False)   # draft
    _so(ctx, C[17], 0, 4, basket(1), "10:00:00", submit=False)   # draft
    # ---- tagihan langsung tanpa Pre-Order
    from erpnext.accounts.doctype.sales_invoice.sales_invoice import SalesInvoice  # noqa: F401
    for cust, off, pay_pct in ((C[18], -14, 0.5), (C[19], -9, 0)):
        si = frappe.new_doc("Sales Invoice")
        si.update({
            "customer": cust, "company": ctx.company, "posting_date": str(add_days(ctx.d0, off)), "set_posting_time": 1,
            "due_date": str(add_days(ctx.d0, off + 7)), "update_stock": 0, "remarks": f"{TAG} Tagihan langsung",
            "selling_price_list": "Standard Selling", "set_warehouse": ctx.wh,
        })
        _set(si, custom_order_source="Takeaway")
        for code, qty in basket(2).items():
            si.append("items", {"item_code": code, "qty": qty, "rate": _rate(code), "warehouse": ctx.wh})
        si.set_missing_values()
        for it in si.items:
            it.rate = _rate(it.item_code)
        si.calculate_taxes_and_totals()
        si.flags.ignore_permissions = True
        si.insert()
        si.submit()
        if pay_pct:
            _pay("Sales Invoice", si.name, flt(si.grand_total) * pay_pct, add_days(ctx.d0, off + 2), "BSI")
    frappe.db.commit()


# ---------------------------------------------------------------- kas
def _cash_balance(upto_date):
    from custom_erp.api.cash_ledger import branch_cash_mutations

    m = branch_cash_mutations(branch_filter=BRANCH, from_date=str(add_days(upto_date, -60)), to_date=str(upto_date), cash_only=1)
    return flt(m["closing_cash_balance"])


def _mutation(kind, amount, date, time, via, notes, verify=True, user="m-kasir@sarimaya.id"):
    from custom_erp.api.cash_ledger import create_cash_mutation, verify_cash_mutation

    frappe.set_user(user)
    res = create_cash_mutation(pos_profile=BRANCH, mutation_type=kind, amount=amount, via_account=via, notes=f"{TAG} {notes}", posting_date=str(date), posting_time=time)
    frappe.set_user("Administrator")
    name = res.get("name") if isinstance(res, dict) else res
    if verify:
        verify_cash_mutation(name)
    return name


def _cash_mutations(ctx):
    d = ctx.d0
    _mutation("Modal Awal / Tambah Kas", 500000, add_days(d, -32), "06:30:00", "Tunai", "Modal awal laci")
    for off, note in ((-26, "Setor mingguan"), (-19, "Setor mingguan"), (-12, "Setor mingguan"), (-5, "Setor mingguan")):
        bal = _cash_balance(add_days(d, off))
        _mutation("Setor ke Owner / Bank", max(100000, int((bal - 500000) // 10000 * 10000)), add_days(d, off), "21:45:00", "BSI", note)
    _mutation("Pengeluaran Kas", 85000, add_days(d, -15), "15:10:00", "Tunai", "Beli gas LPG")
    _mutation("Pengeluaran Kas", 40000, add_days(d, -9), "11:20:00", "Tunai", "Beli plastik dan tisu")
    _mutation("Penyesuaian (-)", 12000, add_days(d, -7), "22:10:00", "", "Koreksi selisih kas")
    _mutation("Penyesuaian (+)", 5000, add_days(d, -3), "22:10:00", "", "Koreksi selisih kas")
    # saldo sebelum buka kas kemarin dipaskan ke Rp500.000 lewat setor terakhir
    yday = add_days(d, -1)
    bal = _cash_balance(add_days(yday, -1))
    if bal > 500000:
        _mutation("Setor ke Owner / Bank", int(bal - 500000), add_days(yday, -1), "22:00:00", "BSI", "Setor akhir bulan")
    frappe.db.commit()


def _cash_pending(ctx):
    d = ctx.d0
    _mutation("Setor ke Owner / Bank", 300000, d, "10:00:00", "BSI", "Setor siang (menunggu verifikasi)", verify=False)
    _mutation("Pengeluaran Kas", 55000, d, "11:00:00", "Tunai", "Beli es batu (menunggu verifikasi)", verify=False)
    frappe.db.commit()


def _close_yesterday(ctx, opening):
    from erpnext.accounts.doctype.pos_closing_entry.pos_closing_entry import make_closing_entry_from_opening

    frappe.db.set_value("POS Opening Entry", opening.name, "period_start_date", f"{add_days(ctx.d0, -1)} 07:00:00")
    frappe.db.sql("UPDATE `tabPOS Invoice` SET owner=%s WHERE remarks LIKE %s", ("m-kasir@sarimaya.id", f"{TAG}%"))
    opening = frappe.get_doc("POS Opening Entry", opening.name)
    # builder memakai waktu sekarang sebagai akhir periode; kas kemarin harus berakhir 22:30
    real = frappe.utils.get_datetime
    end = f"{add_days(ctx.d0, -1)} 22:30:00"
    frappe.utils.get_datetime = lambda *a, **k: real(end) if not a and not k else real(*a, **k)
    try:
        c = make_closing_entry_from_opening(opening)
    finally:
        frappe.utils.get_datetime = real
    c.period_end_date = end
    c.posting_date = str(add_days(ctx.d0, -1))
    for row in c.payment_reconciliation:
        if row.mode_of_payment == "Cash":
            row.opening_amount = 500000
            row.expected_amount = flt(row.expected_amount) + 500000
            row.closing_amount = flt(row.expected_amount) - 12500  # kasir kurang Rp12.500
    c.flags.ignore_permissions = True
    c.insert()
    c.submit()
    frappe.db.commit()


# ---------------------------------------------------------------- orkestrasi
def run(force=0, resume=0):
    """resume=1: lanjutkan seed yang terputus (stok, customer, dan kas kemarin sudah ada)."""
    frappe.set_user("Administrator")
    ctx = _ctx()
    if frappe.db.count("POS Invoice", {"pos_profile": BRANCH}) and not (int(force) or int(resume)):
        frappe.throw("POS Merdeka sudah punya POS Invoice. Bersihkan dulu (wipe_transactions) atau jalankan dengan force=1.")
    menus = _menus()
    bb = _bahan_baku()
    yday = add_days(ctx.d0, -1)
    if int(resume):
        opening = frappe.get_doc("POS Opening Entry", {"pos_profile": BRANCH, "status": "Open"})
    else:
        _log("customers"); _customers(); frappe.db.commit()
        _log("stock"); _stock(ctx, bb); frappe.db.commit()
        _log("opening kemarin")
        opening = _opening(ctx, f"{yday} 07:00:00", 500000, start=f"{ctx.d0} 00:01:00")
        frappe.db.commit()
    _log("pos invoices s/d kemarin")
    made = _pos_invoices(ctx, menus, yday)
    _log(f"{len(made)} invoice"); _returns(ctx, frappe.get_all("POS Invoice", filters={"pos_profile": BRANCH, "docstatus": 1, "is_return": 0}, pluck="name")); frappe.db.commit()
    _log("pre-order & tagihan"); _preorders(ctx, menus)
    _log("mutasi kas"); _cash_mutations(ctx)
    _log("tutup kas kemarin (konsolidasi)"); _close_yesterday(ctx, opening)
    _log("opening hari ini")
    _opening(ctx, f"{ctx.d0} 06:45:00", 500000); frappe.db.commit()
    _log("pos invoices hari ini"); _pos_invoices(ctx, menus, ctx.d0); _drafts(ctx, menus); frappe.db.commit()
    _log("mutasi kas pending"); _cash_pending(ctx)
    _log("stok riil"); _real_stock(ctx, bb); frappe.db.commit()
    _log("selesai")
