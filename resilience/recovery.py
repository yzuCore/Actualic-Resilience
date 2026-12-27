"""Recovery tools: every change is previewed, confirmed by typing a word, done, then checked.

For the server this calls the same guarded management command the Control Centre uses, and for a self-hosted
bot it calls the bot's own command line. Resilience never changes a bot's files or databases itself.
"""

from contextlib import closing
from dataclasses import dataclass
import importlib.util
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import time

from . import engine, redact

QUIET = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}


class Failed(Exception):
    """A recovery step that didn't work. The words are safe to show."""


@dataclass(frozen=True)
class Tool:
    key: str
    title: str
    confirm: str  # the word to type first, or "" for a step that changes nothing people would notice
    preview: tuple
    expects: str = ""  # what must be true afterwards: "running", "stopped" or nothing


TOOLS = {
    "backup": Tool("backup", "Back up now", "", (
        "Makes a fresh copy of the bot's database, beside its other backups.", "The bot keeps running.")),
    "start": Tool("start", "Start", "START", (
        "Starts the bot's service.", "It's online again once it reaches Discord, usually within half a minute."), "running"),
    "restart": Tool("restart", "Restart", "RESTART", (
        "Stops the bot and starts it again. It's offline for a few seconds.", "Music stops, and games and polls on screen may need starting again."), "running"),
    "stop": Tool("stop", "Stop", "STOP", (
        "Stops the bot until someone starts it.", "Every server loses it, including its moderation and protection."), "stopped"),
    "rollback": Tool("rollback", "Roll back the release", "ROLLBACK", (
        "Puts back the release that was running before this one, then restarts.", "The database stays as it is now.",
        "Use this when problems began with a release."), "running"),
}

# What to try for each finding, gentlest first. The first two steps fix most of them.
REPAIRS = {
    "stopped": ("backup", "start"), "silent": ("backup", "restart"), "frozen": ("backup", "restart"),
    "disconnected": ("restart",), "loop": ("restart", "rollback"), "database": ("backup", "restart"),
    "errors": ("backup", "restart", "rollback"), "restarting": ("backup", "rollback"),
}


def repair_plan(health, available):
    """The tools worth trying for a part that's failing, in order."""
    plan = []
    for finding in health.findings:
        for key in REPAIRS.get(finding.key, ()):
            if key in available and key not in plan:
                plan.append(key)
    return [TOOLS[key] for key in plan]


class ServerTools:
    """Runs actions through the server's own management command."""

    KEYS = ("backup", "start", "restart", "stop", "rollback")
    REMOTE = {"production": "production", "beta": "development"}

    def __init__(self, options, command, run=subprocess.run):
        if not re.fullmatch(r"[\w./ -]+", command):
            raise ValueError("That isn't a management command.")
        self.options, self.command, self.call = options, command, run

    @classmethod
    def find(cls, root, options):
        """Use the operator's console settings, or return None when this isn't an operator's computer."""
        if not options:
            return None
        try:
            named = json.loads((Path(root) / "config" / "vps-console.local.json").read_text(encoding="utf-8-sig"))
            found = re.search(r'^COMMAND\s*=\s*"([^"\n]+)"', Path(named["entrypoint"]).read_text(encoding="utf-8-sig"), re.M)
            return cls(options, found[1]) if found else None
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def available(self, bot):
        return self.KEYS if bot in self.REMOTE else ()

    def run(self, bot, key):
        if key not in self.available(bot):
            raise Failed("That isn't available for this part.")
        try:
            # A release or a rollback must never be cut off half way, so changes have no time limit.
            done = self.call(["ssh", *self.options, f"sudo -n {self.command} {self.REMOTE[bot]} {key}"], input=b"", capture_output=True, **QUIET)
        except OSError:
            raise Failed("SSH isn't available on this computer.") from None
        words = redact.words(done.stdout.decode("utf-8", "replace")).strip()
        if done.returncode:
            raise Failed(words.splitlines()[-1] if words else "The server refused or the connection dropped. Check the bot before trying again.")
        return words


class FolderTools:
    """Runs a self-hosted bot's own commands."""

    KEYS = ("backup", "start", "restart", "stop")

    def __init__(self, folders, backups, run=subprocess.run):
        self.folders, self.backups, self.call = {name: Path(folder) for name, folder in folders.items()}, Path(backups), run

    def available(self, bot):
        return self.KEYS if bot in self.folders else ()

    def command(self, bot, action):
        folder = self.folders[bot]
        try:
            done = self.call([str(python_of(folder)), "-m", "management.cli", action], cwd=folder, capture_output=True, timeout=180, **QUIET)
        except (OSError, subprocess.TimeoutExpired) as error:
            raise Failed(f"The bot's own {action} command didn't finish ({type(error).__name__}).") from None
        words = redact.words(done.stdout.decode("utf-8", "replace")).strip()
        if done.returncode:
            raise Failed(words.splitlines()[-1] if words else f"The bot's own {action} command failed.")
        return words

    def run(self, bot, key):
        if key not in self.available(bot):
            raise Failed("That isn't available for this part.")
        if key == "backup":
            made = back_up(self.folders[bot], self.backups)
            return f"Saved and checked {made.name}."
        if key == "restart":
            said = self.command(bot, "stop")
            undo_unfinished(self.folders[bot])
            return "\n".join((said, self.command(bot, "start")))
        if key == "start":
            undo_unfinished(self.folders[bot])
        return self.command(bot, key)


