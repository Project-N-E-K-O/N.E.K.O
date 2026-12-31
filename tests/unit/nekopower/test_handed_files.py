# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""The files a task agent hands over besides pictures (``nekopower.host.handed_files``), up to what a page has of them."""

from __future__ import annotations

import asyncio
import io
import json
import shutil
from pathlib import Path
from typing import Any

import httpx2 as httpx
import pytest
from fastapi import FastAPI
from PIL import Image

from app.agent_server.api_console import TOKEN_HEADER, build_console_router
from config import nekopower_settings as settings
from nekopower.host import handed_files
from nekopower.host.handed_files import collect_handed_files, kind_of, read_handed_file, view_of
from nekopower.host.reports import Reporter
from nekopower.host.service import NekoPowerHost
from nekopower.host.task_agents.manager import TaskAgentManager
from tests.unit.test_document_view import docx, p, packed, xlsx

PDF = b"%PDF-1.7\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF"
DOCX = docx(p("Boxes: 37"))
XLSX = xlsx({"Offers": '<sheetData><row><c r="A1"><v>1280</v></c></row></sheetData>'})
OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + bytes(64)
LOCKED = OLE + "EncryptedPackage".encode("utf-16-le")


def picture(color: str = "red") -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (8, 8), color).save(out, format="PNG")
    return out.getvalue()


def names(files: list[Any]) -> list[str]:
    return [file.filename for file in files]


# -- which files are taken ----------------------------------------------------------------------------


@pytest.mark.parametrize(("name", "data", "kind"), [
    ("合同.pdf", PDF, "pdf"), ("list.DOCX", DOCX, "docx"), ("a.xlsx", XLSX, "xlsx"), ("a.pptx", packed({"ppt/presentation.xml": "<a/>"}), "pptx"),
    ("a.docx", LOCKED, "locked"), ("a.xlsx", LOCKED, "locked"),
    ("a.zip", packed({"b.txt": "x"}), "closed"), ("old.doc", OLE, "closed"), ("old.xls", OLE, "closed"),
    ("a.csv", "房间,箱数\n".encode("gb18030"), "table"), ("a.tsv", b"a\tb", "table"), ("a.md", b"# a", "markdown"),
    ("a.txt", "\ufeffa".encode("utf-16"), "text"), ("page.html", b"<script>alert(1)</script>", "text"), ("a.svg", b"<svg/>", "text"),
    ("log.log", b"\x1b[31mred\x1b[0m\r\n", "text"), ("empty-ish.json", b"{}", "text"),
])
def test_a_file_is_taken_for_what_it_is(name, data, kind):
    found = kind_of(name, data)
    assert found is not None and found[0] == kind
    # Nothing in it is ever told to be a page or a script.
    assert found[1] not in {"text/html", "image/svg+xml", "application/javascript"}


@pytest.mark.parametrize(("name", "data"), [
    ("tool.pdf", b"MZ" + PDF), ("tool.docx", b"MZ\x90\x00"), ("tool.txt", b"MZ\x90\x00\x03\x00"), ("tool.zip", b"MZ"), ("tool.exe", b"MZ"),
    ("list.docx", packed({"b.txt": "x"})), ("list.docx", XLSX), ("list.xlsx", DOCX), ("a.docx", OLE), ("old.doc", DOCX), ("a.zip", OLE),
    ("macro.docx", packed({"word/document.xml": "<a/>", "word/vbaProject.bin": b"x"})), ("macro.docm", DOCX),
    ("a.csv", b"a,b\x00"), ("a.pdf", DOCX), ("noname", b"text"), ("a.mp3", b"ID3"), ("a.pdf", b""),
])
def test_one_that_is_not_what_it_says_is_not_taken(name, data):
    assert kind_of(name, data) is None


def test_a_zip_that_unpacks_to_too_much_is_no_document(monkeypatch):
    from utils import document_parser

    monkeypatch.setattr(document_parser, "MAX_ZIP_UNCOMPRESSED_BYTES", 10_000)
    assert kind_of("a.docx", packed({"word/document.xml": "<a/>", "word/x.xml": "0" * 20_000})) is None


