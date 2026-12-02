import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from claim_check import InputError, check


HERE = Path(__file__).resolve().parent


class ClaimTests(unittest.TestCase):
    def setUp(self):
        self.case = json.loads((HERE / "demo.json").read_text(encoding="utf-8"))

    def report(self):
        return check(self.case)["results"]

    def catalog_overlay(self, **updates):
        source = {**self.case["catalog"][0], "source_id": "overlay", **updates}
        self.case["catalog"].append(source)
        return source

    def test_demo_verdicts_and_source(self):
        results = self.report()
        self.assertEqual(
            [value["status"] for value in results],
            ["supported", "supported", "supported", "unsupported",
             "supported", "contradicted", "unknown"],
        )
        self.assertEqual(results[5]["source_ids"], ["returns-store-april"])
        self.assertEqual(results[5]["observed"][0]["return_days"], 0)
        self.assertEqual(results[6]["source_ids"], [])

    def test_first_return_row_baseline_misclassifies_demonstration(self):
        def first_sku_match(claim):
            for row in self.case["policies"]:
                if row["sku"] == claim["sku"]:
                    return "supported" if row["return_days"] == claim["return_days"] else "contradicted"
            return "unknown"

        expected = ["supported", "contradicted", "unknown"]
        self.assertEqual([first_sku_match(row) for row in self.case["claims"][4:]], [expected[0]] * 3)
        self.assertEqual([row["status"] for row in self.report()[4:]], expected)

    def test_ineligible_expiry_is_exclusive(self):
        self.case["as_of"] = "2026-05-01"
        self.assertEqual(self.report()[0]["reason"], "stale_evidence")
        self.assertEqual(self.report()[4]["reason"], "stale_evidence")

    def test_effective_start_included(self):
        self.case["as_of"] = "2026-04-01"
        self.assertEqual(self.report()[0]["status"], "supported")

    def test_before_effective_start(self):
        self.case["as_of"] = "2026-03-31"
        row = self.report()[0]
        self.assertEqual(row["reason"], "not_yet_effective")
        self.assertEqual(row["source_ids"], ["catalog-s17-w-april"])

    def test_gap_between_prices_is_not_bridged(self):
        self.case["as_of"] = "2026-05-05"
        self.catalog_overlay(effective_from="2026-05-07", effective_until="2026-06-01")
        self.assertEqual(self.report()[0]["reason"], "evidence_gap")

    def test_exact_adjacent_intervals(self):
        self.case["as_of"] = "2026-05-01"
        self.catalog_overlay(
            effective_from="2026-05-01", effective_until="2026-06-01",
            price={"currency": "CNY", "minor": 32100},
        )
        row = self.report()[0]
        self.assertEqual(row["status"], "contradicted")
        self.assertEqual(row["source_ids"], ["overlay"])

    def test_conflict_blocks_only_relevant_field(self):
        self.catalog_overlay(stock=6)
        results = self.report()
        self.assertEqual(results[0]["status"], "supported")
        self.assertEqual(results[1]["reason"], "conflicting_evidence")
        self.assertEqual([r["stock"] for r in results[1]["observed"]], [7, 6])

    def test_policy_conflict_only_in_exact_scope(self):
        self.case["policies"].append({
            **self.case["policies"][1],
            "source_id": "returns-store-other-copy",
            "return_days": 30,
        })
        self.assertEqual(self.report()[4]["status"], "supported")
        self.assertEqual(self.report()[5]["reason"], "conflicting_evidence")

    def test_one_minor_unit_and_currency_mismatches(self):
        for price in ({"currency": "CNY", "minor": 31999}, {"currency": "USD", "minor": 32000}):
            with self.subTest(price=price):
                self.case["claims"][0]["price"] = price
                self.assertEqual(self.report()[0]["status"], "contradicted")

    def test_missing_and_false_seal_distinct(self):
        row = self.case["claims"][4]
        row["sealed"] = False
        self.assertEqual(self.report()[4]["reason"], "missing_evidence")
        del row["sealed"]
        self.assertEqual(self.report()[4]["reason"], "missing_policy_scope")

    def test_exact_sku_never_aliases(self):
        self.case["claims"][0]["sku"] = "s17-w"
        self.assertEqual(self.report()[0]["reason"], "missing_evidence")

    def test_unknown_stock_distinguished_from_zero(self):
        del self.case["catalog"][0]["stock"]
        self.case["claims"][1]["stock"] = 0
        self.assertEqual(self.report()[1]["status"], "unknown")
        self.case["catalog"][0]["stock"] = 0
        self.assertEqual(self.report()[1]["status"], "supported")

    def test_missing_suitability_evidence_and_context(self):
        del self.case["catalog"][0]["uses"]
        self.assertEqual(self.report()[2]["reason"], "missing_field")
        del self.case["claims"][2]["width"]
        self.assertEqual(self.report()[2]["reason"], "missing_suitability_scope")

    def test_multisource_results_deterministic(self):
        self.case["catalog"][0]["widths"] = ["wide", "standard"]
        overlay = self.catalog_overlay(widths=["standard", "wide"])
        first = self.report()
        self.case["catalog"].reverse()
        self.case["policies"].reverse()
        self.assertEqual(self.report(), first)
        self.assertEqual(first[2]["status"], "supported")
        self.assertEqual(first[2]["source_ids"], ["catalog-s17-w-april", overlay["source_id"]])

    def test_duplicate_sources_and_claims_rejected(self):
        self.case["catalog"].append(dict(self.case["catalog"][0]))
        with self.assertRaisesRegex(InputError, "duplicate identifier"):
            self.report()
        self.case["catalog"].pop()
        self.case["claims"].append(dict(self.case["claims"][0]))
        with self.assertRaisesRegex(InputError, "duplicate identifier"):
            self.report()

    def test_noninteger_stock_and_price_are_invalid(self):
        for invalid in (True, -1, 7.0, 2**53):
            with self.subTest(invalid=invalid):
                self.case["catalog"][0]["stock"] = invalid
                with self.assertRaises(InputError):
                    self.report()
                self.case["catalog"][0]["stock"] = 7
                self.case["claims"][0]["price"]["minor"] = invalid
                with self.assertRaises(InputError):
                    self.report()
                self.case["claims"][0]["price"]["minor"] = 32000

    def test_typo_impossible_day_and_inverted_range(self):
        self.case["claims"][0]["price_cents"] = 32000
        with self.assertRaisesRegex(InputError, "unexpected keys"):
            self.report()
        del self.case["claims"][0]["price_cents"]
        self.case["as_of"] = "2026-02-29"
        with self.assertRaisesRegex(InputError, "invalid date"):
            self.report()
        self.case["as_of"] = "2026-04-10"
        self.case["catalog"][0]["effective_until"] = "2026-04-01"
        with self.assertRaisesRegex(InputError, "must be after"):
            self.report()


