"""The parts of the control room. Each view has update(), called with new readings, and arrive(), when opened."""

from functools import partial
import time
import webbrowser

from rich.table import Table
from rich.text import Text
from textual import on
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Checkbox, Input, Label, OptionList, Select, Static
from textual.widgets.option_list import Option

from .. import accounts, engine, recovery, wizard
from ..sources import SimulatedSource
from .picture import EyeView
from .themes import PALETTES, STATE_COLOUR, STATE_MARK, STATE_WORD

BARS = "▁▂▃▄▅▆▇█"


def spark(values, width):
    """A small graph of the latest values. Gaps show as dots, so a missing reading never looks like zero."""
    values = values[-width:]
    seen = [v for v in values if v is not None]
    if not seen:
        return ""
    low, high = min(seen), max(seen)
    span = high - low or 1
    return "".join("·" if v is None else BARS[min(7, int((v - low) / span * 7.99))] if high > low else BARS[1] for v in values)


def clock(at):
    return time.strftime("%H:%M" if time.time() - at < 72_000 else "%d %b %H:%M", time.localtime(at))


class View(Vertical):
    DEFAULT_CSS = """
    View { width: 1fr; height: 1fr; padding: 1 2; background: $background; }
    View .panel { background: $surface; border: round $line; border-title-color: $accent; border-title-style: bold; border-subtitle-color: $dim;
                  padding: 0 1; height: auto; }
    View .fill { height: 1fr; }
    View Label { color: $dim; }
    View OptionList { background: $surface; border: round $line; border-title-color: $accent; color: $ink; }
    View OptionList:focus { border: round $accent; }
    View OptionList > .option-list--option-highlighted { background: $panel; color: $accent; }
    View OptionList:focus > .option-list--option-highlighted { background: $accent; color: $background; }
    View .buttons { height: auto; }
    View .buttons Button { margin-right: 1; }
    View .said { color: $dim; height: auto; min-height: 1; margin-top: 1; }
    """

    @property
    def p(self):
        return self.app.palette

    @property
    def me(self):
        """Who this screen was opened for. It stays the same while a sign-out is closing the screen."""
        return self.screen.me

    def update(self):
        pass

    def arrive(self):
        pass

    def coloured(self, state, words):
        return Text(words, self.p[STATE_COLOUR[state]])


class Tile(Static):
    DEFAULT_CSS = """
    Tile { height: auto; min-height: 5; background: $surface; border: round $line; border-title-color: $ink; border-title-style: bold;
           padding: 0 1; margin-bottom: 1; }
    Tile.down { border: heavy $error; } Tile.degraded { border: heavy $warning; }
    """

    def show(self, name, health, reading, history, p, detail):
        state = health.state if health else "unknown"
        self.border_title = engine.label(name)
        self.set_class(state == "down", "down")
        self.set_class(state == "degraded", "degraded")
        text = Text(no_wrap=True, overflow="ellipsis")
        text.append(f"{STATE_MARK[state]} {STATE_WORD[state]}", f"bold {p[STATE_COLOUR[state]]}")
        text.append(f"  {health.words() if health and state != 'ok' else ''}\n", p["text"])
        width = max(8, self.size.width - 34)
        if not detail:
            self.update(text)
            return
        if name == "server":
            host = reading.get("host") or {}
            for title, total, free in (("memory", "memory_total", "memory_free"), ("disk", "disk_total", "disk_free")):
                if host.get(total) and host.get(free) is not None:
                    used = 1 - host[free] / host[total]
                    room = max(6, min(24, self.size.width - 32))
                    full = round(used * room)
                    text.append(f"{title:<8}", p["dim"]).append("━" * full, p["warn"] if used > 0.9 else p["accent"]).append("━" * (room - full), p["line"])
                    text.append(f" {engine.size(host[free])} free\n", p["dim"])
        elif name in (reading.get("bots") or {}):
            bot = reading["bots"][name]
            rows = (("latency", "latency", lambda v: f"{v:.0f} ms"), ("memory", "memory", engine.size), ("database", "db_ms", lambda v: f"{v:.0f} ms"))
            for title, key, words in rows:
                # A stopped bot's last numbers are history, not how it is now.
                if bot.get(key) is not None and bot.get("service") == "active":
                    line = spark([(r["bots"].get(name) or {}).get(key) if r.get("reached") else None for r in history], width)
                    text.append(f"{title:<9}", p["dim"]).append(f"{words(bot[key]):>8} ", p["text"]).append(line + "\n", p["accent"])
            facts = [bot.get("version"), f"{bot['servers']} server{'' if bot['servers'] == 1 else 's'}" if bot.get("servers") is not None else None,
                     f"up {engine.length(bot['running_for'])}" if bot.get("running_for") else None]
            text.append(" · ".join(str(f) for f in facts if f), p["dim"])
        elif name == "music" and reading.get("music"):
            text.append("answering on its port" if reading["music"].get("answers") else "not answering", p["dim"])
        text.rstrip()
        self.update(text)


