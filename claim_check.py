"""Verify structured retail claims against explicit, dated evidence."""
from __future__ import annotations

import argparse
from datetime import date
import json
from pathlib import Path
import re
import sys


class InputError(ValueError):
    """Raised when a case does not match the input contract."""


def _object(value, path, required, optional=()):
    if not isinstance(value, dict) or any(not isinstance(key, str) for key in value):
        raise InputError(f"{path}: expected an object with string keys")
    missing = set(required) - value.keys()
    extra = value.keys() - set(required) - set(optional)
    if missing or extra:
        raise InputError(f"{path}: missing keys {sorted(missing)}, unexpected keys {sorted(extra)}")
    return value


def _list(value, path):
    if not isinstance(value, list):
        raise InputError(f"{path}: expected an array")
    return value


def _label(value, path):
    if not isinstance(value, str) or not value or value.strip() != value or any(
        ord(char) < 32 or ord(char) == 127 for char in value
    ):
        raise InputError(f"{path}: expected a nonempty single-line string without outer whitespace")
    return value


def _day(value, path):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise InputError(f"{path}: expected YYYY-MM-DD")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise InputError(f"{path}: invalid date") from exc


def _integer(value, path):
    if type(value) is not int or not 0 <= value <= 2**53 - 1:
        raise InputError(f"{path}: expected an integer between 0 and 2^53-1")
    return value


def _flag(value, path):
    if type(value) is not bool:
        raise InputError(f"{path}: expected a boolean")
    return value


def _price(value, path):
    value = _object(value, path, ("currency", "minor"))
    currency = value["currency"]
    if not isinstance(currency, str) or not re.fullmatch(r"[A-Z]{3}", currency):
        raise InputError(f"{path}.currency: expected a three-letter uppercase code")
    return {"currency": currency, "minor": _integer(value["minor"], f"{path}.minor")}


def _labels(value, path):
    labels = [_label(item, f"{path}[{i}]") for i, item in enumerate(_list(value, path))]
    if len(labels) != len(set(labels)):
        raise InputError(f"{path}: duplicate label")
    return tuple(sorted(labels))


def _unique(label, labels, path):
    if label in labels:
        raise InputError(f"{path}: duplicate identifier {label!r}")
    labels.add(label)


_ROW_KEYS = ("source_id", "sku", "effective_from", "effective_until")
_CATALOG_FIELDS = {"price": _price, "stock": _integer, "widths": _labels, "uses": _labels}
_POLICY_FIELDS = {"channel": _label, "sealed": _flag, "return_days": _integer}
_CLAIM_FIELDS = {
    "price": ({"price": _price}, {}),
    "stock": ({"stock": _integer}, {}),
    "suitability": ({}, {"width": _label, "use": _label}),
    "return_days": ({"return_days": _integer}, {"channel": _label, "sealed": _flag}),
}


def _parse_rows(rows, name, seen):
    is_catalog = name == "catalog"
    fields = _CATALOG_FIELDS if is_catalog else _POLICY_FIELDS
    records = []
    for i, raw in enumerate(_list(rows, name)):
        path = f"{name}[{i}]"
        row = _object(
            raw, path,
            _ROW_KEYS if is_catalog else (*_ROW_KEYS, *fields),
            fields if is_catalog else (),
        )
        start = _day(row["effective_from"], f"{path}.effective_from")
        end = _day(row["effective_until"], f"{path}.effective_until")
        if end <= start:
            raise InputError(f"{path}: effective_until must be after effective_from")
        source = _label(row["source_id"], f"{path}.source_id")
        _unique(source, seen, f"{path}.source_id")
        record = {
            "source_id": source,
            "sku": _label(row["sku"], f"{path}.sku"),
            "start": start,
            "end": end,
        }
        for field, parse in fields.items():
            if field in row:
                record[field] = parse(row[field], f"{path}.{field}")
        records.append(record)
    return records


def _parse_claims(claims):
    result = []
    seen = set()
    for i, raw in enumerate(_list(claims, "claims")):
        path = f"claims[{i}]"
        if not isinstance(raw, dict):
            raise InputError(f"{path}: expected an object")
        kind = _label(raw.get("kind"), f"{path}.kind")
        if kind not in _CLAIM_FIELDS:
            raise InputError(f"{path}.kind: expected one of {', '.join(_CLAIM_FIELDS)}")
        required, optional = _CLAIM_FIELDS[kind]
        claim = _object(raw, path, ("id", "sku", "kind", *required), optional)
        identifier = _label(claim["id"], f"{path}.id")
        _unique(identifier, seen, f"{path}.id")
        result.append({
            "id": identifier,
            "sku": _label(claim["sku"], f"{path}.sku"),
            "kind": kind,
            **{
                field: parse(claim[field], f"{path}.{field}")
                for field, parse in {**required, **optional}.items()
                if field in claim
            },
        })
    return result