class CommandTests(unittest.TestCase):
    def command(self, path, *options):
        return subprocess.run(
            [sys.executable, str(HERE / "claim_check.py"), str(path), *options],
            capture_output=True, text=True, check=False,
        )

    def test_cli_reports_and_gates(self):
        plain = self.command(HERE / "demo.json")
        gated = self.command(HERE / "demo.json", "--require-supported")
        self.assertEqual((plain.returncode, gated.returncode), (0, 1))
        self.assertEqual(plain.stdout, gated.stdout)
        self.assertEqual(
            json.loads(plain.stdout), check(json.loads((HERE / "demo.json").read_text(encoding="utf-8")))
        )

    def test_empty_gate_fails_and_supported_subset_succeeds(self):
        case = json.loads((HERE / "demo.json").read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "extract.json"
            case["claims"] = case["claims"][:3]
            path.write_text(json.dumps(case), encoding="utf-8")
            self.assertEqual(self.command(path, "--require-supported").returncode, 0)
            case["claims"] = []
            path.write_text(json.dumps(case), encoding="utf-8")
            self.assertEqual(self.command(path, "--require-supported").returncode, 1)

    def test_cli_rejects_ambiguous_and_non_json_numbers(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bad.json"
            for invalid in ('{"x": {"a": 1, "a": 2}}', '{"x": NaN}', '{"x": Infinity}'):
                with self.subTest(invalid=invalid):
                    path.write_text(invalid, encoding="utf-8")
                    reply = self.command(path)
                    self.assertEqual(reply.returncode, 2)
                    self.assertEqual(reply.stdout, "")
                    self.assertNotIn("Traceback", reply.stderr)


if __name__ == "__main__":
    unittest.main()
