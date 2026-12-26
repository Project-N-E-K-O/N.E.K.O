"""The accounts the user registered for each kind of agent (``nekopower/acp/account_book.py``)."""

import asyncio
import json
import os
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

from nekopower.acp import account_book
from nekopower.acp.account_book import AccountBook, command_line
from nekopower.acp.accounts import OWN, AccountRefused, AccountWays, KeyField
from nekopower.acp.catalog import Detect, Found, Kind
from nekopower.acp.errors import AcpUnavailable
from nekopower.acp.standing import Identity, Standing
from nekopower.outside import sharing

FAKE = Path(__file__).with_name("fake_acp.py")
KIND = "fake"
WAYS = AccountWays(
    home={"FAKE_ACP_ACCOUNT": ""}, sign_in=("login",), overrides=("FAKE_KEY",),
    key_fields=(KeyField("key", "FAKE_KEY"), KeyField("base_url", "FAKE_URL", required=False)),
    seeds={"settings": "signed in to"}, key_seeds={"settings": "with a key"}, quota="before_session",
)
ONLY_OWN = AccountWays(home={"FAKE_ACP_ACCOUNT": ""}, subscription="own_only", key_fields=(KeyField("key", "FAKE_KEY"),))
POOLS = [{"id": "p", "label": None, "state": "available", "meters": []}]


def person(name: str, **more: Any) -> Standing:
    return Standing(state="ok", identity=Identity(email=f"{name}@example.com", **more))


NOBODY = Standing(state="needs_login")


class Window:
    """A terminal window the user signs in in, till a test closes it."""

    def __init__(self, argv: Any, cwd: str, env: Any) -> None:
        self.argv, self.cwd, self.env, self.over = argv, cwd, env, False

    def poll(self) -> int | None:
        return 0 if self.over else None


class Desk:
    """A book with an agent, windows and a clock that are a test's own."""

    def __init__(self, root: Path, **options: Any) -> None:
        self.root = root
        self.now = 1000.0
        # Who is signed in, by the directory the agent is pointed at ("" is the user's own).
        self.people: dict[str, Standing] = {"": Standing()}
        self.asked: list[str] = []
        self.windows: list[Window] = []
        self.at_work: list[dict[str, Any]] = []
        self.let_go: list[str] = []
        # What happens while its processes are being ended, and whether one was found at work after all.
        self.on_let_go: Any = None
        self.came_to_work = False
        self.has_windows = True
        self.installed = True
        self.book = self.again(**options)

    def again(self, **options: Any) -> AccountBook:
        """A book on the same files, as after the host has started again."""
        async def ask(argv: Any, *, env: Any, **_rest: Any) -> Standing:
            place = env.get("FAKE_ACP_ACCOUNT", "")
            self.asked.append(place)
            await asyncio.sleep(0)
            return self.people.get(place, NOBODY)

        def window(argv: Any, cwd: str, env: Any) -> Window | None:
            if not self.has_windows:
                return None
            self.windows.append(Window(argv, cwd, env))
            return self.windows[-1]

        def find(runtime: str) -> Found:
            if not self.installed:
                raise AcpUnavailable("it is not installed")
            return Found(command=("agent",), path="agent")

        async def working(runtime: str, account_id: str) -> list[dict[str, Any]]:
            return self.at_work

        async def let_go(runtime: str, account_id: str) -> bool:
            self.let_go.append(account_id)
            if self.on_let_go is not None:
                await self.on_let_go()
            return not self.came_to_work

        return AccountBook(self.root, **{
            "find": find, "working": working, "let_go": let_go, "ask": ask, "window": window,
            "kinds": {name: Kind(id=name, display=name, detect=Detect(names=(name,))) for name in (KIND, "own-only")},
            "ways": {KIND: WAYS, "own-only": ONLY_OWN}.get,
            "environment": lambda: {"PATH": "p", "FAKE_KEY": "the user's own"},
            "clock": lambda: self.now, **options,
        })

    def directory(self, account_id: str) -> Path:
        return self.root / account_id

    def signs_in(self, account_id: str, who: Standing) -> None:
        self.people[str(self.directory(account_id))] = who

    async def closes_window(self) -> None:
        """The user is done in the last window; return once the book has seen what became of it."""
        self.windows[-1].over = True
        await self.nothing_waited_for()

    async def nothing_waited_for(self) -> None:
        async with asyncio.timeout(20):
            while self.book._waiting:
                await asyncio.sleep(0.005)

    async def added(self, who: Standing, **more: Any) -> Any:
        """Register an account and sign in to it; return it as it is then."""
        begun = await self.book.add_subscription(KIND, understood=True, **more)
        self.signs_in(begun.account.id, who)
        await self.closes_window()
        return next((item for item in await self.book.accounts(KIND) if item.id == begun.account.id), None)


@pytest.fixture
async def desk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(account_book, "_WINDOW_POLL_SECONDS", 0.005)
    made = Desk(tmp_path / "accounts")
    yield made
    await made.book.close()


async def refusal(awaited: Any) -> AccountRefused:
    with pytest.raises(AccountRefused) as refused:
        await awaited
    return refused.value


async def test_the_users_own_sign_in_is_there_and_nothing_is_written_for_it(desk: Desk) -> None:
    accounts = await desk.book.accounts(KIND)
    assert [(item.id, item.login, item.state) for item in accounts] == [(OWN, "own", "unknown")]
    assert await desk.book.default(KIND) == OWN
    shown = desk.book.to_json(accounts[0])
    assert shown["can"] == {"rename": False, "sign_in": False, "delete": False, "check": True}
    # What it is started with is what it always was.
    assert await desk.book.environment(KIND, OWN) == {"PATH": "p", "FAKE_KEY": "the user's own"}
    assert not desk.root.exists()
    for change in (desk.book.rename(KIND, OWN, "x"), desk.book.remove(KIND, OWN), desk.book.sign_in(KIND, OWN)):
        assert (await refusal(change)).code == "account_own"


