# Mariam E. — SmartERP Inventory Tasks

This folder contains a standalone implementation of the Inventory responsibilities assigned to **Mariam E.** in `MEMBER-TASKS.pdf`.

## Included deliverables

| Assignment | File / implementation |
|---|---|
| `forecastproductdemand()` | `inventory/tools.py` |
| `predictstockoutrisk()` | `inventory/tools.py` |
| `get_stock_availability()` | `inventory/tools.py` |
| `optimizereplenishmentplan()` | `inventory/tools.py` |
| `calculate_available_reserved()` | `inventory/tools.py` |
| `track_goods_receipts()` | `inventory/tools.py` |
| Inventory Agent tool aggregation | `inventory/agent.py` |
| Inventory dashboard + demand / stockout charts | `dashboard.py` |

The `data/` folder contains the relevant SmartERP sample CSVs supplied with the project: sales history, inventory balances, products, supplier products, goods receipts, purchase order lines, purchase orders, and warehouses.

## Setup (Windows PowerShell)

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

## Run tests

```powershell
python -m pytest -q
```

## Run dashboard

```powershell
streamlit run dashboard.py
```

## Example: call a tool

```python
import pandas as pd
from inventory import forecastproductdemand

sales = pd.read_csv("data/sales_history.csv")
result = forecastproductdemand(sales, forecast_days=30, sku="SKU-001")
print(result)
```

## Important integration note

The project files supplied for this preparation included the task/data documents and CSV dataset, but not the target backend repository or its existing database, API, authentication, audit-log, and agent interfaces. Therefore these tools are implemented as typed, DataFrame-based Python functions with validation and structured dictionary responses. `InventoryAgent` groups the six assigned tools behind one framework-neutral interface. When the actual repository's interfaces are available, connect these functions to its database/session and tool-registration conventions rather than duplicating or replacing the team's shared infrastructure.

The forecasting method is an explainable baseline (weekday seasonal average plus a bounded recent trend), not a claim of a production-validated ML model. Evaluate forecast error on a holdout period before presenting it as a final predictive model.
