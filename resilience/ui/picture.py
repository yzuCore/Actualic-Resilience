"""Widgets that show the drawn pictures: any frame, the living machine eye, and the stage that wires it to each part."""

from collections import deque
import os
import time

import numpy as np
from rich.color import Color
from rich.segment import Segment
from rich.style import Style
from textual.strip import Strip
from textual.widget import Widget

from ..art import machine_eye
from ..art.glyphs import Frame, noise, to_frame
from ..art.metal import bloom, ss
from .themes import MOOD_COLOUR, MOOD_WORD, STATE_COLOUR, VIEWPORT

# How the eye holds itself in each mood: (colour, shutter, how fast it lives, alarm).
MOODS = {
    "healthy": ((0.60, 0.42, 1.00), 0.84, 1.0, 0.0),
    "paused": ((0.50, 0.50, 0.95), 0.36, 0.45, 0.0),
    "waiting": ((0.52, 0.46, 0.72), 0.28, 0.6, 0.0),
    "degraded": ((1.00, 0.62, 0.20), 0.62, 1.2, 0.2),
    "critical": ((1.00, 0.20, 0.26), 0.46, 1.6, 0.9),
    "recovering": ((0.34, 0.86, 0.66), 0.70, 1.1, 0.0),
    "disconnected": ((0.48, 0.46, 0.58), 0.10, 0.5, 0.0),
}


def cell_aspect():
    """How much taller than wide a character is. Most terminal fonts are close to 2."""
    try:
        return min(2.6, max(1.5, float(os.environ.get("ACTUALIC_CELL_ASPECT", "2.0"))))
    except ValueError:
        return 2.0


def parts_of(colour):
    return np.array(Color.parse(colour).triplet, np.int64)


class Picture(Widget):
    """Shows a Frame. Runs of the same colour are joined, which is most of the work over SSH."""

    DEFAULT_CSS = "Picture { width: 1fr; height: 1fr; }"

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.strips, self.styles_made = [], {}

    @property
    def paper(self):
        """The colour the picture is drawn on, so it has no edge of its own."""
        return VIEWPORT

    def show(self, frame, drop=3, marks=()):
        """`marks` are single characters in exact colours, laid over the picture: (row, column, character, (r, g, b))."""
        paper = parts_of(self.paper)
        chars, rgb, behind = frame.chars, frame.rgb.astype(np.int64), None if frame.bg is None else frame.bg.astype(np.int64)
        if paper.sum() > 384:
            rgb, behind = self.ink(rgb, behind, paper)
        else:
            behind = paper if behind is None else np.minimum(255, paper + (behind >> 3 << 3))
        rgb = np.minimum(255, rgb >> drop << drop)
        keys = (rgb[..., 0] << 16) | (rgb[..., 1] << 8) | rgb[..., 2]
        height, width = keys.shape
        # A space shows only what's behind it, so it takes its neighbour's colour and the run carries on.
        last = np.where(chars == " ", 0, np.arange(width))
        np.maximum.accumulate(last, axis=1, out=last)
        keys = np.take_along_axis(keys, last, axis=1)
        behind = np.broadcast_to(behind, (height, width, 3))
        keys = keys | (behind[..., 0] << 40) | (behind[..., 1] << 32) | (behind[..., 2] << 24)
        if marks:
            chars, plain = chars.copy(), int(paper[0] << 40 | paper[1] << 32 | paper[2] << 24)
            for row, column, letter, colour in marks:
                if 0 <= row < height and 0 <= column < width:
                    chars[row, column] = letter
                    keys[row, column] = plain | int(colour[0]) << 16 | int(colour[1]) << 8 | int(colour[2])
        strips = []
        for y in range(height):
            row, text = keys[y], "".join(chars[y])
            cuts = [0, *(np.flatnonzero(row[1:] != row[:-1]) + 1).tolist(), width]
            strips.append(Strip([Segment(text[a:b], self.style_for(int(row[a]))) for a, b in zip(cuts, cuts[1:])], width))
        self.strips = strips
        self.refresh()

    @staticmethod
    def ink(rgb, behind, paper):
        """The same picture for a light page: what glowed is now printed in ink."""
        def print_on(colour, strength, depth):
            level = colour.max(-1, keepdims=True)
            hue = colour / np.maximum(level, 1)
            return (paper + (hue * depth - paper) * np.clip(level / 255 * strength, 0, 1)).astype(np.int64)

        return print_on(rgb, 1.15, 105), paper if behind is None else paper - (paper - print_on(behind, 0.55, 170) >> 2 << 2)

    def style_for(self, key):
        style = self.styles_made.get(key)
        if style is None:
            if len(self.styles_made) > 16384:
                self.styles_made.clear()
            front, back = key & 0xFFFFFF, key >> 24
            style = self.styles_made[key] = Style(color=Color.from_rgb(front >> 16, front >> 8 & 255, front & 255),
                                                  bgcolor=Color.from_rgb(back >> 16, back >> 8 & 255, back & 255))
        return style

    def render_line(self, y):
        width = self.size.width
        if y < len(self.strips) and self.strips[y].cell_length == width:
            return self.strips[y]
        return Strip.blank(width, Style(bgcolor=self.paper))


