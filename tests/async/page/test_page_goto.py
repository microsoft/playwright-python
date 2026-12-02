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

"""Port of tests/page/page-goto.spec.ts."""

import asyncio
import contextlib
import os
import warnings
from pathlib import Path
from typing import Any, Awaitable, Callable, List, Optional, Set, cast

import pytest

from playwright.async_api import (
    Error,
    Frame,
    Page,
    Request,
    Response,
    Route,
    TimeoutError,
    expect,
)
from tests.server import Server, TestServerRequest, reactor
from tests.utils import expected_ssl_error, must


def respond_later(
    request: TestServerRequest,
    delay: float,
    body: bytes,
    content_type: str,
    on_finish: Optional[Callable[[], None]] = None,
) -> None:
    """Sends a response after a delay, like an async upstream route handler."""

    def finish() -> None:
        # Like res.end() in Node.js, do nothing when the browser has closed the
        # connection.
        if not request._disconnected:
            request.setResponseCode(200)
            request.setHeader("content-type", content_type)
            request.write(body)
            request.finish()
        if on_finish:
            on_finish()

    reactor.callLater(delay, finish)


def end(request: TestServerRequest, body: bytes) -> None:
    """Ends a held response from the test thread, like res.end(body)."""

    def finish() -> None:
        request.write(body)
        request.finish()

    reactor.callFromThread(finish)


async def test_NA_001_should_work_smoke(page: Page, server: Server) -> None:
    await page.goto(server.EMPTY_PAGE)
    assert page.url == server.EMPTY_PAGE


async def test_NA_002_should_work_with_file_url(
    page: Page, assetdir: Path, browser_channel: Optional[str]
) -> None:
    if browser_channel == "webkit-wsl":
        pytest.skip("separate filesystem on wsl")

    fileurl = (assetdir / "empty.html").as_uri()
    await page.goto(fileurl)
    assert page.url.lower() == fileurl.lower()
    assert len(page.frames) == 1


async def test_NA_003_should_navigate_from_file_url_to_about_blank(
    page: Page, assetdir: Path, browser_channel: Optional[str]
) -> None:
    if browser_channel == "webkit-wsl":
        pytest.skip("separate filesystem on wsl")

    await page.goto((assetdir / "empty.html").as_uri())
    await page.goto("about:blank")


async def test_NA_004_should_work_with_file_url_with_subframes(
    page: Page, assetdir: Path, browser_channel: Optional[str]
) -> None:
    if browser_channel == "webkit-wsl":
        pytest.skip("separate filesystem on wsl")

    fileurl = (assetdir / "frames" / "two-frames.html").as_uri()
    await page.goto(fileurl)
    assert page.url.lower() == fileurl.lower()
    assert len(page.frames) == 3


async def test_NA_005_should_use_http_for_no_protocol(
    page: Page, server: Server
) -> None:
    protocol_length = len("http://")
    await page.goto(server.EMPTY_PAGE[protocol_length:])
    assert page.url == server.EMPTY_PAGE


async def test_NA_006_should_work_cross_process(page: Page, server: Server) -> None:
    await page.goto(server.EMPTY_PAGE)
    assert page.url == server.EMPTY_PAGE

    url = server.CROSS_PROCESS_PREFIX + "/empty.html"
    request_frames: List[Frame] = []

    def on_request(r: Request) -> None:
        if r.url == url:
            request_frames.append(r.frame)

    page.on("request", on_request)
    response = must(await page.goto(url))
    assert page.url == url
    assert response.frame == page.main_frame
    assert request_frames[-1] == page.main_frame
    assert response.url == url


async def test_NA_007_should_work_with_cross_process_that_fails_before_committing(
    page: Page, server: Server
) -> None:
    server.set_route(
        "/empty.html", lambda request: must(request.transport).abortConnection()
    )
    response1 = must(await page.goto(server.CROSS_PROCESS_PREFIX + "/title.html"))
    await response1.finished()
    with pytest.raises(Error):
        await page.goto(server.EMPTY_PAGE)


async def test_NA_098_should_work_with_redirect_chain_through_visited_sites(
    page: Page, server: Server, browser_channel: Optional[str]
) -> None:
    if os.environ.get("INSIDE_DOCKER"):
        pytest.skip("docker does not support IPv6 by default")
    if browser_channel == "webkit-wsl":
        pytest.skip(
            "WebKit on WSL does not support IPv6: https://github.com/microsoft/WSL/issues/10803"
        )
    third_site = f"http://[::1]:{server.PORT}"
    server.set_redirect("/redirect1", server.CROSS_PROCESS_PREFIX + "/redirect2")
    server.set_redirect("/redirect2", server.EMPTY_PAGE)
    # WebKit reuses the processes of the previously visited sites for the redirects.
    for site in [server.PREFIX, server.CROSS_PROCESS_PREFIX, third_site]:
        await must(await page.goto(site + "/empty.html")).finished()
    response = must(await page.goto(third_site + "/redirect1"))
    assert response.status == 200
    assert page.url == server.EMPTY_PAGE


async def test_NA_099_should_fail_request_of_a_canceled_cross_process_navigation(
    page: Page, server: Server
) -> None:
    server.set_route("/hang.html", lambda request: None)
    await page.goto(server.EMPTY_PAGE)
    async with page.expect_event("requestfailed") as request_failed_info:
        # Python: keep the rejected navigation task handled until it is awaited.
        async def navigate() -> Error:
            with pytest.raises(Error) as exc_info:
                await page.goto(server.CROSS_PROCESS_PREFIX + "/hang.html")
            return exc_info.value

        error = asyncio.create_task(navigate())
        await server.wait_for_request("/hang.html")
        await page.goto(server.PREFIX + "/title.html")
    assert (
        await request_failed_info.value
    ).url == server.CROSS_PROCESS_PREFIX + "/hang.html"
    assert isinstance(await error, Error)