def test_only_what_lies_in_its_own_directories_is_collected(tmp_path):
    outputs, work, outside = tmp_path / "outputs", tmp_path / "work", tmp_path / "outside"
    for folder in (outputs, work, outside):
        folder.mkdir()
    (outputs / "合同 v2.pdf").write_bytes(PDF)
    (work / "list.docx").write_bytes(DOCX)
    (outputs / "map.png").write_bytes(picture())
    (outputs / "tool.pdf").write_bytes(b"MZ")
    (outputs / "empty.txt").write_bytes(b"")
    (outside / "secret.txt").write_bytes(b"secret")
    (work / "folder.txt").mkdir()
    linked = work / "linked.txt"
    try:
        linked.symlink_to(outside / "secret.txt")
    except OSError:
        linked = None  # Not allowed to make one here.
    named = [
        "outputs/合同 v2.pdf", str(outputs / "合同 v2.pdf"), "list.docx", "map.png", "tool.pdf", "empty.txt", "folder.txt", "gone.txt", "  ",
        str(outside / "secret.txt"), "../outside/secret.txt", "list.docx:hidden", "https://example.invalid/a.pdf", *([str(linked)] if linked else []),
    ]
    files, refused = collect_handed_files(explicit_paths=named, allowed_roots=[work, outputs])
    assert names(files) == ["合同 v2.pdf", "list.docx"]
    assert [file.size_bytes for file in files] == [len(PDF), len(DOCX)]
    why = dict(refused)
    assert why["tool.pdf"] == "unsupported_kind" and why["empty.txt"] == "empty_file"
    assert why[str(outside / "secret.txt")] == why["../outside/secret.txt"] == why["folder.txt"] == why["gone.txt"] == "outside_approved_roots"
    assert why["list.docx:hidden"] == "invalid_path"
    # A picture is another one's to take: it was not refused.
    assert "map.png" not in why
    if linked:
        assert why[str(linked)] == "outside_approved_roots"


def test_no_more_and_none_larger_than_that_is_collected(tmp_path):
    for at in range(4):
        (tmp_path / f"{at}.txt").write_bytes(bytes([65 + at]) * 10)
    (tmp_path / "large.txt").write_bytes(b"x" * 11)
    given = ["large.txt", *(f"{at}.txt" for at in range(4))]
    files, refused = collect_handed_files(explicit_paths=given, allowed_roots=[tmp_path], max_bytes=10, max_count=3)
    assert names(files) == ["0.txt", "1.txt", "2.txt"]
    assert dict(refused) == {"large.txt": "too_large", "3.txt": "max_count_exceeded"}
    assert (settings.TASK_AGENT_HANDED_MAX_COUNT, settings.TASK_AGENT_HANDED_FILE_MAX_BYTES) == (8, 20 * 1024 * 1024)
    assert settings.TASK_AGENT_MEDIA_ARTIFACT_MAX_COUNT < settings.TASK_AGENT_HANDED_MAX_COUNT


# -- what a page has of one ----------------------------------------------------------------------------


@pytest.mark.parametrize(("name", "data", "shows"), [
    ("a.pdf", PDF, {"kind": "pdf"}),
    ("a.docx", DOCX, {"kind": "document", "blocks": [{"type": "paragraph", "runs": [{"text": "Boxes: 37"}]}], "truncated": False}),
    ("a.xlsx", XLSX, {"kind": "sheets", "sheets": [{"name": "Offers", "rows": [[{"text": "1280", "number": True}]], "truncated": False}], "truncated": False}),
    ("a.csv", "箱,1".encode("gb18030"), {"kind": "sheets", "sheets": [{"name": "", "rows": [["箱", {"text": "1", "number": True}]], "truncated": False}], "truncated": False}),
    ("a.html", b"<b>x</b>", {"kind": "text", "text": "<b>x</b>", "truncated": False}),
    ("a.md", b"# x", {"kind": "markdown", "text": "# x", "truncated": False}),
    ("a.zip", packed({"b": "x"}), {"kind": "closed", "why": "kind"}),
    ("a.docx", LOCKED, {"kind": "closed", "why": "locked"}),
    ("a.docx", packed({"word/document.xml": "<w:document"}), {"kind": "closed", "why": "broken"}),
    # It says of itself that it is written in what nothing is written in.
    *(
        (name, packed({part: '<?xml version="1.0" encoding="no-such-encoding"?><a/>', **more}), {"kind": "closed", "why": "broken"})
        for name, part, more in (
            ("a.docx", "word/document.xml", {}), ("a.xlsx", "xl/workbook.xml", {}),
            ("a.pptx", "ppt/slides/slide1.xml", {"ppt/presentation.xml": "<a/>"}),
        )
    ),
])
def test_what_is_shown_of_a_file(name, data, shows):
    kind = kind_of(name, data)
    assert kind is not None and view_of(name, data, kind[0]) == shows


