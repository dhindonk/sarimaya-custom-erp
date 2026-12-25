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


def _net_cash_delta_before(pos_profiles, before_date):
    """Compute cumulative Cash balance strictly before `before_date` for running balance."""
    if not before_date or not pos_profiles:
        return 0.0

    placeholders = ", ".join(["%s"] * len(pos_profiles))
    pos_in = frappe.db.sql(
        f"""
        SELECT IFNULL(SUM(sip.amount - IFNULL(pi.change_amount, 0)), 0)
        FROM `tabSales Invoice Payment` sip
        INNER JOIN `tabPOS Invoice` pi ON pi.name = sip.parent
        WHERE pi.docstatus = 1
          AND sip.mode_of_payment = 'Cash'
          AND pi.posting_date < %s
          AND pi.pos_profile IN ({placeholders})
        """,
        [before_date] + list(pos_profiles),
    )[0][0]

    mut_net = frappe.db.sql(
        f"""
        SELECT IFNULL(SUM(
            CASE
                WHEN mutation_type IN ('Modal Awal / Tambah Kas', 'Penyesuaian (+)') THEN amount
                ELSE -amount
            END
        ), 0)
        FROM `tabBranch Cash Mutation`
        WHERE docstatus = 1
          AND posting_date < %s
          AND pos_profile IN ({placeholders})
        """,
        [before_date] + list(pos_profiles),
    )[0][0]

    return float(pos_in or 0) + float(mut_net or 0)


