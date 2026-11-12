"""SmartERP - جزء المبيعات والتحليلات: 7 أدوات + Sales Agent + Analytics Agent."""
import os
import re
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Optional

import httpx
import pandas as pd
from dotenv import load_dotenv
from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, Field, ValidationError, model_validator

load_dotenv()
DATA = Path(os.getenv("DATA_DIR", Path(__file__).parent / "data"))
SALES, INVENTORY, HR = "DPT-01", "DPT-03", "DPT-05"

# أنماط التحقق من المدخلات
EMP, SKU, WH, QT = r"^EMP-\d{3}$", r"^SKU-\d{3}$", r"^WH-\d{2}$", r"^QT-\d{3}$"
HHMM = r"^([01]\d|2[0-3]):[0-5]\d$"

# جدول أكواد الأخطاء الثابت
ERROR_CODES = {
    "ERR_VALIDATION": "مدخل غلط",
    "ERR_FORBIDDEN": "مفيش صلاحية",
    "ERR_NOT_FOUND": "حاجة مش موجودة",
    "ERR_DUPLICATE": "العملية اتعملت قبل كده",
    "ERR_BUSINESS_RULE": "مخالفة قاعدة عمل",
    "ERR_INSUFFICIENT_STOCK": "المخزون مش كفاية",
    "ERR_APPROVAL_REQUIRED": "محتاج موافقة مدير",
    "ERR_INSUFFICIENT_EVIDENCE": "مفيش داتا كفاية للإجابة",
}


# ---------- أدوات مساعدة للقراءة والكتابة في ملفات CSV ----------
def read(name: str) -> pd.DataFrame:
    return pd.read_csv(DATA / f"{name}.csv")


def save(name: str, df: pd.DataFrame) -> None:
    df.to_csv(DATA / f"{name}.csv", index=False)


def add_row(name: str, row: dict) -> None:
    save(name, pd.concat([read(name), pd.DataFrame([row])], ignore_index=True))


def next_id(df: pd.DataFrame, col: str, prefix: str) -> str:
    n = max([int(x.split("-")[1]) for x in df[col]] or [0]) + 1
    return f"{prefix}-{n:03d}"


def policy(pid: str) -> dict:
    r = read("policies").set_index("policy_id").loc[pid]
    return {"policy_id": pid, "title": r["title"], "text": r["content"], "version": r["version"]}


class ToolError(Exception):
    def __init__(self, code: str, message: str, evidence: Optional[list] = None):
        self.code, self.message, self.evidence = code, message, evidence or []


# ---------- هوية المتصل (Verified caller) ----------
class Caller(BaseModel):
    employee_id: str
    role: str
    department_id: str


def caller_from_token(token: Optional[str]) -> Optional[Caller]:
    """التوكن شكله token-EMP-001. ده بديل بسيط لحد ما نستخدم Auth بتاع الفريق."""
    emp_id = (token or "").removeprefix("token-").upper()
    emps = read("employees")
    row = emps[(emps["employee_id"] == emp_id) & (emps["active"] == True)]  # noqa: E712
    if row.empty:
        return None
    r = row.iloc[0]
    return Caller(employee_id=emp_id, role=str(r["role"]), department_id=str(r["department_id"]))


def target_employee(caller: Caller, emp_id: Optional[str]) -> str:
    """الموظف يشوف نفسه بس. المدير يشوف قسمه. الـ HR يشوف الكل."""
    emp_id = emp_id or caller.employee_id
    privileged = caller.role == "manager" or caller.department_id == HR
    if emp_id != caller.employee_id and not privileged:
        raise ToolError("ERR_FORBIDDEN", "You can only access your own records")
    emps = read("employees")
    row = emps[emps["employee_id"] == emp_id]
    if row.empty:
        raise ToolError("ERR_NOT_FOUND", f"Employee {emp_id} not found")
    if emp_id != caller.employee_id and caller.department_id != HR \
            and row.iloc[0]["department_id"] != caller.department_id:
        raise ToolError("ERR_FORBIDDEN", "Managers can only access their own department")
    return emp_id


