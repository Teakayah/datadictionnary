from scripts.performance.collect import summarize


def test_aggregate_uses_allowlisted_fields_and_ignores_bad_records():
    prefix = 'dd-api | {"event":"platform.performance.v1","operation":'
    events = [
        prefix + '"dictionary.workspace_access","duration_ms":4,"items":3,"response_bytes":91,"failed":false}',
        prefix + '"dictionary.workspace_access","duration_ms":2,"items":5,"response_bytes":0,"failed":true}',
        prefix + '"private.user.query","duration_ms":5,"items":3,"response_bytes":0,"failed":false}',
        prefix + '"dictionary.search","duration_ms":NaN,"items":3,"response_bytes":0,"failed":false}',
        prefix + "broken",
    ]
    assert summarize(events) == {"dictionary.workspace_access": {
        "count": 2, "failed": 1, "p50_ms": 3, "p95_ms": 4, "max_items": 5, "max_response_bytes": 91,
    }}
