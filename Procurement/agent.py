"""LLM-powered Procurement Agent using six deterministic tools."""

from __future__ import annotations

import json
import os
from typing import Any
from dotenv import load_dotenv
from groq import Groq

from tools.milestone_1_tools import (
    create_purchase_request,
    create_supplier,
    get_supplier_products
)

from tools.milestone_2_tools import (
    compare_suppliers,
    create_purchase_order_draft,
    generate_purchase_plan
)

load_dotenv()


FUNCTIONS = {
    "create_supplier": create_supplier,
    "get_supplier_products": get_supplier_products,
    "create_purchase_request": create_purchase_request,
    "compare_suppliers": compare_suppliers,
    "generate_purchase_plan": generate_purchase_plan,
    "create_purchase_order_draft": create_purchase_order_draft,
}


TOOL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "create_supplier",
            "description": "Create a supplier record. Use only when the user explicitly asks to add a supplier.",
            "parameters": {
                "type": "object",
                "properties": {
                    "supplier_name": {"type": "string"},
                    "country": {"type": "string"},
                    "rating": {"type": "number", "default": 0},
                    "reliability_score": {"type": "number", "default": 0},
                    "quality_score": {"type": "number", "default": 0}
                },
                "required": [
                    "supplier_name",
                    "country"
                ],
                "additionalProperties": False
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "get_supplier_products",
            "description": "List the active supplier's products, prices, MOQ and lead times.",
            "parameters": {
                "type": "object",
                "properties": {
                    "supplier_id": {"type": "string"}
                },
                "required": ["supplier_id"],
                "additionalProperties": False
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "create_purchase_request",
            "description": "Create an OPEN purchase request; it does not approve it.",
            "parameters": {
                "type": "object",
                "properties": {
                    "requested_by": {"type": "string"},
                    "sku": {"type": "string"},
                    "quantity": {"type": "integer"},
                    "required_date": {
                        "type": "string",
                        "description": "YYYY-MM-DD"
                    }
                },
                "required": [
                    "requested_by",
                    "sku",
                    "quantity",
                    "required_date"
                ],
                "additionalProperties": False
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "compare_suppliers",
            "description": "Compare available suppliers for a product SKU and quantity.",
            "parameters": {
                "type": "object",
                "properties": {
                    "sku": {"type": "string"},
                    "quantity": {"type": "integer"}
                },
                "required": [
                    "sku",
                    "quantity"
                ],
                "additionalProperties": False
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "generate_purchase_plan",
            "description": "Generate purchase recommendations using purchase requests, inventory and outstanding purchase orders. Takes no arguments.",
            "parameters": {
                "type": "object",
                "properties": {},
                "additionalProperties": False
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "create_purchase_order_draft",
            "description": "Create a DRAFT purchase order for a supplier. Never approves or sends it. Use only after user confirms supplier and item quantities.",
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
                                "quantity": {"type": "integer"}
                            },
                            "required": [
                                "sku",
                                "quantity"
                            ],
                            "additionalProperties": False
                        }
                    },
                    "created_by": {
                        "type": "string",
                        "default": "system"
                    }
                },
                "required": [
                    "supplier_id",
                    "items"
                ],
                "additionalProperties": False
            }
        }
    }
]


class ProcurementAgent:

    def __init__(self, model: str | None = None):

        api_key = os.getenv("GROQ_API_KEY")

        if not api_key:
            raise RuntimeError(
                "GROQ_API_KEY is missing. Add it to your dotenv file."
            )

        self.client = Groq(
            api_key=api_key
        )

        self.model = (
            model
            or os.getenv(
                "GROQ_MODEL",
                "llama-3.3-70b-versatile"
            )
        )

    def run(
        self,
        user_message: str
    ) -> dict[str, Any]:

        """Answer a procurement request and execute requested tools."""

        messages = [
            {
                "role": "system",
                "content": (
                    "You are the SmartERP Procurement Agent. "
                    "Help with supplier information, purchase requests, "
                    "supplier comparisons and purchase planning. "
                    "Use the provided tools for all data access and changes; "
                    "never invent records, prices, stock or IDs. "
                    "Ask for missing required details. "
                    "Never claim a purchase request is approved. "
                    "A purchase order tool creates a draft only: it does not "
                    "approve, submit or send the order. "
                    "Before creating a PO draft, obtain explicit user "
                    "confirmation of the supplier and item quantities. "
                    "Do not calculate or assert budget availability; "
                    "budget validation is not implemented in these tools. "
                    "Explain uncertainty and report tool errors clearly."
                )
            },
            {
                "role": "user",
                "content": user_message
            }
        ]

        executed = []

        for _ in range(5):

            response = self.client.chat.completions.create(
                model=self.model,
                messages=messages,
                tools=TOOL_SCHEMAS,
                tool_choice="auto",
                temperature=0,
            )

            message = response.choices[0].message

            if not message.tool_calls:

                return {
                    "success": True,
                    "response": message.content or "",
                    "tools_executed": executed
                }

            messages.append(message)

            for call in message.tool_calls:

                name = call.function.name

                try:

                    if name not in FUNCTIONS:
                        raise ValueError(
                            f"Tool {name} is not available."
                        )

                    arguments = json.loads(
                        call.function.arguments or "{}"
                    )

                    result = FUNCTIONS[name](**arguments)

                    tool_result = {
                        "success": True,
                        "result": result
                    }

                except Exception as exc:

                    tool_result = {
                        "success": False,
                        "error": str(exc)
                    }

                executed.append({
                    "tool": name,
                    "success": tool_result["success"]
                })

                messages.append({
                    "role": "tool",
                    "tool_call_id": call.id,
                    "content": json.dumps(
                        tool_result,
                        ensure_ascii=False,
                        default=str
                    )
                })

        return {
            "success": False,
            "response": (
                "I reached the tool-call limit. "
                "Please narrow the request."
            ),
            "tools_executed": executed
        }