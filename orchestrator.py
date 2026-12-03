"""LLM-driven SmartERP master orchestrator.

The model selects one or more registered department tools, supplies validated
arguments, observes tool results, and writes a user-facing answer. Business
logic remains inside the department services.
"""
from __future__ import annotations

import json
import os
from typing import Any, Callable

from dotenv import load_dotenv
from pydantic import BaseModel

from config.settings import GROQ_MODEL, ROOT_DIR
from shared.schemas import OrchestratorResponse, ToolRequest, UserContext
from shared.permissions import authorize
from shared.logger import logger, audit_event
from shared.exceptions import PermissionDeniedError
from services import (
    procurement_service, inventory_service, hr_service,
    sales_service, knowledge_document_service,
)

load_dotenv(ROOT_DIR / ".env")

SERVICES = {
    "procurement": procurement_service,
    "inventory": inventory_service,
    "hr": hr_service,
    "sales": sales_service,
    "knowledge_document": knowledge_document_service,
}

SYSTEM_PROMPT = """You are SmartERP, an enterprise resource planning assistant.
Understand the user's request, select the appropriate registered tools, and
call tools when live ERP data or an operation is needed. You may call tools
from multiple departments and use earlier tool results to decide later calls.
Never invent records, IDs, quantities, prices, policies, or tool results.
If a required value is missing, ask the user instead of guessing. Prefer read
operations before write operations. Never create, update, approve, submit, or
send anything unless the user explicitly requested that action. A purchase
order tool creates a DRAFT only; it never approves or sends the order.
Do not claim an action succeeded unless its tool result confirms success.
After tools finish, explain the result clearly and concisely in ordinary
language. If a tool fails, explain the failure and do not hide it."""


def _schema_for_model(model: type[BaseModel]) -> dict[str, Any]:
    schema = model.model_json_schema()
    schema.pop("title", None)
    schema.setdefault("type", "object")
    schema.setdefault("properties", {})
    schema["additionalProperties"] = False
    return schema


def _function(name: str, description: str, parameters: dict[str, Any], department: str):
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": f"[{department.upper()}] {description}",
            "parameters": parameters,
        },
    }


