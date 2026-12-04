import csv
import shutil
from datetime import date, timedelta
from pathlib import Path

import pytest

from Procurement.tools import milestone_1_tools as m1
from Procurement.tools import milestone_2_tools as m2


PROJECT_DIR = Path(__file__).resolve().parents[2]
SOURCE_DATASET = PROJECT_DIR / "dataset"


@pytest.fixture
def isolated_dataset(tmp_path, monkeypatch):
    test_dataset = tmp_path / "dataset"
    shutil.copytree(SOURCE_DATASET, test_dataset)
    monkeypatch.setattr(m1, "DATA_DIR", test_dataset)
    return test_dataset


def read_rows(dataset: Path, filename: str):
    with (dataset / filename).open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def test_dataset_has_required_procurement_files(isolated_dataset):
    required = {
        "suppliers.csv", "supplier_products.csv", "products.csv",
        "employees.csv", "purchase_requests.csv", "purchase_orders.csv",
        "purchase_order_lines.csv", "inventory_balance.csv",
        "goods_receipts.csv", "audit_events.csv",
    }
    assert required.issubset({p.name for p in isolated_dataset.glob("*.csv")})


def test_search_products_finds_real_dataset_records(isolated_dataset):
    result = m1.search_products("Product 001")
    assert result["success"] is True
    assert result["count"] >= 1
    assert result["products"][0]["sku"] == "SKU-001"
    assert result["products"][0]["offers"]


def test_get_supplier_products_reads_real_supplier_catalog(isolated_dataset):
    result = m1.get_supplier_products("SUP-001")
    assert result["success"] is True
    assert result["count"] > 0
    assert all("unit_price" in item for item in result["products"])


def test_compare_suppliers_returns_valid_ranked_options(isolated_dataset):
    result = m2.compare_suppliers("SKU-001", 100)
    assert result["success"] is True
    assert result["sku"] == "SKU-001"
    assert result["suppliers"]
    eligible = [x for x in result["suppliers"] if x["quantity_eligible"]]
    if eligible:
        assert result["recommended_supplier"] == eligible[0]


def test_purchase_plan_uses_dataset(isolated_dataset):
    result = m2.generate_purchase_plan()
    assert result["success"] is True
    assert "items" in result
    assert "formula" in result["planning_rules"]


def test_create_purchase_request_writes_open_request_and_audit(isolated_dataset):
    result = m1.create_purchase_request(
        requested_by="EMP-001",
        sku="SKU-001",
        quantity=7,
        required_date=(date.today() + timedelta(days=14)).isoformat(),
    )
    assert result["purchase_request"]["status"] == "open"
    assert result["purchase_request"]["quantity"] == "7"
    assert any(r["purchase_request_id"] == result["purchase_request"]["purchase_request_id"]
               for r in read_rows(isolated_dataset, "purchase_requests.csv"))
    assert any(r["tool"] == "create_purchase_request"
               for r in read_rows(isolated_dataset, "audit_events.csv"))


def test_create_supplier_uses_next_id_without_overwriting(isolated_dataset):
    before = len(read_rows(isolated_dataset, "suppliers.csv"))
    result = m1.create_supplier(
        supplier_name="Unit Test Supplier",
        country="Egypt",
        rating=4.2,
        reliability_score=0.9,
        quality_score=0.95,
    )
    assert result["supplier"]["supplier_id"] == "SUP-010"
    assert len(read_rows(isolated_dataset, "suppliers.csv")) == before + 1


def test_create_purchase_order_draft_validates_and_writes(isolated_dataset):
    offers = read_rows(isolated_dataset, "supplier_products.csv")
    suppliers = {r["supplier_id"]: r for r in read_rows(isolated_dataset, "suppliers.csv")}
    products = {r["sku"]: r for r in read_rows(isolated_dataset, "products.csv")}
    offer = next(
        r for r in offers
        if r["supplier_id"] in suppliers
        and suppliers[r["supplier_id"]]["active"].lower() == "true"
        and r["available"].lower() == "true"
        and r["sku"] in products
        and products[r["sku"]]["active"].lower() == "true"
    )
    qty = int(offer["moq"])
    result = m2.create_purchase_order_draft(
        supplier_id=offer["supplier_id"],
        items=[{"sku": offer["sku"], "quantity": qty}],
        created_by="EMP-001",
    )
    po = result["purchase_order"]
    assert po["status"] == "draft"
    assert po["total_amount"] > 0
    assert any(r["po_id"] == po["po_id"] for r in read_rows(isolated_dataset, "purchase_orders.csv"))
    assert any(r["po_id"] == po["po_id"] for r in read_rows(isolated_dataset, "purchase_order_lines.csv"))


def test_supplier_scores_reject_percent_scale(isolated_dataset):
    with pytest.raises(ValueError, match="reliability_score must be between 0 and 1"):
        m1.create_supplier(
            supplier_name="Invalid Score Supplier",
            country="Egypt",
            reliability_score=90,
            quality_score=0.9,
        )
