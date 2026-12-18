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

"""Port of tests/library/popup.spec.ts."""


import asyncio
from typing import Any, Dict, List, Optional

import pytest

from playwright.async_api import Browser, Error, Page, Route
from tests.server import Server
from tests.utils import TARGET_CLOSED_ERROR_MESSAGE


async def test_PO_014_should_inherit_user_agent_from_browser_context_smoke(
    browser: Browser, server: Server, is_frozen_webkit: bool
) -> None:
    if is_frozen_webkit:
        pytest.skip("frozen WebKit")

    context = await browser.new_context(user_agent="hey")
    page = await context.new_page()
    await page.goto(server.EMPTY_PAGE)
    await page.set_content(
        '<a target=_blank rel=noopener href="/popup/popup.html">link</a>'
    )
    request_task = asyncio.create_task(server.wait_for_request("/popup/popup.html"))
    async with context.expect_page() as popup_info:
        await page.click("a")
    popup = await popup_info.value
    await popup.wait_for_load_state("domcontentloaded")
    user_agent = await popup.evaluate("() => window['initialUserAgent']")
    request = await request_task
    await context.close()
    assert user_agent == "hey"
    assert request.getHeader("user-agent") == "hey"


async def test_PO_015_should_respect_routes_from_browser_context(
    browser: Browser, server: Server
) -> None:
    context = await browser.new_context()
    page = await context.new_page()
    await page.goto(server.EMPTY_PAGE)
    await page.set_content('<a target=_blank rel=noopener href="empty.html">link</a>')
    intercepted = False

    async def handle(route: Route) -> None:
        nonlocal intercepted
        asyncio.create_task(route.continue_())
        intercepted = True

    await context.route("**/empty.html", handle)
    async with context.expect_page():
        await page.click("a")
    await context.close()
    assert intercepted is True


async def test_PO_016_should_inherit_extra_headers_from_browser_context(
    browser: Browser, server: Server
) -> None:
    context = await browser.new_context(extra_http_headers={"foo": "bar"})
    page = await context.new_page()
    await page.goto(server.EMPTY_PAGE)
    request_task = asyncio.create_task(server.wait_for_request("/dummy.html"))
    await page.evaluate(
        "url => window['_popup'] = window.open(url)", server.PREFIX + "/dummy.html"
    )
    request = await request_task
    await context.close()
    assert request.getHeader("foo") == "bar"


async def test_PO_017_should_inherit_offline_from_browser_context(
    browser: Browser, server: Server
) -> None:
    context = await browser.new_context()
    page = await context.new_page()
    await page.goto(server.EMPTY_PAGE)
    await context.set_offline(True)
    online = await page.evaluate(
        """url => {
    const win = window.open(url);
    return win.navigator.onLine;
  }""",
        server.PREFIX + "/dummy.html",
    )
    await context.close()
    assert online is False


async def test_PO_018_should_inherit_http_credentials_from_browser_context(
    browser: Browser, server: Server
) -> None:
    server.set_auth("/title.html", "user", "pass")
    context = await browser.new_context(
        http_credentials={"username": "user", "password": "pass"}
    )
    page = await context.new_page()
    await page.goto(server.EMPTY_PAGE)
    async with page.expect_popup() as popup_info:
        await page.evaluate(
            "url => window['_popup'] = window.open(url)", server.PREFIX + "/title.html"
        )
    popup = await popup_info.value
    await popup.wait_for_load_state("domcontentloaded")
    assert await popup.title() == "Woof-Woof"
    await context.close()


async def test_PO_019_should_inherit_touch_support_from_browser_context(
    browser: Browser, server: Server
) -> None:
    context = await browser.new_context(
        viewport={"width": 400, "height": 500}, has_touch=True
    )
    page = await context.new_page()
    await page.goto(server.EMPTY_PAGE)
    has_touch = await page.evaluate(
        """() => {
    const win = window.open('');
    return 'ontouchstart' in win;
  }"""
    )
    await context.close()
    assert has_touch is True


async def test_PO_020_should_inherit_viewport_size_from_browser_context(
    browser: Browser, server: Server
) -> None:
    context = await browser.new_context(viewport={"width": 400, "height": 500})
    page = await context.new_page()
    await page.goto(server.EMPTY_PAGE)
    size = await page.evaluate(
        """() => {
    const win = window.open('about:blank');
    return { width: win.innerWidth, height: win.innerHeight };
  }"""
    )
    await context.close()
    assert size == {"width": 400, "height": 500}


