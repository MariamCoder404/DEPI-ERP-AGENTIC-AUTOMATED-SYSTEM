import os
import re
from typing import Any, Optional

import httpx
from pydantic import BaseModel, ValidationError, Field

from .tools.sales_tools import AGENT_TOOLS, TOOLS, Caller, ToolError, ToolResult, run_tool

class ToolPlan(BaseModel):
    tool: Optional[str] = None
    args: dict[str, Any] = Field(default_factory=dict)
    missing: Optional[str] = None   

class AgentReply(BaseModel):
    answer: str
    success: bool
    insufficient_evidence: bool
    tool_used: Optional[str] = None
    result: Optional[dict] = None


def llm_plan(agent: str, question: str) -> Optional[ToolPlan]:

    key = os.getenv("LLM_API_KEY")
    if not key:
        return None
    if agent not in AGENT_TOOLS:
        raise ValueError(f"Unknown agent: {agent}")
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

    def need(**fields):   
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
    except Exception as e:  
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


