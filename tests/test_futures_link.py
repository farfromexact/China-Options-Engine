from __future__ import annotations

import json
import shutil
import unittest
from datetime import date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

import futures_link
from eod_enrich import build_radar_summary


class FrozenDateTime(datetime):
    @classmethod
    def now(cls, tz=None):  # type: ignore[override]
        return datetime(2026, 8, 8, 6, 0, tzinfo=tz)


class FuturesLinkTests(unittest.TestCase):
    def test_already_current_never_relinks_existing_snapshot(self) -> None:
        for run_day in (date(2026, 11, 27), date(2026, 11, 30)):
            with self.subTest(run_day=run_day), TemporaryDirectory() as directory:
                root = Path(directory)
                status = root / "last_run_status.json"
                status.write_text(json.dumps({"outcome": "already_current", "published": False}))
                latest, radar = root / "latest.json", root / "radar_latest.json"
                snapshot_dir = root / "snapshots"
                snapshot_dir.mkdir()
                snapshot = snapshot_dir / "2026-11-27.json"
                files = (latest, radar, snapshot)
                original = b'{"date":"2026-11-27","data_fresh":true}\n'
                for file in files:
                    file.write_bytes(original)
                with (
                    patch("futures_link.LATEST_PATH", latest),
                    patch("futures_link.RADAR_LATEST_PATH", radar),
                    patch("futures_link.STATUS_PATH", status),
                    patch("futures_link.SNAPSHOT_DIR", snapshot_dir),
                    patch("futures_link.datetime") as clock,
                    patch("futures_link.parse_future_rows") as fetch_futures,
                    patch("futures_link.collect_cash_market") as fetch_cash,
                ):
                    clock.now.return_value = datetime.combine(run_day, datetime.min.time())
                    futures_link.main()
                fetch_futures.assert_not_called()
                fetch_cash.assert_not_called()
                self.assertEqual(json.loads(status.read_text())["futures_linkage"]["status"], "skipped")
                for file in files:
                    self.assertEqual(file.read_bytes(), original)

    def test_main_writes_history_linkage_for_verified_history_products(self) -> None:
        source = json.loads(
            (Path("data") / "snapshots" / "2026-08-07.json").read_text(
                encoding="utf-8"
            )
        )

        root = Path.cwd() / f".test-futures-link-{uuid4().hex}"
        root.mkdir()
        self.addCleanup(shutil.rmtree, root, True)
        latest_path = root / "latest.json"
        radar_path = root / "radar_latest.json"
        status_path = root / "last_run_status.json"
        snapshot_dir = root / "snapshots"
        snapshot_dir.mkdir()
        latest_path.write_text(json.dumps(source), encoding="utf-8")
        radar_path.write_text(json.dumps(build_radar_summary(source)), encoding="utf-8")

        with (
            patch("futures_link.LATEST_PATH", latest_path),
            patch("futures_link.RADAR_LATEST_PATH", radar_path),
            patch("futures_link.STATUS_PATH", status_path),
            patch("futures_link.SNAPSHOT_DIR", snapshot_dir),
            patch("futures_link.datetime", FrozenDateTime),
            patch("futures_link.collect_cash_market", return_value={"status": "missing"}),
            patch(
                "futures_link.parse_future_rows",
                return_value=(
                    {product: [] for product in futures_link.FUTURE_PRODUCTS},
                    source["futures"]["source_status"],
                ),
            ) as parse_future_rows,
            patch(
                "futures_link.summarize_product",
                side_effect=lambda product, _contracts: source["futures"]["products"][
                    product
                ],
            ),
        ):
            futures_link.main()

        parse_future_rows.assert_called_once_with(date(2026, 8, 7))

        output = json.loads(latest_path.read_text(encoding="utf-8"))
        self.assertIn("history_futures_option_linkage", output)
        self.assertEqual(
            output["history_futures_option_linkage"]["IF"]["direct_option_product"],
            "IO",
        )
        self.assertEqual(
            json.loads(status_path.read_text(encoding="utf-8"))["futures_linkage"]["status"],
            "ok",
        )
        self.assertTrue((snapshot_dir / "2026-08-07.json").exists())


if __name__ == "__main__":
    unittest.main()
