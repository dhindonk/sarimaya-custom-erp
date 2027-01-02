"""Hapus SEMUA data transaksi (POS Invoice, Sales Order/Invoice, Payment, stok, kas, log) dan reset nomor urut.
Master (Item, Price, Account, POS Profile, User, Custom Field, ...) tidak disentuh.

Dry-run (hanya hitung):  bench --site <site> execute custom_erp.setup.wipe_transactions.wipe
Eksekusi:                bench --site <site> execute custom_erp.setup.wipe_transactions.wipe --kwargs '{"confirm": 1}'
WAJIB backup dulu: bench --site <site> backup --with-files
"""
import frappe


def wipe(confirm=0):
    DRY = not int(confirm)
    ROOTS = ['POS Invoice','POS Opening Entry','POS Closing Entry','Sales Invoice','Sales Order','Payment Entry',
             'Stock Entry','POS QR Order','Branch Daily Stock','POS Invoice Merge Log','Delivery Note','Journal Entry',
             'Stock Reconciliation','Serial and Batch Bundle','Stock Reservation Entry','Repost Item Valuation',
             'Unreconcile Payment','Branch Cash Mutation']
    LEDGERS = ['GL Entry','Payment Ledger Entry','Stock Ledger Entry','Bin']
    KEEP_CUST = {'Tamu','Walk-in Customer'}
    def children(dt, seen=None):
        seen = seen or set(); out = []
        for f in frappe.get_meta(dt).get_table_fields():
            if f.options not in seen:
                seen.add(f.options); out.append(f.options); out += children(f.options, seen)
        return out
    plan = []  # (label, sql, params)
    alldt = []
    for dt in ROOTS:
        if not frappe.db.exists('DocType', dt): continue
        alldt.append(dt)
        for ch in children(dt):
            plan.append((f'{ch} (anak {dt})', f"DELETE FROM `tab{ch}` WHERE parenttype=%s", (dt,)))
        plan.append((dt, f"DELETE FROM `tab{dt}`", ()))
    for dt in LEDGERS:
        plan.append((dt, f"DELETE FROM `tab{dt}`", ()))
    ph = ','.join(['%s']*len(alldt+LEDGERS))
    names = tuple(alldt+LEDGERS)
    plan += [
     ('Version', f"DELETE FROM `tabVersion` WHERE ref_doctype IN ({ph})", names),
     ('Comment', f"DELETE FROM `tabComment` WHERE reference_doctype IN ({ph})", names),
     ('Activity Log', f"DELETE FROM `tabActivity Log` WHERE reference_doctype IN ({ph})", names),
     ('Error Log', "DELETE FROM `tabError Log`", ()),
     ('DocShare', f"DELETE FROM `tabDocShare` WHERE share_doctype IN ({ph})", names),
     ('Notification Log', f"DELETE FROM `tabNotification Log` WHERE document_type IN ({ph})", names),
     ('Deleted Document', f"DELETE FROM `tabDeleted Document` WHERE deleted_doctype IN ({ph})", names),
     ('View Log', f"DELETE FROM `tabView Log` WHERE reference_doctype IN ({ph})", names),
    ]
    cust_del = [c for c in frappe.get_all('Customer', pluck='name') if c not in KEEP_CUST]
    files = frappe.get_all('File', filters={'attached_to_doctype': ['in', alldt]}, pluck='name')
    contacts = []
    if cust_del:
        contacts = frappe.db.sql_list("select parent from `tabDynamic Link` where parenttype='Contact' and link_doctype='Customer' and link_name in %s", (tuple(cust_del),))
        addrs = frappe.db.sql_list("select parent from `tabDynamic Link` where parenttype='Address' and link_doctype='Customer' and link_name in %s", (tuple(cust_del),))
    else: addrs = []
    print('W0 mode', 'DRY' if DRY else 'EXECUTE')
    for label, sql, p in plan:
        t = sql.split('`')[1]
        where = sql.split(' WHERE ',1)[1] if ' WHERE ' in sql else ''
        n = frappe.db.sql(f"SELECT COUNT(*) FROM `{t}`" + (f" WHERE {where}" if where else ''), p)[0][0]
        print('W1', label, n)
    print('W2 customers to delete', cust_del, 'contacts', contacts, 'addresses', addrs, 'files', len(files))
    print('W3 series', frappe.db.sql("select name,current from tabSeries where name like 'ACC-PSINV-%%' or name like 'ACC-SINV-%%' or name like 'SAL-ORD-%%' or name like 'MAT-STE-%%' or name like 'POS-OPE-%%' or name like 'POS-CLO-%%' or name like 'ACC-PAY-%%' or name like 'POS-QR%%' or name like 'QR-%%'"))
    print('W4 qr autoname', frappe.get_meta('POS QR Order').autoname, frappe.get_meta('Branch Daily Stock').autoname)
    if not DRY:
        for label, sql, p in plan:
            frappe.db.sql(sql, p)
        for f in files: frappe.delete_doc('File', f, force=True, ignore_permissions=True)
        for c in contacts: frappe.delete_doc('Contact', c, force=True, ignore_permissions=True)
        for a in addrs: frappe.delete_doc('Address', a, force=True, ignore_permissions=True)
        for c in cust_del: frappe.delete_doc('Customer', c, force=True, ignore_permissions=True)
        frappe.db.sql("UPDATE tabSeries SET current=0 WHERE name LIKE 'ACC-PSINV-%%' OR name LIKE 'ACC-SINV-%%' OR name LIKE 'SAL-ORD-%%' OR name LIKE 'MAT-STE-%%' OR name LIKE 'POS-OPE-%%' OR name LIKE 'POS-CLO-%%' OR name LIKE 'ACC-PAY-%%' OR name LIKE 'QR-ORD-%%'")
        frappe.db.commit()
        print('W9 committed')
