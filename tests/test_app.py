"""The app itself: the boot, the sign-in, each screen and the themes."""

import asyncio
from unittest.mock import Mock

from textual.widgets import ContentSwitcher, Input

from resilience import engine, recovery
from resilience.art.boot import HOLD, SCAN, Boot
from resilience.sources import SimulatedSource
from resilience.ui.app import MainScreen, ResilienceApp
from resilience.ui.start import BootScreen, SignInScreen
from resilience.ui.themes import PALETTES
from resilience.ui.views import Confirm
from tests.support import StoreCase, bot

GOOD = "correct horse battery"


class AppTests(StoreCase):
    def drive(self, work, *, size=(130, 40), tools=None, film=False, calm=True, account=True):
        async def go():
            app = ResilienceApp(SimulatedSource(), self.store, tools=tools, film=film, calm=calm, every=3600)
            if account:
                app.accounts.create("Yzu", GOOD)
            async with app.run_test(size=size) as pilot:
                await work(app, pilot)

        asyncio.run(go())

    async def until(self, pilot, true, tries=200):
        for _ in range(tries):
            if true():
                return
            await pilot.pause(0.05)
        self.fail("It never happened.")

    async def sign_in(self, app, pilot):
        await self.until(pilot, lambda: isinstance(app.screen, SignInScreen) and app.screen.is_mounted)
        app.screen.query_one("#name", Input).value = "yzu"
        app.screen.query_one("#secret", Input).value = GOOD
        app.screen.go()
        await self.until(pilot, lambda: self.settled(app) and app.watcher.reading is not None)

    def settled(self, app):
        return isinstance(app.screen, MainScreen) and all(view.is_mounted for view in app.screen.query("*"))

    def test_the_film_can_be_skipped_and_leads_to_a_sign_in(self):
        async def work(app, pilot):
            await self.until(pilot, lambda: isinstance(app.screen, BootScreen))
            await pilot.press("space")
            await self.until(pilot, lambda: isinstance(app.screen, SignInScreen))
            self.assertIsNone(app.account)

        self.drive(work, film=True, calm=False)

    def test_a_tiny_terminal_lists_the_checks_instead(self):
        async def work(app, pilot):
            await self.until(pilot, lambda: isinstance(app.screen, BootScreen) and app.screen.boot.ready())
            self.assertEqual(len(app.screen.query("#film")), 0)
            self.assertEqual(app.screen.boot.results["database"][0], "ok")

        self.drive(work, film=True, calm=False, size=(50, 16))

    def test_the_first_run_makes_an_owner_and_shows_codes(self):
        async def work(app, pilot):
            await self.until(pilot, lambda: isinstance(app.screen, SignInScreen) and app.screen.mode == "create")
            app.screen.query_one("#name", Input).value = "Yzu"
            for field in ("#secret", "#again"):
                app.screen.query_one(field, Input).value = GOOD
            app.screen.go()
            await self.until(pilot, lambda: app.screen.mode == "codes")
            app.screen.go()
            await self.until(pilot, lambda: self.settled(app))
            self.assertEqual(app.account.role, "owner")

        self.drive(work, account=False)

    def test_a_wrong_password_stays_outside(self):
        async def work(app, pilot):
            await self.until(pilot, lambda: isinstance(app.screen, SignInScreen) and app.screen.is_mounted)
            app.screen.query_one("#name", Input).value = "yzu"
            app.screen.query_one("#secret", Input).value = "not the password"
            app.screen.go()
            await self.until(pilot, lambda: not app.screen.busy)
            self.assertIsInstance(app.screen, SignInScreen)
            self.assertIsNone(app.account)

        self.drive(work)

    def test_every_view_opens_in_every_theme(self):
        async def work(app, pilot):
            await self.sign_in(app, pilot)
            for theme in PALETTES:
                app.change_settings(theme=theme)
                for i, (key, *_) in enumerate(app.screen.mine):
                    app.screen.action_view(i)
                    await pilot.pause()
                    self.assertEqual(app.screen.query_one(ContentSwitcher).current, key)

        self.drive(work)

    def test_escape_leaves_a_field_so_number_keys_work(self):
        async def work(app, pilot):
            await self.sign_in(app, pilot)
            app.screen.action_view(4)
            await pilot.pause()
            await pilot.press("6")
            self.assertEqual(app.screen.query_one(ContentSwitcher).current, "setup")
            await pilot.press("escape", "1")
            await pilot.pause()
            self.assertEqual(app.screen.query_one(ContentSwitcher).current, "overview")

        self.drive(work)

    def test_a_member_sees_status_and_no_tools(self):
        async def work(app, pilot):
            await self.sign_in(app, pilot)
            app.sign_out()
            await pilot.pause()
            member, _ = app.accounts.create("Friend", GOOD)
            app.screen.dismiss(member)
            await self.until(pilot, lambda: self.settled(app))
            self.assertEqual([view[0] for view in app.screen.mine], ["overview", "incidents", "settings"])
            self.assertEqual(len(app.screen.query("#export")), 0)

        self.drive(work)

    def test_a_restart_needs_its_word_typed(self):
        tools = Mock(available=Mock(return_value=("backup", "restart")), run=Mock(return_value="done"))

        async def work(app, pilot):
            await self.sign_in(app, pilot)
            app.screen.action_view(3)
            await pilot.pause()
            app.screen.query_one("#tool-restart").press()
            await self.until(pilot, lambda: isinstance(app.screen, Confirm) and app.screen.is_mounted)
            app.screen.query_one("#word", Input).value = "restart"
            await pilot.pause()
            self.assertTrue(app.screen.query_one("#yes").disabled)
            tools.run.assert_not_called()
            app.screen.query_one("#word", Input).value = "RESTART"
            await pilot.pause()
            app.screen.query_one("#yes").press()
            await self.until(pilot, lambda: tools.run.called)
            tools.run.assert_called_once_with("production", "restart")
            await self.until(pilot, lambda: isinstance(app.screen, MainScreen) and not app.screen.query_one("#recovery").busy)

        self.drive(work, tools=tools)

    def test_readings_that_arrive_early_do_no_harm(self):
        async def work(app, pilot):
            await self.sign_in(app, pilot)
            for view in app.screen.query("View"):
                view.update()
            app.sign_out()
            app.watcher.once()
            await pilot.pause()
            self.assertIsInstance(app.screen, SignInScreen)

        self.drive(work)

    def test_settings_are_kept_and_can_be_put_back(self):
        async def work(app, pilot):
            await self.sign_in(app, pilot)
            app.change_settings(theme="light")
            app.change_settings(theme="purple")
            app.store.restore_settings(app.store.settings_history()[1]["id"])
            self.assertEqual(app.store.settings()["theme"], "light")
            self.assertEqual(len(app.store.settings_history()), 3)

        self.drive(work)


