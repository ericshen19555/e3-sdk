"""Static AST checks preventing non-reentrant lock deadlocks and unlocked Condition calls."""

from __future__ import annotations

import ast
from pathlib import Path

_SRC_ROOT = Path(__file__).resolve().parents[1] / "src" / "e3_sdk"
_COND_METHODS: frozenset[str] = frozenset({"wait", "wait_for", "notify", "notify_all"})
_NESTED_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)


def _extract_self_attr(expr: ast.expr) -> str | None:
    if isinstance(expr, ast.Attribute) and isinstance(expr.value, ast.Name) and expr.value.id == "self":
        return expr.attr
    return None


def _collect_locks_and_conditions(cls_node: ast.ClassDef) -> tuple[dict[str, str], set[str]]:
    """Return ``(lock_alias, condition_attrs)`` from ``__init__``.

    ``lock_alias`` maps every non-reentrant ``Lock`` and ``Condition`` attribute
    to its canonical underlying lock name (e.g. ``Condition(self._lock)`` maps to ``_lock``).
    """
    lock_alias: dict[str, str] = {}
    cond_attrs: set[str] = set()

    for item in cls_node.body:
        if not isinstance(item, ast.FunctionDef) or item.name != "__init__":
            continue
        for stmt in ast.walk(item):
            target_attr: str | None = None
            value: ast.expr | None = None
            if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1:
                target_attr = _extract_self_attr(stmt.targets[0])
                value = stmt.value
            elif isinstance(stmt, ast.AnnAssign) and stmt.value is not None:
                target_attr = _extract_self_attr(stmt.target)
                value = stmt.value
            if target_attr is None or not isinstance(value, ast.Call):
                continue
            fn_name = ast.unparse(value.func)
            if fn_name.endswith("Condition") or fn_name == "Condition":
                cond_attrs.add(target_attr)
                if value.args:
                    arg_attr = _extract_self_attr(value.args[0])
                    lock_alias[target_attr] = arg_attr if arg_attr is not None else target_attr
                else:
                    lock_alias[target_attr] = target_attr
            elif fn_name.endswith(".Lock") or fn_name == "Lock":
                lock_alias[target_attr] = target_attr

    return lock_alias, cond_attrs


def _iter_body_nodes_shallow(node: ast.AST) -> list[ast.AST]:
    """Yield child AST nodes without descending into nested defs/classes/lambdas."""
    out: list[ast.AST] = []
    for child in ast.iter_child_nodes(node):
        if isinstance(child, _NESTED_SCOPES):
            continue
        out.append(child)
    return out


def _collect_direct_locks_and_calls(
    func_node: ast.FunctionDef | ast.AsyncFunctionDef,
    lock_alias: dict[str, str],
) -> tuple[set[str], set[str]]:
    direct_locks: set[str] = set()
    self_calls: set[str] = set()
    stack: list[ast.AST] = list(func_node.body)
    while stack:
        cur = stack.pop()
        if isinstance(cur, ast.With):
            for item in cur.items:
                attr = _extract_self_attr(item.context_expr)
                if attr is not None and attr in lock_alias:
                    direct_locks.add(lock_alias[attr])
        elif isinstance(cur, ast.Call) and isinstance(cur.func, ast.Attribute):
            if isinstance(cur.func.value, ast.Name) and cur.func.value.id == "self":
                self_calls.add(cur.func.attr)
        stack.extend(_iter_body_nodes_shallow(cur))
    return direct_locks, self_calls


def _audit_source_tree(src_root: Path) -> list[str]:
    violations: list[str] = []

    for path in sorted(src_root.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        rel = path.relative_to(src_root.parents[1]) if src_root.is_relative_to(_SRC_ROOT) else path

        for cls_node in ast.walk(tree):
            if not isinstance(cls_node, ast.ClassDef):
                continue
            lock_alias, cond_attrs = _collect_locks_and_conditions(cls_node)
            if not lock_alias:
                continue

            methods: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] = {
                m.name: m
                for m in cls_node.body
                if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef))
            }

            direct_locks: dict[str, set[str]] = {}
            self_calls: dict[str, set[str]] = {}
            for mname, mnode in methods.items():
                dl, sc = _collect_direct_locks_and_calls(mnode, lock_alias)
                direct_locks[mname] = dl
                self_calls[mname] = sc

            # Compute transitive lock acquisitions along self.<method>() calls.
            trans_locks = {k: set(v) for k, v in direct_locks.items()}
            changed = True
            while changed:
                changed = False
                for mname, callees in self_calls.items():
                    for callee in callees:
                        if callee in trans_locks:
                            before = len(trans_locks[mname])
                            trans_locks[mname] |= trans_locks[callee]
                            if len(trans_locks[mname]) > before:
                                changed = True

            def _check(node: ast.AST, held: frozenset[str], mname: str) -> None:
                if isinstance(node, _NESTED_SCOPES):
                    return
                if isinstance(node, ast.With):
                    new_locks: set[str] = set()
                    for item in node.items:
                        attr = _extract_self_attr(item.context_expr)
                        if attr is not None and attr in lock_alias:
                            canonical = lock_alias[attr]
                            if canonical in held:
                                violations.append(
                                    f"DIRECT_REENTRY: {rel}:{node.lineno} {cls_node.name}.{mname} "
                                    f"re-acquires {canonical!r} via self.{attr}"
                                )
                            new_locks.add(canonical)
                    next_held = held | frozenset(new_locks)
                    for child in node.body:
                        _check(child, next_held, mname)
                    return

                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                    # Check self.<cond>.wait/notify/notify_all()
                    owner_attr = _extract_self_attr(node.func.value)
                    if owner_attr in cond_attrs and node.func.attr in _COND_METHODS:
                        canonical = lock_alias[owner_attr]
                        if canonical not in held:
                            violations.append(
                                f"UNLOCKED_CONDITION: {rel}:{node.lineno} {cls_node.name}.{mname} "
                                f"calls self.{owner_attr}.{node.func.attr}() without holding {canonical!r}"
                            )
                    # Check self.<callee>() re-acquiring an already-held lock
                    if isinstance(node.func.value, ast.Name) and node.func.value.id == "self":
                        callee = node.func.attr
                        if callee in trans_locks and held:
                            overlap = sorted(held & trans_locks[callee])
                            if overlap:
                                violations.append(
                                    f"CALL_REENTRY: {rel}:{node.lineno} {cls_node.name}.{mname} "
                                    f"holds {sorted(held)} and calls self.{callee}() which acquires {overlap}"
                                )

                for child in ast.iter_child_nodes(node):
                    _check(child, held, mname)

            for mname, mnode in methods.items():
                for stmt in mnode.body:
                    _check(stmt, frozenset(), mname)

    return violations


def test_no_non_reentrant_lock_deadlocks_or_unlocked_conditions():
    violations = _audit_source_tree(_SRC_ROOT)
    assert not violations, "Lock safety violations found:\n" + "\n".join(violations)