async def test_a_runtime_of_the_hosts_has_no_accounts(desk: Desk) -> None:
    assert not desk.book.has_accounts("builtin") and await desk.book.summary("builtin") is None
    assert (await refusal(desk.book.accounts("builtin"))).code == "accounts_none"


async def test_the_user_signs_in_in_a_window_and_the_account_is_registered(desk: Desk) -> None:
    begun = await desk.book.add_subscription(KIND, understood=True)
    account, window = begun.account, desk.windows[0]
    assert begun.window and account.state == "signing_in"
    # The agent's own command, in the account's directory, without the key the user has for all programs.
    assert window.argv == ("agent", "login")
    assert window.env == {"PATH": "p", "FAKE_ACP_ACCOUNT": str(desk.directory(account.id))}
    assert (desk.directory(account.id) / "settings").read_text(encoding="utf-8") == "signed in to"
    assert (await refusal(desk.book.check(KIND, account.id))).code == "account_busy"
    assert (await refusal(desk.book.environment(KIND, account.id))).code == "account_needs_login"

    desk.signs_in(account.id, Standing(state="ok", identity=Identity(email="a@example.com"), quota={"read_at": 1.0, "pools": POOLS}))
    await desk.closes_window()
    signed_in = await desk.book.account(KIND, account.id)
    assert signed_in.state == "ok" and signed_in.shown_name == "a@example.com" and signed_in.quota["pools"] == POOLS
    assert await desk.book.environment(KIND, account.id) == window.env
    # As it is after the host has started again.
    assert await desk.again().account(KIND, account.id) == signed_in
    summary = await desk.book.summary(KIND)
    assert (summary["count"], summary["default"], summary["subscription"]) == (2, OWN, "many")


async def test_a_window_opens_with_the_program_there_is_once_it_is_on_record_that_somebody_signs_in(desk: Desk) -> None:
    """One the host installed may be replaced by a newer one after it was looked for first, and removed."""
    found: list[list[str]] = []

    def find(runtime: str) -> Found:
        table = desk.root / "accounts.json"
        found.append([item["state"] for item in json.loads(table.read_text(encoding="utf-8"))["accounts"][KIND]] if table.exists() else [])
        return Found(command=(f"agent-{len(found)}",), path="agent")

    desk.book = desk.again(find=find)
    begun = await desk.book.add_subscription(KIND, understood=True)
    assert desk.windows[0].argv == (f"agent-{len(found)}", "login") and f"agent-{len(found)}" in begun.command
    assert found[0] == [] and "signing_in" in found[-1]


async def test_a_window_that_is_closed_unused_leaves_an_account_to_sign_in_to(desk: Desk) -> None:
    account = await desk.added(NOBODY)
    assert account.state == "needs_login" and desk.book.to_json(account)["can"]["sign_in"]
    await desk.book.sign_in(KIND, account.id)
    desk.signs_in(account.id, person("a"))
    await desk.closes_window()
    assert (await desk.book.account(KIND, account.id)).state == "ok"


async def test_a_window_nobody_closes_is_not_waited_for_forever(desk: Desk) -> None:
    begun = await desk.book.add_subscription(KIND, understood=True)
    desk.now += account_book.SIGN_IN_SECONDS + 1
    await desk.nothing_waited_for()
    assert (await desk.book.account(KIND, begun.account.id)).state == "needs_login"


async def test_where_no_window_can_be_opened_the_user_is_given_the_command(desk: Desk) -> None:
    desk.has_windows = False
    begun = await desk.book.add_subscription(KIND, understood=True)
    assert not begun.window and str(desk.directory(begun.account.id)) in begun.command and "login" in begun.command
    desk.signs_in(begun.account.id, person("a"))
    assert (await desk.book.check(KIND, begun.account.id)).state == "ok"
    # What the user has set there themselves is not to take the place of the account.
    assert "FAKE_KEY" in begun.command and "the user's own" not in begun.command


async def test_a_sign_in_the_host_ended_in_is_waited_for_no_longer_than_any(desk: Desk) -> None:
    begun = await desk.book.add_subscription(KIND, understood=True)
    later = desk.again()
    assert (await later.account(KIND, begun.account.id)).state == "signing_in"
    desk.now += account_book.SIGN_IN_SECONDS + 1
    assert (await later.account(KIND, begun.account.id)).state == "needs_login"


async def test_the_person_the_user_is_signed_in_as_already_is_not_registered_again(desk: Desk) -> None:
    desk.people[""] = person("a")
    account = await desk.added(person("a"))
    # Nobody had asked who the user's own is: that was done now.
    assert (account.state, account.code, account.same_as) == ("refused", "account_duplicate", OWN)
    assert not desk.directory(account.id).exists()
    assert desk.book.to_json(account)["can"] == {"rename": False, "sign_in": False, "delete": True, "check": False}
    assert (await refusal(desk.book.environment(KIND, account.id))).code == "account_gone"
    # It goes by itself as another is registered.
    other = await desk.added(person("b"))
    assert [item.id for item in await desk.book.accounts(KIND)] == [OWN, other.id]


async def test_who_the_user_is_signed_in_as_is_asked_anew_for_each_account_that_is_registered(desk: Desk) -> None:
    """They sign in and out with the program they have, and the host is told nothing of it."""
    desk.people[""] = NOBODY
    await desk.book.check(KIND, OWN)
    desk.people[""] = person("a")
    assert (await desk.added(person("a"))).same_as == OWN
    # Signed out there since: no second one of it.
    desk.people[""] = NOBODY
    assert (await desk.added(person("a"))).state == "ok"


