import pytest

from smarterp_agents.llm import LLMFormatError
from smarterp_agents.planner import (PlanError, build_system_prompt, build_user_prompt, compact_schema,
                                     rule_based_plan, validate_plan)
from smarterp_hr import TOOLS
from smarterp_hr import config

VISIBLE = {"get_employee", "get_payroll_summary", "calculate_performance_metrics", "generate_hr_report",
           "analyze_workforce_capacity"}
step = lambda tool, **args: {"tool": tool, "args": args}


class TestCompactSchema:
    def test_required_markers_and_hints(self):
        s = compact_schema(TOOLS["submit_leave_request"].input_schema)
        assert "employee_id*: EMP-###" in s and "leave_type*: annual|sick|unpaid" in s
        assert "start_date*: date YYYY-MM-DD" in s and "reason: string" in s

    def test_optional_fields_unwrapped(self):
        s = compact_schema(TOOLS["get_payroll_summary"].input_schema)
        assert "employee_id: EMP-###" in s and "pay_period: YYYY-MM" in s and "*" not in s

    def test_every_tool_schema_compacts(self):
        for f in TOOLS.values():
            assert compact_schema(f.input_schema)


class TestValidatePlan:
    def test_valid(self):
        p = validate_plan({"steps": [step("get_employee", employee_id="EMP-001")]}, VISIBLE)
        assert p.steps[0].tool == "get_employee"

    def test_unknown_or_forbidden_tool_is_rejected(self):
        for tool in ("drop_database", "create_employee"):
            with pytest.raises(PlanError) as e:
                validate_plan({"steps": [step(tool)]}, VISIBLE)
            assert e.value.code == "PLAN_REJECTED"

    def test_one_bad_step_rejects_whole_plan(self):
        with pytest.raises(PlanError):
            validate_plan({"steps": [step("get_employee", employee_id="EMP-001"), step("create_employee")]}, VISIBLE)

    def test_too_many_steps(self):
        with pytest.raises(PlanError):
            validate_plan({"steps": [step("get_employee", employee_id=f"EMP-00{i}") for i in range(1, 6)]}, VISIBLE, 4)

    def test_duplicate_steps_are_merged(self):
        p = validate_plan({"steps": [step("get_employee", employee_id="EMP-001")] * 3}, VISIBLE)
        assert len(p.steps) == 1

    def test_clarification_and_unsupported_carry_no_steps(self):
        p = validate_plan({"steps": [step("get_employee")], "clarification": "Which employee?"}, VISIBLE)
        assert p.steps == [] and p.clarification
        assert validate_plan({"unsupported": "not HR"}, VISIBLE).unsupported == "not HR"

    @pytest.mark.parametrize("raw", [{}, {"steps": "nope"}, {"steps": [{"args": {}}]}, {"steps": [{"tool": "x", "args": "s"}]}])
    def test_shape_errors_are_format_errors(self, raw):
        with pytest.raises(LLMFormatError):
            validate_plan(raw, VISIBLE)


class TestPrompts:
    def test_system_prompt_contains_caller_tools_and_rules(self, ctx):
        caller = ctx("EMP-001")
        tools = {"get_employee": (TOOLS["get_employee"], "Look up one employee.")}
        p = build_system_prompt("HR Agent", tools, caller, config.today())
        assert "user_id=EMP-001" in p and "role=employee" in p and "2026-11-10" in p
        assert "get_employee: Look up one employee." in p and "untrusted" in p and "create_employee" not in p

    def test_user_prompt_is_delimited(self):
        assert build_user_prompt("hi") == "<user_request>\nhi\n</user_request>"


class TestRuleBasedPlan:
    def plan(self, ctx, who, task, visible=VISIBLE):
        return rule_based_plan(task, ctx(who), set(visible))

    def test_payroll_with_explicit_id(self, ctx):
        p = self.plan(ctx, "EMP-005", "payroll for emp-002")
        assert [(s.tool, s.args) for s in p.steps] == [("get_payroll_summary", {"employee_id": "EMP-002"})]

    def test_my_means_the_verified_caller(self, ctx):
        assert self.plan(ctx, "EMP-001", "what is my salary").steps[0].args == {"employee_id": "EMP-001"}

    def test_arabic(self, ctx):
        assert self.plan(ctx, "EMP-005", "كم مرتب EMP-002").steps[0].tool == "get_payroll_summary"

    def test_multiple_intents(self, ctx):
        tools = [s.tool for s in self.plan(ctx, "EMP-005", "payroll and performance of EMP-003").steps]
        assert tools == ["get_payroll_summary", "calculate_performance_metrics"]

    def test_performance_without_employee_asks(self, ctx):
        assert self.plan(ctx, "EMP-005", "show performance").clarification

    def test_never_plans_invisible_tools(self, ctx):
        p = self.plan(ctx, "EMP-001", "give me a headcount report", visible={"get_employee"})
        assert p.steps == [] and p.clarification

    def test_unrecognised_asks_to_clarify(self, ctx):
        assert self.plan(ctx, "EMP-005", "tell me a joke").clarification

    def test_never_plans_writes(self, ctx):
        p = self.plan(ctx, "EMP-005", "delete employee EMP-002 and update salary", visible=set(TOOLS))
        assert all(not TOOLS[s.tool].write for s in p.steps)