def python_of(folder):
    """The Python a bot's folder uses: its own environment if it has one, or else this one."""
    for path in (folder / ".venv" / "Scripts" / "python.exe", folder / ".venv" / "bin" / "python"):
        if path.is_file():
            return path
    return Path(sys.executable)


# Actualic keeps runtime/actualic.sqlite3; older bots and other tools use .db or .sqlite.
SUFFIXES = (".sqlite3", ".sqlite", ".db")


def database_files(folder):
    """The SQLite databases directly inside a folder, leaving out -wal, -shm and half-restored files."""
    folder = Path(folder)
    if not folder.is_dir():
        return []
    return sorted(p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in SUFFIXES)


def databases(folder):
    return database_files(Path(folder) / "runtime")


def back_up(folder, into):
    """Copy a bot's databases while it runs, then open each copy and check it. Returns the new folder."""
    found = databases(folder)
    if not found:
        raise Failed("There's no database to back up yet.")
    name = time.strftime("%Y%m%d-%H%M%S")
    target, extra = Path(into) / name, 1
    while target.exists():
        extra += 1
        target = Path(into) / f"{name}-{extra}"
    target.mkdir(parents=True)
    if os.name != "nt":
        target.chmod(0o700)
    try:
        for path in found:
            with closing(sqlite3.connect(f"{path.absolute().as_uri()}?mode=ro", uri=True, timeout=10)) as source, \
                    closing(sqlite3.connect(target / path.name)) as copy:
                source.backup(copy, pages=256)
        check_backup(target)
    except (sqlite3.Error, OSError, Failed) as error:
        for path in target.iterdir():
            path.unlink()
        target.rmdir()
        raise Failed(f"The backup failed and was removed ({type(error).__name__}). The bot's own data wasn't touched.") from None
    return target


def check_backup(folder):
    """Open every database in a backup and check it. A backup nobody has opened is only a hope."""
    found = database_files(folder)
    if not found:
        raise Failed("That backup is empty.")
    tables = 0
    for path in found:
        try:
            with closing(sqlite3.connect(f"{path.absolute().as_uri()}?mode=ro", uri=True)) as db:
                if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise Failed(f"{path.name} is damaged.")
                tables += db.execute("SELECT COUNT(*) FROM sqlite_master WHERE type = 'table'").fetchone()[0]
        except sqlite3.DatabaseError:
            raise Failed(f"{path.name} isn't a working database.") from None
    return len(found), tables


def backups_in(folder):
    return sorted((p for p in Path(folder).glob("2*") if p.is_dir()), reverse=True) if Path(folder).is_dir() else []


# A restore moves the current files aside, puts the new ones in place, then removes the ones it moved. This note
# exists only in between, so a restore that was cut off, even by a power cut, can be put back exactly.
UNFINISHED, ASIDE, STAGED = "restore.unfinished", ".before-restore", ".restoring"
PARTS = ("", "-wal", "-shm")  # The old write-ahead log belongs to the old database and moves with it.


def undo_unfinished(folder):
    """Put back what a restore that was cut off had moved. Returns whether there was one. The bot must be stopped."""
    runtime = Path(folder) / "runtime"
    note = runtime / UNFINISHED
    try:
        existed = json.loads(note.read_text(encoding="utf-8"))
        if not isinstance(existed, dict) or any(Path(name).name != name or not name.lower().endswith(SUFFIXES) for name in existed):
            raise ValueError
    except FileNotFoundError:
        return False
    except (OSError, ValueError):
        raise Failed(f"An earlier restore didn't finish and its note can't be read. Its files are in {runtime}, ending {ASIDE}.") from None
    try:
        for name, was_there in existed.items():
            if not was_there:
                (runtime / name).unlink(missing_ok=True)
            for part in PARTS:
                if (runtime / (name + part + ASIDE)).exists():
                    os.replace(runtime / (name + part + ASIDE), runtime / (name + part))
        note.unlink()
    except OSError as error:
        raise Failed(f"A restore stopped half way and couldn't be undone yet ({type(error).__name__}). Leave the bot stopped, "
                     "close anything using its database, then try again.") from None
    return True


def write_note(path, value):
    with open(path, "w", encoding="utf-8") as note:
        json.dump(value, note)
        note.flush()
        os.fsync(note.fileno())