# ---------- 1) record_attendance ----------
class AttendanceIn(BaseModel):
    employee_id: Optional[str] = Field(None, pattern=EMP)
    attendance_date: date
    check_in: str = Field(pattern=HHMM)
    check_out: str = Field(pattern=HHMM)

    @model_validator(mode="after")
    def check_order(self):
        if self.check_out <= self.check_in:
            raise ValueError("check_out must be later than check_in")
        return self


class AttendanceOut(BaseModel):
    employee_id: str
    attendance_date: date
    check_in: str
    check_out: str
    status: str
    hours_worked: float


def record_attendance(caller: Caller, a: AttendanceIn) -> dict:
    emp = target_employee(caller, a.employee_id)
    if a.attendance_date > date.today():
        raise ToolError("ERR_VALIDATION", "attendance_date: cannot be in the future")
    att = read("attendance")
    if ((att["employee_id"] == emp) & (att["attendance_date"] == str(a.attendance_date))).any():
        raise ToolError("ERR_DUPLICATE", f"Attendance for {emp} on {a.attendance_date} already exists")
    (h1, m1), (h2, m2) = [map(int, t.split(":")) for t in (a.check_in, a.check_out)]
    hours = round(((h2 * 60 + m2) - (h1 * 60 + m1)) / 60, 1)
    status = "late" if a.check_in > "09:15" else "present"
    add_row("attendance", {"employee_id": emp, "attendance_date": str(a.attendance_date),
                           "check_in": a.check_in, "check_out": a.check_out,
                           "status": status, "hours_worked": hours})
    return {"employee_id": emp, "attendance_date": a.attendance_date, "check_in": a.check_in,
            "check_out": a.check_out, "status": status, "hours_worked": hours}


# ---------- 2) check_leave_balance ----------
class LeaveIn(BaseModel):
    employee_id: Optional[str] = Field(None, pattern=EMP)


class LeaveOut(BaseModel):
    employee_id: str
    annual_leave_balance: int
    sick_leave_balance: int
    unpaid_leave_balance: int
    pending_days: dict[str, int]


def check_leave_balance(caller: Caller, a: LeaveIn) -> dict:
    emp = target_employee(caller, a.employee_id)
    bal = read("leave_balances")
    row = bal[bal["employee_id"] == emp]
    if row.empty:
        raise ToolError("ERR_NOT_FOUND", f"No leave balance record for {emp}")
    r = row.iloc[0]
    req = read("leave_requests")
    pend = req[(req["employee_id"] == emp) & (req["status"] == "pending")]
    pending = {str(k): int(v) for k, v in pend.groupby("leave_type")["days"].sum().items()}
    return {"employee_id": emp, "annual_leave_balance": int(r["annual_leave_balance"]),
            "sick_leave_balance": int(r["sick_leave_balance"]),
            "unpaid_leave_balance": int(r["unpaid_leave_balance"]),
            "pending_days": pending, "evidence": [policy("POL-005")]}


# ---------- 3) calculate_revenue_metrics ----------
class RevenueIn(BaseModel):
    start_date: date
    end_date: date
    sku: Optional[str] = Field(None, pattern=SKU)

    @model_validator(mode="after")
    def check_order(self):
        if self.end_date < self.start_date:
            raise ValueError("end_date must not be before start_date")
        return self


class RevenueOut(BaseModel):
    start_date: date
    end_date: date
    sku: Optional[str]
    revenue: float
    units: int
    previous_revenue: float
    previous_units: int
    revenue_growth_pct: Optional[float]
    units_growth_pct: Optional[float]


