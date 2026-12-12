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

"""Python only: tests of behaviors that no upstream test covers."""
import asyncio
import gc
import subprocess
import sys
import textwrap
import weakref
from pathlib import Path
from typing import Any, Dict, List, Tuple

import pytest

from playwright._impl.event_emitter import EventEmitter
from playwright.async_api import (
    Error,
    Locator,
    Page,
    Request,
    Route,
    async_playwright,
    expect,
)
from tests.server import Server
from tests.utils import TARGET_CLOSED_ERROR_MESSAGE


async def test_should_cancel_underlying_protocol_calls(
    browser_name: str,
    launch_arguments: Dict,
) -> None:
    handler_exception = None

    def exception_handler(loop: asyncio.AbstractEventLoop, context: Dict) -> None:
        nonlocal handler_exception
        handler_exception = context["exception"]

    asyncio.get_running_loop().set_exception_handler(exception_handler)

    async with async_playwright() as p:
        browser = await p[browser_name].launch(**launch_arguments)
        page = await browser.new_page()
        await page.set_content(
            """
            <button disabled onclick="window.clicked = true">click me</button>
            <script>window.clicked = false</script>
            """
        )
        task = asyncio.create_task(page.locator("button").click(timeout=0))
        await page.wait_for_timeout(100)
        assert not task.done()

        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        await page.locator("button").evaluate("button => button.disabled = false")
        await page.wait_for_timeout(700)
        assert not await page.evaluate("window.clicked")
        await browser.close()

    # The actual 'Future exception was never retrieved' is logged inside the Future destructor (__del__).
    gc.collect()

    assert handler_exception is None

    asyncio.get_running_loop().set_exception_handler(None)


async def test_async_playwright_stop_multiple_times() -> None:
    playwright = await async_playwright().start()
    await playwright.stop()
    await playwright.stop()


async def test_cancel_pending_protocol_call_on_playwright_stop(server: Server) -> None:
    server.set_route("/hang", lambda _: None)
    playwright = await async_playwright().start()
    api_request_context = await playwright.request.new_context()
    pending_task = asyncio.create_task(api_request_context.get(server.PREFIX + "/hang"))
    await playwright.stop()
    with pytest.raises(Exception) as exc_info:
        await pending_task
    assert TARGET_CLOSED_ERROR_MESSAGE in str(exc_info.value)


async def test_should_not_throw_with_taskgroup(page: Page) -> None:
    if sys.version_info < (3, 11):
        pytest.skip("TaskGroup is only available in Python 3.11+")

    from builtins import ExceptionGroup  # type: ignore

    async def raise_exception() -> None:
        raise ValueError("Something went wrong")

    with pytest.raises(ExceptionGroup) as exc_info:
        async with asyncio.TaskGroup() as group:  # type: ignore
            group.create_task(page.locator(".this-element-does-not-exist").inner_text())
            group.create_task(raise_exception())
    assert len(exc_info.value.exceptions) == 1
    assert "Something went wrong" in str(exc_info.value.exceptions[0])
    assert isinstance(exc_info.value.exceptions[0], ValueError)
    assert await page.evaluate("() => 11 * 11") == 121