def field(mood, r, phi, t, still=False):
    """The light in the air around the eye, which moves differently in each mood. `r` is in eye widths from its centre."""
    away = np.exp(-np.clip(r - 1.45, 0, None) / 1.1) * (r > 1.45)
    if mood == "healthy":  # slow, even ripples going out
        return 0.17 * away * np.clip(np.sin(r * 7.0 - t * 1.1), 0, 1) ** 4
    if mood == "degraded":  # the ripples come out in broken arcs
        return 0.26 * away * np.clip(np.sin(r * 7.0 - t * 1.4), 0, 1) ** 4 * (np.sin(phi * 5 + 1.7 * np.sin(t * 0.6)) > -0.2)
    if mood == "critical":  # jagged, and closing in
        teeth = np.abs(((phi / np.pi * 11) % 2) - 1)
        return 0.40 * away * np.clip(np.sin(r * 9.0 + 2.6 * teeth + t * 2.2), 0, 1) ** 3
    if mood == "recovering":  # one bright ring after another, sweeping outwards
        front = 1.45 + (0.9 if still else (t * 0.75) % 2.6)
        return 0.75 * np.exp(-((r - front) / 0.10) ** 2) * np.exp(-(front - 1.45) / 1.3)
    if mood == "disconnected":  # nothing but static
        step = 0 if still else int(t * 9)
        return 0.34 * ss(0.80, 1.0, noise(r * 23 + step * 37.7, phi * 41 + step * 11.3)) * np.exp(-np.clip(r - 1.45, 0, None) / 2.4)
    return 0.05 * away


