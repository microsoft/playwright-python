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

"""Port of tests/page/page-event-console.spec.ts."""


import asyncio
import re
import time
from typing import Any, Callable, List, Optional

import pytest

from playwright.async_api import ConsoleMessage, Page
from tests.server import Server


async def poll_until_equal(
    page: Page, actual: Callable[[], Any], expected: Any, timeout: float = 5000
) -> None:
    """Port of `await expect.poll(actual).toEqual(expected)`."""
    deadline = time.monotonic() + timeout / 1000
    while actual() != expected and time.monotonic() < deadline:
        await page.wait_for_timeout(100)
    assert actual() == expected


def count_client_handles(page: Page) -> int:
    return sum(
        obj._type in ("JSHandle", "ElementHandle")
        for obj in page._impl_obj._connection._objects.values()
    )


async def test_CM_021_should_stream_console_text_without_argument_handles(
    page: Page, server: Server
) -> None:
    before = count_client_handles(page)
    messages: List[ConsoleMessage] = []
    page.on("console", lambda message: messages.append(message), omit_args=True)
    server.set_content(
        "/consoletext.html",
        """<body><script>
    for (let i = 0; i < 300; i++)
      console.log('message', { i }, document.body);
  </script></body>""",
        "text/html",
    )
    await page.goto(server.PREFIX + "/consoletext.html")
    assert len(messages) == 300
    assert messages[0].type == "log"
    assert "message" in messages[0].text
    assert messages[0].location["url"] == server.PREFIX + "/consoletext.html"
    assert messages[0].location["line"] == 2
    assert isinstance(messages[0].location["column"], (int, float))
    assert isinstance(messages[0].timestamp, (int, float))
    assert messages[0].page == page
    assert messages[0].worker is None
    assert messages[0].args == []
    assert count_client_handles(page) == before
    await page.clear_console_messages()
    assert count_client_handles(page) == before


async def test_CM_022_should_keep_console_arguments_with_a_console_text_listener(
    page: Page,
) -> None:
    text_promise: asyncio.Future[ConsoleMessage] = (
        asyncio.get_running_loop().create_future()
    )
    page.once("console", text_promise.set_result, omit_args=True)
    async with page.context.expect_event("console") as message_info:
        await page.evaluate("() => console.log({ foo: 'bar' }, document.body)")
    text = await text_promise
    message = await message_info.value
    assert text.text == message.text
    assert text.type == message.type
    assert text.location == message.location
    assert text.timestamp == message.timestamp
    assert text.args == []
    assert await message.args[0].json_value() == {"foo": "bar"}
    element = message.args[1].as_element()
    assert element
    assert await element.evaluate("element => element.tagName") == "BODY"


async def test_CM_023_should_stream_context_console_text_without_argument_handles(
    page: Page,
) -> None:
    before = count_client_handles(page)
    message_promise: asyncio.Future[ConsoleMessage] = (
        asyncio.get_running_loop().create_future()
    )
    page.context.once("console", message_promise.set_result, omit_args=True)
    await page.evaluate("() => console.log('context message', { foo: 'bar' })")
    message = await message_promise
    assert "context message" in message.text
    assert message.page == page
    assert message.args == []
    assert count_client_handles(page) == before


async def test_CM_024_should_remove_console_text_subscriptions_independently(
    page: Page,
) -> None:
    text_messages: List[ConsoleMessage] = []
    console_messages: List[ConsoleMessage] = []

    def on_text(message: ConsoleMessage) -> None:
        text_messages.append(message)

    def on_console(message: ConsoleMessage) -> None:
        console_messages.append(message)

    page.on("console", on_text, omit_args=True)
    page.on("console", on_console)
    await page.evaluate("() => console.log({ first: true })")
    page.remove_listener("console", on_text)
    await page.evaluate("() => console.log({ second: true })")
    assert len(text_messages) == 1
    assert len(console_messages) == 2
    assert await console_messages[1].args[0].json_value() == {"second": True}
    page.on("console", on_text, omit_args=True)
    page.remove_listener("console", on_console)
    before = count_client_handles(page)
    await page.evaluate("() => console.log({ third: true })")
    assert len(text_messages) == 2
    assert len(console_messages) == 2
    assert count_client_handles(page) == before