def _result(claim, status, reason, rows=(), **detail):
    return {
        "claim_id": claim["id"],
        "kind": claim["kind"],
        "sku": claim["sku"],
        "status": status,
        "reason": reason,
        "source_ids": sorted(row["source_id"] for row in rows),
        **detail,
    }


def _observed(rows, fields):
    return [
        {
            "source_id": row["source_id"],
            "effective_from": row["start"].isoformat(),
            "effective_until": row["end"].isoformat(),
            **{
                name: list(row[name]) if isinstance(row[name], tuple) else row[name]
                for name in fields if name in row
            },
        }
        for row in sorted(rows, key=lambda row: row["source_id"])
    ]


def _verify(claim, day, catalog, policies):
    kind = claim["kind"]
    rows = (policies if kind == "return_days" else catalog).get(claim["sku"], [])
    if kind == "return_days":
        if "channel" not in claim or "sealed" not in claim:
            return _result(claim, "unknown", "missing_policy_scope")
        rows = [
            row for row in rows
            if row["channel"] == claim["channel"] and row["sealed"] == claim["sealed"]
        ]
        fields = ("return_days",)
    elif kind == "suitability":
        if "width" not in claim or "use" not in claim:
            return _result(claim, "unknown", "missing_suitability_scope")
        fields = ("widths", "uses")
    else:
        fields = (kind,)

    relevant = [row for row in rows if any(field in row for field in fields)]
    current = [row for row in relevant if row["start"] <= day < row["end"]]
    if not current:
        expired = [row for row in relevant if row["end"] <= day]
        future = [row for row in relevant if row["start"] > day]
        if expired and future:
            return _result(claim, "unknown", "evidence_gap", [*expired, *future])
        if expired:
            return _result(claim, "unknown", "stale_evidence", expired)
        if future:
            return _result(claim, "unknown", "not_yet_effective", future)
        return _result(claim, "unknown", "missing_evidence")

    values = {}
    missing = False
    conflict = False
    for field in fields:
        known = [row[field] for row in current if field in row]
        if not known:
            missing = True
            continue
        if any(value != known[0] for value in known[1:]):
            conflict = True
        values[field] = known[0]

    observed_fields = (*fields, "channel", "sealed") if kind == "return_days" else fields
    detail = {"observed": _observed(current, observed_fields)}
    if conflict:
        return _result(claim, "unknown", "conflicting_evidence", current, **detail)
    if missing:
        return _result(claim, "unknown", "missing_field", current, **detail)
    if kind == "suitability":
        if claim["width"] not in values["widths"] or claim["use"] not in values["uses"]:
            return _result(claim, "unsupported", "outside_listed_suitability", current, **detail)
    elif claim[kind] != values[kind]:
        return _result(claim, "contradicted", "value_mismatch", current, **detail)
    return _result(claim, "supported", "exact_evidence_match", current, **detail)


def _index(rows):
    indexed = {}
    for row in rows:
        indexed.setdefault(row["sku"], []).append(row)
    return indexed


def check(payload):
    """Return JSON-ready claim verdicts, without file access or external calls."""
    payload = _object(payload, "input", ("as_of", "catalog", "policies", "claims"))
    day = _day(payload["as_of"], "as_of")
    seen = set()
    catalog = _index(_parse_rows(payload["catalog"], "catalog", seen))
    policies = _index(_parse_rows(payload["policies"], "policies", seen))
    claims = _parse_claims(payload["claims"])
    return {
        "as_of": payload["as_of"],
        "results": [_verify(claim, day, catalog, policies) for claim in claims],
    }


def _unique_json_object(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise InputError(f"JSON: duplicate key {key!r}")
        obj[key] = value
    return obj


def _reject_constant(value):
    raise InputError(f"JSON: invalid number literal {value}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="UTF-8 JSON case")
    parser.add_argument(
        "--require-supported", action="store_true",
        help="exit 1 if a claim is not supported or the claim array is empty",
    )
    args = parser.parse_args(argv)
    try:
        with args.input.open("r", encoding="utf-8") as stream:
            payload = json.load(
                stream, object_pairs_hook=_unique_json_object, parse_constant=_reject_constant
            )
        report = check(payload)
    except (OSError, ValueError, RecursionError) as exc:
        print(f"claim_check: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(report, indent=2, sort_keys=True))
    if args.require_supported and (
        not report["results"] or any(result["status"] != "supported" for result in report["results"])
    ):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
