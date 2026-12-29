"""Tells a query the caller can fix from a failure of the server or the warehouse."""
from __future__ import annotations

import re
from typing import Optional, Sequence

from metricflow_semantics.errors.error_classes import (
    InformativeUserError,
    MetricNotFoundError,
    SemanticManifestConfigurationError,
)

# SQLSTATEs a `where` filter can cause: bad values (class 22), syntax, unknown column or
# function, wrong types. Missing tables, permissions and lost connections are not here.
_BAD_SQL = re.compile(r"22...|42601|42703|42804|42883")


_RERAISED = re.compile(
    r"\n\s*(?:The above exception was the direct cause|During handling of the above exception)"
    r".*?(?=\n\s*Query Input:|\Z)",
    re.DOTALL,
)


def user_error_message(
    error: Exception,
    where: Optional[Sequence[str]] = None,
    sortable: Optional[Sequence[str]] = None,
) -> Optional[str]:
    """The message for a user error, or None if this is not the caller's fault."""
    if isinstance(error, SemanticManifestConfigurationError):
        return None
    if isinstance(error, (InformativeUserError, MetricNotFoundError)):
        message = _readable(str(error))
        if sortable and "The order-by item" in message:
            message += f"\n\nOrder by one of the requested metrics or group-bys: {', '.join(sortable)}"
        return message
    cause = error.__cause__ or error.__context__
    # psycopg2 calls it pgcode, psycopg 3 sqlstate
    state = getattr(cause, "pgcode", None) or getattr(cause, "sqlstate", None)
    if where and state and _BAD_SQL.fullmatch(state):
        return f"The database rejected the query, check the `where` filter: {str(cause).strip()}"
    return None


def _readable(text: str) -> str:
    """Drops stack frames, chained re-raises and MetricFlow's internal query paths."""
    kept: list[str] = []
    skip = None  # indent of the block being dropped
    for line in text.split("\n"):
        indent = len(line) - len(line.lstrip())
        if skip is not None:
            if not line.strip() or indent > skip:
                continue
            skip = None
            # The first line back after a traceback is the exception: keep its message only
            line = re.sub(r"^(\s*)[\w.]*(?:Exception|Error): ", r"\1", line)
        if line.strip() in ("Traceback (most recent call last):", "Issue Location:", "Filter Path:"):
            skip = indent
            continue
        kept.append(line.rstrip())
    # A bad where template is re-raised twice more, repeating the template each time
    text = _RERAISED.sub("\n", "\n".join(kept))
    return re.sub(r"\n{3,}", "\n\n", text).strip()