class EyeView(Picture):
    """The machine eye. What it does follows the mood of everything being watched."""

    DEFAULT_CSS = "EyeView { width: 1fr; height: 1fr; }"

    def __init__(self, motion="full", **kwargs):
        super().__init__(**kwargs)
        self.motion = motion
        self.tone = np.array(MOODS["waiting"][0], np.float32)
        self.shutter, self.gaze, self.aim, self.alarm = 0.05, [0.0, 0.0], (0.0, 0.0), 0.0
        self.t, self.looked, self.blinked = 0.0, 0.0, -9.0
        self.last, self.costs, self.fps, self.timer = time.monotonic(), deque(maxlen=24), 15, None
        self.rng = np.random.default_rng()

    @property
    def paper(self):
        return self.app.palette["bg"]

    @property
    def mood(self):
        return self.app.mood

    def on_mount(self):
        self.pace(15)
        self.call_after_refresh(self.tick)

    def on_resize(self):
        self.call_after_refresh(self.tick)

    def pace(self, fps):
        if self.timer:
            self.timer.stop()
        self.fps = fps
        self.timer = self.set_interval(1 / fps if self.motion == "full" else 2, self.tick)

    def set_motion(self, motion):
        self.motion = motion
        self.pace(self.fps)

    def look(self, x, y):
        self.aim, self.looked = (max(-1, min(1, x)), max(-1, min(1, y))), self.t

    def blink(self):
        self.blinked = self.t

    def trouble(self):
        """Where the part that's failing is, from -1 to 1 across and down, or None."""

    def glance(self):
        """Choose where to look next, the way each mood would."""
        since, trouble = self.t - self.looked, self.trouble()
        if self.mood in ("critical", "recovering") and trouble:
            if since > 0.4:
                self.look(*trouble)  # it doesn't take its eye off the fault
        elif self.mood == "degraded" and trouble:
            if since > 2.2:
                away = self.aim == trouble
                self.look(*((self.rng.uniform(-0.4, 0.4), self.rng.uniform(-0.3, 0.3)) if away else trouble))
                self.aim = self.aim if away else trouble
        elif self.mood in ("disconnected", "waiting"):
            if since > 1.6:
                self.look(-0.9 if self.aim[0] > 0 else 0.9, 0.0)  # searching from side to side
        elif since > 3.5:
            self.look(*(self.rng.uniform(-0.8, 0.8), self.rng.uniform(-0.5, 0.5)) if self.rng.random() < 0.6 else (0.0, 0.0))
            if self.rng.random() < 0.35:
                self.blink()

    def tick(self):
        if not self.size.width or not self.size.height or not self.is_on_screen:
            self.last = time.monotonic()
            return
        now = time.monotonic()
        step, self.last = min(0.25, now - self.last), now
        colour, open_to, speed, alarm = MOODS[self.mood]
        colour = np.array(colour, np.float32)
        if self.motion != "full":
            self.tone, self.shutter, self.gaze, self.alarm = colour, open_to, list(self.trouble() or (0.0, 0.0)), alarm
        else:
            self.t += step * speed
            k = 1 - np.exp(-step * 5)
            self.tone = self.tone + (colour - self.tone) * (k * 0.5)
            self.alarm += (alarm - self.alarm) * k * 0.5
            since = self.t - self.blinked
            shut = float(np.exp(-((since - 0.12) / 0.07) ** 2)) if since < 0.5 else 0.0
            if self.mood == "critical":
                open_to += 0.05 * np.sin(self.t * 3.4)  # the blades clench
            elif self.mood == "recovering":
                open_to += 0.10 * np.sin(self.t * 1.3)
            self.shutter += (open_to - self.shutter) * k * 0.6
            self.glance()
            self.gaze = [self.gaze[i] + (self.aim[i] - self.gaze[i]) * k for i in (0, 1)]
            open_to = self.shutter * (1 - shut)
        started = time.perf_counter()
        self.paint(open_to)
        self.costs.append(time.perf_counter() - started)
        if self.motion == "full" and len(self.costs) == self.costs.maxlen and sum(self.costs) / len(self.costs) > 0.6 / self.fps and self.fps > 5:
            self.costs.clear()
            self.pace(max(5, self.fps - 4))

    def paint(self, shutter):
        self.show(self.draw(shutter))

    def place(self):
        """(centre across, centre down, radius) of the eye, in characters."""
        width, height, aspect = self.size.width, self.size.height, cell_aspect()
        return width / 2, height / 2, min(0.33 * width, 0.335 * height * aspect)

    def draw(self, shutter):
        width, height, aspect = self.size.width, self.size.height, cell_aspect()
        across, down, radius = self.place()
        radius = max(radius, 1.0)
        x = ((np.arange(width * 2, dtype=np.float32) + 0.5) / 2 - across)[None]
        y = (((np.arange(height * 3, dtype=np.float32) + 0.5) / 3 - down) * aspect)[:, None]
        gaze = list(self.gaze)
        if self.motion == "full" and self.alarm > 0.5:
            gaze[0] += 0.05 * np.sin(self.t * 29)
        picture, _ = machine_eye.draw(x, y, radius, shutter=shutter, gaze=gaze, t=self.t, tone=self.tone, alarm=self.alarm, tunnel=0.25)
        air = field(self.mood, np.hypot(x, y) / radius, np.arctan2(y, x), self.t, self.motion != "full")
        picture = picture + self.tone * np.asarray(air, np.float32)[..., None]
        return self.lit(np.clip(bloom(picture, 0.5), 0, 1))

    @staticmethod
    def lit(image):
        """The picture as characters over a soft copy of its own light, so the metal is one surface and not a patchwork."""
        frame = to_frame(image)
        rows, columns = frame.chars.shape
        light = np.pad(image.reshape(rows, 3, columns, 2, 3).mean((1, 3)), ((1, 1), (1, 1), (0, 0)), mode="edge")
        soft = sum(light[1 + y:rows + 1 + y, 1 + x:columns + 1 + x] for y in (-1, 0, 1) for x in (-1, 0, 1)) / 9
        return Frame(frame.chars, frame.rgb, (np.clip(soft * 0.42, 0, 1) * 255).astype(np.uint8))

    def on_mouse_move(self, event):
        if self.size.width and self.size.height:
            across, down, _ = self.place()
            self.look((event.x - across) / max(across, 1), (event.y - down) / max(down, 1))

    def on_click(self):
        self.blink()


LEFT, RIGHT, UP, DOWN = 1, 2, 4, 8
JOINTS = {0: " ", LEFT: "─", RIGHT: "─", LEFT | RIGHT: "─", UP: "│", DOWN: "│", UP | DOWN: "│", RIGHT | DOWN: "┌", LEFT | DOWN: "┐", RIGHT | UP: "└",
          LEFT | UP: "┘", UP | DOWN | RIGHT: "├", UP | DOWN | LEFT: "┤", LEFT | RIGHT | DOWN: "┬", LEFT | RIGHT | UP: "┴", 15: "┼"}


