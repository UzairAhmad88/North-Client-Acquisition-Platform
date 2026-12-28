"""Which tables the V1 route modules can reach, found from their imports.

``V1_MODULES`` are the ``app/api/v1`` modules on the approved V1 route list, plus
the authentication dependencies. Reachability is static: it follows imports,
including package re-exports and packages imported to register agents.
"""

import ast
from pathlib import Path

import app.models  # noqa: F401
from app.models.base import Base

ROOT = Path(__file__).resolve().parents[2]
V1_MODULES = (
    "administration audits auth businesses contracts dashboard documents estimates files "
    "leads outreach projects proposals qualification recommendations requirements research "
    "scoring search security services solutions support"
).split()
_CLASSES = {m.class_.__name__: m.local_table.name for m in Base.registry.mappers}
_cache: dict = {}


def _path(name):
    for base in (ROOT / "backend", ROOT):
        path = base.joinpath(*name.split("."))
        if path.with_suffix(".py").exists():
            return path.with_suffix(".py")
        if (path / "__init__.py").exists():
            return path / "__init__.py"
    return None


def _tree(path):
    return ast.walk(ast.parse(path.read_text(encoding="utf-8")))


def _resolve(module, name):
    """Files that provide ``name`` from ``module``."""
    submodule = _path(f"{module}.{name}")
    if submodule:
        return [submodule]
    found = _path(module)
    if not found:
        return []
    if found.name != "__init__.py":
        return [found]
    for node in _tree(found):
        if isinstance(node, ast.ImportFrom) and node.module:
            if any((a.asname or a.name) == name for a in node.names):
                return _resolve(f"{module}.{node.module}" if node.level else node.module, name)
    return [found]


def _direct(path):
    if path not in _cache:
        files, used = set(), set()
        for node in _tree(path):
            if isinstance(node, ast.ImportFrom) and node.module:
                if node.module.startswith("app.models"):
                    used |= {a.name for a in node.names if a.name in _CLASSES}
                elif node.module.split(".")[0] in ("app", "agents", "integrations", "workers"):
                    for alias in node.names:
                        files |= set(_resolve(node.module, alias.name))
                elif node.level and path.name == "__init__.py":
                    sibling = path.parent.joinpath(*node.module.split(".")).with_suffix(".py")
                    if sibling.exists():
                        files.add(sibling)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.split(".")[0] in ("agents", "integrations", "workers"):
                        found = _path(alias.name)
                        if found:
                            files.add(found)
        _cache[path] = (files, used)
    return _cache[path]


def v1_tables() -> set[str]:
    api = ROOT / "backend" / "app" / "api"
    stack = [api / "deps.py"] + [api / "v1" / f"{name}.py" for name in V1_MODULES]
    seen, used = set(), set()
    while stack:
        path = stack.pop()
        if path not in seen:
            seen.add(path)
            files, names = _direct(path)
            used |= names
            stack.extend(files)
    return {_CLASSES[name] for name in used}
