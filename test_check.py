"""Tests for the announced-publish quiet window (python3 test_check.py). No network."""
import io, contextlib, unittest, check

T0 = check.ts("2026-12-19T19:00:00Z")
WIN = {"from": "2026-12-19T18:50:00Z", "until": "2026-12-19T19:30:00Z", "by": "release_integrator"}


class Clock:
    def __init__(self, t): self.t = t
    def now(self): return self.t
    def sleep(self, s): self.t += s


def run(outage, window, minutes=20, mailed=False, start=T0, rnd_down=None):
    """outage = (first_round, last_round) down, inclusive. Returns (exit_code, log lines, rounds run)."""
    c = Clock(start); rounds = []
    def rnd(i):
        rounds.append(i); c.t += 1
        if rnd_down is not None: return ["app health (pplx host): HTTP 503"] if i in rnd_down else []
        return ["app health (pplx host): HTTP 503"] if outage and outage[0] <= i <= outage[1] else []
    out = io.StringIO(); code = 0
    with contextlib.redirect_stdout(out):
        try:
            check.main(["--minutes", str(minutes)], round_fn=rnd, clock=c.now, sleep=c.sleep, window_fn=lambda: window, mailed_fn=lambda s: mailed)
        except SystemExit as e:
            code = e.code
    return code, out.getvalue().splitlines(), rounds


class Window(unittest.TestCase):
    def test_active(self):
        self.assertTrue(check.active_window(WIN, T0))
        self.assertIsNone(check.active_window(WIN, check.ts("2026-12-19T19:30:00Z")))
        self.assertIsNone(check.active_window(WIN, check.ts("2026-12-19T18:49:59Z")))
        self.assertIsNone(check.active_window(None, T0))
        self.assertIsNone(check.active_window({"from": "junk", "until": "x"}, T0))

    def test_cap_60_min(self):
        w = {"from": "2026-12-19T18:00:00Z", "until": "2026-12-20T18:00:00Z"}
        self.assertTrue(check.active_window(w, check.ts("2026-12-19T18:59:59Z")))
        self.assertIsNone(check.active_window(w, check.ts("2026-12-19T19:00:00Z")))


class Behaviour(unittest.TestCase):
    def test_outside_window_unchanged(self):
        code, log, rounds = run((3, 3), None)
        self.assertEqual(code, 1); self.assertEqual(rounds[-1], 3)
        self.assertTrue(any("LOT DECODER DOWN" in l for l in log))

    def test_four_min_outage_in_window_stays_green(self):
        code, log, rounds = run((2, 5), WIN)
        self.assertIn(code, (0, None)); self.assertEqual(len(rounds), 20)
        self.assertEqual(sum("::warning" in l for l in log), 4)
        self.assertFalse(any("DOWN:" in l and "LOT DECODER DOWN" in l for l in log))

    def test_six_min_outage_in_window_fails_once_at_5_min(self):
        code, log, rounds = run((2, 7), WIN)
        self.assertEqual(code, 1)
        self.assertEqual(rounds[-1], 7)  # first failed round 2 + 5 minutes
        self.assertTrue(any("STILL DOWN after 5.0 min" in l for l in log))
        self.assertEqual(sum("::warning" in l for l in log), 5)

    def test_already_mailed_this_window_stays_green(self):
        code, log, rounds = run((0, 15), WIN, mailed=True)
        self.assertIn(code, (0, None)); self.assertEqual(sum("::warning" in l for l in log), 16)

    def test_window_expires_mid_outage_back_to_normal(self):
        w = {"from": "2026-12-19T18:50:00Z", "until": "2026-12-19T19:02:00Z"}
        code, log, rounds = run((0, 15), w)
        self.assertEqual(code, 1); self.assertTrue(any("LOT DECODER DOWN" in l for l in log))
        self.assertLessEqual(rounds[-1], 3)

    def test_flapping_mails_once_at_8_total_minutes(self):
        # down 4, up 1, down 4: never 5 in a row, but the 8th failed minute mails the owner once
        c = {2, 3, 4, 5, 7, 8, 9, 10, 12, 13, 14, 15}
        code, log, rounds = run(None, WIN, minutes=20, rnd_down=c)
        self.assertEqual(code, 1); self.assertEqual(rounds[-1], 10)
        self.assertTrue(any("DOWN 8 min in total, on and off" in l for l in log))

    def test_flapping_7_total_minutes_stays_green(self):
        code, log, rounds = run(None, WIN, minutes=20, rnd_down={2, 3, 4, 5, 7, 8, 9})
        self.assertIn(code, (0, None))

    def test_total_counts_only_inside_the_window(self):
        # 6 quiet... outside-window minutes are normal alerts; a fresh window starts at 0
        st = {"since": None, "mailed": False}
        for i in range(7):
            v = check.decide(["x"], T0 + i * 60, (T0, T0 + 3600), st); check.decide([], T0 + i * 60 + 30, (T0, T0 + 3600), st)
        self.assertEqual(v, "quiet"); self.assertEqual(st["total"], 7)
        self.assertEqual(check.decide(["x"], T0 + 500, (T0 + 400, T0 + 3600), st), "quiet"); self.assertEqual(st["total"], 1)

    def test_blips_reset_the_5_min_count(self):
        # down 4 min, up 1 round, down 3 min: never 5 min in a row, 7 in total -> green
        c = [2, 3, 4, 5, 7, 8, 9]
        clock = Clock(T0); out = io.StringIO(); code = 0
        def rnd(i):
            clock.t += 1
            return ["x: HTTP 502"] if i in c else []
        with contextlib.redirect_stdout(out):
            try: check.main(["--minutes", "15"], round_fn=rnd, clock=clock.now, sleep=clock.sleep, window_fn=lambda: WIN, mailed_fn=lambda s: False)
            except SystemExit as e: code = e.code
        self.assertIn(code, (0, None))

    def test_drill_still_fails(self):
        with contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit) as e: check.main(["--drill"])
        self.assertEqual(e.exception.code, 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