class OverviewView(View):
    DEFAULT_CSS = """
    OverviewView #left { width: 2fr; } OverviewView #right { width: 3fr; margin-left: 2; }
    OverviewView #window { height: 3fr; min-height: 8; background: #0b0a0f; border: heavy #6e5e9c; border-title-color: #a996e6; border-title-style: bold; }
    OverviewView #feed { height: 2fr; min-height: 5; margin-top: 1; }
    """

    def compose(self):
        with Horizontal():
            with Vertical(id="left"):
                with Vertical(id="window"):
                    yield EyeView(self.app.motion, id="eye")
                yield Static(id="feed", classes="panel")
            with VerticalScroll(id="right", can_focus=False):
                for name in ("server", *self.app.bots, "music"):
                    yield Tile(id=f"tile-{name}")

    def update(self):
        reading, health = self.app.watcher.reading, self.app.watcher.health
        if reading is None:
            return
        state = engine.overall(health)
        self.query_one(EyeView).state = state
        self.query_one("#window").border_title = f"WATCHING {self.app.source.label.upper()}"
        history = self.app.store.readings(time.time() - 3 * 3600, most=80)
        detail = self.me.can(accounts.SEE_HEALTH)
        for name in ("server", *self.app.bots, "music"):
            tile = self.query_one(f"#tile-{name}", Tile)
            tile.display = name in health or name in self.app.checks
            tile.show(name, health.get(name), reading, history, self.p, detail)
        feed = Text(no_wrap=True, overflow="ellipsis")
        for event in self.app.store.events(max(3, self.query_one("#feed").size.height)):
            colour = {"opened": "bad", "changed": "warn", "closed": "ok"}.get(event["kind"], "dim")
            feed.append(f"{clock(event['at']):<6} ", self.p["dim"]).append(f"{event['kind']:<8}", self.p[colour])
            feed.append(f"{engine.label(event['component']) + ': ' if event['component'] else ''}{event['words']}\n", self.p["text"])
        box = self.query_one("#feed", Static)
        box.border_title = "Timeline"
        box.update(feed if feed else Text("Nothing has gone wrong since Resilience started watching.", self.p["dim"]))


class IncidentsView(View):
    DEFAULT_CSS = """
    IncidentsView #list { width: 2fr; height: 1fr; } IncidentsView #side { width: 3fr; margin-left: 2; }
    IncidentsView #detail { height: 1fr; }
    """

    def compose(self):
        with Horizontal():
            yield OptionList(id="list")
            with Vertical(id="side"):
                with VerticalScroll(id="detail", classes="panel"):
                    yield Static(id="words")
                if self.me.can(accounts.SEE_BLACKBOX):
                    with Horizontal(classes="buttons"):
                        yield Button("Save black box", id="export")
                yield Static(classes="said")

    def update(self):
        box = self.query_one("#list", OptionList)
        box.border_title = "Incidents"
        rows = self.app.store.incidents()
        key = [(r["id"], r["closed"], r["state"], r["title"]) for r in rows]
        if key == getattr(self, "key", None) and rows:
            return
        self.key = key
        chosen = self.chosen()
        box.clear_options()
        for row in rows:
            state = "ok" if row["closed"] else row["state"]
            words = Text(no_wrap=True, overflow="ellipsis")
            words.append(f"{STATE_MARK[state]} ", self.p[STATE_COLOUR[state]]).append(f"{clock(row['opened'])}  ")
            words.append(f"{engine.label(row['component'])}: {row['title']}")
            box.add_option(Option(words, id=str(row["id"])))
        if rows:
            ids = [row["id"] for row in rows]
            box.highlighted = ids.index(chosen) if chosen in ids else 0
        self.show(self.chosen())

    def arrive(self):
        self.query_one("#list").focus()

    def chosen(self):
        box = self.query_one("#list", OptionList)
        return int(box.get_option_at_index(box.highlighted).id) if box.highlighted is not None else None

    @on(OptionList.OptionHighlighted, "#list")
    def moved(self, event):
        self.show(int(event.option_id))

    def show(self, known):
        words, panel, p = self.query_one("#words", Static), self.query_one("#detail"), self.p
        found = self.app.store.incident(known) if known else None
        if found is None:
            panel.border_title = "Clean record"
            words.update(Text("No incidents yet. When something fails, the readings from before, during and after it are kept here.", p["dim"]))
            return
        panel.border_title = f"Incident {found['id']}"
        panel.border_subtitle = "seen by the server's own watcher" if found["origin"] != "here" else ""
        text = Text()
        text.append(f"{found['title']}\n", f"bold {p['text']}")
        lasted = engine.length((found["closed"] or time.time()) - found["opened"])
        text.append(f"{engine.label(found['component'])} · {clock(found['opened'])} · ", p["dim"])
        text.append(f"over after {lasted}\n" if found["closed"] else f"still open after {lasted}\n", p["ok"] if found["closed"] else p["bad"])
        if self.me.can(accounts.SEE_HEALTH):
            if found["cause"]:
                text.append("\nLikely cause\n", p["accent"]).append(found["cause"] + "\n", p["text"])
            text.append("\nWhat to do\n", p["accent"]).append(found["advice"] + "\n", p["text"])
        text.append("\nTimeline\n", p["accent"])
        for event in found["timeline"]:
            text.append(f"  {time.strftime('%H:%M:%S', time.localtime(event['at']))}  ", p["dim"]).append(f"{event['kind']:<8} {event['words']}\n", p["text"])
        if self.me.can(accounts.SEE_BLACKBOX):
            self.blackbox(text, found)
        words.update(text)

    def blackbox(self, text, found):
        p, box, name = self.p, found["blackbox"], found["component"]
        before = sum(r["at"] < found["opened"] for r in box)
        text.append("\nBlack box  ", p["accent"]).append(f"{len(box)} reading{"" if len(box) == 1 else "s"}, {before} from before it began\n", p["dim"])
        width = max(12, self.query_one("#detail").size.width - 26)
        bots = [name] if any(name in (r.get("bots") or {}) for r in box) else list((box[0].get("bots") or {}) if box else ())
        for bot in bots:
            for title, key, show in (("latency", "latency", "{:.0f} ms"), ("loop delay", "loop_ms", "{:.1f} ms"), ("database", "db_ms", "{:.0f} ms"), ("memory", "memory", None)):
                values = [(r.get("bots") or {}).get(bot, {}).get(key) for r in box]
                seen = [v for v in values if v is not None]
                if seen:
                    worst = engine.size(max(seen)) if show is None else show.format(max(seen))
                    text.append(f"  {title:<11}", p["dim"]).append(spark(values, width), p["accent"]).append(f" {worst} worst\n", p["dim"])
            lines = {tuple(line) for r in box for line in ((r.get("bots") or {}).get(bot, {}).get("log") or ())}
            near = sorted(line for line in lines if found["opened"] - 900 <= line[0] <= (found["closed"] or time.time()) + 120)[-12:]
            if near:
                text.append(f"  {engine.label(bot)}'s log\n", p["dim"])
            for at, level, said in near:
                text.append(f"    {time.strftime('%H:%M:%S', time.localtime(at))} ", p["dim"])
                text.append(f"{said}\n", p["bad"] if level in ("ERROR", "CRITICAL") else p["warn"] if level == "WARNING" else p["text"])

    @on(Button.Pressed, "#export")
    def export(self):
        known = self.chosen()
        if known is None or not self.me.can(accounts.SEE_BLACKBOX):
            return
        folder = self.app.store.path.parent / "exports"
        folder.mkdir(exist_ok=True)
        path = folder / f"incident-{known}.json"
        path.write_text(self.app.store.export(known), encoding="utf-8")
        self.app.store.audit(self.me.name, f"saved the black box of incident {known}")
        self.query_one(".said", Static).update(f"Saved with private details removed: {path}")


