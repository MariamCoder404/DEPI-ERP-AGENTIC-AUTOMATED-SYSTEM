"""Make department packages importable during the unified test run."""
import sys
from pathlib import Path
ROOT=Path(__file__).resolve().parent
for folder in (ROOT, ROOT/'HR', ROOT/'Procurement', ROOT/'Inventory', ROOT/'Sales', ROOT/'Knowledge_Document'):
    if str(folder) not in sys.path: sys.path.insert(0,str(folder))
