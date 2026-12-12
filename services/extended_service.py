"""Deterministic read/report tools for SmartERP capabilities missing from agent registries."""
from __future__ import annotations
import json, re, uuid
from datetime import datetime
from pathlib import Path
import pandas as pd
from config.settings import DATASET_DIR, ROOT_DIR

DEPT_ALIASES = {
    "sales":"DPT-01", "procurement":"DPT-02", "purchasing":"DPT-02",
    "inventory":"DPT-03", "warehouse":"DPT-03", "warehousing":"DPT-03",
    "finance":"DPT-04", "financial":"DPT-04", "hr":"DPT-05",
    "human resources":"DPT-05", "operations":"DPT-06",
}
def _df(name):
    p=DATASET_DIR/f"{name}.csv"
    if not p.exists(): return pd.DataFrame()
    return pd.read_csv(p).fillna("")
def resolve_department(value):
    if not value: return None
    v=str(value).strip()
    if re.fullmatch(r"DPT-\d{2}",v,re.I): return v.upper()
    alias=DEPT_ALIASES.get(v.casefold())
    if alias: return alias
    d=_df("departments")
    match=d[d.department_name.astype(str).str.casefold()==v.casefold()]
    return str(match.iloc[0].department_id) if not match.empty else None
def _role(user): return (user.role or "").lower()
def _dept(user): return (user.department_id or "").upper()
def _manager_of(user, dept): return _role(user)=="manager" and _dept(user)==dept
def _hr(user): return _manager_of(user,"DPT-05")
def _admin(user): return _role(user)=="admin" and user.employee_id=="SYSTEM"
def _require(user, allowed, message="Access denied."):
    if not (_admin(user) or allowed): raise PermissionError(message)

def list_products(user, query=None, in_stock=False, sku=None, limit=100):
    _require(user, _manager_of(user,"DPT-02") or _manager_of(user,"DPT-03"),
             "Product catalog access is restricted to Procurement and Inventory managers.")
    products=_df("products")
    if sku: products=products[products.sku.astype(str).str.casefold()==sku.casefold()]
    if query:
        q=query.casefold()
        mask=products.astype(str).apply(lambda c:c.str.casefold().str.contains(q,regex=False)).any(axis=1)
        products=products[mask]
    products=products[products.active.astype(str).str.lower().isin(["true","1"])]
    if in_stock:
        inv=_df("inventory_balance")
        if inv.empty: raise ValueError("Inventory balance dataset is unavailable.")
        inv["available_quantity"]=pd.to_numeric(inv.on_hand_quantity,errors="coerce").fillna(0)-pd.to_numeric(inv.reserved_quantity,errors="coerce").fillna(0)
        agg=inv.groupby("sku",as_index=False).agg(on_hand_quantity=("on_hand_quantity","sum"),reserved_quantity=("reserved_quantity","sum"),available_quantity=("available_quantity","sum"))
        products=products.merge(agg,on="sku",how="inner")
        products=products[products.available_quantity>0]
    rec=products.head(max(1,min(int(limit),200))).to_dict("records")
    return {"success":True,"count":len(rec),"products":rec,"filtered_by_stock":in_stock}

def list_supplier_products(user, supplier_id=None, query=None, limit=100):
    _require(user,_manager_of(user,"DPT-02") or _manager_of(user,"DPT-03"),
             "Supplier-product catalog is restricted to Procurement and Inventory managers.")
    sp=_df("supplier_products"); sup=_df("suppliers"); prod=_df("products")
    if supplier_id: sp=sp[sp.supplier_id.astype(str).str.casefold()==supplier_id.casefold()]
    if query: sp=sp[sp.sku.astype(str).str.contains(query,case=False,regex=False)]
    sp=sp.merge(sup[["supplier_id","supplier_name","active"]],on="supplier_id",how="left")
    sp=sp.merge(prod[["sku","product_name","category"]],on="sku",how="left")
    sp=sp[(sp.active.astype(str).str.lower()=="true") & (sp.available.astype(str).str.lower()=="true")]
    rec=sp.head(max(1,min(int(limit),200))).to_dict("records")
    return {"success":True,"count":len(rec),"supplier_products":rec}