class DiagnosticsView(View):
    DEFAULT_CSS = """
    DiagnosticsView VerticalScroll > * { margin-bottom: 1; }
    DiagnosticsView #drills { height: 10; width: 2fr; } DiagnosticsView #drill { width: 3fr; margin-left: 2; min-height: 10; }
    DiagnosticsView #row { height: auto; }
    """

    def compose(self):
        with VerticalScroll():
            yield Static(id="map", classes="panel")
            yield Static(id="trends", classes="panel")
            yield Static(id="releases", classes="panel")
            if self.me.can(accounts.DRILL):
                with Horizontal(id="row"):
                    yield OptionList(*(Option(words, id=key) for key, words in SimulatedSource.DRILLS.items()), id="drills")
                    yield Static("Choose a fault and press Enter. It runs on pretend readings, so no bot is touched.", id="drill", classes="panel")

    def update(self):
        self.query_one("#map", Static).border_title = "Dependency map"
        self.query_one("#map", Static).update(self.map())
        self.query_one("#trends", Static).border_title = "Early warnings"
        self.query_one("#releases", Static).border_title = "Releases compared"
        if self.me.can(accounts.DRILL):
            self.query_one("#drills").border_title = "Fire drills"
            self.query_one("#drill").border_title = "What would happen"
        self.run_worker(self.measure, thread=True, group="measure", exclusive=True, exit_on_error=False)

    def measure(self):
        """A week of readings takes a moment to read, so the numbers are worked out off the screen's thread."""
        now = time.time()
        warnings = engine.forecast(self.app.store.readings(now - 12 * 3600, most=600))
        week = self.app.store.readings(now - 7 * 86_400, most=4000)
        releases = {bot: engine.compare_releases(week, bot) for bot in self.app.bots}
        up = {bot: engine.uptime(week, bot) for bot in self.app.bots}
        self.app.call_from_thread(self.show, warnings, releases, up, len(week))

    def show(self, warnings, releases, up, count):
        p, text = self.p, Text()
        for warning in warnings:
            text.append("▲ ", p["warn"]).append(warning["words"] + "\n", p["text"])
        if not warnings:
            text.append("Nothing is heading for trouble. ", p["text"]).append("Memory and disk are measured over the last twelve hours.", p["dim"])
        self.query_one("#trends", Static).update(text)
        table = Table(box=None, expand=True, header_style=p["dim"], padding=(0, 1))
        for title in ("Bot", "Release", "Seen", "Connected", "Latency", "Loop", "Database", "Memory", "Errors"):
            table.add_column(title, justify="left" if title in ("Bot", "Release") else "right")
        for bot, versions in releases.items():
            for version, f in sorted(versions.items(), key=lambda item: -item[1]["last"])[:4]:
                show = lambda key, words: "–" if f[key] is None else words.format(f[key])
                table.add_row(Text(engine.label(bot), p["text"]), Text(version, p["accent"]), engine.length(f["last"] - f["first"]), f"{f['ready']:.1%}",
                              show("latency", "{:.0f} ms"), show("loop_ms", "{:.1f} ms"), show("db_ms", "{:.0f} ms"),
                              engine.size(f["memory"]) if f["memory"] else "–", show("errors", "{:.0f}"), style=p["text"])
        box = self.query_one("#releases", Static)
        working = [f"{engine.label(bot)} {share:.2%}" for bot, share in up.items() if share is not None]
        box.border_subtitle = f"working this week: {', '.join(working)}" if working else ""
        box.update(table if any(releases.values()) else Text("Each release appears here once it has been running for five minutes.", p["dim"]))

    def map(self):
        """What leans on what, with the state of each part."""
        health, p, text = self.app.watcher.health, self.p, Text()
        cut = [n for n, h in health.items() if any(f.key == "disconnected" for f in h.findings)]
        bots = [b for b in self.app.bots if b in health]
        discord = "unknown" if not bots else "down" if len(cut) == len(bots) else "ok"

        def node(name, state):
            return Text(f"{STATE_MARK[state]} {engine.label(name)}", f"bold {p[STATE_COLOUR[state]]}")

        server = health["server"].state if "server" in health else "unknown"
        text.append_text(node("server", server))
        text.append("\n")
        parts = [name for name in (*self.app.bots, "music") if name in health] or []
        for i, name in enumerate(parts):
            last = i == len(parts) - 1
            text.append("  └─ " if last else "  ├─ ", p["edge"]).append_text(node(name, health[name].state))
            if name in self.app.bots:
                text.append(" ══ ", p["bad"] if name in cut else p["edge"]).append_text(node("discord", "down" if name in cut else discord))
            words = health[name].words()
            text.append(f"   {words}\n" if health[name].state != "ok" else "\n", p["dim"])
        if not parts:
            text.append("  └─ the bots can't be seen from here\n", p["dim"])
        text.rstrip()
        return text

    @on(OptionList.OptionSelected, "#drills")
    def drill(self, event):
        if self.me.can(accounts.DRILL):
            self.run_worker(partial(self.practise, event.option_id), thread=True, group="drill", exclusive=True, exit_on_error=False)

    def practise(self, name):
        steps, p, text = recovery.drill(name), self.p, Text()
        colours = {"broken": "bad", "opened": "bad", "cause": "accent", "mended": "dim", "closed": "ok", "blackbox": "accent"}
        for seconds, kind, words in steps:
            text.append(f"{seconds:>4}s  ", p["dim"]).append(f"{kind:<9}", p[colours.get(kind, "dim")]).append(words + "\n", p["text"])
        self.app.call_from_thread(self.query_one("#drill", Static).update, text)


