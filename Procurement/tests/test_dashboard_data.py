from frontend.procurement_dashboard.data import (
    procurement_budgets,
    purchase_order_table,
    purchase_request_summary,
)


def test_purchase_order_table_includes_totals_and_status():
    rows = purchase_order_table()
    assert rows
    assert {"PO ID", "Supplier", "Status", "Total (EGP)"}.issubset(rows[0])
    assert all(row["Total (EGP)"] >= 0 for row in rows)


def test_budget_view_is_limited_to_procurement_department():
    rows = procurement_budgets()
    assert rows
    assert all(row["Department"] == "Procurement" for row in rows)
    assert all(row["Budget (EGP)"] >= 0 for row in rows)


def test_purchase_request_summary_counts_all_statuses():
    counts = purchase_request_summary()
    assert sum(counts.values()) > 0
    assert "open" in counts
