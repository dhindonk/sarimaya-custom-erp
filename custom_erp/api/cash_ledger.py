import datetime

import frappe

POSITIVE_MUTATIONS = {"Modal Awal / Tambah Kas", "Penyesuaian (+)"}
NEGATIVE_MUTATIONS = {"Setor ke Owner / Bank", "Pengeluaran Kas", "Penyesuaian (-)"}
ADJUSTMENT_MUTATIONS = {"Penyesuaian (+)", "Penyesuaian (-)"}


def _is_owner_or_admin(user=None):
    user = user or frappe.session.user
    if user == "Administrator":
        return True
    roles = set(frappe.get_roles(user))
    if "System Manager" in roles or "Accounts Manager" in roles:
        return True
    rp = frappe.db.get_value("User", user, "role_profile_name")
    return rp in ("Owner", "Administrator")


def _get_allowed_profiles(user=None):
    user = user or frappe.session.user
    if _is_owner_or_admin(user):
        return frappe.get_all(
            "POS Profile", filters={"disabled": 0}, fields=["name", "warehouse"], order_by="name asc"
        )
    return frappe.db.sql(
        """
        SELECT pf.name, pf.warehouse
        FROM `tabPOS Profile User` pfu
        INNER JOIN `tabPOS Profile` pf ON pf.name = pfu.parent
        WHERE pfu.user = %s AND pf.disabled = 0
        ORDER BY pfu.`default` DESC, pf.name ASC
        """,
        (user,),
        as_dict=True,
    )


def _assert_branch_access(pos_profile):
    if frappe.session.user == "Guest":
        frappe.throw("Authentication required.", frappe.PermissionError)
    if _is_owner_or_admin():
        return
    allowed = {p["name"] for p in _get_allowed_profiles()}
    if pos_profile not in allowed:
        frappe.throw("Anda tidak memiliki akses untuk cabang ini.", frappe.PermissionError)


def _resolve_date_range(filter_type=None, from_date=None, to_date=None):
    today = frappe.utils.today()
    today_dt = frappe.utils.getdate(today)

    if filter_type == "range" and from_date and to_date:
        return str(from_date), str(to_date)
    if from_date and to_date and not filter_type:
        return str(from_date), str(to_date)
    if filter_type == "daily":
        return today, today
    if filter_type == "yesterday":
        y = frappe.utils.add_days(today, -1)
        return str(y), str(y)
    if filter_type == "tanggal1_15":
        return str(today_dt.replace(day=1)), str(today_dt.replace(day=15))
    if filter_type == "tanggal16_end":
        return str(today_dt.replace(day=16)), str(frappe.utils.get_last_day(today_dt))
    if filter_type == "yearly":
        return f"{today[:4]}-01-01", f"{today[:4]}-12-31"
    if filter_type == "monthly":
        return str(frappe.utils.get_first_day(today_dt)), str(frappe.utils.get_last_day(today_dt))

    return str(frappe.utils.get_first_day(today_dt)), today


def _ts(d, t=None):
    """Combine a date and a time (timedelta / time / 'H:M:S' string / None) into a datetime."""
    base = datetime.datetime.combine(frappe.utils.getdate(d), datetime.time())
    if isinstance(t, datetime.timedelta):
        secs = int(t.total_seconds())
    elif isinstance(t, datetime.time):
        secs = t.hour * 3600 + t.minute * 60 + t.second
    elif t:
        parts = str(t).split(".")[0].split(":") + ["0", "0"]
        secs = int(parts[0]) * 3600 + int(parts[1]) * 60 + int(float(parts[2]))
    else:
        secs = 0
    return base + datetime.timedelta(seconds=secs)


def _rp(n):
    return "Rp " + f"{n:,.0f}".replace(",", ".")


def _event(ts, profile, kind, ref_doctype, ref_name, jenis, payment_method="", cin=0.0, cout=0.0,
           notes="", docstatus=1, status="Verified", created_by="", verified_by="", proof=""):
    return {
        "ts": ts, "kind": kind, "pos_profile": profile, "ref_doctype": ref_doctype, "ref_name": ref_name,
        "jenis": jenis, "payment_method": payment_method, "cash_in": float(cin or 0), "cash_out": float(cout or 0),
        "notes": notes or "", "docstatus": docstatus, "verification_status": status,
        "created_by": created_by or "", "verified_by": verified_by or "", "proof_image": proof or "",
    }