class Confirm(ModalScreen):
    """Shows exactly what will happen, then asks for a word to be typed."""

    BINDINGS = [("escape", "dismiss(False)", "Cancel")]
    DEFAULT_CSS = """
    Confirm { align: center middle; background: $background 70%; }
    Confirm #box { width: 66; max-width: 95%; height: auto; background: $surface; border: heavy $warning; border-title-color: $warning;
                   border-title-style: bold; padding: 1 2; }
    Confirm #box > * { margin-bottom: 1; }
    Confirm .buttons { height: auto; } Confirm Button { margin-right: 1; }
    """

    def __init__(self, title, lines, word=""):
        super().__init__()
        self.title_words, self.lines, self.word = title, lines, word

    def compose(self):
        with Vertical(id="box") as box:
            box.border_title = self.title_words
            yield Static("\n".join(f"• {line}" for line in self.lines))
            if self.word:
                yield Label(f"Type {self.word} to go ahead, or press Escape.")
                yield Input(id="word", placeholder=self.word)
            with Horizontal(classes="buttons"):
                yield Button("Go ahead", variant="primary", id="yes", disabled=bool(self.word))
                yield Button("Cancel", id="no")

    @on(Input.Changed, "#word")
    def typed(self, event):
        self.query_one("#yes", Button).disabled = event.value.strip() != self.word

    @on(Input.Submitted, "#word")
    def entered(self, event):
        if event.value.strip() == self.word:
            self.dismiss(True)

    def on_button_pressed(self, event):
        self.dismiss(event.button.id == "yes" and (not self.word or self.query_one("#word", Input).value.strip() == self.word))


