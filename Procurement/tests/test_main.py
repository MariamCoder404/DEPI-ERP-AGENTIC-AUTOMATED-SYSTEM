import sys
sys.path.append('Procurement')
from fastapi.testclient import TestClient
from main import app

def test_home():
    client = TestClient(app)
    response = client.get('/')
    assert response.status_code == 200
    data = response.json()
    assert data.get('message') == 'SmartERP Procurement API is running'
    assert data.get('docs') == '/docs'
