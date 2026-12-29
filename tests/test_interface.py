"""The interface's own parts: the mood, the graphs, the line across the top, the timeline and every size of window."""

import time
from unittest.mock import Mock

from textual.widgets import Button, ContentSwitcher

from resilience import engine, recovery
from resilience.engine import Finding, Health
from resilience.ui import graphs
from resilience.ui.masthead import Masthead
from resilience.ui.overview import OverviewView, Readout, Timeline
from resilience.ui.picture import MOODS, Stage
from resilience.ui.themes import MOOD_COLOUR, MOOD_MARK, MOOD_WORD, PALETTES
from tests.support import StoreCase
from tests.test_app import AppTests as Driven

SIZES = ((40, 16), (50, 16), (60, 40), (80, 24), (100, 18), (120, 30), (190, 55))


class DrivenCase(StoreCase):
    """Runs the app itself, any number of times in one test."""

    run_app, until, sign_in, settled = Driven.drive, Driven.until, Driven.sign_in, Driven.settled
    made = False

    def drive(self, work, **how):
        first, self.made = not self.made, True
        self.run_app(work, account=first, **how)


def health(state, key="x"):
    return Health(state, [] if state == "ok" else [Finding(key, state, "Something", "Look at it.")])


class MoodTests(StoreCase):
    def test_each_kind_of_trouble_has_its_own_mood(self):
        ok, slow, down = health("ok"), health("degraded"), health("down")
        self.assertEqual(engine.mood({}), "waiting")
        self.assertEqual(engine.mood({"server": ok}), "healthy")
        self.assertEqual(engine.mood({"server": ok, "beta": slow}), "degraded")
        self.assertEqual(engine.mood({"beta": slow, "production": down}), "critical")
        self.assertEqual(engine.mood({"server": health("unknown", "unreachable")}), "disconnected")

    def test_it_recovers_for_a_while_before_it_is_healthy(self):
        ok = {"server": health("ok")}
        self.assertEqual(engine.mood(ok, healed=5), "recovering")
        self.assertEqual(engine.mood(ok, open_parts=("beta",)), "recovering")
        self.assertEqual(engine.mood({"beta": health("down")}, repairing=True), "recovering")
        self.assertEqual(engine.mood(ok, healed=engine.HEALING + 1), "healthy")

    def test_readings_that_stop_never_look_healthy(self):
        self.assertEqual(engine.mood({"server": health("ok")}, late=True), "disconnected")

    def test_every_mood_can_be_drawn_and_named(self):
        for mood in MOODS:
            with self.subTest(mood):
                self.assertTrue(MOOD_WORD[mood] and MOOD_MARK[mood])
                self.assertTrue(all(MOOD_COLOUR[mood] in palette for palette in PALETTES.values()))


class GraphTests(StoreCase):
    def test_a_missing_stretch_stays_a_gap(self):
        points = [(0, 5), (10, 5), (90, 5), (100, 5)]
        line = graphs.trace(graphs.spread(points, 40, 0, 100, 15), 20, 1, 0, 10)[0]
        self.assertIn(graphs.GAP * 10, line)
        self.assertNotEqual(line[0], graphs.GAP)
        self.assertNotEqual(line[-1], graphs.GAP)

    def test_a_small_wobble_is_not_a_mountain(self):
        low, high = graphs.scale("latency", [100, 110])
        rows = graphs.trace([100, 110] * 10, 10, 3, low, high)
        self.assertEqual(sum(bool(row.strip(" " + graphs.GAP)) for row in rows), 1)

    def test_odd_readings_still_draw(self):
        for values in ([], [None] * 8, [0] * 8, [float("nan"), 3], [1e12, -1]):
            with self.subTest(values):
                rows = graphs.trace(values, 6, 2, 0, 10)
                self.assertEqual([len(row) for row in rows], [6, 6])

    def test_a_gauge_is_always_its_full_width(self):
        for share in (-1, 0, 0.5, 1, 7):
            self.assertEqual(len("".join(graphs.bar(share, 12))), 12)


