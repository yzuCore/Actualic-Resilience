"""The Resilience app: the boot, the sign-in, then the control room."""

from collections import deque
from functools import partial
import time

from textual.app import App, ComposeResult, SystemCommand
from textual.binding import Binding
from textual.screen import Screen
from textual.widgets import ContentSwitcher, Footer

from .. import accounts, engine
from ..store import Store
from ..watcher import EVERY, Busy, Lock, Watcher
from .masthead import Masthead
from .overview import OverviewView
from .start import BootScreen, SignInScreen
from .themes import PALETTES, theme
from .views import AccountsView, DiagnosticsView, IncidentsView, RecoveryView, SettingsView, SetupView

DEFAULTS = {"theme": "dark", "motion": "full", "film": True, "every": EVERY, "bell": True}
VIEWS = (
    ("overview", "Overview", accounts.SEE_STATUS, OverviewView),
    ("incidents", "Incidents", accounts.SEE_STATUS, IncidentsView),
    ("diagnostics", "Diagnostics", accounts.SEE_HEALTH, DiagnosticsView),
    ("recovery", "Recovery", accounts.RECOVER, RecoveryView),
    ("setup", "Setup", accounts.SETUP, SetupView),
    ("accounts", "Accounts", accounts.ACCOUNTS, AccountsView),
    ("settings", "Settings", accounts.SEE_STATUS, SettingsView),
)


class MainScreen(Screen):
    BINDINGS = [*(Binding(str(i), f"view({i - 1})", name, show=False) for i, (_, name, _, _) in enumerate(VIEWS, 1)),
                Binding("escape", "menu", "Menu"), Binding("r", "refresh", "Read now"), Binding("f1", "help", "Keys"), Binding("ctrl+k", "app.command_palette", "Commands"),
                Binding("ctrl+l", "sign_out", "Sign out"), Binding("ctrl+q", "app.quit", "Quit")]
    DEFAULT_CSS = """
    MainScreen { background: $background; }
    MainScreen ContentSwitcher { width: 1fr; height: 1fr; margin-top: 1; }
    MainScreen.short ContentSwitcher { margin-top: 0; }
    MainScreen.tight View { padding: 0 1; }
    MainScreen.tight OverviewView { padding: 0; }
    MainScreen.tight Timeline { margin: 1 1 0 1; }
    MainScreen.low .aside, MainScreen.narrow .aside { display: none; }
    MainScreen.narrow .split { layout: vertical; }
    MainScreen.medium RecoveryView .buttons { layout: grid; grid-size: 2; grid-rows: 1; grid-gutter: 0 1; height: auto; }
    MainScreen.medium RecoveryView Button { padding: 0 1; }
    MainScreen.tiny .buttons, MainScreen.tiny RecoveryView .buttons { layout: vertical; height: auto; }
    MainScreen.narrow .split > * { width: 1fr; }
    MainScreen.narrow .beside { margin-left: 0; margin-top: 1; }
    MainScreen.narrow IncidentsView #lists, MainScreen.narrow AccountsView #lists { width: 1fr; height: 1fr; }
    MainScreen.narrow IncidentsView #side { width: 1fr; height: 2fr; }
    MainScreen.narrow AccountsView #side { width: 1fr; height: 3fr; }
    MainScreen.narrow RecoveryView #lists { width: 1fr; height: auto; }
    MainScreen.narrow RecoveryView #side { width: 1fr; height: 1fr; }
    MainScreen.narrow DiagnosticsView .split > * { width: 1fr; min-width: 0; }
    MainScreen.narrow DiagnosticsView #map { min-width: 0; }
    MainScreen.narrow SetupView #card, MainScreen.narrow SettingsView #page { width: 1fr; }
    MainScreen Footer { background: $background; padding: 0 1; }
    MainScreen Footer FooterKey { background: $background; }
    """

    def __init__(self, account):
        super().__init__()
        self.me = account
        self.mine = [view for view in VIEWS if account.can(view[2])]

    def compose(self) -> ComposeResult:
        yield Masthead([(key, name) for key, name, _, _ in self.mine], id="nav")
        with ContentSwitcher(initial="overview", id="views"):
            for key, _, _, view in self.mine:
                yield view(id=key)
        yield Footer(show_command_palette=False)

    def on_mount(self):
        self.set_interval(1, self.query_one(Masthead).refresh)
        self.update()

    def on_resize(self, event):
        self.set_class(event.size.width < 128, "medium")
        self.set_class(event.size.width < 84, "tight")
        self.set_class(event.size.width < 76, "narrow")
        self.set_class(event.size.width < 56, "tiny")
        self.set_class(event.size.height < 22, "short")
        self.set_class(event.size.height < 32, "low")

    def update(self):
        """New readings: only the view on screen redraws, and the others catch up when they're opened."""
        self.query_one(Masthead).refresh()
        here = self.query_one(ContentSwitcher).visible_content
        if here is not None:
            here.update()

    def action_view(self, index):
        if index < len(self.mine):
            self.open(self.mine[index][0])

    def open(self, key):
        switcher = self.query_one(ContentSwitcher)
        if key not in {view[0] for view in self.mine}:
            return
        switcher.current = key
        self.query_one(Masthead).current = key
        switcher.visible_content.update()
        switcher.visible_content.arrive()

    def on_masthead_chosen(self, event):
        self.open(event.key)

    def action_menu(self):
        """Out of any text field and back to the menu, where the number keys work again."""
        self.query_one("#nav").focus()

    def action_refresh(self):
        if self.app.watcher:
            self.app.watcher.now()
            self.notify("Taking a reading now.")

    def action_sign_out(self):
        self.app.sign_out()

    def action_help(self):
        self.notify("1 to 7 open each part · Escape leaves a text field, then Left and Right move along the top · r reads now · "
                    "Ctrl+K finds any command · Tab moves between fields · Ctrl+L signs out · Ctrl+Q quits", title="Keys", timeout=12)