def calculate_revenue_metrics(caller: Caller, a: RevenueIn) -> dict:
    h = read("sales_history")
    if a.sku:
        if a.sku not in set(read("products")["sku"]):
            raise ToolError("ERR_NOT_FOUND", f"Product {a.sku} not found")
        h = h[h["sku"] == a.sku]

    def window(start: date, end: date):
        d = h[(h["date"] >= str(start)) & (h["date"] <= str(end))]
        return round(float((d["quantity_sold"] * d["unit_price"]).sum()), 2), int(d["quantity_sold"].sum()), len(d)

    rev, units, rows = window(a.start_date, a.end_date)
    if rows == 0:
        raise ToolError("ERR_INSUFFICIENT_EVIDENCE",
                        f"No sales records between {a.start_date} and {a.end_date}")
    days = (a.end_date - a.start_date).days + 1
    prev_end = a.start_date - timedelta(days=1)
    prev_rev, prev_units, _ = window(prev_end - timedelta(days=days - 1), prev_end)

    def growth(now, before):
        return None if before == 0 else round((now - before) / before * 100, 1)

    return {"start_date": a.start_date, "end_date": a.end_date, "sku": a.sku, "revenue": rev,
            "units": units, "previous_revenue": prev_rev, "previous_units": prev_units,
            "revenue_growth_pct": growth(rev, prev_rev), "units_growth_pct": growth(units, prev_units)}


# ---------- 4) create_quotation ----------
class Item(BaseModel):
    sku: str = Field(pattern=SKU)
    quantity: int = Field(gt=0)
    warehouse_id: str = Field("WH-01", pattern=WH)


class QuotationIn(BaseModel):
    customer_name: str = Field(min_length=2)
    items: list[Item] = Field(min_length=1)
    discount_percent: float = Field(0, ge=0, le=100)


class Line(BaseModel):
    sku: str
    quantity: int
    unit_price: float
    warehouse_id: str


class QuotationOut(BaseModel):
    quotation_id: str
    customer_name: str
    status: str
    discount_percent: float
    subtotal: float
    total: float
    lines: list[Line]


def create_quotation(caller: Caller, a: QuotationIn) -> dict:
    prod = read("products").set_index("sku")
    for it in a.items:
        if it.sku not in prod.index or not bool(prod.loc[it.sku, "active"]):
            raise ToolError("ERR_NOT_FOUND", f"Product {it.sku} not found or inactive")
    is_sales_manager = caller.role == "manager" and caller.department_id == SALES
    if a.discount_percent > 10 and not is_sales_manager:
        raise ToolError("ERR_APPROVAL_REQUIRED",
                        "Discount above 10% requires sales manager approval",
                        [policy("POL-006")])
    quotes = read("quotations")
    qid = next_id(quotes, "quotation_id", "QT")
    lines = [{"sku": i.sku, "quantity": i.quantity, "unit_price": float(prod.loc[i.sku, "selling_price"]),
              "warehouse_id": i.warehouse_id} for i in a.items]
    subtotal = round(sum(l["quantity"] * l["unit_price"] for l in lines), 2)
    add_row("quotations", {"quotation_id": qid, "customer_name": a.customer_name,
                           "created_by": caller.employee_id, "created_at": str(date.today()),
                           "status": "draft", "discount_percent": a.discount_percent})
    for n, l in enumerate(lines, 1):
        add_row("quotation_lines", {"quotation_id": qid, "line_number": n, **l})
    return {"quotation_id": qid, "customer_name": a.customer_name, "status": "draft",
            "discount_percent": a.discount_percent, "subtotal": subtotal,
            "total": round(subtotal * (1 - a.discount_percent / 100), 2),
            "lines": lines, "evidence": [policy("POL-006")]}


# ---------- 5) accept_quotation (أداة مساعدة) ----------
class QuotationRefIn(BaseModel):
    quotation_id: str = Field(pattern=QT)


class AcceptOut(BaseModel):
    quotation_id: str
    status: str


def get_quotation(qid: str) -> pd.Series:
    q = read("quotations")
    row = q[q["quotation_id"] == qid]
    if row.empty:
        raise ToolError("ERR_NOT_FOUND", f"Quotation {qid} not found")
    return row.iloc[0]