class RecoveryView(View):
    DEFAULT_CSS = """
    RecoveryView #parts { width: 24; height: 1fr; } RecoveryView #side { margin-left: 2; }
    RecoveryView #said-box { height: 1fr; margin-top: 1; }
    RecoveryView #plan { min-height: 4; margin-bottom: 1; }
    """

    def compose(self):
        self.busy = False
        with Horizontal():
            yield OptionList(*(Option(engine.label(name), id=name) for name in self.app.bots), id="parts")
            with Vertical(id="side"):
                yield Static(id="plan", classes="panel")
                with Horizontal(classes="buttons"):
                    for key, tool in recovery.TOOLS.items():
                        yield Button(tool.title, id=f"tool-{key}")
                with VerticalScroll(id="said-box", classes="panel"):
                    yield Static(id="log")

    def on_mount(self):
        self.query_one("#parts", OptionList).highlighted = 0
        self.log_text = Text("What each step did, and whether it worked, appears here.", self.p["dim"])
        self.query_one("#log", Static).update(self.log_text)

    def arrive(self):
        self.query_one("#parts").focus()

    def bot(self):
        box = self.query_one("#parts", OptionList)
        return self.app.bots[box.highlighted or 0]

    @on(OptionList.OptionHighlighted, "#parts")
    def update(self):
        if not self.query("#log"):
            return  # still being built
        name, p = self.bot(), self.p
        self.query_one("#parts").border_title = "Part"
        self.query_one("#said-box").border_title = "Log"
        health = self.app.watcher.health.get(name)
        usable = self.app.tools.available(name) if self.app.tools else ()
        for key in recovery.TOOLS:
            button = self.query_one(f"#tool-{key}", Button)
            button.display, button.disabled = key in usable, self.busy
        panel, text = self.query_one("#plan", Static), Text()
        panel.border_title = f"Repair plan for {engine.label(name)}"
        if not usable:
            text.append("There are no recovery tools here. They need the operator's console settings, or a self-hosted bot's folder.", p["dim"])
        elif health is None:
            text.append("It can't be seen right now, so there's no plan. The tools below may still reach it.", p["dim"])
        else:
            text.append_text(self.coloured(health.state, f"{STATE_MARK[health.state]} {health.words()}\n"))
            plan = recovery.repair_plan(health, usable)
            for i, tool in enumerate(plan, 1):
                text.append(f"{i}. {tool.title}", f"bold {p['text']}").append(f"  {tool.preview[0]}\n", p["dim"])
            if not plan:
                text.append("Nothing needs repairing." if health.state in ("ok", "paused") else "Nothing here would fix this. " + engine.advice(health), p["dim"])
        panel.update(text)

    def on_button_pressed(self, event):
        key = (event.button.id or "").removeprefix("tool-")
        if key not in recovery.TOOLS or self.busy or not self.me.can(accounts.RECOVER):
            return
        tool, bot = recovery.TOOLS[key], self.bot()
        lines = [*tool.preview]
        if tool.confirm:
            lines.append("Resilience then takes new readings to check that it worked.")
        self.app.push_screen(Confirm(f"{tool.title}: {engine.label(bot)}", lines, tool.confirm), partial(self.confirmed, bot, tool))

    def confirmed(self, bot, tool, yes):
        if yes and not self.busy:
            self.busy = True
            self.update()
            self.app.store.audit(self.me.name, f"{tool.key} {bot}")
            self.run_worker(partial(self.work, bot, tool), thread=True, exit_on_error=False)

    def work(self, bot, tool):
        tell = partial(self.app.call_from_thread, self.say)
        tell(f"{tool.title}: {engine.label(bot)}", "accent")
        try:
            said = self.app.tools.run(bot, tool.key)
            for line in said.splitlines()[-12:]:
                tell("  " + line, "dim")
            worked, words = recovery.verify(self.app.watcher, bot, tool.expects)
            tell(("✓ " if worked else "▲ ") + words, "ok" if worked else "warn")
            self.app.store.event("recovery", f"{engine.label(bot)}: {tool.title.lower()} {'worked' if worked else 'has not fixed it yet'}")
        except recovery.Failed as failed:
            tell("■ " + str(failed), "bad")
            self.app.store.event("recovery", f"{engine.label(bot)}: {tool.title.lower()} failed")
        except Exception as error:
            tell(f"■ Resilience hit a problem ({type(error).__name__}). Check the bot before trying again.", "bad")
        self.app.call_from_thread(self.finished)

    def say(self, words, colour):
        if not getattr(self, "begun", False):
            self.begun, self.log_text = True, Text()
        self.log_text.append(f"{time.strftime('%H:%M:%S')} ", self.p["dim"]).append(words + "\n", self.p[colour])
        self.query_one("#log", Static).update(self.log_text)
        self.query_one("#said-box", VerticalScroll).scroll_end(animate=False)

    def finished(self):
        self.busy = False
        self.update()