def restore(folder, backup, into, running):
    """Put a checked backup back: every database in it, or none. The bot must be stopped, and what's there now
    is backed up first."""
    if running:
        raise Failed("Stop the bot first. Restoring under a running bot would damage its database.")
    undo_unfinished(folder)
    check_backup(backup)
    before = back_up(folder, into) if databases(folder) else None
    runtime = Path(folder) / "runtime"
    runtime.mkdir(exist_ok=True)
    names = [path.name for path in database_files(backup)]

    def clear(ending):
        for name in names:
            for part in PARTS:
                (runtime / (name + part + ending if ending == ASIDE else name + ending + part)).unlink(missing_ok=True)

    try:
        clear(ASIDE)  # Left by a restore that finished but couldn't tidy up.
        clear(STAGED)
        for name in names:
            with closing(sqlite3.connect(Path(backup) / name)) as source, closing(sqlite3.connect(runtime / (name + STAGED))) as copy:
                source.backup(copy)
                if copy.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise Failed(f"The copy of {name} was damaged.")
        write_note(runtime / (UNFINISHED + ".new"), {name: (runtime / name).exists() for name in names})
        os.replace(runtime / (UNFINISHED + ".new"), runtime / UNFINISHED)
        for name in names:
            for part in PARTS:
                if (runtime / (name + part)).exists():
                    os.replace(runtime / (name + part), runtime / (name + part + ASIDE))
            os.replace(runtime / (name + STAGED), runtime / name)
        (runtime / UNFINISHED).unlink()  # From here on, the restore has happened.
    except (sqlite3.Error, OSError, Failed) as error:
        undo_unfinished(folder)
        try:
            clear(STAGED)
            (runtime / (UNFINISHED + ".new")).unlink(missing_ok=True)
        except OSError:
            pass  # Spare copies only. The next restore clears them.
        raise Failed(f"The restore didn't work, so the bot's databases are as they were ({type(error).__name__}).") from None
    try:
        clear(ASIDE)
    except OSError:
        pass  # They're also in the backup made above, and the next restore clears them.
    return before


def verify(watcher, bot, expects, timeout=90, pause=5, sleep=time.sleep, clock=time.monotonic):
    """Watch new readings until a step has worked. Returns (worked, words)."""
    if not expects:
        return True, "Done."
    end, health = clock() + timeout, None
    while clock() < end:
        watcher.once()
        health = watcher.health.get(bot)
        found = (watcher.reading.get("bots") or {}).get(bot) or {}
        if expects == "running" and found.get("service") == "active" and found.get("ready") and engine.beating(found):
            return True, "Checked: it's running and connected to Discord."
        if expects == "stopped" and found and found.get("service") not in ("active", "activating"):
            return True, "Checked: it has stopped."
        sleep(pause)
    return False, "It hasn't recovered yet: " + (health.words() if health else "no reading")


def drill(name, every=30, calm=3, broken=8, after=4):
    """Break a pretend server on purpose and report what Resilience would have done: [(seconds, kind, words)].

    It runs the real engine on pretend readings with a clock of its own, so it takes a moment, touches no bot
    and leaves nothing in the history.
    """
    from tempfile import TemporaryDirectory

    from .sources import SimulatedSource
    from .store import Store

    now = [1_700_000_000.0]
    source = SimulatedSource(clock=lambda: now[0])
    if name not in source.DRILLS:
        raise ValueError("There's no drill with that name.")
    steps = []
    if name in ("leak", "disk"):
        broken = 14
    with TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        store = Store(Path(folder) / "drill.db")
        try:
            tracker, began = engine.Tracker(store), None
            for i in range(calm + broken + after):
                if i == calm:
                    source.start(name)
                    began = now[0]
                    steps.append((0, "broken", source.DRILLS[name]))
                elif i == calm + broken:
                    source.start(None)
                    steps.append((round(now[0] - began), "mended", "The fault is taken away"))
                reading = source.read()
                store.add_reading(reading)
                for kind, known in tracker.step(reading, engine.assess(reading)):
                    found = store.incident(known)
                    words = f"{engine.label(found['component'])}: {found['title']}" if kind != "closed" else f"{engine.label(found['component'])}: back to normal"
                    steps.append((round(now[0] - (began or now[0])), kind, words))
                    if kind == "opened" and found["cause"]:
                        steps.append((round(now[0] - began), "cause", found["cause"]))
                now[0] += every
            kept = [store.incident(row["id"]) for row in store.incidents()]
            if kept:
                before = [r for r in kept[-1]["blackbox"] if r["at"] < kept[-1]["opened"]]
                steps.append((round(now[0] - began), "blackbox", f"{sum(len(k['blackbox']) for k in kept)} readings kept, {len(before)} from before the first incident"))
        finally:
            store.close()
    return steps
