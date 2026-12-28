"""The way in: the boot film over real checks, then the sign-in."""

from functools import partial
import os
import platform
import time

import textual
from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Center, Vertical, VerticalScroll
from textual.screen import Screen
from textual.widgets import Button, Input, Label, Static

from .. import __version__, engine
from ..accounts import Refused
from ..art.boot import HOLD, Boot
from ..watcher import Busy
from .picture import EyeView, Picture, cell_aspect
from .themes import STATE_MARK

CHECKS = ("database", "watcher", "server", "production", "beta", "music", "history", "accounts")
SMALLEST = (64, 20)  # below this the film is only a smear, so the checks are listed instead


def facts(app):
    """Readings for the first second, all taken from this computer."""
    lines = [f"actualic resilience {__version__}", f"python {platform.python_version()} on {platform.system().lower()} {platform.release()}",
             f"textual {textual.__version__}", f"process {os.getpid()}"]
    try:
        lines.append(f"database {app.store.path.stat().st_size / 1024:.0f} KB")
    except OSError:
        pass
    lines.append(f"watching {app.source.label}")
    return lines


def run_checks(app, report):
    """Do each check for real. `report(name, state, words)` is called as each one finishes."""

    def check(name, work):
        try:
            report(name, *work())
        except Exception as error:  # a check that breaks is a result too
            report(name, "bad", f"failed: {type(error).__name__}")

    def database():
        answer = app.store.rows("PRAGMA quick_check")
        sound = bool(answer) and next(iter(answer[0].values())) == "ok"
        return ("ok", "sound") if sound else ("bad", "damaged")

    def watcher():
        try:
            app.begin_watching()
        except Busy:
            return "ok", "already running"
        return "ok", f"every {app.watcher.every} seconds"

    def reading():
        if app.watcher.reading is None:
            app.watcher.once()
        return app.watcher.reading, app.watcher.health

    def part(name):
        found, health = reading()
        if name not in health:
            return "off", "can't see it" if not found["reached"] else "not set up"
        h = health[name]
        state = {"ok": "ok", "paused": "warn", "degraded": "warn", "unknown": "warn"}.get(h.state, "bad")
        if state == "ok" and name in found["bots"] and found["bots"][name].get("latency") is not None:
            return state, f"{found['bots'][name]['latency']:.0f} ms, {engine.size(found['bots'][name].get('memory') or 0)}"
        if state == "ok" and name == "server" and found["host"].get("disk_free"):
            return state, f"{engine.size(found['host']['disk_free'])} free"
        return state, h.words()

    def history():
        rows = app.store.incidents(200)
        still = sum(row["closed"] is None for row in rows)
        return ("warn", f"{still} open") if still else ("ok", f"{len(rows)} incidents kept" if rows else "a clean record")

    def accounts():
        count = len(app.accounts.everyone())
        return ("warn", "none yet") if not count else ("ok", f"{count} account{'' if count == 1 else 's'}")

    work = {"database": database, "watcher": watcher, "history": history, "accounts": accounts}
    for name in app.checks:
        check(name, work.get(name) or partial(part, name))


