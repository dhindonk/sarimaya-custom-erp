import frappe

POSITIVE_MUTATIONS = {"Modal Awal / Tambah Kas", "Penyesuaian (+)"}
NEGATIVE_MUTATIONS = {"Setor ke Owner / Bank", "Pengeluaran Kas", "Penyesuaian (-)"}


def _get_warehouse_to_profile_map():
    profiles = frappe.get_all(
        "POS Profile", filters={"disabled": 0}, fields=["name", "warehouse"], order_by="name asc"
    )
    wh_map = {}
    for p in profiles:
        if p.warehouse and p.warehouse not in wh_map:
            wh_map[p.warehouse] = p.name
    return profiles, wh_map


def _net_cash_delta_before(pos_profile, before_date):
    """Compute cumulative Cash balance strictly before `before_date` for running balance."""
    if not before_date:
        return 0.0

    pos_filter = "AND pi.pos_profile = %s" if pos_profile else ""
    pos_args = [before_date] + ([pos_profile] if pos_profile else [])

    pos_in = frappe.db.sql(
        f"""
        SELECT IFNULL(SUM(sip.amount - IFNULL(pi.change_amount, 0)), 0)
        FROM `tabSales Invoice Payment` sip
        INNER JOIN `tabPOS Invoice` pi ON pi.name = sip.parent
        WHERE pi.docstatus = 1
          AND sip.mode_of_payment = 'Cash'
          AND pi.posting_date < %s
          {pos_filter}
        """,
        pos_args,
    )[0][0]

    mut_filter = "AND pos_profile = %s" if pos_profile else ""
    mut_args = [before_date] + ([pos_profile] if pos_profile else [])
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
          {mut_filter}
        """,
        mut_args,
    )[0][0]

    return float(pos_in or 0) + float(mut_net or 0)


@frappe.whitelist()
def branch_cash_summary():
    """Return live Cash balance per active POS Profile (anti-lupa POS Closing)."""
    profiles, wh_map = _get_warehouse_to_profile_map()

    pos_cash_rows = frappe.db.sql(
        """
        SELECT pi.pos_profile, IFNULL(SUM(sip.amount - IFNULL(pi.change_amount, 0)), 0) AS total_cash
        FROM `tabSales Invoice Payment` sip
        INNER JOIN `tabPOS Invoice` pi ON pi.name = sip.parent
        WHERE pi.docstatus = 1
          AND sip.mode_of_payment = 'Cash'
        GROUP BY pi.pos_profile
        """,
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
        """
        SELECT pos_profile, mutation_type, IFNULL(SUM(amount), 0) AS total_amount
        FROM `tabBranch Cash Mutation`
        WHERE docstatus = 1
        GROUP BY pos_profile, mutation_type
        """,
        as_dict=True,
    )
    mut_map = {}
    for r in mut_rows:
        mut_map.setdefault(r.pos_profile, {})[r.mutation_type] = float(r.total_amount or 0)

    branches = []
    total_cash_all = 0.0
    for p in profiles:
        m = mut_map.get(p.name, {})
        opening_topup = m.get("Modal Awal / Tambah Kas", 0.0)
        pos_cash_in = pos_cash_map.get(p.name, 0.0)
        deposit_out = m.get("Setor ke Owner / Bank", 0.0)
        expense_out = m.get("Pengeluaran Kas", 0.0)
        adj_net = m.get("Penyesuaian (+)", 0.0) - m.get("Penyesuaian (-)", 0.0)
        current_cash = opening_topup + pos_cash_in - deposit_out - expense_out + adj_net
        total_cash_all += current_cash

        branches.append(
            {
                "pos_profile": p.name,
                "warehouse": p.warehouse,
                "opening_and_topup": opening_topup,
                "pos_cash_in": pos_cash_in,
                "deposit_out": deposit_out,
                "expense_out": expense_out,
                "adjustment_net": adj_net,
                "current_cash_balance": current_cash,
            }
        )

    return {"total_cash_all_branches": total_cash_all, "branches": branches}


@frappe.whitelist()
def branch_cash_mutations(branch_filter="all", from_date=None, to_date=None, cash_only=1):
    """Return chronological cash/payment mutations for a branch or all branches."""
    today = frappe.utils.today()
    start_date = from_date or frappe.utils.get_first_day(today)
    end_date = to_date or today
    cash_only_flag = str(cash_only) in ("1", "true", "True")
    branch = None if (not branch_filter or branch_filter == "all") else branch_filter

    pos_clause = "AND pi.pos_profile = %s" if branch else ""
    cash_clause = "AND sip.mode_of_payment = 'Cash'" if cash_only_flag else ""
    args = [start_date, end_date] + ([branch] if branch else [])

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
            CONCAT(IFNULL(NULLIF(pi.customer_name, ''), pi.customer), ' (', pi.name, ')') AS notes
        FROM `tabSales Invoice Payment` sip
        INNER JOIN `tabPOS Invoice` pi ON pi.name = sip.parent
        WHERE pi.docstatus = 1
          AND pi.posting_date BETWEEN %s AND %s
          {pos_clause}
          {cash_clause}
        """,
        args,
        as_dict=True,
    )

    mut_clause = "AND pos_profile = %s" if branch else ""
    mut_args = [start_date, end_date] + ([branch] if branch else [])
    mut_rows = frappe.db.sql(
        f"""
        SELECT
            posting_date,
            posting_time,
            pos_profile,
            name AS ref_name,
            'Branch Cash Mutation' AS ref_doctype,
            mutation_type AS jenis,
            IFNULL(NULLIF(via_account, ''), 'Cash') AS payment_method,
            CASE WHEN mutation_type IN ('Modal Awal / Tambah Kas', 'Penyesuaian (+)') THEN amount ELSE 0 END AS cash_in,
            CASE WHEN mutation_type IN ('Setor ke Owner / Bank', 'Pengeluaran Kas', 'Penyesuaian (-)') THEN amount ELSE 0 END AS cash_out,
            IFNULL(notes, '') AS notes
        FROM `tabBranch Cash Mutation`
        WHERE docstatus = 1
          AND posting_date BETWEEN %s AND %s
          {mut_clause}
        """,
        mut_args,
        as_dict=True,
    )

    combined = list(pos_rows) + list(mut_rows)
    combined.sort(key=lambda r: (str(r["posting_date"]), str(r["posting_time"] or "00:00:00"), r["ref_name"]))

    opening_cash = _net_cash_delta_before(branch, start_date)
    running = opening_cash
    ledger = []
    for r in combined:
        is_cash_effect = (r["ref_doctype"] == "Branch Cash Mutation") or (r["payment_method"] == "Cash")
        cin = float(r["cash_in"] or 0)
        cout = float(r["cash_out"] or 0)
        if is_cash_effect:
            running += cin - cout
        ledger.append(
            {
                "posting_date": str(r["posting_date"]),
                "posting_time": str(r["posting_time"] or ""),
                "pos_profile": r["pos_profile"],
                "ref_doctype": r["ref_doctype"],
                "ref_name": r["ref_name"],
                "jenis": r["jenis"],
                "payment_method": r["payment_method"],
                "cash_in": cin,
                "cash_out": cout,
                "running_cash_balance": running,
                "notes": r["notes"] or "",
            }
        )

    return {
        "branch_filter": branch or "all",
        "from_date": str(start_date),
        "to_date": str(end_date),
        "opening_cash_balance": opening_cash,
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
):
    """Create and submit a Branch Cash Mutation from /owner or mobile app."""
    if not pos_profile or not mutation_type or not amount:
        frappe.throw("Cabang, Jenis Mutasi, dan Nominal wajib diisi.")

    doc = frappe.get_doc(
        {
            "doctype": "Branch Cash Mutation",
            "pos_profile": pos_profile,
            "mutation_type": mutation_type,
            "amount": float(amount),
            "via_account": via_account or "Cash",
            "notes": notes or "",
            "posting_date": posting_date or frappe.utils.today(),
            "posting_time": posting_time or frappe.utils.nowtime(),
        }
    )
    doc.insert()
    doc.submit()
    frappe.db.commit()
    return {"status": "success", "name": doc.name, "amount": doc.amount}
