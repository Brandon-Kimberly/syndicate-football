"""Playoff weeks have no regular-season schedule (2026-12-20, issue #69).

league_schedule.json holds the 14 regular-season weeks only. From week 15 the real pairings
live in Sleeper's brackets: /winners_bracket (sync's playoff_bracket.json "rounds", F3) and
/losers_bracket (the consolation games every eliminated team still plays). Before this fix
league_week_outlook and matchup_lineups read league_schedule[week - 1] alone, so every
canonical run from 2026-12-16 died at the weekly report's `league` step with
"no scheduled pairings for week 15" and nothing after it ran.

Also pinned: there is NO median game in the playoffs, so a playoff week's predictions-log row
must not carry a P(>= median) for the accuracy tools to score against a median result that
does not exist. Written before the fix; every test here failed against the code it describes.
"""
import json
import logging
import os
import tempfile
import unittest
from unittest.mock import patch

from fantasy_sim import sync
from fantasy_sim.decisions import league_week_outlook, matchup_lineups
from fantasy_sim.storage import LEAGUE_STATE_FILE, PLAYOFF_BRACKET_FILE
from fantasy_sim.weekly_report import append_predictions_log
from fantasy_sim.simulation import FantasySimulationEngine
from tests.test_decisions import _EngineCase, _fixture_engine

FERRETS, WALRUSES, PANDAS, YETIS = 'Quantum Ferrets', 'Neon Walruses', 'Rocket Pandas', 'Polar Yetis'


def _bracket(consolation=True, final=None):
    """The fixture league's bracket as sync writes it: Ferrets v Pandas for the title, Walruses
    v Yetis in the consolation bracket; round 2 sides empty until `final` fills them."""
    final = final or (None, None)
    b = {"playoff_week_start": 15, "playoff_teams": 2, "seeds": [],
         "rounds": [{"round": 1, "match": 1, "t1": FERRETS, "t2": PANDAS, "winner": None, "loser": None},
                    {"round": 2, "match": 2, "t1": final[0], "t2": final[1], "winner": None, "loser": None,
                     "place": 1}]}
    if consolation:
        b["consolation"] = [{"round": 1, "match": 1, "t1": WALRUSES, "t2": YETIS, "winner": None, "loser": None}]
    return b


class _PlayoffCase(_EngineCase):
    """_EngineCase's fixture league with a current week and a bracket file layered on."""
    current_week = 15

    def bracket(self):
        return _bracket()

    def setUp(self):
        self.fs = _fixture_engine()
        self.fs.update({LEAGUE_STATE_FILE: {"current_week": self.current_week},
                        PLAYOFF_BRACKET_FILE: self.bracket()})
        self.prev = logging.getLogger().getEffectiveLevel()
        logging.getLogger().setLevel(logging.ERROR)
        self.p_exists = patch('os.path.exists', side_effect=lambda p: p in self.fs)
        self.p_load = patch('fantasy_sim.simulation.load_json', side_effect=lambda p: self.fs[p])
        self.p_exists.start(); self.p_load.start()
        self.engine = FantasySimulationEngine()


class TestLeagueOutlookInAPlayoffWeek(_PlayoffCase):

    def test_week_15_reports_the_bracket_games_instead_of_raising(self):
        r = league_week_outlook(self.engine, week=15, sims=300, seed=1)
        self.assertEqual({(m["a"], m["b"]) for m in r["matchups"]}, {(FERRETS, PANDAS), (WALRUSES, YETIS)},
                         "the title game and the consolation game are both real games this week")
        self.assertTrue(r["playoffs"])
        self.assertEqual(r["teams"][WALRUSES]["opponent"], YETIS)
        for m in r["matchups"]:
            self.assertAlmostEqual(m["p_a"] + m["p_b"] + m["p_tie"], 1.0, places=9)

    def test_a_regular_season_week_is_not_marked_as_playoffs(self):
        r = league_week_outlook(self.engine, week=1, sims=200, seed=1)
        self.assertFalse(r["playoffs"])
        self.assertEqual([(m["a"], m["b"]) for m in r["matchups"]],
                         [(FERRETS, WALRUSES), (PANDAS, YETIS)], "the schedule still wins in weeks 1-14")

    def test_matchup_lineups_finds_a_playoff_opponent_in_the_bracket(self):
        r = matchup_lineups(self.engine, FERRETS, week=15, sims=200, seed=1)
        self.assertEqual(r["opponent"], PANDAS)

    def test_matchup_lineups_finds_a_consolation_opponent(self):
        r = matchup_lineups(self.engine, WALRUSES, week=15, sims=200, seed=1)
        self.assertEqual(r["opponent"], YETIS)