async def test_CM_025_should_omit_console_arguments_per_listener_on_the_same_page(
    page: Page,
) -> None:
    text_messages: List[ConsoleMessage] = []
    messages: List[ConsoleMessage] = []
    page.on("console", lambda message: text_messages.append(message), omit_args=True)
    page.on("console", lambda message: messages.append(message), omit_args=False)
    await page.evaluate("() => console.log({ foo: 'bar' })")
    assert len(text_messages) == 1
    assert len(messages) == 1
    assert text_messages[0].text == messages[0].text
    assert text_messages[0].args == []
    assert await messages[0].args[0].json_value() == {"foo": "bar"}


async def test_CM_026_should_remove_all_console_listeners_with_omitted_arguments(
    page: Page,
) -> None:
    messages: List[ConsoleMessage] = []

    def listener(message: ConsoleMessage) -> None:
        messages.append(message)

    # Python: addListener, removeAllListeners and prependListener are on the implementation.
    wrapped = page._wrap_handler(listener)
    page._impl_obj.add_listener("console", wrapped, omit_args=True)
    await page.evaluate("() => console.log({ first: true })")
    page._impl_obj.remove_all_listeners("console")
    before = count_client_handles(page)
    await page.evaluate("() => console.log({ second: true })")
    assert len(messages) == 1
    assert count_client_handles(page) == before
    page._impl_obj.prepend_listener("console", wrapped, omit_args=True)
    await page.evaluate("() => console.log({ third: true })")
    assert len(messages) == 2
    assert messages[1].args == []
    assert count_client_handles(page) == before


async def test_CM_027_should_keep_console_history_arguments_with_omitted_listener_arguments(
    page: Page,
) -> None:
    messages: List[ConsoleMessage] = []
    page.on("console", lambda message: messages.append(message), omit_args=True)
    await page.evaluate("() => console.log({ foo: 'bar' })")
    history = await page.console_messages()
    assert len(messages) == 1
    assert messages[0].args == []
    assert len(history) == 1
    assert await history[0].args[0].json_value() == {"foo": "bar"}


async def test_CM_028_should_call_console_listeners_in_order_with_omitted_arguments(
    page: Page,
) -> None:
    calls: List[str] = []
    page.on("console", lambda message: calls.append("second"), omit_args=True)
    page.on("console", lambda message: calls.append("third"))
    # Python: prependListener is on the implementation.
    page._impl_obj.prepend_listener(
        "console", lambda message: calls.append("first"), omit_args=True
    )
    page.context.on("console", lambda message: calls.append("fourth"))
    await page.evaluate("() => console.log('hello')")
    assert calls == ["first", "second", "third", "fourth"]


async def test_CM_029_should_receive_all_messages_after_console_messages_with_omitted_arguments(
    page: Page,
) -> None:
    await page.evaluate(
        """() => {
    let i = 0;
    const log = () => {
      for (let j = 0; j < 5; j++)
        console.log('message' + i++);
      if (i < 100)
        setTimeout(log, 0);
    };
    setTimeout(log, 0);
  }"""
    )
    messages = await page.console_messages()
    page.on("console", lambda message: messages.append(message), omit_args=True)
    await poll_until_equal(
        page,
        lambda: [message.text for message in messages],
        [f"message{i}" for i in range(100)],
    )


async def test_CM_001_should_work_smoke(page: Page, browser_name: str) -> None:
    messages: List[ConsoleMessage] = []
    page.once("console", lambda m: messages.append(m))
    async with page.expect_event("console"):
        await page.evaluate("() => console.log('hello', 5, { foo: 'bar' })")
    message = messages[0]
    if browser_name != "firefox":
        assert message.text == "hello 5 {foo: bar}"
    else:
        assert message.text == "hello 5 JSHandle@object"
    assert message.type == "log"
    assert await message.args[0].json_value() == "hello"
    assert await message.args[1].json_value() == 5
    assert await message.args[2].json_value() == {"foo": "bar"}