def test_a_file_that_unpacks_to_too_much_is_said_to_be_large_and_not_broken(monkeypatch):
    from utils import document_parser

    monkeypatch.setattr(document_parser, "MAX_XML_MEMBER_BYTES", 5_000)
    for name, data in (("a.docx", docx(p("x") * 200)), ("a.xlsx", xlsx({"a": "<sheetData>" + "<row/>" * 2_000 + "</sheetData>"}))):
        kind = kind_of(name, data)
        assert kind is not None and view_of(name, data, kind[0]) == {"kind": "closed", "why": "large"}


def test_of_a_long_text_the_beginning_is_shown(monkeypatch):
    monkeypatch.setattr(handed_files, "TASK_AGENT_HANDED_FILE_VIEW_MAX_CHARS", 3)
    assert view_of("a.txt", b"12345", "text") == {"kind": "text", "text": "123", "truncated": True}


def test_a_file_that_is_another_one_by_now_is_not_given_for_the_one_that_was(tmp_path):
    kept = tmp_path / "a.txt"
    kept.write_bytes(b"one")
    [file], _ = collect_handed_files(explicit_paths=["a.txt"], allowed_roots=[tmp_path])
    entry = file.to_dict()
    assert read_handed_file(entry, allowed_roots=[tmp_path]) == (b"one", "text")
    assert handed_files.file_stands(entry, [tmp_path]) and handed_files.folder_of(entry, [tmp_path]) == (tmp_path.resolve(), True)
    for now in (b"two", b"longer", b""):
        kept.write_bytes(now)
        assert read_handed_file(entry, allowed_roots=[tmp_path]) == "changed"
    assert not handed_files.file_stands(entry, [tmp_path]) and handed_files.folder_of(entry, [tmp_path]) == (tmp_path.resolve(), False)
    kept.write_bytes(b"one")
    # What is on record is not taken at its word: where it lies is looked at again.
    assert read_handed_file(entry, allowed_roots=[tmp_path / "elsewhere"]) == "gone"
    assert handed_files.folder_of(entry, [tmp_path / "elsewhere"]) == (None, False)
    kept.unlink()
    assert read_handed_file(entry, allowed_roots=[tmp_path]) == "gone"
    assert handed_files.folder_of(entry, [tmp_path]) == (None, False) and not handed_files.file_stands(entry, [tmp_path])


# -- from the report to the page -----------------------------------------------------------------------


class Desk:
    """A host with one commission at work, the end of its run as its task agent's report brings it, and the console's routes."""

    def __init__(self, host: NekoPowerHost, folder: Path) -> None:
        self.host, self.folder = host, folder
        self.outputs, self.work = folder / "session" / "outputs", folder / "work"
        self.outputs.mkdir(parents=True)
        self.work.mkdir()
        self.shown: list[Path] = []
        app = FastAPI()

        async def get_host() -> NekoPowerHost:
            return host

        app.include_router(build_console_router(get_host, lambda: "tok", open_directory=self.shown.append))
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test", headers={TOKEN_HEADER: "tok"})
        self.manager = TaskAgentManager.__new__(TaskAgentManager)
        self.manager._ledger, self.manager._reporter, self.manager._paths = host.ledger, Reporter(host.ledger), host.paths
        self.manager._tainted_commissions, self.manager._tainted_sessions = set(), set()
        self.manager._looked = lambda read, **_what: read()
        self.manager._reported, self.manager._settles, self.manager._refusals = {}, {}, {}
        self.manager._being_put_down = {}

    async def begin(self) -> str:
        commission, _ = await self.host.ledger.create(
            lanlan_name="Lan", title="t", dispatch_text="t", source="dispatch", route="task_agent",
            workdir=str(self.work), session_dir=str(self.outputs.parent),
        )
        await self.host.ledger.transition(commission.id, "working")
        self.at = commission.id
        return commission.id

    async def report(self, *handed: str, became: str = "done", **more: Any) -> None:
        assert await self.manager._end(self.at, became, reason="reported", text="Written.", report_artifacts=handed, **more)

    async def listed(self) -> list[dict[str, Any]]:
        return (await self.client.get(f"/console/commissions/{self.at}/artifacts")).json()["items"]

    async def get(self, item: str, what: str) -> httpx.Response:
        return await self.client.get(f"/console/commissions/{self.at}/artifacts/{item}/{what}")


@pytest.fixture
async def desk(tmp_path):
    host = NekoPowerHost(root=tmp_path / "nekopower")
    await host.ledger.open()
    made = Desk(host, tmp_path)
    try:
        await made.begin()
        yield made
    finally:
        await made.client.aclose()
        await host.shutdown()


