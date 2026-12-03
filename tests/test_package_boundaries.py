"""Enforce functional boundaries without importing providers or opening connections."""

import ast
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parents[1] / "app"
FEATURES = {
    "chart_interpretation",
    "market_data",
    "candle_features",
    "query_preparation",
    "search_intent",
    "similarity_search",
}


def _imports(path: Path) -> set[str]:
    imports: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.ImportFrom) and node.module:
            imports.add(node.module)
            imports.update(f"{node.module}.{alias.name}" for alias in node.names)
        elif isinstance(node, ast.Import):
            imports.update(alias.name for alias in node.names)
    return {name for name in imports if name.startswith("app.")}


def test_feature_logic_does_not_import_transport_or_concrete_adapters() -> None:
    violations = []
    for feature in FEATURES:
        for path in (APP_ROOT / feature).rglob("*.py"):
            if "adapters" in path.relative_to(APP_ROOT).parts:
                continue
            for dependency in _imports(path):
                if (
                    dependency.split(".")[1]
                    in {"api", "application", "main", "adapters"}
                    or ".adapters." in dependency
                    or dependency.endswith(".adapters")
                ):
                    violations.append(f"{path.relative_to(APP_ROOT)} -> {dependency}")
    assert not violations, "Feature logic must use contracts/ports:\n" + "\n".join(
        violations
    )


def test_shared_models_and_pattern_encoding_remain_independent() -> None:
    paths = [
        *list((APP_ROOT / "shared").rglob("*.py")),
        *list((APP_ROOT / "candle_features").rglob("*.py")),
        APP_ROOT / "market_data" / "models.py",
        APP_ROOT / "market_data" / "ports.py",
    ]
    allowed = (
        "app.shared.",
        "app.candle_features.",
        "app.market_data.models",
    )
    violations = [
        f"{path.relative_to(APP_ROOT)} -> {dependency}"
        for path in paths
        for dependency in _imports(path)
        if not dependency.startswith(allowed)
    ]
    assert not violations, (
        "Shared values must not depend on flows or I/O:\n" + "\n".join(violations)
    )


def test_application_module_import_graph_has_no_cycles() -> None:
    modules = {}
    for path in APP_ROOT.rglob("*.py"):
        parts = list(path.relative_to(APP_ROOT.parent).with_suffix("").parts)
        if parts[-1] == "__init__":
            parts.pop()
        modules[".".join(parts)] = path
    graph = {
        module: _imports(path) & modules.keys() for module, path in modules.items()
    }
    visited: set[str] = set()

    def visit(module: str, chain: tuple[str, ...]) -> None:
        assert module not in chain, "Import cycle: " + " -> ".join((*chain, module))
        if module in visited:
            return
        for dependency in sorted(graph[module]):
            visit(dependency, (*chain, module))
        visited.add(module)

    for module in sorted(graph):
        visit(module, ())


def test_ranking_calculation_does_not_import_wire_contracts() -> None:
    for name in (
        "ranking.py",
        "ranking_models.py",
        "ranking_v1.py",
        "ranking_v2.py",
        "engine_registry.py",
        "retrieval_policy.py",
    ):
        dependencies = _imports(APP_ROOT / "similarity_search" / name)
        assert not any(name.startswith("app.contracts.") for name in dependencies)


def test_use_case_orchestration_does_not_construct_concrete_adapters() -> None:
    dependencies = _imports(APP_ROOT / "application" / "analysis_service.py")
    assert not any(
        name.startswith(("app.adapters.", "app.application.bootstrap"))
        or ".adapters." in name
        for name in dependencies
    )


def test_search_execution_accepts_internal_inputs_only() -> None:
    tree = ast.parse(
        (APP_ROOT / "similarity_search" / "execution.py").read_text(encoding="utf-8")
    )
    contract_names = {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module == "app.contracts.search"
        for alias in node.names
    }
    assert contract_names <= {"WarningMessage"}


def test_intent_option_policy_does_not_import_request_or_checkpoint_contracts() -> None:
    dependencies = _imports(APP_ROOT / "search_intent" / "options.py")
    assert not any(
        name.startswith(("app.application.", "app.contracts.")) for name in dependencies
    )