@frappe.whitelist()
def branch_cash_summary():
    """Return live Cash balance per allowed POS Profile (anti-lupa POS Closing)."""
    profiles = _get_allowed_profiles()
    profile_names = [p["name"] for p in profiles]
    wh_map = {p["warehouse"]: p["name"] for p in profiles if p.get("warehouse")}

    if not profile_names:
        return {"total_cash_all_branches": 0.0, "branches": []}

    placeholders = ", ".join(["%s"] * len(profile_names))
    pos_cash_rows = frappe.db.sql(
        f"""
        SELECT pi.pos_profile, IFNULL(SUM(sip.amount - IFNULL(pi.change_amount, 0)), 0) AS total_cash
        FROM `tabSales Invoice Payment` sip
        INNER JOIN `tabPOS Invoice` pi ON pi.name = sip.parent
        WHERE pi.docstatus = 1
          AND sip.mode_of_payment = 'Cash'
          AND pi.pos_profile IN ({placeholders})
        GROUP BY pi.pos_profile
        """,
        profile_names,
        as_dict=True,
    )
    pos_cash_map = {r.pos_profile: float(r.total_cash or 0) for r in pos_cash_rows}

    si_cash_rows = frappe.db.sql(
        """
        SELECT si.set_warehouse, IFNULL(SUM(sip.amount), 0) AS total_cash
        FROM `tabSales Invoice Payment` sip
        INNER JOIN `tabSales Invoice` si ON si.name = sip.parent
        WHERE si.docstatus = 1
          AND IFNULL(si.is_pos, 0) = 0
          AND sip.mode_of_payment = 'Cash'
        GROUP BY si.set_warehouse
        """,
        as_dict=True,
    )
    for r in si_cash_rows:
        prof = wh_map.get(r.set_warehouse)
        if prof:
            pos_cash_map[prof] = pos_cash_map.get(prof, 0.0) + float(r.total_cash or 0)

    mut_rows = frappe.db.sql(
        f"""
        SELECT
            pos_profile,
            mutation_type,
            IFNULL(SUM(CASE WHEN docstatus = 1 THEN amount ELSE 0 END), 0) AS total_amount,
            SUM(CASE WHEN docstatus = 0 THEN 1 ELSE 0 END) AS pending_cnt,
            IFNULL(SUM(CASE WHEN docstatus = 0 THEN amount ELSE 0 END), 0) AS pending_amount
        FROM `tabBranch Cash Mutation`
        WHERE docstatus IN (0, 1)
          AND pos_profile IN ({placeholders})
        GROUP BY pos_profile, mutation_type
        """,
        profile_names,
        as_dict=True,
    )
    mut_map = {}
    pending_map = {}
    pending_amount_map = {}
    for r in mut_rows:
        mut_map.setdefault(r.pos_profile, {})[r.mutation_type] = float(r.total_amount or 0)
        pending_map[r.pos_profile] = pending_map.get(r.pos_profile, 0) + int(r.pending_cnt or 0)
        pending_amount_map[r.pos_profile] = pending_amount_map.get(r.pos_profile, 0.0) + float(r.pending_amount or 0)

    opening_rows = frappe.db.sql(
        f"""
        SELECT poe.pos_profile, poe.period_start_date, IFNULL(poed.opening_amount, 0) AS opening_amount
        FROM `tabPOS Opening Entry` poe
        LEFT JOIN `tabPOS Opening Entry Detail` poed
            ON poed.parent = poe.name AND poed.mode_of_payment = 'Cash'
        WHERE poe.docstatus = 1
          AND poe.pos_profile IN ({placeholders})
        ORDER BY poe.period_start_date DESC
        """,
        profile_names,
        as_dict=True,
    )
    latest_opening_map = {}
    for r in opening_rows:
        if r.pos_profile not in latest_opening_map:
            latest_opening_map[r.pos_profile] = {
                "date": str(r.period_start_date)[:10] if r.period_start_date else "",
                "opening_amount": float(r.opening_amount or 0),
            }

    branches = []
    total_cash_all = 0.0
    for p in profiles:
        pname = p["name"]
        m = mut_map.get(pname, {})
        opening_topup = m.get("Modal Awal / Tambah Kas", 0.0)
        pos_cash_in = pos_cash_map.get(pname, 0.0)
        deposit_out = m.get("Setor ke Owner / Bank", 0.0)
        expense_out = m.get("Pengeluaran Kas", 0.0)
        adj_net = m.get("Penyesuaian (+)", 0.0) - m.get("Penyesuaian (-)", 0.0)
        current_cash = opening_topup + pos_cash_in - deposit_out - expense_out + adj_net
        total_cash_all += current_cash

        branches.append(
            {
                "pos_profile": pname,
                "warehouse": p.get("warehouse"),
                "opening_and_topup": opening_topup,
                "pos_cash_in": pos_cash_in,
                "deposit_out": deposit_out,
                "expense_out": expense_out,
                "adjustment_net": adj_net,
                "current_cash_balance": current_cash,
                "pending_count": pending_map.get(pname, 0),
                "pending_amount": pending_amount_map.get(pname, 0.0),
                "latest_pos_opening": latest_opening_map.get(pname),
            }
        )

    return {"total_cash_all_branches": total_cash_all, "branches": branches}


