"""The web panel. It listens on this computer only; on a server, reach it through an SSH tunnel.

It shows health and incidents, never messages, credentials or raw logs to people without the role for them.
Recovery tools are left out on purpose: nothing a browser can be tricked into sending can restart a bot.
"""

import asyncio
import contextlib
import hashlib
import hmac
import os
from pathlib import Path
import secrets
import time
from urllib.parse import urlencode, urlsplit

import aiohttp
from aiohttp import web

from .. import __version__, engine
from ..accounts import ACCOUNTS, ROLES, SEE_BLACKBOX, SEE_HEALTH, SEE_READINGS, SEE_STATUS, Accounts, Refused
from ..store import Store
from ..watcher import Busy, Lock, Watcher

STATIC = Path(__file__).with_name("static")
FILES = {"/": ("index.html", "text/html"), "/panel.js": ("panel.js", "text/javascript"), "/eye.js": ("eye.js", "text/javascript"),
         "/panel.css": ("panel.css", "text/css"), "/icon.png": ("icon.png", "image/png")}
PORT = 8790
SECRET = "ACTUALIC_RESILIENCE_DISCORD_SECRET"
COOKIE, STATE = "resilience", "resilience_login"
HEADERS = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; "
                               "form-action 'self'; base-uri 'none'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer", "Cache-Control": "no-store",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()", "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin"}
SIMPLE = {"ok": "Working", "paused": "Paused for maintenance", "unknown": "Not sure right now", "degraded": "Having trouble", "down": "Not working"}
FIGURES = ("version", "service", "running_for", "latency", "memory", "memory_peak", "loop_ms", "db_recent_ms", "db_slowest_ms",
           "command_ms", "reply_ms", "errors", "servers", "heartbeat_age", "restarts", "jobs_down", "maintenance")
HOST_FIGURES = ("memory_total", "memory_free", "disk_total", "disk_free", "disk_wait", "load", "cpus")


def refuse(status, words):
    return web.json_response({"error": words}, status=status)


def moved(to):
    return web.Response(status=302, headers={"Location": to})


