"""Unit tests for pure modules: URL normalization, SSRF, redaction, flatten, GA parsing, ecommerce, health."""
import ipaddress

import pytest

from app.analysis import dedupe_issues, fingerprint
from app.ecommerce import validate_ecommerce
from app.ga_capture import comparable_ga_params, is_ga_collect, parse_collect, parse_item
from app.health import compute_health
from app.normalizer import comparable_dl_params, flatten, flatten_params, is_lifecycle_event
from app.redaction import redact, redact_url, sensitive_key_kind
from app.security import TargetBlocked, check_static, check_target, domain_allowed, ip_is_forbidden
from app.urlnorm import InvalidURL, NormalizationPolicy, normalize_url


# ---------------------------------------------------------------- US-03 normalization
@pytest.mark.parametrize("raw,expected", [
    ("https://example.com/page", "https://example.com/page"),
    ("https://example.com/page/", "https://example.com/page"),
    ("HTTPS://Example.COM:443/page#section", "https://example.com/page"),
    ("http://example.com:80/", "http://example.com/"),
    ("https://example.com:8443/a", "https://example.com:8443/a"),
    ("https://example.com/a/./b/../c", "https://example.com/a/c"),
    ("https://example.com/p?a=1&&b=2&", "https://example.com/p?a=1&b=2"),
    ("https://example.com/p?", "https://example.com/p"),
    ("https://example.com/%7euser/%2f", "https://example.com/~user/%2F"),
    ("https://example.com/a b", "https://example.com/a%20b"),
    ("example.com/landing", "https://example.com/landing"),
    ("https://bücher.de/x", "https://xn--bcher-kva.de/x"),
    ("https://example.com", "https://example.com/"),
])
def test_normalize(raw, expected):
    assert normalize_url(raw) == expected


def test_trailing_slash_policy_is_configurable():
    assert normalize_url("https://example.com/page", NormalizationPolicy(trailing_slash="add")) == "https://example.com/page/"
    assert normalize_url("https://example.com/page/", NormalizationPolicy(trailing_slash="keep")) == "https://example.com/page/"
    assert normalize_url("https://e.com/p?b=2&a=1", NormalizationPolicy(sort_query=True)) == "https://e.com/p?a=1&b=2"
    assert normalize_url("https://e.com/p?utm_source=x&id=1", NormalizationPolicy(strip_tracking=True)) == "https://e.com/p?id=1"


@pytest.mark.parametrize("raw,reason", [
    ("", "EMPTY"), ("javascript:alert(1)", "SCHEME_NOT_ALLOWED"), ("file:///etc/passwd", "SCHEME_NOT_ALLOWED"),
    ("ftp://x.com/", "SCHEME_NOT_ALLOWED"), ("https://user:pw@x.com/", "CREDENTIALS_IN_URL"), ("https://exa mple.com/", "HOST_INVALID"),
    ("https://x.com:99999/", "PORT_INVALID"), ("https://x.com/a\x01b", "CONTROL_CHARS"),
])
def test_invalid_urls(raw, reason):
    with pytest.raises(InvalidURL) as e:
        normalize_url(raw)
    assert e.value.reason == reason


# ---------------------------------------------------------------- US-38 SSRF
@pytest.mark.parametrize("url,code", [
    ("http://localhost/", "LOCALHOST"), ("http://127.0.0.1/", "LOOPBACK"), ("http://10.1.2.3/", "PRIVATE_NETWORK"),
    ("http://192.168.0.10/", "PRIVATE_NETWORK"), ("http://172.16.5.5/", "PRIVATE_NETWORK"), ("http://169.254.169.254/latest/", "METADATA_ENDPOINT"),
    ("http://[::1]/", "LOOPBACK"), ("http://[::ffff:127.0.0.1]/", "LOOPBACK"), ("http://metadata.google.internal/", "LOCALHOST"),
    ("http://0.0.0.0/", "PRIVATE_NETWORK"), ("http://100.64.1.1/", "PRIVATE_NETWORK"), ("http://foo.localhost/", "LOCALHOST"),
    ("file:///etc/passwd", "INVALID_URL:SCHEME_NOT_ALLOWED"), ("javascript:alert(1)", "INVALID_URL:SCHEME_NOT_ALLOWED"),
])
def test_ssrf_blocks(url, code):
    with pytest.raises(TargetBlocked) as e:
        check_static(url, allow_private=False)
    assert e.value.code == code