async def test_an_account_that_was_worked_with_is_never_removed_as_a_second_one(desk: Desk) -> None:
    unknown = await desk.added(Standing())
    await desk.book.note_used(KIND, unknown.id)
    desk.people[""] = person("a")
    await desk.book.check(KIND, OWN)
    desk.signs_in(unknown.id, person("a"))
    checked = await desk.book.check(KIND, unknown.id)
    assert checked.state == "ok" and desk.directory(unknown.id).exists()


async def test_signing_in_as_someone_else_is_not_taken_for_the_same_account(desk: Desk) -> None:
    account = await desk.added(person("a", plan="Plus"))
    await desk.book.note_quota(KIND, account.id, {"pools": [{"poolId": "p", "state": "available"}]})
    before = (await desk.book.account(KIND, account.id)).quota
    await desk.book.sign_in(KIND, account.id)
    assert desk.let_go == [account.id]
    desk.signs_in(account.id, Standing(state="ok", identity=Identity(email="b@example.com"), quota={"read_at": 9.0, "pools": []}))
    await desk.closes_window()
    other = await desk.book.account(KIND, account.id)
    assert (other.state, other.code, other.identity.email) == ("needs_login", "account_other_person", "a@example.com")
    # What is left is the first one's, and nothing works as the second.
    assert other.quota == before
    assert (await refusal(desk.book.environment(KIND, account.id))).code == "account_needs_login"
    # Not known who it is by now, not said, or nobody, which says nothing of who does next: it may be the other still.
    for untold in (Standing(), Standing(state="ok"), NOBODY, Standing()):
        desk.signs_in(account.id, untold)
        assert (await desk.book.check(KIND, account.id)).code == "account_other_person"
        # Nor by the user having opened the window once more.
        await desk.book.sign_in(KIND, account.id)
        await desk.closes_window()
        assert (await desk.book.account(KIND, account.id)).code == "account_other_person"
        assert (await refusal(desk.book.environment(KIND, account.id))).code == "account_needs_login"
    # The right one is back, on another plan by now.
    desk.signs_in(account.id, person("a", plan="Pro"))
    assert (await desk.book.check(KIND, account.id)).state == "ok"
    assert "FAKE_ACP_ACCOUNT" in await desk.book.environment(KIND, account.id)


async def test_signing_in_again_nothing_works_with_the_account_till_it_is_seen_who_did(desk: Desk) -> None:
    """The agent did not answer in time, say: it may be anyone, and what was talked about there is the one's before."""
    account = await desk.added(person("a"))
    for untold in (Standing(), NOBODY):
        await desk.book.sign_in(KIND, account.id)
        desk.signs_in(account.id, untold)
        await desk.closes_window()
        now = await desk.book.account(KIND, account.id)
        assert (now.state, now.code, now.identity.email) == ("needs_login", "account_unconfirmed", "a@example.com")
        assert (await refusal(desk.book.environment(KIND, account.id))).code == "account_needs_login"
    # As the host would find it, had it ended meanwhile.
    assert (await desk.again().account(KIND, account.id)).code == "account_unconfirmed"
    desk.signs_in(account.id, person("b"))
    assert (await desk.book.check(KIND, account.id)).code == "account_other_person"
    desk.signs_in(account.id, person("a"))
    now = await desk.book.check(KIND, account.id)
    assert (now.state, now.code) == ("ok", None) and await desk.book.environment(KIND, account.id)
    # Of one that nobody was seen signed in to there is nothing to hold it to.
    new = await desk.added(Standing())
    await desk.book.sign_in(KIND, new.id)
    await desk.closes_window()
    assert (await desk.book.account(KIND, new.id)).code is None and await desk.book.environment(KIND, new.id)


async def test_an_account_whose_agent_says_only_its_plan_is_signed_in_to_again_as_ever(desk: Desk) -> None:
    """Nobody could be told from another by that: there is nothing to wait for."""
    account = await desk.added(Standing(state="ok", identity=Identity(label="Personal", plan="pro")))
    await desk.book.sign_in(KIND, account.id)
    await desk.closes_window()
    now = await desk.book.account(KIND, account.id)
    assert (now.state, now.code) == ("ok", None) and await desk.book.environment(KIND, account.id)


def test_who_is_back_is_told_by_what_was_known_of_them() -> None:
    a, there = Identity(email="a@example.com", organization="X"), Identity(organization="X")
    assert Identity(email="A@example.com").is_again(a) and a.is_again(there) and there.is_again(there)
    # Another organization of the same address, only the organization where the address was known, and nothing said.
    for other in (Identity(email="a@example.com", organization="Y"), there, Identity(plan="Pro")):
        assert not other.is_again(a)


async def test_a_second_sign_in_is_registered_once_the_user_was_told_what_that_means(desk: Desk) -> None:
    assert (await refusal(desk.book.add_subscription(KIND))).code == "account_confirm"
    assert not desk.windows and len(await desk.book.accounts(KIND)) == 1
    # Nobody is signed in on this computer: this is the first one.
    desk.people[""] = NOBODY
    await desk.book.check(KIND, OWN)
    assert (await desk.book.add_subscription(KIND)).window
    assert (await refusal(desk.book.add_subscription(KIND))).code == "account_confirm"