async def expect_redirect_chain(
    page: Page, navigate: Callable[[], Awaitable[Optional[Response]]], urls: List[str]
) -> None:
    finished: List[str] = []
    failed: List[str] = []
    page.on("requestfinished", lambda request: finished.append(request.url))
    page.on("requestfailed", lambda request: failed.append(request.url))
    response = must(await navigate())
    chain: List[Request] = []
    request: Optional[Request] = response.request
    while request:
        chain.insert(0, request)
        request = request.redirected_from
    assert [request.url for request in chain] == urls

    async def status(request: Request) -> int:
        return must(await request.response()).status

    statuses = await asyncio.gather(*(status(request) for request in chain))
    assert statuses == [302 for _ in urls[1:]] + [200]
    # Python: expect.poll() with the upstream expectation timeout.
    deadline = asyncio.get_running_loop().time() + 10
    while [
        url for url in urls if url not in finished
    ] and asyncio.get_running_loop().time() < deadline:
        await asyncio.sleep(0.1)
    assert [url for url in urls if url not in finished] == []
    assert failed == []


async def test_NA_100_should_report_cross_process_redirect_chain_back_to_the_initial_site(
    page: Page, server: Server
) -> None:
    server.set_redirect("/redirect1", server.CROSS_PROCESS_PREFIX + "/redirect2")
    server.set_redirect("/redirect2", server.EMPTY_PAGE)
    # WebKit reuses the process of the previously visited site for the redirect.
    await must(await page.goto(server.CROSS_PROCESS_PREFIX + "/empty.html")).finished()
    await must(await page.goto(server.PREFIX + "/title.html")).finished()
    await expect_redirect_chain(
        page,
        lambda: page.goto(server.PREFIX + "/redirect1"),
        [
            server.PREFIX + "/redirect1",
            server.CROSS_PROCESS_PREFIX + "/redirect2",
            server.EMPTY_PAGE,
        ],
    )


@pytest.mark.parametrize("with_route", [False, True])
async def test_NA_101_should_report_cross_process_redirect_chain_through_visited(
    page: Page, server: Server, browser_channel: Optional[str], with_route: bool
) -> None:
    if os.environ.get("INSIDE_DOCKER"):
        pytest.skip("docker does not support IPv6 by default")
    if browser_channel == "webkit-wsl":
        pytest.skip(
            "WebKit on WSL does not support IPv6: https://github.com/microsoft/WSL/issues/10803"
        )
    third_site = f"http://[::1]:{server.PORT}"
    server.set_redirect("/redirect1", server.CROSS_PROCESS_PREFIX + "/redirect2")
    server.set_redirect("/redirect2", server.EMPTY_PAGE)
    # WebKit reuses the processes of the previously visited sites for the redirects.
    for site in [server.PREFIX, server.CROSS_PROCESS_PREFIX, third_site]:
        await must(await page.goto(site + "/empty.html")).finished()
    routed: List[str] = []
    if with_route:

        async def handle(route: Route) -> None:
            routed.append(route.request.url)
            await route.continue_()

        await page.route("**/*", handle)
    await expect_redirect_chain(
        page,
        lambda: page.goto(third_site + "/redirect1"),
        [
            third_site + "/redirect1",
            server.CROSS_PROCESS_PREFIX + "/redirect2",
            server.EMPTY_PAGE,
        ],
    )
    # Redirects are not intercepted.
    if with_route:
        assert routed == [third_site + "/redirect1"]


def serve_coop_page(request: TestServerRequest) -> None:
    request.setHeader("Cross-Origin-Opener-Policy", "same-origin")
    # Note: without 'onload', Firefox sometimes does not fire the load event
    # over the protocol. The reason is unclear.
    request.write(
        b"""
      <div>Hello there!</div>
      <script>window.onload = () => console.log('onload')</script>
    """
    )
    request.finish()


def track_network_events(page: Page, events: List[str], requests: Set[Request]) -> None:
    def on_event(name: str, request: Request) -> None:
        events.append(name)
        requests.add(request)

    page.on("request", lambda r: on_event("request", r))
    page.on("requestfailed", lambda r: on_event("requestfailed", r))
    page.on("requestfinished", lambda r: on_event("requestfinished", r))
    page.on("response", lambda r: on_event("response", r.request))


async def test_NA_008_should_work_with_cross_origin_opener_policy(
    page: Page, server: Server
) -> None:
    server.set_route("/empty.html", serve_coop_page)
    requests: Set[Request] = set()
    events: List[str] = []
    track_network_events(page, events, requests)
    response = must(await page.goto(server.EMPTY_PAGE))
    assert page.url == server.EMPTY_PAGE
    await response.finished()
    assert events == ["request", "response", "requestfinished"]
    assert len(requests) == 1
    assert response.request.failure is None


@pytest.mark.parametrize("cross_origin_embedder_policy", [None, "require-corp"])
async def test_NA_009_should_work_with_cross_origin_opener_policy_and_state(
    page: Page, server: Server, cross_origin_embedder_policy: Optional[str]
) -> None:
    def handle(request: TestServerRequest) -> None:
        request.setHeader("Cross-Origin-Opener-Policy", "same-origin")
        if cross_origin_embedder_policy:
            request.setHeader(
                "Cross-Origin-Embedder-Policy", cross_origin_embedder_policy
            )
        request.write(
            b"""
        <!doctype html>
        <h1>hello</h1>
        <script type="module">history.replaceState({ key: 1 }, '', location.href);</script>
      """
        )
        request.finish()

    server.set_route("/empty.html", handle)
    response = must(await page.goto(server.EMPTY_PAGE))
    assert response.status == 200
    assert page.url == server.EMPTY_PAGE
    assert await page.evaluate("() => history.state") == {"key": 1}
    await expect(page.locator("h1")).to_have_text("hello")