def test_ssrf_dev_override_and_public_ok():
    assert check_static("http://127.0.0.1:8000/x", allow_private=True) == "http://127.0.0.1:8000/x"
    assert check_static("https://example.com/", allow_private=False) == "https://example.com/"


async def test_ssrf_dns_resolution_to_private_is_blocked(monkeypatch):
    import app.security as sec

    async def fake_resolve(host):
        return ["10.0.0.7"] if host == "evil.example" else ["93.184.216.34"]
    monkeypatch.setattr(sec, "resolve", fake_resolve)
    with pytest.raises(TargetBlocked) as e:
        await check_target("https://evil.example/", allow_private=False)
    assert e.value.code == "PRIVATE_NETWORK"
    assert await check_target("https://good.example/", allow_private=False) == "https://good.example/"


def test_project_domain_policy():
    assert domain_allowed("shop.example.com", ["example.com"])
    assert not domain_allowed("example.com.evil.net", ["example.com"])
    with pytest.raises(TargetBlocked) as e:
        check_static("https://other.net/", ["example.com"], allow_private=False)
    assert e.value.code == "DOMAIN_NOT_ALLOWED"
    assert ip_is_forbidden(ipaddress.ip_address("8.8.8.8")) is None


# ---------------------------------------------------------------- US-10 redaction
def test_redaction_keys_and_values():
    out = redact({"event": "x", "user_email": "john@example.com", "phone": "+1 555 123", "Authorization": "Bearer abc",
                  "cardNumber": "4111111111111111", "cvv": "123", "accessToken": "t", "company": "Acme", "pan_size": "x",
                  "discard_reason": "ok", "email_opt_in": True, "nested": {"note": "mail me at jane@example.org",
                  "cc": "card 4111 1111 1111 1111 ok", "jwt": "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N"}})
    assert out["user_email"] == "[REDACTED_EMAIL]"
    assert out["phone"] == "[REDACTED_PHONE]"
    assert out["Authorization"] == "[REDACTED_TOKEN]"
    assert out["cardNumber"] == "[REDACTED_CARD]" and out["cvv"] == "[REDACTED_CARD]"
    assert out["accessToken"] == "[REDACTED_TOKEN]"
    assert out["company"] == "Acme" and out["discard_reason"] == "ok"      # no substring false positives
    assert out["email_opt_in"] is True                                       # flags carry no personal data
    assert out["nested"]["note"] == "mail me at [REDACTED_EMAIL]"
    assert "[REDACTED_CARD]" in out["nested"]["cc"]
    assert out["nested"]["jwt"] == "[REDACTED_TOKEN]"
    assert sensitive_key_kind("pan") == "CARD" and sensitive_key_kind("company_name") is None


def test_redact_url_query():
    u = redact_url("https://x.com/g/collect?v=2&ep.user_email=a%40b.com&dl=https%3A%2F%2Fs.com%2F%3Femail%3Dj%40x.io&en=login")
    assert "a%40b.com" not in u and "j@x.io" not in u and "en=login" in u


# ---------------------------------------------------------------- US-09 flatten
def test_flatten_single_pass_and_limits():
    leaves, trunc = flatten({"ecommerce": {"items": [{"item_id": 1, "tags": ["a", "b"]}, {"item_id": 2}]}, "empty": {}, "list": []})
    assert leaves == {"ecommerce.items[0].item_id": 1, "ecommerce.items[0].tags": ["a", "b"], "ecommerce.items[1].item_id": 2,
                      "empty": {}, "list": []}
    assert not trunc
    big = {f"k{i}": i for i in range(50)}
    leaves, trunc = flatten(big, max_leaves=10)
    assert len(leaves) == 10 and trunc
    assert flatten_params({"a": {"b": 1}}) == {"a.b": 1}
    deep = cur = {}
    for _ in range(500):          # iterative traversal: no RecursionError on very deep payloads
        cur["n"] = {}
        cur = cur["n"]
    flatten(deep)


def test_comparable_dl_params_drops_meta():
    leaves, _ = flatten({"event": "purchase", "gtm.uniqueEventId": 3, "eventCallback": "[function]",
                         "ecommerce": {"value": 10, "items": [{"item_id": "A"}]}, "user_type": "new"})
    assert comparable_dl_params(leaves) == {"value": 10, "items[0].item_id": "A", "user_type": "new"}
    assert is_lifecycle_event("gtm.js") and not is_lifecycle_event("purchase")


