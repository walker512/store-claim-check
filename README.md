# Store Claim Check

**The same 30-day promise can be right online and wrong in-store.** Store Claim Check checks structured sales claims against dated SKU and return-policy evidence. It flags stale, missing, and conflicting facts instead of letting the first catalog match win.

Python 3.10 or later, standard library only. No keys, internet access, or model required. The included catalog and return policy are fictional.

## Run it

```sh
python claim_check.py demo.json
python -m unittest -v
```

| Demo claim | Verdict | Why |
| --- | --- | --- |
| S17-W costs CNY 320 and has seven units | Supported (two claims) | Both independently match the dated catalog |
| Wide, dry-indoor use | Supported | Both tags match this variant |
| Same shoe for wet-outdoor use | Unsupported | The explicit suitability tags do not include it |
| Sealed online purchase: 30 days | Supported | Online rule supplies 30 |
| Sealed in-store purchase: 30 days | Contradicted | In-store rule supplies 0 |
| Sealed purchase, channel unknown: 30 days | Unknown | The tool cannot select a rule |

The test suite runs a simple first-row-by-SKU baseline on the three policy claims above. It accepts all three (1/3 matches the expected verdicts); the scoped checker distinguishes all three (3/3). This is one synthetic regression, not a platform benchmark or a claim of superiority to other tools.

## Input and output

Use [demo.json](demo.json) as a copyable case. A case has exactly four top-level keys:

- `as_of`: explicit date, never the host's clock. Use ISO calendar dates `YYYY-MM-DD`.
- `catalog`: dated evidence records. Each has `source_id`, `sku`, `effective_from`, `effective_until`, plus optional `price`, `stock`, `widths`, `uses`. Absent values are unknown, not zero or empty. An explicit empty tag array offers no positive suitability evidence.
- `policies`: records with the same identity/time keys plus `channel`, Boolean `sealed`, and integer `return_days`. Exact SKU, channel, and seal state must all match; there is no default policy, wildcard, or implicit fallback. In the demo, 0 represents no discretionary return window.
- `claims`: objects with a unique `id`, `sku`, and `kind`. For `price`, pass `price: {"currency":"CNY","minor":32000}`. For `stock`, pass exact integer `stock`. For `suitability`, pass both `width` and `use`. For `return_days`, pass exact integer `return_days` and the conditions `channel` and `sealed`. Omitting a condition returns unknown.

All evidence intervals are start-inclusive and end-exclusive. Future records cannot support today’s claim, and expired records cannot override current evidence. A gap produces unknown. If multiple current records disagree on a relevant field, the verdict is unknown and the report shows the conflicting observations. Evidence for other fields remains usable. String labels match exactly and case-sensitively. Each `source_id` identifies one evidence row and must be unique within the case. Conservative overlapping disagreements are not resolved by data order.

Money travels as an integer in the specified currency’s minor units. No currency conversion, floating-point math, currency code registry lookup, or assumption that all currencies have two decimal digits. Stock is the count for the SKU and scope supplied by the caller, not a promise of live inventory. Suitability compares independent variant attributes: every row must describe one concrete SKU, and its uses must apply across its listed widths. Use a distinct SKU per variant when widths have different supported uses.

`check(payload)` returns a dictionary containing `as_of` and `results` in claim order. Each result contains `claim_id`, `sku`, `kind`, `status`, `reason`, and `source_ids`. When there is current evidence, `observed` gives the related values and evidence dates. The possible statuses are:

- **Supported:** current matching evidence.
- **Contradicted:** valid current evidence disagrees with an exact value claim.
- **Unsupported:** complete current suitability tags do not support the proposed use or width; this does not prove physical impossibility.
- **Unknown:** scope or evidence is missing, outside its validity period, or inconsistent.

## Automate a check

```sh
python claim_check.py claims.json --require-supported > report.json
```

In report mode a valid case exits 0 regardless of the verdicts. With `--require-supported`, exit 0 requires a nonempty claim list with all verdicts supported. Exit 1 means a valid case failed that gate; a JSON report is still emitted. Exit 2 means malformed input or a file error, with no JSON on stdout. Duplicate JSON keys, unexpected fields, numeric strings, floats, negative values, and Boolean numbers are rejected. Nonnegative numeric fields are limited to `2^53 - 1` for safe JSON exchange.

For Python callers:

```python
from claim_check import check
import json

with open("demo.json", encoding="utf-8") as case:
    print(check(json.load(case))["results"][0]["reason"])
```

The checker does not extract claims from conversations, authenticate supplied records, enforce a store’s policies, or infer a real customer’s needs. Only include data you intend to expose in the report; use opaque evidence identifiers rather than credentials or personal data. For region, branch, channel-specific inventory, or other conditions beyond this contract, pre-scope your snapshots to a single relevant context before submitting a case.

MIT · walker512
