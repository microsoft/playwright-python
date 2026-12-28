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

"""Port of tests/page/page-add-style-tag.spec.ts."""

import asyncio
import os
import re
from pathlib import Path
from typing import Optional

from twisted.internet import reactor

from playwright.async_api import Error, Page, expect
from tests.server import Server, TestServerRequest

BODY_BACKGROUND_COLOR = (
    "window.getComputedStyle(document.querySelector('body'))"
    ".getPropertyValue('background-color')"
)


async def test_AT_013_should_throw_an_error_if_no_options_are_provided(
    page: Page, server: Server
) -> None:
    error: Optional[Error] = None
    try:
        await page.add_style_tag()
    except Error as e:
        error = e
    assert error
    assert "Provide an object with a `url`, `path` or `content` property" in (
        error.message
    )


async def test_AT_014_should_work_with_a_url_smoke(page: Page, server: Server) -> None:
    await page.goto(server.EMPTY_PAGE)
    style_handle = await page.add_style_tag(url="/injectedstyle.css")
    assert style_handle.as_element() is not None
    assert await page.evaluate(BODY_BACKGROUND_COLOR) == "rgb(255, 0, 0)"


async def test_AT_015_should_throw_an_error_if_loading_from_url_fail(
    page: Page, server: Server
) -> None:
    await page.goto(server.EMPTY_PAGE)
    error: Optional[Error] = None
    try:
        await page.add_style_tag(url="/nonexistfile.js")
    except Error as e:
        error = e
    assert error is not None


async def test_AT_016_should_work_with_a_path(
    page: Page, server: Server, assetdir: Path
) -> None:
    await page.goto(server.EMPTY_PAGE)
    style_handle = await page.add_style_tag(path=assetdir / "injectedstyle.css")
    assert style_handle.as_element() is not None
    assert await page.evaluate(BODY_BACKGROUND_COLOR) == "rgb(255, 0, 0)"


async def test_AT_017_should_include_source_url_when_path_is_provided(
    page: Page, server: Server, assetdir: Path
) -> None:
    await page.goto(server.EMPTY_PAGE)
    await page.add_style_tag(path=assetdir / "injectedstyle.css")
    style_handle = await page.query_selector("style")
    style_content = await page.evaluate("style => style.innerHTML", style_handle)
    assert os.path.join("assets", "injectedstyle.css") in style_content


async def test_AT_018_should_work_with_content(page: Page, server: Server) -> None:
    await page.goto(server.EMPTY_PAGE)
    style_handle = await page.add_style_tag(content="body { background-color: green; }")
    assert style_handle.as_element() is not None
    assert await page.evaluate(BODY_BACKGROUND_COLOR) == "rgb(0, 128, 0)"


async def test_AT_019_should_throw_when_added_with_content_to_the_csp_page(
    page: Page, server: Server
) -> None:
    await page.goto(server.PREFIX + "/csp.html")
    error: Optional[Error] = None
    try:
        await page.add_style_tag(content="body { background-color: green; }")
    except Error as e:
        error = e
    assert error
    assert re.search(r"Content[- ]Security[- ]Policy", error.message)


async def test_AT_020_should_throw_when_added_with_url_to_the_csp_page(
    page: Page, server: Server
) -> None:
    await page.goto(server.PREFIX + "/csp.html")
    error: Optional[Error] = None
    try:
        await page.add_style_tag(url=server.CROSS_PROCESS_PREFIX + "/injectedstyle.css")
    except Error as e:
        error = e
    assert error
    assert re.search(r"Content[- ]Security[- ]Policy", error.message)


async def test_AT_024_should_ignore_unrelated_csp_errors_when_added_with_url(
    page: Page, server: Server
) -> None:
    server.set_csp("/empty.html", "connect-src 'none'")
    await page.goto(server.EMPTY_PAGE)
    loop = asyncio.get_running_loop()
    response: asyncio.Future[TestServerRequest] = loop.create_future()
    # Python: the server handler runs on the reactor thread.
    server.set_route(
        "/slow", lambda request: loop.call_soon_threadsafe(response.set_result, request)
    )

    async def handle() -> None:
        request = await response
        await page.evaluate("() => fetch('/blocked').catch(() => {})")

        def finish() -> None:
            request.setHeader("Content-Type", "text/css")
            request.write(b"body { color: rgb(0, 128, 0); }")
            request.finish()

        reactor.callFromThread(finish)

    await asyncio.gather(page.add_style_tag(url="/slow"), handle())
    await expect(page.locator("body")).to_have_css("color", "rgb(0, 128, 0)")