async def test_NA_010_should_work_with_cross_origin_opener_policy_and_interception(
    page: Page, server: Server
) -> None:
    server.set_route("/empty.html", serve_coop_page)
    requests: Set[Request] = set()
    events: List[str] = []
    track_network_events(page, events, requests)

    async def handle_route(route: Route) -> None:
        await asyncio.sleep(0.1)
        await route.continue_()

    await page.route("**/*", handle_route)
    response = must(await page.goto(server.EMPTY_PAGE))
    assert page.url == server.EMPTY_PAGE
    await response.finished()
    assert events == ["request", "response", "requestfinished"]
    assert len(requests) == 1
    assert response.request.failure is None


async def test_NA_011_should_work_with_cross_origin_opener_policy_after_redirect(
    page: Page, server: Server
) -> None:
    server.set_redirect("/redirect", "/empty.html")
    server.set_route("/empty.html", serve_coop_page)
    requests: Set[Request] = set()
    events: List[str] = []
    track_network_events(page, events, requests)
    response = must(await page.goto(server.PREFIX + "/redirect"))
    assert page.url == server.EMPTY_PAGE
    await response.finished()
    assert events == [
        "request",
        "response",
        "requestfinished",
        "request",
        "response",
        "requestfinished",
    ]
    assert len(requests) == 2
    assert response.request.failure is None
    first_request = response.request.redirected_from
    assert first_request
    assert first_request.url == server.PREFIX + "/redirect"


async def test_NA_012_should_capture_iframe_navigation_request(
    page: Page, server: Server
) -> None:
    await page.goto(server.EMPTY_PAGE)
    assert page.url == server.EMPTY_PAGE

    request_frames: List[Frame] = []

    def on_request(r: Request) -> None:
        if r.url == server.PREFIX + "/frames/frame.html":
            request_frames.append(r.frame)

    page.on("request", on_request)
    response = must(await page.goto(server.PREFIX + "/frames/one-frame.html"))
    assert page.url == server.PREFIX + "/frames/one-frame.html"
    assert response.frame == page.main_frame
    assert response.url == server.PREFIX + "/frames/one-frame.html"

    assert len(page.frames) == 2
    assert request_frames[-1] == page.frames[1]


async def test_NA_013_should_capture_cross_process_iframe_navigation_request(
    page: Page, server: Server
) -> None:
    await page.goto(server.EMPTY_PAGE)
    assert page.url == server.EMPTY_PAGE

    request_frames: List[Frame] = []

    def on_request(r: Request) -> None:
        if r.url == server.CROSS_PROCESS_PREFIX + "/frames/frame.html":
            request_frames.append(r.frame)

    page.on("request", on_request)
    response = must(
        await page.goto(server.CROSS_PROCESS_PREFIX + "/frames/one-frame.html")
    )
    assert page.url == server.CROSS_PROCESS_PREFIX + "/frames/one-frame.html"
    assert response.frame == page.main_frame
    assert response.url == server.CROSS_PROCESS_PREFIX + "/frames/one-frame.html"

    assert len(page.frames) == 2
    assert request_frames[-1] == page.frames[1]


async def test_NA_014_should_work_with_anchor_navigation(
    page: Page, server: Server
) -> None:
    await page.goto(server.EMPTY_PAGE)
    assert page.url == server.EMPTY_PAGE
    await page.goto(server.EMPTY_PAGE + "#foo")
    assert page.url == server.EMPTY_PAGE + "#foo"
    await page.goto(server.EMPTY_PAGE + "#bar")
    assert page.url == server.EMPTY_PAGE + "#bar"


async def test_NA_015_should_work_with_redirects(page: Page, server: Server) -> None:
    server.set_redirect("/redirect/1.html", "/redirect/2.html")
    server.set_redirect("/redirect/2.html", "/empty.html")
    response = must(await page.goto(server.PREFIX + "/redirect/1.html"))
    assert response.status == 200
    assert page.url == server.EMPTY_PAGE


async def test_NA_016_should_navigate_to_about_blank(
    page: Page, server: Server
) -> None:
    response = await page.goto("about:blank")
    assert response is None


async def test_NA_017_should_return_response_when_page_changes_its_url_after_load(
    page: Page, server: Server
) -> None:
    response = must(await page.goto(server.PREFIX + "/historyapi.html"))
    assert response.status == 200


def respond_204(request: TestServerRequest) -> None:
    request.setResponseCode(204)
    request.finish()


async def test_NA_018_should_work_with_subframes_return_204(
    page: Page, server: Server
) -> None:
    server.set_route("/frames/frame.html", respond_204)
    await page.goto(server.PREFIX + "/frames/one-frame.html")


async def test_NA_019_should_work_with_subframes_return_204_with_domcontentloaded(
    page: Page, server: Server
) -> None:
    server.set_route("/frames/frame.html", respond_204)
    await page.goto(
        server.PREFIX + "/frames/one-frame.html", wait_until="domcontentloaded"
    )


async def test_NA_020_should_fail_when_server_returns_204(
    page: Page, server: Server, browser_name: str, is_linux: bool
) -> None:
    if browser_name == "webkit" and is_linux:
        pytest.skip(
            "fixme: Regressed in https://github.com/microsoft/playwright-browsers/pull/1297"
        )
    # WebKit just loads an empty page.
    server.set_route("/empty.html", respond_204)
    with pytest.raises(Error) as exc_info:
        await page.goto(server.EMPTY_PAGE)
    if browser_name == "chromium":
        assert "net::ERR_ABORTED" in exc_info.value.message
    elif browser_name == "webkit":
        assert "Aborted: 204 No Content" in exc_info.value.message
    else:
        assert "NS_BINDING_ABORTED" in exc_info.value.message


