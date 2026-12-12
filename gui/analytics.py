"""Role-scoped ERP analytics for the GUI dashboard.

Every figure returned here is filtered by the signed-in user's visibility scope
(``capabilities.scope_of``):

  self        -> only the caller's own records
  department  -> the caller's own department totals
  approver    -> the purchase-order pipeline only
  company     -> every department (HR manager only)

Metrics the caller may not see are still returned, but as ``locked`` entries so
the UI can show an explicit "restricted for your role" card instead of silently
hiding data. Nothing here is used for authorization - it is presentation only.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd

from config.settings import DATASET_DIR
from gui.capabilities import DEPT_NAMES, scope_of

_CACHE: dict[str, tuple[float, dict]] = {}
_TTL_SECONDS = 45.0


# --------------------------------------------------------------------------- #
# Loading
# --------------------------------------------------------------------------- #
def _df(name: str) -> pd.DataFrame:
    path = DATASET_DIR / f"{name}.csv"
    if not path.exists():
        return pd.DataFrame()
    return pd.read_csv(path).fillna("")


def _dataset() -> dict[str, pd.DataFrame]:
    """Load the small CSVs once and reuse them for a short window."""
    import time
    key = str(DATASET_DIR)
    now = time.time()
    hit = _CACHE.get(key)
    if hit and now - hit[0] < _TTL_SECONDS:
        return hit[1]

    frames = {n: _df(n) for n in (
        "employees", "departments", "attendance", "payroll", "leave_balances",
        "leave_requests", "purchase_orders", "approval_requests", "suppliers",
        "products", "inventory_balance", "sales_history", "budgets", "invoices",
        "quotations", "sales_orders", "purchase_requests", "expenses", "payments",
        "performance_metrics", "supplier_products", "goods_receipts",
    )}
    _CACHE[key] = (now, frames)
    return frames


def _pct(part: int, whole: int) -> float:
    return round(part * 100.0 / whole, 1) if whole else 0.0


def _kpi(key, label, value, unit="", tone="sky", note="", delta=None, locked=False, lock_reason=""):
    return {"key": key, "label": label, "value": value, "unit": unit, "tone": tone,
            "note": note, "delta": delta, "locked": locked, "lock_reason": lock_reason}


def _chart(key, title, kind, series, subtitle="", note=""):
    return {"key": key, "title": title, "kind": kind, "series": series,
            "subtitle": subtitle, "note": note}


# --------------------------------------------------------------------------- #
# Public entry point
# --------------------------------------------------------------------------- #
def build_analytics(user) -> dict:
    d = _dataset()
    scope = scope_of(user)
    dept = (user.department_id or "").upper()
    role = (user.role or "").lower()
    emp = user.employee_id

    kpis: list[dict] = []
    charts: list[dict] = []
    status: list[dict] = []

    _self_block(d, emp, dept, kpis, charts, status)

    if scope in {"department", "company"}:
        _department_block(d, dept if scope == "department" else None, kpis, charts, status,
                          company=scope == "company")
    if scope in {"approver", "department", "company"}:
        _po_block(d, kpis, charts, status)
    if scope == "company":
        _company_block(d, kpis, charts, status)
    if scope == "department":
        _dept_specialist_block(d, dept, kpis, charts)

    _locked_block(d, user, scope, dept, role, kpis)

    return {
        "scope": scope,
        "scope_label": {
            "self": "Your own records only",
            "department": f"{DEPT_NAMES.get(dept, dept)} department only",
            "approver": "Purchase-order pipeline",
            "company": "Company-wide (Human Resources)",
        }.get(scope, scope),
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "kpis": kpis,
        "charts": [c for c in charts if c["series"]],
        "status": status,
    }


# --------------------------------------------------------------------------- #
# Blocks
# --------------------------------------------------------------------------- #
def _self_block(d, emp, dept, kpis, charts, status):
    emps = d["employees"]
    me = emps[emps.employee_id == emp]
    if me.empty:
        return
    row = me.iloc[0]

    status.append({
        "label": "Signed in as",
        "value": row["full_name"],
        "tone": "ok",
        "detail": f"{row['employee_id']} · {DEPT_NAMES.get(row['department_id'], row['department_id'])} · {str(row['role']).title()}",
    })
    status.append({
        "label": "Account status",
        "value": "Active" if str(row["active"]).lower() == "true" else "Inactive",
        "tone": "ok" if str(row["active"]).lower() == "true" else "warn",
        "detail": f"Hired {row['hire_date']}",
    })

    # Leave balance
    lb = d["leave_balances"]
    mine = lb[lb.employee_id == emp]
    if not mine.empty:
        r = mine.iloc[0]
        total = int(float(r.annual_leave_balance) + float(r.sick_leave_balance) + float(r.unpaid_leave_balance))
        kpis.append(_kpi("my_leave", "My leave balance", total, "days", "emerald",
                         f"{int(float(r.annual_leave_balance))} annual · "
                         f"{int(float(r.sick_leave_balance))} sick · "
                         f"{int(float(r.unpaid_leave_balance))} unpaid"))

    # Attendance
    att = d["attendance"]
    mine_att = att[att.employee_id == emp]
    if not mine_att.empty:
        present = int((mine_att.status == "present").sum())
        late = int((mine_att.status == "late").sum())
        absent = int((mine_att.status == "absent").sum())
        leave = int((mine_att.status == "leave").sum())
        rate = _pct(present + late, len(mine_att))
        kpis.append(_kpi("my_attendance", "My attendance rate", rate, "%", "sky",
                         f"{len(mine_att)} recorded days"))
        recent = mine_att.sort_values("attendance_date").tail(14)
        charts.append(_chart(
            "my_attendance", "My last 14 attendance days", "dotted",
            [{"label": r.attendance_date[-5:], "value": 1, "status": r.status}
             for _, r in recent.iterrows()],
            subtitle="present · late · absent · leave",
        ))

    # Payroll (own)
    pay = d["payroll"]
    mine_pay = pay[pay.employee_id == emp]
    if not mine_pay.empty:
        r = mine_pay.sort_values("pay_period").iloc[-1]
        kpis.append(_kpi("my_pay", "My net pay", float(r.net_pay), "EGP", "violet",
                         f"Period {r.pay_period} · {r.status}"))
        charts.append(_chart(
            "my_pay", "My pay breakdown", "bars",
            [{"label": "Base", "value": float(r.base_salary)},
             {"label": "Allowances", "value": float(r.allowances)},
             {"label": "Deductions", "value": -float(r.deductions)},
             {"label": "Net pay", "value": float(r.net_pay)}],
            subtitle=str(r.pay_period),
        ))

    # My department headcount (read-only context, safe for everyone)
    if dept:
        count = int((emps.department_id == dept).sum())
        active = int(((emps.department_id == dept) & (emps.active.astype(str).str.lower() == "true")).sum())
        kpis.append(_kpi("my_dept_headcount", "My department headcount", count, "people", "amber",
                         f"{active} active in {DEPT_NAMES.get(dept, dept)}"))

    # Pending leave requests for me
    lr = d["leave_requests"]
    if not lr.empty:
        pending = int(((lr.employee_id == emp) & (lr.status == "pending")).sum())
        if pending:
            status.append({"label": "My leave requests", "value": f"{pending} pending",
                           "tone": "warn", "detail": "Awaiting approver decision"})


def _department_block(d, dept_filter, kpis, charts, status, company=False):
    emps = d["employees"]
    if company:
        scoped = emps
        title = "Headcount by department"
        att_scope = emps.employee_id
    else:
        scoped = emps[emps.department_id == dept_filter]
        title = f"Headcount · {DEPT_NAMES.get(dept_filter, dept_filter)}"
        att_scope = set(scoped.employee_id)

    if scoped.empty:
        return

    total = len(scoped)
    active = int((scoped.active.astype(str).str.lower() == "true").sum())
    kpis.append(_kpi("headcount", "Headcount", total, "people", "sky",
                     f"{active} active · {total - active} inactive"))

    # Headcount by role / department
    if company:
        by_dept = scoped.groupby("department_id").size().reindex(
            sorted(DEPT_NAMES)).dropna()
        series = [{"label": DEPT_NAMES.get(i, i), "value": int(v)} for i, v in by_dept.items()]
        charts.append(_chart("headcount_dept", title, "bars", series,
                             subtitle="active employees per department"))
    else:
        by_role = scoped.groupby("role").size()
        charts.append(_chart("headcount_role", title, "donut",
                             [{"label": str(k).title(), "value": int(v)} for k, v in by_role.items()],
                             subtitle="employees by role"))

    # Attendance
    att = d["attendance"]
    scoped_att = att[att.employee_id.isin(att_scope)] if company else att[att.employee_id.isin(set(scoped.employee_id))]
    if not scoped_att.empty:
        present = int((scoped_att.status == "present").sum())
        late = int((scoped_att.status == "late").sum())
        absent = int((scoped_att.status == "absent").sum())
        leave = int((scoped_att.status == "leave").sum())
        rate = _pct(present + late, len(scoped_att))
        kpis.append(_kpi("attendance", "Attendance rate", rate, "%", "emerald",
                         f"{len(scoped_att)} records · {absent} absent"))
        charts.append(_chart("attendance_mix", "Attendance mix", "donut",
                             [{"label": "Present", "value": present},
                              {"label": "Late", "value": late},
                              {"label": "On leave", "value": leave},
                              {"label": "Absent", "value": absent}],
                             subtitle="all recorded days in scope"))
        if company:
            rows = []
            for did, name in sorted(DEPT_NAMES.items()):
                ids = set(emps[emps.department_id == did].employee_id)
                sub = att[att.employee_id.isin(ids)]
                if sub.empty:
                    continue
                p = int((sub.status == "present").sum())
                l = int((sub.status == "late").sum())
                rows.append({"label": name, "value": _pct(p + l, len(sub))})
            charts.append(_chart("attendance_dept", "Attendance rate by department", "bars",
                                 rows, subtitle="% present or late"))

    # Payroll totals
    pay = d["payroll"]
    if company:
        scoped_pay = pay
    else:
        ids = set(scoped.employee_id)
        scoped_pay = pay[pay.employee_id.isin(ids)]
    if not scoped_pay.empty:
        period = scoped_pay.pay_period.max()
        latest = scoped_pay[scoped_pay.pay_period == period]
        total_net = float(latest.net_pay.sum())
        kpis.append(_kpi("payroll_total", "Payroll (net)", total_net, "EGP", "violet",
                         f"Period {period} · {len(latest)} employees"))
        if company:
            rows = []
            for did, name in sorted(DEPT_NAMES.items()):
                ids = set(emps[emps.department_id == did].employee_id)
                sub = latest[latest.employee_id.isin(ids)]
                if not sub.empty:
                    rows.append({"label": name, "value": round(float(sub.net_pay.sum()), 2)})
            charts.append(_chart("payroll_dept", "Net pay by department", "bars", rows,
                                 subtitle=f"period {period}"))
        else:
            top = latest.sort_values("net_pay", ascending=False).head(8)
            charts.append(_chart("payroll_top", "Highest net pay in scope", "bars",
                                 [{"label": e, "value": float(v)}
                                  for e, v in zip(top.employee_id, top.net_pay)],
                                 subtitle=f"period {period}"))

    # Performance (HR only)
    if company:
        perf = d["performance_metrics"]
        if not perf.empty:
            latest_p = perf[perf.period == perf.period.max()]
            avg_rating = latest_p.performance_rating.value_counts()
            charts.append(_chart("performance", "Performance ratings", "donut",
                                 [{"label": f"Rating {k}", "value": int(v)}
                                  for k, v in avg_rating.items()],
                                 subtitle=str(perf.period.max())))


def _po_block(d, kpis, charts, status):
    po = d["purchase_orders"]
    if po.empty:
        return
    counts = po.status.value_counts().to_dict()
    pending = int(counts.get("pending_approval", 0))
    kpis.append(_kpi("po_pending", "Awaiting approval", pending, "POs", "amber",
                     "Requires an approver decision"))
    kpis.append(_kpi("po_total", "Purchase orders", len(po), "total", "sky",
                     f"{int(counts.get('draft', 0))} draft · "
                     f"{int(counts.get('approved', 0))} approved · "
                     f"{int(counts.get('received', 0))} received"))

    order = ["draft", "pending_approval", "approved", "received", "rejected"]
    colors = {"draft": "slate", "pending_approval": "amber", "approved": "emerald",
              "received": "sky", "rejected": "rose"}
    series = []
    for s in order:
        if counts.get(s):
            series.append({"label": s.replace("_", " ").title(), "value": int(counts[s]),
                           "status": s, "color": colors[s]})
    charts.append(_chart("po_status", "Purchase-order pipeline", "donut", series,
                         subtitle=f"{len(po)} orders in dataset"))

    created = pd.to_datetime(po.created_at, errors="coerce").dropna()
    if not created.empty:
        by_month = created.dt.to_period("M").value_counts().sort_index()
        charts.append(_chart("po_trend", "Purchase orders created", "line",
                             [{"label": str(k), "value": int(v)} for k, v in by_month.items()],
                             subtitle="orders per month"))

    ar = d["approval_requests"]
    if not ar.empty:
        apr_pending = int((ar.status == "pending").sum())
        status.append({"label": "Approval queue", "value": f"{apr_pending} open",
                       "tone": "warn" if apr_pending else "ok",
                       "detail": f"{len(ar)} approval requests tracked"})


def _company_block(d, kpis, charts, status):
    sup = d["suppliers"]
    if not sup.empty:
        active = int((sup.active.astype(str).str.lower() == "true").sum())
        kpis.append(_kpi("suppliers", "Active suppliers", active, "of " + str(len(sup)), "emerald",
                         f"avg rating {round(float(pd.to_numeric(sup.rating, errors='coerce').mean()), 2)}"))
        by_country = sup.groupby("country").size().sort_values(ascending=False).head(6)
        charts.append(_chart("suppliers_country", "Suppliers by country", "bars",
                             [{"label": str(k), "value": int(v)} for k, v in by_country.items()]))

    prod = d["products"]
    if not prod.empty:
        active_p = int((prod.active.astype(str).str.lower().isin(["true", "1"])).sum())
        kpis.append(_kpi("products", "Active products", active_p, "SKUs", "sky",
                         f"{len(prod)} total SKUs"))
        by_cat = prod[prod.active.astype(str).str.lower().isin(["true", "1"])].groupby("category").size()
        charts.append(_chart("products_cat", "Catalog by category", "bars",
                             [{"label": str(k), "value": int(v)} for k, v in by_cat.items()]))

    # Revenue trend
    sh = d["sales_history"]
    if not sh.empty:
        sh = sh.copy()
        sh["date"] = pd.to_datetime(sh["date"], errors="coerce")
        sh = sh.dropna(subset=["date"])
        sh["revenue"] = pd.to_numeric(sh.quantity_sold, errors="coerce").fillna(0) * \
            pd.to_numeric(sh.unit_price, errors="coerce").fillna(0)
        by_month = sh.groupby(sh.date.dt.to_period("M"))["revenue"].sum()
        recent = by_month.tail(12)
        total_rev = float(by_month.sum())
        kpis.append(_kpi("revenue", "Revenue (dataset)", total_rev, "EGP", "emerald",
                         f"{len(by_month)} months of sales history"))
        charts.append(_chart("revenue_trend", "Monthly revenue", "area",
                             [{"label": str(k), "value": round(float(v), 2)} for k, v in recent.items()],
                             subtitle="last 12 months"))

    # Budgets
    bud = d["budgets"]
    if not bud.empty:
        limit = pd.to_numeric(bud.budget_limit, errors="coerce").fillna(0).sum()
        committed = pd.to_numeric(bud.committed_amount, errors="coerce").fillna(0).sum()
        remaining = pd.to_numeric(bud.remaining_amount, errors="coerce").fillna(0).sum()
        kpis.append(_kpi("budget_remaining", "Budget remaining", remaining, "EGP", "violet",
                         f"{_pct(committed, limit)}% committed of {limit:,.0f}"))
        rows = []
        for did, name in sorted(DEPT_NAMES.items()):
            sub = bud[bud.department_id == did]
            if sub.empty:
                continue
            rem = pd.to_numeric(sub.remaining_amount, errors="coerce").fillna(0).sum()
            com = pd.to_numeric(sub.committed_amount, errors="coerce").fillna(0).sum()
            rows.append({"label": name, "value": round(float(rem), 2),
                         "secondary": round(float(com), 2)})
        charts.append(_chart("budget_dept", "Remaining budget by department", "bars", rows,
                             subtitle="remaining (bar) vs committed (marker)"))

    # Invoices
    inv = d["invoices"]
    if not inv.empty:
        st = inv.status.value_counts().to_dict()
        kpis.append(_kpi("invoices", "Invoices", len(inv), "docs", "amber",
                         " · ".join(f"{k} {int(v)}" for k, v in list(st.items())[:4])))
        charts.append(_chart("invoice_status", "Invoice status", "donut",
                             [{"label": str(k).title(), "value": int(v)} for k, v in st.items()]))

    # Audit activity
    audit_path = DATASET_DIR / "audit_events.csv"
    if audit_path.exists():
        aud = pd.read_csv(audit_path).fillna("")
        if not aud.empty:
            outc = aud.outcome.value_counts().to_dict()
            kpis.append(_kpi("audit_events", "Audit events", len(aud), "logged", "slate",
                             f"{int(outc.get('success', 0))} success · "
                             f"{int(outc.get('failed', 0) + outc.get('error', 0))} failed"))
            agents = aud.agent.value_counts().head(6)
            charts.append(_chart("audit_agent", "Activity by agent", "bars",
                                 [{"label": str(k), "value": int(v)} for k, v in agents.items()]))


def _dept_specialist_block(d, dept, kpis, charts):
    if dept == "DPT-04":
        bud = d["budgets"]
        if not bud.empty:
            sub = bud[bud.department_id == dept]
            if not sub.empty:
                limit = pd.to_numeric(sub.budget_limit, errors="coerce").fillna(0).sum()
                rem = pd.to_numeric(sub.remaining_amount, errors="coerce").fillna(0).sum()
                kpis.append(_kpi("my_budget", "My department budget left", rem, "EGP", "violet",
                                 f"of {limit:,.0f} limit"))
        inv = d["invoices"]
        if not inv.empty:
            st = inv.status.value_counts().to_dict()
            charts.append(_chart("invoice_status", "Invoice status", "donut",
                                 [{"label": str(k).title(), "value": int(v)} for k, v in st.items()]))

    if dept == "DPT-01":
        q = d["quotations"]
        so = d["sales_orders"]
        if not q.empty:
            kpis.append(_kpi("quotations", "Quotations", len(q), "docs", "sky",
                             " · ".join(f"{k} {int(v)}" for k, v in q.status.value_counts().head(3).items())))
            charts.append(_chart("quote_status", "Quotation status", "donut",
                                 [{"label": str(k).title(), "value": int(v)}
                                  for k, v in q.status.value_counts().items()]))
        if not so.empty:
            kpis.append(_kpi("sales_orders", "Sales orders", len(so), "orders", "emerald",
                             " · ".join(f"{k} {int(v)}" for k, v in so.status.value_counts().head(3).items())))

    if dept == "DPT-02":
        sup = d["suppliers"]
        prod = d["products"]
        if not sup.empty:
            active = int((sup.active.astype(str).str.lower() == "true").sum())
            kpis.append(_kpi("suppliers", "Active suppliers", active, "of " + str(len(sup)),
                             "emerald", "Procurement catalog"))
        if not prod.empty:
            active_p = int((prod.active.astype(str).str.lower().isin(["true", "1"])).sum())
            kpis.append(_kpi("products", "Active products", active_p, "SKUs", "sky",
                             "Procurement catalog"))
        pr = d["purchase_requests"]
        if not pr.empty:
            open_pr = int(pr.status.isin(["open", "pending", "approved"]).sum())
            kpis.append(_kpi("purchase_requests", "Purchase requests", len(pr), "total", "amber",
                             f"{open_pr} open / approved"))

    if dept == "DPT-03":
        inv = d["inventory_balance"]
        if not inv.empty:
            on_hand = pd.to_numeric(inv.on_hand_quantity, errors="coerce").fillna(0)
            reserved = pd.to_numeric(inv.reserved_quantity, errors="coerce").fillna(0)
            reorder = pd.to_numeric(inv.reorder_point, errors="coerce").fillna(0)
            available = on_hand - reserved
            kpis.append(_kpi("stock_units", "Units on hand", int(on_hand.sum()), "units", "sky",
                             f"{int(reserved.sum())} reserved · {int(available.sum())} available"))
            below = int((on_hand < reorder).sum())
            kpis.append(_kpi("reorder", "SKUs below reorder point", below, "SKUs", "rose",
                             f"of {len(inv)} stocked SKUs"))
            top = inv.assign(available=available).sort_values("available").head(8)
            charts.append(_chart("stock_low", "Lowest available stock", "bars",
                                 [{"label": s, "value": int(v)} for s, v in zip(top.sku, top.available)],
                                 subtitle="on-hand minus reserved"))
        gr = d["goods_receipts"]
        if not gr.empty:
            kpis.append(_kpi("receipts", "Goods receipts", len(gr), "lines", "emerald",
                             f"across {gr.po_id.nunique()} purchase orders"))

    if dept == "DPT-06":
        att = d["attendance"]
        emps = d["employees"]
        ids = set(emps[emps.department_id == dept].employee_id)
        sub = att[att.employee_id.isin(ids)]
        if not sub.empty:
            p = int((sub.status == "present").sum())
            l = int((sub.status == "late").sum())
            kpis.append(_kpi("ops_attendance", "Department attendance", _pct(p + l, len(sub)), "%",
                             "emerald", f"{len(sub)} records"))


def _locked_block(d, user, scope, dept, role, kpis):
    """Add explicit 'restricted' cards so the UI can explain what is hidden."""
    def lock(key, label, reason):
        kpis.append(_kpi(key, label, "—", "", "slate",
                         note="", locked=True, lock_reason=reason))

    if scope == "self":
        lock("company_payroll", "Company payroll", "Human Resources and department managers only")
        lock("po_pipeline", "Purchase-order pipeline", "Managers and approvers only")
        lock("company_revenue", "Company revenue & budgets", "Department managers only")
        lock("supplier_catalog", "Supplier & product catalog", "Procurement / Inventory managers only")
    elif scope == "approver":
        lock("company_payroll", "Payroll figures", "Human Resources only")
        lock("employee_records", "Employee records", "Human Resources only")
        lock("revenue", "Revenue & budgets", "Department managers only")
    elif scope == "department":
        if dept != "DPT-05":
            lock("company_payroll", "Other departments' payroll", "Human Resources only")
            lock("company_headcount_all", "Company-wide headcount", "Human Resources only")
        if dept not in ("DPT-04",):
            lock("invoices", "Finance invoices", "Finance managers only")
        if dept not in ("DPT-02", "DPT-03"):
            lock("supplier_catalog", "Supplier & product catalog",
                 "Procurement / Inventory managers only")
