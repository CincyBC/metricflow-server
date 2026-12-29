"""Tests against a real MetricFlow engine over tests/fixtures/dbt_project.

Listing and rejecting queries need no database: the SQL client below only names the dialect.
The last test runs every listed group-by on a throwaway Postgres, when MF_TEST_PG_PORT is set:

    docker run -d --name mf-test-pg -e POSTGRES_PASSWORD=pw -e POSTGRES_DB=mf -p 127.0.0.1:55432:5432 postgres:17-alpine
    export MF_TEST_PG_PORT=55432
    D=tests/fixtures/dbt_project
    uv run --extra postgres dbt build --project-dir $D --profiles-dir $D
    cp $D/target/semantic_manifest.json tests/fixtures/     # only after changing the project
    uv run --extra postgres --extra mcp pytest
    docker rm -f -v mf-test-pg
"""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from metricflow.engine.metricflow_engine import MetricFlowQueryRequest
from metricflow.protocols.sql_client import SqlEngine
from metricflow.sql.render.postgres import PostgresSQLSqlPlanRenderer

from metricflow_server.engine_manager import EngineManager, engine_manager
from metricflow_server.main import app

FIXTURES = Path(__file__).parent / "fixtures"
HEADERS = {"Authorization": "Bearer test-api-key"}
ALL_GRAINS = ["day", "week", "month", "quarter", "year"]


def build_engine(sql_client):
    manager = EngineManager()
    manager._sql_client = sql_client
    manager.load_manifest((FIXTURES / "semantic_manifest.json").read_text())
    return manager.engine


@pytest.fixture(scope="module")
def engine():
    sql_client = MagicMock()
    sql_client.sql_engine_type = SqlEngine.POSTGRES
    sql_client.sql_plan_renderer = PostgresSQLSqlPlanRenderer()
    return build_engine(sql_client)


@pytest.fixture
def client(engine):
    # No lifespan: it would connect an adapter, and test_api.py owns the one MCP session
    with patch.object(engine_manager, "_engine", engine):
        yield TestClient(app, raise_server_exceptions=False)


def metrics(client):
    response = client.get("/api/v1/metrics", headers=HEADERS)
    assert response.status_code == 200
    return {m["name"]: m for m in response.json()}


def test_types_and_grains_are_plain_words(client):
    metric = metrics(client)["eviction_count"]
    assert metric["type"] == "simple"
    assert metric["queryable_time_granularities"] == ALL_GRAINS
    assert metric["requires_metric_time"] is False
    dims = {d["qualified_name"]: d for d in metric["dimensions"]}
    assert dims["metric_time"]["queryable_time_granularities"] == ALL_GRAINS
    assert dims["case_number__filed_date"]["queryable_time_granularities"] == ALL_GRAINS
    assert dims["case_number__filed_date"]["type"] == "time"
    assert dims["case_number__disposition"]["type"] == "categorical"
    assert dims["case_number__disposition"]["queryable_time_granularities"] == []


def test_entities_are_listed_apart_from_dimensions(client):
    metric = metrics(client)["eviction_count"]
    entities = {e["qualified_name"]: e["name"] for e in metric["entities"]}
    assert entities["sna"] == "sna"
    assert entities["case_number__sna"] == "sna"
    assert entities["case_number__tract"] == "tract"
    assert not set(entities) & {d["qualified_name"] for d in metric["dimensions"]}


def test_yearly_time_dimensions_are_listed(client):
    listed = metrics(client)
    ratio = listed["evictions_per_1000_renter_units"]
    assert ratio["queryable_time_granularities"] == ["year"]
    dims = {d["qualified_name"] for d in listed["renter_units"]["dimensions"]}
    assert "sna_period__period_start" in dims