def _build_events(profiles):
    """All raw cash events (whole history) for the given POS Profiles, sorted chronologically."""
    if not profiles:
        return []
    ph = ", ".join(["%s"] * len(profiles))
    ev = []

    for r in frappe.db.sql(
        f"""
        SELECT pi.posting_date, pi.posting_time, pi.pos_profile, pi.name, pi.owner,
               IFNULL(NULLIF(pi.custom_order_source, ''), 'Dine In') AS jenis,
               IFNULL(NULLIF(pi.customer_name, ''), pi.customer) AS cust,
               sip.mode_of_payment, sip.amount, IFNULL(pi.change_amount, 0) AS change_amount
        FROM `tabSales Invoice Payment` sip
        INNER JOIN `tabPOS Invoice` pi ON pi.name = sip.parent
        WHERE pi.docstatus = 1 AND pi.pos_profile IN ({ph})
        """,
        profiles,
        as_dict=True,
    ):
        is_cash = r.mode_of_payment == "Cash"
        amt = float(r.amount or 0) - (float(r.change_amount) if is_cash else 0)
        ev.append(_event(_ts(r.posting_date, r.posting_time), r.pos_profile, "pos" if is_cash else "info",
                         "POS Invoice", r.name, r.jenis, r.mode_of_payment, cin=amt,
                         notes=f"{r.cust} ({r.name})", created_by=r.owner))

    for r in frappe.db.sql(
        f"""
        SELECT posting_date, posting_time, pos_profile, name, mutation_type, amount, via_account, notes,
               docstatus, verification_status, owner, verified_by, proof_image
        FROM `tabBranch Cash Mutation`
        WHERE docstatus IN (0, 1) AND pos_profile IN ({ph})
        """,
        profiles,
        as_dict=True,
    ):
        amt = float(r.amount or 0)
        pos = r.mutation_type in POSITIVE_MUTATIONS
        ev.append(_event(_ts(r.posting_date, r.posting_time), r.pos_profile, "mut", "Branch Cash Mutation",
                         r.name, r.mutation_type, r.via_account or "", cin=amt if pos else 0,
                         cout=0 if pos else amt, notes=r.notes, docstatus=int(r.docstatus),
                         status="Verified" if r.docstatus == 1 else (r.verification_status or "Pending"),
                         created_by=r.owner, verified_by=r.verified_by, proof=r.proof_image))

    for r in frappe.db.sql(
        f"""
        SELECT poe.name, poe.pos_profile, poe.creation, poe.owner, SUM(poed.opening_amount) AS amt
        FROM `tabPOS Opening Entry` poe
        INNER JOIN `tabPOS Opening Entry Detail` poed ON poed.parent = poe.name AND poed.mode_of_payment = 'Cash'
        WHERE poe.docstatus = 1 AND poe.pos_profile IN ({ph})
        GROUP BY poe.name, poe.pos_profile, poe.creation, poe.owner
        """,
        profiles,
        as_dict=True,
    ):
        e = _event(frappe.utils.get_datetime(r.creation), r.pos_profile, "open", "POS Opening Entry", r.name,
                   "Buka Kas (POS Opening)", "Cash", created_by=r.owner)
        e["set_to"] = float(r.amt or 0)
        ev.append(e)

    for r in frappe.db.sql(
        f"""
        SELECT pce.name, pce.pos_profile, pce.creation, pce.period_end_date, pce.owner,
               SUM(d.closing_amount) AS amt
        FROM `tabPOS Closing Entry` pce
        INNER JOIN `tabPOS Closing Entry Detail` d ON d.parent = pce.name AND d.mode_of_payment = 'Cash'
        WHERE pce.docstatus = 1 AND pce.pos_profile IN ({ph})
        GROUP BY pce.name, pce.pos_profile, pce.creation, pce.period_end_date, pce.owner
        """,
        profiles,
        as_dict=True,
    ):
        e = _event(frappe.utils.get_datetime(r.period_end_date or r.creation), r.pos_profile, "close",
                   "POS Closing Entry", r.name, "Tutup Kas (POS Closing)", "Cash", created_by=r.owner)
        e["set_to"] = float(r.amt or 0)
        ev.append(e)

    # Payment Entry (Cash, Receive): branch from referenced Sales Order / Sales Invoice warehouse
    wh_map = {}
    for p in frappe.get_all("POS Profile", filters={"name": ["in", profiles]}, fields=["name", "warehouse"]):
        if p.warehouse:
            wh_map.setdefault(p.warehouse, p.name)
    pes = frappe.db.sql(
        """
        SELECT name, posting_date, creation, paid_amount, party_name, owner
        FROM `tabPayment Entry`
        WHERE docstatus = 1 AND payment_type = 'Receive' AND mode_of_payment = 'Cash'
        """,
        as_dict=True,
    )
    if pes and wh_map:
        names = [x.name for x in pes]
        refs = frappe.db.sql(
            """
            SELECT parent, reference_doctype, reference_name FROM `tabPayment Entry Reference`
            WHERE reference_doctype IN ('Sales Order', 'Sales Invoice') AND parent IN %s ORDER BY idx
            """,
            (names,),
            as_dict=True,
        )
        doc_wh = {}
        for dt in ("Sales Order", "Sales Invoice"):
            rn = list({r.reference_name for r in refs if r.reference_doctype == dt})
            if rn:
                for x in frappe.db.sql(
                    f"""
                    SELECT t.name, IFNULL(NULLIF(t.set_warehouse, ''),
                        (SELECT i.warehouse FROM `tab{dt} Item` i WHERE i.parent = t.name ORDER BY i.idx LIMIT 1)) AS wh
                    FROM `tab{dt}` t WHERE t.name IN %s
                    """,
                    (rn,),
                    as_dict=True,
                ):
                    doc_wh[(dt, x.name)] = x.wh
        pe_branch = {}
        for r in refs:
            wh = doc_wh.get((r.reference_doctype, r.reference_name))
            if r.parent not in pe_branch and wh_map.get(wh):
                pe_branch[r.parent] = wh_map[wh]
        for x in pes:
            prof = pe_branch.get(x.name)
            if not prof:
                continue
            c = frappe.utils.get_datetime(x.creation)
            ts = c if c.date() == frappe.utils.getdate(x.posting_date) else _ts(x.posting_date)
            ev.append(_event(ts, prof, "pe", "Payment Entry", x.name, "Pembayaran Pre-Order / Tagihan (Tunai)",
                             "Cash", cin=x.paid_amount, notes=f"{x.party_name or ''} ({x.name})",
                             created_by=x.owner))

    ev.sort(key=lambda e: (e["ts"], e["ref_name"]))
    return ev