def accept_quotation(caller: Caller, a: QuotationRefIn) -> dict:
    q = get_quotation(a.quotation_id)
    if q["status"] not in ("draft", "sent"):
        raise ToolError("ERR_BUSINESS_RULE", f"Quotation is {q['status']}, only draft or sent can be accepted")
    quotes = read("quotations")
    quotes.loc[quotes["quotation_id"] == a.quotation_id, "status"] = "accepted"
    save("quotations", quotes)
    return {"quotation_id": a.quotation_id, "status": "accepted"}


# ---------- 6) create_sales_order ----------
class SalesOrderOut(BaseModel):
    sales_order_id: str
    quotation_id: str
    customer_name: str
    status: str
    total: float
    lines: list[Line]


def available(sku: str, wh: str) -> int:
    inv = read("inventory_balance")
    r = inv[(inv["sku"] == sku) & (inv["warehouse_id"] == wh)]
    return 0 if r.empty else int(r.iloc[0]["on_hand_quantity"] - r.iloc[0]["reserved_quantity"])


def create_sales_order(caller: Caller, a: QuotationRefIn) -> dict:
    q = get_quotation(a.quotation_id)
    if q["status"] != "accepted":
        raise ToolError("ERR_BUSINESS_RULE", f"Quotation must be accepted first (current status: {q['status']})")
    orders = read("sales_orders")
    if (orders["quotation_id"] == a.quotation_id).any():
        raise ToolError("ERR_DUPLICATE", f"A sales order already exists for {a.quotation_id}")
    ql = read("quotation_lines")
    ql = ql[ql["quotation_id"] == a.quotation_id]
    if ql.empty:
        raise ToolError("ERR_NOT_FOUND", f"Quotation {a.quotation_id} has no lines")
    lines = [{"sku": str(r["sku"]), "quantity": int(r["quantity"]), "unit_price": float(r["unit_price"]),
              "warehouse_id": str(r["warehouse_id"])} for _, r in ql.iterrows()]
    for l in lines:
        have = available(l["sku"], l["warehouse_id"])
        if l["quantity"] > have:
            raise ToolError("ERR_INSUFFICIENT_STOCK",
                            f"{l['sku']} in {l['warehouse_id']}: requested {l['quantity']}, available {have}")
    so_id = "SO-" + a.quotation_id[3:]
    add_row("sales_orders", {"sales_order_id": so_id, "quotation_id": a.quotation_id,
                             "customer_name": q["customer_name"], "status": "confirmed",
                             "created_at": str(date.today())})
    for n, l in enumerate(lines, 1):
        add_row("sales_order_lines", {"sales_order_id": so_id, "line_number": n, **l})
    total = sum(l["quantity"] * l["unit_price"] for l in lines) * (1 - float(q["discount_percent"]) / 100)
    return {"sales_order_id": so_id, "quotation_id": a.quotation_id,
            "customer_name": str(q["customer_name"]), "status": "confirmed",
            "total": round(total, 2), "lines": lines}


# ---------- 7) request_inventory_reservation ----------
class ReservationIn(BaseModel):
    sku: str = Field(pattern=SKU)
    warehouse_id: str = Field(pattern=WH)
    quantity: int = Field(gt=0)
    reference: str = Field(min_length=3)  # مثلاً SO-006


class ReservationOut(BaseModel):
    reservation_id: str
    reference: str
    sku: str
    warehouse_id: str
    quantity: int
    available_after: int


