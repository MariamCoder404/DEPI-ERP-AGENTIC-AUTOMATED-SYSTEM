"""Interactive console:  python -m smarterp_agents.chat  [--user EMP-005] [--no-llm] [--verbose]

You type a request -> the Orchestrator routes it -> the HR agent asks the LLM which tools to use -> you see the
tool trace and the answer. Writes (create/update/assign...) ask for confirmation (/yes or /no)."""
import argparse
import json
import sys

from shared.hr_support.hr import CallerContext

from .app import App, build_app

HELP = """Commands:  /users  list employees you can log in as      /user EMP-001  switch user
           /yes  confirm the pending change    /no  cancel it       /verbose  toggle raw data
           /help  this text                    /quit  exit
Try:  show payroll and performance for EMP-002   |   what is my leave balance?   |   move EMP-002 to DPT-03
      (log in as a manager like EMP-005 to see everything; as EMP-001 to see employee permissions)"""


def render(res, verbose: bool = False) -> str:
    data = res.data or {}
    planner = res.metadata.get("planner")
    head = f"[{res.agent}] {res.status.upper()}"
    if res.error_code:
        head += f" ({res.error_code})"
    if planner:
        head += f"   planner={planner}"
    lines = [head]
    if data.get("answer"):
        lines += ["", data["answer"], ""]
    steps = data.get("steps") or []
    if steps:
        lines.append("Tools used:")
        for s in steps:
            lines.append(f"  {'OK ' if s['status'] == 'success' else 'ERR'} {s['tool']}: {s['message']}"
                         + (f"  [{s['error_code']}]" if s.get("error_code") else ""))
    elif res.status == "approval_required":
        lines.append(res.message)
        for a in data.get("pending_actions", []):
            lines.append(f"  * {a}")
        lines.append("Type /yes to confirm or /no to cancel.")
    elif res.message:
        lines.append(res.message)
    for w in res.warnings:
        lines.append(f"  ! {w}")
    if verbose and steps:
        lines += ["", json.dumps([{"tool": s["tool"], "data": s["data"]} for s in steps],
                                 ensure_ascii=False, indent=2, default=str)[:3000]]
    return "\n".join(lines)


class ChatSession:
    def __init__(self, app: App, verbose: bool = False):
        self.app, self.verbose, self.user, self.pending = app, verbose, None, None

    def users(self) -> str:
        rows = self.app.db.query("SELECT e.employee_id, e.full_name, e.role, d.department_name FROM employees e "
                                 "LEFT JOIN departments d ON d.department_id = e.department_id "
                                 "WHERE e.active = 1 ORDER BY e.employee_id")
        return "\n".join(f"  {r['employee_id']}  {r['role']:<9} {r['department_name']}" for r in rows)

    def login(self, emp_id: str) -> str:
        """In the real system the identity comes from the verified login (JWT); here it is read from employees.csv."""
        row = self.app.db.one("SELECT employee_id, role, department_id, active FROM employees WHERE employee_id = ?",
                              ((emp_id or "").strip().upper(),))
        if not row or not row["active"]:
            raise ValueError(f"No active employee '{emp_id}'. Type /users to see valid ids.")
        self.user, self.pending = row, None
        return f"Logged in as {row['employee_id']} (role={row['role']}, department={row['department_id']})"

    def _ctx(self) -> CallerContext:                 # fresh correlation id per message = one audit trace per request
        return CallerContext(user_id=self.user["employee_id"], role=self.user["role"],
                             department_id=self.user["department_id"])

    def send(self, text: str) -> str:
        res = self.app.orchestrator.handle({"task": text}, self._ctx())
        self.pending = None
        if res.status == "approval_required" and (res.data or {}).get("plan"):
            self.pending = (res.metadata.get("routing", {}).get("agent"), res.data["plan"])
        return render(res, self.verbose)

    def confirm(self) -> str:
        if not self.pending:
            return "Nothing to confirm."
        agent, plan = self.pending
        self.pending = None
        res = self.app.orchestrator.handle(
            {"task": "confirm", "params": {"agent": agent, "approved_plan": plan}}, self._ctx())
        return render(res, self.verbose)

    def cancel(self) -> str:
        had, self.pending = bool(self.pending), None
        return "Cancelled. Nothing was changed." if had else "Nothing to cancel."


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stdin):                       # Arabic text on Windows consoles
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description="SmartERP HR assistant (console)")
    ap.add_argument("--user", default="EMP-005", help="employee id to log in as (default EMP-005, an HR manager)")
    ap.add_argument("--no-llm", action="store_true", help="force limited rule-based mode")
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args(argv)

    app = build_app(use_llm=not args.no_llm)
    s = ChatSession(app, args.verbose)
    print("SmartERP assistant  (type /help)")
    print(f".env : {app.env_file or 'not found (copy .env.example to .env)'}")
    print(f"LLM  : {app.llm_status}" + ("" if app.llm else "   -> rule-based mode (limited). Add your key to .env"))
    try:
        print(s.login(args.user))
    except ValueError as e:
        print(e); return 1
    while True:
        try:
            text = input(f"\n{s.user['employee_id']}> ").strip()
        except (EOFError, KeyboardInterrupt):
            print(); return 0
        if not text:
            continue
        cmd, _, rest = text.partition(" ")
        try:
            if cmd in ("/quit", "/exit"): return 0
            elif cmd == "/help": print(HELP)
            elif cmd == "/users": print(s.users())
            elif cmd == "/user": print(s.login(rest))
            elif cmd == "/yes": print(s.confirm())
            elif cmd == "/no": print(s.cancel())
            elif cmd == "/verbose": s.verbose = not s.verbose; print(f"verbose={s.verbose}")
            elif cmd.startswith("/"): print("Unknown command. /help")
            else: print(s.send(text))
        except ValueError as e:
            print(e)


if __name__ == "__main__":
    raise SystemExit(main())
