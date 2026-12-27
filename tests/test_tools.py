"""Recovery tools and the setup wizard, against pretend servers and a throwaway bot folder."""

from contextlib import closing
import os
import socket
import sqlite3
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.parse import parse_qs

from dotenv import dotenv_values

from resilience import engine, recovery, wizard
from resilience.recovery import Failed, FolderTools, ServerTools
from resilience.wizard import Answers, Wrong
from tests.support import StoreCase

TOKEN = "a.b.c"


class ServerToolTests(StoreCase):
    def tools(self, code=0, said=b"ok"):
        self.call = Mock(return_value=SimpleNamespace(returncode=code, stdout=said))
        return ServerTools(["host"], "/opt/x/python /opt/x/remote.py", run=self.call)

    def test_a_restart_uses_the_consoles_own_command(self):
        self.tools().run("beta", "restart")
        self.assertEqual(self.call.call_args[0][0][-1], "sudo -n /opt/x/python /opt/x/remote.py development restart")

    def test_changes_are_never_cut_off_by_a_time_limit(self):
        self.tools().run("production", "rollback")
        self.assertNotIn("timeout", self.call.call_args[1])

    def test_unknown_parts_and_actions_go_nowhere(self):
        tools = self.tools()
        for bot, key in (("music", "restart"), ("production", "export"), ("production", "stop; reboot")):
            with self.subTest(key), self.assertRaises(Failed):
                tools.run(bot, key)
        self.call.assert_not_called()
        with self.assertRaises(ValueError):
            ServerTools([], "python remote.py; reboot")

    def test_a_refusal_is_reported(self):
        with self.assertRaisesRegex(Failed, "not allowed"):
            self.tools(1, b"first\nnot allowed").run("production", "start")


class VerifyTests(StoreCase):
    def watcher(self, *bots):
        seen = iter(bots)
        watcher = SimpleNamespace(reading=None, health={})

        def once():
            watcher.reading = {"bots": {"production": next(seen)}}

        watcher.once = once
        return watcher

    def test_a_restart_counts_only_once_discord_answers(self):
        waiting, back = {"service": "active", "ready": False}, {"service": "active", "ready": True, "heartbeat_age": 1}
        worked, _ = recovery.verify(self.watcher(waiting, waiting, back), "production", "running", sleep=lambda _: None)
        self.assertTrue(worked)

    def test_a_heartbeat_this_instant_counts(self):
        now = {"service": "active", "ready": True, "heartbeat_age": 0.0}
        self.assertTrue(recovery.verify(self.watcher(now), "production", "running", sleep=lambda _: None)[0])
        self.assertTrue(engine.beating({"heartbeat_age": 0}))
        for bot in ({}, {"heartbeat_age": None}, {"heartbeat_age": 15}):
            with self.subTest(bot=bot):
                self.assertFalse(engine.beating(bot))

    def test_a_bot_that_stays_down_is_not_called_fixed(self):
        ticks = iter(range(0, 1000, 20))
        worked, words = recovery.verify(self.watcher(*[{"service": "failed"}] * 50), "production", "running",
                                        sleep=lambda _: None, clock=lambda: next(ticks))
        self.assertFalse(worked)
        self.assertIn("hasn't recovered", words)


