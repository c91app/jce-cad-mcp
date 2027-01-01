"""Pure-stdlib safe AST arithmetic expression evaluator & global parameter resolver.

Permits only numeric literals, named parameters, unary +/-, and binary +, -, *, /.
Rejects calls, attribute access, subscripts, lambdas, comprehensions, and cycles.
"""
from __future__ import annotations

import ast
import re
from typing import Any

GLOBAL_PARAM_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
RESERVED_PARAM_TOKENS = {
    "pi", "e", "mm", "cm", "m", "in", "ft", "deg", "rad",
    "sin", "cos", "tan", "asin", "acos", "atan", "sqrt", "abs", "min", "max",
}


def to_mm(val: float, units: str) -> float:
    return float(val) * 10.0 if units == "cm" else float(val)


def safe_eval_ast(node: ast.AST, env: dict[str, float]) -> float:
    if isinstance(node, ast.Expression):
        return safe_eval_ast(node.body, env)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
        return float(node.value)
    if isinstance(node, ast.Name):
        if node.id not in env:
            raise ValueError(f"Undefined parameter '{node.id}' in expression")
        return float(env[node.id])
    if isinstance(node, ast.UnaryOp):
        val = safe_eval_ast(node.operand, env)
        if isinstance(node.op, ast.UAdd):
            return +val
        if isinstance(node.op, ast.USub):
            return -val
        raise ValueError(f"Unsupported unary operator in expression: {type(node.op).__name__}")
    if isinstance(node, ast.BinOp):
        left = safe_eval_ast(node.left, env)
        right = safe_eval_ast(node.right, env)
        if isinstance(node.op, ast.Add):
            return left + right
        if isinstance(node.op, ast.Sub):
            return left - right
        if isinstance(node.op, ast.Mult):
            return left * right
        if isinstance(node.op, ast.Div):
            if abs(right) < 1e-12:
                raise ValueError("Division by zero in parameter expression")
            return left / right
        raise ValueError(f"Unsupported binary operator in expression: {type(node.op).__name__}")
    raise ValueError(f"Disallowed expression construct: {type(node).__name__}")


def extract_names(expr: str) -> set[str]:
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError as exc:
        raise ValueError(f"Invalid parameter expression '{expr}': {exc}") from exc
    names: set[str] = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Name):
            names.add(n.id)
        elif isinstance(n, (ast.Call, ast.Attribute, ast.Subscript, ast.Lambda, ast.ListComp, ast.DictComp)):
            raise ValueError(f"Disallowed expression syntax in '{expr}': {type(n).__name__}")
    return names


def resolve_global_parameters(raw_params: Any, units: str) -> tuple[dict[str, float], list[dict[str, Any]]]:
    """Validate and topologically evaluate optional global `CadJobSpec.parameters`.

    Returns (env_in_job_units, ordered_fusion_params_list).
    """
    if raw_params is None:
        return {}, []
    if not isinstance(raw_params, dict):
        raise ValueError("Job spec 'parameters' must be a JSON object mapping name -> number or arithmetic expression")

    deps: dict[str, set[str]] = {}
    for k, v in raw_params.items():
        if not isinstance(k, str) or not GLOBAL_PARAM_RE.match(k):
            raise ValueError(f"Invalid global parameter name '{k}'; must match [A-Za-z_][A-Za-z0-9_]*")
        if k.startswith("p_"):
            raise ValueError(f"Global parameter '{k}' cannot start with reserved prefix 'p_'")
        if k.lower() in RESERVED_PARAM_TOKENS:
            raise ValueError(f"Global parameter '{k}' collides with reserved Fusion token")
        if isinstance(v, bool) or not isinstance(v, (int, float, str)):
            raise ValueError(f"Global parameter '{k}' must be a number or arithmetic expression string")
        deps[k] = extract_names(v) if isinstance(v, str) else set()
        unknown = deps[k] - set(raw_params.keys())
        if unknown:
            raise ValueError(f"Global parameter '{k}' references undefined parameter(s): {sorted(unknown)}")

    # Kahn topological sort with cycle detection
    ordered: list[str] = []
    remaining = {k: set(d) for k, d in deps.items()}
    while remaining:
        ready = sorted(k for k, d in remaining.items() if not d)
        if not ready:
            raise ValueError(f"Circular dependency detected in global parameters: {sorted(remaining.keys())}")
        for k in ready:
            ordered.append(k)
            del remaining[k]
        for d in remaining.values():
            d -= set(ready)

    env: dict[str, float] = {}
    fusion_params: list[dict[str, Any]] = []
    for k in ordered:
        raw_v = raw_params[k]
        if isinstance(raw_v, str):
            val = safe_eval_ast(ast.parse(raw_v, mode="eval"), env)
            expr = raw_v.strip()
        else:
            val = float(raw_v)
            expr = f"{round(val, 4)} {units}"
        env[k] = round(val, 6)
        fusion_params.append({
            "name": k,
            "value_units": round(val, 4),
            "value_mm": round(to_mm(val, units), 4),
            "units": units,
            "expression": expr,
        })
    return env, fusion_params


def eval_num(raw: Any, env: dict[str, float], field_label: str) -> tuple[float, str | None]:
    """Evaluate a numeric value or safe arithmetic string expression. Returns (float_val, expr_or_None)."""
    if isinstance(raw, bool) or raw is None:
        raise ValueError(f"{field_label}: expected number or expression, got {raw!r}")
    if isinstance(raw, (int, float)):
        return float(raw), None
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            raise ValueError(f"{field_label}: empty expression")
        extract_names(s)
        val = safe_eval_ast(ast.parse(s, mode="eval"), env)
        return val, s
    raise ValueError(f"{field_label}: unsupported value {raw!r}")