async def test_CM_002_should_emit_same_log_twice(page: Page) -> None:
    messages: List[str] = []
    page.on("console", lambda m: messages.append(m.text))
    await page.evaluate(
        """() => {
    for (let i = 0; i < 2; ++i)
      console.log('hello');
  }"""
    )
    assert messages == ["hello", "hello"]


async def test_CM_003_should_use_text_for_inspection(page: Page) -> None:
    text: Optional[str] = None

    def inspect(value: ConsoleMessage) -> None:
        nonlocal text
        text = str(value)

    page.on("console", inspect)
    await page.evaluate("() => console.log('Hello world')")
    assert text == "Hello world"


async def test_CM_004_should_work_for_different_console_api_calls(page: Page) -> None:
    messages: List[ConsoleMessage] = []
    page.on("console", lambda msg: messages.append(msg))
    # All console events will be reported before `page.evaluate` is finished.
    await page.evaluate(
        """() => {
    // A pair of time/timeEnd generates only one Console API call.
    console.time('calling console.time');
    console.timeEnd('calling console.time');
    console.trace('calling console.trace');
    console.dir('calling console.dir');
    console.warn('calling console.warn');
    console.error('calling console.error');
    console.info('calling console.info');
    console.debug('calling console.debug');
    console.log(Promise.resolve('should not wait until resolved!'));
  }"""
    )

    # WebKit uses console.debug() to report binding calls, make sure they don't get reported.
    async def foobar(_: Any, value: Any) -> Any:
        return await page.evaluate("value => console.log(value)", value)

    await page.expose_binding("foobar", foobar)
    await page.evaluate("() => window['foobar']('Using bindings')")

    assert [msg.type for msg in messages] == [
        "timeEnd",
        "trace",
        "dir",
        "warning",
        "error",
        "info",
        "debug",
        "log",
        "log",
    ]
    assert "calling console.time" in messages[0].text
    assert [msg.text for msg in messages[1:]] == [
        "calling console.trace",
        "calling console.dir",
        "calling console.warn",
        "calling console.error",
        "calling console.info",
        "calling console.debug",
        "Promise",
        "Using bindings",
    ]


async def test_CM_005_should_format_the_message_correctly_with_time_time_log_time_end(
    page: Page, browser_name: str
) -> None:
    if browser_name == "firefox":
        pytest.skip("fixme: https://github.com/microsoft/playwright/issues/10580")
    messages: List[ConsoleMessage] = []
    page.on("console", lambda msg: messages.append(msg))
    await page.evaluate(
        """async () => {
    console.time('foo time');
    await new Promise(x => window.builtins.setTimeout(x, 100));
    console.timeLog('foo time');
    await new Promise(x => window.builtins.setTimeout(x, 100));
    console.timeEnd('foo time');
  }"""
    )
    assert len(messages) == 2
    if browser_name == "webkit":
        assert messages[0].type == "timeEnd"
    elif browser_name == "chromium":
        assert messages[0].type == "log"
    elif browser_name == "firefox":
        assert messages[0].type == "timeLog"
    assert messages[1].type == "timeEnd"

    # WebKit has no space before the unit: https://bugs.webkit.org/show_bug.cgi?id=233556
    # Firefox/Bidi has no fractional part.
    assert re.search(r"foo time: \d+(.\d+)? ?ms", messages[0].text)
    assert re.search(r"foo time: \d+(.\d+)? ?ms", messages[1].text)


async def test_CM_006_should_not_fail_for_window_object(
    page: Page, browser_name: str
) -> None:
    messages: List[ConsoleMessage] = []
    page.once("console", lambda msg: messages.append(msg))
    async with page.expect_event("console"):
        await page.evaluate("() => console.error(window)")
    message = messages[0]
    if browser_name != "firefox":
        assert message.text == "Window"
    else:
        assert message.text == "JSHandle@object"


async def test_CM_007_should_not_fail_for_object_that_can_t_be_coerced_to_a_primitive(
    page: Page, browser_name: str
) -> None:
    messages: List[ConsoleMessage] = []
    page.once("console", lambda msg: messages.append(msg))
    async with page.expect_event("console"):
        await page.evaluate(
            "() => console.log({ toString() { return {}; }, valueOf() { return {}; } })"
        )
    message = messages[0]
    if browser_name != "firefox":
        assert re.search(
            r"\{toString: (Function)?, valueOf: (Function)?\}", message.text
        )
    else:
        assert message.text == "JSHandle@object"


