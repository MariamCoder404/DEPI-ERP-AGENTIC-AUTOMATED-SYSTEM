import shutil
from datetime import date, timedelta

import pandas as pd
import pytest
from fastapi.testclient import TestClient

import main

YESTERDAY = str(date.today() - timedelta(days=1))


@pytest.fixture(autouse=True)
def fresh_data(tmp_path, monkeypatch):
    """كل اختبار بيشتغل على نسخة جديدة من data عشان الملفات الأصلية متتغيرش."""
    shutil.copytree(main.DATA, tmp_path / "data")
    monkeypatch.setattr(main, "DATA", tmp_path / "data")
    monkeypatch.delenv("LLM_API_KEY", raising=False)  # نختبر القواعد البسيطة


def who(emp):
    return main.caller_from_token(f"token-{emp}")


def run(tool, emp, args):
    return main.run_tool(tool, who(emp), args)


# مستخدمين للتجربة:
# EMP-001 موظف مبيعات | EMP-025 مدير مبيعات | EMP-002 موظف مشتريات
# EMP-005 مدير HR     | EMP-010 مدير مالية


# ---------- record_attendance ----------
def attendance(**kw):
    return {"attendance_date": YESTERDAY, "check_in": "09:00", "check_out": "17:00", **kw}


def test_attendance_success():
    r = run("record_attendance", "EMP-002", attendance())
    assert r.success and r.data["status"] == "present" and r.data["hours_worked"] == 8.0


def test_attendance_late():
    r = run("record_attendance", "EMP-002", attendance(check_in="09:40"))
    assert r.data["status"] == "late"


def test_attendance_bad_time_format():
    r = run("record_attendance", "EMP-002", attendance(check_in="9:00"))
    assert r.error_code == "ERR_VALIDATION" and "check_in" in r.message


def test_attendance_checkout_before_checkin():
    r = run("record_attendance", "EMP-002", attendance(check_in="17:00", check_out="09:00"))
    assert r.error_code == "ERR_VALIDATION" and "check_out" in r.message


def test_attendance_future_date():
    tomorrow = str(date.today() + timedelta(days=1))
    r = run("record_attendance", "EMP-002", attendance(attendance_date=tomorrow))
    assert r.error_code == "ERR_VALIDATION"


def test_attendance_duplicate():
    run("record_attendance", "EMP-002", attendance())
    assert run("record_attendance", "EMP-002", attendance()).error_code == "ERR_DUPLICATE"


def test_attendance_for_someone_else_is_forbidden():
    r = run("record_attendance", "EMP-002", attendance(employee_id="EMP-003"))
    assert r.error_code == "ERR_FORBIDDEN"


# ---------- check_leave_balance ----------
def test_leave_balance_with_policy_evidence():
    r = run("check_leave_balance", "EMP-001", {})
    assert r.success and r.data["annual_leave_balance"] == 14
    assert r.data["pending_days"]["annual"] == 4
    assert r.evidence[0]["policy_id"] == "POL-005"


def test_leave_balance_other_employee_forbidden():
    assert run("check_leave_balance", "EMP-001", {"employee_id": "EMP-002"}).error_code == "ERR_FORBIDDEN"


def test_leave_balance_unknown_employee():
    assert run("check_leave_balance", "EMP-005", {"employee_id": "EMP-099"}).error_code == "ERR_NOT_FOUND"


# ---------- calculate_revenue_metrics ----------
OCT = {"start_date": "2026-10-01", "end_date": "2026-10-31"}


def test_revenue_with_growth():
    r = run("calculate_revenue_metrics", "EMP-025", OCT)
    assert r.success and r.data["revenue"] == pytest.approx(12303224.4)
    assert r.data["previous_revenue"] == pytest.approx(12266515.31)
    assert r.data["revenue_growth_pct"] is not None


def test_revenue_regular_employee_forbidden():
    assert run("calculate_revenue_metrics", "EMP-001", OCT).error_code == "ERR_FORBIDDEN"


def test_revenue_no_sales_is_insufficient_evidence():
    r = run("calculate_revenue_metrics", "EMP-025", {"start_date": "2030-01-01", "end_date": "2030-01-31"})
    assert r.error_code == "ERR_INSUFFICIENT_EVIDENCE"


def test_revenue_end_before_start():
    r = run("calculate_revenue_metrics", "EMP-025", {"start_date": "2026-10-31", "end_date": "2026-10-01"})
    assert r.error_code == "ERR_VALIDATION"


# ---------- create_quotation ----------
def quote(**kw):
    return {"customer_name": "Customer 005", "items": [{"sku": "SKU-001", "quantity": 2}], **kw}


def test_quotation_success():
    r = run("create_quotation", "EMP-001", quote(discount_percent=5))
    assert r.success and r.data["quotation_id"] == "QT-041" and r.data["status"] == "draft"
    assert r.data["total"] == pytest.approx(1365.72)
    assert r.evidence[0]["policy_id"] == "POL-006"


