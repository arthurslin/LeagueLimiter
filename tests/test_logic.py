"""Unit tests for League Limiter's counting and state logic (no League or UI needed)."""
import datetime
import importlib.util
import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Keep test data out of the real %LOCALAPPDATA%\LeagueLimiter.
_TMP = tempfile.mkdtemp(prefix="leaguelimiter-test-")
os.environ["LOCALAPPDATA"] = _TMP
if "--demo" not in sys.argv:
    sys.argv.append("--demo")

_spec = importlib.util.spec_from_file_location("limiter", os.path.join(ROOT, "limiter.pyw"))
lim = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(lim)


def session(game_id, mode="CLASSIC", custom=False, phase="InProgress"):
    return {"phase": phase, "gameData": {"gameId": game_id, "isCustomGame": custom,
                                         "queue": {"gameMode": mode, "description": "test"}}}


class ConfigTests(unittest.TestCase):
    def test_shipped_config_matches_defaults(self):
        with open(os.path.join(ROOT, "config.json"), encoding="utf-8") as f:
            shipped = json.load(f)
        self.assertEqual(set(shipped), set(lim.DEFAULT_CONFIG))
        self.assertEqual(shipped, lim.DEFAULT_CONFIG)

    def test_data_dir_is_isolated(self):
        self.assertTrue(lim.DATA_DIR.startswith(_TMP))


class FormatTests(unittest.TestCase):
    def test_durations(self):
        self.assertEqual(lim.fmt_duration(2 * 3600), "2h 00m")
        self.assertEqual(lim.fmt_duration(90 * 60), "1h 30m")
        self.assertEqual(lim.fmt_duration(42 * 60), "42m")
        self.assertEqual(lim.fmt_duration(5 * 60 + 7), "5m 07s")
        self.assertEqual(lim.fmt_duration(30), "30s")
        self.assertEqual(lim.fmt_duration(-5), "0s")


class CountingRuleTests(unittest.TestCase):
    cfg = dict(lim.DEFAULT_CONFIG)

    def test_normal_game_counts(self):
        self.assertTrue(lim.counts_toward_limit(session(1), self.cfg))

    def test_practice_tool_ignored_by_default(self):
        self.assertFalse(lim.counts_toward_limit(session(1, "PRACTICETOOL", custom=True), self.cfg))
        cfg = dict(self.cfg, count_practice_tool=True)
        self.assertTrue(lim.counts_toward_limit(session(1, "PRACTICETOOL", custom=True), cfg))

    def test_custom_game_ignored_by_default(self):
        self.assertFalse(lim.counts_toward_limit(session(1, custom=True), self.cfg))
        cfg = dict(self.cfg, count_custom_games=True)
        self.assertTrue(lim.counts_toward_limit(session(1, custom=True), cfg))

    def test_protected_phases_cover_whole_match(self):
        for phase in ("ChampSelect", "GameStart", "InProgress", "Reconnect", "WaitingForStats"):
            self.assertIn(phase, lim.PROTECTED_PHASES)
        self.assertFalse(lim.PROTECTED_PHASES & lim.QUEUE_PHASES)