def request_inventory_reservation(caller: Caller, a: ReservationIn) -> dict:
    inv = read("inventory_balance")
    mask = (inv["sku"] == a.sku) & (inv["warehouse_id"] == a.warehouse_id)
    if not mask.any():
        raise ToolError("ERR_NOT_FOUND", f"No stock record for {a.sku} in {a.warehouse_id}")
    res = read("reservations")
    if ((res["reference"] == a.reference) & (res["sku"] == a.sku) & (res["warehouse_id"] == a.warehouse_id)).any():
        raise ToolError("ERR_DUPLICATE", f"{a.reference} already reserved {a.sku} in {a.warehouse_id}")
    have = available(a.sku, a.warehouse_id)
    if a.quantity > have:
        raise ToolError("ERR_INSUFFICIENT_STOCK", f"Requested {a.quantity}, available {have}")
    inv.loc[mask, "reserved_quantity"] += a.quantity
    save("inventory_balance", inv)
    rid = next_id(res, "reservation_id", "RSV")
    add_row("reservations", {"reservation_id": rid, "reference": a.reference, "sku": a.sku,
                             "warehouse_id": a.warehouse_id, "quantity": a.quantity,
                             "requested_by": caller.employee_id, "created_at": str(date.today())})
    return {"reservation_id": rid, "reference": a.reference, "sku": a.sku,
            "warehouse_id": a.warehouse_id, "quantity": a.quantity, "available_after": have - a.quantity}


# ---------- سجل الأدوات + صلاحيات RBAC ----------
@dataclass
class Tool:
    name: str
    inp: type
    out: type
    allowed: Callable[[Caller], bool]
    fn: Callable


anyone = lambda c: True
lead = lambda c: c.role in ("manager", "approver")
sales = lambda c: c.department_id == SALES
sales_or_inventory = lambda c: c.department_id in (SALES, INVENTORY)

TOOLS = {t.name: t for t in [
    Tool("record_attendance", AttendanceIn, AttendanceOut, anyone, record_attendance),
    Tool("check_leave_balance", LeaveIn, LeaveOut, anyone, check_leave_balance),
    Tool("calculate_revenue_metrics", RevenueIn, RevenueOut, lead, calculate_revenue_metrics),
    Tool("create_quotation", QuotationIn, QuotationOut, sales, create_quotation),
    Tool("accept_quotation", QuotationRefIn, AcceptOut, sales, accept_quotation),
    Tool("create_sales_order", QuotationRefIn, SalesOrderOut, sales, create_sales_order),
    Tool("request_inventory_reservation", ReservationIn, ReservationOut, sales_or_inventory,
         request_inventory_reservation),
]}

# كل Agent يشوف أدواته بس (الحضور والإجازات من الـ API بس)
AGENT_TOOLS = {
    "Sales Agent": ["create_quotation", "accept_quotation", "create_sales_order",
                    "request_inventory_reservation"],
    "Analytics Agent": ["calculate_revenue_metrics"],
}


# ---------- شكل الرد الموحد + سجل المراجعة ----------
class ToolResult(BaseModel):
    success: bool
    message: str
    error_code: Optional[str] = None
    data: Optional[dict] = None
    evidence: list[dict] = []
    correlation_id: str


def write_audit(cid: str, caller: Caller, agent: str, tool: str, res: ToolResult) -> None:
    add_row("audit_events", {
        "event_id": next_id(read("audit_events"), "event_id", "EVT"), "correlation_id": cid,
        "actor": caller.employee_id, "agent": agent, "tool": tool,
        "action": "executed" if res.success else res.error_code,
        "timestamp": datetime.now().isoformat(timespec="seconds"),
        "outcome": "success" if res.success else "failed"})


def run_tool(name: str, caller: Caller, raw_args: dict, agent: str = "API") -> ToolResult:
    cid = f"corr-{uuid.uuid4().hex[:8]}"
    try:
        tool = TOOLS.get(name)
        if tool is None:
            raise ToolError("ERR_NOT_FOUND", f"Unknown tool '{name}'")
        if agent != "API" and name not in AGENT_TOOLS[agent]:
            raise ToolError("ERR_FORBIDDEN", f"Tool '{name}' is not available to {agent}")
        if not tool.allowed(caller):
            raise ToolError("ERR_FORBIDDEN", f"Role '{caller.role}' in {caller.department_id} cannot use {name}")
        try:
            args = tool.inp.model_validate(raw_args)
        except ValidationError as e:
            msg = "; ".join(f"{'.'.join(map(str, x['loc'])) or 'input'}: {x['msg']}" for x in e.errors())
            raise ToolError("ERR_VALIDATION", msg)
        data = tool.fn(caller, args)
        evidence = data.pop("evidence", [])
        res = ToolResult(success=True, message=f"{name} completed", correlation_id=cid,
                         data=tool.out(**data).model_dump(mode="json"), evidence=evidence)
    except ToolError as e:
        res = ToolResult(success=False, message=e.message, error_code=e.code,
                         evidence=e.evidence, correlation_id=cid)
    write_audit(cid, caller, agent, name, res)
    return res


