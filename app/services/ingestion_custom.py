from __future__ import annotations

import pandas as pd


def default_cleanup(df: pd.DataFrame) -> pd.DataFrame:
    """示例自定义清洗函数：去首尾空白并删除空内容。"""
    result = df.copy()
    if "content" in result.columns:
        result["content"] = result["content"].astype(str).str.strip()
        result = result[result["content"].str.len() > 0]
    return result.reset_index(drop=True)