class TestOlderBracketFileWithoutConsolation(_PlayoffCase):
    def bracket(self):
        return _bracket(consolation=False)

    def test_only_the_title_game_is_reported_and_the_rest_have_no_opponent(self):
        r = league_week_outlook(self.engine, week=15, sims=200, seed=1)
        self.assertEqual([(m["a"], m["b"]) for m in r["matchups"]], [(FERRETS, PANDAS)])
        self.assertIsNone(r["teams"][WALRUSES]["opponent"])


class TestWeek16UsesRoundTwo(_PlayoffCase):
    current_week = 16

    def bracket(self):
        return _bracket(consolation=False, final=(PANDAS, FERRETS))

    def test_round_two_pairs_once_sleeper_fills_them(self):
        r = league_week_outlook(self.engine, week=16, sims=200, seed=1)
        self.assertEqual([(m["a"], m["b"]) for m in r["matchups"]], [(PANDAS, FERRETS)])


class TestNoBracketStillFailsLoud(_PlayoffCase):
    def bracket(self):
        return {}

    def test_a_playoff_week_with_no_bracket_raises_and_names_the_bracket(self):
        with self.assertRaises(ValueError) as cm:
            league_week_outlook(self.engine, week=15, sims=100, seed=1)
        self.assertIn("bracket", str(cm.exception))


class TestPredictionsLogPlayoffRow(unittest.TestCase):
    def _outlook(self, playoffs):
        return {"n": 10, "cross": True, "playoffs": playoffs,
                "matchups": [{"a": FERRETS, "b": PANDAS, "p_a": 0.6, "p_b": 0.4, "se": 0.01}],
                "teams": {FERRETS: {"opponent": PANDAS, "p_beat_median": 0.55, "expected_total": 150.0,
                                    "sd_total": 20.0, "expected_pre_total": 152.0, "lineup": []}}}

    def _row(self, playoffs):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "p.jsonl")
            append_predictions_log(15, [], self._outlook(playoffs), path=path, manifest={"season": "2026"})
            with open(path, encoding="utf-8") as f:
                return json.loads(f.readline())

    def test_a_playoff_row_is_marked_and_carries_no_median_probability(self):
        row = self._row(True)
        self.assertTrue(row["playoffs"])
        self.assertIsNone(row["median"][FERRETS]["p_beat_median"],
                          "no median game in the playoffs: nothing for the accuracy tools to score")
        self.assertEqual(row["median"][FERRETS]["expected_total"], 150.0, "the points forecast still stands")
        self.assertEqual(row["matchups"][0]["p_a"], 0.6)

    def test_a_regular_season_row_is_unchanged(self):
        row = self._row(False)
        self.assertNotIn("playoffs", row)
        self.assertEqual(row["median"][FERRETS]["p_beat_median"], 0.55)


def _resp(payload, status=200):
    class R:
        status_code = status
        def json(self):
            return payload
    return R()


class TestBracketSyncCarriesConsolation(unittest.TestCase):
    WINNERS = [{"m": 1, "r": 1, "t1": 2, "t2": 7, "w": None, "l": None},
               {"m": 2, "r": 1, "t1": 3, "t2": 1, "w": None, "l": None}]
    LOSERS = [{"m": 1, "r": 1, "t1": 5, "t2": 6, "w": None, "l": None},
              {"m": 3, "r": 2, "t1": None, "t2": None, "w": None, "l": None, "p": 1}]
    NAMES = {1: "A", 2: "B", 3: "C", 5: "E", 6: "F", 7: "G"}

    def _run(self, get):
        with patch.object(sync.requests, "get", side_effect=get), patch.object(sync, "save_json") as saved:
            sync.generate_playoff_bracket({"settings": {"playoff_week_start": 15, "playoff_teams": 4}}, self.NAMES)
        return saved.call_args_list[0].args[1]

    def test_losers_bracket_is_written_as_consolation_and_winners_are_untouched(self):
        p = self._run(lambda url, timeout=None: _resp(self.LOSERS if "losers_bracket" in url else self.WINNERS))
        self.assertEqual([(e["t1"], e["t2"]) for e in p["rounds"] if e["round"] == 1], [("B", "G"), ("C", "A")])
        self.assertEqual(p["seeds"], ["B", "C", "A", "G"])
        self.assertEqual([(e["round"], e["t1"], e["t2"]) for e in p["consolation"]], [(1, "E", "F"), (2, None, None)])

    def test_a_failed_losers_fetch_keeps_the_winners_bracket(self):
        def get(url, timeout=None):
            if "losers_bracket" in url:
                raise OSError("down")
            return _resp(self.WINNERS)
        with self.assertLogs(level="WARNING") as logs:
            p = self._run(get)
        self.assertEqual(len(p["rounds"]), 2)
        self.assertEqual(p["consolation"], [])
        self.assertTrue(any("consolation" in m.lower() for m in logs.output))


if __name__ == "__main__":
    unittest.main()
