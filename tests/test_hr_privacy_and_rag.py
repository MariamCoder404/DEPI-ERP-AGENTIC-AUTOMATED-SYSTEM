from shared.schemas import UserContext
from services import hr_service, knowledge_document_service


def test_employee_cannot_view_another_employee_record():
    employee = UserContext(employee_id="EMP-011", role="employee", department_id="DPT-05")
    try:
        hr_service.invoke("get_employee", user=employee, employee_id="EMP-005")
    except PermissionError as exc:
        assert "view your own employee record" in str(exc)
    else:
        raise AssertionError("A normal employee must not view another employee record.")


def test_employee_cannot_update_employee_record():
    employee = UserContext(employee_id="EMP-011", role="employee", department_id="DPT-05")
    try:
        hr_service.invoke("update_employee", user=employee, employee_id="EMP-017", full_name="Unauthorized")
    except PermissionError:
        pass
    else:
        raise AssertionError("A normal employee must not update employee records.")


def test_hr_can_view_employee_record():
    hr_user = UserContext(employee_id="EMP-005", role="hr", department_id="DPT-05")
    result = hr_service.invoke("get_employee", user=hr_user, employee_id="EMP-011")
    assert result["ok"] is True or result.get("success") is True or result.get("data") is not None


def test_rag_query_is_registered_and_returns_citations():
    from orchestrator import MasterOrchestrator
    orchestrator = MasterOrchestrator(client=object())
    assert any(item["function"]["name"] == "rag_query" for item in orchestrator._tool_specs)
    hr_user = UserContext(employee_id="EMP-005", role="hr", department_id="DPT-05")
    result = knowledge_document_service.invoke(
        "rag_query", user=hr_user, query="leave policy annual leave", top_k=3, min_score=0.0
    )
    assert result["status"] == "success"
    assert result["data"]["matched_count"] >= 1
    assert result["data"]["citation_ids_verified"] is True