class SetupView(View):
    """Seven steps from a downloaded folder to a running bot. Nothing is written before the review."""

    STEPS = ("folder", "token", "lastfm", "dashboard", "music", "review", "start")
    TITLES = ("Folder", "Discord bot", "Last.fm", "Dashboard", "Music", "Review", "Install and start")
    DEFAULT_CSS = """
    SetupView #rail { width: 24; height: auto; } SetupView #card { margin-left: 2; padding: 1 2; width: 1fr; height: 1fr; }
    SetupView Input { margin-bottom: 1; } SetupView #help { margin-bottom: 1; }
    """

    def compose(self):
        self.at, self.busy, self.answers, self.kept, self.started = 0, False, wizard.Answers(), None, False
        with Horizontal():
            yield Static(id="rail", classes="panel")
            with VerticalScroll(id="card", classes="panel", can_focus=False):
                yield Static(id="help")
                yield Label(id="one-label")
                yield Input(id="one")
                yield Label(id="two-label")
                yield Input(id="two", password=True)
                with Horizontal(classes="buttons"):
                    yield Button("Next", variant="primary", id="next")
                    yield Button("Skip this", id="skip")
                    yield Button("Back", id="back")
                    yield Button("Open the page", id="page")
                    yield Button("Undo the settings", id="undo")
                yield Static(id="said", classes="said")

    def on_mount(self):
        self.draw()

    def arrive(self):
        fields = [f for f in self.query(Input) if f.display]
        (fields[0] if fields else self.query_one("#next")).focus()

    def update(self):
        self.rail()

    def rail(self):
        p, text = self.p, Text()
        for i, title in enumerate(self.TITLES):
            mark, colour = ("✓", "ok") if i < self.at else ("▶", "accent") if i == self.at else ("·", "dim")
            text.append(f"{mark} {title}\n", p[colour])
        text.rstrip()
        self.query_one("#rail", Static).border_title = "Setup"
        self.query_one("#rail", Static).update(text)

    def draw(self):
        step = self.STEPS[self.at]
        self.page = None
        one, two, words, button, skip = None, None, "", "Check and carry on", False
        if step == "folder":
            one = ("Actualic's folder", str(self.answers.folder or ""), False)
            words = "Where is your copy of Actualic? Give the folder that has bot.py in it."
        elif step == "token":
            one = ("Bot token", "", True)
            words = ("Open the Discord Developer Portal and make an application, or pick one you have.\nOn its Bot page, switch on Presence, Server Members and "
                     "Message Content, then choose Reset Token and copy it here.\nThe token is sent only to Discord, to check it, and saved only in your bot's config folder.")
            self.page = "https://discord.com/developers/applications"
        elif step == "lastfm":
            one, two, skip = ("API key", "", False), ("Shared secret", "", True), True
            words = ("Last.fm cards need a free API account. Members still sign in on Last.fm's own page, so the bot never sees their password.")
            self.page = "https://www.last.fm/api/account/create"
        elif step == "dashboard":
            one, two, skip = ("Port", "8765", False), ("OAuth2 client secret", "", True), True
            words = ("The dashboard runs on this computer only. In your application's OAuth2 page, add http://127.0.0.1:PORT/callback as a redirect, "
                     "with the port below, then copy the client secret.")
            self.page = f"https://discord.com/developers/applications/{self.answers.bot.get('id', '')}/oauth2"
        elif step == "music":
            one, two, skip = ("Lavalink port", "2333", False), ("Lavalink password", "", True), True
            words = "Music needs a Lavalink 4 node running on this computer. Everything else works without it."
        elif step == "review":
            words, button = "This is everything that will change in config/.env:\n\n" + "\n".join("  " + line for line in wizard.preview(self.answers)), "Save these settings"
        elif step == "start":
            words = ("Your settings are saved. Next, the bot's packages are downloaded from PyPI into its own .venv folder, its setup check runs, and it starts.\n"
                     "The download is a few hundred megabytes at most and can take several minutes.")
            button = "Install and start"
            self.page = wizard.invite(self.answers.bot) if self.answers.bot else None
        self.query_one("#card").border_title = f"{self.at + 1} of {len(self.STEPS)}: {self.TITLES[self.at]}"
        self.query_one("#help", Static).update(words)
        for name, part in (("one", one), ("two", two)):
            field, label = self.query_one(f"#{name}", Input), self.query_one(f"#{name}-label", Label)
            field.display = label.display = part is not None
            if part:
                label.update(part[0])
                field.value, field.password = part[1], part[2]
            else:
                field.value = ""
        self.query_one("#next", Button).label = button
        self.query_one("#skip").display = skip
        self.query_one("#back").display = 0 < self.at < 6
        self.query_one("#page").display = self.page is not None
        self.query_one("#page", Button).label = "Invite the bot" if step == "start" else "Open the page"
        self.query_one("#undo").display = step == "start" and self.kept is not None
        self.say("")
        self.rail()

    def say(self, words, colour="dim"):
        self.query_one("#said", Static).update(Text(words, self.p[colour]))

    @on(Input.Submitted)
    def submitted(self, event):
        if event.input.id == "one" and self.query_one("#two").display:
            self.query_one("#two").focus()
        else:
            self.go()

    def on_button_pressed(self, event):
        pressed = event.button.id
        if self.busy:
            return
        if pressed == "next":
            self.go()
        elif pressed == "skip":
            self.at += 1
            self.draw()
        elif pressed == "back":
            self.at -= 1
            self.draw()
        elif pressed == "page" and self.page:
            webbrowser.open(self.page)
            self.say(f"If your browser didn't open: {self.page}")
        elif pressed == "undo":
            try:
                wizard.undo(self.answers.folder, self.kept)
                self.kept = None
                self.draw()
                self.say("Your earlier settings are back.", "ok")
            except (wizard.Wrong, OSError) as error:
                self.say(str(error) if isinstance(error, wizard.Wrong) else "Those settings couldn't be put back.", "bad")

    def go(self):
        if self.busy or not self.me.can(accounts.SETUP):
            return
        self.busy = True
        self.say("Checking…")
        values = self.query_one("#one", Input).value, self.query_one("#two", Input).value
        self.run_worker(partial(self.work, self.STEPS[self.at], *values), thread=True, exit_on_error=False)

    def work(self, step, one, two):
        """Each check is a real request or a real look at the disk, so it runs off the screen's thread."""
        tell = lambda words, colour="dim": self.app.call_from_thread(self.say, words, colour)
        words, on_to_next = "", True
        try:
            if step == "folder":
                self.answers.folder = wizard.check_folder(one)
            elif step == "token":
                token, bot = wizard.check_token(one)
                self.answers.values["DISCORD_TOKEN"], self.answers.bot = token, bot
                if bot["missing"]:
                    raise wizard.Wrong(f"The token works for {bot['name']}, but {', '.join(bot['missing'])} {'is' if len(bot['missing']) == 1 else 'are'} "
                                       "still off. Switch them on under Bot, save, then check again.")
                words = f"That's {bot['name']}, with everything it needs switched on."
            elif step == "lastfm":
                key, secret = wizard.check_lastfm(one, two)
                self.answers.values.update(LASTFM_API_KEY=key, LASTFM_API_SECRET=secret)
                words = "Last.fm accepted both values."
            elif step == "dashboard":
                port = wizard.check_port(one)
                if (free := wizard.free_port(port)) != port:
                    self.app.call_from_thread(setattr, self.query_one("#one", Input), "value", str(free))
                    raise wizard.Wrong(f"Something else is using port {port}. {free} is free and filled in: use it in the redirect too, then check again.")
                self.answers.values["ACTUALIC_DASHBOARD_SECRET"] = wizard.check_dashboard_secret(self.answers.bot, two)
                if port != 8765:
                    self.answers.values["ACTUALIC_DASHBOARD_PORT"] = str(port)
                words = "Discord accepted the secret, and the port is free."
            elif step == "music":
                port, password, version = wizard.check_lavalink(one, two)
                self.answers.values.update(ACTUALIC_LAVALINK_PORT=str(port), LAVALINK_PASSWORD=password)
                words = f"Connected to Lavalink {version}."
            elif step == "review":
                self.kept = wizard.save(self.answers)
                self.app.store.audit(self.me.name, "saved a self-hosted bot's settings")
                words = "Saved."
            else:
                on_to_next = False
                wizard.install(self.answers.folder, "LAVALINK_PASSWORD" in self.answers.values, say=lambda s: tell(s + "…"))
                good, lines = wizard.doctor(self.answers.folder)
                if not good and any(line.startswith("✗") for line in lines):
                    raise wizard.Wrong("The bot's own check found a problem:\n" + "\n".join(line for line in lines if line.startswith(("✗", "  "))))
                tell("Starting the bot…")
                tools = recovery.FolderTools({"bot": self.answers.folder}, self.answers.folder / "backups")
                tools.run("bot", "start")
                words = self.wait_for_bot()
        except (wizard.Wrong, recovery.Failed) as wrong:
            self.app.call_from_thread(self.settle, str(wrong), "bad", False)
            return
        except Exception as error:
            self.app.call_from_thread(self.settle, f"That step hit a problem ({type(error).__name__}). Nothing after it was changed.", "bad", False)
            return
        self.app.call_from_thread(self.settle, words, "ok", on_to_next)

    def wait_for_bot(self):
        from .. import engine, probe

        end = time.monotonic() + 90
        while time.monotonic() < end:
            found = probe.bot(self.answers.folder)
            if found.get("ready") and engine.beating(found):
                missing = wizard.check_servers(self.answers.values["DISCORD_TOKEN"]) if "DISCORD_TOKEN" in self.answers.values else []
                if missing is None:
                    return "It's running and connected. It isn't in a server yet: use Invite the bot."
                return "It's running and connected." + (f" In its first server it still needs: {', '.join(missing)}." if missing else " Its permissions are fine too.")
            time.sleep(2)
        raise wizard.Wrong("It started, but hasn't connected to Discord after 90 seconds. Read runtime/console.log in its folder.")

    def settle(self, words, colour, on_to_next):
        self.busy = False
        if on_to_next:
            self.at += 1
            self.draw()
            self.arrive()
        self.say(words, colour)


