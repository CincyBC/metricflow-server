"""What each metric can be grouped by, as MetricFlow itself resolves it."""
from __future__ import annotations

from metricflow.engine.metricflow_engine import SIMPLE_DIMENSIONS_WITHOUT_ANY_PROPERTIES
from metricflow_semantic_interfaces.references import MetricReference
from metricflow_semantic_interfaces.type_enums import TimeGranularity
from metricflow_semantics.model.linkable_element_property import GroupByItemProperty
from metricflow_semantics.model.semantics.element_filter import GroupByItemSetFilter

from metricflow_server.api.schemas import DimensionResponse, EntityResponse, MetricResponse

# Group-by metrics and date parts are not listed
_HIDDEN = frozenset(
    {GroupByItemProperty.METRIC, GroupByItemProperty.DATE_PART, GroupByItemProperty.LOCAL_LINKED}
)


def describe_metrics(engine) -> list[MetricResponse]:
    return [_describe(engine, m) for m in engine.list_metrics(include_dimensions=False)]


def _describe(engine, metric) -> MetricResponse:
    # The engine's public methods drop the grains and the join path of entities, so ask its lookup
    items = engine._semantic_manifest_lookup.metric_lookup.get_common_group_by_items(
        metric_references=(MetricReference(element_name=metric.name),),
        set_filter=GroupByItemSetFilter.create(any_properties_denylist=_HIDDEN),
    )
    grains: dict[str, set] = {}
    entities: dict[str, str] = {}
    for item in items.annotated_specs:
        kind = item.element_type.name
        if kind == "TIME_DIMENSION":
            grain = item.spec.time_granularity
            name = item.spec.dunder_name.removesuffix(f"__{grain.name}")
            grains.setdefault(name, set()).add((grain.base_granularity.to_int(), grain.name))
        elif kind == "ENTITY":
            entities[item.spec.dunder_name] = item.spec.element_name
    ordered = {name: [g for _, g in sorted(found)] for name, found in grains.items()}

    dimensions: dict[str, DimensionResponse] = {}
    # Without this flag a time dimension is missing when its finest grain is coarser than a day
    hidden = SIMPLE_DIMENSIONS_WITHOUT_ANY_PROPERTIES - {GroupByItemProperty.DERIVED_TIME_GRANULARITY}
    for d in engine.simple_dimensions_for_metrics([metric.name], without_any_property=tuple(hidden)):
        # metric_time comes once per grain, with the grain in its name
        name = "metric_time" if d.name == "metric_time" else d.dunder_name
        dimensions[name] = DimensionResponse(
            name=d.name,
            qualified_name=name,
            description=d.description,
            type=d.type.value,
            label=d.label,
            queryable_time_granularities=ordered.get(name, []),
        )

    return MetricResponse(
        name=metric.name,
        description=metric.description,
        type=metric.type.value,
        label=metric.label,
        # requires_metric_time stays false, as it always was: metric_time is optional
        queryable_time_granularities=ordered.get("metric_time", []),
        dimensions=list(dimensions.values()),
        entities=[
            EntityResponse(name=element, qualified_name=name)
            for name, element in sorted(entities.items())
        ],
    )


def compact_grains(grains: list[str]):
    """ "day" stands for day and every coarser standard grain; anything else is spelled out."""
    standard = [g.value for g in sorted(TimeGranularity, key=lambda g: g.to_int())]
    if grains and grains[0] in standard and grains == standard[standard.index(grains[0]):]:
        return grains[0]
    return grains
