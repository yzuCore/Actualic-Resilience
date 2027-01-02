"""The web panel: who may open what, and requests that try to get round it."""

import asyncio
import json
from pathlib import Path
import re
from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import parse_qs, urlsplit

from aiohttp import ClientConnectionError, CookieJar
from aiohttp.test_utils import TestClient, TestServer
from aiohttp.web import HTTPServiceUnavailable

from resilience.accounts import ROLES, Accounts
from resilience.web.server import FILES, STATIC, Panel
from tests.support import StoreCase, bot, reading

GOOD = "correct horse battery"


class PanelTests(StoreCase):
    def visit(self, work, *, owner=True, **options):
        async def go():
            if owner:
                self.codes = Accounts(self.store).create("Yzu", GOOD)[1]
            panel = Panel(self.store, "http://127.0.0.1:1", **options)
            server = TestServer(panel.app())
            await server.start_server()
            panel.origin = f"http://127.0.0.1:{server.port}"
            panel.hosts = {f"127.0.0.1:{server.port}"}
            async with TestClient(server, cookie_jar=CookieJar(unsafe=True)) as client:
                await work(panel, client)

        asyncio.run(go())

    async def post(self, panel, client, path, stamp="", headers=None, **data):
        async with client.post("/api/" + path, data=json.dumps(data), headers={
                "Origin": panel.origin, "Content-Type": "application/json", "X-Resilience": stamp, **(headers or {})}) as answer:
            return answer.status, await answer.json()

    async def get(self, client, path, **options):
        async with client.get(path, allow_redirects=False, **options) as answer:
            return answer.status, await answer.json() if answer.content_type == "application/json" else await answer.text(), answer

    async def enter(self, panel, client, name="Yzu"):
        status, said = await self.post(panel, client, "sign-in", name=name, password=GOOD)
        self.assertEqual(status, 200)
        return said["stamp"]

    def test_nothing_is_shown_before_signing_in(self):
        async def work(panel, client):
            for path in ("status", "incidents", "incidents/1", "trends", "accounts"):
                with self.subTest(path):
                    self.assertEqual((await self.get(client, "/api/" + path))[0], 401)

        self.visit(work)

    def test_the_first_owner_needs_the_printed_setup_code(self):
        async def work(panel, client):
            status, _ = await self.post(panel, client, "create", name="Thief", password=GOOD, setup="guess")
            self.assertEqual((status, panel.accounts.empty()), (400, True))
            code = panel.setup_code
            status, said = await self.post(panel, client, "create", name="Yzu", password=GOOD, setup=code)
            self.assertEqual((status, said["role"], len(said["codes"])), (200, "owner", 8))
            _, said = await self.post(panel, client, "create", name="Later", password=GOOD, setup=code)
            self.assertEqual(said["role"], "member")

        self.visit(work, owner=False)

    def test_requests_from_other_websites_are_refused(self):
        async def work(panel, client):
            stamp = await self.enter(panel, client)
            for headers in ({"Origin": "https://evil.example"}, {"Origin": "null"}, {"Content-Type": "text/plain"}, {"X-Resilience": "wrong"}):
                with self.subTest(headers):
                    self.assertEqual((await self.post(panel, client, "sign-out", stamp, headers))[0], 403)
            self.assertEqual((await self.get(client, "/api/status", headers={"Host": "evil.example"}))[0], 421)
            self.assertEqual((await self.post(panel, client, "sign-out", stamp))[0], 200)
            self.assertEqual((await self.get(client, "/api/status"))[0], 401)

        self.visit(work)

    def test_each_role_sees_only_what_it_should(self):
        async def work(panel, client):
            one = reading(panel.clock(), production=bot(latency=900, log=[[1.0, "ERROR", "a log line"]]))
            self.store.add_reading(one)
            known = self.store.open_incident("production", panel.clock(), "degraded", "Discord is answering slowly")
            owner = panel.accounts.sign_in("Yzu", GOOD)
            person, _ = panel.accounts.create("Friend", GOOD)
            for role, can in ROLES.items():
                panel.accounts.change(owner, person.id, role=role)
                await self.enter(panel, client, "Friend")
                with self.subTest(role):
                    said = json.dumps((await self.get(client, "/api/status"))[1]) + json.dumps((await self.get(client, "/api/incidents"))[1])
                    self.assertEqual("answering slowly" in said, "see bot health" in can)
                    status, found, _ = await self.get(client, f"/api/incidents/{known}")
                    self.assertEqual(status, 200 if "see bot health" in can else 403)
                    self.assertEqual("a log line" in json.dumps(found), "open black boxes" in can)
                    self.assertEqual((await self.get(client, "/api/trends"))[0], 200 if "see every reading" in can else 403)
                    self.assertEqual((await self.get(client, "/api/accounts"))[0], 200 if "manage accounts" in can else 403)

        self.visit(work)

    def test_a_role_change_ends_the_old_session(self):
        async def work(panel, client):
            friend, _ = panel.accounts.create("Friend", GOOD)
            stamp = await self.enter(panel, client)
            status, _ = await self.post(panel, client, "accounts", stamp, id=friend.id, role="staff")
            self.assertEqual(status, 200)
            status, said = await self.post(panel, client, "accounts", stamp, id=1, role="member")
            self.assertEqual((status, "at least one owner" in said["error"]), (400, True))
            await self.enter(panel, client, "Friend")
            panel.accounts.change(panel.accounts.sign_in("Yzu", GOOD), friend.id, disabled=True)
            self.assertEqual((await self.get(client, "/api/status"))[0], 401)

        self.visit(work)

    def test_a_recovery_code_sets_a_new_password_and_is_not_wasted(self):
        async def work(panel, client):
            status, _ = await self.post(panel, client, "code", name="Yzu", code=self.codes[0], new="short")
            self.assertEqual(status, 400)
            status, said = await self.post(panel, client, "code", name="Yzu", code=self.codes[0], new="another good password")
            self.assertEqual((status, len(said["codes"])), (200, 8))
            self.assertEqual((await self.get(client, "/api/status"))[0], 200)

        self.visit(work)

    def test_trying_many_names_is_slowed_down(self):
        async def work(panel, client):
            panel.accounts.sign_in = lambda *_: (_ for _ in ()).throw(AssertionError("not reached"))
            panel.tries["sign in"] = [panel.clock()] * 20
            status, _ = await self.post(panel, client, "sign-in", name="someone", password=GOOD)
            self.assertEqual(status, 429)

        self.visit(work)

    def test_every_answer_carries_the_security_headers(self):
        async def work(panel, client):
            for path in ("/", "/panel.js", "/api/me", "/api/status", "/nowhere"):
                _, _, answer = await self.get(client, path)
                with self.subTest(path):
                    self.assertIn("default-src 'none'", answer.headers["Content-Security-Policy"])
                    self.assertEqual(answer.headers["Cache-Control"], "no-store")
            await self.enter(panel, client)
            async with client.post("/api/sign-in", json={"name": "Yzu", "password": GOOD}, headers={"Origin": panel.origin}) as answer:
                cookie = answer.headers["Set-Cookie"]
            self.assertTrue("HttpOnly" in cookie and "SameSite=Strict" in cookie)

        self.visit(work)

    def test_the_page_loads_nothing_from_elsewhere_and_runs_nothing_inline(self):
        for name, _ in FILES.values():
            if name.endswith(("html", "js", "css")):
                words = (STATIC / name).read_text("utf-8").replace("http://www.w3.org/2000/svg", "")
                with self.subTest(name):
                    self.assertNotRegex(words, r"https?://|innerHTML|insertAdjacentHTML|\beval\(|@import|<style|\son\w+=\"|\sstyle=\"")
        self.assertEqual(re.findall(r"localStorage\.setItem\(\"([^\"]+)", (STATIC / "panel.js").read_text("utf-8")), ["resilience-theme"])

    def test_the_two_apps_use_the_same_colours(self):
        from resilience.ui.themes import PALETTES

        words = (STATIC / "panel.css").read_text("utf-8")
        for key, palette in PALETTES.items():
            block = re.search(rf'\[data-theme="{key}"\] \{{(.*?)\}}', words, re.S)[1]
            for name in ("bg", "panel", "raised", "line", "edge", "text", "dim", "accent", "ok", "warn", "bad", "off"):
                with self.subTest(theme=key, colour=name):
                    self.assertIn(f"--{name}: {palette[name]};", block)