class AccountsView(View):
    DEFAULT_CSS = """
    AccountsView #people { width: 2fr; height: 1fr; } AccountsView #side { width: 3fr; margin-left: 2; }
    AccountsView #audit { height: 1fr; margin-top: 1; } AccountsView Select { margin-bottom: 1; }
    """

    def compose(self):
        self.busy = False
        with Horizontal():
            yield OptionList(id="people")
            with Vertical(id="side"):
                yield Label("Role for the chosen account")
                yield Select([(role.capitalize(), role) for role in accounts.ROLES], id="role", allow_blank=False)
                with Horizontal(classes="buttons"):
                    yield Button("Save role", id="save")
                    yield Button("Turn off", id="toggle")
                yield Label("New account")
                yield Input(placeholder="Name", id="name", max_length=32)
                yield Input(placeholder="First password, at least 10 characters", password=True, id="password", max_length=256)
                with Horizontal(classes="buttons"):
                    yield Button("Add account", id="add")
                yield Static(classes="said")
                with VerticalScroll(id="audit", classes="panel"):
                    yield Static(id="audit-words")

    def arrive(self):
        self.query_one("#people").focus()

    def update(self):
        box, people = self.query_one("#people", OptionList), self.app.accounts.everyone()
        box.border_title = "Accounts"
        if people != getattr(self, "people", None):
            at, self.people = box.highlighted or 0, people
            box.clear_options()
            for person in people:
                words = Text(person["name"]).append(f"  {person['role']}", self.p["dim"])
                if person["discord"]:
                    words.append("  Discord", self.p["accent"])
                if person["disabled"]:
                    words.append("  off", self.p["bad"])
                box.add_option(Option(words, id=str(person["id"])))
            box.highlighted = min(at, len(people) - 1)
        text = Text()
        for row in self.app.store.audits(40):
            text.append(f"{clock(row['at']):>12}  ", self.p["dim"]).append(f"{row['account']}: ", self.p["accent"]).append(row["action"] + "\n", self.p["text"])
        self.query_one("#audit").border_title = "Who did what"
        self.query_one("#audit-words", Static).update(text)

    def person(self):
        at = self.query_one("#people", OptionList).highlighted
        return self.people[at] if at is not None else None

    @on(OptionList.OptionHighlighted, "#people")
    def moved(self):
        if person := self.person():
            self.query_one("#role", Select).value = person["role"]
            self.query_one("#toggle", Button).label = "Turn on" if person["disabled"] else "Turn off"

    def say(self, words, colour="dim"):
        self.query_one(".said", Static).update(Text(words, self.p[colour]))

    def on_button_pressed(self, event):
        pressed, person, me = event.button.id, self.person(), self.me
        try:
            if pressed == "save" and person:
                self.app.accounts.change(me, person["id"], role=self.query_one("#role", Select).value)
                self.say(f"{person['name']}'s role is saved.", "ok")
            elif pressed == "toggle" and person:
                self.app.accounts.change(me, person["id"], disabled=not person["disabled"])
                self.say(f"{person['name']} is turned {'on' if person['disabled'] else 'off'}.", "ok")
            elif pressed == "add" and not self.busy:
                self.busy = True
                self.run_worker(partial(self.add, self.query_one("#name", Input).value, self.query_one("#password", Input).value), thread=True, exit_on_error=False)
        except accounts.Refused as refused:
            self.say(str(refused), "bad")
        self.update()

    def add(self, name, password):
        try:
            account, codes = self.app.accounts.create(name, password)
            words, colour = f"{account.name} is added. Their recovery codes, shown once:\n" + "\n".join("   ".join(codes[i:i + 2]) for i in range(0, 8, 2)), "ok"
        except accounts.Refused as refused:
            words, colour = str(refused), "bad"
        self.app.call_from_thread(self.added, words, colour)

    def added(self, words, colour):
        self.busy = False
        if colour == "ok":
            self.query_one("#name", Input).value = self.query_one("#password", Input).value = ""
        self.say(words, colour)
        self.update()


