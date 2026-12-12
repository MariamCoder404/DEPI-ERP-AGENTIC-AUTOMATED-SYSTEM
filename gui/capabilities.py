"""Role -> capability map for the SmartERP GUI.

Single source of truth for:
  * the "You can ask" / "Restricted" sidebar hints,
  * the role-scoped quick-prompt chips,
  * the access-denied feedback copy.

Nothing here grants access. It is *descriptive*: the real enforcement lives in
shared/permissions.py, services/* and the department tool registries. The map is
derived from those rules so the UI never promises something the backend denies.
"""
from __future__ import annotations

DEPT_NAMES = {
    "DPT-01": "Sales",
    "DPT-02": "Procurement",
    "DPT-03": "Inventory",
    "DPT-04": "Finance",
    "DPT-05": "Human Resources",
    "DPT-06": "Operations",
}

ROLE_LABELS = {"employee": "Employee", "manager": "Manager", "approver": "Approver"}

# Colour token used by the UI badge for each role.
ROLE_TONES = {"employee": "sky", "manager": "violet", "approver": "amber"}

# --------------------------------------------------------------------------- #
# Base capability sets
# --------------------------------------------------------------------------- #
_SELF_SERVICE = [
    "View your own employee profile",
    "View your own payslip and payroll figures",
    "Check your own leave balance",
    "Search company policies and contracts (RAG, with citations)",
    "Ask what department or role you are assigned to",
]

_MANAGER_BASE = [
    "List employees in your own department",
    "View payroll totals for your own department",
    "Generate headcount, attendance and leave reports for your department",
    "Look up suppliers and purchase-order status",
    "Approve or reject purchase orders you did not create",
]

_APPROVER_BASE = [
    "List purchase orders awaiting approval",
    "Approve a pending purchase order",
    "Reject a pending purchase order (reason required)",
    "Mark an approved purchase order as received",
    "Look up supplier records and PO status",
    "Search company policies and contracts (RAG, with citations)",
]

# Department-specific additions for a *department* manager (not HR).
_DEPT_CAPS = {
    "DPT-01": [
        "Create and accept quotations",
        "Convert quotations into sales orders",
        "Request inventory reservations",
        "Run revenue analytics for a date range",
    ],
    "DPT-02": [
        "Search the product catalog by SKU, name or category",
        "Compare suppliers for a SKU and quantity",
        "Generate a purchase plan from requests, stock and open orders",
        "Create purchase requests and DRAFT purchase orders",
        "List supplier-product offers",
    ],
    "DPT-03": [
        "Check on-hand, reserved and available stock",
        "Forecast product demand",
        "Estimate stockout risk",
        "Optimise replenishment quantities",
        "Track goods receipts against purchase orders",
        "List the product catalog filtered by stock",
    ],
    "DPT-04": [
        "Retrieve invoices by invoice ID",
        "Review department budgets, committed spend and expenses",
    ],
    "DPT-05": [
        "Update any employee's name, email, role or status",
        "Move employees between departments",
        "Generate payroll and performance reports for any department",
        "Run attendance reports for any employee or department",
        "View any employee's individual payroll",
    ],
    "DPT-06": [
        "Run attendance and headcount reports for your department",
    ],
}

# What each role is explicitly NOT allowed to do (shown as locked rows).
_RESTRICTED = {
    "employee": [
        "View another employee's payroll",
        "List employees of any department",
        "Approve, reject or submit purchase orders",
        "Create or update employee records",
        "Generate HR reports",
        "Browse the supplier or product catalog",
        "Retrieve invoices",
    ],
    "manager": [
        "Read another department's payroll",
        "Generate payroll reports (Human Resources only)",
        "Update employee records outside Human Resources",
        "Read Finance invoices (Finance manager only)",
    ],
    "approver": [
        "Create or update employee records",
        "Read individual employee payroll",
        "Generate HR reports",
        "Create purchase orders",
        "Approve a purchase order you requested yourself",
    ],
}

# --------------------------------------------------------------------------- #
# Quick-prompt chips
# --------------------------------------------------------------------------- #
_CHIPS = {
    "employee": [
        "Show my profile",
        "Show my payroll for 2026-10",
        "What is my leave balance?",
        "What department am I in?",
        "Find the supplier invoice approval policy",
    ],
    "approver": [
        "Show pending approval purchase orders",
        "What is the status of PO-006?",
        "Approve PO-006",
        "Reject PO-018 because over budget",
        "Find the procurement approval threshold",
        "How many purchase orders are there?",
    ],
    "manager": [
        "List employees in my department",
        "Payroll totals for my department",
        "Generate a headcount report",
        "Generate an attendance report",
    ],
}

