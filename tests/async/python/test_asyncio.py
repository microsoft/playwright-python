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
from typing import Dict

import pytest

from playwright._impl.event_emitter import EventEmitter, Listener
from playwright._impl.utils.tasks import wait_for_next_task
from playwright.async_api import Error, Page, async_playwright
from tests.server import Server
from tests.utils import TARGET_CLOSED_ERROR_MESSAGE


async def test_remove_all_listeners_should_call_overridden_remove_listener() -> None:
    removed = []

    class SubscribedEmitter(EventEmitter):
        def remove_listener(self, type: str, listener: Listener) -> EventEmitter:
            removed.append(type)
            return super().remove_listener(type, listener)

    emitter = SubscribedEmitter()
    emitter.on("event", lambda: None)
    emitter.on("event", lambda: None)
    emitter.remove_all_listeners("event")
    assert removed == ["event", "event"]
    assert emitter.listener_count("event") == 0

    emitter.on("other", lambda: None)
    emitter.remove_all_listeners()
    assert removed == ["event", "event", "other"]
    assert emitter.event_names() == []


async def test_task_boundary_should_not_wait_for_unrelated_work() -> None:
    # Regression test for https://github.com/microsoft/playwright-python/issues/3450.
    turns = 0
    running = True

    async def busy() -> None:
        nonlocal turns
        while running:
            turns += 1
            await asyncio.sleep(0)

    future: "asyncio.Future[None]" = asyncio.get_running_loop().create_future()

    async def reaction() -> None:
        await asyncio.gather(future)

    reaction_task = asyncio.create_task(reaction())
    task = asyncio.create_task(busy())
    await asyncio.sleep(0)
    future.set_result(None)
    turns = 0
    try:
        await wait_for_next_task()
        assert reaction_task.done()
        assert turns < 10
    finally:
        running = False
        await asyncio.gather(task, reaction_task)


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


async def test_should_free_objects_without_the_cyclic_garbage_collector(
    page: Page,
) -> None:
    # Regression test for https://github.com/microsoft/playwright-python/issues/3407
    # and https://github.com/microsoft/playwright-python/issues/3408.
    gc.disable()
    try:
        # The locals of the code that made the calls are free when it returns.
        assert (await _calls_that_pass(page))() is None
        ref = await _call_that_fails(page)
        # The future of a failed call has the error, and the traceback of the error
        # has the frames of the callers. The event loop holds this future until the
        # task gives the control back.
        await asyncio.sleep(0)
        assert ref() is None

        # An event emitter does not refer to itself.
        emitter = EventEmitter()
        emitter_ref = weakref.ref(emitter)
        del emitter
        assert emitter_ref() is None
    finally:
        gc.enable()