def _run_ledger(profiles, end_date=None):
    """Replay events chronologically per branch. Yields (event, row_fields, effect, running_total)
    where effect = signed cash delta applied to the branch balance (0 when informational/pending)."""
    bal = {p: 0.0 for p in profiles}
    out = []
    for e in _build_events(profiles):
        if end_date and e["ts"].date() > frappe.utils.getdate(end_date):
            break
        p = e["pos_profile"]
        cin, cout, effect, is_adj = e["cash_in"], e["cash_out"], 0.0, e["jenis"] in ADJUSTMENT_MUTATIONS
        k = e["kind"]
        if k in ("pos", "pe") or (k == "mut" and e["docstatus"] == 1):
            effect = cin - cout
        elif k in ("open", "close"):
            effect = e["set_to"] - bal[p]
            cin, cout, is_adj = max(effect, 0.0), max(-effect, 0.0), True
            if k == "close":
                e["notes"] = f"Hitungan fisik {_rp(e['set_to'])}, sistem {_rp(bal[p])}"
        bal[p] += effect
        out.append((e, {"cash_in": cin, "cash_out": cout, "is_adjustment": is_adj}, effect, sum(bal.values())))
    return out


@frappe.whitelist()
def branch_cash_summary():
    """Return live Cash balance per allowed POS Profile, from the shared event stream."""
    profiles = _get_allowed_profiles()
    names = [p["name"] for p in profiles]
    agg = {n: {"opening_and_topup": 0.0, "pos_cash_in": 0.0, "other_cash_in": 0.0, "deposit_out": 0.0,
               "expense_out": 0.0, "adjustment_net": 0.0, "open_close_diff": 0.0,
               "pending_count": 0, "pending_amount": 0.0, "latest": None} for n in names}

    for e, f, effect, _run in _run_ledger(names):
        a, k = agg[e["pos_profile"]], e["kind"]
        if k == "pos":
            a["pos_cash_in"] += effect
        elif k == "pe":
            a["other_cash_in"] += effect
        elif k in ("open", "close"):
            a["open_close_diff"] += effect
            if k == "open":
                a["latest"] = {"date": str(e["ts"].date()), "opening_amount": e["set_to"]}
        elif k == "mut":
            amt = e["cash_in"] or e["cash_out"]
            if e["docstatus"] == 0:
                a["pending_count"] += 1
                a["pending_amount"] += amt
            elif e["jenis"] == "Modal Awal / Tambah Kas":
                a["opening_and_topup"] += amt
            elif e["jenis"] == "Setor ke Owner / Bank":
                a["deposit_out"] += amt
            elif e["jenis"] == "Pengeluaran Kas":
                a["expense_out"] += amt
            else:
                a["adjustment_net"] += effect

    branches, total = [], 0.0
    for p in profiles:
        a = agg[p["name"]]
        cur = (a["opening_and_topup"] + a["pos_cash_in"] + a["other_cash_in"] - a["deposit_out"]
               - a["expense_out"] + a["adjustment_net"] + a["open_close_diff"])
        total += cur
        branches.append({
            "pos_profile": p["name"], "warehouse": p.get("warehouse"),
            "opening_and_topup": a["opening_and_topup"], "pos_cash_in": a["pos_cash_in"],
            "other_cash_in": a["other_cash_in"], "deposit_out": a["deposit_out"],
            "expense_out": a["expense_out"], "adjustment_net": a["adjustment_net"],
            "open_close_diff": a["open_close_diff"], "current_cash_balance": cur,
            "pending_count": a["pending_count"], "pending_amount": a["pending_amount"],
            "latest_pos_opening": a["latest"],
        })
    return {"total_cash_all_branches": total, "branches": branches}