class WindowTests(DrivenCase):
    async def quiet(self, pilot):
        for _ in range(4):
            await pilot.pause(0.02)

    def test_every_view_fits_across_every_size_of_window(self):
        tools = Mock(available=Mock(return_value=recovery.ServerTools.KEYS))
        for size in SIZES:
            async def work(app, pilot):
                await self.sign_in(app, pilot)
                for i, (key, *_) in enumerate(app.screen.mine):
                    app.screen.action_view(i)
                    await self.quiet(pilot)
                    for part in app.screen.query_one(f"#{key}").query("*"):
                        if part.is_on_screen and part.region.width:
                            self.assertLessEqual(part.region.right, size[0], (size, key, part))
                            if isinstance(part, Button):
                                self.assertGreaterEqual(part.content_size.width, len(str(part.label)), (size, key, part.label))

            with self.subTest(size):
                self.drive(work, size=size, tools=tools)

    def test_the_readouts_need_no_scrolling_in_a_usual_window(self):
        for size in ((80, 24), (100, 24), (120, 30), (150, 42), (190, 55), (60, 40)):
            async def work(app, pilot):
                await self.sign_in(app, pilot)
                await self.quiet(pilot)
                self.assertEqual(app.screen.query_one("#readouts").max_scroll_y, 0)
                self.assertTrue(all(part.region.height for part in app.screen.query(Readout)))

            with self.subTest(size):
                self.drive(work, size=size)

    def test_a_window_can_change_size_while_it_is_open(self):
        async def work(app, pilot):
            await self.sign_in(app, pilot)
            view = app.screen.query_one(OverviewView)
            for size, stacked, bare in (((60, 40), True, False), ((38, 12), True, True), ((150, 42), False, False)):
                await pilot.resize_terminal(*size)
                await self.until(pilot, lambda: (view.has_class("stacked"), view.has_class("bare")) == (stacked, bare))
                await self.until(pilot, lambda: app.screen.query_one(Stage).display is not bare)

        self.drive(work)

    def test_a_last_frame_while_closing_does_no_harm(self):
        async def work(app, pilot):
            await self.sign_in(app, pilot)
            await self.quiet(pilot)
            view, stage = app.screen.query_one(OverviewView), app.screen.query_one(Stage)
            self.assertIn("server", stage.names)
            # Closing removes the parts one at a time, and the eye can still draw in between.
            await view.query_one("#part-server").remove()
            stage.tick()
            view.update()
            await view.query_one("#floor").remove()
            view.update()
            self.assertEqual(view.headings(["server"]), [])

        self.drive(work)

    def test_each_wire_meets_its_own_part(self):
        async def work(app, pilot):
            await self.sign_in(app, pilot)
            await self.quiet(pilot)
            stage = app.screen.query_one(Stage)
            stage.tick()
            rows = [part.region.y - stage.region.y for part in app.screen.query(Readout)]
            self.assertEqual([row for row, _ in stage.parts], rows)

        self.drive(work, size=(150, 42))

    def test_a_calm_eye_never_moves(self):
        async def work(app, pilot):
            await self.sign_in(app, pilot)
            await self.quiet(pilot)
            eye = app.screen.query_one(Stage)
            before = (eye.t, list(eye.gaze))
            eye.tick()
            self.assertEqual((eye.t, list(eye.gaze)), before)

        self.drive(work)


class MastheadTests(DrivenCase):
    def test_every_place_can_be_clicked_and_reached_by_number(self):
        for size in ((190, 50), (130, 40), (80, 24), (44, 24)):
            async def work(app, pilot):
                await self.sign_in(app, pilot)
                head, switch = app.screen.query_one(Masthead), app.screen.query_one(ContentSwitcher)
                for number, (key, *_) in enumerate(app.screen.mine, 1):
                    row, first, *_ = next(spot for spot in head.spots if spot[3] == key)
                    await pilot.click(Masthead, offset=(first + head.edge, row))
                    await pilot.pause()
                    self.assertEqual(switch.current, key, (size, "clicked"))
                    app.screen.action_view(0)
                    await pilot.press("escape", str(number))
                    await pilot.pause()
                    self.assertEqual(switch.current, key, (size, "pressed"))

            with self.subTest(size):
                self.drive(work, size=size)

    def test_the_arrows_go_round_the_menu(self):
        async def work(app, pilot):
            await self.sign_in(app, pilot)
            app.screen.query_one(Masthead).focus()
            await pilot.press("left")
            await pilot.pause()
            self.assertEqual(app.screen.query_one(ContentSwitcher).current, app.screen.mine[-1][0])

        self.drive(work)

    def test_it_never_runs_past_the_edge(self):
        for width in (20, 38, 83, 128, 191):
            async def work(app, pilot):
                await self.sign_in(app, pilot)
                head = app.screen.query_one(Masthead)
                for line in head.render().split("\n"):
                    self.assertLessEqual(line.cell_len, head.room)

            with self.subTest(width):
                self.drive(work, size=(width, 30))


class TimelineTests(DrivenCase):
    def shown(self, store, size=(120, 40)):
        out = []

        async def work(app, pilot):
            await self.sign_in(app, pilot)
            line = app.screen.query_one(Timeline)
            line.show(store, app.palette, 6, True)
            out.extend((line.rows, str(line.render())))

        self.drive(work, size=size)
        return out

    def test_it_is_one_line_when_nothing_has_happened(self):
        rows, words = self.shown(Mock(incidents=Mock(return_value=[]), events=Mock(return_value=[])))
        self.assertEqual(rows, 1)
        self.assertIn("a clean record", words)

    def test_it_opens_for_an_incident_but_not_without_end(self):
        now = time.time()
        row = {"id": 1, "opened": now - 60, "closed": None, "state": "down", "component": "beta", "title": "Stopped"}
        events = [{"at": now - i, "incident": 1, "kind": "opened", "component": "beta", "words": f"Stopped {i}"} for i in range(20)]
        store = Mock(incidents=Mock(return_value=[row]), events=Mock(return_value=events))
        for size in ((120, 40), (40, 20)):
            rows, words = self.shown(store, size)
            self.assertEqual(rows, 6)
            self.assertIn("1 open", words)
            self.assertIn("Stopped 0", words)


del Driven, DrivenCase  # or their tests would run here as well
