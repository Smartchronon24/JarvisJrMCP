"""The package must stay liftable into any harness."""

import ast
import subprocess
import sys
from pathlib import Path

PACKAGE = Path(__file__).resolve().parent.parent
SOURCES = [path for path in PACKAGE.rglob("*.py") if not {"tests", "build", "vendor"} & set(path.relative_to(PACKAGE).parts)]


def test_nothing_in_the_package_imports_jarvis():
    offenders = []
    for path in SOURCES:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and not node.level:
                modules = [node.module]
            else:
                continue
            offenders += [f"{path.name}: {name}" for name in modules if name.split(".")[0] in ("app", "config", "main")]
    assert offenders == []


def test_every_module_imports_without_jarvis_or_an_llm_client(tmp_path):
    modules = []
    for path in SOURCES:
        parts = ("jarvismcp", *path.relative_to(PACKAGE).with_suffix("").parts)
        if parts[-1] == "__main__":
            continue
        modules.append(".".join(parts[:-1] if parts[-1] == "__init__" else parts))
    code = (
        f"import sys; sys.path.insert(0, {str(PACKAGE.parent)!r})\n"
        f"import importlib; [importlib.import_module(m) for m in {modules!r}]\n"
        "print([m for m in sys.modules if m.split('.')[0] in ('app', 'config', 'litellm', 'openai')])"
    )
    result = subprocess.run([sys.executable, "-B", "-c", code], cwd=tmp_path, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "[]"


def test_every_subpackage_is_packaged():
    import tomllib

    listed = set(tomllib.loads((PACKAGE / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["setuptools"]["packages"])
    present = {".".join(("jarvismcp", *path.parent.relative_to(PACKAGE).parts)) for path in SOURCES}
    assert present == listed