async def test_NA_021_should_navigate_to_empty_page_with_domcontentloaded(
    page: Page, server: Server
) -> None:
    response = must(await page.goto(server.EMPTY_PAGE, wait_until="domcontentloaded"))
    assert response.status == 200


async def test_NA_022_should_work_when_page_calls_history_api_in_beforeunload(
    page: Page, server: Server
) -> None:
    await page.goto(server.EMPTY_PAGE)
    await page.evaluate(
        """() => {
        window.addEventListener('beforeunload', () => history.replaceState(null, 'initial', window.location.href), false);
    }"""
    )
    response = must(await page.goto(server.PREFIX + "/grid.html"))
    assert response.status == 200


async def test_NA_023_should_fail_when_navigating_to_bad_url(
    page: Page, browser_name: str
) -> None:
    with pytest.raises(Error) as exc_info:
        await page.goto("asdfasdf")
    if browser_name == "chromium" or browser_name == "webkit":
        assert "Cannot navigate to invalid URL" in exc_info.value.message
    else:
        assert "Invalid url" in exc_info.value.message


async def test_NA_024_should_fail_when_navigating_to_bad_ssl(
    page: Page,
    https_server: Server,
    browser_name: str,
    platform: str,
    browser_channel: Optional[str],
) -> None:
    # Make sure that network events do not emit 'undefined'.
    # @see https://crbug.com/750469
    def check(request: Request) -> None:
        assert request

    page.on("request", check)
    page.on("requestfinished", check)
    page.on("requestfailed", check)
    with pytest.raises(Error) as exc_info:
        await page.goto(https_server.EMPTY_PAGE)
    assert expected_ssl_error(browser_name, platform, browser_channel).search(
        exc_info.value.message
    )


async def test_NA_025_should_fail_when_navigating_to_bad_ssl_after_redirects(
    page: Page,
    server: Server,
    https_server: Server,
    browser_name: str,
    platform: str,
    browser_channel: Optional[str],
) -> None:
    server.set_redirect("/redirect/1.html", "/redirect/2.html")
    server.set_redirect("/redirect/2.html", "/empty.html")
    with pytest.raises(Error) as exc_info:
        await page.goto(https_server.PREFIX + "/redirect/1.html")
    assert expected_ssl_error(browser_name, platform, browser_channel).search(
        exc_info.value.message
    )


async def test_NA_026_should_not_crash_when_navigating_to_bad_ssl_after_a_cross_origin_navigation(
    page: Page, server: Server, https_server: Server
) -> None:
    await page.goto(server.CROSS_PROCESS_PREFIX + "/empty.html")
    with contextlib.suppress(Error):
        await page.goto(https_server.EMPTY_PAGE)


async def test_NA_028_should_throw_if_networkidle2_is_passed_as_an_option(
    page: Page, server: Server
) -> None:
    with pytest.raises(Error) as exc_info:
        # networkidle2 is not allowed.
        await page.goto(server.EMPTY_PAGE, wait_until=cast(Any, "networkidle2"))
    assert (
        "wait_until: expected one of (load|domcontentloaded|networkidle|commit)"
        in exc_info.value.message
    )


async def test_NA_029_should_fail_when_main_resources_failed_to_load(
    page: Page, browser_name: str, is_win: bool, browser_channel: Optional[str]
) -> None:
    if browser_channel == "webkit-wsl":
        pytest.skip(
            "Networking mode mirrored ends up stalling connections rather than terminating them, see https://github.com/microsoft/WSL/issues/10855."
        )
    with pytest.raises(Error) as exc_info:
        await page.goto("http://localhost:44123/non-existing-url")
    if browser_name == "chromium":
        assert "net::ERR_CONNECTION_REFUSED" in exc_info.value.message
    elif browser_name == "webkit" and is_win and browser_channel != "webkit-wsl":
        assert "Could not connect to server" in exc_info.value.message
    elif browser_name == "webkit":
        assert "Could not connect" in exc_info.value.message
    else:
        assert "NS_ERROR_CONNECTION_REFUSED" in exc_info.value.message


async def test_NA_030_should_fail_when_exceeding_maximum_navigation_timeout(
    page: Page, server: Server
) -> None:
    # Hang for request to the empty.html
    server.set_route("/empty.html", lambda request: None)
    with pytest.raises(Error) as exc_info:
        await page.goto(server.PREFIX + "/empty.html", timeout=1)
    assert "Timeout 1ms exceeded." in exc_info.value.message
    assert server.PREFIX + "/empty.html" in exc_info.value.message
    assert isinstance(exc_info.value, TimeoutError)


async def test_NA_031_should_fail_when_exceeding_default_maximum_navigation_timeout(
    page: Page, server: Server
) -> None:
    # Hang for request to the empty.html
    server.set_route("/empty.html", lambda request: None)
    page.context.set_default_navigation_timeout(2)
    page.set_default_navigation_timeout(1)
    with pytest.raises(Error) as exc_info:
        await page.goto(server.PREFIX + "/empty.html")
    assert "Timeout 1ms exceeded." in exc_info.value.message
    assert server.PREFIX + "/empty.html" in exc_info.value.message
    assert isinstance(exc_info.value, TimeoutError)


