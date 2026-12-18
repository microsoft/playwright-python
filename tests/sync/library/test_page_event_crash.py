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

"""Port of tests/library/page-event-crash.spec.ts."""


import asyncio
import os
import re
import sys
from typing import Any, Awaitable, Callable, List, Optional, TypeVar

import pytest

from playwright._impl._greenlets import wait_for_future
from playwright.sync_api import Error, Page, expect
from tests.server import Server

T = TypeVar("T")


def error_of(action: Callable[[], Any]) -> Any:
    """Like `promise.catch(e => e)`: returns the result or the error."""
    try:
        return action()
    except Exception as e:
        return e


def wait_for(page: Page, awaitable: "Awaitable[T]") -> T:
    """Port of `await promise`: runs the event loop until the awaitable settles."""
    future = asyncio.ensure_future(awaitable)
    wait_for_future(page._loop, page._dispatcher_fiber, future)
    return future.result()


@pytest.fixture(autouse=True)
def before_each(browser_name: str, browser_channel: Optional[str]) -> None:
    if os.environ.get("CI") and sys.platform == "linux" and browser_name == "webkit":
        pytest.skip(
            "crash event takes about a minute to arrive and often exceeds the test timeout"
        )
    if browser_channel == "webkit-wsl":
        pytest.skip("WebKit on WSL is even slower than above ^^ - skipping for now")
    if browser_name != "chromium":
        pytest.skip(
            "crashes the page with toImpl(page) (Page.crash), the Python client can not reach server internals"
        )


@pytest.fixture
def crash(page: Page, browser_name: str) -> Callable[[], None]:
    # The sync API can not start the navigation without waiting for it: crash()
    # returns when the navigation to chrome://crash has failed.
    def do_crash() -> None:
        if browser_name == "chromium":
            error_of(lambda: page.goto("chrome://crash"))

    return do_crash


def test_ER_014_should_emit_crash_event_when_page_crashes(
    page: Page, crash: Callable[[], None]
) -> None:
    page.set_content("<div>This page should crash</div>")
    with page.expect_event("crash") as crash_info:
        crash()
    assert crash_info.value == page


def test_ER_023_should_report_navigation_after_a_crash(
    page: Page,
    crash: Callable[[], None],
    server: Server,
    browser_name: str,
    headless: bool,
) -> None:
    if browser_name != "chromium" or headless:
        pytest.skip("Crashed tabs can recover in headed Chromium.")

    page.goto(server.EMPTY_PAGE)
    with page.expect_popup() as popup_info:
        page.evaluate(
            "url => window.open(url)", server.CROSS_PROCESS_PREFIX + "/empty.html"
        )
    popup = popup_info.value
    popup.wait_for_load_state()
    with page.expect_event("crash"):
        crash()

    with page.expect_event("framenavigated") as navigated_info:
        popup.evaluate(
            "url => window.opener.location.href = url",
            server.PREFIX + "/one-style.html",
        )
    assert navigated_info.value == page.main_frame
    assert page.url == server.PREFIX + "/one-style.html"


def test_ER_015_should_throw_on_any_action_after_page_crashes(
    page: Page, crash: Callable[[], None], server: Server, browser_name: str
) -> None:
    page.set_content("<div>This page should crash</div>")
    with page.expect_event("crash"):
        crash()

    def expect_crash_error(error: Optional[Exception]) -> None:
        assert error, "action should reject after crash"
        assert isinstance(error, Error)
        # In Firefox, crashed page is sometimes "closed".
        if browser_name == "firefox":
            assert (
                "has been closed" in error.message or "crashed" in error.message
            ), error.message
        else:
            assert "crashed" in error.message

    def error_or_none(action: Callable[[], Any]) -> Optional[Exception]:
        try:
            action()
            return None
        except Exception as e:
            return e

    expect_crash_error(error_or_none(lambda: page.evaluate("() => {}")))
    expect_crash_error(error_or_none(lambda: page.goto(server.EMPTY_PAGE)))
    expect_crash_error(error_or_none(page.reload))


def test_ER_016_expect_should_not_hang_when_page_crashed(
    page: Page, crash: Callable[[], None], sync_gather: Callable[..., List[Any]]
) -> None:
    error, _ = sync_gather(
        lambda: error_of(lambda: expect(page.get_by_text("child")).to_be_visible()),
        crash,
    )
    assert isinstance(error, (Error, AssertionError))


def test_ER_017_should_cancel_wait_for_event_when_page_crashes(
    page: Page, crash: Callable[[], None]
) -> None:
    page.set_content("<div>This page should crash</div>")
    with pytest.raises(Error) as exc_info:
        with page.expect_event("response"):
            crash()
    assert "Page crashed" in exc_info.value.message


def test_ER_018_should_cancel_navigation_when_page_crashes(
    server: Server,
    page: Page,
    crash: Callable[[], None],
    sync_gather: Callable[..., List[Any]],
) -> None:
    page.set_content("<div>This page should crash</div>")
    server.set_route("/one-style.css", lambda request: None)

    def wait_for_navigation_and_crash() -> None:
        with page.expect_navigation(wait_until="domcontentloaded"):
            pass
        crash()

    error, _ = sync_gather(
        lambda: error_of(lambda: page.goto(server.PREFIX + "/one-style.html")),
        wait_for_navigation_and_crash,
    )
    assert isinstance(error, Error)
    assert "Page crashed" in error.message


def test_ER_019_should_be_able_to_close_context_when_page_crashes(
    page: Page, crash: Callable[[], None]
) -> None:
    page.set_content("<div>This page should crash</div>")
    with page.expect_event("crash"):
        crash()
    page.context.close()


def test_ER_020_should_be_able_to_close_page_after_crash(
    page: Page, crash: Callable[[], None]
) -> None:
    page.set_content("<div>This page should crash</div>")
    with page.expect_event("crash"):
        crash()
    # Give the browser a chance to erroneously "close" the crashed page.
    wait_for(page, asyncio.sleep(3))
    assert page.is_closed() is False
    assert page.context.pages == [page]
    page.close()
    assert page.is_closed() is True
    assert page.context.pages == []


def test_ER_021_should_reject_in_flight_worker_evaluate_when_page_crashes(
    page: Page,
    crash: Callable[[], None],
    server: Server,
    sync_gather: Callable[..., List[Any]],
) -> None:
    page.goto(server.EMPTY_PAGE)
    with page.expect_worker() as worker_info:
        page.evaluate(
            """() => new Worker(URL.createObjectURL(
        new Blob(['self.onmessage = () => {}'], { type: 'application/javascript' })))"""
        )
    worker = worker_info.value
    with worker.expect_event("close"):
        error, _ = sync_gather(
            # never resolves in-worker
            lambda: error_of(lambda: worker.evaluate("() => new Promise(() => {})")),
            crash,
        )
        assert isinstance(error, Error)
        # Chromium may detach the worker before it reports the crash.
        assert re.search(
            r"Page crashed|Target page, context or browser has been closed",
            error.message,
        )
    assert page.workers == []
