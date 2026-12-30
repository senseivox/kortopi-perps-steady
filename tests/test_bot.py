import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import bot


def make_bot(transport=None):
    tmp = tempfile.mkdtemp()
    state = bot.State(os.path.join(tmp, "state.json"))
    return bot.Bot(transport or bot.MockTransport(), "abcd1234", state)


class TestHelpers(unittest.TestCase):
    def test_round_down_step(self):
        self.assertEqual(bot.round_down_step(12345, 100), 12300)

    def test_round_price(self):
        self.assertAlmostEqual(bot.round_price(1.085432, 0.00001), 1.08543)

    def test_fnum_rejects_nan_inf(self):
        self.assertEqual(bot.fnum(float("nan")), 0.0)
        self.assertEqual(bot.fnum(float("inf")), 0.0)
        self.assertEqual(bot.fnum("12.5"), 12.5)

    def test_flatten_window(self):
        self.assertTrue(bot.in_flatten_window(
            datetime(2027, 1, 2, 23, 30, tzinfo=timezone.utc)))
        self.assertFalse(bot.in_flatten_window(
            datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)))


class TestTick(unittest.TestCase):
    def test_entry_orders_tagged_and_capped(self):
        b = make_bot()
        hb = b.tick(datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc))
        self.assertEqual(len(hb["orders"]), 6)
        for order in hb["orders"]:
            self.assertRegex(order["client_order_id"], r"^mf1\.abcd1234\.\d+$")
            self.assertLessEqual(float(order["notional"]), 0.24 * 100000)
        total = sum(float(o["notional"]) for o in hb["orders"])
        self.assertLessEqual(total, 0.48 * 100000 + 1)

    def test_mock_serves_account_and_positions_only(self):
        t = bot.MockTransport()
        status, account = t.request("GET", "/v1/account")
        self.assertEqual(status, 200)
        self.assertEqual(float(account["equity"]), 100000.0)
        self.assertEqual(float(account["cash"]), 100000.0)
        status, positions = t.request("GET", "/v1/positions")
        self.assertEqual(status, 200)
        self.assertEqual(positions, {"items": []})
        status, _ = t.request(
            "GET", "/v1/agents/kortopi-perps-steady/portfolio")
        self.assertEqual(status, 404)

    def test_positions_market_value_already_signed(self):
        # Venue: market_value short sudah negatif. Jangan dikali
        # tanda qty lagi (bug tanda ganda membengkakkan short).
        b = make_bot()
        signed = b._positions({"items": [
            {"symbol": "BTC-PERP.HYPERLIQUID", "qty": "0.5",
             "market_value": "4000"},
            {"symbol": "HYPE-PERP.HYPERLIQUID", "qty": "-2519.02",
             "market_value": "-164373.61"},
        ]})
        self.assertEqual(signed["BTC-PERP.HYPERLIQUID"], 4000.0)
        self.assertEqual(signed["HYPE-PERP.HYPERLIQUID"], -164373.61)

    def test_oversized_short_flattens_with_buy_not_sell(self):
        # Regresi 422 order_refused: short ~160rb per simbol harus
        # ditutup dengan BUY (mengurangi), bukan sell menambah short.
        t = bot.MockTransport()
        for symbol in ("HYPE-PERP.HYPERLIQUID", "XRP-PERP.HYPERLIQUID",
                       "DOGE-PERP.HYPERLIQUID"):
            t.positions[symbol] = {"qty": "-1", "market_value": "-160000"}
        b = make_bot(t)
        hb = b.tick(datetime(2026, 12, 30, 12, 33, tzinfo=timezone.utc))
        self.assertTrue(hb["orders"])
        for order in hb["orders"]:
            self.assertEqual(order["side"], "buy")
            self.assertLessEqual(float(order["notional"]), 0.24 * 100000)

    def test_tick_reads_account_and_positions_not_portfolio(self):
        paths = []

        class RecordingTransport(bot.MockTransport):
            def request(self, method, path, body=None):
                paths.append(path)
                return super().request(method, path, body)

        b = make_bot(RecordingTransport())
        hb = b.tick(datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc))
        self.assertIn("/v1/account", paths)
        self.assertIn("/v1/positions", paths)
        self.assertFalse(any("portfolio" in p for p in paths))
        self.assertEqual(hb["equity"], 100000.0)
        self.assertEqual(len(hb["orders"]), 6)
        # Tick kedua membaca posisi mock: short harus terbaca negatif.
        hb2 = b.tick(datetime(2026, 12, 30, 12, 15, tzinfo=timezone.utc))
        self.assertLess(hb2["positions"]["HYPE-PERP.HYPERLIQUID"], 0)
        self.assertGreater(hb2["positions"]["BTC-PERP.HYPERLIQUID"], 0)

    def test_counter_unique_across_ticks(self):
        b = make_bot()
        first = b.tick(datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc))
        second = b.tick(datetime(2026, 12, 30, 12, 15, tzinfo=timezone.utc))
        ids = [o["client_order_id"] for o in first["orders"] + second["orders"]]
        self.assertEqual(len(ids), len(set(ids)))


if __name__ == "__main__":
    unittest.main()