async def test_what_a_kind_does_not_have_is_refused(desk: Desk) -> None:
    assert (await refusal(desk.book.add_subscription("own-only", understood=True))).code == "account_subscription_unsupported"
    desk.installed = False
    missing = await refusal(desk.book.add_subscription(KIND, understood=True))
    assert (missing.code, missing.more) == ("runtime_not_installed", {"reason": "it is not installed"})
    assert (await refusal(desk.book.account(KIND, "acc_00000000"))).code == "no_account"
    assert (await refusal(desk.book.environment(KIND, "acc_00000000"))).code == "account_gone"
    assert (await refusal(desk.book.add_key(KIND, {"key": "k"}, name="x" * 61))).code == "bad_text"


async def test_a_key_is_given_to_its_process_and_to_nobody_else(desk: Desk) -> None:
    account = await desk.book.add_key(KIND, {"key": "sk-secret", "base_url": "http://127.0.0.1:1"}, name=" the  company's ")
    assert account.name == "the company's" and account.state == "unknown"
    assert "sk-secret" not in repr(account) + json.dumps(desk.book.to_json(account))
    assert "sk-secret" not in (desk.root / "accounts.json").read_text(encoding="utf-8")
    environment = await desk.again().environment(KIND, account.id)
    assert (environment["FAKE_KEY"], environment["FAKE_URL"]) == ("sk-secret", "http://127.0.0.1:1")
    assert (desk.directory(account.id) / "settings").read_text(encoding="utf-8") == "with a key"

    await desk.book.change_key(KIND, account.id, {"key": "sk-other"})
    environment = await desk.book.environment(KIND, account.id)
    assert (environment["FAKE_KEY"], environment["FAKE_URL"]) == ("sk-other", "http://127.0.0.1:1")
    # Its agent is not asked: it says nobody is signed in till it has worked with the key.
    assert (await desk.book.check(KIND, account.id)).state == "unknown" and not desk.asked

    await desk.book.remove(KIND, account.id)
    assert "sk-other" not in (desk.root / "keys.json").read_text(encoding="utf-8")


@pytest.mark.parametrize("file", ["accounts.json", "keys.json"])
async def test_whoever_adds_a_key_going_away_leaves_an_account_with_its_key_or_neither(desk: Desk, monkeypatch, file: str) -> None:
    write, reached, go = desk.book._write, threading.Event(), threading.Event()

    def slow(name: str, value: Any) -> None:
        if name == file and not reached.is_set():
            reached.set()
            go.wait(20)
        write(name, value)

    monkeypatch.setattr(desk.book, "_write", slow)
    adding = asyncio.create_task(desk.book.add_key(KIND, {"key": "one"}))
    await asyncio.to_thread(reached.wait, 20)
    adding.cancel()
    await asyncio.sleep(0.02)
    go.set()
    with pytest.raises(asyncio.CancelledError):
        await adding
    # As the files have it, for this host and for the next one.
    for book in (desk.book, desk.again()):
        added = [item for item in await book.accounts(KIND) if item.id != OWN]
        assert len(added) == (1 if file == "accounts.json" else 0)
        assert [(await book.environment(KIND, item.id))["FAKE_KEY"] for item in added] == ["one"] * len(added)
        assert set(book._read_keys()) == {item.id for item in added}


async def test_a_removed_account_leaves_nothing_and_what_it_links_to_stays(desk: Desk, tmp_path: Path) -> None:
    account = await desk.added(person("a"))
    await desk.book.note_used(KIND, account.id)
    assert await desk.book.default(KIND) == account.id
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "kept").write_text("x", encoding="utf-8")
    link = desk.directory(account.id) / "link"
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(elsewhere), str(link))
    else:
        link.symlink_to(elsewhere)
    locked = desk.directory(account.id) / "read only"
    locked.write_text("x", encoding="utf-8")
    locked.chmod(0o400)

    desk.at_work = [{"session_id": "s1"}]
    in_use = await refusal(desk.book.remove(KIND, account.id))
    assert (in_use.code, in_use.more) == ("account_in_use", {"used_by": desk.at_work})
    desk.at_work = []
    await desk.book.remove(KIND, account.id)
    assert (elsewhere / "kept").exists()
    assert sorted(entry.name for entry in desk.root.iterdir()) == ["accounts.json"]
    assert await desk.book.default(KIND) == OWN and len(await desk.book.accounts(KIND)) == 1


