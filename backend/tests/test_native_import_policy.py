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
        "tools/web_keyless_search.py": {"ddgs"},
    }
    violations = []
    for path in backend.rglob("*.py"):
        relative = path.relative_to(backend)
        if "tests" in relative.parts or "__pycache__" in relative.parts:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(relative))
        for node in ast.walk(tree):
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