async def test_NA_032_should_fail_when_exceeding_browser_context_navigation_timeout(
    page: Page, server: Server
) -> None:
    # Hang for request to the empty.html
    server.set_route("/empty.html", lambda request: None)
    page.context.set_default_navigation_timeout(2)
    with pytest.raises(Error) as exc_info:
        await page.goto(server.PREFIX + "/empty.html")
    assert "Timeout 2ms exceeded." in exc_info.value.message
    assert server.PREFIX + "/empty.html" in exc_info.value.message
    assert isinstance(exc_info.value, TimeoutError)


async def test_NA_033_should_fail_when_exceeding_default_maximum_timeout(
    page: Page, server: Server
) -> None:
    # Hang for request to the empty.html
    server.set_route("/empty.html", lambda request: None)
    # Upstream first undoes the default navigation timeout that its harness sets;
    # the Python harness sets none.
    page.context.set_default_timeout(2)
    page.set_default_timeout(1)
    with pytest.raises(Error) as exc_info:
        await page.goto(server.PREFIX + "/empty.html")
    assert "Timeout 1ms exceeded." in exc_info.value.message
    assert server.PREFIX + "/empty.html" in exc_info.value.message
    assert isinstance(exc_info.value, TimeoutError)


async def test_NA_034_should_fail_when_exceeding_browser_context_timeout(
    page: Page, server: Server
) -> None:
    # Hang for request to the empty.html
    server.set_route("/empty.html", lambda request: None)
    # Upstream first undoes the default navigation timeout that its harness sets;
    # the Python harness sets none.
    page.context.set_default_timeout(2)
    with pytest.raises(Error) as exc_info:
        await page.goto(server.PREFIX + "/empty.html")
    assert "Timeout 2ms exceeded." in exc_info.value.message
    assert server.PREFIX + "/empty.html" in exc_info.value.message
    assert isinstance(exc_info.value, TimeoutError)


async def test_NA_035_should_prioritize_default_navigation_timeout_over_default_timeout(
    page: Page, server: Server
) -> None:
    # Hang for request to the empty.html
    server.set_route("/empty.html", lambda request: None)
    page.set_default_timeout(0)
    page.set_default_navigation_timeout(1)
    with pytest.raises(Error) as exc_info:
        await page.goto(server.PREFIX + "/empty.html")
    assert "Timeout 1ms exceeded." in exc_info.value.message
    assert server.PREFIX + "/empty.html" in exc_info.value.message
    assert isinstance(exc_info.value, TimeoutError)


async def test_NA_036_should_disable_timeout_when_its_set_to_0(
    page: Page, server: Server
) -> None:
    loaded: List[bool] = []
    page.once("load", lambda _: loaded.append(True))
    await page.goto(server.PREFIX + "/grid.html", timeout=0, wait_until="load")
    assert loaded == [True]


async def test_NA_037_should_fail_when_replaced_by_another_navigation(
    page: Page, server: Server, browser_name: str
) -> None:
    # Hang request to empty.html.
    server.set_route("/empty.html", lambda request: None)

    async def navigate() -> Error:
        with pytest.raises(Error) as exc_info:
            await page.goto(server.PREFIX + "/empty.html")
        return exc_info.value

    navigation = asyncio.create_task(navigate())
    await server.wait_for_request("/empty.html")
    another = asyncio.create_task(page.goto(server.PREFIX + "/one-style.html"))
    error = await navigation
    await another
    if browser_name == "chromium":
        assert "net::ERR_ABORTED" in error.message
    elif browser_name == "webkit":
        assert (
            f'Navigation to "{server.PREFIX}/empty.html" is interrupted by another navigation to "{server.PREFIX}/one-style.html"'
            in error.message
        )
    elif browser_name == "firefox":
        # Firefox might yield either NS_BINDING_ABORTED or 'navigation interrupted by another one'
        assert (
            f'Navigation to "{server.PREFIX}/empty.html" is interrupted by another navigation to "{server.PREFIX}/one-style.html"'
            in error.message
            or "NS_BINDING_ABORTED" in error.message
        )


def set_url_bar_routes(server: Server, redirect_delay: int, events: List[str]) -> None:
    """Routes of the url bar navigation tests: /a redirects to /c from JavaScript,
    and /b and /c respond after 2 seconds."""
    server.set_route(
        "/a",
        lambda request: respond_later(
            request,
            0,
            f"""
        <body>
          <script>
            setTimeout(() => {{
              window.location.pathname = '/c';
            }}, {redirect_delay});
          </script>
        </body>
      """.encode(),
            "text/html",
        ),
    )

    def slow_route(name: str) -> Any:
        def handle(request: TestServerRequest) -> None:
            events.append(f"started {name}")
            respond_later(
                request,
                2,
                name.upper().encode() * 3,
                "text/html",
                lambda: events.append(f"finished {name}"),
            )

        return handle

    server.set_route("/b", slow_route("b"))
    server.set_route("/c", slow_route("c"))


async def test_NA_038_js_redirect_overrides_url_bar_navigation(
    page: Page, server: Server, browser_name: str
) -> None:
    events: List[str] = []
    set_url_bar_routes(server, 1000, events)
    await page.goto(server.PREFIX + "/a")
    error: Optional[Error] = None
    try:
        await page.goto(server.PREFIX + "/b")
    except Error as e:
        error = e
    expect_events = (
        ["started b", "finished b"]
        if browser_name == "chromium"
        else ["started b", "started c", "finished b", "finished c"]
    )
    # Port of expect(() => ...).toPass().
    for _ in range(100):
        if events == expect_events:
            break
        await asyncio.sleep(0.1)
    assert events == expect_events
    if browser_name == "chromium":
        # Chromium prioritizes the url bar navigation over the js redirect.
        assert error is None
        await expect(page).to_have_url(server.PREFIX + "/b")
    elif browser_name == "webkit":
        assert error
        assert (
            f'Navigation to "{server.PREFIX}/b" is interrupted by another navigation to "{server.PREFIX}/c"'
            in error.message
        )
        await expect(page).to_have_url(server.PREFIX + "/c")
    elif browser_name == "firefox":
        assert error
        assert "NS_BINDING_ABORTED" in error.message
        await expect(page).to_have_url(server.PREFIX + "/c")