class BootScreen(Screen):
    """Plays the film. The eye can't finish looking until every check has answered."""

    DEFAULT_CSS = """
    BootScreen { background: #0b0a0f; }
    BootScreen #list { width: auto; height: auto; color: #d4cfe0; background: #0b0a0f; }
    BootScreen #still { height: 60%; }
    """

    def __init__(self, calm=False):
        super().__init__()
        self.calm = calm
        self.started = None
        self.done = False

    def compose(self) -> ComposeResult:
        self.small = self.app.size.width < SMALLEST[0] or self.app.size.height < SMALLEST[1]
        self.boot = Boot(self.app.checks, facts(self.app))
        if self.calm or self.small:
            if not self.small:
                yield Picture(id="still")
            with Center():
                yield Static(id="list")
        else:
            yield Picture(id="film")

    def on_mount(self):
        self.started = time.monotonic()
        self.run_worker(partial(run_checks, self.app, self.boot.report), thread=True, exit_on_error=False)
        self.set_interval(0.25 if self.calm or self.small else 1 / 24, self.tick)
        self.call_after_refresh(self.tick)

    def tick(self):
        if self.done:
            return
        t = time.monotonic() - self.started
        if self.calm or self.small:
            self.still(t)
            return
        film = self.query_one("#film", Picture)
        if not film.size.width or not film.size.height:
            return
        try:
            film.show(self.boot.frame(film.size.width, film.size.height, t, cell_aspect()))
        except Exception:  # the film must never keep anyone out
            self.leave()
            return
        if self.boot.finished(t):
            self.leave()

    def still(self, t):
        """The calm version: the finished logo, and each check as it answers. Nothing moves, shakes or flashes."""
        if not self.small:
            view = self.query_one("#still", Picture)
            if view.size.width and len(view.strips) != view.size.height:
                view.show(Boot([]).frame(view.size.width, view.size.height, HOLD + 0.62, cell_aspect()))
        words, colours = Text(), {"ok": "#6fd08c", "warn": "#e8a547", "bad": "#f4778a", "off": "#9990b0"}
        for name in self.app.checks:
            state, said = self.boot.results.get(name, ("off", "checking"))
            words.append(f"{STATE_MARK[state]} ", colours[state]).append(f"{name:<12}").append(said + "\n", colours[state])
        words.append("\nany key to carry on", "#9990b0")
        self.query_one("#list", Static).update(words)
        if t > 2.5 and self.boot.ready() or t > 30:
            self.leave()

    def leave(self):
        if not self.done:
            self.done = True
            self.dismiss()

    def on_key(self, event):
        event.stop()
        self.leave()

    def on_click(self):
        self.leave()