async def test_what_was_put_aside_as_its_sessions_came_to_be_shared_is_not_removed_with_an_account(desk: Desk, tmp_path: Path, monkeypatch) -> None:
    async def shares(said: str) -> tuple[str, Path]:
        account = await desk.book.add_key(KIND, {"key": said})
        await desk.book.environment(KIND, account.id)
        home, own = desk.directory(account.id), tmp_path / "own"
        for place, line in ((home, said), (own, "the user's own")):
            (place / "projects").mkdir(parents=True, exist_ok=True)
            (place / "projects" / "one.jsonl").write_text(f"{line}\n", encoding="utf-8")
        done = sharing.share(own, home, ("projects",))
        assert done.differing == ["one.jsonl"] and len(done.kept) == 1
        # And what was in the way as a link was made again.
        (home / "projects.parting").mkdir()
        (home / "projects.parting" / "two.jsonl").write_text(f"{said} too\n", encoding="utf-8")
        return account.id, own

    first, own = await shares("only here")
    kept = await desk.book.remove(KIND, first)
    place = desk.root / "before-sharing" / first
    assert kept.later is False and sorted(kept.folders) == [str(place / "projects.before-sharing"), str(place / "projects.parting")]
    assert (place / "projects.before-sharing" / "one.jsonl").read_text(encoding="utf-8") == "only here\n"
    assert (place / "projects.parting" / "two.jsonl").read_text(encoding="utf-8") == "only here too\n"
    # What the link led to is the user's, and stays where it was; of the account there is nothing left.
    assert (own / "projects" / "one.jsonl").read_text(encoding="utf-8") == "the user's own\n"
    assert sorted(entry.name for entry in desk.root.iterdir() if entry.is_dir()) == ["before-sharing"]

    # Where one of them cannot be moved, nothing else is removed, and it is told where all of it is to be: it is seen to as the host starts again.
    second, _own = await shares("nor this")
    move = os.rename

    def held(source: Any, target: Any) -> None:
        if Path(source).name == "projects.before-sharing":
            raise PermissionError("a program has it open")
        move(source, target)

    with monkeypatch.context() as patched:
        patched.setattr(os, "rename", held)
        stayed = await desk.book.remove(KIND, second)
        assert (stayed.folders, stayed.later) == ((str(desk.root / "before-sharing" / second),), True)
        assert [item.id for item in await desk.again().accounts(KIND)] == [OWN]
        assert list(desk.root.rglob("projects.before-sharing/one.jsonl")) != []
        assert (desk.root / "before-sharing" / second / "projects.parting" / "two.jsonl").exists()
    assert [item.id for item in await desk.again().accounts(KIND)] == [OWN]
    # Nor where it cannot be looked for: there may be some.
    third, _own = await shares("nor that")

    def closed(_home: Path) -> Any:
        raise PermissionError("it cannot be read")

    with monkeypatch.context() as patched:
        patched.setattr(sharing, "_walk", closed)
        stayed = await desk.book.remove(KIND, third)
        assert (stayed.folders, stayed.later) == ((str(desk.root / "before-sharing" / third),), True)
        assert list(desk.root.rglob("projects.before-sharing/one.jsonl")) != []
    await desk.again().accounts(KIND)
    assert (desk.root / "before-sharing" / third / "projects.before-sharing" / "one.jsonl").exists()
    assert (desk.root / "before-sharing" / second / "projects.before-sharing" / "one.jsonl").read_text(encoding="utf-8") == "nor this\n"
    assert sorted(entry.name for entry in desk.root.iterdir() if entry.is_dir()) == ["before-sharing"]


async def test_an_account_is_removed_whatever_its_program_put_how_far_down(desk: Desk) -> None:
    """Codex keeps a repository of plugins in it: longer than 260 characters, a path is no path to Windows unless it is told so."""
    account = await desk.book.add_key(KIND, {"key": "k"})
    await desk.book.environment(KIND, account.id)
    home = desk.directory(account.id)
    (home / "auth.json").write_text("{}", encoding="utf-8")
    far = home / ".tmp"
    while len(str(far)) < 300:
        far = far / "a-folder-of-some-plugin"
    os.makedirs(sharing.fs_path(far))
    Path(sharing.fs_path(far / "one.md")).write_text("x", encoding="utf-8")
    removed = await desk.book.remove(KIND, account.id)
    assert (removed.folders, removed.later, removed.undeleted) == ((), False, "")
    assert [entry.name for entry in desk.root.iterdir() if entry.is_dir()] == []


async def test_what_cannot_be_removed_of_an_account_keeps_nothing_else_of_it_and_is_told(desk: Desk, monkeypatch) -> None:
    account = await desk.book.add_key(KIND, {"key": "k"})
    await desk.book.environment(KIND, account.id)
    home = desk.directory(account.id)
    (home / ".tmp").mkdir()
    (home / ".tmp" / "held.bin").write_text("x", encoding="utf-8")
    (home / "auth.json").write_text("{}", encoding="utf-8")
    unlink = os.unlink

    def held(path: Any, *args: Any, **more: Any) -> None:
        if Path(path).name == "held.bin":
            raise PermissionError("a program has it open")
        unlink(path, *args, **more)

    with monkeypatch.context() as patched:
        patched.setattr(os, "unlink", held)
        removed = await desk.book.remove(KIND, account.id)
        rest = Path(removed.undeleted)
        assert rest.parent == desk.root and removed.later is False
        # What stood after it is gone all the same: the sign-in is among that.
        assert [str(each.relative_to(rest)) for each in rest.rglob("*") if each.is_file()] == [str(Path(".tmp") / "held.bin")]
    # It is seen to as the host starts again.
    await desk.again().accounts(KIND)
    assert not rest.exists()


@pytest.mark.parametrize("file", ["accounts.json", "keys.json"])
@pytest.mark.parametrize("how", ["fails", "goes away"])
async def test_an_account_is_removed_whole_or_not_at_all(desk: Desk, monkeypatch, file: str, how: str) -> None:
    account = await desk.book.add_key(KIND, {"key": "one"})
    await desk.book.environment(KIND, account.id)
    (desk.directory(account.id) / "talk").write_text("what was said", encoding="utf-8")
    write, reached, go = desk.book._write, threading.Event(), threading.Event()

    def broken(name: str, value: Any) -> None:
        # (A disk that is full takes nothing at all, also of what would undo it.)
        if name == file or (how == "fails" and reached.is_set()):
            reached.set()
            if how == "fails":
                raise OSError("the disk is full")
            go.wait(20)
        write(name, value)

    monkeypatch.setattr(desk.book, "_write", broken)
    removing = asyncio.create_task(desk.book.remove(KIND, account.id))
    await asyncio.to_thread(reached.wait, 20)
    if how == "goes away":
        removing.cancel()
        await asyncio.sleep(0.02)
        go.set()
    if (file, how) == ("keys.json", "fails"):
        await removing
    else:
        with pytest.raises((OSError, asyncio.CancelledError)):
            await removing
    # Only where its record could not be taken away is it there still, with all it had.
    over = (file, how) != ("accounts.json", "fails")
    assert [item.name for item in desk.root.iterdir() if item.is_dir()] == ([] if over else [account.id])
    for book in (desk.book, desk.again()):
        assert [item.id for item in await book.accounts(KIND)] == ([OWN] if over else [OWN, account.id])
        assert (desk.directory(account.id) / "talk").exists() is not over
    # A key that could not be taken away is as the host starts again.
    assert (desk.again()._read_keys() == {}) is over
    if not over:
        assert (await desk.book.environment(KIND, account.id))["FAKE_KEY"] == "one"