async def test_PO_021_should_use_viewport_size_from_window_features(
    browser: Browser, server: Server
) -> None:
    context = await browser.new_context(viewport={"width": 700, "height": 700})
    page = await context.new_page()
    await page.goto(server.EMPTY_PAGE)
    async with page.expect_popup() as popup_info:
        size = await page.evaluate(
            """async () => {
      const win = window.open(window.location.href, 'Title', 'toolbar=no,location=no,directories=no,status=no,menubar=no,scrollbars=yes,resizable=yes,width=600,height=300,top=0,left=0');
      await new Promise(resolve => {
        const interval = window.builtins.setInterval(() => {
          if (win.innerWidth === 600 && win.innerHeight === 300) {
            window.builtins.clearInterval(interval);
            resolve();
          }
        }, 10);
      });
      return { width: win.innerWidth, height: win.innerHeight };
    }"""
        )
    popup = await popup_info.value
    await popup.set_viewport_size({"width": 500, "height": 400})
    await popup.wait_for_load_state()
    resized = await popup.evaluate(
        "() => ({ width: window.innerWidth, height: window.innerHeight })"
    )
    await context.close()
    assert size == {"width": 600, "height": 300}
    assert resized == {"width": 500, "height": 400}


async def test_PO_022_should_respect_routes_from_browser_context_when_using_window_open(
    browser: Browser, server: Server
) -> None:
    context = await browser.new_context()
    page = await context.new_page()
    await page.goto(server.EMPTY_PAGE)
    intercepted = False

    async def handle(route: Route) -> None:
        nonlocal intercepted
        asyncio.create_task(route.continue_())
        intercepted = True

    await context.route("**/empty.html", handle)
    async with page.expect_popup():
        await page.evaluate(
            "url => window['__popup'] = window.open(url)", server.EMPTY_PAGE
        )
    assert intercepted is True
    await context.close()


async def test_PO_029_should_load_subresources_of_an_about_blank_popup_when_the_opener_has_routes(
    browser: Browser, server: Server, browser_name: str
) -> None:
    if browser_name == "chromium":
        pytest.skip(
            "Subresources of an about:blank popup are paused on the opener target and never continued"
        )
    context = await browser.new_context()
    page = await context.new_page()
    await page.route("**/*", lambda route: route.continue_())
    await page.goto(server.EMPTY_PAGE)
    async with page.expect_popup() as popup_info:
        await page.evaluate(
            """url => window.open('').document.write(`<img src="${url}">`)""",
            server.PREFIX + "/pptr.png",
        )
    popup = await popup_info.value
    await popup.wait_for_function(
        "() => document.querySelector('img')?.naturalWidth > 0"
    )
    await context.close()


async def test_PO_023_browser_context_add_init_script_should_apply_to_an_in_process_popup(
    browser: Browser, server: Server
) -> None:
    context = await browser.new_context()
    await context.add_init_script("window['injected'] = 123")
    page = await context.new_page()
    await page.goto(server.EMPTY_PAGE)
    injected = await page.evaluate(
        """() => {
    const win = window.open('about:blank');
    return win['injected'];
  }"""
    )
    await context.close()
    assert injected == 123


async def test_PO_024_browser_context_add_init_script_should_apply_to_a_cross_process_popup(
    browser: Browser, server: Server
) -> None:
    context = await browser.new_context()
    await context.add_init_script("window['injected'] = 123")
    page = await context.new_page()
    await page.goto(server.EMPTY_PAGE)
    async with page.expect_popup() as popup_info:
        await page.evaluate(
            "url => window.open(url)", server.CROSS_PROCESS_PREFIX + "/title.html"
        )
    popup = await popup_info.value
    assert await popup.evaluate("injected") == 123
    await popup.reload()
    assert await popup.evaluate("injected") == 123
    await context.close()


async def test_PO_025_should_expose_function_from_browser_context(
    browser: Browser, server: Server
) -> None:
    context = await browser.new_context()
    messages: List[str] = []

    def add(a: int, b: int) -> int:
        messages.append("binding")
        return a + b

    await context.expose_function("add", add)
    page = await context.new_page()
    context.on("page", lambda _: messages.append("page"))
    await page.goto(server.EMPTY_PAGE)
    added = await page.evaluate(
        """async () => {
    const win = window.open('about:blank');
    return win['add'](9, 4);
  }"""
    )
    await context.close()
    assert added == 13
    assert "|".join(messages) == "page|binding"