@pytest.mark.parametrize(
    "query, expected",
    [
        ({"metrics": ["evictions"]}, "'eviction_count'"),
        ({"group_by": ["case_number__nope"]}, "'case_number__disposition'"),
        ({"group_by": ["metric_time__fortnight"]}, "'metric_time__day'"),
        ({"metrics": ["renter_units"], "group_by": ["metric_time__day"]}, "'metric_time__year'"),
        ({"order_by": ["case_number__disposition"]}, "Order by one of the requested"),
        ({"order_by": [""]}, "Empty order_by"),
        ({"where": ["{{ Dimension('case_number__nope') }} = 1"]}, "Suggestions"),
        ({"where": ["{{ Dimension('case_number__disposition' }} = 1"]}, "expected ')'"),
        ({"where": ["{{ Nope('x') }} = 1"]}, "'Nope' is undefined"),
        ({"limit": -1}, "limit"),
    ],
)
def test_user_errors_are_readable_400s(client, query, expected):
    response = client.post("/api/v1/query", headers=HEADERS, json={"metrics": ["eviction_count"], **query})
    assert response.status_code == 400
    detail = response.json()["detail"]
    assert expected in detail
    for noise in ("Traceback", 'File "', "site-packages", "Issue Location", "Filter Path"):
        assert noise not in detail


class _Refused(Exception):
    def __init__(self, pgcode):
        super().__init__("the database said no")
        self.pgcode = pgcode


@pytest.mark.parametrize(
    "where, sqlstate, is_user_error",
    [
        (["x = 1"], "42703", True),  # unknown column
        (["x = 1"], "22007", True),  # bad date
        (None, "42703", False),  # nothing of the caller's in the SQL
        (["x = 1"], "42P01", False),  # missing table
        (["x = 1"], "42501", False),  # no permission
        (["x = 1"], None, False),  # database down
    ],
)
def test_database_errors(where, sqlstate, is_user_error):
    from metricflow_server.errors import user_error_message

    error = RuntimeError("Database Error")
    error.__cause__ = _Refused(sqlstate)
    assert (user_error_message(error, where) is not None) is is_user_error


def test_mcp_lists_compactly_and_explains_errors(client):
    mcp_server = pytest.importorskip("metricflow_server.mcp_server")
    listed = {m["name"]: m for m in json.loads(mcp_server.list_metrics())}
    assert listed["eviction_count"]["time_dimensions"] == {
        "case_number__filed_date": "day",
        "metric_time": "day",
    }
    assert "case_number__sna" in listed["eviction_count"]["entities"]

    async def call():
        await mcp_server._mcp.call_tool("query_metrics", {"metrics": ["eviction_count"], "order_by": ["nope"]})

    from mcp.server.mcpserver.exceptions import ToolError, UnexpectedToolError

    with pytest.raises(ToolError) as error:
        asyncio.run(call())
    assert not isinstance(error.value, UnexpectedToolError)
    assert "order-by item 'nope'" in str(error.value)


@pytest.mark.skipif("MF_TEST_PG_PORT" not in os.environ, reason="needs the throwaway Postgres")
def test_every_listed_group_by_runs():
    from metricflow_server.metric_catalog import describe_metrics

    mcp_server = pytest.importorskip("metricflow_server.mcp_server")
    manager = EngineManager()
    with patch("metricflow_server.config.settings.dbt_profile_name", "mf_test"):
        manager.init_adapter(FIXTURES / "dbt_project")
    engine = build_engine(manager._sql_client)

    ran = 0
    with patch.object(engine_manager, "_engine", engine):
        for metric in describe_metrics(engine):
            names = [e.qualified_name for e in metric.entities]
            for d in metric.dimensions:
                names.append(d.qualified_name)
                names += [f"{d.qualified_name}__{g}" for g in d.queryable_time_granularities]
            for name in names:
                engine.query(
                    MetricFlowQueryRequest.create(
                        metric_names=[metric.name], group_by_names=[name], order_by_names=[name]
                    )
                )
                json.loads(mcp_server.get_dimension_values([metric.name], name))
                ran += 1
    assert ran > 40

    with patch.object(engine_manager, "_engine", engine):
        response = TestClient(app).post(
            "/api/v1/query",
            headers=HEADERS,
            json={"metrics": ["eviction_count"], "where": ["no_such_column = 1"]},
        )
    assert response.status_code == 400
    assert "no_such_column" in response.json()["detail"]