async def test_the_page_has_the_files_and_the_chat_only_the_pictures(desk):
    (desk.outputs / "map.png").write_bytes(picture())
    (desk.outputs / "合同.pdf").write_bytes(PDF)
    (desk.work / "清单.docx").write_bytes(DOCX)
    (desk.work / "notes.html").write_bytes(b"<script>alert(1)</script>")
    await desk.report("outputs/合同.pdf", "清单.docx", "outputs/map.png", "notes.html")
    items = await desk.listed()
    # The pictures first, so that each of them has the number it has in the chat.
    assert [(item["name"], item["exists"], item["size_bytes"]) for item in items] == [
        ("map.png", True, len(picture())), ("合同.pdf", True, len(PDF)), ("清单.docx", True, len(DOCX)), ("notes.html", True, 25),
    ]
    assert [bool(item["preview_url"]) for item in items] == [True, True, False, False]
    assert "path" not in json.dumps(items)
    [told] = await desk.host.ledger.outbox_pending()
    assert [item["filename"] for item in told.payload["media_artifacts"]] == ["map.png"]
    _map, contract, plan, page = (item["artifact_id"] for item in items)

    given = await desk.get(contract, "content")
    assert (given.status_code, given.content, given.headers["content-type"]) == (200, PDF, "application/pdf")
    assert given.headers["x-content-type-options"] == "nosniff"
    assert given.headers["content-security-policy"] == "default-src 'none'; sandbox"
    assert (await desk.get(contract, "view")).json() == {"success": True, "kind": "pdf"}
    # Of any other file there is what was read out of it, and never the file.
    for item in (plan, page):
        assert (await desk.get(item, "content")).status_code == 404
    assert (await desk.get(plan, "view")).json()["blocks"][0]["runs"] == [{"text": "Boxes: 37"}]
    seen = await desk.get(page, "view")
    assert seen.headers["content-type"] == "application/json" and seen.json()["kind"] == "text"

    opened = await desk.client.post(f"/console/commissions/{desk.at}/artifacts/{plan}/open-folder")
    assert opened.status_code == 200 and desk.shown == [desk.work.resolve()]


async def test_a_file_alone_does_not_say_that_a_picture_is_shown(desk):
    (desk.outputs / "合同.pdf").write_bytes(PDF)
    await desk.report("合同.pdf")
    [told] = await desk.host.ledger.outbox_pending()
    assert "media_artifacts" not in told.payload and not told.payload.get("output_hint")
    assert [item["name"] for item in await desk.listed()] == ["合同.pdf"]


async def test_no_more_than_eight_are_handed_over_pictures_and_all(desk):
    for at in range(5):
        (desk.outputs / f"{at}.png").write_bytes(picture(f"#0000{at}0"))
        (desk.outputs / f"{at}.txt").write_bytes(b"%d" % at)
    await desk.report(*(f"{at}.txt" for at in range(5)), *(f"{at}.png" for at in range(5)))
    assert [item["name"] for item in await desk.listed()] == ["0.png", "1.png", "2.png", "3.png", "0.txt", "1.txt", "2.txt", "3.txt"]


async def test_what_was_handed_over_before_can_be_had_and_what_is_gone_or_changed_says_so(desk):
    (desk.outputs / "one.docx").write_bytes(DOCX)
    await desk.report("one.docx", became="blocked")
    [first] = [item["artifact_id"] for item in await desk.listed()]
    await desk.host.ledger.transition(desk.at, "working")
    (desk.outputs / "two.pdf").write_bytes(PDF)
    await desk.report("two.pdf")
    [second] = [item["artifact_id"] for item in await desk.listed()]
    assert (await desk.get(first, "view")).json()["kind"] == "document"
    assert (await desk.get(second, "content")).content == PDF

    (desk.outputs / "one.docx").write_bytes(docx(p("another")))
    assert (await desk.get(first, "view")).json() == {"success": True, "kind": "closed", "why": "changed"}
    (desk.outputs / "one.docx").unlink()
    assert (await desk.get(first, "view")).json() == {"success": True, "kind": "closed", "why": "gone"}
    refused = await desk.client.post(f"/console/commissions/{desk.at}/artifacts/{first}/open-folder")
    assert (refused.status_code, refused.json()["detail"]["code"], desk.shown) == (404, "place_missing", [])
    (desk.outputs / "two.pdf").write_bytes(PDF + b" ")
    assert (await desk.get(second, "content")).status_code == 404
    assert (await desk.listed())[0]["exists"] is False