async def test_one_account_removed_beside_another_does_not_take_what_that_one_may_get_back(desk: Desk, monkeypatch) -> None:
    kept, other = await desk.book.add_key(KIND, {"key": "one"}), await desk.book.add_key(KIND, {"key": "two"})
    for account in (kept, other):
        await desk.book.environment(KIND, account.id)
    (desk.directory(kept.id) / "talk").write_text("what was said", encoding="utf-8")
    change, reached, go = desk.book._change, asyncio.Event(), asyncio.Event()

    async def fails(what: Any) -> Any:
        if not reached.is_set():
            reached.set()
            await go.wait()
            raise OSError("the disk is full")
        return await change(what)

    monkeypatch.setattr(desk.book, "_change", fails)
    removing = asyncio.create_task(desk.book.remove(KIND, kept.id))
    await reached.wait()
    # The other one goes, and is cleared away, while this one is half way.
    await desk.book.remove(KIND, other.id)
    go.set()
    with pytest.raises(OSError):
        await removing
    assert (desk.directory(kept.id) / "talk").read_text(encoding="utf-8") == "what was said"
    assert [item.name for item in desk.root.iterdir() if item.is_dir()] == [kept.id]


async def test_a_removal_the_host_ended_in_is_undone_or_seen_through_as_the_record_has_it(desk: Desk) -> None:
    kept = await desk.book.add_key(KIND, {"key": "one"})
    # One of a later version of ours, and a key of an account that is gone.
    accounts, keys = (json.loads((desk.root / name).read_text(encoding="utf-8")) for name in ("accounts.json", "keys.json"))
    accounts["accounts"][KIND].append({"id": "acc_later", "login": "in some new way"})
    keys["keys"].update(acc_later={"key": "later"}, acc_00000000={"key": "gone"})
    (desk.root / "accounts.json").write_text(json.dumps(accounts), encoding="utf-8")
    (desk.root / "keys.json").write_text(json.dumps(keys), encoding="utf-8")
    await desk.book.environment(KIND, kept.id)
    (desk.directory(kept.id) / "talk").write_text("what was said", encoding="utf-8")
    desk.directory(kept.id).rename(desk.root / f"{kept.id}.leaving")
    (desk.root / "acc_00000000.leaving").mkdir()
    assert [item.id for item in await desk.again().accounts(KIND)] == [OWN, kept.id]
    assert [item.name for item in desk.root.iterdir() if item.is_dir()] == [kept.id]
    assert (desk.directory(kept.id) / "talk").exists() and set(desk.book._read_keys()) == {kept.id, "acc_later"}
    # Nor is it lost as something else is written.
    await desk.again().rename(KIND, kept.id, "mine")
    await desk.again().accounts(KIND)
    assert set(desk.book._read_keys()) == {kept.id, "acc_later"}
    written = json.loads((desk.root / "accounts.json").read_text(encoding="utf-8"))["accounts"][KIND]
    assert written[-1] == {"id": "acc_later", "login": "in some new way"} and written[0]["name"] == "mine"


async def test_where_there_is_no_record_of_accounts_what_is_there_is_left_alone(desk: Desk) -> None:
    """It may be put back: that it is not there does not say its accounts were removed."""
    kept = await desk.book.add_key(KIND, {"key": "one"})
    await desk.book.environment(KIND, kept.id)
    desk.directory(kept.id).rename(desk.root / f"{kept.id}.leaving")
    record = (desk.root / "accounts.json").read_bytes()
    (desk.root / "accounts.json").unlink()
    assert [item.id for item in await desk.again().accounts(KIND)] == [OWN]
    (desk.root / "accounts.json").write_bytes(record)
    assert (await desk.again().environment(KIND, kept.id))["FAKE_KEY"] == "one" and desk.directory(kept.id).is_dir()


async def test_an_account_is_gone_though_the_file_of_keys_cannot_be_read(desk: Desk) -> None:
    account = await desk.book.add_key(KIND, {"key": "one"})
    (desk.root / "keys.json").write_text("{", encoding="utf-8")
    await desk.book.remove(KIND, account.id)
    assert [item.id for item in await desk.book.accounts(KIND)] == [OWN] and not desk.directory(account.id).exists()


async def test_the_first_read_is_over_before_anything_else_is_written_though_whoever_asked_went_away(desk: Desk, monkeypatch) -> None:
    read, reached, go = desk.book._read_table, threading.Event(), threading.Event()

    def slow() -> Any:
        if not reached.is_set():
            reached.set()
            go.wait(20)
        return read()

    monkeypatch.setattr(desk.book, "_read_table", slow)
    asking = asyncio.create_task(desk.book.accounts(KIND))
    await asyncio.to_thread(reached.wait, 20)
    asking.cancel()
    adding = asyncio.create_task(desk.book.add_key(KIND, {"key": "one"}))
    await asyncio.sleep(0.05)
    assert not adding.done() and desk.book._lock.locked()
    go.set()
    account = await adding
    assert (await desk.book.environment(KIND, account.id))["FAKE_KEY"] == "one"


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows holds on to a directory with an open file")
async def test_an_account_a_program_still_has_files_open_of_is_not_half_removed(desk: Desk) -> None:
    account = await desk.added(person("a"))
    with open(desk.directory(account.id) / "settings", encoding="utf-8"):
        refused = await refusal(desk.book.remove(KIND, account.id))
        assert refused.code == "account_in_use"
        assert (desk.directory(account.id) / "settings").exists()
        assert (await desk.book.account(KIND, account.id)).state == "ok"
    await desk.book.remove(KIND, account.id)
    assert not desk.directory(account.id).exists()


