import sys
sys.path.append('Procurement')
from agent import ProcurementAgent

def test_agent_import():
    assert ProcurementAgent is not None