async def test_NA_039_should_succeed_on_url_bar_navigation_when_there_is_pending_navigation(
    page: Page, server: Server
) -> None:
    events: List[str] = []
    set_url_bar_routes(server, 10, events)
    await page.goto(server.PREFIX + "/a")
    await page.wait_for_timeout(1000)
    error: Optional[Error] = None
    try:
        await page.goto(server.PREFIX + "/b")
    except Error as e:
        error = e
    expect_events = ["started c", "started b", "finished c", "finished b"]
    # Port of expect(() => ...).toPass({ timeout: 5000 }).
    for _ in range(50):
        if events == expect_events:
            break
        await asyncio.sleep(0.1)
    assert events == expect_events
    assert error is None
    assert page.url == server.PREFIX + "/b"


async def test_NA_040_should_work_when_navigating_to_valid_url(
    page: Page, server: Server
) -> None:
    response = must(await page.goto(server.EMPTY_PAGE))
    assert response.ok is True


async def test_NA_041_should_work_when_navigating_to_data_url(
    page: Page, server: Server
) -> None:
    response = await page.goto("data:text/html,hello")
    assert response is None


async def test_NA_042_should_work_when_navigating_to_404(
    page: Page, server: Server
) -> None:
    response = must(await page.goto(server.PREFIX + "/not-found"))
    assert response.ok is False
    assert response.status == 404


async def test_NA_043_should_return_last_response_in_redirect_chain(
    page: Page, server: Server
) -> None:
    server.set_redirect("/redirect/1.html", "/redirect/2.html")
    server.set_redirect("/redirect/2.html", "/redirect/3.html")
    server.set_redirect("/redirect/3.html", server.EMPTY_PAGE)
    response = must(await page.goto(server.PREFIX + "/redirect/1.html"))
    assert response.ok is True
    assert response.url == server.EMPTY_PAGE


async def test_NA_044_should_not_leak_listeners_during_navigation(
    page: Page, server: Server
) -> None:
    # Python's counterpart of Node.js process warnings is the warnings module.
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        for _ in range(20):
            await page.goto(server.EMPTY_PAGE)
    assert caught == []


async def test_NA_045_should_not_leak_listeners_during_bad_navigation(
    page: Page, server: Server
) -> None:
    # Python's counterpart of Node.js process warnings is the warnings module.
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        for _ in range(20):
            # swallow navigation error
            with contextlib.suppress(Error):
                await page.goto("asdf")
    assert caught == []


async def test_NA_046_should_not_leak_listeners_during_20_wait_for_navigation(
    page: Page, server: Server
) -> None:
    # Python's counterpart of Node.js process warnings is the warnings module.
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        async with contextlib.AsyncExitStack() as stack:
            for _ in range(20):
                await stack.enter_async_context(page.expect_navigation())
            await page.goto(server.EMPTY_PAGE)
    assert caught == []


async def test_NA_047_should_navigate_to_data_url_and_not_fire_data_url_requests(
    page: Page, server: Server
) -> None:
    requests: List[Request] = []
    page.on("request", lambda request: requests.append(request))
    data_url = "data:text/html,<div>yo</div>"
    response = await page.goto(data_url)
    assert response is None
    assert len(requests) == 0


async def test_NA_048_should_navigate_to_url_with_hash_and_fire_requests_without_hash(
    page: Page, server: Server
) -> None:
    requests: List[Request] = []
    page.on("request", lambda request: requests.append(request))
    response = must(await page.goto(server.EMPTY_PAGE + "#hash"))
    assert response.status == 200
    assert response.url == server.EMPTY_PAGE
    assert len(requests) == 1
    assert requests[0].url == server.EMPTY_PAGE


async def test_NA_049_should_work_with_self_requesting_page(
    page: Page, server: Server
) -> None:
    response = must(await page.goto(server.PREFIX + "/self-request.html"))
    assert response.status == 200
    assert "self-request.html" in response.url


async def test_NA_050_should_fail_when_navigating_and_show_the_url_at_the_error_message(
    page: Page, server: Server, https_server: Server
) -> None:
    url = https_server.PREFIX + "/redirect/1.html"
    with pytest.raises(Error) as exc_info:
        await page.goto(url)
    assert url in exc_info.value.message


async def test_NA_051_should_be_able_to_navigate_to_a_page_controlled_by_service_worker(
    page: Page, server: Server
) -> None:
    transaction = """async value => {
      const db = await new Promise((resolve, reject) => {
        const request = indexedDB.open('roundtrip', 1);
        request.onupgradeneeded = () => request.result.createObjectStore('items');
        request.onsuccess = () => resolve(request.result);
        request.onerror = () => reject(request.error);
      });
      return new Promise((resolve, reject) => {
        const tx = db.transaction('items', 'readwrite');
        const request = tx.objectStore('items').get('name');
        request.onsuccess = () => {
          if (value)
            tx.objectStore('items').put(value, 'name');
        };
        tx.oncomplete = () => resolve(request.result);
        tx.onerror = tx.onabort = () => reject(tx.error);
      });
    }"""

    await page.goto(server.PREFIX + "/serviceworkers/fetch/sw.html")
    await page.evaluate("() => window['activationPromise']")
    await page.goto(server.PREFIX + "/serviceworkers/fetch/sw.html")
    await page.wait_for_function("() => !!navigator.serviceWorker.controller")
    await page.evaluate(transaction, "value")
    await page.goto(server.CROSS_PROCESS_PREFIX + "/empty.html")
    await page.go_back()
    await page.wait_for_function("() => !!navigator.serviceWorker.controller")
    assert await page.evaluate(transaction, None) == "value"


