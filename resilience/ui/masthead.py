"""The line across the top: whose app this is, the ways around it, and how everything is."""

import time

from rich.text import Text
from textual.binding import Binding
from textual.message import Message
from textual.widget import Widget

from .. import engine
from .themes import MOOD_COLOUR, MOOD_MARK, MOOD_WORD


class Masthead(Widget, can_focus=True):
    """Everything fits on one line in a wide window. A narrower one puts the menu on a second line, and shortens it."""

    DEFAULT_CSS = "Masthead { height: 3; width: 1fr; background: $background; padding: 0 2; }"
    BINDINGS = [Binding("left", "step(-1)", "Back", show=False), Binding("right", "step(1)", "Next", show=False)]

    class Chosen(Message):
        def __init__(self, key):
            super().__init__()
            self.key = key

    def __init__(self, places, **kwargs):
        super().__init__(**kwargs)
        self.places, self.current, self.spots = places, places[0][0], []

    def on_resize(self):
        self.styles.height = self.rows()
        self.styles.padding = (0, self.edge)

    def on_focus(self):
        self.refresh()

    def on_blur(self):
        self.refresh()

    @property
    def room(self):
        return max(1, self.app.size.width - 2 * self.edge)

    @property
    def edge(self):
        return 2 if self.app.size.width >= 84 else 1  # the same as the views under it

    def rows(self):
        return (1 if self.on_one_line() else 2) + (0 if self.app.size.height < 22 else 1)

    def on_one_line(self):
        return self.room >= 24 + self.menu(3)[0].cell_len + 60

    def menu(self, gap):
        """The menu with `gap` spaces between places, as (text, [(first column, last column, key)]). No gap leaves out most names."""
        p, text, spots = self.app.palette, Text(no_wrap=True), []
        for number, (key, name) in enumerate(self.places, 1):
            here = key == self.current
            if text.cell_len:
                text.append(" " * (gap or 2))
            first = text.cell_len
            text.append(str(number), p["accent"] if here else p["dim"])
            if gap or here:
                text.append(" " + name, f"bold {p['accent']}" + (" underline" if self.has_focus and self.size.height < 3 else "") if here else p["dim"])
            spots.append((first, text.cell_len, key))
        return text, spots

    def status(self, room):
        """How everything is, then as much of the rest as there is space for."""
        p, watcher, mood = self.app.palette, self.app.watcher, self.app.mood
        text = Text(no_wrap=True).append(f"{MOOD_MARK[mood]} {MOOD_WORD[mood]}", f"bold {p[MOOD_COLOUR[mood]]}")
        extras = [(self.screen.me.name, "dim"), (time.strftime("%H:%M"), "dim")]
        if watcher.reading:
            age = max(0, time.time() - watcher.reading["at"])
            extras.insert(0, (f"read {engine.length(age)} ago", "bad" if age > watcher.every * 3 + 45 else "dim"))
        while extras and text.cell_len + sum(len(words) + 3 for words, _ in extras) > room:
            extras.pop(1 if len(extras) > 1 else 0)
        for words, colour in extras:
            text.append(" · ", p["edge"]).append(words, p[colour])
        return text

    def render(self):
        p, room, one = self.app.palette, self.room, self.on_one_line()
        rows = self.rows()
        if self.size.height and rows != self.size.height:
            self.call_after_refresh(self.on_resize)
        brand = Text("RESILIENCE", f"bold {p['text']}") if room < 60 else Text().append("ACTUALIC ", p["dim"]).append("RESILIENCE", f"bold {p['text']}")
        menu, spots = next(((menu, spots) for menu, spots in map(self.menu, (3, 2, 1)) if one or menu.cell_len <= room), None) or self.menu(0)
        lead = brand.cell_len + 5 if one else 0
        self.spots = [(0 if one else 1, first + lead, last + lead, key) for first, last, key in spots]
        top = brand
        if one:
            top.append("     ").append_text(menu)
        status = self.status(room - top.cell_len - 3)
        top.append(" " * max(1, room - top.cell_len - status.cell_len)).append_text(status)
        lines = [top] if one else [top, menu]
        if rows > len(lines):
            _, first, last, _ = next(spot for spot in self.spots if spot[3] == self.current)
            rest = p["edge"] if self.has_focus else p["line"]
            lines.append(Text("─" * first, rest).append("━" * (last - first), p["accent"]).append("─" * (room - last), rest))
        for line in lines:
            line.truncate(room)
        return Text("\n").join(lines)

    def on_click(self, event):
        x, y = event.x - self.edge, event.y
        for row, first, last, key in self.spots:
            # The rule under the menu counts too, so the target is easier to hit.
            if y in (row, row + 1) and first - 1 <= x <= last:
                self.post_message(self.Chosen(key))

    def action_step(self, by):
        keys = [key for key, _ in self.places]
        self.post_message(self.Chosen(keys[(keys.index(self.current) + by) % len(keys)]))
