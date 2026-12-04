"""Keep direct native-library imports at their reviewed serialization points.

Update the GIL allowlist in desktop/scripts/build-macos-bundle.sh with this policy.
"""
import ast
from pathlib import Path


def test_native_imports_stay_at_reviewed_entry_points():
    backend = Path(__file__).resolve().parents[1]
    protected = {"duckdb", "lxml", "readability", "markdownify", "bs4", "ddgs"}
    allowed = {
        "infra/analytics_db.py": {"duckdb"},
        "tools/web.py": {"readability", "markdownify"},
        "infra/agent_pool_keyless.py": {"ddgs"},
    }
    violations = []
    for path in backend.rglob("*.py"):
        relative = path.relative_to(backend)
        if "tests" in relative.parts or "__pycache__" in relative.parts:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(relative))
        for node in ast.walk(tree):
            helper_import = (
                isinstance(node, ast.Import) and any(a.name == "infra.agent_pool_keyless" for a in node.names)
            ) or (
                isinstance(node, ast.ImportFrom) and (
                    node.module == "infra.agent_pool_keyless"
                    or (node.module == "infra" and any(a.name == "agent_pool_keyless" for a in node.names))
                )
            )
            if helper_import and relative.as_posix() != "infra/agent_pool_child.py":
                violations.append(f"{relative}:{node.lineno}: keyless helper imported outside child")
            if isinstance(node, ast.ImportFrom) and node.module == "infra.analytics_db":
                if any(alias.name == "get_db" for alias in node.names):
                    violations.append(f"{relative}:{node.lineno}: direct analytics get_db import")
            if (isinstance(node, ast.Attribute) and node.attr == "get_db"
                    and isinstance(node.value, ast.Name) and node.value.id == "analytics_db"):
                violations.append(f"{relative}:{node.lineno}: direct analytics get_db access")
            if isinstance(node, ast.Import):
                imports = [alias.name.split(".")[0] for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                imports = [node.module.split(".")[0]]
            else:
                continue
            for name in protected.intersection(imports):
                if name not in allowed.get(relative.as_posix(), set()):
                    violations.append(f"{relative}:{node.lineno}: {name}")
    assert not violations, "Unreviewed native imports: " + ", ".join(violations)