async def test_the_same_file_from_two_places_is_had_from_the_one_that_is_there(desk):
    for folder in (desk.outputs, desk.work):
        (folder / "a.docx").write_bytes(DOCX)
    await desk.report(str(desk.work / "a.docx"), became="blocked")
    [item] = [each["artifact_id"] for each in await desk.listed()]
    await desk.host.ledger.transition(desk.at, "working")
    await desk.report(str(desk.outputs / "a.docx"))
    assert [each["artifact_id"] for each in await desk.listed()] == [item]
    (desk.outputs / "a.docx").unlink()
    assert (await desk.get(item, "view")).json()["kind"] == "document"
    # The list says the same of it.
    assert [each["exists"] for each in await desk.listed()] == [True]
    assert (await desk.client.post(f"/console/commissions/{desk.at}/artifacts/{item}/open-folder")).status_code == 200
    assert desk.shown == [desk.work.resolve()]


async def test_the_folder_is_that_of_the_one_that_is_shown(desk):
    for folder in (desk.outputs, desk.work):
        (folder / "a.docx").write_bytes(DOCX)
    await desk.report(str(desk.work / "a.docx"), became="blocked")
    await desk.host.ledger.transition(desk.at, "working")
    await desk.report(str(desk.outputs / "a.docx"))
    [item] = [each["artifact_id"] for each in await desk.listed()]
    url = f"/console/commissions/{desk.at}/artifacts/{item}/open-folder"
    # The last one is another file by now: the one before it is what is shown.
    (desk.outputs / "a.docx").write_bytes(docx(p("another")))
    assert (await desk.get(item, "view")).json()["kind"] == "document"
    await desk.client.post(url)
    (desk.work / "a.docx").write_bytes(docx(p("another")))
    assert (await desk.get(item, "view")).json()["why"] == "changed"
    await desk.client.post(url)
    assert desk.shown == [desk.work.resolve(), desk.outputs.resolve()]
    # The last one is gone altogether, and the one before it is there: it can be gone to, and that is said.
    (desk.outputs / "a.docx").unlink()
    assert (await desk.get(item, "view")).json()["why"] == "changed"
    await desk.client.post(url)
    assert desk.shown[-1] == desk.work.resolve()
    (desk.work / "a.docx").unlink()
    assert (await desk.get(item, "view")).json()["why"] == "gone"


async def test_a_file_that_is_there_and_cannot_be_read_is_not_said_to_be_gone(desk, monkeypatch):
    for folder in (desk.outputs, desk.work):
        (folder / "a.docx").write_bytes(DOCX)
    await desk.report(str(desk.work / "a.docx"), became="blocked")
    await desk.host.ledger.transition(desk.at, "working")
    await desk.report(str(desk.outputs / "a.docx"))
    [item] = [each["artifact_id"] for each in await desk.listed()]
    read = handed_files.read_regular_file_bounded
    held = (desk.outputs / "a.docx").resolve()
    monkeypatch.setattr(handed_files, "read_regular_file_bounded", lambda path, **given: (None, "unreadable") if path == held else read(path, **given))
    # The one before it can be read.
    assert (await desk.get(item, "view")).json()["kind"] == "document"
    (desk.work / "a.docx").unlink()
    assert (await desk.get(item, "view")).json() == {"success": True, "kind": "closed", "why": "broken"}
    (desk.work / "a.docx").write_bytes(docx(p("another")))
    assert (await desk.get(item, "view")).json()["why"] == "changed"
    (desk.work / "a.docx").unlink()
    held.unlink()
    assert (await desk.get(item, "view")).json()["why"] == "gone"


async def test_the_same_bytes_under_another_kind_of_name_are_another_file(desk):
    (desk.outputs / "a.txt").write_bytes(b"# x")
    (desk.outputs / "a.md").write_bytes(b"# x")
    await desk.report("a.txt", became="blocked")
    [text] = [each["artifact_id"] for each in await desk.listed()]
    await desk.host.ledger.transition(desk.at, "working")
    await desk.report("a.md")
    [drawn] = [each["artifact_id"] for each in await desk.listed()]
    assert [(await desk.get(item, "view")).json()["kind"] for item in (text, drawn)] == ["text", "markdown"]


