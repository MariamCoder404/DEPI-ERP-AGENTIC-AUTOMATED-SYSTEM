"""get_supplier, get_purchase_order_status, update_order_status."""
from typing import Literal, Optional

from pydantic import Field, model_validator

from .. import config
from ..core import (ErrorCode, OrderId, StrictModel, SupId, ToolError, ToolOutput, tool)

ALL_ROLES = ("employee", "manager", "approver")
PROC = "Procurement Agent"

PO_STATUSES = {"draft", "pending_approval", "approved", "rejected", "received"}
SO_STATUSES = {"confirmed", "processing", "shipped", "delivered"}
# Allowed state machine (inferred from dataset statuses - confirm with team)
TRANSITIONS = {
    "purchase": {"draft": {"pending_approval"},
                 "pending_approval": {"approved", "rejected"},
                 "approved": {"received"},
                 "rejected": set(), "received": set()},
    "sales": {"confirmed": {"processing"}, "processing": {"shipped"},
              "shipped": {"delivered"}, "delivered": set()},
}


# ------------------------------------------------------------------ get_supplier
class GetSupplierInput(StrictModel):
    supplier_id: Optional[SupId] = None
    supplier_name: Optional[str] = Field(default=None, min_length=2, max_length=100)
    include_products: bool = False

    @model_validator(mode="after")
    def _exactly_one(self):
        if (self.supplier_id is None) == (self.supplier_name is None):
            raise ValueError("provide exactly one of supplier_id or supplier_name")
        return self


@tool("get_supplier", GetSupplierInput, ALL_ROLES, agent=PROC)
def get_supplier(db, caller, a: GetSupplierInput) -> ToolOutput:
    if a.supplier_id:
        s = db.one("SELECT * FROM suppliers WHERE supplier_id = ?", (a.supplier_id,))
    else:
        s = db.one("SELECT * FROM suppliers WHERE lower(supplier_name) = lower(?)",
                   (a.supplier_name,))
    if not s:
        raise ToolError(ErrorCode.NOT_FOUND, "Supplier not found.")
    s["active"] = bool(s["active"])
    products = db.query("SELECT sku, unit_price, moq, lead_time_days, quality_score, available "
                        "FROM supplier_products WHERE supplier_id = ? ORDER BY sku",
                        (s["supplier_id"],))
    for p in products:
        p["available"] = bool(p["available"])
    data = {"supplier": s, "products_count": len(products)}
    if a.include_products:
        data["products"] = products
    return ToolOutput(data=data, message="Supplier found.",
                      warnings=[] if s["active"] else ["Supplier is inactive."],
                      evidence=[f"suppliers:{s['supplier_id']}"])


# ------------------------------------------------------------------ shared PO helpers
def po_total(db, po_id: str) -> float:
    r = db.one("SELECT COALESCE(SUM(quantity * unit_price), 0) AS t "
               "FROM purchase_order_lines WHERE po_id = ?", (po_id,))
    return round(float(r["t"]), 2)


def po_receipts(db, po_id: str) -> dict:
    rows = db.query("SELECT sku, SUM(received_quantity) AS q FROM goods_receipts "
                    "WHERE po_id = ? GROUP BY sku", (po_id,))
    return {r["sku"]: r["q"] for r in rows}


# ------------------------------------------------------------------ get_purchase_order_status
class GetPOStatusInput(StrictModel):
    po_id: OrderId

    @model_validator(mode="after")
    def _is_po(self):
        if not self.po_id.startswith("PO-"):
            raise ValueError("po_id must look like PO-001")
        return self