async def test_a_file_that_cannot_be_read_is_not_written_over(desk: Desk) -> None:
    desk.root.mkdir(parents=True)
    file = desk.root / "accounts.json"
    file.write_text("{ not json", encoding="utf-8")
    assert (await refusal(desk.book.accounts(KIND))).code == "accounts_unreadable"
    assert (await refusal(desk.book.add_subscription(KIND, understood=True))).code == "accounts_unreadable"
    assert file.read_text(encoding="utf-8") == "{ not json" and not desk.windows


async def test_a_record_that_names_another_directory_is_no_account(desk: Desk) -> None:
    desk.root.mkdir(parents=True)
    records = [{"id": name, "login": "subscription"} for name in ("..", "acc_1/../..", "acc_0000000g", "", OWN, "acc_00000001")]
    (desk.root / "accounts.json").write_text(json.dumps({"version": 1, "accounts": {KIND: records}}), encoding="utf-8")
    assert [item.id for item in await desk.book.accounts(KIND)] == [OWN, "acc_00000001"]


@pytest.mark.parametrize("window", [True, False])
async def test_who_was_signed_in_before_does_not_answer_for_who_signs_in_now(desk: Desk, monkeypatch, window: bool) -> None:
    """The page asks who it is at the very moment the user signs in to it again."""
    account = await desk.added(person("a"))
    desk.has_windows = window
    reached, go = asyncio.Event(), asyncio.Event()

    async def slow(_runtime: str, _account: str) -> list[dict[str, Any]]:
        reached.set()
        await go.wait()
        return []

    monkeypatch.setattr(desk.book, "_working", slow)
    desk.asked.clear()
    signing = asyncio.create_task(desk.book.sign_in(KIND, account.id))
    await reached.wait()
    checking = asyncio.create_task(desk.book.check(KIND, account.id))
    # It stands in line behind that, and has asked nobody.
    async with asyncio.timeout(20):
        while not desk.book._change_of(KIND, account.id)._waiters:
            await asyncio.sleep(0)
    assert desk.asked == []
    desk.signs_in(account.id, person("b"))
    go.set()
    await signing
    if window:
        assert (await refusal(checking)).code == "account_busy"
        assert (await desk.book.account(KIND, account.id)).code == "account_unconfirmed"
        await desk.closes_window()
    else:
        await checking
    assert (await desk.book.account(KIND, account.id)).code == "account_other_person"


async def test_several_who_ask_at_once_get_one_answer(desk: Desk) -> None:
    account = await desk.added(person("a"))
    desk.asked.clear()
    first = asyncio.create_task(desk.book.check(KIND, account.id))
    second = asyncio.create_task(desk.book.check(KIND, account.id))
    while not desk.book._asking:
        await asyncio.sleep(0)
    first.cancel()
    assert (await second).state == "ok" and len(desk.asked) == 1


async def test_what_is_left_is_written_down_as_the_agent_tells_it(desk: Desk) -> None:
    account = await desk.added(person("a"))
    told = {"pools": [{"poolId": "p", "state": "available"}]}
    await desk.book.note_quota(KIND, account.id, told)
    written = (desk.root / "accounts.json").stat().st_mtime_ns
    assert (await desk.book.account(KIND, account.id)).quota == {"read_at": desk.now, "pools": POOLS}
    # The same again a moment later is not written.
    desk.now += 10
    await desk.book.note_quota(KIND, account.id, told)
    assert (desk.root / "accounts.json").stat().st_mtime_ns == written
    await desk.book.note_quota(KIND, account.id, {"pools": [{"poolId": "p", "state": "exhausted"}]})
    assert (await desk.book.account(KIND, account.id)).quota["pools"][0]["state"] == "exhausted"
    # What a process tells of is what it came across: what is known of the others stays, and a bare name says nothing.
    await desk.book.note_quota(KIND, account.id, {"pools": [{"poolId": "q", "state": "available"}, {"poolId": "r", "meters": []}]})
    assert [(pool["id"], pool["state"]) for pool in (await desk.book.account(KIND, account.id)).quota["pools"]] == [
        ("p", "exhausted"), ("q", "available"),
    ]
    # Nothing that tells nothing, and nothing for one that is gone.
    await desk.book.note_quota(KIND, account.id, {"pools": []})
    await desk.book.note_quota(KIND, "acc_00000000", told)
    assert (await desk.book.account(KIND, account.id)).quota["pools"][0]["state"] == "exhausted"


async def test_the_account_used_last_is_used_where_none_is_named(desk: Desk) -> None:
    account = await desk.added(person("a"))
    assert await desk.book.default(KIND) == OWN
    await desk.book.note_used(KIND, account.id)
    assert await desk.again().default(KIND) == account.id
    await desk.book.note_not_signed_in(KIND, account.id)
    # It is not gone over to another by itself.
    assert await desk.book.default(KIND) == account.id
    assert (await desk.book.account(KIND, account.id)).state == "needs_login"
    renamed = await desk.book.rename(KIND, account.id, "work")
    assert renamed.shown_name == "work" and (await desk.book.rename(KIND, account.id, "")).shown_name == "a@example.com"


