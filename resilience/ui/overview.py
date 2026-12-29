"""The overview: the machine eye, wired to a readout for each part, with the day's timeline underneath."""

import textwrap
import time

from rich.text import Text
from textual.containers import Horizontal, VerticalScroll
from textual.widgets import Static

from .. import accounts, engine
from . import graphs
from .picture import Stage
from .themes import STATE_COLOUR, STATE_MARK, STATE_WORD
from .views import View, clock

WINDOW = 3 * 3600  # the most the graphs show
DAY = 86_400
FRESH = 3600  # how long a finished incident stays spelled out


def troubles(health, width):
    """What's wrong with a part, as lines that fit."""
    if not health or health.state == "ok":
        return []
    return textwrap.wrap(health.words(), max(10, width - 4))


def short(value, key):
    return engine.size(value) if key == "memory" else f"{value:.0f} ms"


class Readout(Static):
    """One part: its state on the line its wire arrives at, then its measures."""

    DEFAULT_CSS = "Readout { height: auto; width: 1fr; }"

    def show(self, *what, **how):
        self.shown = what, how
        self.draw(*what, **how)

    def on_resize(self):
        if hasattr(self, "shown"):
            self.draw(*self.shown[0], **self.shown[1])

    def draw(self, name, health, reading, history, p, *, detail, tall=1, wired=True, every=30):
        state = health.state if health else "unknown"
        width, start = max(20, self.size.width), "\n   " if wired else "\n  "
        text = Text(no_wrap=True, overflow="crop")
        text.append("─" if wired else "", p[STATE_COLOUR[state]] if state in ("degraded", "down") else p["edge"])
        text.append(f"{STATE_MARK[state]} ", p[STATE_COLOUR[state]]).append(engine.label(name), f"bold {p['text']}")
        text.append(f"  {STATE_WORD[state].lower()}", p[STATE_COLOUR[state]])
        facts = " · ".join(self.facts(name, reading) if detail else ())
        room = width - text.cell_len - 3
        while facts and len(facts) > room:
            facts = facts.partition(" · ")[2]  # the version goes first, then the servers
        if facts:
            text.append(f" {'─' * (room - len(facts))} ", p["line"]).append(facts, p["dim"])
        elif room > 0:
            text.append(f" {'─' * (room + 1)}", p["line"])
        for line in troubles(health, width):
            text.append(start + line, p[STATE_COLOUR[state]])
        if detail and name == "server":
            self.gauges(text, start, reading.get("host") or {}, width, p)
        elif detail and name in (reading.get("bots") or {}):
            self.measures(text, start, name, reading, history, width, p, tall, every)
        self.update(text)

    @staticmethod
    def facts(name, reading):
        bot = (reading.get("bots") or {}).get(name)
        if name == "music" and reading.get("music"):
            return ["answering on its port" if reading["music"].get("answers") else "not answering"]
        if not bot:
            return []
        servers = bot.get("servers")
        facts = [bot.get("version"), f"{servers} server{'' if servers == 1 else 's'}" if servers is not None else None,
                 f"up {engine.length(bot['running_for'])}" if bot.get("running_for") else None]
        return [str(fact) for fact in facts if fact]

    @staticmethod
    def gauges(text, start, host, width, p):
        for title, total, free in (("memory", "memory_total", "memory_free"), ("disk", "disk_total", "disk_free")):
            if host.get(total) and host.get(free) is not None:
                used = 1 - host[free] / host[total]
                wide = width >= 46
                full, empty = graphs.bar(used, max(6, width - (36 if wide else 31)))
                text.append(f"{start}{title:<9}", p["dim"]).append(f"{used:>7.0%}  ", p["text"])
                text.append(full, p["warn"] if used > 0.9 else p["accent"]).append(empty, p["line"])
                text.append(f"  {engine.size(host[free]):>7}{' free' if wide else ''}", p["dim"])

    @staticmethod
    def measures(text, start, name, reading, history, width, p, tall, every):
        bot = reading["bots"][name]
        if bot.get("service") != "active":
            return  # a stopped bot's last numbers are history, not how it is now
        ranged = width >= 56
        across = max(6, width - 22 - (14 if ranged else 0))
        end = reading["at"]
        begin = max(end - WINDOW, min([r["at"] for r in history] or [end - 600], default=end), end - WINDOW)
        begin = min(begin, end - 600)
        for title, key in (("latency", "latency"), ("memory", "memory"), ("database", "db_ms")):
            now = bot.get(key)
            if now is None:
                continue
            points = [(r["at"], (r["bots"].get(name) or {}).get(key) if r.get("reached") else None) for r in history if r["at"] >= begin]
            seen = [value for _, value in points if value is not None] or [now]
            low, high = graphs.scale(key, seen)
            lines = graphs.trace(graphs.spread(points or [(end, now)], across * 2, begin, end, every * 3), across, tall, low, high)
            for row, line in enumerate(lines):
                middle = row == tall // 2
                text.append(f"{start}{title if middle else '':<9}", p["dim"]).append(f"{short(now, key) if middle else '':>7}  ", p["text"])
                for piece in line.replace(graphs.GAP, "\0·\0").split("\0"):
                    text.append(piece, p["line"] if piece == graphs.GAP else p["accent"])
                if ranged and middle:
                    least, most = short(min(seen), key), short(max(seen), key)
                    unit = least.split()[1]
                    text.append(f"  {least.split()[0] if most.endswith(unit) else least}–{most}", p["dim"])