async def test_NA_052_should_send_referer(page: Page, server: Server) -> None:
    [request1, request2, _] = await asyncio.gather(
        server.wait_for_request("/grid.html"),
        server.wait_for_request("/digits/1.png"),
        page.goto(server.PREFIX + "/grid.html", referer="http://google.com/"),
    )
    assert request1.getHeader("referer") == "http://google.com/"
    # Make sure subresources do not inherit referer.
    assert request2.getHeader("referer") == server.PREFIX + "/grid.html"
    assert page.url == server.PREFIX + "/grid.html"


async def test_NA_053_should_send_referer_of_cross_origin_url(
    page: Page, server: Server
) -> None:
    [request1, request2, _] = await asyncio.gather(
        server.wait_for_request("/grid.html"),
        server.wait_for_request("/digits/1.png"),
        page.goto(server.PREFIX + "/grid.html", referer="https://microsoft.com/xbox/"),
    )
    assert request1.getHeader("referer") == "https://microsoft.com/xbox/"
    # Make sure subresources do not inherit referer.
    assert request2.getHeader("referer") == server.PREFIX + "/grid.html"
    assert page.url == server.PREFIX + "/grid.html"


async def test_NA_054_should_reject_referer_option_when_set_extra_http_headers_provides_referer(
    page: Page, server: Server
) -> None:
    await page.set_extra_http_headers({"referer": "http://microsoft.com/"})
    with pytest.raises(Error) as exc_info:
        await page.goto(server.PREFIX + "/grid.html", referer="http://google.com/")
    assert (
        '"referer" is already specified as extra HTTP header' in exc_info.value.message
    )
    assert server.PREFIX + "/grid.html" in exc_info.value.message


async def test_NA_055_should_override_referrer_policy(
    page: Page, server: Server, assetdir: Path
) -> None:
    def handle(request: TestServerRequest) -> None:
        request.setHeader("Referrer-Policy", "no-referrer")
        request.serve_file(assetdir / "grid.html")

    server.set_route("/grid.html", handle)
    [request1, request2, _] = await asyncio.gather(
        server.wait_for_request("/grid.html"),
        server.wait_for_request("/digits/1.png"),
        page.goto(server.PREFIX + "/grid.html", referer="http://microsoft.com/"),
    )
    assert request1.getHeader("referer") == "http://microsoft.com/"
    # Make sure subresources do not inherit referer.
    assert request2.getHeader("referer") is None
    assert page.url == server.PREFIX + "/grid.html"


async def test_NA_056_should_fail_when_canceled_by_another_navigation(
    page: Page, server: Server
) -> None:
    server.set_route("/one-style.html", lambda request: None)

    async def navigate() -> Error:
        with pytest.raises(Error) as exc_info:
            await page.goto(server.PREFIX + "/one-style.html")
        return exc_info.value

    failed = asyncio.create_task(navigate())
    await server.wait_for_request("/one-style.html")
    await page.goto(server.PREFIX + "/empty.html")
    error = await failed
    assert error.message


async def test_NA_057_should_work_with_lazy_loading_iframes(
    page: Page, server: Server
) -> None:
    await page.goto(server.PREFIX + "/frames/lazy-frame.html")
    assert len(page.frames) == 2


async def test_NA_058_should_report_raw_buffer_for_main_resource(
    page: Page,
    server: Server,
    browser_name: str,
    platform: str,
    browser_channel: Optional[str],
    request: pytest.FixtureRequest,
) -> None:
    if browser_name == "chromium":
        request.applymarker(
            pytest.mark.xfail(
                reason="upstream it.fail: Chromium sends main resource as text",
                strict=True,
            )
        )
    if (
        browser_name == "webkit"
        and platform == "win32"
        and browser_channel != "webkit-wsl"
    ):
        request.applymarker(
            pytest.mark.xfail(reason="upstream it.fail: Same here", strict=True)
        )

    def handle(server_request: TestServerRequest) -> None:
        server_request.setResponseCode(200)
        server_request.write("Ü (lowercase ü)".encode("utf-8"))
        server_request.finish()

    server.set_route("/empty.html", handle)
    response = must(await page.goto(server.PREFIX + "/empty.html"))
    body = await response.body()
    assert body.decode() == "Ü (lowercase ü)"


async def test_NA_059_should_not_throw_unhandled_rejections_on_invalid_url(
    page: Page, server: Server
) -> None:
    with pytest.raises(Error) as exc_info:
        await page.goto("https://www.youtube Panel Title.com/")
    assert "Panel Title" in str(exc_info.value)


async def test_NA_060_should_not_crash_when_rtc_peer_connection_is_used(
    page: Page, server: Server
) -> None:
    def handle(request: TestServerRequest) -> None:
        request.write(
            b"""
      <!DOCTYPE html>
      <html>
        <body>
          <script>
            window.RTCPeerConnection && new window.RTCPeerConnection({
              iceServers: []
            });
          </script>
        </body>
      </html>
"""
        )
        request.finish()

    server.set_route("/rtc.html", handle)
    await page.goto(server.PREFIX + "/rtc.html")
    await page.evaluate(
        """() => {
        // RTCPeerConnection is not present on WebKit Linux
        window.RTCPeerConnection && new window.RTCPeerConnection({
          iceServers: []
        });
    }"""
    )