@frappe.whitelist()
def branch_cash_mutations(branch_filter="all", filter_type=None, from_date=None, to_date=None, cash_only=1):
    """Return chronological cash ledger for allowed branch(es) within date range."""
    start_date, end_date = _resolve_date_range(filter_type, from_date, to_date)
    cash_only_flag = str(cash_only) in ("1", "true", "True")

    allowed = [p["name"] for p in _get_allowed_profiles()]
    if branch_filter and branch_filter != "all":
        if branch_filter not in allowed:
            frappe.throw("Anda tidak memiliki akses untuk cabang ini.", frappe.PermissionError)
        target = [branch_filter]
    else:
        target = allowed

    start = frappe.utils.getdate(start_date)
    opening = running = 0.0
    period_in = period_out = 0.0
    ledger = []
    for e, f, effect, run in _run_ledger(target, end_date):
        if e["ts"].date() < start:
            opening = running = run
            continue
        running = run
        if e["kind"] == "info" and cash_only_flag:
            continue
        if effect > 0:
            period_in += effect
        elif effect < 0:
            period_out -= effect
        ledger.append({
            "posting_date": str(e["ts"].date()),
            "posting_time": str(e["ts"].time()),
            "pos_profile": e["pos_profile"],
            "ref_doctype": e["ref_doctype"],
            "ref_name": e["ref_name"],
            "jenis": e["jenis"],
            "is_adjustment": f["is_adjustment"],
            "payment_method": e["payment_method"],
            "cash_in": f["cash_in"],
            "cash_out": f["cash_out"],
            "running_cash_balance": run,
            "notes": e["notes"],
            "docstatus": e["docstatus"],
            "verification_status": e["verification_status"],
            "created_by": e["created_by"],
            "verified_by": e["verified_by"],
            "proof_image": e["proof_image"],
        })

    return {
        "branch_filter": branch_filter if (branch_filter and branch_filter != "all") else "all",
        "from_date": start_date,
        "to_date": end_date,
        "opening_cash_balance": opening,
        "period_cash_in": period_in,
        "period_cash_out": period_out,
        "closing_cash_balance": running,
        "mutations": list(reversed(ledger)),
    }