def test_quotation_discount_needs_manager():
    r = run("create_quotation", "EMP-001", quote(discount_percent=15))
    assert r.error_code == "ERR_APPROVAL_REQUIRED" and r.evidence[0]["policy_id"] == "POL-006"


def test_quotation_discount_ok_for_sales_manager():
    assert run("create_quotation", "EMP-025", quote(discount_percent=15)).success


def test_quotation_unknown_product():
    r = run("create_quotation", "EMP-001", quote(items=[{"sku": "SKU-999", "quantity": 1}]))
    assert r.error_code == "ERR_NOT_FOUND"


def test_quotation_non_sales_forbidden():
    assert run("create_quotation", "EMP-002", quote()).error_code == "ERR_FORBIDDEN"


# ---------- create_sales_order ----------
def accepted_quotation(**item):
    q = run("create_quotation", "EMP-001", quote(items=[{"sku": "SKU-001", "quantity": 2, **item}]))
    qid = q.data["quotation_id"]
    assert run("accept_quotation", "EMP-001", {"quotation_id": qid}).success
    return qid


def test_order_full_flow():
    qid = accepted_quotation()
    r = run("create_sales_order", "EMP-001", {"quotation_id": qid})
    assert r.success and r.data["sales_order_id"] == "SO-041" and r.data["status"] == "confirmed"


def test_order_needs_accepted_quotation():
    r = run("create_sales_order", "EMP-001", {"quotation_id": "QT-004"})  # status: sent
    assert r.error_code == "ERR_BUSINESS_RULE"


def test_order_duplicate():
    assert run("create_sales_order", "EMP-001", {"quotation_id": "QT-006"}).error_code == "ERR_DUPLICATE"


def test_order_insufficient_stock():
    qid = accepted_quotation(quantity=10000)
    assert run("create_sales_order", "EMP-001", {"quotation_id": qid}).error_code == "ERR_INSUFFICIENT_STOCK"


# ---------- request_inventory_reservation ----------
RES = {"sku": "SKU-001", "warehouse_id": "WH-01", "quantity": 5, "reference": "SO-006"}


def test_reservation_success():
    r = run("request_inventory_reservation", "EMP-001", RES)
    assert r.success and r.data["available_after"] == 404  # 418 - 9 - 5
    inv = main.read("inventory_balance")
    assert inv[(inv.sku == "SKU-001") & (inv.warehouse_id == "WH-01")].reserved_quantity.iloc[0] == 14


def test_reservation_more_than_available():
    r = run("request_inventory_reservation", "EMP-001", {**RES, "quantity": 99999})
    assert r.error_code == "ERR_INSUFFICIENT_STOCK"


def test_reservation_duplicate():
    run("request_inventory_reservation", "EMP-001", RES)
    assert run("request_inventory_reservation", "EMP-001", RES).error_code == "ERR_DUPLICATE"


# ---------- Audit ----------
def test_audit_logs_success_and_failure():
    run("check_leave_balance", "EMP-001", {})
    run("check_leave_balance", "EMP-001", {"employee_id": "EMP-002"})
    last = main.read("audit_events").tail(2)
    assert list(last["outcome"]) == ["success", "failed"]
    assert list(last["action"]) == ["executed", "ERR_FORBIDDEN"]
    assert set(last["actor"]) == {"EMP-001"} and set(last["tool"]) == {"check_leave_balance"}


# ---------- Agents ----------
def test_sales_agent_creates_quotation():
    q = "اعمل عرض سعر للعميل Customer 005 منتج SKU-001 كمية 2 خصم 5"
    r = main.ask_agent("Sales Agent", who("EMP-001"), q)
    assert r.success and r.tool_used == "create_quotation"


def test_analytics_agent_revenue():
    r = main.ask_agent("Analytics Agent", who("EMP-025"), "إيراد من 2026-10-01 إلى 2026-10-31")
    assert r.success and r.tool_used == "calculate_revenue_metrics"


def test_agent_missing_info_is_insufficient_evidence():
    r = main.ask_agent("Sales Agent", who("EMP-001"), "اعمل عرض سعر")
    assert r.insufficient_evidence and r.tool_used is None and not r.success


def test_analytics_agent_no_data_is_insufficient_evidence():
    r = main.ask_agent("Analytics Agent", who("EMP-025"), "revenue 2030-01-01 2030-01-31")
    assert r.insufficient_evidence and not r.success


def test_agent_rejects_tool_that_is_not_its_own(monkeypatch):
    monkeypatch.setattr(main, "llm_plan", lambda agent, q: main.ToolPlan(tool="check_leave_balance"))
    r = main.ask_agent("Sales Agent", who("EMP-001"), "اي حاجة")
    assert r.tool_used is None and r.result["error_code"] == "ERR_FORBIDDEN"


# ---------- API ----------
def test_api_requires_token():
    client = TestClient(main.app)
    assert client.post("/tools/check_leave_balance", json={}).status_code == 401


def test_api_tool_call():
    client = TestClient(main.app)
    r = client.post("/tools/check_leave_balance", json={}, headers={"X-Token": "token-EMP-001"})
    assert r.status_code == 200 and r.json()["success"] is True