async def test_NA_061_should_properly_wait_for_load(page: Page, server: Server) -> None:
    server.set_route(
        "/slow.js",
        lambda request: respond_later(
            request,
            0.1,
            b"window.results.push('slow module');export const foo = 'slow';",
            "application/javascript",
        ),
    )
    await page.goto(server.PREFIX + "/load-event/load-event.html")
    results = await page.evaluate("window.results")
    assert results == [
        "script tag after after module",
        "slow module",
        "module",
        "DOMContentLoaded",
        "load",
    ]


async def test_NA_062_should_not_resolve_goto_upon_window_stop(
    page: Page, server: Server, browser_name: str
) -> None:
    if browser_name == "firefox":
        pytest.skip("fixme: load/domcontentloaded events are flaky")

    responses: List[TestServerRequest] = []

    def handle(request: TestServerRequest) -> None:
        request.setResponseCode(200)
        request.setHeader("Content-Type", "text/javascript")
        responses.append(request)

    server.set_route("/module.js", handle)
    done: List[bool] = []

    async def navigate() -> None:
        with contextlib.suppress(Error):
            await page.goto(server.PREFIX + "/window-stop.html")
            done.append(True)

    navigation = asyncio.create_task(navigate())
    await server.wait_for_request("/module.js")
    assert done == []
    await page.wait_for_timeout(1000)  # give it some time to erroneously resolve
    end(responses[0], b"")
    await page.wait_for_timeout(1000)  # give it more time to erroneously resolve
    assert done == []
    # The test ends with the navigation still pending; closing the page ends it.
    await page.close()
    await navigation


async def test_NA_063_should_return_from_goto_if_new_navigation_is_started(
    page: Page, server: Server
) -> None:
    server.set_route("/slow.js", lambda request: None)
    finished: List[bool] = []

    async def navigate() -> Optional[Response]:
        response = await page.goto(server.PREFIX + "/load-event/load-event.html")
        finished.append(True)
        return response

    navigation = asyncio.create_task(navigate())
    await asyncio.sleep(0.5)
    assert finished == []
    await page.goto(server.EMPTY_PAGE)
    assert must(await navigation).status == 200


async def test_NA_064_should_return_when_navigation_is_committed_if_commit_is_specified(
    page: Page, server: Server
) -> None:
    server.set_route("/script.js", lambda request: None)

    def handle(request: TestServerRequest) -> None:
        request.setHeader("content-type", "text/html")
        request.write(b'<title>Hello</title><script src="script.js"></script>')
        request.finish()

    server.set_route("/empty.html", handle)
    response = must(await page.goto(server.EMPTY_PAGE, wait_until="commit"))
    assert response.status == 200
    assert await page.title() == "Hello"


async def test_NA_065_should_wait_for_load_when_iframe_attaches_and_detaches(
    page: Page, server: Server
) -> None:
    def handle_empty(request: TestServerRequest) -> None:
        request.setResponseCode(200)
        request.setHeader("content-type", "text/html")
        request.write(
            b"""
      <body>
        <script>
          const iframe = document.createElement('iframe');
          iframe.src = './iframe.html';
          document.body.appendChild(iframe);
          setTimeout(() => iframe.remove(), 1000);
        </script>
      </body>
    """
        )
        request.finish()

    server.set_route("/empty.html", handle_empty)

    def handle_iframe(request: TestServerRequest) -> None:
        request.setResponseCode(200)
        request.setHeader("content-type", "text/html")
        request.write(
            b"""
      <link rel="stylesheet" href="./style2.css">
    """
        )
        request.finish()

    server.set_route("/iframe.html", handle_iframe)

    # Stall the css so that 'load' does not fire.
    server.set_route("/style2.css", lambda request: None)

    # Make sure that iframe is gone.
    async with page.expect_event("framedetached"):
        await page.goto(server.EMPTY_PAGE, wait_until="load")
    assert await page.query_selector("iframe") is None


async def test_NA_066_should_return_url_with_basic_auth_info(
    page: Page, server: Server
) -> None:
    url = f"http://admin:admin@localhost:{server.PORT}/empty.html"
    await page.goto(url)
    assert page.url == url


async def test_NA_097_should_navigate_while_a_new_service_worker_takes_over(
    page: Page, server: Server, browser_name: str
) -> None:
    if browser_name == "chromium":
        pytest.skip("fixme: https://issues.chromium.org/issues/589233823")

    version = 0

    def handle_worker(request: TestServerRequest) -> None:
        nonlocal version
        version += 1
        request.setHeader("Content-Type", "text/javascript")
        request.write(
            (
                f"// version {version}\n"
                """
                let release;
                self.addEventListener('install', () => self.skipWaiting());
                self.addEventListener('fetch', event => event.respondWith(fetch(event.request)));
                self.addEventListener('message', event => {
                    if (event.data === 'hold') {
                        event.waitUntil(new Promise(f => release = f));
                        return;
                    }
                    // Block the worker, so that the navigation starts before the worker becomes idle.
                    const end = Date.now() + 500;
                    while (Date.now() < end) {}
                    release();
                });
                """
            ).encode()
        )
        request.finish()

    server.set_route("/sw.js", handle_worker)

    await page.goto(server.EMPTY_PAGE)
    registration = await page.evaluate_handle(
        """async () => {
            await navigator.serviceWorker.register('/sw.js');
            const registration = await navigator.serviceWorker.ready;
            registration.active.postMessage('hold');
            return registration;
        }"""
    )
    await registration.evaluate("r => r.update()")
    await page.wait_for_function("r => r.waiting", arg=registration)
    await registration.evaluate("r => r.active.postMessage('release')")
    await page.goto(server.PREFIX + "/title.html")
    await expect(page).to_have_title("Woof-Woof")