# ---------------------------------------------------------------- US-11 GA parsing
def test_parse_batched_post_and_items():
    url = "https://region1.google-analytics.com/g/collect?v=2&tid=G-ABC1234&cid=1&_s=3&dl=https%3A%2F%2Fx.com"
    body = "en=view_item&cu=USD&epn.value=25&pr1=idSKU1~nmShirt~pr25~qt2~k0color~v0blue\nen=share&ep.method=copy"
    obs = parse_collect(url, body, 1000.0, "POST", "fetch")
    assert [o["event_name"] for o in obs] == ["view_item", "share"]
    assert all(o["measurement_id"] == "G-ABC1234" for o in obs)
    c = comparable_ga_params(obs[0]["params"])
    assert c == {"currency": "USD", "value": 25, "items[0].item_id": "SKU1", "items[0].item_name": "Shirt",
                 "items[0].price": 25, "items[0].quantity": 2, "items[0].color": "blue"}
    assert parse_item("idA~pr9.5")["price"] == 9.5
    assert is_ga_collect("https://sgtm.shop.com/g/collect?v=2&tid=G-X") and not is_ga_collect("https://x.com/collect?v=2")


# ---------------------------------------------------------------- US-17 ecommerce
def codes(findings):
    return {f["code"] for f in findings}


def test_ecommerce_valid_purchase():
    p = {"event": "purchase", "ecommerce": {"transaction_id": "T1", "value": 50, "currency": "USD",
                                            "items": [{"item_id": "A", "price": 25, "quantity": 2}]}}
    assert validate_ecommerce("purchase", p) == []


def test_ecommerce_findings():
    assert codes(validate_ecommerce("purchase", {"event": "purchase"})) == {"ECOMMERCE_MISSING"}
    f = codes(validate_ecommerce("purchase", {"ecommerce": {"value": 99.5, "items": {"item_id": "X"}}}))
    assert {"ECOMMERCE_ITEMS_NOT_ARRAY", "ECOMMERCE_CURRENCY_MISSING", "TRANSACTION_ID_MISSING"} <= f
    f = codes(validate_ecommerce("add_to_cart", {"ecommerce": {"currency": "usd", "items": [{"price": "x"}]}}))
    assert {"ECOMMERCE_VALUE_MISSING", "VALUE_CURRENCY_MISMATCH", "ECOMMERCE_ITEM_IDENTITY_MISSING", "ECOMMERCE_ITEM_PRICE_INVALID"} <= f
    f = codes(validate_ecommerce("begin_checkout", {"ecommerce": {"value": 100, "currency": "USD", "items": [{"item_id": "A", "price": 10, "quantity": 1}]}}))
    assert f == {"ECOMMERCE_VALUE_ITEMS_MISMATCH"}
    assert validate_ecommerce("purchase", {"ecommerce": {"items": []}})[0]["severity"] in ("HIGH", "CRITICAL")
    assert codes(validate_ecommerce("view_item", {"items": [{"item_id": "A"}], "value": 1, "currency": "USD"})) == set()  # gtag style


# ---------------------------------------------------------------- US-25/26 issues + health
def test_issue_dedupe_and_fingerprint():
    a = {"issue_code": "DL_WITHOUT_GA", "severity": "HIGH", "event_name": "x", "parameter": None, "evidence": {"n": 1}}
    b = {**a, "severity": "CRITICAL", "evidence": {"n": 2}}
    c = {**a, "event_name": "y"}
    out = dedupe_issues([a, b, c])
    assert len(out) == 2
    x = next(i for i in out if i["event_name"] == "x")
    assert x["occurrences"] == 2 and x["severity"] == "CRITICAL"
    assert fingerprint(a) == fingerprint(b) != fingerprint(c)


def test_health_is_deterministic_and_explainable():
    kw = dict(dl_count=3, ga_count=3, correlatable=3, matched=2, mismatched=1, uncertain=0, param_rows=10, param_ok=8,
              ecommerce_events=1, ecommerce_findings=1, has_measurement_id=True, gtm_status="DETECTED", config_observed=False,
              severities={"MEDIUM": 1})
    s1, b1 = compute_health(**kw)
    s2, b2 = compute_health(**kw)
    assert s1 == s2 and b1 == b2 and 0 <= s1 <= 100
    assert round(sum(d["points"] for d in b1["dimensions"]), 1) == s1
    crit, b = compute_health(**{**kw, "severities": {"CRITICAL": 1}})
    assert crit <= 49 and b["critical_cap_applied"]
    assert compute_health(**{**kw, "dl_count": 0, "ga_count": 0})[0] == 0.0