async def test_CM_008_should_trigger_correct_log(
    page: Page, server: Server, browser_name: str, is_win: bool
) -> None:
    if browser_name == "webkit" and is_win:
        pytest.skip("Upstream issue https://bugs.webkit.org/show_bug.cgi?id=229515")
    await page.goto("about:blank")
    async with page.expect_event("console") as message_info:
        await page.evaluate("async url => fetch(url).catch(e => {})", server.EMPTY_PAGE)
    message = await message_info.value
    assert re.search(r"Access-Control-Allow-Origin|CORS", message.text)
    assert message.type == "error"


async def test_CM_009_should_have_location_for_console_api_calls(
    page: Page, server: Server
) -> None:
    await page.goto(server.EMPTY_PAGE)
    async with page.expect_event(
        "console", lambda m: m.text.startswith("here:")
    ) as message_info:
        await page.goto(server.PREFIX + "/consolelog.html")
    message = await message_info.value
    assert message.type == "log"
    # Engines have different column notion.
    location = message.location
    assert {
        "url": location["url"],
        "line": location["line"],
        "lineNumber": location["lineNumber"],
    } == {
        "url": server.PREFIX + "/consolelog.html",
        "line": 7,
        "lineNumber": 7,
    }


async def test_CM_010_should_not_throw_when_there_are_console_messages_in_detached_iframes(
    page: Page, server: Server
) -> None:
    # @see https://github.com/GoogleChrome/puppeteer/issues/3865
    await page.goto(server.EMPTY_PAGE)
    async with page.expect_popup() as popup_info:
        await page.evaluate(
            """async () => {
      // 1. Create a popup that Playwright is not connected to.
      const win = window.open('');
      window['_popup'] = win;
      if (window.document.readyState !== 'complete')
        await new Promise(f => window.addEventListener('load', f));
      // 2. In this popup, create an iframe that console.logs a message.
      win.document.body.innerHTML = `<iframe src='/consolelog.html'></iframe>`;
      const frame = win.document.querySelector('iframe');
      if (!frame.contentDocument || frame.contentDocument.readyState !== 'complete')
        await new Promise(f => frame.addEventListener('load', f));
      // 3. After that, remove the iframe.
      frame.remove();
    }"""
        )
    popup = await popup_info.value
    # 4. Connect to the popup and make sure it doesn't throw.
    assert await popup.evaluate("1 + 1") == 2


async def test_CM_011_should_use_object_previews_for_arrays_and_objects(
    page: Page, browser_name: str
) -> None:
    text: Optional[str] = None

    def on_console(message: ConsoleMessage) -> None:
        nonlocal text
        text = message.text

    page.on("console", on_console)
    await page.evaluate("() => console.log([1, 2, 3], { a: 1 }, window)")

    if browser_name != "firefox":
        assert text == "[1, 2, 3] {a: 1} Window"
    else:
        assert text == "Array JSHandle@object JSHandle@object"


async def test_CM_012_should_use_object_previews_for_errors(
    page: Page, browser_name: str
) -> None:
    text: Optional[str] = None

    def on_console(message: ConsoleMessage) -> None:
        nonlocal text
        text = message.text

    page.on("console", on_console)
    await page.evaluate("() => console.log(new Error('Exception'))")
    assert text is not None
    if browser_name == "firefox":
        assert text == "Error"
    elif browser_name == "chromium":
        assert ".evaluate" in text
    elif browser_name == "webkit":
        assert text == "Error: Exception"


async def test_CM_013_do_not_update_console_count_on_unhandled_rejections(
    page: Page,
) -> None:
    messages: List[str] = []

    def console_event_listener(m: ConsoleMessage) -> None:
        messages.append(m.text)

    page.on("console", console_event_listener)

    await page.evaluate(
        """() => {
    const fail = async () => Promise.reject(new Error('error'));
    console.log('begin');
    void fail();
    void fail();
    fail().catch(() => {
      console.log('end');
    });
  }"""
    )

    await poll_until_equal(page, lambda: messages, ["begin", "end"])