class LookTests(StoreCase):
    def test_text_is_readable_in_every_theme(self):
        def light(colour):
            parts = [int(colour[i:i + 2], 16) / 255 for i in (1, 3, 5)]
            parts = [p / 12.92 if p <= 0.04045 else ((p + 0.055) / 1.055) ** 2.4 for p in parts]
            return 0.2126 * parts[0] + 0.7152 * parts[1] + 0.0722 * parts[2]

        for name, p in PALETTES.items():
            for ink in ("text", "dim", "accent", "ok", "warn", "bad", "off"):
                for paper in ("bg", "panel", "raised"):
                    high, low = sorted((light(p[ink]), light(p[paper])), reverse=True)
                    with self.subTest(theme=name, ink=ink, paper=paper):
                        self.assertGreaterEqual((high + 0.05) / (low + 0.05), 4.5)

    def test_the_film_never_strobes(self):
        """No more than three flashes in any second, the photosensitivity limit. A flash is a rise and a fall."""
        boot = Boot(["a", "b"], ["fact"])
        boot.report("a", "ok", "fine")
        boot.report("b", "bad", "broken")
        levels = [float(boot.frame(60, 20, i / 20).rgb.mean()) / 255 for i in range(14 * 20)]
        jumps = [i for i in range(1, len(levels)) if abs(levels[i] - levels[i - 1]) > 0.10]
        for start in range(len(levels)):
            self.assertLessEqual(sum(start <= i < start + 20 for i in jumps), 6)

    def test_the_eye_waits_for_a_slow_check(self):
        boot = Boot(["quick", "slow"])
        boot.report("quick", "ok", "fine")
        boot.frame(60, 20, SCAN + 8)
        self.assertIsNone(boot.dive_at)
        boot.report("slow", "ok", "fine")
        boot.frame(60, 20, SCAN + 8.1)
        self.assertIsNotNone(boot.dive_at)

    def test_a_check_that_hangs_cannot_keep_anyone_out(self):
        boot = Boot(["stuck"])
        boot.frame(60, 20, SCAN + 26)
        self.assertIsNotNone(boot.dive_at)

    def test_odd_sizes_draw(self):
        for size in ((1, 1), (20, 5), (64, 20), (200, 12)):
            with self.subTest(size):
                for t in (0.5, 2.5, HOLD, 7.6, 10.0):
                    self.assertEqual(Boot(["a"]).frame(*size, t).chars.shape, (size[1], size[0]))

    def test_the_gentlest_repair_comes_first(self):
        plan = recovery.repair_plan(engine.bot_health(bot(heartbeat_age=99)), recovery.ServerTools.KEYS)
        self.assertEqual([tool.key for tool in plan], ["backup", "restart"])