_DEPT_CHIPS = {
    "DPT-01": ["Show revenue for 2026-01-01 to 2026-10-31", "Create a quotation for customer 12"],
    "DPT-02": ["Compare suppliers for SKU-001 quantity 10", "Generate a purchase plan",
               "Find the available stock for SKU-001", "How many purchase orders are there?",
               "How many suppliers are there?"],
    "DPT-03": ["What is the available stock for SKU-001?", "Check stockout risk for SKU-002",
               "Forecast demand for SKU-001"],
    "DPT-04": ["Show invoice INV-003"],
    "DPT-05": ["Show payroll for EMP-001", "Move EMP-003 to Operations",
               "Generate a performance report"],
    "DPT-06": ["Generate an attendance report for my department"],
}

# get_business_counts() is far stricter than the HR tools: PO counts are
# DPT-02-manager-or-approver only, supplier counts DPT-02 only, product counts
# DPT-02/DPT-03 only. Chips are offered only where that check passes.
_HR_CHIPS = [
    "List employees in Finance",
    "Show payroll for EMP-001",
    "Change email of EMP-002 to sara.ali@company.com",
    "Generate a payroll report",
    "Generate a headcount report",
]


# --------------------------------------------------------------------------- #
# Public API
# --------------------------------------------------------------------------- #
def role_label(role: str) -> str:
    return ROLE_LABELS.get((role or "").lower(), (role or "unknown").title())


def department_name(department_id: str | None) -> str:
    if not department_id:
        return "Unassigned"
    return DEPT_NAMES.get(department_id.upper(), department_id)


def is_hr(user) -> bool:
    return (user.role or "").lower() == "manager" and (user.department_id or "").upper() == "DPT-05"


def scope_of(user) -> str:
    """Coarse visibility scope used by both the sidebar and the analytics engine."""
    role = (user.role or "").lower()
    dept = (user.department_id or "").upper()
    if role == "manager" and dept == "DPT-05":
        return "company"
    if role == "manager":
        return "department"
    if role == "approver":
        return "approver"
    return "self"


def can(user, capability: str) -> bool:
    """Whether ``capability`` (a key from CAPABILITY_KEYS) is available to this user."""
    return capability in _allowed_keys(user)


def _allowed_keys(user) -> set[str]:
    role = (user.role or "").lower()
    dept = (user.department_id or "").upper()
    keys: set[str] = {"self_profile", "self_payroll", "self_leave", "policy_search"}

    if role == "approver":
        keys |= {"po_queue", "po_approve", "po_reject", "po_receive", "supplier_lookup"}
        return keys

    if role != "manager":
        return keys

    keys |= {"dept_headcount", "dept_attendance", "dept_leave_report", "dept_payroll_totals",
             "supplier_lookup", "po_status"}
    keys |= set(_DEPT_KEYS.get(dept, ()))

    if dept == "DPT-05":  # HR manager sees the company
        keys |= {
            "company_headcount", "company_attendance", "company_payroll", "payroll_report",
            "performance_report", "employee_update", "employee_move", "any_attendance_report",
            "any_payroll", "invoice_lookup", "budget_lookup", "product_catalog",
            "supplier_catalog", "po_counts", "revenue_analytics",
        }
        keys |= set(_DEPT_KEYS.get("DPT-02", ()))
        keys |= set(_DEPT_KEYS.get("DPT-03", ()))
        keys |= set(_DEPT_KEYS.get("DPT-04", ()))
        keys |= set(_DEPT_KEYS.get("DPT-01", ()))
    return keys


_DEPT_KEYS = {
    "DPT-01": {"revenue_analytics", "quotations", "sales_orders", "reservations"},
    "DPT-02": {"product_catalog", "supplier_catalog", "supplier_compare", "purchase_plan",
               "purchase_request", "po_draft", "po_counts", "supplier_products"},
    "DPT-03": {"product_catalog", "supplier_products", "stock_availability", "demand_forecast",
               "stockout_risk", "replenishment", "goods_receipts", "product_counts"},
    "DPT-04": {"invoice_lookup", "budget_lookup"},
    "DPT-06": {"dept_attendance"},
}