class DiscordTests(PanelTests):
    def options(self):
        return {"client_id": "42", "client_secret": "client-secret"}

    async def begin(self, client):
        status, _, answer = await self.get(client, "/oauth/discord")
        self.assertEqual(status, 302)
        return parse_qs(urlsplit(answer.headers["Location"]).query)

    def test_discord_sign_in_makes_a_member_and_asks_only_who_they_are(self):
        async def work(panel, client):
            asked = await self.begin(client)
            self.assertEqual((asked["scope"], asked["redirect_uri"]), (["identify"], [panel.origin + "/oauth/callback"]))
            self.assertNotIn("client-secret", str(asked))
            with patch.object(panel, "ask_discord", AsyncMock(return_value=("123456789012345678", "Someone"))):
                status, _, _ = await self.get(client, f"/oauth/callback?code=x&state={asked['state'][0]}")
                self.assertEqual(status, 302)
                self.assertEqual((await self.get(client, "/api/me"))[1]["me"]["role"], "member")
                again, _, _ = await self.get(client, f"/oauth/callback?code=x&state={asked['state'][0]}")
                self.assertEqual(again, 403)

        self.visit(work, **self.options())

    def test_a_sign_in_survives_the_token_not_being_given_back(self):
        class Answer:
            def __init__(self, status, said=None, problem=None):
                self.status, self.said, self.problem = status, said, problem

            async def __aenter__(self):
                if self.problem:
                    raise self.problem
                return self

            async def __aexit__(self, *_):
                return False

            async def json(self):
                return self.said

        person, revoked = {"id": "123456789012345678", "global_name": "Someone"}, []

        def discord(who, problem):
            def post(url, **_):
                if url.endswith("/revoke"):
                    revoked.append(url)
                    return Answer(200, problem=problem)
                return Answer(200, {"access_token": "token"})

            session = MagicMock()
            session.__aenter__ = AsyncMock(return_value=MagicMock(post=post, get=lambda *_, **__: who))
            session.__aexit__ = AsyncMock(return_value=False)
            return patch("resilience.web.server.aiohttp.ClientSession", return_value=session)

        panel = Panel(self.store, "http://127.0.0.1:1", **self.options())
        for problem in (None, ClientConnectionError(), TimeoutError()):
            with self.subTest(problem=type(problem).__name__), discord(Answer(200, person), problem):
                self.assertEqual(asyncio.run(panel.ask_discord("x")), ("123456789012345678", "Someone"))
        # A sign-in Discord didn't confirm still fails, and the token is still given back.
        with discord(Answer(500), ClientConnectionError()), self.assertRaises(HTTPServiceUnavailable):
            asyncio.run(panel.ask_discord("x"))
        self.assertEqual(len(revoked), 4)

    def test_a_sign_in_started_elsewhere_is_refused(self):
        async def work(panel, client):
            asked = await self.begin(client)
            client.session.cookie_jar.clear()
            with patch.object(panel, "ask_discord", AsyncMock()) as called:
                self.assertEqual((await self.get(client, f"/oauth/callback?code=x&state={asked['state'][0]}"))[0], 403)
                called.assert_not_awaited()

        self.visit(work, **self.options())

    def test_someone_signed_in_links_discord_to_their_own_account(self):
        async def work(panel, client):
            await self.enter(panel, client)
            asked = await self.begin(client)
            with patch.object(panel, "ask_discord", AsyncMock(return_value=("123456789012345678", "Someone"))):
                await self.get(client, f"/oauth/callback?code=x&state={asked['state'][0]}")
            self.assertEqual(panel.accounts.with_discord("123456789012345678", "x", create=False).name, "Yzu")

        self.visit(work, **self.options())

    def test_without_discord_details_the_button_and_page_are_gone(self):
        async def work(panel, client):
            self.assertFalse((await self.get(client, "/api/me"))[1]["oauth"])
            self.assertEqual((await self.get(client, "/oauth/discord"))[0], 404)

        self.visit(work)


# The Discord tests reuse the helpers above, not the tests.
for inherited in [name for name in vars(PanelTests) if name.startswith("test_")]:
    setattr(DiscordTests, inherited, None)


class ServingTests(StoreCase):
    def test_the_panel_listens_on_this_computer_only(self):
        from resilience.web import server

        with patch.object(server, "Store", return_value=self.store), patch.object(server.Lock, "take", side_effect=server.Busy("busy")), \
                patch.object(server.web, "run_app") as run, patch("builtins.print"):
            server.serve(None, port=8791)
        self.assertEqual((run.call_args[1]["host"], run.call_args[1]["port"]), ("127.0.0.1", 8791))

    def test_the_static_files_are_all_there(self):
        self.assertEqual({p.name for p in Path(STATIC).iterdir()}, {name for name, _ in FILES.values()})