class SignInScreen(Screen):
    """Create the owner's account the first time, and sign in after that."""

    BINDINGS = [Binding("escape", "back", "Back"), Binding("f2", "toggle_code", "Use a recovery code"), Binding("ctrl+q", "app.quit", "Quit")]
    DEFAULT_CSS = """
    SignInScreen { layout: horizontal; background: $background; }
    SignInScreen EyeView { width: 1fr; height: 1fr; }
    SignInScreen #door { width: 58; height: 1fr; align: left middle; }
    SignInScreen #card { width: 1fr; height: auto; max-height: 100%; padding: 1 4 1 2; scrollbar-size-vertical: 1; }
    SignInScreen #brand { height: auto; margin-bottom: 1; }
    SignInScreen #form { height: auto; }
    SignInScreen Label { color: $dim; margin-top: 1; }
    SignInScreen #words { color: $ink; }
    SignInScreen #said { color: $error; margin-top: 1; min-height: 1; }
    SignInScreen #go { width: 100%; }
    SignInScreen.tall { layout: vertical; align: center top; }
    SignInScreen.tall #door { width: 100%; max-width: 64; height: auto; max-height: 60%; }
    SignInScreen.tall #card { padding: 0 3 1 3; }
    SignInScreen.small EyeView { display: none; }
    SignInScreen.small #door { width: 100%; height: 1fr; max-height: 100%; }
    SignInScreen #codes { color: $accent; margin: 1 0; text-align: center; text-style: bold; }
    """

    def __init__(self, renew=None):
        super().__init__()
        self.mode, self.account, self.busy, self.renew = "sign-in", renew, False, renew

    def compose(self) -> ComposeResult:
        yield EyeView(self.app.motion)
        with Vertical(id="door"), VerticalScroll(id="card", can_focus=False):
            yield Static(id="brand")
            yield Static(id="words")
            with Vertical(id="form"):
                yield Label("Name", id="name-label")
                yield Input(id="name", max_length=32)
                yield Label("Password", id="secret-label")
                yield Input(id="secret", password=True, max_length=256)
                yield Label("Password again", id="again-label")
                yield Input(id="again", password=True, max_length=256)
            yield Static(id="codes")
            yield Static(id="said")
            yield Button("Sign in", variant="primary", id="go")

    def on_resize(self, event):
        width, height = event.size
        self.set_class(width < 100 and height >= 34, "tall")
        self.set_class(width < 100 and height < 34, "small")

    def on_mount(self):
        self.set_mode("renew" if self.renew else "create" if self.app.accounts.empty() else "sign-in")

    def set_mode(self, mode):
        self.mode = mode
        title, words, button = {
            "create": ("owner setup", "Nobody owns this yet. Make the owner's account.\nIt guards the app; your files are only as safe as this computer.", "Create account"),
            "sign-in": ("sign in", "Sign in to carry on. F2 uses a recovery code.", "Sign in"),
            "code": ("recovery", "Enter your name and one recovery code. Each works once. F2 goes back.", "Use this code"),
            "renew": ("new password", "Choose a new password. Your old recovery codes stop working.", "Save password"),
            "codes": ("recovery codes", "Keep these somewhere safe. Each one lets you in once if you forget your password, and they won't be shown again.", "I've saved them"),
        }[mode]
        p = self.app.palette
        self.query_one("#brand", Static).update(Text("ACTUALIC\n", p["dim"]).append("R E S I L I E N C E\n", f"bold {p['text']}").append(title, p["accent"]))
        self.query_one("#words", Static).update(words)
        self.query_one("#go", Button).label = button
        self.query_one("#form").display = mode != "codes"
        self.query_one("#codes").display = mode == "codes"
        self.query_one("#name-label").display = self.query_one("#name").display = mode != "renew"
        self.query_one("#secret-label", Label).update("Recovery code" if mode == "code" else "Password")
        self.query_one("#secret", Input).password = mode != "code"
        for widget in ("#again", "#again-label"):
            self.query_one(widget).display = mode in ("create", "renew")
        self.query_one("#secret", Input).value = self.query_one("#again", Input).value = ""
        self.say("")
        if mode == "codes":
            self.query_one("#go").focus()
        else:
            self.query_one("#secret" if mode == "renew" or self.query_one("#name", Input).value else "#name").focus()

    def say(self, words):
        self.query_one("#said", Static).update(words)

    def action_back(self):
        if self.mode == "code":
            self.set_mode("sign-in")
        elif self.renew and self.mode == "renew":
            self.dismiss(self.renew)

    def action_toggle_code(self):
        if self.mode in ("sign-in", "code"):
            self.set_mode("code" if self.mode == "sign-in" else "sign-in")

    @on(Input.Submitted)
    def next_field(self, event):
        fields = [f for f in self.query(Input) if f.display and f.parent.display]
        here = fields.index(event.input)
        if here + 1 < len(fields):
            fields[here + 1].focus()
        else:
            self.go()

    @on(Button.Pressed, "#go")
    def go(self):
        if self.busy:
            return
        if self.mode == "codes":
            self.enter()
            return
        name, secret, again = (self.query_one(i, Input).value for i in ("#name", "#secret", "#again"))
        if self.mode in ("create", "renew") and secret != again:
            self.say("Those passwords don't match.")
            return
        self.busy = True
        self.say("")
        self.run_worker(partial(self.work, self.mode, name, secret), thread=True, exit_on_error=False)

    def work(self, mode, name, secret):
        """Hashing takes a moment on purpose, so it's done off the screen's thread."""
        accounts, then = self.app.accounts, None
        try:
            if mode == "create":
                self.account, codes = accounts.create(name, secret)
                then = partial(self.show_codes, codes)
            elif mode == "sign-in":
                self.account = accounts.sign_in(name, secret)
                then = self.enter
            elif mode == "code":
                self.account = accounts.use_code(name, secret)
                then = partial(self.set_mode, "renew")
            else:
                then = partial(self.show_codes, accounts.set_password(self.account, secret))
        except Refused as refused:
            then = partial(self.refuse, str(refused))
        except Exception as error:
            then = partial(self.refuse, f"That didn't work ({type(error).__name__}).")
        self.app.call_from_thread(self.settle, then)

    def settle(self, then):
        self.busy = False
        then()

    def refuse(self, words):
        eye = self.query_one(EyeView)
        eye.blink()
        self.say(words)

    def show_codes(self, codes):
        self.query_one("#codes", Static).update("\n".join("   ".join(codes[i:i + 2]) for i in range(0, len(codes), 2)))
        self.set_mode("codes")

    def enter(self):
        self.dismiss(self.account)