@frappe.whitelist()
def create_cash_mutation(
    pos_profile,
    mutation_type,
    amount,
    via_account=None,
    notes=None,
    posting_date=None,
    posting_time=None,
    proof_image=None,
):
    """Create a Branch Cash Mutation as Pending (editable until verified by Owner)."""
    if not pos_profile or not mutation_type or not amount:
        frappe.throw("Cabang, Jenis Mutasi, dan Nominal wajib diisi.")

    _assert_branch_access(pos_profile)

    doc = frappe.get_doc(
        {
            "doctype": "Branch Cash Mutation",
            "pos_profile": pos_profile,
            "mutation_type": mutation_type,
            "amount": float(amount),
            "via_account": (via_account or "").strip(),
            "notes": notes or "",
            "posting_date": posting_date or frappe.utils.today(),
            "posting_time": posting_time or frappe.utils.nowtime(),
            "proof_image": proof_image or None,
            "verification_status": "Pending",
        }
    )
    doc.insert(ignore_permissions=True)
    frappe.db.commit()
    return {"status": "success", "name": doc.name, "verification_status": "Pending"}


@frappe.whitelist()
def update_cash_mutation(
    name,
    mutation_type=None,
    amount=None,
    via_account=None,
    notes=None,
    posting_date=None,
    proof_image=None,
):
    """Edit an unverified (Pending) Branch Cash Mutation."""
    doc = frappe.get_doc("Branch Cash Mutation", name)
    _assert_branch_access(doc.pos_profile)
    if doc.docstatus != 0:
        frappe.throw("Mutasi sudah diverifikasi dan terkunci, tidak bisa diubah.")

    if mutation_type:
        doc.mutation_type = mutation_type
    if amount is not None:
        doc.amount = float(amount)
    if via_account is not None:
        doc.via_account = via_account
    if notes is not None:
        doc.notes = notes
    if posting_date:
        doc.posting_date = posting_date
    if proof_image is not None:
        doc.proof_image = proof_image

    doc.save(ignore_permissions=True)
    frappe.db.commit()
    return {"status": "success", "name": doc.name}


@frappe.whitelist()
def delete_cash_mutation(name):
    """Delete an unverified (Pending) Branch Cash Mutation."""
    doc = frappe.get_doc("Branch Cash Mutation", name)
    _assert_branch_access(doc.pos_profile)
    if doc.docstatus != 0:
        frappe.throw("Mutasi sudah diverifikasi dan terkunci, tidak bisa dihapus.")

    frappe.delete_doc("Branch Cash Mutation", name, ignore_permissions=True)
    frappe.db.commit()
    return {"status": "success", "name": name}


@frappe.whitelist()
def verify_cash_mutation(name):
    """Owner/Admin verifies and locks (submits) a Pending Branch Cash Mutation."""
    if not _is_owner_or_admin():
        frappe.throw("Hanya Owner / Administrator yang dapat memverifikasi mutasi kas.", frappe.PermissionError)

    doc = frappe.get_doc("Branch Cash Mutation", name)
    if doc.docstatus == 1:
        return {"status": "already_verified", "name": doc.name}

    doc.verification_status = "Verified"
    doc.verified_by = frappe.session.user
    doc.verified_on = frappe.utils.now_datetime()
    doc.save(ignore_permissions=True)
    doc.submit()
    frappe.db.commit()
    return {"status": "verified", "name": doc.name, "verified_by": doc.verified_by}
