"""Groq-powered Procurement Agent with dataset-backed function tools."""

from __future__ import annotations

import json
import os
from typing import Any

from dotenv import load_dotenv
from groq import Groq

from .tools.milestone_1_tools import (
    create_purchase_request,
    create_supplier,
    get_supplier_products,
    search_products,
)
from .tools.milestone_2_tools import (
    compare_suppliers,
    create_purchase_order_draft,
    generate_purchase_plan,
)

load_dotenv()

FUNCTIONS = {
    "create_supplier": create_supplier,
    "get_supplier_products": get_supplier_products,
    "search_products": search_products,
    "create_purchase_request": create_purchase_request,
    "compare_suppliers": compare_suppliers,
    "generate_purchase_plan": generate_purchase_plan,
    "create_purchase_order_draft": create_purchase_order_draft,
}

TOOL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "search_products",
            "description": (
                "Search the real products dataset by product name, SKU, or category. "
                "Returns matching products and supplier offers including supplier IDs, "
                "prices, MOQ, lead time, quality, and availability. Use this when the "
                "user describes a product by name or does not know its SKU."
            ),
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string"}},
                "required": ["query"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_supplier",
            "description": (
                "Create a supplier record only when explicitly requested. "
                "rating must be 0-5; reliability_score and quality_score must each be 0-1."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "supplier_name": {"type": "string"},
                    "country": {"type": "string"},
                    "rating": {"type": "number", "description": "0 to 5", "default": 0},
                    "reliability_score": {"type": "number", "description": "0 to 1", "default": 0},
                    "quality_score": {"type": "number", "description": "0 to 1", "default": 0},
                },
                "required": ["supplier_name", "country"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_supplier_products",
            "description": "List all catalog products for a supplier using its exact supplier ID.",
            "parameters": {
                "type": "object",
                "properties": {"supplier_id": {"type": "string"}},
                "required": ["supplier_id"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_purchase_request",
            "description": "Create an OPEN purchase request. It does not approve the request.",
            "parameters": {
                "type": "object",
                "properties": {
                    "requested_by": {"type": "string"},
                    "sku": {"type": "string"},
                    "quantity": {"type": "integer"},
                    "required_date": {"type": "string", "description": "YYYY-MM-DD"},
                },
                "required": ["requested_by", "sku", "quantity", "required_date"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "compare_suppliers",
            "description": (
                "Compare available suppliers for an exact product SKU and quantity. "
                "Returns supplier prices, MOQ eligibility, estimated total, lead time, "
                "quality and a deterministic recommendation."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "sku": {"type": "string"},
                    "quantity": {"type": "integer"},
                },
                "required": ["sku", "quantity"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "generate_purchase_plan",
            "description": (
                "Generate purchase recommendations from real purchase requests, "
                "inventory, reorder points, outstanding purchase orders and goods receipts. "
                "Takes no arguments."
            ),
            "parameters": {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_purchase_order_draft",
            "description": (
                "Create a DRAFT purchase order for one active supplier and specified items. "
                "Never approves, submits, or sends it. Call only after the user has explicitly "
                "confirmed the exact supplier and quantities."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "supplier_id": {"type": "string"},
                    "items": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "sku": {"type": "string"},
                                "quantity": {"type": "integer"},
                            },
                            "required": ["sku", "quantity"],
                            "additionalProperties": False,
                        },
                    },
                    "created_by": {"type": "string", "default": "system"},
                },
                "required": ["supplier_id", "items"],
                "additionalProperties": False,
            },
        },
    },
]


class ProcurementAgent:
    def __init__(self, model: str | None = None):
        api_key = os.getenv("GROQ_API_KEY")
        if not api_key or api_key.strip() in {"", "your_groq_api_key_here", "put_your_groq_api_key_here"}:
            raise RuntimeError(
                "GROQ_API_KEY is missing. Add your Groq API key to the .env file."
            )

        self.client = Groq(api_key=api_key)
        self.model = model or os.getenv("GROQ_MODEL", "openai/gpt-oss-120b")

    def run(self, user_message: str) -> dict[str, Any]:
        """Process one user request and execute dataset tools as needed."""
        if not isinstance(user_message, str) or not user_message.strip():
            return {
                "success": False,
                "response": "Please enter a non-empty request.",
                "tools_executed": [],
            }

        system_prompt = (
            "You are the SmartERP Procurement Agent. You work only with the "
            "provided procurement dataset tools. Never invent supplier IDs, product "
            "SKUs, prices, quantities, stock, employee IDs, or tool results. "
            "If the user names a product but does not provide its SKU, call "
            "search_products first, then use the returned SKU for further read-only "
            "tools when appropriate. If a search returns multiple matches, ask the "
            "user to choose. If a required value is missing, ask a clear question. "
            "Use tools for all dataset facts; do not guess from general knowledge. "
            "For supplier recommendations, rely on compare_suppliers results and "
            "explain the ranking criteria. Never claim a purchase request is approved. "
            "A purchase order tool creates a draft only; it does not approve, submit, "
            "or email the order. Before creating a PO draft, obtain explicit user "
            "confirmation of the exact supplier and item quantities. Do not calculate "
            "or assert budget availability because budget validation is not implemented. "
            "Clearly report when no matching records or eligible suppliers are found. "
            "Do not claim a tool succeeded if its result reports an error."
        )

        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_message.strip()},
        ]
        executed: list[dict[str, Any]] = []

        for _ in range(8):
            response = self.client.chat.completions.create(
                model=self.model,
                messages=messages,
                tools=TOOL_SCHEMAS,
                tool_choice="auto",
                temperature=0,
            )
            message = response.choices[0].message

            if not message.tool_calls:
                tool_success = all(item["success"] for item in executed)
                return {
                    "success": tool_success,
                    "response": message.content or "The model returned an empty response.",
                    "tools_executed": executed,
                }

            # Convert the SDK message into a plain API-compatible dictionary.
            messages.append(message.model_dump(exclude_none=True))

            for call in message.tool_calls:
                name = call.function.name
                try:
                    if name not in FUNCTIONS:
                        raise ValueError(f"Tool '{name}' is not available.")
                    arguments = json.loads(call.function.arguments or "{}")
                    if not isinstance(arguments, dict):
                        raise ValueError("Tool arguments must be a JSON object.")
                    result = FUNCTIONS[name](**arguments)
                    tool_result = {"success": True, "result": result}
                except Exception as exc:
                    tool_result = {"success": False, "error": str(exc)}

                executed.append({"tool": name, "success": tool_result["success"]})
                messages.append({
                    "role": "tool",
                    "tool_call_id": call.id,
                    "content": json.dumps(tool_result, ensure_ascii=False, default=str),
                })

        return {
            "success": False,
            "response": (
                "I reached the maximum number of tool-calling rounds. "
                "Please narrow the request and try again."
            ),
            "tools_executed": executed,
        }
