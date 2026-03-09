from __future__ import annotations

import ast
import io
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from app.core.config import settings

BASE_DATASET_DIR = Path(settings.pandas_analyzer.dataset_root_path).resolve()
ALLOWED_IMPORTS = {"pandas", "numpy"}
FORBIDDEN_NAMES = {
    "eval",
    "exec",
    "open",
    "compile",
    "input",
    "__import__",
    "globals",
    "locals",
    "vars",
    "os",
    "sys",
    "subprocess",
}


class SandboxError(ValueError):
    pass


def _ensure_dataset_path(dataset_ref: str) -> Path:
    path = (BASE_DATASET_DIR / dataset_ref).resolve()
    if BASE_DATASET_DIR not in path.parents and path != BASE_DATASET_DIR:
        raise SandboxError("dataset_ref is outside configured dataset directory.")
    if not path.exists() or not path.is_file():
        raise SandboxError("dataset_ref does not exist.")
    return path


def _load_dataframe(path: Path) -> pd.DataFrame:
    if path.suffix.lower() == ".csv":
        return pd.read_csv(path)
    if path.suffix.lower() in {".xlsx", ".xls"}:
        return pd.read_excel(path)
    if path.suffix.lower() == ".parquet":
        return pd.read_parquet(path)
    if path.suffix.lower() == ".json":
        return pd.read_json(path)
    raise SandboxError("Unsupported dataset format. Use csv/xlsx/parquet/json.")


def _validate_code(code: str) -> None:
    tree = ast.parse(code)

    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names = []
            if isinstance(node, ast.Import):
                names = [item.name.split(".")[0] for item in node.names]
            else:
                module_name = (node.module or "").split(".")[0]
                names = [module_name] if module_name else []
            if any(name not in ALLOWED_IMPORTS for name in names):
                raise SandboxError("Only pandas/numpy imports are allowed.")

        if isinstance(node, ast.Name) and node.id in FORBIDDEN_NAMES:
            raise SandboxError(f"Forbidden symbol in generated code: {node.id}")

        if isinstance(node, ast.Attribute) and node.attr.startswith("__"):
            raise SandboxError("Dunder attribute access is forbidden.")


def _run_user_code(code: str, df: pd.DataFrame) -> dict[str, Any]:
    _validate_code(code)

    stdout = io.StringIO()
    safe_globals = {
        "__builtins__": {
            "len": len,
            "min": min,
            "max": max,
            "sum": sum,
            "range": range,
            "print": print,
            "sorted": sorted,
            "abs": abs,
            "round": round,
        },
        "pd": pd,
        "np": np,
    }
    safe_locals: dict[str, Any] = {"df": df.copy(), "result": None}

    with redirect_stdout(stdout):
        exec(code, safe_globals, safe_locals)

    output_result = safe_locals.get("result")
    if hasattr(output_result, "to_markdown"):
        output_result = output_result.to_markdown()

    return {
        "result": output_result,
        "stdout": stdout.getvalue(),
    }


def run_pandas_code(dataset_ref: str, code: str, timeout_seconds: int | None = None) -> dict[str, Any]:
    dataset_path = _ensure_dataset_path(dataset_ref)
    df = _load_dataframe(dataset_path)

    timeout = timeout_seconds or settings.pandas_analyzer.execution_timeout_seconds

    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(_run_user_code, code, df)
        try:
            payload = future.result(timeout=timeout)
        except Exception as exc:
            raise SandboxError(f"Sandbox execution failed: {exc}") from exc

    payload["dataset"] = {
        "dataset_ref": dataset_ref,
        "rows": int(df.shape[0]),
        "columns": int(df.shape[1]),
    }
    return payload