@tool("get_purchase_order_status", GetPOStatusInput, ALL_ROLES, agent=PROC)
def get_purchase_order_status(db, caller, a: GetPOStatusInput) -> ToolOutput:
    po = db.one("SELECT p.*, s.supplier_name FROM purchase_orders p "
                "LEFT JOIN suppliers s ON s.supplier_id = p.supplier_id WHERE p.po_id = ?",
                (a.po_id,))
    if not po:
        raise ToolError(ErrorCode.ORDER_NOT_FOUND, f"Purchase order {a.po_id} not found.")
    received = po_receipts(db, a.po_id)
    lines = []
    for l in db.query("SELECT * FROM purchase_order_lines WHERE po_id = ? ORDER BY line_number",
                      (a.po_id,)):
        rq = received.get(l["sku"], 0)
        lines.append({"line_number": l["line_number"], "sku": l["sku"],
                      "ordered_quantity": l["quantity"], "received_quantity": rq,
                      "unit_price": l["unit_price"],
                      "line_total": round(l["quantity"] * l["unit_price"], 2),
                      "fully_received": rq >= l["quantity"]})
    ordered = sum(l["ordered_quantity"] for l in lines)
    got = sum(min(l["received_quantity"], l["ordered_quantity"]) for l in lines)
    total = po_total(db, a.po_id)
    apr = db.one("SELECT * FROM approval_requests WHERE related_id = ? "
                 "ORDER BY created_at DESC, approval_request_id DESC", (a.po_id,))
    warnings = []
    if po["status"] == "received" and not received:
        warnings.append("Status is 'received' but no goods receipts are recorded.")
    if po["status"] == "approved" and not po["approved_by"]:
        warnings.append("Status is 'approved' but approved_by is empty.")
    return ToolOutput(
        data={"po_id": a.po_id, "status": po["status"],
              "supplier": {"supplier_id": po["supplier_id"], "supplier_name": po["supplier_name"]},
              "created_at": po["created_at"], "approved_by": po["approved_by"],
              "total_amount": total,
              "requires_manager_approval": total > config.PO_MANAGER_APPROVAL_LIMIT,
              "lines": lines,
              "receipt_progress": round(got / ordered, 4) if ordered else 0.0,
              "fully_received": bool(lines) and all(l["fully_received"] for l in lines),
              "approval_request": apr,
              "allowed_next_statuses": sorted(TRANSITIONS["purchase"].get(po["status"], set()))},
        message="Purchase order status retrieved.", warnings=warnings,
        evidence=[f"purchase_orders:{a.po_id}"])


# ------------------------------------------------------------------ update_order_status
class UpdateOrderStatusInput(StrictModel):
    order_type: Literal["purchase", "sales"]
    order_id: OrderId
    new_status: str = Field(min_length=3, max_length=30)
    reason: Optional[str] = Field(default=None, max_length=500)
    expected_current_status: Optional[str] = Field(default=None, max_length=30)

    @model_validator(mode="after")
    def _normalise(self):
        prefix = "PO-" if self.order_type == "purchase" else "SO-"
        if not self.order_id.startswith(prefix):
            raise ValueError(f"order_id must start with {prefix} for order_type='{self.order_type}'")
        self.new_status = self.new_status.strip().lower()
        if self.expected_current_status:
            self.expected_current_status = self.expected_current_status.strip().lower()
        return self


def _check_approval_rights(db, caller, order: dict, new_status: str, reason: Optional[str]):
    if caller.role not in ("manager", "approver"):
        raise ToolError(ErrorCode.PERMISSION_DENIED,
                        "Only managers or approvers can approve/reject purchase orders.")
    apr = db.one("SELECT requested_by FROM approval_requests WHERE related_id = ? "
                 "AND status = 'pending'", (order["po_id"],))
    if apr and apr["requested_by"] == caller.user_id:
        raise ToolError(ErrorCode.SELF_APPROVAL_FORBIDDEN,
                        "You cannot approve or reject a request you submitted yourself.")
    total = po_total(db, order["po_id"])
    if total > config.PO_MANAGER_APPROVAL_LIMIT and caller.role != "manager":
        raise ToolError(ErrorCode.APPROVAL_REQUIRED,
                        f"PO total {total:,.2f} exceeds {config.PO_MANAGER_APPROVAL_LIMIT:,} "
                        "(POL-001): a manager must approve.",
                        details={"total_amount": total, "required_role": "manager"},
                        status="approval_required")
    if new_status == "rejected" and not reason:
        raise ToolError(ErrorCode.VALIDATION_ERROR, "A reason is required to reject a purchase order.",
                        details=[{"field": "reason", "message": "required when rejecting"}])