async def test_of_two_places_the_one_it_was_handed_over_from_last_is_shown(desk):
    for folder in (desk.outputs, desk.work):
        (folder / "a.docx").write_bytes(DOCX)
    for folder, became in ((desk.outputs, "blocked"), (desk.work, "blocked"), (desk.outputs, "done")):
        await desk.report(str(folder / "a.docx"), became=became)
        if became == "blocked":
            await desk.host.ledger.transition(desk.at, "working")
    [item] = [each["artifact_id"] for each in await desk.listed()]
    await desk.client.post(f"/console/commissions/{desk.at}/artifacts/{item}/open-folder")
    assert desk.shown == [desk.outputs.resolve()]


async def test_a_picture_that_cannot_be_fetched_says_that_it_is_gone(desk):
    (desk.outputs / "map.png").write_bytes(picture())
    await desk.report("map.png")
    [item] = [each["artifact_id"] for each in await desk.listed()]
    assert (await desk.get(item, "view")).json() == {"success": True, "kind": "picture"}
    (desk.outputs / "map.png").unlink()
    assert (await desk.get(item, "view")).json() == {"success": True, "kind": "closed", "why": "gone"}


async def test_a_file_that_was_handed_over_time_and_again_is_read_once(desk, monkeypatch):
    (desk.outputs / "one.docx").write_bytes(DOCX)
    for became in ("blocked", "blocked", "done"):
        await desk.report("one.docx", became=became)
        if became == "blocked":
            await desk.host.ledger.transition(desk.at, "working")
    [item] = [each["artifact_id"] for each in await desk.listed()]
    (desk.outputs / "one.docx").write_bytes(docx(p("another")))
    read, reads = handed_files.read_handed_file, []
    monkeypatch.setattr(handed_files, "read_handed_file", lambda entry, **given: reads.append(entry["path"]) or read(entry, **given))
    assert (await desk.get(item, "view")).json()["why"] == "changed"
    assert len(reads) == 1


async def test_nothing_is_had_by_an_id_it_never_had(desk):
    (desk.outputs / "one.docx").write_bytes(DOCX)
    await desk.report("one.docx")
    for item, status in (("a0-0000000000000000", 404), ("%E7%BB%93", 400), ("a" * 129, 400), ("..%2F..", 404)):
        assert (await desk.get(item, "view")).status_code == status, item
        assert (await desk.client.post(f"/console/commissions/{desk.at}/artifacts/{item}/open-folder")).status_code == status, item
    assert (await desk.client.get("/console/commissions/none/artifacts/a0-1/view")).status_code == 404
    assert desk.shown == []


async def test_a_file_of_a_worktree_is_kept_under_its_own_name_when_that_goes(desk):
    tree = desk.folder / "tree"
    tree.mkdir()
    (tree / "报告 终稿.docx").write_bytes(DOCX)
    await desk.report(str(tree / "报告 终稿.docx"), report_allowed_roots=(str(tree),), ephemeral_roots=(str(tree),))
    await asyncio.to_thread(shutil.rmtree, tree)
    [item] = await desk.listed()
    assert (item["name"], item["exists"]) == ("报告 终稿.docx", True)
    assert (await desk.get(item["artifact_id"], "view")).json()["kind"] == "document"
    folder = await desk.host.commission_artifact_folder(desk.at, item["artifact_id"])
    assert [each.name for each in folder.iterdir()] == ["报告 终稿.docx"]


@pytest.mark.parametrize("trouble", ["slow", "broken"])
async def test_the_pictures_go_on_without_the_files(desk, monkeypatch, trouble):
    async def collect(**_given: Any) -> Any:
        if trouble == "broken":
            raise OSError("no")
        await asyncio.sleep(30)

    monkeypatch.setattr(handed_files, "acollect_handed_files", collect)
    monkeypatch.setattr(settings, "TASK_AGENT_MEDIA_ARTIFACT_COLLECT_TIMEOUT_SECONDS", 1.0)
    (desk.outputs / "map.png").write_bytes(picture())
    await desk.report("map.png", "a.pdf")
    assert [item["name"] for item in await desk.listed()] == ["map.png"]


def test_the_model_is_told_what_the_host_takes():
    from config.prompts.prompts_nekopower_tools import REPORT_ARTIFACTS_PARAMETER

    said = REPORT_ARTIFACTS_PARAMETER["description"]
    assert f"at most {settings.TASK_AGENT_HANDED_MAX_COUNT}." in said
    assert f"at most {settings.TASK_AGENT_MEDIA_ARTIFACT_MAX_COUNT})" in said
    for word in ("PDF", "Word", "Excel", "PowerPoint", "CSV", "text", "zip"):
        assert word in said