async def test_CM_014_should_have_timestamp(page: Page) -> None:
    # Generous slack to absorb host wall-clock resolution (e.g. ~15.6ms on Windows)
    # vs sub-millisecond browser timestamps.
    before = time.time() * 1000 - 100
    async with page.expect_event("console") as message_info:
        await page.evaluate("() => console.log('timestamp test')")
    message = await message_info.value
    after = time.time() * 1000 + 100
    assert message.timestamp >= before
    assert message.timestamp <= after


async def test_CM_015_should_have_increasing_timestamps(page: Page) -> None:
    messages: List[ConsoleMessage] = []
    page.on("console", lambda msg: messages.append(msg))
    await page.evaluate(
        """() => {
    console.log('first');
    console.log('second');
    console.log('third');
  }"""
    )
    assert len(messages) == 3
    for i in range(1, len(messages)):
        assert messages[i].timestamp >= messages[i - 1].timestamp


async def test_CM_016_should_have_timestamp_in_console_messages(page: Page) -> None:
    # Generous slack to absorb host wall-clock resolution (e.g. ~15.6ms on Windows)
    # vs sub-millisecond browser timestamps.
    before = time.time() * 1000 - 100
    await page.evaluate("() => console.log('stored message')")
    after = time.time() * 1000 + 100
    messages = await page.console_messages()
    assert len(messages) >= 1
    last = messages[-1]
    assert last.text == "stored message"
    assert last.timestamp >= before
    assert last.timestamp <= after


async def test_CM_017_console_messages_should_work(page: Page) -> None:
    await page.evaluate(
        """() => {
    for (let i = 0; i < 301; i++)
      console.log('message' + i);
  }"""
    )

    messages = await page.console_messages()
    objects = [{"text": m.text, "type": m.type, "page": m.page} for m in messages]

    expected = []
    for i in range(201, 301):
        expected.append({"text": "message" + str(i), "type": "log", "page": page})

    assert len(objects) >= 100, "should be at least 100 messages"
    start = len(objects) - len(expected)
    assert objects[start:] == expected, "should return last messages"


async def test_CM_018_clear_console_messages_should_work(page: Page) -> None:
    await page.evaluate(
        """() => {
    console.log('message1');
    console.log('message2');
  }"""
    )

    messages = await page.console_messages()
    assert "message1" in [m.text for m in messages]
    assert "message2" in [m.text for m in messages]

    await page.clear_console_messages()

    messages = await page.console_messages()
    assert messages == []

    await page.evaluate("() => console.log('message3')")
    messages = await page.console_messages()
    assert len(messages) == 1
    assert messages[0].text == "message3"


async def test_CM_019_console_messages_since_navigation_filter_should_work(
    page: Page, server: Server
) -> None:
    await page.evaluate("() => console.log('before navigation')")
    await page.goto(server.EMPTY_PAGE)
    await page.evaluate("() => console.log('after navigation')")

    all_messages = await page.console_messages(filter="all")
    assert "before navigation" in [m.text for m in all_messages]
    assert "after navigation" in [m.text for m in all_messages]

    # since-navigation is the default
    since_nav = await page.console_messages()
    assert "before navigation" not in [m.text for m in since_nav]
    assert "after navigation" in [m.text for m in since_nav]


async def test_CM_020_page_errors_since_navigation_filter_should_work(
    page: Page, server: Server
) -> None:
    server.set_content(
        "/page1", "<script>throw new Error('page1 error');</script>", "text/html"
    )
    server.set_content(
        "/page2", "<script>throw new Error('page2 error');</script>", "text/html"
    )

    await page.goto(server.PREFIX + "/page1")
    await page.goto(server.PREFIX + "/page2")

    all_errors = await page.page_errors(filter="all")
    assert "page1 error" in [e.message for e in all_errors]
    assert "page2 error" in [e.message for e in all_errors]

    # since-navigation is the default
    since_nav = await page.page_errors()
    assert "page1 error" not in [e.message for e in since_nav]
    assert "page2 error" in [e.message for e in since_nav]