class MasterOrchestrator:
    def __init__(self, client: Any | None = None, model: str | None = None):
        self.client = client
        self.model = model or os.getenv("GROQ_MODEL", GROQ_MODEL)
        self._tool_map: dict[str, tuple[str, Callable[..., Any]]] = {}
        self._tool_specs = self._build_tool_specs()

    def _build_tool_specs(self) -> list[dict[str, Any]]:
        specs: list[dict[str, Any]] = []

        # Procurement schemas are maintained with the original Procurement agent.
        from Procurement.tools import milestone_1_tools as pm1, milestone_2_tools as pm2
        procurement_tools = {
            "search_products": (pm1.search_products, "Search products by SKU, name, or category and return supplier offers.", {"type":"object","properties":{"query":{"type":"string"}},"required":["query"],"additionalProperties":False}),
            "create_supplier": (pm1.create_supplier, "Create a supplier record only when explicitly requested.", {"type":"object","properties":{"supplier_name":{"type":"string"},"country":{"type":"string"},"rating":{"type":"number","default":0},"reliability_score":{"type":"number","default":0},"quality_score":{"type":"number","default":0}},"required":["supplier_name","country"],"additionalProperties":False}),
            "get_supplier_products": (pm1.get_supplier_products, "List catalog products for an exact supplier ID.", {"type":"object","properties":{"supplier_id":{"type":"string"}},"required":["supplier_id"],"additionalProperties":False}),
            "create_purchase_request": (pm1.create_purchase_request, "Create an OPEN purchase request; it does not approve it.", {"type":"object","properties":{"requested_by":{"type":"string"},"sku":{"type":"string"},"quantity":{"type":"integer"},"required_date":{"type":"string"}},"required":["requested_by","sku","quantity","required_date"],"additionalProperties":False}),
            "compare_suppliers": (pm2.compare_suppliers, "Compare active suppliers for a product SKU and quantity.", {"type":"object","properties":{"sku":{"type":"string"},"quantity":{"type":"integer"}},"required":["sku","quantity"],"additionalProperties":False}),
            "generate_purchase_plan": (pm2.generate_purchase_plan, "Generate purchase recommendations from inventory, purchase requests, open orders and receipts.", {"type":"object","properties":{},"additionalProperties":False}),
            "create_purchase_order_draft": (pm2.create_purchase_order_draft, "Create a DRAFT purchase order only. Never approve, submit, or send it. Requires explicit user confirmation.", {"type":"object","properties":{"supplier_id":{"type":"string"},"items":{"type":"array","items":{"type":"object","properties":{"sku":{"type":"string"},"quantity":{"type":"integer"}},"required":["sku","quantity"],"additionalProperties":False}},"created_by":{"type":"string","default":"system"}},"required":["supplier_id","items"],"additionalProperties":False}),
        }
        for name, (fn, desc, schema) in procurement_tools.items():
            specs.append(_function(name, desc, schema, "procurement"))
            self._tool_map[name] = ("procurement", fn)

        # Inventory functions expose only business inputs; DataFrames are injected by the service.
        inventory_tools = {
            "forecastproductdemand": ("Forecast demand by SKU and warehouse.", {"type":"object","properties":{"forecast_days":{"type":"integer","default":30},"sku":{"type":["string","null"]},"warehouse_id":{"type":["string","null"]}},"additionalProperties":False}),
            "predictstockoutrisk": ("Estimate stockout risk from stock and forecast demand.", {"type":"object","properties":{"forecast_days":{"type":"integer","default":30},"sku":{"type":["string","null"]},"warehouse_id":{"type":["string","null"]}},"additionalProperties":False}),
            "get_stock_availability": ("Get on-hand, reserved, and available stock for an exact SKU.", {"type":"object","properties":{"sku":{"type":"string"},"warehouse_id":{"type":["string","null"]}},"required":["sku"],"additionalProperties":False}),
            "optimizereplenishmentplan": ("Recommend replenishment quantities using demand and stock.", {"type":"object","properties":{"forecast_days":{"type":"integer","default":30},"target_cover_days":{"type":"integer","default":30},"sku":{"type":["string","null"]},"warehouse_id":{"type":["string","null"]}},"additionalProperties":False}),
            "calculate_available_reserved": ("List available and reserved stock, optionally filtered by SKU/warehouse.", {"type":"object","properties":{"sku":{"type":["string","null"]},"warehouse_id":{"type":["string","null"]}},"additionalProperties":False}),
            "track_goods_receipts": ("Compare goods received with purchase order quantities.", {"type":"object","properties":{"po_id":{"type":["string","null"]}},"additionalProperties":False}),
        }
        for name, (desc, schema) in inventory_tools.items():
            specs.append(_function(name, desc, schema, "inventory"))
            self._tool_map[name] = ("inventory", inventory_service.invoke)

        # HR schemas and descriptions come from the original validated registry.
        for name, tool_spec in hr_service._registry._tools.items():
            specs.append(_function(name, tool_spec.description, _schema_for_model(tool_spec.input_model), "hr"))
            self._tool_map[name] = ("hr", hr_service.invoke)

        # Sales schemas are Pydantic models in the department's own tool registry.
        from Sales.tools.sales_tools import TOOLS as sales_tools
        for name, tool in sales_tools.items():
            specs.append(_function(name, f"Execute the Sales department operation {name}.", _schema_for_model(tool.inp), "sales"))
            self._tool_map[name] = ("sales", sales_service.invoke)

        # Knowledge/Documentation schemas are the source-of-truth Pydantic inputs.
        from Knowledge_Document.abdelrahman.milestone_1.schemas.m1_schemas import (
            RetrievePolicyInput, ValidatePolicyInput, ExtractDocumentInput,
        )
        from Knowledge_Document.abdelrahman.milestone_2.schemas.invoice_schemas import ReconcileInvoiceInput
        from Knowledge_Document.abdelrahman.milestone_2.schemas.matching_schemas import DetectDuplicatesInput, MatchRecordsInput
        from Knowledge_Document.abdelrahman.milestone_4.rag_citations import RagQueryInput
        knowledge_models = {
            "retrieve_policy": ("Retrieve approved policy or contract information.", RetrievePolicyInput),
            "validate_policy_compliance": ("Check a proposed ERP action against approved policies.", ValidatePolicyInput),
            "extract_document_data": ("Extract structured fields from a supplied document/text input.", ExtractDocumentInput),
            "reconcile_supplier_invoice": ("Reconcile a supplier invoice against purchase order and receipt records.", ReconcileInvoiceInput),
            "detect_duplicates": ("Detect possible duplicate records in a supported dataset.", DetectDuplicatesInput),
            "match_records": ("Match a source record against target records.", MatchRecordsInput),
            "rag_query": ("Search authorized policy and contract documents using deterministic BM25 retrieval and return traceable citations.", RagQueryInput),
        }
        for name, (desc, model) in knowledge_models.items():
            public_schema = _schema_for_model(model)
            # Identity/role fields are injected by the service boundary, never by the LLM.
            public_schema.get("properties", {}).pop("caller_roles", None)
            public_schema.get("properties", {}).pop("auth_context", None)
            public_schema["required"] = [
                field for field in public_schema.get("required", [])
                if field not in {"caller_roles", "auth_context"}
            ]
            specs.append(_function(name, desc, public_schema, "knowledge_document"))
            self._tool_map[name] = ("knowledge_document", knowledge_document_service.invoke)

        # Tool names must be unique because Groq returns only the function name.
        names = [s["function"]["name"] for s in specs]
        if len(names) != len(set(names)):
            duplicates = sorted({n for n in names if names.count(n) > 1})
            raise RuntimeError(f"Duplicate tool names in SmartERP registry: {duplicates}")
        return specs

    def execute(self, request: ToolRequest) -> OrchestratorResponse:
        department = request.department
        # HR and Sales adapters reconstruct the caller from their own employee
        # records and enforce their department RBAC. Knowledge tools enforce
        # their own caller-role policies. Procurement and Inventory rely on
        # this shared gate because their source tools do not authenticate users.
        if department in {"procurement", "inventory"} and not authorize(
            request.user,
            department,
            write=request.tool.startswith(("create_", "update_", "assign_", "request_", "record_", "accept_")),
        ):
            raise PermissionDeniedError(f"User is not authorized to use {department} operations")
        service = SERVICES[department]
        try:
            result = service.invoke(request.tool, user=request.user, **request.arguments)
            ok = True
            if isinstance(result, dict):
                if result.get("success") is False or result.get("ok") is False:
                    ok = False
                if result.get("status") in {"error", "failed"}:
                    ok = False
            message = "Operation completed successfully." if ok else str(result.get("message") or result.get("error") or "Department operation failed.")
            audit_event(request.user.employee_id, department, request.tool, "success" if ok else "error", "" if ok else message)
            return OrchestratorResponse(success=ok, message=message, department=department, data=result)
        except Exception as exc:
            logger.exception("Department operation failed: %s.%s", department, request.tool)
            audit_event(request.user.employee_id, department, request.tool, "error", str(exc))
            return OrchestratorResponse(success=False, message=str(exc), department=department)

    def _get_client(self):
        if self.client is not None:
            return self.client
        api_key = os.getenv("GROQ_API_KEY", "").strip()
        if not api_key:
            raise RuntimeError("GROQ_API_KEY is missing. Add your Groq API key to the root .env file, then restart SmartERP.")
        try:
            from groq import Groq
        except ImportError as exc:
            raise RuntimeError("The Groq package is not installed. Run: pip install -r requirements.txt") from exc
        self.client = Groq(api_key=api_key)
        return self.client

    @staticmethod
    def _is_write_tool(name: str) -> bool:
        return name.startswith(("create_", "update_", "assign_", "request_", "record_", "accept_")) or name in {
            "create_supplier", "create_purchase_request", "create_purchase_order_draft",
            "create_quotation", "accept_quotation", "create_sales_order", "request_inventory_reservation",
            "record_attendance",
        }

    def handle(
        self,
        text: str,
        user: UserContext | None = None,
        confirm_callback: Callable[[str], bool] | None = None,
        max_tool_rounds: int = 8,
    ) -> OrchestratorResponse:
        """Handle ordinary language and orchestrate one or more department tools."""
        if not text or not text.strip():
            return OrchestratorResponse(success=False, message="Please enter a request.")
        user = user or UserContext()
        try:
            client = self._get_client()
            messages = [
                {"role": "system", "content": SYSTEM_PROMPT + f"\nCurrent user context: employee_id={user.employee_id}, role={user.role}, department_id={user.department_id}."},
                {"role": "user", "content": text.strip()},
            ]
            executed: list[dict[str, Any]] = []
            for _ in range(max_tool_rounds):
                response = client.chat.completions.create(
                    model=self.model,
                    messages=messages,
                    tools=self._tool_specs,
                    tool_choice="auto",
                    temperature=0.1,
                )
                msg = response.choices[0].message
                calls = getattr(msg, "tool_calls", None) or []
                if not calls:
                    answer = (msg.content or "I completed the request, but the model returned no summary.").strip()
                    return OrchestratorResponse(success=True, message=answer, data={"tool_results": executed} if executed else None)
                messages.append({
                    "role": "assistant",
                    "content": msg.content or None,
                    "tool_calls": [
                        {"id": c.id, "type": "function", "function": {"name": c.function.name, "arguments": c.function.arguments}}
                        for c in calls
                    ],
                })
                for call in calls:
                    name = call.function.name
                    if name not in self._tool_map:
                        tool_result = {"success": False, "error": f"The model selected an unregistered tool: {name}"}
                    else:
                        department, _ = self._tool_map[name]
                        try:
                            args = json.loads(call.function.arguments or "{}")
                            if not isinstance(args, dict):
                                raise ValueError("Tool arguments must be a JSON object.")
                            request = ToolRequest(department=department, tool=name, arguments=args, user=user)
                            if self._is_write_tool(name):
                                summary = f"Run {department}.{name} with arguments {json.dumps(args, ensure_ascii=False)}?"
                                if confirm_callback is None or not confirm_callback(summary):
                                    tool_result = {"success": False, "cancelled": True, "message": "The user did not approve this write operation. No changes were made."}
                                else:
                                    result = self.execute(request)
                                    tool_result = {"success": result.success, "message": result.message, "data": result.data}
                            else:
                                result = self.execute(request)
                                tool_result = {"success": result.success, "message": result.message, "data": result.data}
                        except Exception as exc:
                            tool_result = {"success": False, "error": str(exc)}
                    executed.append({"tool": name, "result": tool_result})
                    messages.append({"role": "tool", "tool_call_id": call.id, "name": name, "content": json.dumps(tool_result, ensure_ascii=False, default=str)})
            return OrchestratorResponse(success=False, message="I reached the maximum number of tool-planning steps. Please narrow the request and try again.", data={"tool_results": executed})
        except Exception as exc:
            logger.exception("Natural-language orchestration failed")
            return OrchestratorResponse(success=False, message=str(exc))


orchestrator = MasterOrchestrator()