@tool("update_order_status", UpdateOrderStatusInput, ALL_ROLES, agent=PROC, write=True)
def update_order_status(db, caller, a: UpdateOrderStatusInput) -> ToolOutput:
    table, idcol = (("purchase_orders", "po_id") if a.order_type == "purchase"
                    else ("sales_orders", "sales_order_id"))
    order = db.one(f"SELECT * FROM {table} WHERE {idcol} = ?", (a.order_id,))
    if not order:
        raise ToolError(ErrorCode.ORDER_NOT_FOUND, f"Order {a.order_id} not found.")
    old, new = order["status"], a.new_status
    valid = PO_STATUSES if a.order_type == "purchase" else SO_STATUSES
    if new not in valid:
        raise ToolError(ErrorCode.INVALID_STATUS, f"'{new}' is not a valid {a.order_type} status.",
                        details={"valid_statuses": sorted(valid)})
    if a.expected_current_status and a.expected_current_status != old:
        raise ToolError(ErrorCode.STATE_CONFLICT,
                        f"Order is '{old}', not '{a.expected_current_status}' (changed by someone else?).",
                        details={"current_status": old})
    if new == old:
        return ToolOutput(data={"order_id": a.order_id, "order_type": a.order_type,
                                "old_status": old, "new_status": new, "changed": False},
                          message="Order is already in that status.", audit_action="noop")
    allowed = TRANSITIONS[a.order_type].get(old, set())
    if new not in allowed:
        raise ToolError(ErrorCode.INVALID_TRANSITION, f"Cannot move {old} -> {new}.",
                        details={"allowed_next_statuses": sorted(allowed)})

    approved_by = order.get("approved_by")
    if a.order_type == "purchase":
        if new in ("approved", "rejected"):
            _check_approval_rights(db, caller, order, new, a.reason)
            db.execute("UPDATE approval_requests SET status = ? WHERE related_id = ? "
                       "AND status = 'pending'", (new, a.order_id))
            if new == "approved":
                approved_by = caller.user_id
        elif new == "received" and not po_receipts(db, a.order_id):
            raise ToolError(ErrorCode.RECEIPT_REQUIRED,
                            "No goods receipts recorded for this PO; record a receipt first.")
        elif new == "pending_approval" and not db.one(
                "SELECT 1 FROM approval_requests WHERE related_id = ? AND status = 'pending'",
                (a.order_id,)):
            n = db.one("SELECT COUNT(*) AS n FROM approval_requests")["n"]
            db.execute("INSERT INTO approval_requests (approval_request_id, action_type, related_id,"
                       " requested_by, status, payload_version, created_at) "
                       "VALUES (?,?,?,?,?,?,?)",
                       (f"APR-{n + 1:03d}", "create_purchase_order", a.order_id, caller.user_id,
                        "pending", "v1", config.today().isoformat()))
        n_changed = db.execute("UPDATE purchase_orders SET status = ?, approved_by = ? "
                               "WHERE po_id = ? AND status = ?", (new, approved_by, a.order_id, old))
    else:
        n_changed = db.execute("UPDATE sales_orders SET status = ? WHERE sales_order_id = ? "
                               "AND status = ?", (new, a.order_id, old))
    if n_changed != 1:      # optimistic-lock failure -> rolled back by the decorator
        raise ToolError(ErrorCode.STATE_CONFLICT, "Order changed while updating; please retry.")
    return ToolOutput(
        data={"order_id": a.order_id, "order_type": a.order_type, "old_status": old,
              "new_status": new, "changed": True, "approved_by": approved_by,
              "reason": a.reason},
        message=f"Order {a.order_id}: {old} -> {new}.", audit_action=f"{old}->{new}",
        evidence=[f"{table}:{a.order_id}"])
