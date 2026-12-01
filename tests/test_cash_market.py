from __future__ import annotations

import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import patch

from cash_market import (
    collect_cash_market,
    enrich_futures_with_cash_market,
    parse_eastmoney_share_payload,
    parse_tencent_quote_text,
)


class CashMarketTests(unittest.TestCase):
    def test_parse_tencent_quote_text(self) -> None:
        values = [""] * 55
        values[1] = "沪深300"
        values[2] = "000300"
        values[3] = "4650.25"
        values[4] = "4600.00"
        values[5] = "4610.00"
        values[30] = "20260810150000"
        values[31] = "50.25"
        values[32] = "1.09"
        values[33] = "4660.00"
        values[34] = "4595.00"
        values[37] = "1234567.89"
        text = 'v_sh000300="' + "~".join(values) + '";'

        parsed = parse_tencent_quote_text(text)["sh000300"]
        self.assertEqual(parsed["code"], "000300")
        self.assertAlmostEqual(parsed["close"], 4650.25)
        self.assertAlmostEqual(parsed["previous_close"], 4600.0)
        self.assertAlmostEqual(parsed["change_pct"], 0.0109)
        self.assertAlmostEqual(parsed["turnover_cny"], 1234567.89 * 10000.0)
        self.assertIsNone(parsed["listed_shares"])

    def test_parse_tencent_etf_exact_listed_shares(self) -> None:
        values = [""] * 87
        values[1] = "沪深300ETF华泰柏瑞"
        values[2] = "510300"
        values[3] = "4.876"
        values[4] = "4.850"
        values[30] = "20260703161439"
        values[31] = "0.026"
        values[32] = "0.54"
        values[33] = "4.927"
        values[34] = "4.828"
        values[37] = "979243"
        values[44] = "832.33"
        values[45] = "832.33"
        values[61] = "ETF"
        values[72] = "17069887700"
        values[73] = "17069887700"
        values[76] = "17069887700"
        text = 'v_sh510300="' + "~".join(values) + '";'

        parsed = parse_tencent_quote_text(text)["sh510300"]
        self.assertEqual(parsed["security_type"], "ETF")
        self.assertEqual(parsed["listed_shares"], 17069887700)
        self.assertEqual(parsed["listed_shares_field"], "tencent_extended_72")
        self.assertLess(abs(parsed["share_cap_crosscheck_pct"]), 0.002)

    def test_parse_tencent_etf_rejects_share_layout_drift(self) -> None:
        values = [""] * 87
        values[1] = "300ETF"
        values[2] = "510300"
        values[3] = "4.876"
        values[30] = "20260703161439"
        values[45] = "832.33"
        values[61] = "ETF"
        values[72] = "1000000000"
        text = 'v_sh510300="' + "~".join(values) + '";'

        parsed = parse_tencent_quote_text(text)["sh510300"]
        self.assertIsNone(parsed["listed_shares"])
        self.assertIsNone(parsed["listed_shares_field"])

    def test_parse_eastmoney_total_shares(self) -> None:
        parsed = parse_eastmoney_share_payload(
            {
                "data": {
                    "f57": "510300",
                    "f58": "300ETF",
                    "f84": 12345678900,
                    "f85": 12345678900,
                    "f116": 50000000000,
                    "f117": 50000000000,
                    "f124": 1786354800,
                }
            }
        )
        self.assertEqual(parsed["share_field"], "f84_total_shares")
        self.assertEqual(parsed["total_shares"], 12345678900)

    def test_parse_eastmoney_falls_back_to_float_shares(self) -> None:
        parsed = parse_eastmoney_share_payload(
            {"data": {"f57": "510050", "f84": None, "f85": 1000000000}}
        )
        self.assertEqual(parsed["share_field"], "f85_float_shares_fallback")
        self.assertEqual(parsed["total_shares"], 1000000000)

    def test_collect_rejects_wrong_or_missing_quote_dates(self) -> None:
        day = date(2026, 11, 27)
        quotes = {
            "sh000300": {"close": 4114.32, "quote_timestamp_raw": "20261130161409"},
            "sh000016": {"close": 2834.68, "quote_timestamp_raw": "20261127161427"},
            "sh510300": {"close": 4.11, "listed_shares": 1000},
        }
        monday = datetime(2026, 11, 30, 8, tzinfo=timezone.utc).timestamp()
        with (
            patch("cash_market.fetch_tencent_quotes", return_value=(quotes, {})),
            patch("cash_market.fetch_etf_shares", return_value=(
                {"total_shares": 1000, "quote_epoch": monday}, {},
            )),
            patch("cash_market._load_previous_cash_market", return_value=None),
        ):
            cash = collect_cash_market(day, Path("unused"))

        self.assertEqual(cash["status"], "partial")
        self.assertTrue(any("sh000300" in error for error in cash["errors"]))
        self.assertIsNone(cash["reference_etfs"]["510300"]["share_change"])
        self.assertIsNone(cash["reference_etfs"]["510300"]["estimated_net_creation_redemption_cny"])
        self.assertNotIn("total_shares", cash["reference_etfs"]["510300"])
        summaries = {"IF": {"main_contract": {"close": 4075}},
                     "IH": {"main_contract": {"close": 2836.4}}}
        enrich_futures_with_cash_market(summaries, cash)
        self.assertIsNone(summaries["IF"]["cash_basis_points"])
        self.assertAlmostEqual(summaries["IH"]["cash_basis_points"], 1.72)

    def test_collect_does_not_use_misdated_prior_etf_shares(self) -> None:
        day = date(2026, 11, 30)
        quotes = {"sh510300": {
            "close": 4.11, "listed_shares": 1000, "quote_timestamp_raw": "20261130161500",
        }}
        prior = {"trade_date": "2026-11-27", "reference_etfs": {
            "510300": {"total_shares": 900, "quote_timestamp_raw": "20261130161500",
                       "share_source": "tencent_extended_quote"},
        }}
        with (
            patch("cash_market.fetch_tencent_quotes", return_value=(quotes, {})),
            patch("cash_market.fetch_etf_shares", side_effect=RuntimeError("unavailable")),
            patch("cash_market._load_previous_cash_market", return_value=prior),
        ):
            cash = collect_cash_market(day, Path("unused"))

        etf = cash["reference_etfs"]["510300"]
        self.assertEqual(etf["total_shares"], 1000)
        self.assertIsNone(etf["estimated_net_creation_redemption_cny"])

    def test_enrich_futures_with_true_cash_basis_and_etf_flow(self) -> None:
        futures = {
            "IF": {
                "main_contract": {
                    "symbol": "IF2609",
                    "close": 4644.6,
                    "dte_calendar": 39,
                }
            }
        }
        cash_market = {
            "indices": {
                "000300": {
                    "close": 4660.0,
                    "change_pct": 0.005,
                    "turnover_cny": 250000000000.0,
                }
            },
            "reference_etfs": {
                "510300": {
                    "close": 4.66,
                    "total_shares": 10000000000,
                    "previous_total_shares": 9800000000,
                    "share_change": 200000000,
                    "share_change_pct": 200000000 / 9800000000,
                    "estimated_net_creation_redemption_cny": 932000000.0,
                    "flow_method": "daily total-share change * ETF market close",
                }
            },
        }

        enrich_futures_with_cash_market(futures, cash_market)
        summary = futures["IF"]
        self.assertAlmostEqual(summary["cash_basis_points"], -15.4)
        self.assertAlmostEqual(summary["cash_basis_pct"], -15.4 / 4660.0)
        self.assertAlmostEqual(
            summary["annualized_cash_basis_pct_inferred"],
            (-15.4 / 4660.0) * 365.0 / 39.0,
        )
        self.assertEqual(summary["reference_etf_code"], "510300")
        self.assertEqual(summary["reference_etf_share_change"], 200000000)
        self.assertEqual(
            summary["reference_etf_estimated_net_creation_redemption_cny"],
            932000000.0,
        )


if __name__ == "__main__":
    unittest.main()