class PlanTests(unittest.TestCase):
    T0 = 1_800_000_000.0  # fixed "now" for deterministic tests

    def setUp(self):
        if os.path.exists(lim.STATE_FILE):
            os.remove(lim.STATE_FILE)
        self.cfg = dict(lim.DEFAULT_CONFIG)
        self.st = lim.State(self.cfg)

    def status(self, at):
        return lim.plan_status(self.st.snapshot(), now=at)

    def test_no_plan(self):
        self.assertEqual(self.status(self.T0)[0], lim.NONE)

    def test_break_then_play_then_done(self):
        self.st.start_plan(120, 3, now=self.T0)
        status, secs, games = self.status(self.T0 + 60)
        self.assertEqual((status, games), (lim.BREAK, 3))
        self.assertAlmostEqual(secs, 119 * 60)
        self.assertEqual(self.status(self.T0 + 120 * 60), (lim.PLAY, 0, 3))
        after = self.T0 + 121 * 60
        for gid in (1, 2, 3):
            self.assertTrue(self.st.add_game(gid, "x", now=after))
        self.assertEqual(self.status(after)[0], lim.DONE)

    def test_no_break_plays_right_away(self):
        self.st.start_plan(0, 2, between_minutes=10, now=self.T0)
        self.assertEqual(self.status(self.T0), (lim.PLAY, 0, 2))
        self.assertTrue(self.st.add_game(1, "x", now=self.T0 + 5))

    def test_games_during_break_dont_count(self):
        self.st.start_plan(60, 2, now=self.T0)
        self.assertFalse(self.st.add_game(1, "x", now=self.T0 + 10))
        self.assertEqual(self.st.snapshot()["games"], [])

    def test_no_plan_doesnt_count(self):
        self.assertFalse(self.st.add_game(1, "x", now=self.T0))

    def test_reconnect_does_not_double_count(self):
        self.st.start_plan(0, 2, now=self.T0)
        self.assertTrue(self.st.add_game(111, "x", now=self.T0 + 1))
        self.assertFalse(self.st.add_game(111, "x", now=self.T0 + 2))
        self.assertEqual(self.status(self.T0 + 3), (lim.PLAY, 0, 1))

    def test_survives_restart(self):
        self.st.start_plan(180, 10, now=self.T0)
        again = lim.State(self.cfg)
        snap = again.snapshot()
        self.assertEqual(snap["plan"]["games"], 10)
        self.assertEqual(snap["plan"]["unlock_at"], self.T0 + 180 * 60)
        self.assertEqual(lim.plan_status(snap, now=self.T0 + 3600)[0], lim.BREAK)

    def test_old_daily_state_is_ignored(self):
        lim.save_json(lim.STATE_FILE, {"day": "2026-11-25", "limit": 1, "games": [5]})
        self.assertEqual(lim.plan_status(lim.State(self.cfg).snapshot())[0], lim.NONE)

    def test_lower_games_only_goes_down(self):
        self.st.start_plan(0, 5, now=self.T0)
        self.st.add_game(1, "x", now=self.T0 + 1)
        self.st.lower_games(8)
        self.assertEqual(self.st.snapshot()["plan"]["games"], 5)
        self.st.lower_games(3)
        self.assertEqual(self.st.snapshot()["plan"]["games"], 3)
        self.st.lower_games(0)  # can't go below games already played
        self.assertEqual(self.st.snapshot()["plan"]["games"], 1)

    def test_extend_break(self):
        self.st.start_plan(60, 1)
        before = self.st.snapshot()["plan"]["unlock_at"]
        self.st.extend_break(30)
        self.assertAlmostEqual(self.st.snapshot()["plan"]["unlock_at"], before + 1800, delta=1)
        self.st.extend_break(-30)  # ignored
        self.assertAlmostEqual(self.st.snapshot()["plan"]["unlock_at"], before + 1800, delta=1)

    def test_retire_plan(self):
        self.st.start_plan(0, 1, now=self.T0)
        self.st.add_game(1, "x", now=self.T0 + 1)
        self.st.retire_plan()
        self.assertEqual(self.status(self.T0 + 2)[0], lim.NONE)
        self.assertEqual(lim.State(self.cfg).snapshot()["plan"], None)


