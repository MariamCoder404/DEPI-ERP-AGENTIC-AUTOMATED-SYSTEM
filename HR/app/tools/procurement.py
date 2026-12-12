"""Procurement tools: get_supplier, get_purchase_order_status, update_order_status."""
from app import config
from app.registry import ToolContext
from app.schemas import (CallerContext, ErrorCode, GetPurchaseOrderStatusInput, GetSupplierInput,
                         ToolException, UpdateOrderStatusInput)

DENIED = ErrorCode.PERMISSION_DENIED
APPROVAL_LIMIT = 50_000      # POL-001: purchase orders above this need manager approval

# current status -> {new status: kind of permission needed}
#   "approve" = manager or approver     "operate" = approver or Procurement manager
TRANSITIONS = {
    "draft": {"pending_approval": "operate", "rejected": "operate"},
    "pending_approval": {"approved": "approve", "rejected": "approve"},
    "approved": {"received": "operate"},
}


def _po_total(lines: list[dict]) -> float:
    return round(sum(float(l["quantity"]) * float(l["unit_price"]) for l in lines), 2)


# ----------------------------- Milestone 1 --------------------------------- #
def get_supplier(ctx: ToolContext, caller: CallerContext, a: GetSupplierInput, dry_run: bool) -> dict:
    suppliers = ctx.store.read("suppliers")
    if a.supplier_id:
        hits = [s for s in suppliers if s["supplier_id"] == a.supplier_id]
    else:
        hits = [s for s in suppliers if a.name.lower() in s["supplier_name"].lower()]
    if not hits:
        raise ToolException(ErrorCode.NOT_FOUND, "No supplier matches your request.")

    products = ctx.store.read("supplier_products")
    out = []
    for s in hits[:config.MAX_LIST_RESULTS]:
        offers = [p for p in products if p["supplier_id"] == s["supplier_id"]]
        leads = [float(p["lead_time_days"]) for p in offers]
        out.append({
            "supplier_id": s["supplier_id"], "supplier_name": s["supplier_name"], "country": s["country"],
            "rating": float(s["rating"]), "reliability_score": float(s["reliability_score"]),
            "quality_score": float(s["quality_score"]), "active": s["active"] == "True",
            "products_offered": len(offers),
            "avg_lead_time_days": round(sum(leads) / len(leads), 1) if leads else None,
        })
    return {"count": len(out), "suppliers": out}


def get_purchase_order_status(ctx: ToolContext, caller: CallerContext,
                              a: GetPurchaseOrderStatusInput, dry_run: bool) -> dict:
    orders = ctx.store.read("purchase_orders")
    hits = [o for o in orders
            if (not a.po_id or o["po_id"] == a.po_id)
            and (not a.status or o["status"] == a.status)
            and (not a.supplier_id or o["supplier_id"] == a.supplier_id)]
    if not hits:
        raise ToolException(ErrorCode.NOT_FOUND, "No purchase order matches your request.")

    suppliers = {s["supplier_id"]: s["supplier_name"] for s in ctx.store.read("suppliers")}
    lines = ctx.store.read("purchase_order_lines")
    requests = {r["related_id"]: r for r in ctx.store.read("approval_requests")}
    out = []
    for o in hits[:config.MAX_LIST_RESULTS]:
        po_lines = [l for l in lines if l["po_id"] == o["po_id"]]
        total = _po_total(po_lines)
        item = {"po_id": o["po_id"], "status": o["status"], "supplier_id": o["supplier_id"],
                "supplier_name": suppliers.get(o["supplier_id"], "Unknown"), "created_at": o["created_at"],
                "approved_by": o["approved_by"] or None, "line_count": len(po_lines),
                "total_amount": total, "requires_manager_approval": total > APPROVAL_LIMIT}
        req = requests.get(o["po_id"])
        if req:
            item["approval_request"] = {"id": req["approval_request_id"], "status": req["status"],
                                        "requested_by": req["requested_by"]}
        if a.po_id:
            item["lines"] = [{"sku": l["sku"], "quantity": int(l["quantity"]),
                              "unit_price": float(l["unit_price"])} for l in po_lines]
        out.append(item)
    return {"count": len(hits), "shown": len(out), "purchase_orders": out}


# ----------------------------- Milestone 2 --------------------------------- #
def update_order_status(ctx: ToolContext, caller: CallerContext, a: UpdateOrderStatusInput, dry_run: bool) -> dict:
    po = ctx.store.find("purchase_orders", "po_id", a.po_id)
    if not po:
        raise ToolException(ErrorCode.NOT_FOUND, f"Purchase order {a.po_id} was not found.")
    current = po["status"]
    if a.new_status == current:
        raise ToolException(ErrorCode.CONFLICT, f"{a.po_id} is already '{current}'.")

    allowed = TRANSITIONS.get(current, {})
    kind = allowed.get(a.new_status)
    if kind is None:
        options = ", ".join(allowed) or "none (final state)"
        raise ToolException(ErrorCode.INVALID_STATE,
                            f"Cannot move {a.po_id} from '{current}' to '{a.new_status}'. Allowed: {options}.")

    if kind == "approve" and caller.role not in ("manager", "approver"):
        raise ToolException(DENIED, "Only a manager or approver can approve/reject a purchase order.")
    if kind == "operate" and not (caller.role == "approver" or caller.is_procurement_manager):
        raise ToolException(DENIED, "Only an approver or the Procurement manager can do this transition.")
    if a.new_status == "rejected" and not a.reason:
        raise ToolException(ErrorCode.VALIDATION_ERROR, "A reason is required when rejecting a purchase order.")

    request = next((r for r in ctx.store.read("approval_requests") if r["related_id"] == a.po_id), None)
    if kind == "approve" and request and request["requested_by"] == caller.employee_id:
        raise ToolException(DENIED, "Segregation of duties: you cannot approve/reject a request you created.")

    summary = f"Change {a.po_id} status '{current}' -> '{a.new_status}'" + (f" (reason: {a.reason})" if a.reason else "")
    changes = {"status": {"from": current, "to": a.new_status}}
    if dry_run:
        return {"summary": summary, "changes": changes}

    updates = {"status": a.new_status}
    if a.new_status == "approved":
        updates["approved_by"] = caller.employee_id
    fresh = ctx.store.update_row("purchase_orders", "po_id", a.po_id, updates)
    if kind == "approve" and request:                       # keep approval_requests in sync
        ctx.store.update_row("approval_requests", "related_id", a.po_id, {"status": a.new_status})
    verified = fresh is not None and all(fresh[k] == v for k, v in updates.items())
    return {"summary": summary, "changes": changes, "po_id": a.po_id,
            "new_status": a.new_status, "verified": verified}
