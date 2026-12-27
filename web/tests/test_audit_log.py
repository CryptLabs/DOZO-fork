"""Every audited action can be chosen in the filter, and the workspace filter agrees with the Workspace column."""
import ast
from pathlib import Path
import sys
import tempfile
import unittest

WEB = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(WEB), str(WEB.parent)]
import audit_log
from accounts import Accounts
from resource_catalog import ResourceCatalog

# Values of a computed action that its module does not compare with a literal.
ALSO = {
    "access_gateway.py": {"prepare", "cancel"},
    "account_directory.py": {"create_team", "rename_team", "delete_team", "create_workspace", "rename_workspace",
                             "delete_workspace", "grant_workspace"},
    "adapter_api.py": {"restore"},
    "hub_api.py": {"import"},
}
# Literals of the same name that belong to reads and jobs, which write no audit event.
NOT_AUDITED = {"adapter_api.py": {"predict"}, "hub_api.py": {"file"}, "compute_api.py": {"start", "report"}}


def audited_actions(path):
    """Every action that one web module passes to _audit. A computed action takes each value of its variable part."""
    tree = ast.parse(path.read_text())
    values = set(ALSO.get(path.name, ()))
    for node in ast.walk(tree):
        if isinstance(node, ast.Compare) and ast.unparse(node.left) == "action":
            values |= {c.value for right in node.comparators for c in ast.walk(right)
                       if isinstance(c, ast.Constant) and isinstance(c.value, str)}
    values -= NOT_AUDITED.get(path.name, set())

    def texts(node):
        if isinstance(node, ast.Constant):
            return {node.value}
        if isinstance(node, ast.IfExp):
            return texts(node.body) | texts(node.orelse)
        if isinstance(node, ast.BinOp):
            return {left + right for left in texts(node.left) for right in texts(node.right)}
        if not values:
            raise AssertionError(f"List the values of {ast.unparse(node)} in {path.name}")
        return values

    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, "attr", getattr(node.func, "id", "")) == "_audit":
            action = node.args[2]
            # compute_api wraps the call once and passes its own parameter on.
            if not (path.name == "compute_api.py" and isinstance(action, ast.Name)):
                yield from texts(action)


class AuditLogTest(unittest.TestCase):
    def test_every_audited_action_has_a_label(self):
        actions = {action for path in WEB.glob("*.py") for action in audited_actions(path)}
        self.assertLessEqual({"sign_in", "admin_reset_mfa", "delete_adapter", "remove_workspace_wheel", "hub_import",
                              "hardware_save_device", "hardware_library_import", "compute_join", "compute_remove"}, actions)
        self.assertEqual(sorted(actions - set(audit_log.LABELS)), [])

    def test_workspace_filter_finds_adapter_and_wheel_events(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        accounts = Accounts(Path(temporary.name))
        catalog = ResourceCatalog(Path(temporary.name), accounts)
        inside = [("create_workspace", "alpha"), ("grant_workspace", "alpha/user/alice/editor"),
                  *((action + "_adapter", "alpha/gain/1.0.0") for action in ("register", "archive", "restore", "delete")),
                  ("install_workspace_wheel", "alpha/" + "a" * 64), ("remove_workspace_wheel", "alpha/" + "a" * 64)]
        with accounts.transaction() as db:
            db.execute("INSERT INTO workspaces(id,name) VALUES('alpha','Alpha lab')")
            for action, target in [*inside, ("delete_adapter", "alpha2/gain/1.0.0"), ("compute_remove", "alpha")]:
                accounts._audit(db, "admin", action, target)

        def events(**query):
            return audit_log.page(catalog.file, audit_log.parse(query), 100)["events"]

        found = events(workspace="alpha")
        self.assertEqual(sorted(e["action"] for e in found), sorted(action for action, _ in inside))
        # The column shows a workspace for exactly the events that the filter finds.
        self.assertEqual(found, [e for e in events() if e["workspace_name"] == "Alpha lab"])
        self.assertIn("remove_workspace_wheel", audit_log.export(catalog.file, audit_log.parse({"workspace": "alpha"})).decode())


if __name__ == "__main__":
    unittest.main()
