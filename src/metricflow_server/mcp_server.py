"""MCP server for MetricFlow — exposes metric discovery and querying as tools.

Mounted at /mcp inside the FastAPI app (Streamable HTTP transport).
Tools use engine_manager directly — no internal HTTP round-trip.
"""
from __future__ import annotations

import json
import logging

from fastapi import Request
from fastapi.responses import JSONResponse
from fastapi.security import HTTPBearer
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from metricflow.engine.metricflow_engine import MetricFlowQueryRequest

from metricflow_server.api.schemas import serialize_cell
from metricflow_server.auth import check_api_key
from metricflow_server.config import settings
from metricflow_server.engine_manager import engine_manager
from metricflow_server.errors import user_error_message
from metricflow_server.metric_catalog import compact_grains, describe_metrics

logger = logging.getLogger(__name__)

_mcp = MCPServer("metricflow")
_bearer = HTTPBearer(auto_error=False)


# ------------------------------------------------------------------
# Auth middleware
# ------------------------------------------------------------------
class _AuthMiddleware:
    """ASGI middleware that guards the MCP endpoint with MF_API_KEY."""

    def __init__(self, app) -> None:
        self._app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] == "http":
            credentials = await _bearer(Request(scope, receive))
            if credentials is None or not check_api_key(credentials.credentials):
                await JSONResponse({"detail": "Unauthorized"}, status_code=403)(scope, receive, send)
                return
        await self._app(scope, receive, send)


# Build the Starlette app and wrap it with auth
_mcp_starlette = _mcp.streamable_http_app(
    streamable_http_path="/",
    transport_security=TransportSecuritySettings(
        allowed_hosts=settings.allowed_hosts,
    ) if settings.allowed_hosts else None,
)
mcp_app = _AuthMiddleware(_mcp_starlette)
mcp_session_manager = _mcp.session_manager


# ------------------------------------------------------------------
# Helpers
# ------------------------------------------------------------------
def _require_engine():
    engine = engine_manager.engine
    if engine is None:
        raise RuntimeError("No manifest loaded – POST /admin/refresh first")
    return engine


def _run(engine, **query):
    """Runs a query. Only a ToolError's text reaches the caller, so user errors are raised as one."""
    if any(not o.lstrip("-") for o in query.get("order_by_names") or []):
        raise ToolError("Empty order_by item")
    try:
        return engine.query(MetricFlowQueryRequest.create(**query))
    except Exception as e:
        sortable = query["metric_names"] + (query.get("group_by_names") or [])
        message = user_error_message(e, query.get("where_constraints"), sortable)
        if message is None:
            raise
        raise ToolError(message) from e


# ------------------------------------------------------------------
# Tools
# ------------------------------------------------------------------
@_mcp.tool()
def list_metrics() -> str:
    """List all available metrics and what each can be grouped by.

    Returns a compact JSON array. Each metric has:
      dimensions: categorical dimension names (use get_dimension_values to explore values).
      time_dimensions: name -> finest grain, so "day" also allows week, month, quarter
        and year (a list means only those grains). Group by name__grain, e.g.
        "metric_time__month".
      entities: join keys that also work in group_by, e.g. "sna" or "case_number__sna".
        In `where` they are written {{ Entity('case_number__sna') }}.
    """
    engine = _require_engine()

    metrics = [
        {
            "name": m.name,
            "description": m.description,
            "type": m.type,
            "dimensions": [d.qualified_name for d in m.dimensions if d.type != "time"],
            "time_dimensions": {
                d.qualified_name: compact_grains(d.queryable_time_granularities)
                for d in m.dimensions
                if d.type == "time"
            },
            "entities": [e.qualified_name for e in m.entities],
        }
        for m in describe_metrics(engine)
    ]

    return json.dumps(metrics, separators=(",", ":"))


@_mcp.tool()
def get_dimension_values(
    metrics: list[str],
    dimension: str,
    limit: int = 100,
) -> str:
    """Get possible values for a dimension by querying the semantic layer.

    Returns a JSON array of values (strings/numbers).

    Args:
        metrics: Metric names that the dimension belongs to (e.g. ["revenue"]).
        dimension: Qualified dimension name (e.g. "location__country").
        limit: Maximum number of values to return (default 100).
    """
    engine = _require_engine()

    result = _run(
        engine,
        metric_names=metrics,
        group_by_names=[dimension],
        order_by_names=[dimension],
        limit=limit,
    )

    # The one group-by is the first column. Its name can differ: a time dimension gets its grain added.
    values = [serialize_cell(row[0]) for row in result.result_df.rows if row[0] is not None]

    return json.dumps(values)


@_mcp.tool()
def query_metrics(
    metrics: list[str],
    group_by: list[str] | None = None,
    where: list[str] | None = None,
    order_by: list[str] | None = None,
    limit: int | None = None,
) -> str:
    """Execute a MetricFlow query and return results as structured JSON.

    Returns {"sql": "...", "rows": [{"col": value, ...}, ...]}.

    Args:
        metrics: List of metric names to query (e.g. ["revenue", "order_count"]).
        group_by: Dimensions to group by using qualified names
                  (e.g. ["metric_time", "location__country"]).
        where: Jinja filter templates
               (e.g. ["{{ Dimension('order__status') }} = 'completed'"]).
        order_by: Fields to order by; prefix with '-' for descending
                  (e.g. ["metric_time", "-revenue"]).
        limit: Maximum number of rows to return.
    """
    engine = _require_engine()

    result = _run(
        engine,
        metric_names=metrics,
        group_by_names=group_by,
        where_constraints=where,
        order_by_names=order_by,
        limit=limit,
    )

    data_table = result.result_df
    columns = list(data_table.column_names)

    rows = [
        {col: serialize_cell(row[i]) for i, col in enumerate(columns)}
        for row in data_table.rows
    ]

    return json.dumps({"sql": result.sql, "rows": rows})