class Timeline(Static):
    """One line for the last day while all is well. It opens to list events while there's something to say."""

    DEFAULT_CSS = "Timeline { height: 1; width: 1fr; }"
    KINDS = {"opened": ("■", "bad"), "changed": ("▲", "warn"), "closed": ("●", "ok")}

    def show(self, store, p, most, calm):
        now, width = time.time(), max(20, self.size.width)
        incidents, events = store.incidents(60), store.events(40)
        still = {row["id"] for row in incidents if row["closed"] is None}
        fresh = [e for e in events if now - e["at"] < FRESH or e["incident"] in still][:max(0, most - 1)]
        text = Text(no_wrap=True, overflow="crop")
        last = incidents[0] if incidents else None
        if still:
            words = f"{len(still)} open"
        elif last:
            words = f"last trouble {engine.length(now - last['closed'])} ago"
        else:
            words = "a clean record"
        full = width >= 60
        text.append("Timeline", f"bold {p['accent']}").append("  24 h ago " if full else " ", p["dim"])
        self.tape(text, incidents, now, max(4, width - (25 if full else 11) - len(words)), p)
        text.append(" now  " if full else "  ", p["dim"]).append(words, p["bad"] if still else p["dim"])
        for event in fresh:
            mark, colour = self.KINDS.get(event["kind"], ("·", "dim"))
            line = Text(no_wrap=True).append(f"{clock(event['at']):<{13 if full else 7}}", p["dim"]).append(f"{mark} ", p[colour])
            if event["component"] and width >= 48:
                line.append(f"{engine.label(event['component']):<16}", p["text"])
            line.append(event["words"], p["text"] if event["incident"] in still else p["dim"])
            line.truncate(width, overflow="ellipsis")
            text.append("\n").append_text(line)
        self.update(text)
        self.stretch(1 + len(fresh), calm)

    @staticmethod
    def tape(text, incidents, now, width, p):
        """The day as a line, with each incident where and as long as it was."""
        cells = [("─", "line")] * width
        for row in reversed(incidents):
            end = row["closed"] or now
            if end > now - DAY:
                first, last = (min(width - 1, max(0, int((1 - (now - at) / DAY) * width))) for at in (row["opened"], end))
                colour = STATE_COLOUR[row["state"]] if row["state"] != "unknown" else "off"
                for i in range(first, last + 1):
                    cells[i] = ("━", colour)
        for letter, colour in cells:
            text.append(letter, p[colour])

    def stretch(self, rows, calm):
        if rows == getattr(self, "rows", None):
            return
        first, self.rows = not hasattr(self, "rows"), rows
        if calm or first:
            self.styles.height = rows
        else:
            self.styles.animate("height", value=float(rows), duration=0.45, easing="out_cubic")


class Readouts(VerticalScroll):
    """The column of readouts. How tall its graphs can be depends on its own height."""

    def on_resize(self, event):
        if event.size.height != getattr(self, "high", None):
            self.high = event.size.height
            self.call_after_refresh(self.parent.parent.update)


