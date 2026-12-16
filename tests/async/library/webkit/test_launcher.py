# Copyright (c) Microsoft Corporation.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
# http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Port of tests/library/webkit/launcher.spec.ts."""

from typing import Any, AsyncGenerator, Awaitable, Callable, Dict, Tuple

import pytest

from playwright.async_api import Browser, BrowserContext, BrowserType, Page, expect

pytestmark = pytest.mark.only_browser("webkit")


@pytest.fixture(autouse=True)
def skip_frozen_webkit(is_frozen_webkit: bool) -> None:
    if is_frozen_webkit:
        pytest.skip("Launch settings require a recent WebKit build")


@pytest.fixture(scope="session")
def launch_arguments(launch_arguments: Dict[str, Any]) -> Dict[str, Any]:
    return {**launch_arguments, "webkit_settings": {"TabsToLinks": True}}


@pytest.fixture(scope="session")
async def browser(
    browser_type: BrowserType, launch_arguments: Dict[str, Any]
) -> AsyncGenerator[Browser, None]:
    browser = await browser_type.launch(**launch_arguments)
    yield browser
    await browser.close()


@pytest.mark.parametrize("tabs_to_links", [True, False])
async def test_BT_109_should_links_when_tabbing_on_the_initial_page_of_a_persistent_context(
    launch_persistent: Callable[..., Awaitable[Tuple[BrowserContext, Page]]],
    tabs_to_links: bool,
) -> None:
    _, page = await launch_persistent(webkit_settings={"TabsToLinks": tabs_to_links})
    await page.set_content('<input><a href="#">Link</a><input>')
    await page.get_by_role("textbox").first.focus()
    await page.keyboard.press("Tab")
    await expect(
        page.get_by_role("link") if tabs_to_links else page.get_by_role("textbox").last
    ).to_be_focused()


async def test_BT_110_should_tab_through_buttons_and_links_when_the_browser_opts_in(
    page: Page,
) -> None:
    await check_tab_focus(page)


async def check_tab_focus(page: Page) -> None:
    await page.set_content(
        """
    <button>First</button>
    <button>Second</button>
    <a href="#">Link</a>
    <script>
      document.addEventListener('keydown', event => {
        if (event.key === 'Tab')
          document.body.dataset.tabAltKey = String(event.altKey);
      });
    </script>
  """
    )
    first = page.get_by_role("button", name="First")
    second = page.get_by_role("button", name="Second")
    link = page.get_by_role("link", name="Link")
    await first.focus()
    await page.keyboard.press("Tab")
    await expect(second).to_be_focused()
    await expect(page.locator("body")).to_have_attribute("data-tab-alt-key", "false")
    await page.keyboard.press("Tab")
    await expect(link).to_be_focused()
    await page.keyboard.press("Shift+Tab")
    await expect(second).to_be_focused()