class BetweenGamesTests(unittest.TestCase):
    T0 = 1_800_000_000.0

    def setUp(self):
        if os.path.exists(lim.STATE_FILE):
            os.remove(lim.STATE_FILE)
        self.st = lim.State(dict(lim.DEFAULT_CONFIG))
        self.st.start_plan(60, 3, 10, now=self.T0)
        self.play = self.T0 + 3600

    def status(self, at):
        return lim.plan_status(self.st.snapshot(), now=at)

    def test_break_starts_when_game_ends(self):
        self.assertTrue(self.st.add_game(1, "t", now=self.play))
        self.assertEqual(self.status(self.play + 1800)[0], lim.PLAY)  # still in the game
        end = self.play + 1800
        self.assertTrue(self.st.end_game(now=end))
        status, secs, left = self.status(end + 60)
        self.assertEqual((status, left), (lim.COOLDOWN, 2))
        self.assertAlmostEqual(secs, 9 * 60)
        self.assertEqual(self.status(end + 600)[0], lim.PLAY)

    def test_end_game_only_once_per_game(self):
        self.st.add_game(1, "t", now=self.play)
        self.assertTrue(self.st.end_game(now=self.play + 100))
        self.assertFalse(self.st.end_game(now=self.play + 500))  # idle polls don't restart it
        self.assertEqual(self.status(self.play + 700)[0], lim.PLAY)

    def test_no_break_before_any_game(self):
        self.assertFalse(self.st.end_game(now=self.play))
        self.assertEqual(self.status(self.play)[0], lim.PLAY)

    def test_last_game_goes_to_done(self):
        for gid in (1, 2, 3):
            self.st.add_game(gid, "t", now=self.play)
        self.st.end_game(now=self.play)
        self.assertEqual(self.status(self.play + 1)[0], lim.DONE)

    def test_pending_end_survives_restart(self):
        self.st.add_game(1, "t", now=self.play)
        st2 = lim.State(dict(lim.DEFAULT_CONFIG))  # app restarted mid-game
        self.assertTrue(st2.end_game(now=self.play + 100))
        self.assertEqual(lim.plan_status(st2.snapshot(), now=self.play + 200)[0], lim.COOLDOWN)

    def test_raise_between_games_extends_current_break(self):
        self.st.add_game(1, "t", now=self.play)
        self.st.end_game(now=self.play)
        self.st.raise_between_games(20, now=self.play + 60)
        self.assertEqual(self.status(self.play + 15 * 60)[0], lim.COOLDOWN)
        self.assertEqual(self.status(self.play + 20 * 60)[0], lim.PLAY)
        self.st.raise_between_games(5, now=self.play)  # can't lower it
        self.assertEqual(self.st.snapshot()["plan"]["between_minutes"], 20)

    def test_fmt_minutes(self):
        self.assertEqual(lim.fmt_minutes(0), "none")
        self.assertEqual(lim.fmt_minutes(10), "10m")
        self.assertEqual(lim.fmt_minutes(90), "1h 30m")

class LastChoiceTests(unittest.TestCase):
    def setUp(self):
        if os.path.exists(lim.LAST_CHOICE_FILE):
            os.remove(lim.LAST_CHOICE_FILE)
        self.cfg = dict(lim.DEFAULT_CONFIG)

    def test_defaults_before_any_plan(self):
        self.assertEqual(lim.last_choice(self.cfg), {"break_minutes": 120, "games": 3,
                                                     "between_minutes": 10})

    def test_remembers_previous_plan(self):
        lim.State(self.cfg).start_plan(180, 10, 20)
        self.assertEqual(lim.last_choice(self.cfg), {"break_minutes": 180, "games": 10,
                                                     "between_minutes": 20})

    def test_bad_file_falls_back(self):
        with open(lim.LAST_CHOICE_FILE, "w") as f:
            f.write('{"games": "lots"}')
        self.assertEqual(lim.last_choice(self.cfg)["games"], 3)

class LockOutTests(unittest.TestCase):
    T0 = 1_800_000_000.0

    def setUp(self):
        if os.path.exists(lim.STATE_FILE):
            os.remove(lim.STATE_FILE)
        self.st = lim.State(dict(lim.DEFAULT_CONFIG))
        self.st.start_plan(60, 3, 10, now=self.T0)
        self.play = self.T0 + 3600

    def test_lock_out_while_playing(self):
        self.st.add_game(1, "t", now=self.play)
        self.st.lock_out()
        self.assertEqual(lim.plan_status(self.st.snapshot(), now=self.play + 1)[0], lim.DONE)
        self.assertEqual(self.st.snapshot()["plan"]["games"], 1)

    def test_lock_out_during_break_keeps_break(self):
        self.st.lock_out()
        self.assertEqual(lim.plan_status(self.st.snapshot(), now=self.T0 + 60)[0], lim.BREAK)
        self.assertEqual(lim.plan_status(self.st.snapshot(), now=self.play)[0], lim.DONE)

    def test_lock_out_survives_restart(self):
        self.st.lock_out()
        snap = lim.State(dict(lim.DEFAULT_CONFIG)).snapshot()
        self.assertEqual(lim.plan_status(snap, now=self.play)[0], lim.DONE)

class ProcessHelperTests(unittest.TestCase):
    def test_lists_own_process(self):
        names = [n for _, n in lim.list_procs()]
        self.assertTrue(any(n.startswith("python") for n in names))

    def test_exe_path_of_self(self):
        self.assertTrue(lim.exe_path(os.getpid()).lower().endswith(".exe"))


if __name__ == "__main__":
    unittest.main()