# ---------- الـ Agents ----------
class ToolPlan(BaseModel):
    tool: Optional[str] = None
    args: dict[str, Any] = {}
    missing: Optional[str] = None  # لو المعلومة ناقصة، اكتب إيه الناقص


class AgentReply(BaseModel):
    answer: str
    success: bool
    insufficient_evidence: bool
    tool_used: Optional[str] = None
    result: Optional[dict] = None


def llm_plan(agent: str, question: str) -> Optional[ToolPlan]:
    """لو في مفتاح LLM بيختار الأداة. لو مفيش بيرجع None ونستخدم القواعد البسيطة."""
    key = os.getenv("LLM_API_KEY")
    if not key:
        return None
    schemas = {n: TOOLS[n].inp.model_json_schema() for n in AGENT_TOOLS[agent]}
    system = (f"You are {agent}. Pick ONE tool for the user's question. Reply with JSON only: "
              '{"tool": name or null, "args": {...}, "missing": "what info is missing or null"}. '
              f"If required info is missing, set tool to null. Never invent values. Tools: {schemas}")
    r = httpx.post(f"{os.getenv('LLM_BASE_URL', 'https://api.x.ai/v1')}/chat/completions",
                   headers={"Authorization": f"Bearer {key.strip()}"}, timeout=90,
                   json={"model": os.getenv("LLM_MODEL", "grok-4").strip(), "temperature": 0,
                         "messages": [{"role": "system", "content": system},
                                      {"role": "user", "content": question}]})
    if r.status_code != 200:
        raise RuntimeError(f"HTTP {r.status_code}: {r.text[:200]}")
    text = r.json()["choices"][0]["message"]["content"].strip()
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()  # بعض موديلات Qwen بتكتب تفكيرها الأول
    text = re.sub(r"^```(?:json)?|```$", "", text, flags=re.M).strip()
    try:
        return ToolPlan.model_validate_json(text)  # Pydantic بيتحقق من رد الـ LLM
    except ValidationError:
        raise RuntimeError(f"رد الموديل مش JSON سليم: {text[:300]}")


