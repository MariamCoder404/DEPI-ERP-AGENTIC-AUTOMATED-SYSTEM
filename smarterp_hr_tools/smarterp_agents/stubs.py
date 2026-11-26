"""PLACEHOLDER agents so the Orchestrator can route today. Each teammate replaces their stub with the
real agent via `orchestrator.register(RealAgent(...))` (same `name`) - nothing else changes.
Names/owners come from the milestone plan; ask the team to confirm them (Finance has no owner yet)."""
from .contracts import AgentRequest, BaseAgent, CallerContext, StructuredResult


class StubAgent(BaseAgent):
    def __init__(self, name, description, keywords, id_prefixes=(), owner=""):
        self.name, self.description = name, description
        self.keywords, self.id_prefixes, self.owner = tuple(keywords), tuple(id_prefixes), owner

    def run(self, request: AgentRequest, ctx) -> StructuredResult:
        try:
            caller = ctx if isinstance(ctx, CallerContext) else CallerContext(**ctx)
        except Exception:
            return StructuredResult(agent=self.name, status="error", error_code="UNVERIFIED_CALLER",
                                    message="Caller context is missing or invalid.", correlation_id="unverified")
        return StructuredResult(
            agent=self.name, status="success", correlation_id=caller.correlation_id,
            message=f"[STUB:{self.name}] would handle: {request.task[:120]}",
            data={"stub": True, "owner": self.owner},
            warnings=[f"'{self.name}' is a stub - the real agent has not been integrated yet."],
            metadata={"stub": True})


def default_stubs() -> list:
    return [
        StubAgent("inventory", "Stock levels, forecasts, stock-out risk, replenishment.",
                  ("inventory", "stock", "warehouse", "sku", "forecast", "replenish", "reorder", "demand",
                   "مخزون", "مخزن"), ("SKU-", "WH-"), owner="Mariam E."),
        StubAgent("procurement", "Suppliers, purchase requests/plans/orders, supplier comparison.",
                  ("supplier", "suppliers", "purchase", "procurement", "vendor", "مورد", "مشتريات"),
                  ("PO-", "SUP-"), owner="Hossam"),
        StubAgent("finance", "Budgets, invoices, payments, expenses, reconciliation, cash flow.",
                  ("finance", "budget", "invoice", "payment", "expense", "reconcile", "cash flow", "ميزانية", "فاتورة"),
                  ("INV-",), owner="(unassigned)"),
        StubAgent("knowledge_document", "Company policies, contracts, document extraction/matching.",
                  ("policy", "policies", "contract", "document", "compliance", "clause", "سياسة", "عقد"),
                  ("POL-", "DOC-"), owner="Abdelrahman"),
        StubAgent("sales", "Quotations, sales orders, pricing, fulfilment.",
                  ("sales", "quotation", "quote", "customer", "discount", "مبيعات", "عميل"),
                  ("SO-", "QT-"), owner="Alaa"),
        StubAgent("analytics", "Revenue and performance analytics, sales reports.",
                  ("revenue", "analytics", "kpi", "trend", "إيرادات"), (), owner="Alaa"),
    ]