@pytest.mark.slow
def test_stop_does_not_deadlock_with_asyncio_atexit(tmp_path: Path) -> None:
    # Regression test for https://github.com/microsoft/playwright-python/issues/3004.
    # asyncio.run() cancels all remaining tasks (including transport.run()) before
    # calling loop.close(). asyncio-atexit hooks loop.close() to run async cleanup,
    # so awaiting playwright.stop() at that point used to deadlock on a future that
    # the (already cancelled) run task would never set.
    script = tmp_path / "atexit_stop.py"
    script.write_text(
        textwrap.dedent(
            """
            import asyncio

            import asyncio_atexit
            from playwright.async_api import async_playwright


            async def main():
                pw = await async_playwright().start()
                asyncio_atexit.register(lambda: stop(pw))


            async def stop(pw):
                await pw.stop()
                print("STOPPED", flush=True)


            asyncio.run(main())
            """
        )
    )
    result = subprocess.run(
        [sys.executable, str(script)],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert "STOPPED" in result.stdout


class _Payload:
    pass


async def _calls_that_pass(page: Page) -> "weakref.ReferenceType[_Payload]":
    payload = _Payload()
    await page.set_content("<button onclick='window.clicked = true'>Click</button>")
    await page.click("button")
    assert await page.evaluate("window.clicked")
    return weakref.ref(payload)


async def _call_that_fails(page: Page) -> "weakref.ReferenceType[_Payload]":
    payload = _Payload()
    failed = False
    try:
        await page.evaluate("() => { throw new Error('failed') }")
    except Error:
        failed = True
    assert failed
    return weakref.ref(payload)


async def _waits_that_fail(page: Page) -> "weakref.ReferenceType[_Payload]":
    payload = _Payload()
    failed = 0
    try:
        async with page.expect_event("popup", timeout=1):
            pass
    except Error:
        failed += 1
    try:
        await expect(page.locator("nothing")).to_be_visible(timeout=1)
    except AssertionError:
        failed += 1
    assert failed == 2
    return weakref.ref(payload)


async def _stop_without_close(
    browser_name: str, launch_arguments: Dict
) -> "List[weakref.ReferenceType[Any]]":
    # Returns weak references to the implementation objects of a Playwright that
    # is stopped now, with its browser, context and page still open.
    playwright = await async_playwright().start()
    browser = await playwright[browser_name].launch(**launch_arguments)
    page = await browser.new_page()
    objects = (playwright, browser, page.context, page, page.main_frame)
    refs = [weakref.ref(api_object._impl_obj) for api_object in objects]
    del objects
    await playwright.stop()
    # The objects that this code holds answer as before.
    assert playwright[browser_name].name == browser_name
    assert browser.browser_type.name == browser_name
    return refs


async def _close_a_page_with_objects(
    page: Page, server: Server
) -> "Tuple[Request, Locator, List[weakref.ReferenceType[Any]]]":
    # Returns the first request and a locator of a page that is closed now, and
    # weak references to the implementation objects of the page: the page, its
    # frames, its keyboard, the locator, requests, responses, routes and handles.
    refs: "List[weakref.ReferenceType[Any]]" = []
    requests: List[Request] = []

    def track(api_object: Any) -> None:
        refs.append(weakref.ref(api_object._impl_obj))

    def on_request(request: Request) -> None:
        track(request)
        requests.append(request)

    async def handle(route: Route) -> None:
        track(route)
        await route.continue_()

    server.set_redirect("/redirect.html", "/empty.html")
    closing_page = await page.context.new_page()
    closing_page.on("request", on_request)
    closing_page.on("response", track)
    await closing_page.route("**/*", handle)
    await closing_page.goto(server.PREFIX + "/redirect.html")
    await closing_page.set_content(f'<iframe src="{server.EMPTY_PAGE}"></iframe>')
    track(await closing_page.evaluate_handle("document.body"))
    track(await closing_page.evaluate_handle("({})"))
    track(closing_page)
    for frame in closing_page.frames:
        track(frame)
    del frame
    track(closing_page.keyboard)
    locator = closing_page.locator("body")
    track(locator)
    await closing_page.close()
    first_request = requests[0]
    # The closed page has the listener, and the listener has this list.
    requests.clear()
    return first_request, locator, refs


def _not_free(refs: "List[weakref.ReferenceType[Any]]") -> List[str]:
    # The objects that are not free, each with the fields that refer to it.
    result = []
    for target in [ref() for ref in refs]:
        if target is None:
            continue
        holders: List[str] = []
        for referrer in gc.get_referrers(target):
            fields = (
                referrer
                if isinstance(referrer, dict)
                else getattr(referrer, "__dict__", {})
            )
            holders += [
                f"{type(referrer).__name__}.{name}"
                for name, value in fields.items()
                if value is target
            ] or [type(referrer).__name__]
        result.append(f"{target!r} <- {sorted(holders)}")
    return result


async def test_should_free_objects_without_the_cyclic_garbage_collector(
    page: Page, server: Server, browser_name: str, launch_arguments: Dict
) -> None:
    # Regression test for https://github.com/microsoft/playwright-python/issues/3407,
    # https://github.com/microsoft/playwright-python/issues/3408 and
    # https://github.com/microsoft/playwright-python/issues/3414.
    gc.disable()
    try:
        # The locals of the code that made the calls are free when it returns.
        assert (await _calls_that_pass(page))() is None
        ref = await _call_that_fails(page)
        waits_ref = await _waits_that_fail(page)
        # The future of a failed call has the error, and the traceback of the error
        # has the frames of the callers. The event loop holds this future until the
        # task gives the control back.
        await asyncio.sleep(0)
        assert ref() is None
        assert waits_ref() is None

        # An event emitter does not refer to itself.
        emitter = EventEmitter()
        emitter_ref = weakref.ref(emitter)
        del emitter
        assert emitter_ref() is None

        # A request of a closed page gives its redirect, its response, its frame,
        # the page and the child frames of the frame, and the context of the page
        # while the user code holds it. After that, all the objects of the page
        # are free.
        request, locator, refs = await _close_a_page_with_objects(page, server)
        redirect = request.redirected_to
        response = request.existing_response
        assert redirect and redirect.url == server.EMPTY_PAGE
        assert redirect.redirected_from == request
        assert response and response.status == 302
        assert response.request == request
        main_frame = request.frame
        closed_page = main_frame.page
        assert closed_page.is_closed()
        assert closed_page.main_frame == main_frame
        assert closed_page.context == page.context
        assert all(
            child.parent_frame == main_frame for child in main_frame.child_frames
        )
        del request, redirect, response, main_frame, closed_page
        # A locator is not in the tree of the objects. It gives its page too.
        assert locator.page.is_closed()
        assert locator.page.context == page.context
        del locator
        assert _not_free(refs) == []

        # The objects of a Playwright that stops are free too, closed or not.
        assert (
            _not_free(await _stop_without_close(browser_name, launch_arguments)) == []
        )
    finally:
        gc.enable()