def rule_plan(agent: str, question: str) -> ToolPlan:
    """قواعد بسيطة (كلمات مفتاحية + regex) بتشتغل من غير LLM."""
    q = question.lower()
    sku = re.search(r"SKU-\d{3}", question, re.I)
    qt = re.search(r"QT-\d{3}", question, re.I)
    wh = re.search(r"WH-\d{2}", question, re.I)
    ref = re.search(r"(?:SO|QT)-\d{3}", question, re.I)
    cust = re.search(r"customer\s*(\d+)", question, re.I)
    qty = re.search(r"(?:كمية|كميه|qty|quantity)\s*[:=]?\s*(\d+)", q)
    disc = re.search(r"(?:خصم|discount)\s*[:=]?\s*(\d+(?:\.\d+)?)", q)
    dates = re.findall(r"\d{4}-\d{2}-\d{2}", question)

    def need(**fields):  # بيرجع ToolPlan بالناقص لو أي حقل مش موجود
        miss = [k for k, v in fields.items() if v is None]
        return miss

    if agent == "Analytics Agent":
        if not re.search(r"إيراد|ايراد|revenue|مبيعات|sales|نمو|growth", q):
            return ToolPlan(missing="a revenue question with a date range")
        if len(dates) < 2:
            return ToolPlan(missing="start_date and end_date (YYYY-MM-DD)")
        args = {"start_date": dates[0], "end_date": dates[1]}
        if sku:
            args["sku"] = sku.group().upper()
        return ToolPlan(tool="calculate_revenue_metrics", args=args)

    if re.search(r"أمر بيع|امر بيع|sales order", q):
        if not qt:
            return ToolPlan(missing="quotation_id (QT-xxx)")
        return ToolPlan(tool="create_sales_order", args={"quotation_id": qt.group().upper()})
    if re.search(r"قبل|قبول|accept", q):
        if not qt:
            return ToolPlan(missing="quotation_id (QT-xxx)")
        return ToolPlan(tool="accept_quotation", args={"quotation_id": qt.group().upper()})
    if re.search(r"حجز|احجز|reserve|reservation", q):
        miss = need(sku=sku, warehouse=wh, quantity=qty, reference=ref)
        if miss:
            return ToolPlan(missing=", ".join(miss))
        return ToolPlan(tool="request_inventory_reservation",
                        args={"sku": sku.group().upper(), "warehouse_id": wh.group().upper(),
                              "quantity": int(qty.group(1)), "reference": ref.group().upper()})
    if re.search(r"عرض|quotation|quote", q):
        miss = need(customer=cust, sku=sku, quantity=qty)
        if miss:
            return ToolPlan(missing=", ".join(miss))
        item = {"sku": sku.group().upper(), "quantity": int(qty.group(1))}
        if wh:
            item["warehouse_id"] = wh.group().upper()
        return ToolPlan(tool="create_quotation",
                        args={"customer_name": f"Customer {cust.group(1)}", "items": [item],
                              "discount_percent": float(disc.group(1)) if disc else 0})
    return ToolPlan(missing="which action you want (quotation, sales order, reservation)")


def ask_agent(agent: str, caller: Caller, question: str) -> AgentReply:
    try:
        plan = llm_plan(agent, question)
    except Exception as e:  # لو في مفتاح LLM الاستخدام إجباري: منرجعش للقواعد، نقول السبب
        print(f"[LLM FAILED] {type(e).__name__}: {e}", flush=True)
        return AgentReply(answer=f"[LLM FAILED] {type(e).__name__}: {e}",
                          success=False, insufficient_evidence=False)
    source = "LLM" if plan else "Rules"  # plan بيبقى None بس لو مفيش مفتاح
    plan = plan or rule_plan(agent, question)
    print(f"[{source}] tool={plan.tool} missing={plan.missing}", flush=True)
    if plan.tool is None:
        return AgentReply(answer=f"[{source}] المعلومات مش كفاية، ناقصني: {plan.missing or 'تفاصيل الطلب'}",
                          success=False, insufficient_evidence=True)
    res = run_tool(plan.tool, caller, plan.args, agent=agent)
    ran = res.success or res.error_code != "ERR_FORBIDDEN"
    return AgentReply(
        answer=f"[{source}] " + ("تمام: " if res.success else "معرفتش أنفذ: ") + res.message,
        success=res.success,
        insufficient_evidence=res.error_code == "ERR_INSUFFICIENT_EVIDENCE",
        tool_used=plan.tool if ran else None,
        result=res.model_dump())


# ---------- FastAPI ----------
app = FastAPI(title="SmartERP - Sales & Analytics")
AGENT_URLS = {"sales": "Sales Agent", "analytics": "Analytics Agent"}


def current_caller(x_token: Optional[str]) -> Caller:
    caller = caller_from_token(x_token)
    if caller is None:
        raise HTTPException(status_code=401, detail="Invalid or missing X-Token header")
    return caller


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/tools/{tool_name}")
def call_tool(tool_name: str, args: dict, x_token: Optional[str] = Header(None)):
    return run_tool(tool_name, current_caller(x_token), args)


class Question(BaseModel):
    question: str


@app.post("/agents/{agent_key}/ask")
def ask(agent_key: str, body: Question, x_token: Optional[str] = Header(None)):
    caller = current_caller(x_token)
    if agent_key not in AGENT_URLS:
        raise HTTPException(status_code=404, detail="Agent must be 'sales' or 'analytics'")
    return ask_agent(AGENT_URLS[agent_key], caller, body.question)
