"""The web client is generated from Core's OpenAPI document (ADR 016): operation names are API."""

from repody_core.main import create_app


def test_every_operation_is_named_after_its_route_and_unique() -> None:
    spec = create_app().openapi()
    ids = [op["operationId"] for path in spec["paths"].values() for op in path.values()]
    assert len(ids) == len(set(ids)), "two routes share a function name"
    assert all("_v1_" not in operation_id for operation_id in ids)