class Stage(EyeView):
    """The eye on the overview, wired to the readings beside it. Each wire carries its part's state to the eye."""

    def __init__(self, headings, motion="full", **kwargs):
        """`headings(names)` says which row each part's heading is on: [(row, state)]."""
        super().__init__(motion, **kwargs)
        self.headings, self.names, self.parts = headings, [], []
        self.words = ""  # one sentence under the eye

    def tick(self):
        self.parts = self.headings(self.names)
        super().tick()

    def trouble(self):
        rows = [row for row, state in self.parts if state in ("down", "degraded", "unknown")]
        if not rows:
            return (0.9, 0.0) if self.mood in ("critical", "degraded", "recovering") and self.parts else None
        worst = [row for row, state in self.parts if state == "down"] or rows
        return 0.9, max(-0.9, min(0.9, (worst[0] - self.place()[1]) / max(1, self.size.height / 2)))

    def lines(self):
        """The mood in one word, and what it's about."""
        if self.size.height < 12:
            return []
        room, sentence, lines = max(10, self.size.width - (15 if self.names else 4)), self.words.split(), []
        while sentence and len(lines) < 2:
            line = sentence.pop(0)
            while sentence and len(line) + 1 + len(sentence[0]) <= room:
                line += " " + sentence.pop(0)
            lines.append(line)
        if sentence and lines:
            lines[-1] = lines[-1][:room - 1].rstrip() + "…"
        return [" ".join(MOOD_WORD[self.mood].upper()).replace("     ", "   "), *lines]

    def place(self):
        width, height, aspect = self.size.width, self.size.height, cell_aspect()
        words = len(self.lines())
        height, width = height - (words + 1 if words else 0), width - (11 if self.names else 0)
        return width / 2, height / 2, min((width - 2) / 2.9, height * aspect / 2.9)

    def paint(self, shutter):
        self.show(self.draw(shutter), marks=[*self.wires(), *self.caption()])

    def caption(self):
        p, lines = self.app.palette, self.lines()
        across, top = self.place()[0], self.size.height - len(lines)
        for i, line in enumerate(lines):
            colour = parts_of(p[MOOD_COLOUR[self.mood]] if i == 0 else p["text"])
            for x, letter in enumerate(line):
                yield top + i, round(across - len(line) / 2) + x, letter, colour

    def wires(self):
        if not self.parts or not self.size.width:
            return
        p, still = self.app.palette, self.motion != "full"
        across, down, radius = self.place()
        hub, trunk, end = int(down), self.size.width - 5, self.size.width - 1
        begin = min(trunk - 1, int(across + 1.43 * radius) + 1)
        joins, colours, glow = {}, {}, {}
        cut = self.mood == "disconnected"
        # The worst part is drawn last, so its colour wins where wires share the way to the eye.
        for order, (row, state) in enumerate(sorted(self.parts, key=lambda part: ("ok", "paused", "unknown", "degraded", "down").index(part[1]))):
            step = 1 if hub > row else -1
            path = [(row, x) for x in range(end, trunk, -1)] + [(y, trunk) for y in range(row, hub, step)] + [(hub, x) for x in range(trunk, begin - 1, -1)]
            for at, cell in enumerate(path):
                for other in (path[at - 1] if at else (row, end + 1), path[at + 1] if at + 1 < len(path) else (hub, begin - 1)):
                    joins[cell] = joins.get(cell, 0) | {(0, -1): LEFT, (0, 1): RIGHT, (-1, 0): UP, (1, 0): DOWN}[other[0] - cell[0], other[1] - cell[1]]
                colours[cell] = state
                if not still and not cut and state != "down":
                    pace, every = {"ok": (9, 34), "paused": (4, 40), "degraded": (5, 22)}.get(state, (4, 40))
                    if self.mood == "recovering":
                        pace, every = 16, 16
                    behind = (self.t * pace + order * 11 - at) % every
                    glow[cell] = max(glow.get(cell, 0.0), float(np.exp(-behind / 2.2)))
        paper, dark = parts_of(p["bg"]), parts_of(p["edge"])
        for (row, column), way in joins.items():
            state, light = colours[row, column], glow.get((row, column), 0.0)
            bright = parts_of(p["accent"] if state in ("ok", "paused") else p[STATE_COLOUR[state]])
            rest = dark if state in ("ok", "paused", "unknown") else bright
            quiet = paper + (rest - paper) * (0.75 if state in ("degraded", "down") else 0.6)
            letter = JOINTS[way]
            if (cut or state == "unknown") and letter in "─│":
                letter = "╌" if letter == "─" else "╎"
            if state == "down" and row != hub and column == trunk + 2 or state == "down" and row == hub and column == trunk + 2:
                letter = "╳"  # a broken wire
            yield row, column, letter, (quiet + (bright - quiet) * light).astype(int)
