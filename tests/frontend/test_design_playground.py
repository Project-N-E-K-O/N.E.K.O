"""The design playground also works from an unbuilt, offline checkout."""

from pathlib import Path

import pytest
from playwright.sync_api import Page


PLAYGROUND = Path(__file__).resolve().parents[2] / "docs/design/ui-overhaul/playground/index.html"


@pytest.mark.frontend
def test_playground_switches_settings_sources_from_file_without_network(page: Page) -> None:
    errors = []
    network = []
    page.on("pageerror", lambda error: errors.append(str(error)))

    def reject_network(route):
        network.append(route.request.url.split("?", 1)[0])
        route.abort()

    page.route("http://**/*", reject_network)
    page.route("https://**/*", reject_network)
    page.goto(PLAYGROUND.as_uri())

    for source, provider in (("shell", "fake-shell"), ("memory", "playground-memory"), ("shell", "fake-shell")):
        source_button = page.locator(f'#pg-source [data-source="{source}"]')
        if source_button.get_attribute("aria-pressed") != "true":
            source_button.click()
        assert source_button.get_attribute("aria-pressed") == "true"
        page.locator("#pg-settings-stage .nk-set-scrim").wait_for(state="visible")
        assert page.evaluate("NekoSettingsStore.provider") == provider
        assert page.evaluate("NekoSettingsStore.has('proactiveChatEnabled')")
        assert page.evaluate("NekoSettingsStore.has('hotkeys')") == (source == "shell")

    assert not errors
    assert not network