class BackupTests(StoreCase):
    def setUp(self):
        super().setUp()
        self.bot, self.kept = self.folder / "bot", self.folder / "backups"
        (self.bot / "runtime").mkdir(parents=True)
        self.path = self.bot / "runtime" / "actualic.db"
        self.write("first")

    def write(self, value):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS notes (words TEXT)")
            db.execute("DELETE FROM notes")
            db.execute("INSERT INTO notes VALUES (?)", (value,))

    def read(self, path=None):
        with closing(sqlite3.connect(path or self.path)) as db:
            return db.execute("SELECT words FROM notes").fetchone()[0]

    def test_a_backup_restores_and_keeps_what_it_replaced(self):
        made = recovery.back_up(self.bot, self.kept)
        self.write("second")
        before = recovery.restore(self.bot, made, self.kept, running=False)
        self.assertEqual(self.read(), "first")
        recovery.restore(self.bot, before, self.kept, running=False)
        self.assertEqual(self.read(), "second")

    def test_nothing_is_restored_under_a_running_bot(self):
        made = recovery.back_up(self.bot, self.kept)
        self.write("second")
        with self.assertRaises(Failed):
            recovery.restore(self.bot, made, self.kept, running=True)
        self.assertEqual(self.read(), "second")

    def test_a_damaged_backup_is_refused_and_changes_nothing(self):
        made = recovery.back_up(self.bot, self.kept)
        (made / "actualic.db").write_bytes(b"not a database at all" * 50)
        with self.assertRaises(Failed):
            recovery.restore(self.bot, made, self.kept, running=False)
        self.assertEqual(self.read(), "first")

    def test_a_backup_while_the_bot_is_writing_is_whole(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("UPDATE notes SET words = 'saved in the log'")
            db.commit()
            made = recovery.back_up(self.bot, self.kept)
        self.assertEqual(self.read(made / "actualic.db"), "saved in the log")

    def test_actualics_sqlite3_database_is_backed_up_and_restored(self):
        self.path.unlink()
        self.path = self.bot / "runtime" / "actualic.sqlite3"
        self.write("real name")
        (self.bot / "runtime" / "actualic.sqlite3-wal").write_bytes(b"")
        made = recovery.back_up(self.bot, self.kept)
        self.assertEqual([p.name for p in recovery.database_files(made)], ["actualic.sqlite3"])
        self.assertEqual(recovery.check_backup(made)[0], 1)
        self.write("changed")
        recovery.restore(self.bot, made, self.kept, running=False)
        self.assertEqual(self.read(), "real name")

    def two_databases(self):
        """Both databases say 'first' in the backup and 'second' now."""
        self.other = self.bot / "runtime" / "listening.sqlite3"
        main = self.path
        for value in ("first", "second"):
            for self.path in (main, self.other):
                self.write(value)
            if value == "first":
                made = recovery.back_up(self.bot, self.kept)
        self.path = main
        return made

    def files(self):
        return sorted(p.name for p in (self.bot / "runtime").iterdir())

    def test_a_restore_that_fails_at_any_step_changes_nothing(self):
        made = self.two_databases()
        names, real, step = self.files(), os.replace, 0
        while True:
            step += 1
            calls = []

            def replace(source, target):
                calls.append(source)
                if len(calls) == step:
                    raise PermissionError("in use")
                real(source, target)

            with self.subTest(step=step), patch.object(recovery.os, "replace", replace):
                try:
                    recovery.restore(self.bot, made, self.kept, running=False)
                    break
                except Failed as error:
                    self.assertIn("as they were", str(error))
            self.assertEqual((self.read(), self.read(self.other)), ("second", "second"))
            self.assertEqual(self.files(), names)
        self.assertEqual(step, 6)  # The note, then two moves for each database.
        self.assertEqual((self.read(), self.read(self.other)), ("first", "first"))
        self.assertEqual(self.files(), names)

    def test_a_restore_cut_off_by_a_crash_is_undone_before_the_bot_starts(self):
        for stop_at in range(1, 5):  # The note, two moves for one database, one for the new one.
            with self.subTest(stop_at=stop_at):
                made = self.two_databases()
                (self.bot / "runtime" / "listening.sqlite3").unlink()  # Not there before this restore.
                real, calls = os.replace, []

                def replace(source, target):
                    calls.append(source)
                    if len(calls) == stop_at:
                        raise KeyboardInterrupt  # Nothing gets to tidy up, as when the power goes.
                    real(source, target)

                with patch.object(recovery.os, "replace", replace), self.assertRaises(KeyboardInterrupt):
                    recovery.restore(self.bot, made, self.kept, running=False)
                call = Mock(return_value=SimpleNamespace(returncode=0, stdout=b"done"))
                FolderTools({"bot": self.bot}, self.kept, run=call).run("bot", "start")
                self.assertEqual(self.read(), "second")
                self.assertFalse(self.other.exists())
                recovery.restore(self.bot, made, self.kept, running=False)
                self.assertEqual((self.read(), self.read(self.other)), ("first", "first"))
                self.assertEqual(self.files(), ["actualic.db", "listening.sqlite3"])

    def test_an_unreadable_restore_note_stops_the_bot_starting(self):
        (self.bot / "runtime" / recovery.UNFINISHED).write_text('{"../elsewhere.db": false}', encoding="utf-8")
        call = Mock()
        with self.assertRaisesRegex(Failed, "didn't finish"):
            FolderTools({"bot": self.bot}, self.kept, run=call).run("bot", "start")
        call.assert_not_called()

    def test_a_folder_bot_restarts_through_its_own_commands(self):
        call = Mock(return_value=SimpleNamespace(returncode=0, stdout=b"done"))
        FolderTools({"bot": self.bot}, self.kept, run=call).run("bot", "restart")
        self.assertEqual([c[0][0][-1] for c in call.call_args_list], ["stop", "start"])


class WizardTests(StoreCase):
    def setUp(self):
        super().setUp()
        self.bot = self.folder / "bot"
        for name in wizard.NEEDS:
            (self.bot / name).parent.mkdir(parents=True, exist_ok=True)
            (self.bot / name).write_text("", "utf-8")
        self.env = self.bot / "config" / ".env"

    def test_a_folder_must_look_like_actualic(self):
        self.assertEqual(wizard.check_folder(f'"{self.bot}"'), self.bot.resolve())
        with self.assertRaises(Wrong):
            wizard.check_folder(self.folder)

    def test_a_token_is_checked_and_missing_intents_are_named(self):
        fetch = Mock(return_value=(200, {"id": "42", "name": "Mine", "flags": wizard.INTENTS["Presence"]}))
        _, bot = wizard.check_token(f" {TOKEN} ", fetch=fetch)
        self.assertEqual(bot["missing"], ["Server Members", "Message Content"])
        with self.assertRaises(Wrong):
            wizard.check_token(TOKEN, fetch=Mock(return_value=(401, {})))

    def test_a_refused_secret_is_never_repeated_back(self):
        for check in (lambda: wizard.check_token("very.secret.value", fetch=Mock(return_value=(401, {}))),
                      lambda: wizard.check_lastfm("f" * 32, "e" * 32, fetch=Mock(return_value=(403, {"error": 13}))),
                      lambda: wizard.check_dashboard_secret({"id": "1"}, "hidden-value", fetch=Mock(return_value=(401, {})))):
            with self.assertRaises(Wrong) as wrong:
                check()
            for secret in ("very.secret.value", "f" * 32, "e" * 32, "hidden-value"):
                self.assertNotIn(secret, str(wrong.exception))

    def test_the_invite_never_asks_for_administrator(self):
        link = wizard.invite({"id": "42"})
        self.assertFalse(int(parse_qs(link.split("?")[1])["permissions"][0]) & (1 << 3))

    def test_a_busy_port_moves_to_a_free_one(self):
        with socket.socket() as taken:
            taken.bind(("127.0.0.1", 0))
            taken.listen()
            port = taken.getsockname()[1]
            self.assertNotEqual(wizard.free_port(port), port)

    def test_the_preview_names_settings_but_shows_no_values(self):
        self.env.write_text("DISCORD_TOKEN=old-value\nOTHER=kept-value\n", "utf-8")
        words = "\n".join(wizard.preview(Answers(self.bot, {"DISCORD_TOKEN": "new-value", "LASTFM_API_KEY": "key-value"})))
        self.assertIn("change DISCORD_TOKEN", words)
        for value in ("old-value", "new-value", "key-value", "kept-value"):
            self.assertNotIn(value, words)

    def test_saving_keeps_other_settings_and_can_be_undone(self):
        self.env.write_text("# mine\nDISCORD_TOKEN=old\nOTHER=kept\n", "utf-8")
        kept = wizard.save(Answers(self.bot, {"DISCORD_TOKEN": "it's new"}))
        now = dotenv_values(self.env)
        self.assertEqual((now["DISCORD_TOKEN"], now["OTHER"]), ("it's new", "kept"))
        self.assertTrue((self.bot / "config" / "session.key").is_file())
        wizard.undo(self.bot, kept)
        self.assertEqual(dotenv_values(self.env)["DISCORD_TOKEN"], "old")
        self.assertEqual(len(wizard.saved_settings(self.bot)), 2)

    def test_an_existing_session_key_is_never_replaced(self):
        key = self.bot / "config" / "session.key"
        key.write_bytes(b"precious")
        wizard.save(Answers(self.bot, {"DISCORD_TOKEN": "x"}))
        self.assertEqual(key.read_bytes(), b"precious")

    def test_a_value_cannot_smuggle_in_another_setting(self):
        for value in ("a\nEVIL=1", "${HOME}"):
            with self.subTest(value), self.assertRaises(Wrong):
                wizard.save(Answers(self.bot, {"DISCORD_TOKEN": value}))
        self.assertFalse(self.env.exists())

    def test_packages_go_into_the_bots_own_environment(self):
        steps = wizard.install_steps(self.bot)
        self.assertIn("venv", steps[0][1])
        self.assertIn(".venv", steps[1][1][0])