class SettingsView(View):
    DEFAULT_CSS = """
    SettingsView .pair { height: auto; } SettingsView .pair > Vertical { width: 1fr; height: auto; margin-right: 2; }
    SettingsView #history { height: 1fr; min-height: 5; margin-top: 1; } SettingsView Checkbox { background: $background; border: none; padding: 0; }
    SettingsView Label { margin-top: 1; }
    """
    MOTION = (("Full", "full"), ("Calm: nothing shakes, flashes or flies", "calm"))
    LIMITS = (("latency_ms", "Slow Discord (ms)"), ("db_ms", "Slow database (ms)"), ("errors", "Errors in ten minutes"))

    def compose(self):
        s, owner = self.app.settings, self.me.can(accounts.SETTINGS)
        with Horizontal(classes="pair"):
            with Vertical():
                yield Label("Theme")
                yield Select([(p["name"], key) for key, p in PALETTES.items()], value=s["theme"], allow_blank=False, id="theme")
            with Vertical():
                yield Label("Motion")
                yield Select(self.MOTION, value=s["motion"], allow_blank=False, id="motion")
        yield Checkbox("Play the boot sequence", s["film"], id="film")
        yield Checkbox("Ring the terminal's bell for a new incident", s["bell"], id="bell")
        if owner:
            with Horizontal(classes="pair"):
                with Vertical():
                    yield Label("Seconds between readings")
                    yield Input(str(s["every"]), type="integer", id="every")
                for key, title in self.LIMITS:
                    with Vertical():
                        yield Label(title)
                        yield Input(str(self.app.watcher.limits[key]), type="integer", id=key)
            with Horizontal(classes="buttons"):
                yield Button("Save limits", variant="primary", id="save")
                yield Button("Change my password", id="password")
                yield Button("Go back to the chosen version", id="restore")
            yield OptionList(id="history")
        yield Static(classes="said")

    def on_mount(self):
        self.ready = True

    def update(self):
        for box in self.query("#history"):
            box.border_title = "Earlier settings"
            history = self.app.store.settings_history()
            if [h["id"] for h in history] != getattr(self, "versions", None):
                self.versions = [h["id"] for h in history]
                box.clear_options()
                for i, row in enumerate(history):
                    older = history[i + 1]["data"] if i + 1 < len(history) else {}
                    changed = [f"{k.replace('_', ' ')} {older.get(k, '–')} → {v}" for k, v in row["data"].items() if older.get(k) != v] if older else ["first settings"]
                    words = Text(f"{clock(row['at'])}  ").append(f"{row['account']}  ", self.p["dim"]).append("; ".join(changed)[:110] or "no change")
                    box.add_option(Option(words, id=str(row["id"])))

    def say(self, words, colour="ok"):
        self.query_one(".said", Static).update(Text(words, self.p[colour]))

    @on(Select.Changed)
    def chosen(self, event):
        if getattr(self, "ready", False) and event.value != self.app.settings.get(event.select.id):
            self.app.change_settings(**{event.select.id: event.value})

    @on(Checkbox.Changed)
    def ticked(self, event):
        if getattr(self, "ready", False) and event.value != self.app.settings.get(event.checkbox.id):
            self.app.change_settings(**{event.checkbox.id: event.value})

    def on_button_pressed(self, event):
        if not self.me.can(accounts.SETTINGS):
            return
        if event.button.id == "save":
            try:
                every = int(self.query_one("#every", Input).value)
                limits = {key: int(self.query_one(f"#{key}", Input).value) for key, _ in self.LIMITS}
            except ValueError:
                self.say("Use whole numbers.", "bad")
                return
            if not 10 <= every <= 3600 or min(limits.values()) < 1:
                self.say("Readings can be 10 seconds to an hour apart, and limits must be at least 1.", "bad")
                return
            self.app.change_settings(every=every, limits={**(self.app.settings.get("limits") or {}), **limits})
            self.say("Saved.")
        elif event.button.id == "restore":
            box = self.query_one("#history", OptionList)
            if box.highlighted is not None:
                known = int(box.get_option_at_index(box.highlighted).id)
                self.app.settings = {**self.app.settings, **self.app.store.restore_settings(known, self.me.name)}
                self.app.apply_settings()
                self.show_settings()
                self.say("Those settings are back.")
        elif event.button.id == "password":
            self.app.sign_in_again()
        self.update()

    def show_settings(self):
        self.ready = False
        for key in ("theme", "motion"):
            self.query_one(f"#{key}", Select).value = self.app.settings[key]
        for key in ("film", "bell"):
            self.query_one(f"#{key}", Checkbox).value = self.app.settings[key]
        self.query_one("#every", Input).value = str(self.app.settings["every"])
        for key, _ in self.LIMITS:
            self.query_one(f"#{key}", Input).value = str(self.app.watcher.limits[key])
        self.call_after_refresh(setattr, self, "ready", True)