def test_the_command_to_paste_keeps_what_a_shell_would_take_for_its_own() -> None:
    argv, variables = ("C:\\it's here\\agent.exe", "login"), {"A_HOME": "C:\\a $b"}
    assert command_line(argv, variables, windows=True) == "$env:A_HOME = 'C:\\a $b'; & 'C:\\it''s here\\agent.exe' 'login'"
    assert command_line(("/a b/agent", "login"), {"A_HOME": "/x y"}, windows=False) == "A_HOME='/x y' '/a b/agent' login"
    # What would take the place of the account is taken away, but for what is set here itself.
    more = {"without": ("A_KEY", "A_HOME", "A_DB")}
    assert command_line(("agent",), {"A_HOME": "x"}, **more, windows=True) == (
        "Remove-Item Env:A_KEY, Env:A_DB -ErrorAction SilentlyContinue; $env:A_HOME = 'x'; & 'agent'"
    )
    assert command_line(("agent",), {"A_HOME": "x"}, **more, windows=False) == "env -u A_KEY -u A_DB A_HOME=x agent"


@pytest.mark.parametrize("change", ["sign_in", "change_key", "remove"])
async def test_an_account_something_came_to_work_with_meanwhile_is_left_as_it_is(desk: Desk, change: str) -> None:
    """Nothing is at work with it as it is looked at, and something is as its processes are to be ended."""
    account = await desk.book.add_key(KIND, {"key": "one"}) if change == "change_key" else await desk.added(person("a"))
    before, windows = await desk.book.accounts(KIND), len(desk.windows)
    desk.came_to_work = True
    more = ({"key": "two"},) if change == "change_key" else ()
    assert (await refusal(getattr(desk.book, change)(KIND, account.id, *more))).code == "account_in_use"
    assert await desk.book.accounts(KIND) == before and len(desk.windows) == windows
    assert (await desk.book.environment(KIND, account.id)).get("FAKE_KEY") == ("one" if change == "change_key" else None)


async def test_what_is_started_while_an_account_is_changed_goes_by_what_it_is_then(desk: Desk) -> None:
    account = await desk.book.add_key(KIND, {"key": "one"})
    started: list[asyncio.Task[Any]] = []

    async def starts() -> None:
        started.append(asyncio.create_task(desk.book.environment(KIND, account.id)))
        await asyncio.sleep(0.02)

    desk.on_let_go = starts
    await desk.book.change_key(KIND, account.id, {"key": "two"})
    assert (await started[0])["FAKE_KEY"] == "two"
    await desk.book.remove(KIND, account.id)
    assert (await refusal(started[1])).code == "account_gone"


@pytest.mark.integration_serial
@pytest.mark.parametrize("late", [False, True])
async def test_two_accounts_of_one_kind_are_asked_at_once_and_each_says_its_own(tmp_path: Path, late: bool) -> None:
    """Also where it does not know yet when it is asked, and tells it a moment later, as Codex does."""
    from nekopower.acp.standing import ask

    desk = Desk(
        tmp_path / "accounts", ask=ask,
        find=lambda runtime: Found(command=(sys.executable, str(FAKE)), path=str(FAKE)),
        environment=lambda: {**os.environ, "FAKE_ACP_HOME": str(tmp_path / "home")},
    )
    desk.has_windows = False
    names = {}
    for name in ("a", "b"):
        begun = await desk.book.add_subscription(KIND, understood=True)
        names[begun.account.id] = f"{name}@example.com"
        if late:
            (desk.directory(begun.account.id) / "late").touch()
        (desk.directory(begun.account.id) / "who.json").write_text(
            json.dumps({"state": "authenticated", "accounts": [{"email": names[begun.account.id]}]}), encoding="utf-8",
        )
    checked = await asyncio.gather(*(desk.book.check(KIND, account_id) for account_id in names))
    assert {account.id: (account.state, account.identity.email) for account in checked} == {
        account_id: ("ok", address) for account_id, address in names.items()
    }
    await desk.book.close()


async def test_an_account_is_not_held_while_somebody_signs_in_or_is_being_asked_about(desk: Desk) -> None:
    begun = await desk.book.add_subscription(KIND, understood=True)

    async def hold() -> None:
        async with desk.book.held(KIND, begun.account.id):
            pass

    assert (await refusal(hold())).code == "account_busy"
    desk.signs_in(begun.account.id, Standing(state="ok", identity=Identity(email="a@example.com")))
    await desk.closes_window()
    await hold()
    asking = asyncio.ensure_future(desk.book.check(KIND, begun.account.id))
    while not desk.book._asking:
        await asyncio.sleep(0)
    assert (await refusal(hold())).code == "account_busy"
    await asking
    await hold()


async def test_an_account_somebody_signs_in_as_in_their_own_terminal_is_not_held_either(desk: Desk) -> None:
    desk.has_windows = False
    begun = await desk.book.add_subscription(KIND, understood=True)

    async def hold() -> None:
        async with desk.book.held(KIND, begun.account.id):
            pass

    assert not begun.window and (await refusal(hold())).code == "account_busy"
    # Nobody waits for it for ever.
    desk.now += account_book.SIGN_IN_SECONDS + 1
    await hold()


async def test_a_kind_that_is_signed_in_to_from_within_can_have_several_accounts(tmp_path: Path) -> None:
    from dataclasses import replace

    desk = Desk(tmp_path / "accounts", ways={KIND: replace(WAYS, sign_in=(), sign_in_then="/auth")}.get)
    try:
        begun = await desk.book.add_subscription(KIND, understood=True)
        # It is opened as it is, and the user is told what to say to it there.
        assert begun.window and desk.windows[0].argv == ("agent",) and begun.then == "/auth"
        assert (await desk.book.own_sign_in(KIND))["then"] == "/auth"
    finally:
        await desk.book.close()
