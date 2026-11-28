"""Correlation engine (US-14 / US-16). The first two tests are the original v0.5 tests, unchanged."""
import time

from app.correlation import compare_events, compare_parameters, correlate


def test_match_and_parameter_diff():
    dl = {"event_name": "purchase", "payload": {"event": "purchase", "value": 100, "currency": "INR", "ecommerce": {"items": [{"item_id": "123"}]}}}
    ga = {"event_name": "purchase", "params": {"en": "purchase", "ep.value": "100", "ep.currency": "INR", "ep.item_id": "123"}}
    status, confidence, reason, diff = compare_events(dl, ga)
    assert status in {"MATCHED", "PARAMETER_MISMATCH"}
    assert confidence > 0
    assert "currency" in diff["common"]


def test_unmatched():
    a, b, c, d = compare_events({"event_name": "add_to_cart", "payload": {"event": "add_to_cart"}}, {"event_name": "purchase", "params": {}})
    assert a == "UNMATCHED" and b == 0


def _statuses(rows):
    return {r["name"]: r["status"] for r in rows}


def test_parameter_statuses():
    rows = compare_parameters({"value": 50, "currency": "USD", "items[0].item_brand": "Acme", "coupon": "X"},
                              {"value": "50", "currency": "USD", "coupon": "Y", "debug": "1"})
    assert _statuses(rows) == {"value": "TYPE_MISMATCH", "currency": "COMMON", "items[0].item_brand": "MISSING_IN_GA",
                               "coupon": "VALUE_MISMATCH", "debug": "MISSING_IN_DATA_LAYER"}


def test_leaf_fallback_matches_item_id():
    rows = compare_parameters({"items[0].item_id": "123"}, {"item_id": "123"})
    assert rows[0]["status"] == "COMMON"


def _dl(i, name, ts, **payload):
    return {"idx": i, "event_name": name, "timestamp_ms": ts, "seq": i, "payload": {"event": name, **payload}}


def _ga(i, name, ts, mid="G-1", **params):
    return {"idx": i, "event_name": name, "timestamp_ms": ts, "measurement_id": mid,
            "params": {"en": name, **{f"ep.{k}": str(v) for k, v in params.items()}}}


def test_duplicates_are_paired_in_time_order():
    dl = [_dl(0, "add_to_cart", 1000, sku="A"), _dl(1, "add_to_cart", 1500, sku="A")]
    ga = [_ga(0, "add_to_cart", 1050, sku="A"), _ga(1, "add_to_cart", 1560, sku="A")]
    res = correlate(dl, ga)
    pairs = {(m["dl_idx"], m["ga_idx"]) for m in res}
    assert pairs == {(0, 0), (1, 1)}
    assert all(m["status"] == "MATCHED" for m in res)


def test_one_match_per_measurement_id_and_ga_only():
    res = correlate([_dl(0, "sign_up", 1000)], [_ga(0, "sign_up", 1100, "G-A"), _ga(1, "sign_up", 1100, "G-B"), _ga(2, "page_view", 900)])
    dl_maps = [m for m in res if m["direction"] == "DL_TO_GA"]
    assert {m["measurement_id"] for m in dl_maps} == {"G-A", "G-B"}
    assert [m["ga_event_name"] for m in res if m["direction"] == "GA_ONLY"] == ["page_view"]


def test_far_outside_window_is_uncertain():
    res = correlate([_dl(0, "lead", 1000)], [_ga(0, "lead", 60000)], window_ms=10000)
    assert res[0]["status"] == "UNCERTAIN"


def test_unmatched_dl():
    res = correlate([_dl(0, "lead", 1000)], [])
    assert res[0]["status"] == "UNMATCHED" and res[0]["ga_idx"] is None


def test_correlation_scales_linearly():
    """US-14: avoid O(n^2). 4000 DL x 4000 GA events with distinct names must finish quickly."""
    n = 4000
    dl = [_dl(i, f"event_{i}", 1000 + i) for i in range(n)]
    ga = [_ga(i, f"event_{i}", 1010 + i) for i in range(n)]
    t = time.perf_counter()
    res = correlate(dl, ga)
    assert time.perf_counter() - t < 2.0
    assert sum(1 for m in res if m["status"] == "MATCHED") == n