class OverviewView(View):
    DEFAULT_CSS = """
    OverviewView { padding: 0; }
    OverviewView #floor { width: 100%; height: 1fr; }
    OverviewView #stage { width: 5fr; height: 1fr; }
    OverviewView #readouts { width: 6fr; height: 1fr; padding: 0 2 0 0; scrollbar-size-vertical: 1; }
    OverviewView Timeline { margin: 1 2 0 2; }
    OverviewView.stacked #floor { layout: vertical; }
    OverviewView.stacked #stage { width: 1fr; height: 42%; }
    OverviewView.stacked #readouts { width: 1fr; padding: 1 1 0 1; }
    OverviewView.bare #stage { display: none; }
    OverviewView.bare #readouts { padding: 0 1; }
    """

    def compose(self):
        with Horizontal(id="floor"):
            yield Stage(self.headings, self.app.motion, id="stage")
            with Readouts(id="readouts", can_focus=False):
                for name in ("server", *self.app.bots, "music"):
                    yield Readout(id=f"part-{name}")
        yield Timeline(id="timeline")

    def on_resize(self, event):
        width, height = event.size
        self.set_class(width < 76, "stacked")
        self.set_class(width < 40 or (width < 76 and height < 26) or height < 9, "bare")
        self.call_after_refresh(self.update)

    def whole(self):
        """False while closing, when parts are removed one at a time but a last frame can still be due."""
        return self.is_attached and all(self.query(f"#{name}") for name in ("stage", "readouts", "timeline", *(
            f"part-{part}" for part in ("server", *self.app.bots, "music"))))

    def update(self):
        if not self.whole():
            return
        watcher, stage = self.app.watcher, self.query_one(Stage)
        reading, health, p = watcher.reading, watcher.health, self.p
        stage.words = self.sentence()
        if reading is None or not self.size.width:
            return
        names = [name for name in ("server", *self.app.bots, "music") if name in health or name in self.app.checks]
        wired = not self.has_class("stacked") and not self.has_class("bare")
        detail, column = self.me.can(accounts.SEE_HEALTH), self.query_one("#readouts")
        tall, gap, top = self.fit(names, column.size, detail, wired)
        history = self.app.history(WINDOW)
        for i, name in enumerate(("server", *self.app.bots, "music")):
            readout = self.query_one(f"#part-{name}", Readout)
            readout.display = name in names
            readout.styles.margin = (top if i == 0 else gap, 0, 0, 0)
            readout.show(name, health.get(name), reading, history, p, detail=detail, tall=tall, wired=wired, every=watcher.every)
        self.query_one(Timeline).show(self.app.store, p, max(3, self.size.height // 4), self.app.motion != "full")
        stage.names = names if wired else []
        if stage.motion != "full":
            self.call_after_refresh(stage.tick)

    def fit(self, names, size, detail, wired):
        """How tall the graphs, the gaps and the space above can be, so a big window is used and a small one isn't cramped."""
        health, room = self.app.watcher.health, size.height
        bots = sum(name in self.app.bots and name in health and health[name].state != "down" for name in names)
        lines = len(names) + sum(len(troubles(health.get(n), size.width)) for n in names) + (2 if detail and "server" in health else 0)
        spaces = max(1, len(names) - 1)
        for tall, gap in ((3, 2), (3, 1), (2, 2), (2, 1), (1, 2), (1, 1), (1, 0)):
            need = lines + (bots * 3 * tall if detail else 0) + spaces * gap
            if need <= room:
                return tall, gap, min((room - need) // 2, 8) if wired else 0
        return 1, 1 if room > 12 else 0, 0

    def headings(self, names):
        """The row each part's heading is on now, seen from the stage, with its state."""
        if not self.whole():
            return []
        stage, health = self.query_one(Stage).region, self.app.watcher.health
        rows = [(self.query_one(f"#part-{name}").region.y, health[name].state if name in health else "unknown") for name in names]
        return [(y - stage.y, state) for y, state in rows if stage.y <= y < stage.bottom]

    def sentence(self):
        """What the mood is about, in a sentence."""
        health, mood = self.app.watcher.health, self.app.mood
        if mood == "waiting":
            return "Waiting for the first reading."
        if mood == "healthy":
            return f"Watching {self.app.source.label}. Nothing needs you."
        if mood == "recovering":
            return "A repair is running." if self.app.repairing else "It's working again. Checking that it lasts."
        if mood == "disconnected":
            server = health.get("server")
            words = server.words().removeprefix("No signal: ") if server and server.state == "unknown" else "readings have stopped arriving"
            return words[:1].upper() + words[1:] + "."
        worst = [name for name, h in health.items() if h.state == engine.overall(health)]
        first = f"{engine.label(worst[0])}: {health[worst[0]].words()[:1].lower()}{health[worst[0]].words()[1:]}"
        return first + (f", and {len(worst) - 1} more." if len(worst) > 1 else ".")
