ENVELOPE_KEYS = {"tool", "status", "data", "message", "error_code", "details", "warnings",
                 "evidence", "correlation_id", "timestamp"}


def ok(r):
    assert r["status"] == "success", r
    assert r["error_code"] is None
    return r["data"]


def err(r, code, status="error"):
    assert r["status"] == status, r
    assert r["error_code"] == code, r
    assert r["data"] is None
    return r


def fields_in_error(r):
    return {d["field"] for d in r["details"]}