@frappe.whitelist()
def branch_cash_mutations(branch_filter="all", filter_type=None, from_date=None, to_date=None, cash_only=1):
    """Return chronological cash/payment mutations for allowed branch(es) within date range."""
    start_date, end_date = _resolve_date_range(filter_type, from_date, to_date)
    cash_only_flag = str(cash_only) in ("1", "true", "True")

    allowed = [p["name"] for p in _get_allowed_profiles()]
    if not allowed:
        return {
            "branch_filter": "all",
            "from_date": start_date,
            "to_date": end_date,
            "opening_cash_balance": 0.0,
            "period_cash_in": 0.0,
            "period_cash_out": 0.0,
            "closing_cash_balance": 0.0,
            "mutations": [],
        }

    if branch_filter and branch_filter != "all":
        if branch_filter not in allowed:
            frappe.throw("Anda tidak memiliki akses untuk cabang ini.", frappe.PermissionError)
        target_profiles = [branch_filter]
    else:
        target_profiles = allowed

    placeholders = ", ".join(["%s"] * len(target_profiles))
    cash_clause = "AND sip.mode_of_payment = 'Cash'" if cash_only_flag else ""

    pos_rows = frappe.db.sql(
        f"""
        SELECT
            pi.posting_date,
            pi.posting_time,
            pi.pos_profile,
            pi.name AS ref_name,
            'POS Invoice' AS ref_doctype,
            IFNULL(NULLIF(pi.custom_order_source, ''), 'Dine In') AS jenis,
            sip.mode_of_payment AS payment_method,
            (sip.amount - CASE WHEN sip.mode_of_payment = 'Cash' THEN IFNULL(pi.change_amount, 0) ELSE 0 END) AS cash_in,
            0 AS cash_out,
            CONCAT(IFNULL(NULLIF(pi.customer_name, ''), pi.customer), ' (', pi.name, ')') AS notes,
            1 AS docstatus,
            'Verified' AS verification_status,
            pi.owner AS created_by,
            NULL AS verified_by,
            NULL AS proof_image
        FROM `tabSales Invoice Payment` sip
        INNER JOIN `tabPOS Invoice` pi ON pi.name = sip.parent
        WHERE pi.docstatus = 1
          AND pi.posting_date BETWEEN %s AND %s
          AND pi.pos_profile IN ({placeholders})
          {cash_clause}
        """,
        [start_date, end_date] + target_profiles,
        as_dict=True,
    )

    mut_rows = frappe.db.sql(
        f"""
        SELECT
            posting_date,
            posting_time,
            pos_profile,
            name AS ref_name,
            'Branch Cash Mutation' AS ref_doctype,
            mutation_type AS jenis,
            IFNULL(via_account, '') AS payment_method,
            CASE WHEN mutation_type IN ('Modal Awal / Tambah Kas', 'Penyesuaian (+)') THEN amount ELSE 0 END AS cash_in,
            CASE WHEN mutation_type IN ('Setor ke Owner / Bank', 'Pengeluaran Kas', 'Penyesuaian (-)') THEN amount ELSE 0 END AS cash_out,
            IFNULL(notes, '') AS notes,
            docstatus,
            CASE WHEN docstatus = 1 THEN 'Verified' ELSE IFNULL(verification_status, 'Pending') END AS verification_status,
            owner AS created_by,
            verified_by,
            proof_image
        FROM `tabBranch Cash Mutation`
        WHERE docstatus IN (0, 1)
          AND posting_date BETWEEN %s AND %s
          AND pos_profile IN ({placeholders})
        """,
        [start_date, end_date] + target_profiles,
        as_dict=True,
    )

    combined = list(pos_rows) + list(mut_rows)
    combined.sort(key=lambda r: (str(r["posting_date"]), str(r["posting_time"] or "00:00:00"), r["ref_name"]))

    opening_cash = _net_cash_delta_before(target_profiles, start_date)
    running = opening_cash
    period_in = 0.0
    period_out = 0.0
    ledger = []
    for r in combined:
        is_cash_effect = (int(r["docstatus"] or 0) == 1) and (
            (r["ref_doctype"] == "Branch Cash Mutation") or (r["payment_method"] == "Cash")
        )
        cin = float(r["cash_in"] or 0)
        cout = float(r["cash_out"] or 0)
        if is_cash_effect:
            running += cin - cout
            period_in += cin
            period_out += cout
        ledger.append(
            {
                "posting_date": str(r["posting_date"]),
                "posting_time": str(r["posting_time"] or ""),
                "pos_profile": r["pos_profile"],
                "ref_doctype": r["ref_doctype"],
                "ref_name": r["ref_name"],
                "jenis": r["jenis"],
                "is_adjustment": r["jenis"] in ADJUSTMENT_MUTATIONS,
                "payment_method": r["payment_method"],
                "cash_in": cin,
                "cash_out": cout,
                "running_cash_balance": running,
                "notes": r["notes"] or "",
                "docstatus": int(r["docstatus"] or 0),
                "verification_status": r["verification_status"] or "Pending",
                "created_by": r["created_by"] or "",
                "verified_by": r["verified_by"] or "",
                "proof_image": r["proof_image"] or "",
            }
        )

    return {
        "branch_filter": branch_filter if (branch_filter and branch_filter != "all") else "all",
        "from_date": start_date,
        "to_date": end_date,
        "opening_cash_balance": opening_cash,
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