class ResilienceApp(App):
    TITLE = "Actualic Resilience"
    COMMAND_PALETTE_BINDING = "ctrl+k"
    CSS = """
    Toast { background: $panel; color: $ink; }
    Button, Button.-active { height: 1; min-width: 0; padding: 0 2; border: none; background: $panel; color: $ink; text-style: none; }
    Button:hover { border: none; background: $line; color: $ink; }
    Button:focus { border: none; background: $accent; color: $background; text-style: bold; }
    Button.-primary { border: none; background: $panel; color: $accent; text-style: bold; }
    Button.-primary:hover, Button.-primary:focus { border: none; background: $accent; color: $background; }
    Button:disabled { color: $dim; background: $background; }
    Input { height: 1; padding: 0 1; border: none; background: $panel; color: $ink; }
    Input:focus { border: none; background: $line; }
    SelectCurrent { height: 1; padding: 0 1; border: none; background: $panel; color: $ink; }
    Select:focus > SelectCurrent { border: none; background: $line; }
    Select > SelectOverlay { border: none; background: $panel; padding: 0; }
    Checkbox { max-width: 100%; border: none; padding: 0; background: $background; color: $ink; }
    Checkbox:focus { border: none; background: $background; }
    Checkbox:focus > .toggle--label { background: $line; color: $ink; }
    """

    def __init__(self, source, store=None, *, root=None, tools=None, bots=None, remote=None, calm=None, film=None, every=None):
        super().__init__()
        self.store = store or Store()
        self.source, self.root, self.tools, self.remote = source, root, tools, remote
        self.accounts = accounts.Accounts(self.store)
        self.account = None
        self.settings = {**DEFAULTS, **self.store.settings()}
        if calm:
            self.settings["motion"] = "calm"
        if film is not None:
            self.settings["film"] = film
        if every:
            self.settings["every"] = every
        names = tuple(bots or getattr(source, "bots", None) or ("production", "beta"))
        has_music = getattr(source, "music", True) is not None
        self.checks = ("database", "watcher", "server", *names, *(("music",) if has_music else ()), "history", "accounts")
        self.bots = names
        self.recent = deque(maxlen=400)  # readings since the app opened; a simulation's are kept nowhere else
        self.repairing, self.mood_known = False, (0.0, "waiting", None)
        self.lock = Lock(self.store.path.parent)
        self.watcher = Watcher(self.store, source, every=self.settings["every"], limits=self.settings.get("limits"),
                               on_reading=self.reading_taken, on_change=self.incident_changed)
        self.watching = False
        for key in PALETTES:
            self.register_theme(theme(key))
        self.theme = f"resilience-{self.settings['theme']}"

    @property
    def palette(self):
        return PALETTES[self.settings["theme"]]

    @property
    def motion(self):
        return self.settings["motion"]

    @property
    def mood(self):
        """How everything is doing, for every part of the app that shows it. Worked out twice a second at most."""
        at, known, about = self.mood_known
        if time.monotonic() - at > 0.5 or about != (id(self.watcher.reading), self.repairing):
            known = self.work_out_mood()
            self.mood_known = time.monotonic(), known, (id(self.watcher.reading), self.repairing)
        return known

    def work_out_mood(self):
        watcher = self.watcher
        rows = self.store.incidents(20) if watcher.health else []
        closed = [row["closed"] for row in rows if row["closed"]]
        late = watcher.reading is not None and time.time() - watcher.reading["at"] > watcher.every * 3 + 45
        return engine.mood(watcher.health, [row for row in rows if row["closed"] is None and row["origin"] == "here"],
                           time.time() - max(closed) if closed else None, self.repairing, late)

    def history(self, seconds):
        """Readings from the last `seconds`, for graphs."""
        since = time.time() - seconds
        kept = [] if self.watcher.reading and self.watcher.reading.get("simulated") else self.store.readings(since, most=360)
        return kept or [reading for reading in list(self.recent) if reading["at"] >= since]

    # The way in ----------------------------------------------------------------------------------

    def on_mount(self):
        if self.settings["film"]:
            self.push_screen(BootScreen(calm=self.motion != "full"), lambda _: self.ask_who())
        else:
            self.run_worker(self.quiet_start, thread=True, exit_on_error=False)
            self.ask_who()

    def quiet_start(self):
        try:
            self.begin_watching()
        except Busy:
            pass

    def ask_who(self):
        self.push_screen(SignInScreen(), self.signed_in)

    def signed_in(self, account):
        self.account = account
        if self.remote:
            self.run_worker(partial(self.fetch_remote), thread=True, exit_on_error=False)
        self.push_screen(MainScreen(account))

    def sign_out(self):
        self.store.audit(self.account.name, "signed out")
        self.account = None
        while len(self.screen_stack) > 1:
            self.pop_screen()
        self.ask_who()

    def sign_in_again(self):
        """Change the password, on the same card that asked for the old one."""
        self.push_screen(SignInScreen(renew=self.account), lambda account: setattr(self, "account", account or self.account))

    # The watch -----------------------------------------------------------------------------------

    def begin_watching(self):
        """Start the watcher. Raises Busy when another window already runs it, and then only reads."""
        if self.watching:
            return
        try:
            self.lock.take()
        except Busy:
            # This window still shows live readings, and leaves the history to the one that holds the lock.
            self.watcher.tracker = Watching(self.store)
            self.watching = True
            self.watcher.start()
            raise
        self.watching = True
        self.watcher.start()

    def reading_taken(self, reading, health):
        self.recent.append(reading)
        if self.is_running:
            self.call_later(self.refresh_main)

    def refresh_main(self):
        if isinstance(self.screen, MainScreen):
            self.screen.update()

    def incident_changed(self, what, known):
        if not self.is_running:
            return
        found = self.store.incident(known)
        if found:
            self.call_later(self.tell, what, found)

    def tell(self, what, found):
        if self.account is None:
            return
        name = engine.label(found["component"])
        if what == "closed":
            self.notify("Back to normal.", title=name)
        else:
            self.notify(found["title"], title=name, severity="error" if found["state"] == "down" else "warning", timeout=12)
            if what == "opened" and self.settings["bell"]:
                self.bell()

    def fetch_remote(self):
        """Bring in what the watcher on the server saw while this computer was off."""
        try:
            new = self.remote.sync(self.store)
        except Exception as error:
            self.call_from_thread(self.notify, f"Couldn't read the server's own watcher ({type(error).__name__}).", severity="warning")
            return
        if new:
            self.call_from_thread(self.notify, f"{new} incident{'' if new == 1 else 's'} from the server's watcher added.")

    # Settings ------------------------------------------------------------------------------------

    def change_settings(self, **changes):
        self.settings = {**self.settings, **changes}
        self.store.save_settings(self.settings, self.account.name if self.account else "owner")
        self.apply_settings()

    def apply_settings(self):
        self.theme = f"resilience-{self.settings['theme']}"
        self.watcher.every = self.settings["every"]
        self.watcher.limits.update(self.settings.get("limits") or {})
        from .picture import EyeView

        for screen in self.screen_stack:
            for eye in screen.query(EyeView):
                eye.set_motion(self.motion)
        self.refresh_main()

    def get_system_commands(self, screen):
        if isinstance(screen, MainScreen):
            for i, (_, name, _, _) in enumerate(screen.mine):
                yield SystemCommand(f"Open {name}", f"Key {i + 1}", partial(screen.action_view, i))
            yield SystemCommand("Read now", "Take a reading straight away", screen.action_refresh)
            yield SystemCommand("Sign out", "Lock the app", screen.action_sign_out)
        for key, palette in PALETTES.items():
            yield SystemCommand(f"Theme: {palette['name']}", "Change the colours", partial(self.change_settings, theme=key))
        yield SystemCommand("Quit", "Close Resilience", self.exit)

    def on_unmount(self):
        self.watcher.stop(wait=1)
        self.lock.release()


class Watching:
    """Stands in for the tracker in a second window, so one fault never makes two incidents."""

    def __init__(self, store):
        self.store = store

    def step(self, reading, health):
        return []
