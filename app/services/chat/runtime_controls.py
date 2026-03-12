from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeoutError
from typing import Callable, TypeVar

T = TypeVar("T")


class OperationTimeoutError(TimeoutError):
    pass


def run_with_timeout(
    func: Callable[[], T],
    timeout_seconds: int | None,
    message: str,
) -> T:
    if timeout_seconds is None or timeout_seconds <= 0:
        return func()

    executor = ThreadPoolExecutor(max_workers=1)
    future = executor.submit(func)
    timed_out = False
    try:
        return future.result(timeout=timeout_seconds)
    except FutureTimeoutError as exc:
        timed_out = True
        future.cancel()
        raise OperationTimeoutError(message) from exc
    finally:
        executor.shutdown(wait=not timed_out, cancel_futures=timed_out)


def trim_answer_markdown(answer: str, max_chars: int | None) -> str:
    text = (answer or "").strip()
    if max_chars is None or max_chars <= 0 or len(text) <= max_chars:
        return text

    suffix = "\n\n[内容已按长度限制截断]"
    hard_limit = max(0, max_chars - len(suffix))
    trimmed = text[:hard_limit]

    for separator in ["\n\n", "\n", "。", "！", "？", " "]:
        idx = trimmed.rfind(separator)
        if idx >= max(0, hard_limit - 120):
            trimmed = trimmed[:idx]
            break

    return trimmed.rstrip() + suffix