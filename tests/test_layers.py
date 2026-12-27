"""Guard dependency layers and cap import cycles, including imports inside functions."""
import ast
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
LAYERS = (
    ("dozo/core",),
    ("dozo/data", "dozo/hub", "dozo/integrations", "dozo/compute", "dozo/hardware", "dozo/simulation"),
    ("dozo/training", "dozo/scenes", "dozo/robot_learning", "dozo/hardware/deployment"),
    ("dozo/robot_learning/rsi", "dozo/model_arena", "dozo/assistant"),
    ("web",),
)
RANK = {folder: rank for rank, folders in enumerate(LAYERS) for folder in folders}
ALLOWED = {
    "dozo/core/research_config.py -> dozo/training/recipes.py",
    "dozo/hardware/deployment/transfer_model.py -> web/accounts.py",
    "dozo/hardware/deployment/transfer_model.py -> web/hardware_registry.py",
    "dozo/hardware/deployment/transfer_model.py -> web/resource_catalog.py",
    "dozo/robot_learning/evaluation/study_runs.py -> dozo/robot_learning/rsi/store.py",
    "dozo/training/checkpoints.py -> dozo/model_arena/lab.py",
}
LARGEST_CYCLE = {"dozo": 9, "web": 3}  # files that can all reach each other through imports
FILES_IN_CYCLES = {"dozo": 38, "web": 7}  # files that sit in any such group


def rank(path):
    return next((RANK[f] for f in sorted(RANK, key=len, reverse=True) if path.startswith(f + "/")), None)


def imports():
    """``{file: {first-party file it names in an import, ...}}`` for dozo/ and web/, late imports included."""
    files = {p.relative_to(ROOT).as_posix() for top in ("dozo", "web") for p in (ROOT / top).rglob("*.py")
             if "node_modules" not in p.parts and "tests" not in p.parts}
    modules = {f[:-3].removesuffix("/__init__").replace("/", "."): f for f in files}
    modules |= {f[4:-3]: f for f in files if f.startswith("web/")}
    graph = {}
    for file in files:
        package = file[:-3].removesuffix("/__init__").split("/")
        if not file.endswith("/__init__.py"):
            package = package[:-1]
        targets = graph.setdefault(file, set())
        for node in ast.walk(ast.parse((ROOT / file).read_text())):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                stem = ".".join(package[:len(package) - node.level + 1] if node.level else [])
                stem += ("." if node.level and node.module else "") + (node.module or "")
                names = [stem + "." + alias.name for alias in node.names]
            else:
                continue
            for name in names:
                target = modules.get(name) or modules.get(name.rpartition(".")[0])
                if target and target != file:
                    targets.add(target)
    return graph


def upward(graph):
    return {f"{file} -> {target}" for file, targets in graph.items() for target in targets
            if rank(file) is not None and rank(target) is not None and rank(target) > rank(file)}


def cycle_sizes(graph, top):
    """The sizes of the groups of files under ``top`` that all import each other, directly or not."""
    edges = {}
    for file, targets in graph.items():
        if file.startswith(top + "/"):
            # Importing a module first runs the __init__.py of every package above it.
            parents = {"/".join(t.split("/")[:n]) + "/__init__.py" for t in targets for n in range(1, t.count("/") + 1)}
            edges[file] = {t for t in targets | parents if t in graph and t != file and t.startswith(top + "/")}
    order, seen = [], set()
    for start in edges:  # Kosaraju: finishing order first, then groups on the reversed graph
        stack = [] if start in seen else [(start, iter(edges[start]))]
        seen.add(start)
        while stack:
            following = next((t for t in stack[-1][1] if t not in seen), None)
            if following is None:
                order.append(stack.pop()[0])
            else:
                seen.add(following)
                stack.append((following, iter(edges[following])))
    back = {file: set() for file in edges}
    for file, targets in edges.items():
        for target in targets:
            back[target].add(file)
    sizes, seen = [], set()
    for start in reversed(order):
        group, todo = 0, [] if start in seen else [start]
        seen.add(start)
        while todo:
            group += 1
            found = back[todo.pop()] - seen
            seen |= found
            todo += found
        sizes += [group] * (group > 1)
    return sizes


class Layers(unittest.TestCase):
    def test_no_new_upward_import(self):
        self.assertEqual(upward(imports()) - ALLOWED, set())

    def test_the_exception_list_has_no_stale_entry(self):
        self.assertEqual(ALLOWED - upward(imports()), set())

    def test_cycles_do_not_grow(self):
        graph = imports()
        sizes = {top: cycle_sizes(graph, top) for top in LARGEST_CYCLE}
        self.assertEqual({top: max(found, default=1) for top, found in sizes.items()}, LARGEST_CYCLE)
        self.assertEqual({top: sum(found) for top, found in sizes.items()}, FILES_IN_CYCLES)
