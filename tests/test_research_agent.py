"""Local scheduling and archive installation. No launchd, credentials or network required."""

import json
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from scripts import collect_research as jobs
from scripts import research_agent as agent


def ny(value):
    return datetime.fromisoformat(value).replace(tzinfo=jobs.NY)


class Schedule(TestCase):
    def test_sessions(self):
        for stamp in (
            "2026-12-25T11:00",
            "2026-12-26T12:00",
            "2026-12-24T13:00",
            "2026-12-28T09:44",
            "2026-12-28T16:00",
        ):
            self.assertIsNone(jobs.quote_slot(ny(stamp)))
        self.assertTrue(jobs.quote_slot(datetime.fromisoformat("2026-07-06T13:47+00:00")))
        self.assertIsNone(jobs.quote_slot(datetime.fromisoformat("2026-12-28T13:47+00:00")))
        before = ny("2026-12-24T12:47")
        previous = {"slot": jobs.quote_slot(before)}
        self.assertFalse(jobs.due("spx", previous, before + timedelta(minutes=5)))
        self.assertTrue(jobs.due("spx", previous, before + timedelta(minutes=10)))

    def test_independent_retries_preserve_success(self):
        with (
            TemporaryDirectory() as tmp,
            patch.object(jobs, "datetime", wraps=datetime) as dt,
            patch.object(jobs, "collect_daily", return_value={"observed": "2026-12-23"}) as daily,
            patch.object(jobs, "collect_extended", return_value={}) as extended,
            patch.object(jobs, "evaluate", return_value={}),
            patch.object(jobs, "collect_chain", return_value={"contracts": 1234}) as chain,
            patch.object(jobs.shutil, "disk_usage", return_value=SimpleNamespace(free=jobs.MIN_FREE)),
        ):
            path = Path(tmp) / "status.json"
            start = ny("2026-12-28T10:47")
            dt.now.return_value = start
            daily.side_effect = TimeoutError("private response")
            self.assertFalse(jobs.scheduled(path))
            self.assertNotIn("private response", path.read_text())
            dt.now.return_value = start + timedelta(minutes=5)
            self.assertTrue(jobs.scheduled(path))
            self.assertEqual((daily.call_count, chain.call_count), (1, 1))
            dt.now.return_value = start + timedelta(minutes=30)
            daily.side_effect = None
            chain.side_effect = ValueError("invalid")
            self.assertFalse(jobs.scheduled(path))
            state = json.loads(path.read_text())
            self.assertEqual(state["spx"]["result"]["contracts"], 1234)
            self.assertEqual(state["spx"]["error"], "ValueError")
            self.assertNotIn("error", state["daily"])
            self.assertEqual((daily.call_count, extended.call_count), (2, 1))
            chain.side_effect = None
            self.assertTrue(jobs.scheduled(path))
            self.assertEqual(chain.call_count, 3)
            self.assertNotIn("error", json.loads(path.read_text())["spx"])

    def test_disk_guard(self):
        with (
            TemporaryDirectory() as tmp,
            patch.object(jobs.shutil, "disk_usage", return_value=SimpleNamespace(free=1024)),
            patch.object(jobs, "collect_daily") as daily,
        ):
            path = Path(tmp) / "status.json"
            self.assertFalse(jobs.scheduled(path))
            self.assertEqual(json.loads(path.read_text())["paused"], "low_disk")
            daily.assert_not_called()

    def test_stale_quotes_never_saved(self):
        with (
            patch.object(
                jobs.dxfeed_demo, "fetch_chain", return_value={"timestamp": "2024-01-05T17:00:00+00:00"}
            ),
            patch.object(jobs.archive, "quotes") as archive,
            patch.object(jobs, "save") as save,
        ):
            with self.assertRaises(ValueError):
                jobs.collect_chain()
            archive.assert_not_called()
            save.assert_not_called()

    def test_agent_configuration_and_reinstall(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve() / "project copy"
            app = root.parent / "Application Support/Macro Monitor"
            runtime = root / "runtime"
            runtime.mkdir(parents=True)
            for name in (
                "scripts/__init__.py",
                "scripts/build_market.py",
                "scripts/sync_spx.py",
                "scripts/collect_research.py",
                "scripts/evaluate_models.py",
                "scripts/price_chain.cjs",
                "docs/options.js",
                "docs/greeks.js",
            ):
                file = root / name
                file.parent.mkdir(exist_ok=True)
                file.touch()
            (root / ".env").write_text("secret")
            with closing(sqlite3.connect(runtime / "research.sqlite3")) as db:
                db.execute("CREATE TABLE history(day TEXT)")
                db.execute("INSERT INTO history VALUES('first')")
                db.commit()
            agent.prepare(root, app)
            self.assertFalse((app / ".env").exists())
            self.assertEqual((runtime / "research-agent").resolve(), app / "runtime")
            dbpath = app / "runtime/research.sqlite3"
            with closing(sqlite3.connect(dbpath)) as db:
                db.execute("INSERT INTO history VALUES('second')")
                db.commit()
            agent.prepare(root, app)
            with closing(sqlite3.connect(dbpath)) as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM history").fetchone(), (2,))
            with closing(sqlite3.connect(runtime / "research.sqlite3")) as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM history").fetchone(), (1,))
            cfg = agent.configuration(app, "/usr/bin/python3", "/opt/homebrew/bin/node")
            self.assertEqual(
                cfg["ProgramArguments"][-2:], [str(app / "scripts/collect_research.py"), "--scheduled"]
            )
            self.assertEqual(len(cfg["StartCalendarInterval"]), 12)
            self.assertTrue(cfg["RunAtLoad"])
            with self.assertRaises(SystemExit):
                agent.prepare(root.parent / "different", app)