def get_invoice(user, invoice_id):
    _require(user,_manager_of(user,"DPT-04"),"Invoice records are restricted to Finance managers.")
    rows=_df("invoices"); found=rows[rows.invoice_id.astype(str).str.casefold()==invoice_id.casefold()]
    if found.empty: raise ValueError(f"Invoice {invoice_id} was not found.")
    return {"success":True,"invoice":found.iloc[0].to_dict()}

def get_leave_balance(user, employee_id=None):
    target=employee_id or user.employee_id
    _require(user,target==user.employee_id or _hr(user),"You may only view your own leave balance; HR may view all employees.")
    row=_df("leave_balances"); found=row[row.employee_id.astype(str).str.casefold()==target.casefold()]
    if found.empty: raise ValueError(f"No leave balance found for {target}.")
    return {"success":True,"leave_balance":found.iloc[0].to_dict()}

def list_purchase_requests(user, employee_id=None, status=None, limit=100):
    _require(user,_manager_of(user,"DPT-02") or _hr(user),"Purchase requests are restricted to Procurement managers and HR.")
    rows=_df("purchase_requests")
    if employee_id: rows=rows[rows.requested_by.astype(str).str.casefold()==employee_id.casefold()]
    if status: rows=rows[rows.status.astype(str).str.casefold()==status.casefold()]
    rec=rows.head(max(1,min(int(limit),200))).to_dict("records")
    return {"success":True,"count":len(rec),"purchase_requests":rec}

def attendance_report(user, employee_id=None, department_id=None):
    if employee_id:
        _require(user,_hr(user),"Individual attendance reports are restricted to HR.")
        emps=_df("employees")
        if not (emps.employee_id==employee_id).any(): raise ValueError(f"Employee {employee_id} was not found.")
        rows=_df("attendance"); rows=rows[rows.employee_id==employee_id]
        scope=employee_id
    else:
        emps=_df("employees")
        if department_id is None and _hr(user):
            ids=set(emps.employee_id)
            scope="All departments"
        else:
            dept=resolve_department(department_id) if department_id else _dept(user)
            _require(user,_hr(user) or _manager_of(user,dept),"You may only report on your own department.")
            ids=set(emps[emps.department_id==dept].employee_id)
            scope=dept
        rows=_df("attendance"); rows=rows[rows.employee_id.isin(ids)]
    if rows.empty: raise ValueError("No attendance records found for the requested scope.")
    total=len(rows); present=int((rows.status=="present").sum()); late=int((rows.status=="late").sum())
    report={"report_type":"attendance","scope":scope,"records":total,"present":present,
            "late":late,"absent":int((rows.status=="absent").sum()),
            "leave":int((rows.status=="leave").sum()),
            "attendance_rate_pct":round((present+late)*100/total,2)}
    out=ROOT_DIR/"output"/"reports"; out.mkdir(parents=True,exist_ok=True)
    path=out/f"attendance_{re.sub('[^A-Za-z0-9_-]','_',scope)}_{uuid.uuid4().hex[:8]}.json"
    report["generated_at"]=datetime.now().isoformat(timespec="seconds")
    path.write_text(json.dumps(report,indent=2),encoding="utf-8")
    report["report_file"]=str(path)
    return {"success":True,"report":report}


def get_business_counts(user, entity):
    entity=(entity or "").strip().lower()
    if entity in {"products","product","inventory"}:
        _require(user,_manager_of(user,"DPT-02") or _manager_of(user,"DPT-03"),
                 "Product counts are restricted to Procurement and Inventory managers.")
        df=_df("products")
        return {"success":True,"entity":"products","count":int(df[df.active.astype(str).str.lower().isin(["true","1"])].shape[0])}
    if entity in {"purchase_orders","purchase orders","orders","po"}:
        _require(user,_manager_of(user,"DPT-02") or _role(user)=="approver",
                 "Purchase-order counts are restricted to Procurement managers and approvers.")
        return {"success":True,"entity":"purchase_orders","count":int(len(_df("purchase_orders")))}
    if entity in {"suppliers","supplier"}:
        _require(user,_manager_of(user,"DPT-02"),"Supplier counts are restricted to Procurement managers.")
        return {"success":True,"entity":"suppliers","count":int(len(_df("suppliers")))}
    raise ValueError(f"Unsupported count category: {entity}")