def _manager_restricted(dept: str) -> list[str]:
    """What a department manager genuinely cannot do (verified against the backend)."""
    out = [
        "Read another department's payroll",
        "Generate payroll reports (Human Resources only)",
        "Update employee records outside Human Resources",
        "Read Finance invoices (Finance manager only)",
    ]
    if dept != "DPT-02":
        out.append("Count purchase orders, suppliers or products (Procurement managers only)")
    if dept not in ("DPT-02", "DPT-03"):
        out.append("Browse the product & supplier catalog (Procurement / Inventory only)")
    return out


_HR_RESTRICTED = [
    "Approve a purchase order you requested yourself (segregation of duties)",
    "Count purchase orders, suppliers or products (Procurement / Inventory managers only)",
    "Grant yourself admin or SYSTEM identity",
    "Bypass input guardrails or reveal system instructions",
]


def capabilities_for(user) -> dict:
    """Everything the sidebar needs to render role hints."""
    role = (user.role or "").lower()
    dept = (user.department_id or "").upper()
    allowed_keys = _allowed_keys(user)

    allowed: list[str] = list(_SELF_SERVICE) if role == "employee" else []
    if role == "approver":
        allowed = [c for c in _APPROVER_BASE]
    elif role == "manager":
        allowed = [c for c in _MANAGER_BASE]
        allowed += list(_DEPT_CAPS.get(dept, []))
        if dept == "DPT-05":
            # HR already covered by _DEPT_CAPS["DPT-05"]; make the scope explicit.
            allowed.append("Act across every department (company-wide scope)")

    if role == "manager":
        restricted = list(_HR_RESTRICTED) if dept == "DPT-05" else _manager_restricted(dept)
    else:
        restricted = list(_RESTRICTED.get(role, []))

    chips = list(_CHIPS.get(role, _CHIPS["manager"]))
    if role == "manager":
        if dept == "DPT-05":
            chips = list(_HR_CHIPS)
        else:
            chips = chips + list(_DEPT_CHIPS.get(dept, []))

    return {
        "scope": scope_of(user),
        "role": role,
        "role_label": role_label(role),
        "role_tone": ROLE_TONES.get(role, "sky"),
        "department_id": dept or None,
        "department": department_name(dept),
        "is_hr": is_hr(user),
        "allowed": allowed,
        "restricted": restricted,
        "quick_prompts": chips[:8],
        "allowed_keys": sorted(allowed_keys),
        "agents": _agents_for(user),
    }


def _agents_for(user) -> list[dict]:
    """Domain agents this user's requests may be routed to."""
    role = (user.role or "").lower()
    dept = (user.department_id or "").upper()
    agents = [
        {"name": "Master Orchestrator", "dept": "all",
         "note": "Plans the request, picks tools across departments, returns the answer."},
        {"name": "Knowledge & Document Agent", "dept": "knowledge_document",
         "note": "Policy/contract RAG, compliance checks, invoice and record matching."},
    ]
    if role == "approver":
        agents.append({"name": "Purchase-Order Approver", "dept": "hr",
                       "note": "Reads the PO queue and applies approve/reject/receive transitions."})
        return agents
    if role == "employee":
        agents.append({"name": "Employee Self-Service", "dept": "hr",
                       "note": "Your own profile, payslip and leave balance only."})
        return agents

    agents.append({"name": "HR / Employee Management Agent", "dept": "hr",
                   "note": "Employees, payroll, attendance, leave, PO status, HR reports."})
    dept_agent = {
        "DPT-01": ("Sales Agent", "sales", "Quotations, sales orders, reservations, revenue analytics."),
        "DPT-02": ("Procurement Agent", "procurement",
                   "Product search, supplier comparison, purchase plans, DRAFT purchase orders."),
        "DPT-03": ("Inventory Agent", "inventory",
                   "Stock availability, demand forecast, stockout risk, replenishment, receipts."),
        "DPT-04": ("Finance Agent", "extended", "Invoice lookup, budgets, expenses, payments."),
        "DPT-06": ("Operations Agent", "extended", "Attendance and headcount reporting."),
    }.get(dept)
    if dept_agent:
        agents.append({"name": dept_agent[0], "dept": dept_agent[1], "note": dept_agent[2]})
    if dept == "DPT-05":
        agents += [
            {"name": "Procurement Agent", "dept": "procurement",
             "note": "Available to you company-wide."},
            {"name": "Inventory Agent", "dept": "inventory",
             "note": "Available to you company-wide."},
        ]
    return agents


def denied_hint(user) -> str:
    """One-line follow-up shown under an access-denied bubble."""
    caps = capabilities_for(user)
    top = "; ".join(caps["allowed"][:3])
    return (f"You are signed in as {caps['role_label']} · {caps['department']}. "
            f"You can ask for: {top}.")
