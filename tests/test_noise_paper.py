import os
import sys
import unittest
from datetime import datetime, timedelta

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bot"))
import noise_paper as n  # noqa: E402


def day(date, moves, bars=78):
    """A session opening at 20,000. moves(minute) -> close minus the open."""
    t0 = int(n.session_open(date))
    out, last = [], 20000.0
    for i in range(bars):
        c = 20000.0 + moves(570 + 5 * i)
        out.append({"t": t0 + 300 * i, "o": last, "h": max(last, c), "l": min(last, c), "c": c})
        last = c
    return out


def history(count=12, start="2026-11-30"):
    d, out, k = datetime.fromisoformat(start), [], 0
    while k < count:
        if d.weekday() < 5:
            s = 1 if k % 2 else -1
            out += day(d.date().isoformat(), lambda m, s=s: 20.0 * s)      # band is about 21 points all day
            k += 1
        d += timedelta(days=1)
    return out


class NoisePaper(unittest.TestCase):
    def setUp(self):
        self.hist = history()                                              # through 2026-12-15
        self.start = int(n.session_open("2026-12-15")) + 7 * 3600
        self.rally = day("2026-12-16", lambda m: (m - 565) * 1.0)          # +5 points a bar, no pullback

    def run_at(self, hours, bars=None, state=None):
        state = state or {"started": self.start, "days": []}
        return n.update(state, bars or self.hist + self.rally, n.session_open("2026-12-16") + hours * 3600)

    def test_records_only_sessions_after_the_start(self):
        s = self.run_at(8)
        self.assertEqual([d["date"] for d in s["days"]], ["2026-12-16"])

    def test_a_session_in_progress_when_the_test_starts_is_left_out(self):
        s = self.run_at(8, state={"started": int(n.session_open("2026-12-16")) + 60, "days": []})
        self.assertEqual(s["days"], [])

    def test_nothing_is_recorded_before_the_close(self):
        self.assertEqual(self.run_at(6)["days"], [])

    def test_the_earlier_trigger_enters_first_and_both_exit_at_the_close(self):
        d = self.run_at(8)["days"][0]
        self.assertLess(d["1x"]["entry_t"], d["2x"]["entry_t"])
        self.assertEqual((d["1x"]["side"], d["1x"]["reason"], d["2x"]["reason"]), ("BUY", "close", "close"))
        self.assertAlmostEqual(d["1x"]["pnl"], d["1x"]["pts"] * 2 - 1.74, places=2)

    def test_a_recorded_session_never_changes(self):
        s = self.run_at(8)
        was = dict(s["days"][0])
        s = self.run_at(30, self.hist + day("2026-12-16", lambda m: 0.0), s)
        self.assertEqual(s["days"], [was])

    def test_trailing_stop(self):
        d = self.run_at(8, self.hist + day("2026-12-16", lambda m: 60.0 if m < 700 else -40.0))["days"][0]
        self.assertEqual(d["1x"]["reason"], "stop")

    def test_broken_download_is_skipped_not_traded(self):
        d = self.run_at(30, self.hist + self.rally[:20])["days"][0]
        self.assertIn("skipped", d)

    def test_page_renders_empty_and_full(self):
        self.assertIn("Waiting", n.markdown(self.run_at(1)))
        self.assertIn("2026-12-16", n.markdown(self.run_at(8)))


if __name__ == "__main__":
    unittest.main()