async def test_PO_026_should_not_dispatch_binding_on_a_closed_page(
    browser: Browser, server: Server
) -> None:
    context = await browser.new_context()
    was_closed: Optional[bool] = None

    def add(source: Dict[str, Any], a: int, b: int) -> int:
        nonlocal was_closed
        was_closed = source["page"].is_closed()
        return a + b

    await context.expose_binding("add", add)
    page = await context.new_page()
    await page.goto(server.EMPTY_PAGE)
    async with page.expect_popup():
        await page.evaluate(
            """async () => {
      const win = window.open('about:blank');
      win['add'](9, 4);
      win.close();
    }"""
        )
    # Give it a chance to dispatch the binding on the closed page.
    await page.wait_for_timeout(1000)
    await context.close()
    assert not was_closed


async def test_PO_027_should_not_throttle_r_af_in_the_opener_page(
    page: Page, server: Server
) -> None:
    await page.goto(server.EMPTY_PAGE)
    async with page.expect_popup() as popup_info:
        await page.evaluate("() => { window.open('about:blank'); }")
    popup = await popup_info.value
    await asyncio.gather(wait_for_rafs(page, 30), wait_for_rafs(popup, 30))


async def test_PO_028_should_not_throw_when_click_closes_popup(
    page: Page, server: Server
) -> None:
    await page.goto(server.EMPTY_PAGE)
    async with page.expect_popup() as popup_info:
        await page.evaluate(
            """() => {
      const w = window.open('about:blank');
      w.document.body.innerHTML = `<button onclick="window.close()">close</button>`;
    }"""
        )
    popup = await popup_info.value
    await popup.get_by_role("button").click()


async def test_PO_031_should_not_throw_when_keyup_closes_popup(
    page: Page, server: Server
) -> None:
    await page.goto(server.EMPTY_PAGE)
    async with page.expect_popup() as popup_info:
        await page.evaluate(
            """() => {
          const w = window.open('about:blank');
          w.document.body.innerHTML = `<input onkeyup="window.close()">`;
        }"""
        )
    popup = await popup_info.value
    await popup.locator("input").press("a")


@pytest.mark.parametrize("key", ["Enter", "Space"])
async def test_PO_032_should_not_throw_when_clicks_a_button_that_closes_popup(
    page: Page, server: Server, key: str
) -> None:
    await page.goto(server.EMPTY_PAGE)
    async with page.expect_popup() as popup_info:
        await page.evaluate(
            """() => {
          const w = window.open('about:blank');
          w.document.body.innerHTML = `<button onclick="window.close()">close</button>`;
        }"""
        )
    popup = await popup_info.value
    await popup.get_by_role("button").press(key)


async def test_PO_033_should_throw_when_the_first_click_of_dblclick_closes_popup(
    page: Page, server: Server
) -> None:
    await page.goto(server.EMPTY_PAGE)
    async with page.expect_popup() as popup_info:
        await page.evaluate(
            """() => {
          const w = window.open('about:blank');
          w.document.body.innerHTML = `<button onclick="window.close()">close</button>`;
        }"""
        )
    popup = await popup_info.value
    # The delay gives the popup time to close before the second click.
    with pytest.raises(Error) as exc_info:
        await popup.get_by_role("button").dblclick(delay=2000)
    assert "Locator.dblclick: " + TARGET_CLOSED_ERROR_MESSAGE in exc_info.value.message


async def test_PO_034_should_not_throw_when_keydown_closes_popup(
    page: Page, server: Server
) -> None:
    await page.goto(server.EMPTY_PAGE)
    async with page.expect_popup() as popup_info:
        await page.evaluate(
            """() => {
          const w = window.open('about:blank');
          w.document.body.innerHTML = `<input onkeydown="window.close()">`;
        }"""
        )
    popup = await popup_info.value
    await popup.locator("input").press("a")


async def test_PO_035_should_throw_when_typing_the_first_character_closes_popup(
    page: Page, server: Server
) -> None:
    await page.goto(server.EMPTY_PAGE)
    async with page.expect_popup() as popup_info:
        await page.evaluate(
            """() => {
          const w = window.open('about:blank');
          w.document.body.innerHTML = `<input onkeydown="window.close()">`;
        }"""
        )
    popup = await popup_info.value
    # The delay gives the popup time to close before the second character.
    with pytest.raises(Error) as exc_info:
        await popup.locator("input").press_sequentially("ab", delay=2000)
    assert (
        "Locator.press_sequentially: " + TARGET_CLOSED_ERROR_MESSAGE
        in exc_info.value.message
    )


async def wait_for_rafs(page: Page, count: int) -> None:
    await page.evaluate(
        """count => new Promise(resolve => {
    const onRaf = () => {
      --count;
      if (!count)
        resolve();
      else
        window.builtins.requestAnimationFrame(onRaf);
    };
    window.builtins.requestAnimationFrame(onRaf);
  })""",
        count,
    )
