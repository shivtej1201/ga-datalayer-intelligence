"""Ecommerce validation engine (US-17)."""
from __future__ import annotations

import re
from typing import Any

ECOMMERCE_EVENTS = {
    "view_item", "view_item_list", "select_item", "add_to_cart", "remove_from_cart", "view_cart",
    "begin_checkout", "add_shipping_info", "add_payment_info", "purchase", "refund",
    "add_to_wishlist", "view_promotion", "select_promotion",
}
# Events for which GA4 requires/strongly expects value + currency for revenue reporting.
VALUE_EVENTS = {"add_to_cart", "remove_from_cart", "view_cart", "begin_checkout", "add_shipping_info",
                "add_payment_info", "purchase", "refund", "view_item", "add_to_wishlist"}
ITEM_EVENTS = ECOMMERCE_EVENTS - {"refund", "view_promotion", "select_promotion"}
TRANSACTION_EVENTS = {"purchase", "refund"}
REVENUE_EVENTS = {"purchase", "refund"}
_CURRENCY = re.compile(r"^[A-Z]{3}$")


def _f(code: str, severity: str, message: str, field: str | None = None, **evidence) -> dict:
    return {"code": code, "severity": severity, "message": message, "parameter": field, "evidence": evidence}


def _is_num(v: Any) -> bool:
    if isinstance(v, bool):
        return False
    if isinstance(v, (int, float)):
        return True
    if isinstance(v, str):
        try:
            float(v)
            return True
        except ValueError:
            return False
    return False


def is_ecommerce(event_name: str | None, payload: Any) -> bool:
    return (event_name or "") in ECOMMERCE_EVENTS or (isinstance(payload, dict) and isinstance(payload.get("ecommerce"), dict))


def validate_ecommerce(event_name: str | None, payload: Any) -> list[dict]:
    """Return ecommerce findings for a single Data Layer event payload."""
    name = event_name or ""
    if not isinstance(payload, dict):
        return []
    e = payload.get("ecommerce")
    if name in ECOMMERCE_EVENTS and e is None:
        # gtag-style payloads keep ecommerce fields at the top level
        if any(k in payload for k in ("items", "value", "currency", "transaction_id")):
            e = payload
        else:
            return [_f("ECOMMERCE_MISSING", "CRITICAL" if name in REVENUE_EVENTS else "HIGH",
                       f"'{name}' is an ecommerce event but the push has no ecommerce object.", "ecommerce",
                       event=name)]
    if e is None:
        return []
    if not isinstance(e, dict):
        return [_f("ECOMMERCE_MISSING", "HIGH", f"ecommerce is {type(e).__name__}, expected an object.", "ecommerce", value=str(e)[:80])]

    out: list[dict] = []
    items = e.get("items")
    if "items" in e and not isinstance(items, list):
        out.append(_f("ECOMMERCE_ITEMS_NOT_ARRAY", "HIGH", "ecommerce.items exists but is not an array.", "items",
                      actual_type=type(items).__name__))
    elif name in ITEM_EVENTS and not items:
        out.append(_f("ECOMMERCE_ITEMS_MISSING", "HIGH", f"'{name}' has no ecommerce.items.", "items"))

    computed = 0.0
    computable = isinstance(items, list) and bool(items)
    if isinstance(items, list):
        for i, item in enumerate(items[:200]):
            if not isinstance(item, dict):
                out.append(_f("ECOMMERCE_ITEM_INVALID", "HIGH", f"ecommerce.items[{i}] is not an object.", f"items[{i}]"))
                computable = False
                continue
            if not item.get("item_id") and not item.get("item_name"):
                out.append(_f("ECOMMERCE_ITEM_IDENTITY_MISSING", "MEDIUM",
                              f"ecommerce.items[{i}] has neither item_id nor item_name.", f"items[{i}].item_id"))
            if "price" in item and not _is_num(item["price"]):
                out.append(_f("ECOMMERCE_ITEM_PRICE_INVALID", "MEDIUM", f"ecommerce.items[{i}].price is not numeric.",
                              f"items[{i}].price", value=str(item["price"])[:40]))
                computable = False
            if "quantity" in item and not _is_num(item["quantity"]):
                out.append(_f("ECOMMERCE_ITEM_QUANTITY_INVALID", "MEDIUM", f"ecommerce.items[{i}].quantity is not numeric.",
                              f"items[{i}].quantity", value=str(item["quantity"])[:40]))
                computable = False
            if computable and _is_num(item.get("price", None)):
                qty = float(item["quantity"]) if _is_num(item.get("quantity")) else 1.0
                computed += float(item["price"]) * qty
            elif "price" not in item:
                computable = False

    has_value, has_currency = "value" in e and e["value"] not in (None, ""), "currency" in e and e["currency"] not in (None, "")
    if name in VALUE_EVENTS and not has_value:
        out.append(_f("ECOMMERCE_VALUE_MISSING", "HIGH" if name in REVENUE_EVENTS else "MEDIUM",
                      f"'{name}' has no ecommerce.value.", "value"))
    if has_value and not _is_num(e["value"]):
        out.append(_f("ECOMMERCE_VALUE_INVALID", "HIGH", "ecommerce.value is not numeric.", "value", value=str(e["value"])[:40]))
    if (has_value or name in VALUE_EVENTS) and not has_currency:
        out.append(_f("ECOMMERCE_CURRENCY_MISSING", "HIGH" if name in REVENUE_EVENTS else "MEDIUM",
                      "ecommerce.value is present but currency is missing." if has_value else f"'{name}' has no currency.",
                      "currency"))
    if has_currency and not (isinstance(e["currency"], str) and _CURRENCY.match(e["currency"])):
        out.append(_f("VALUE_CURRENCY_MISMATCH", "MEDIUM", "currency is not an ISO 4217 code (e.g. 'USD').", "currency",
                      value=str(e["currency"])[:20]))
    elif has_currency and not has_value and name in VALUE_EVENTS:
        out.append(_f("VALUE_CURRENCY_MISMATCH", "MEDIUM", "currency is present but value is missing.", "value"))
    if has_value and _is_num(e["value"]) and computable and computed > 0:
        value = float(e["value"])
        if abs(value - computed) > max(0.01, 0.005 * computed) and name not in ("refund",):
            out.append(_f("ECOMMERCE_VALUE_ITEMS_MISMATCH", "LOW",
                          f"value {value:g} differs from sum(price x quantity) {computed:g} (may include tax/shipping/discount).",
                          "value", value=value, computed=round(computed, 2)))
    if name in TRANSACTION_EVENTS and not e.get("transaction_id"):
        out.append(_f("TRANSACTION_ID_MISSING", "CRITICAL" if name == "purchase" else "HIGH",
                      f"'{name}' has no transaction_id; GA4 cannot deduplicate revenue.", "transaction_id"))
    return out