class Panel:
    def __init__(self, store, origin, *, watcher=None, client_id=None, client_secret=None, clock=time.time):
        self.store, self.accounts, self.watcher, self.clock = store, Accounts(store), watcher, clock
        self.origin = origin.rstrip("/")
        self.hosts = {urlsplit(self.origin).netloc}
        self.discord = (str(client_id), client_secret) if client_id and client_secret else None
        self.states, self.tries = {}, {}
        # Asked for when there are no accounts yet, so another user of this computer can't claim the panel first.
        self.setup_code = secrets.token_urlsafe(9) if self.accounts.empty() else None
        self.key = secrets.token_bytes(32)

    def app(self):
        app = web.Application(middlewares=[self.protect], client_max_size=16 * 1024)
        app.router.add_get("/api/me", self.me)
        for path, handler in (("sign-in", self.sign_in), ("code", self.use_code), ("create", self.create), ("sign-out", self.sign_out),
                              ("accounts", self.change_account), ("password", self.change_password)):
            app.router.add_post("/api/" + path, handler)
        for path, handler in (("status", self.status), ("incidents", self.incidents), ("incidents/{id:[0-9]{1,9}}", self.incident),
                              ("trends", self.trends), ("accounts", self.list_accounts)):
            app.router.add_get("/api/" + path, handler)
        app.router.add_get("/oauth/discord", self.discord_start)
        app.router.add_get("/oauth/callback", self.discord_back)
        for path in FILES:
            app.router.add_get(path, self.file)
        return app

    # Guarding ------------------------------------------------------------------------------------

    @web.middleware
    async def protect(self, request, handler):
        # A website that points its own name at this computer still sends that name here.
        if request.host not in self.hosts:
            response = refuse(421, "Open the panel at its own address.")
        elif request.method == "POST" and (problem := self.forged(request)):
            response = refuse(403, problem)
        else:
            try:
                response = await handler(request)
            except Refused as error:
                response = refuse(400, str(error))
            except web.HTTPException as error:
                response = refuse(error.status, error.text if error.text and ":" not in error.text[:4] else "That didn't work.")
            except (OSError, aiohttp.ClientError, TimeoutError):
                response = refuse(503, "Resilience couldn't do that just now. Try again in a minute.")
        response.headers.update(HEADERS)
        return response

    def forged(self, request):
        """Why a POST may have come from another website, or None."""
        if request.headers.get("Origin") != self.origin or request.content_type != "application/json":
            return "That request didn't come from the panel."
        token = request.cookies.get(COOKIE)
        if token and not hmac.compare_digest(request.headers.get("X-Resilience", ""), self.stamp(token)) \
                and request.path not in ("/api/sign-in", "/api/code", "/api/create"):
            return "The page is out of date. Reload it."
        return None

    def stamp(self, token):
        return hmac.new(self.key, token.encode(), hashlib.sha256).hexdigest()

    def limit(self, what, most=20, window=60):
        """Slow down anything that tries over and over, whatever name it uses."""
        now = self.clock()
        recent = [t for t in self.tries.get(what, ()) if now - t < window]
        if len(recent) >= most:
            raise web.HTTPTooManyRequests(text="Too many tries. Wait a minute.")
        self.tries[what] = [*recent, now]

    async def who(self, request, needs=SEE_STATUS):
        account = await asyncio.to_thread(self.accounts.session, request.cookies.get(COOKIE))
        if account is None:
            raise web.HTTPUnauthorized(text="Sign in first.")
        if not account.can(needs):
            raise web.HTTPForbidden(text="Your role can't open this.")
        return account

    @staticmethod
    async def words(request, *names):
        try:
            data = await request.json()
        except ValueError:
            data = None
        if not isinstance(data, dict) or not all(isinstance(data.get(name), str) and len(data[name]) <= 512 for name in names):
            raise web.HTTPBadRequest(text="Fill in every field.")
        return [data[name] for name in names]

    async def signed_in(self, account, response=None, **more):
        token = await asyncio.to_thread(self.accounts.open_session, account)
        response = response or web.json_response({**self.person(account), "stamp": self.stamp(token), **more})
        self.cookie(response, COOKIE, token, 14 * 86_400, "Strict")
        return response

    def cookie(self, response, name, value, age, samesite):
        response.set_cookie(name, value, max_age=age, httponly=True, samesite=samesite, path="/", secure=self.origin.startswith("https:"))

    @staticmethod
    def person(account):
        return {"name": account.name, "role": account.role, "discord": account.discord,
                "can": {"health": account.can(SEE_HEALTH), "blackbox": account.can(SEE_BLACKBOX), "readings": account.can(SEE_READINGS),
                        "accounts": account.can(ACCOUNTS)}}

    # Pages ---------------------------------------------------------------------------------------

    async def file(self, request):
        name, kind = FILES[request.path]
        return web.Response(body=await asyncio.to_thread((STATIC / name).read_bytes), content_type=kind,
                            charset="utf-8" if kind.startswith("text") else None)

    async def me(self, request):
        token = request.cookies.get(COOKIE)
        account = await asyncio.to_thread(self.accounts.session, token)
        first = await asyncio.to_thread(self.accounts.empty)
        about = {"version": __version__, "first": first, "oauth": bool(self.discord) and not first}
        if account:
            about["me"] = {**self.person(account), "stamp": self.stamp(token)}
        return web.json_response(about)

    async def sign_in(self, request):
        name, password = await self.words(request, "name", "password")
        self.limit("sign in")
        return await self.signed_in(await asyncio.to_thread(self.accounts.sign_in, name, password))

    async def use_code(self, request):
        """A code gets someone in to choose a new password, so both arrive together."""
        name, code, new = await self.words(request, "name", "code", "new")
        self.limit("sign in")
        self.accounts.suitable(new, name)  # Checked first, so a weak password doesn't use up the code.
        account = await asyncio.to_thread(self.accounts.use_code, name, code)
        codes = await asyncio.to_thread(self.accounts.set_password, account, new)
        return await self.signed_in(account, codes=codes)

    async def create(self, request):
        name, password, setup = await self.words(request, "name", "password", "setup")
        self.limit("create", most=5)
        if await asyncio.to_thread(self.accounts.empty):
            if not self.setup_code or not hmac.compare_digest(setup.encode(), self.setup_code.encode()):
                raise Refused("Use the link Resilience printed when it started. It holds a one-time setup code.")
        account, codes = await asyncio.to_thread(self.accounts.create, name, password)
        self.setup_code = None
        return await self.signed_in(account, codes=codes)

    async def sign_out(self, request):
        await asyncio.to_thread(self.accounts.close_session, request.cookies.get(COOKIE))
        response = web.json_response({})
        response.del_cookie(COOKIE, path="/")
        return response

    async def change_password(self, request):
        account = await self.who(request)
        password, new = await self.words(request, "password", "new")
        self.limit("sign in")
        await asyncio.to_thread(self.accounts.sign_in, account.name, password)
        codes = await asyncio.to_thread(self.accounts.set_password, account, new)
        return await self.signed_in(account, codes=codes)

    # Health --------------------------------------------------------------------------------------

    def latest(self):
        """The newest reading, whoever took it: this panel's watcher, the app or the service."""
        found = self.watcher.reading if self.watcher and self.watcher.reading else self.store.latest()
        limits = {**engine.LIMITS, **(self.store.settings().get("limits") or {})}
        return found, engine.assess(found, limits) if found else {}

    async def status(self, request):
        account = await self.who(request)
        reading, health = await asyncio.to_thread(self.latest)
        if not reading:
            return web.json_response({"state": "unknown", "at": None, "parts": []})
        detail = account.can(SEE_HEALTH)
        parts = []
        for name, part in health.items():
            row = {"key": name, "label": engine.label(name), "state": part.state, "words": part.words() if detail else SIMPLE[part.state]}
            if detail:
                row["advice"] = engine.advice(part)
                row["cause"] = engine.cause(name, health) if part.state != "ok" else ""
                source = reading["bots"].get(name) if name in reading["bots"] else reading["host"] if name == "server" else reading.get("music")
                wanted = FIGURES if name in reading["bots"] else HOST_FIGURES if name == "server" else ("service", "answers", "running_for")
                row["figures"] = {key: source[key] for key in wanted if source and source.get(key) is not None}
            parts.append(row)
        answer = {"state": engine.overall(health), "at": reading["at"], "now": self.clock(), "parts": parts,
                  "needs": {name: wants for name, wants in engine.DEPENDS.items() if name in health}}
        if account.can(SEE_READINGS):
            answer["warnings"] = await asyncio.to_thread(self.warnings)
        return web.json_response(answer)

    def warnings(self):
        return [{"label": engine.label(w["component"]), "words": w["words"]}
                for w in engine.forecast(self.store.readings(since=self.clock() - 12 * 3600, most=720))]

    async def incidents(self, request):
        account = await self.who(request)
        rows = await asyncio.to_thread(self.store.incidents, 50)
        detail = account.can(SEE_HEALTH)
        return web.json_response([{"id": row["id"], "label": engine.label(row["component"]), "state": row["state"], "opened": row["opened"],
                                   "closed": row["closed"], "title": row["title"] if detail else SIMPLE[row["state"]],
                                   "cause": row["cause"] if detail else ""} for row in rows])

    async def incident(self, request):
        account = await self.who(request, SEE_HEALTH)
        found = await asyncio.to_thread(self.store.incident, int(request.match_info["id"]))
        if not found:
            raise web.HTTPNotFound(text="There's no incident with that number.")
        answer = {"id": found["id"], "label": engine.label(found["component"]), "advice": found["advice"],
                  "timeline": [{"at": step["at"], "kind": step["kind"], "words": step["words"]} for step in found["timeline"]]}
        if account.can(SEE_BLACKBOX):
            part = found["component"]
            answer["blackbox"] = [{"at": r["at"], "reached": r["reached"],
                                   **{key: (r["bots"].get(part) or {}).get(key) for key in ("latency", "memory", "loop_ms", "db_recent_ms", "heartbeat_age", "service")}}
                                  for r in found["blackbox"]]
            last = next((r["bots"][part].get("log") for r in reversed(found["blackbox"]) if r["bots"].get(part)), None)
            answer["log"] = last or []
        return web.json_response(answer)

    async def trends(self, request):
        await self.who(request, SEE_READINGS)
        rows = await asyncio.to_thread(self.store.readings, self.clock() - 24 * 3600, None, 240)
        lines = {}
        for row in rows:
            for name, bot in row["bots"].items():
                for key in ("latency", "memory", "db_recent_ms", "loop_ms"):
                    if bot.get(key) is not None:
                        lines.setdefault(engine.label(name), {}).setdefault(key, []).append([round(row["at"]), bot[key]])
        return web.json_response(lines)

    # Accounts ------------------------------------------------------------------------------------

    async def list_accounts(self, request):
        await self.who(request, ACCOUNTS)
        rows = await asyncio.to_thread(self.accounts.everyone)
        return web.json_response({"roles": list(ROLES), "accounts": [dict(row) for row in rows]})

    async def change_account(self, request):
        account = await self.who(request, ACCOUNTS)
        data = await request.json()
        known, role, disabled = (data.get(key) if isinstance(data, dict) else None for key in ("id", "role", "disabled"))
        if type(known) is not int or role is not None and not isinstance(role, str) or disabled is not None and type(disabled) is not bool:
            raise web.HTTPBadRequest(text="That change wasn't understood.")
        await asyncio.to_thread(self.accounts.change, account, known, role, disabled)
        return web.json_response({})

    # Discord -------------------------------------------------------------------------------------

    async def discord_start(self, request):
        if not self.discord:
            raise web.HTTPNotFound(text="Discord sign-in isn't set up here.")
        self.limit("discord")
        now = self.clock()
        self.states = {key: value for key, value in self.states.items() if value[0] > now}
        account = await asyncio.to_thread(self.accounts.session, request.cookies.get(COOKIE))
        state = secrets.token_urlsafe(32)
        self.states[state] = (now + 300, account)
        response = moved("https://discord.com/oauth2/authorize?" + urlencode(
            {"client_id": self.discord[0], "redirect_uri": self.origin + "/oauth/callback", "response_type": "code", "scope": "identify", "state": state}))
        self.cookie(response, STATE, state, 300, "Lax")  # Discord sends people back from another site.
        return response

    async def discord_back(self, request):
        state = request.query.get("state", "")
        expires, account = self.states.pop(state, (0, None))
        if not state or not hmac.compare_digest(state.encode(), request.cookies.get(STATE, "").encode()) or expires <= self.clock() or not self.discord:
            raise web.HTTPForbidden(text="That Discord sign-in expired. Go back and try again.")
        response = moved("/")
        response.del_cookie(STATE, path="/")
        if not request.query.get("code"):
            return response  # They pressed Cancel.
        known, name = await self.ask_discord(request.query["code"])
        if account is not None:
            await asyncio.to_thread(self.accounts.link_discord, account, known)
            return response
        return await self.signed_in(await asyncio.to_thread(self.accounts.with_discord, known, name), response)

    async def ask_discord(self, code):
        """(ID, name) of whoever signed in. The access token is given back straight away."""
        client, secret = self.discord
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=12)) as http:
            async with http.post("https://discord.com/api/v10/oauth2/token", data={
                    "grant_type": "authorization_code", "code": code, "redirect_uri": self.origin + "/oauth/callback",
                    "client_id": client, "client_secret": secret}) as answer:
                token = (await answer.json()).get("access_token") if answer.status == 200 else None
            if not token:
                raise web.HTTPForbidden(text="Discord didn't accept that sign-in. Try again.")
            try:
                async with http.get("https://discord.com/api/v10/users/@me", headers={"Authorization": "Bearer " + token}) as answer:
                    user = await answer.json() if answer.status == 200 else {}
            finally:
                # Tidying up only: a problem here must not undo a sign-in Discord has already confirmed.
                with contextlib.suppress(OSError, aiohttp.ClientError, TimeoutError):
                    async with http.post("https://discord.com/api/v10/oauth2/token/revoke", timeout=aiohttp.ClientTimeout(total=4), data={
                            "token": token, "token_type_hint": "access_token", "client_id": client, "client_secret": secret}):
                        pass
        if not str(user.get("id", "")).isdecimal():
            raise web.HTTPServiceUnavailable(text="Discord didn't say who signed in. Try again.")
        return user["id"], str(user.get("global_name") or user.get("username") or "member")


def serve(source, port=None, config=None):
    config = config or {}
    port = port or config.get("web_port") or PORT
    store = Store()
    try:
        lock = Lock().take()
        watcher = Watcher(store, source, every=store.settings().get("every", 30), limits=store.settings().get("limits")).start()
    except Busy:
        lock = watcher = None  # The app or the service is already watching; show what it records.
    origin = config.get("web_origin") or f"http://127.0.0.1:{port}"
    panel = Panel(store, origin, watcher=watcher, client_id=config.get("discord_client_id"), client_secret=os.getenv(SECRET))
    print(f"Resilience {__version__} is at {origin}")
    if panel.setup_code:
        print(f"First time here? Create the owner's account at {origin}/#setup={panel.setup_code}")
    print("Only this computer can open it. Press Ctrl+C to stop.", flush=True)
    try:
        web.run_app(panel.app(), host="127.0.0.1", port=port, print=None, access_log=None)
    except OSError:
        print(f"Port {port} is already in use. Choose another with --port.")
        return 1
    finally:
        if watcher:
            watcher.stop()
        store.close()
        if lock:
            lock.release()
    return 0
