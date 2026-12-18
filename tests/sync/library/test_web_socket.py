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

"""Port of tests/library/web-socket.spec.ts."""

import asyncio
from typing import Any, Callable, List, Optional, TypeVar, Union

import pytest

from playwright._impl._greenlets import wait_for_future
from playwright.sync_api import BrowserContext, Error, Page, WebSocket, Worker
from tests.helpers import web_socket_server
from tests.server import Server, TestServerRequest, WebSocketProtocol
from tests.utils import TARGET_CLOSED_ERROR_MESSAGE

T = TypeVar("T")


@pytest.fixture(params=["dedicated", "service"])
def worker_type(
    request: pytest.FixtureRequest, browser_name: str, is_frozen_webkit: bool
) -> str:
    kind: str = request.param
    if kind == "service" and browser_name != "chromium":
        pytest.skip("Service workers are only supported in Chromium")
    if is_frozen_webkit:
        pytest.skip("frozen WebKit")
    return kind


@pytest.fixture
def socket_worker(
    page: Page, context: BrowserContext, server: Server, worker_type: str
) -> Worker:
    page.goto(server.EMPTY_PAGE)

    def handle(request: TestServerRequest) -> None:
        request.setHeader("Content-Type", "text/javascript")
        request.finish()

    server.set_route("/socket-worker.js", handle)
    owner = page if worker_type == "dedicated" else context
    with owner.expect_event(
        "worker" if worker_type == "dedicated" else "serviceworker"
    ) as worker_info:
        page.evaluate(
            """async workerType => {
              if (workerType === 'dedicated')
                window['socketWorker'] = new Worker('/socket-worker.js');
              else
                await navigator.serviceWorker.register('/socket-worker.js');
            }""",
            worker_type,
        )
    return worker_info.value


def wait_for(page: Page, future: "asyncio.Future[T]") -> T:
    """Like `await future`: runs the Playwright loop until the future is done."""
    wait_for_future(page._loop, page._dispatcher_fiber, future)
    return future.result()


def wait_for_web_socket_frame(page: Page, action: Callable[[], Any]) -> WebSocket:
    """Port of Promise.all([page.waitForEvent('websocket').then(ws => ws.waitForEvent('framereceived')), action()]).

    Like the .then() upstream, it listens to the frames of the WebSocket as the page
    reports it, so it does not miss a frame that arrives right after.
    """
    frame_received: "asyncio.Future[WebSocket]" = asyncio.Future()

    def on_web_socket(ws: WebSocket) -> None:
        ws.once("framereceived", lambda _: frame_received.set_result(ws))

    page.once("websocket", on_web_socket)
    action()
    return wait_for(page, frame_received)


def test_WS_001_should_work_smoke(page: Page, server: Server) -> None:
    server.send_on_web_socket_connection(b"incoming")
    value = page.evaluate(
        """host => {
            let cb;
            const result = new Promise(f => cb = f);
            const ws = new WebSocket('ws://' + host + '/ws');
            ws.addEventListener('message', data => { ws.close(); cb(data.data); });
            return result;
        }""",
        server.HOST,
    )
    assert value == "incoming"


def test_WS_002_should_emit_close_events(page: Page, server: Server) -> None:
    socket_closed: "asyncio.Future[None]" = asyncio.Future()
    log: List[str] = []
    web_socket: Optional[WebSocket] = None

    def on_web_socket(ws: WebSocket) -> None:
        nonlocal web_socket
        log.append(f"open<{ws.url}>")
        web_socket = ws

        def on_close(_: WebSocket) -> None:
            log.append("close")
            socket_closed.set_result(None)

        ws.on("close", on_close)

    page.on("websocket", on_web_socket)
    page.evaluate(
        """host => {
            const ws = new WebSocket('ws://' + host + '/ws');
            ws.addEventListener('open', () => ws.close());
        }""",
        server.HOST,
    )
    wait_for(page, socket_closed)
    assert ":".join(log) == f"open<ws://{server.HOST}/ws>:close"
    assert web_socket
    assert web_socket.is_closed()


def test_WS_003_should_emit_frame_events(page: Page, server: Server) -> None:
    def on_connection(ws: WebSocketProtocol) -> None:
        ws.events.on(
            "message", lambda payload, is_binary: ws.sendMessage(b"incoming", False)
        )

    server.once_web_socket_connection(on_connection)
    socket_closed: "asyncio.Future[None]" = asyncio.Future()
    log: List[str] = []

    def on_web_socket(ws: WebSocket) -> None:
        log.append("open")
        ws.on("framesent", lambda payload: log.append(f"sent<{payload!s}>"))
        ws.on("framereceived", lambda payload: log.append(f"received<{payload!s}>"))

        def on_close(_: WebSocket) -> None:
            log.append("close")
            socket_closed.set_result(None)

        ws.on("close", on_close)

    page.on("websocket", on_web_socket)
    page.evaluate(
        """host => {
            const ws = new WebSocket('ws://' + host + '/ws');
            ws.addEventListener('open', () => ws.send('outgoing'));
            ws.addEventListener('message', () => { ws.close(); });
            window.ws = ws;
        }""",
        server.HOST,
    )
    wait_for(page, socket_closed)
    assert log == ["open", "sent<outgoing>", "received<incoming>", "close"]


def test_WS_004_should_filter_out_the_close_events_when_the_server_closes_with_a_message(
    page: Page, server: Server
) -> None:
    def on_connection(ws: WebSocketProtocol) -> None:
        ws.sendMessage(b"incoming", False)
        ws.events.on(
            "message",
            lambda payload, is_binary: web_socket_server.close_on_reactor_thread(
                ws, 1003, "closed by Playwright test-server"
            ),
        )

    server.once_web_socket_connection(on_connection)
    socket_closed: "asyncio.Future[None]" = asyncio.Future()
    log: List[str] = []

    def on_web_socket(ws: WebSocket) -> None:
        log.append("open")
        ws.on("framesent", lambda payload: log.append(f"sent<{payload!s}>"))
        ws.on("framereceived", lambda payload: log.append(f"received<{payload!s}>"))

        def on_close(_: WebSocket) -> None:
            log.append("close")
            socket_closed.set_result(None)

        ws.on("close", on_close)

    page.on("websocket", on_web_socket)
    page.evaluate(
        """host => {
            const ws = new WebSocket('ws://' + host + '/ws');
            ws.addEventListener('message', () => ws.send('outgoing'));
            window.ws = ws;
        }""",
        server.HOST,
    )
    wait_for(page, socket_closed)
    assert log == ["open", "received<incoming>", "sent<outgoing>", "close"]


def test_WS_005_should_pass_self_as_argument_to_close_event(
    page: Page, server: Server
) -> None:
    socket_closed: "asyncio.Future[WebSocket]" = asyncio.Future()
    web_socket: Optional[WebSocket] = None

    def on_web_socket(ws: WebSocket) -> None:
        nonlocal web_socket
        web_socket = ws
        ws.on("close", lambda arg: socket_closed.set_result(arg))

    page.on("websocket", on_web_socket)
    page.evaluate(
        """host => {
            const ws = new WebSocket('ws://' + host + '/ws');
            ws.addEventListener('open', () => ws.close());
        }""",
        server.HOST,
    )
    event_arg = wait_for(page, socket_closed)
    assert event_arg is web_socket


def test_WS_006_should_emit_binary_frame_events(page: Page, server: Server) -> None:
    done: "asyncio.Future[None]" = asyncio.Future()
    sent: List[Union[str, bytes]] = []

    def on_web_socket(ws: WebSocket) -> None:
        ws.on("close", lambda _: done.set_result(None))
        ws.on("framesent", lambda payload: sent.append(payload))

    page.on("websocket", on_web_socket)
    page.evaluate(
        """host => {
            const ws = new WebSocket('ws://' + host + '/ws');
            ws.addEventListener('open', () => {
                const binary = new Uint8Array(5);
                for (let i = 0; i < 5; ++i)
                    binary[i] = i;
                ws.send('text');
                ws.send(binary);
                ws.close();
            });
        }""",
        server.HOST,
    )
    wait_for(page, done)
    assert sent[0] == "text"
    for i in range(5):
        assert sent[1][i] == i


def test_WS_007_should_emit_error(
    page: Page, server: Server, browser_channel: Optional[str]
) -> None:
    result: "asyncio.Future[str]" = asyncio.Future()

    def on_socket_error(error: str) -> None:
        if not result.done():
            result.set_result(error)

    page.on("websocket", lambda ws: ws.on("socketerror", on_socket_error))
    page.evaluate(
        """host => {
            new WebSocket('ws://' + host + '/bogus-ws');
        }""",
        server.HOST,
    )
    message = wait_for(page, result)
    assert ("" if browser_channel and "msedge" in browser_channel else ": 400") in (
        message
    )


def test_WS_008_should_not_have_stray_error_events(page: Page, server: Server) -> None:
    server.send_on_web_socket_connection(b"incoming")
    error: List[str] = []

    def on_web_socket(ws: WebSocket) -> None:
        ws.on("socketerror", lambda e: error.append(e))

    page.on("websocket", on_web_socket)
    wait_for_web_socket_frame(
        page,
        lambda: page.evaluate(
            """host => {
                window.ws = new WebSocket('ws://' + host + '/ws');
            }""",
            server.HOST,
        ),
    )
    page.evaluate("window.ws.close()")
    assert not error


def test_WS_009_should_reject_wait_for_event_on_socket_close(
    page: Page, server: Server
) -> None:
    server.send_on_web_socket_connection(b"incoming")
    ws = wait_for_web_socket_frame(
        page,
        lambda: page.evaluate(
            """host => {
                window.ws = new WebSocket('ws://' + host + '/ws');
            }""",
            server.HOST,
        ),
    )
    with pytest.raises(Error) as exc_info:
        with ws.expect_event("framesent"):
            page.evaluate("window.ws.close()")
    assert "Socket closed" in exc_info.value.message


def test_WS_010_should_reject_wait_for_event_on_page_close(
    page: Page, server: Server
) -> None:
    server.send_on_web_socket_connection(b"incoming")
    ws = wait_for_web_socket_frame(
        page,
        lambda: page.evaluate(
            """host => {
                window.ws = new WebSocket('ws://' + host + '/ws');
            }""",
            server.HOST,
        ),
    )
    with pytest.raises(Error) as exc_info:
        with ws.expect_event("framesent"):
            page.close()
    assert TARGET_CLOSED_ERROR_MESSAGE in exc_info.value.message


def test_WS_011_should_not_tear_down_the_page_when_a_web_socket_is_opened_inside_a_worker(
    page: Page, server: Server
) -> None:
    # https://github.com/microsoft/playwright/issues/41742
    server.send_on_web_socket_connection(b"incoming")
    page.goto(server.EMPTY_PAGE)
    received = page.evaluate(
        """host => {
            const code = `
              const ws = new WebSocket(${JSON.stringify('ws://' + host + '/ws')});
              ws.addEventListener('message', event => self.postMessage(event.data));
            `;
            const worker = new Worker(URL.createObjectURL(new Blob([code], { type: 'text/javascript' })));
            return new Promise(resolve => worker.addEventListener('message', event => resolve(event.data)));
        }""",
        server.HOST,
    )
    assert received == "incoming"
    # Opening a `WebSocket` inside a worker must not tear down the page session.
    assert page.evaluate("() => 1 + 1") == 2


def test_WS_012_should_turn_off_when_offline(page: Page, server: Server) -> None:
    pytest.skip("fixme")

    socket_promise = server.wait_for_web_socket()
    ws_handle = page.evaluate_handle(
        """async address => {
            const ws = new WebSocket(`ws://${address}/ws`);
            await new Promise(x => ws.onopen = x);
            return ws;
        }""",
        server.HOST,
    )
    socket = wait_for(page, socket_promise)
    failures: List[str] = []
    socket.events.on(
        "message",
        lambda payload, is_binary: failures.append(web_socket_server.to_text(payload)),
    )
    page.context.set_offline(True)
    ws_handle.evaluate("ws => ws.send('if this arrives it failed')")
    result = ws_handle.evaluate(
        """async ws => {
            if (ws.readyState !== WebSocket.CLOSED)
                await new Promise(x => ws.onclose = x);
            return 'successfully closed';
        }"""
    )
    assert failures == []
    assert result == "successfully closed"


def test_WS_013_should_send_extra_http_headers_on_web_socket_handshake(
    page: Page, server: Server, browser_name: str, browser_major_version: int
) -> None:
    # https://github.com/microsoft/playwright/issues/28948
    if browser_name == "chromium" and browser_major_version < 151:
        pytest.skip(
            "fixme: Chromium before 151 does not send extra HTTP headers on WebSocket handshake"
        )

    page.set_extra_http_headers({"foo": "bar"})
    page.goto(server.EMPTY_PAGE)
    request_promise = server.wait_for_web_socket_connection_request()
    page.evaluate(
        "host => { new WebSocket(`ws://${host}/ws`); }",
        server.HOST,
    )
    request = wait_for(page, request_promise)
    assert request.headers["foo"] == "bar"


def test_WS_014_should_send_extra_http_headers_on_web_socket_handshake_from_a_worker(
    page: Page, server: Server, browser_name: str, browser_major_version: int
) -> None:
    # https://github.com/microsoft/playwright/issues/28948
    if browser_name == "chromium" and browser_major_version < 151:
        pytest.skip(
            "fixme: Chromium before 151 does not send extra HTTP headers on WebSocket handshake"
        )

    page.set_extra_http_headers({"foo": "bar"})
    page.goto(server.EMPTY_PAGE)
    request_promise = server.wait_for_web_socket_connection_request()
    page.evaluate(
        """host => {
            const code = `new WebSocket(${JSON.stringify('ws://' + host + '/ws')});`;
            new Worker(URL.createObjectURL(new Blob([code], { type: 'text/javascript' })));
        }""",
        server.HOST,
    )
    request = wait_for(page, request_promise)
    assert request.headers["foo"] == "bar"


def test_WS_041_should_navigate_while_an_iframe_opens_web_sockets(
    page: Page, server: Server
) -> None:
    def parent(req: TestServerRequest) -> None:
        req.setHeader("Content-Type", "text/html")
        req.write(b'<iframe src="/child"></iframe>')
        req.finish()

    def child(req: TestServerRequest) -> None:
        req.setHeader("Content-Type", "text/html")
        req.write(
            b"<script>setInterval(() => new WebSocket('ws://' + location.host + '/ws'), 5)</script>"
        )
        req.finish()

    server.set_route("/parent", parent)
    server.set_route("/child", child)
    for _ in range(20):
        page.goto(server.PREFIX + "/parent")
    assert len(page.frames) == 2
    assert page.evaluate("() => 1 + 1") == 2


def test_WS_042_worker_web_sockets_should_inspect_text_and_binary_frames_and_closure(
    socket_worker: Worker, page: Page, server: Server, worker_type: str
) -> None:
    def on_connection(ws: WebSocketProtocol) -> None:
        ws.events.on("message", lambda data, is_binary: ws.sendMessage(data, is_binary))

    server.once_web_socket_connection(on_connection)
    page_sockets: List[WebSocket] = []
    page.on("websocket", page_sockets.append)
    sent: List[Union[str, bytes]] = []
    received: List[Union[str, bytes]] = []
    closed: "asyncio.Future[WebSocket]" = asyncio.Future()

    def on_socket(ws: WebSocket) -> None:
        ws.on("framesent", sent.append)
        ws.on("framereceived", received.append)
        ws.on("close", closed.set_result)

    socket_worker.once("websocket", on_socket)
    socket_worker.evaluate(
        """url => {
          const ws = new WebSocket(url);
          ws.onopen = () => {
            ws.send('text');
            ws.send(new Uint8Array([0, 1, 255]));
          };
          let messages = 0;
          ws.onmessage = () => {
            if (++messages === 2)
              ws.close();
          };
        }""",
        f"ws://{server.HOST}/ws",
    )
    ws = wait_for(page, closed)
    assert ws.url == f"ws://{server.HOST}/ws"
    assert ws.is_closed()
    assert sent == ["text", bytes([0, 1, 255])]
    assert received == sent
    assert page_sockets == ([ws] if worker_type == "dedicated" else [])


def test_WS_043_worker_web_sockets_should_inspect_connection_errors(
    socket_worker: Worker, page: Page, server: Server, browser_name: str
) -> None:
    error: "asyncio.Future[str]" = asyncio.Future()
    socket_worker.once("websocket", lambda ws: ws.on("socketerror", error.set_result))
    socket_worker.evaluate(
        "url => { new WebSocket(url); }", f"ws://{server.HOST}/bogus-ws"
    )
    assert ("CLOSE_ABNORMAL" if browser_name == "firefox" else ": 400") in wait_for(
        page, error
    )


def test_WS_044_worker_web_sockets_should_wait_for_frames_and_reject_waits_when_the_owner_closes(
    socket_worker: Worker,
    context: BrowserContext,
    page: Page,
    server: Server,
    worker_type: str,
) -> None:
    server.send_on_web_socket_connection(b"incoming")
    socket_promise: "asyncio.Future[WebSocket]" = asyncio.Future()

    def on_socket(ws: WebSocket) -> None:
        def on_frame(payload: Union[str, bytes]) -> None:
            assert payload == "incoming"
            socket_promise.set_result(ws)

        ws.once("framereceived", on_frame)

    socket_worker.once("websocket", on_socket)
    socket_worker.evaluate("url => { new WebSocket(url); }", f"ws://{server.HOST}/ws")
    ws = wait_for(page, socket_promise)
    context.set_default_timeout(100)
    with pytest.raises(Error) as timeout:
        ws.wait_for_event("framesent")
    assert "Timeout 100ms exceeded" in timeout.value.message
    with pytest.raises(
        Error, match="Socket closed|Target page, context or browser has been closed"
    ):
        with ws.expect_event("framesent", timeout=0):
            if worker_type == "dedicated":
                page.evaluate("() => window['socketWorker'].terminate()")
            else:
                context.close()


@pytest.mark.parametrize("action", ["terminate", "navigation"])
def test_WS_045_should_close_dedicated_worker_web_socket_on(
    page: Page, server: Server, is_frozen_webkit: bool, action: str
) -> None:
    if is_frozen_webkit:
        pytest.skip("frozen WebKit")
    page.goto(server.EMPTY_PAGE)
    with page.expect_worker() as worker_info:
        page.evaluate(
            """() => {
          window['socketWorker'] = new Worker(URL.createObjectURL(new Blob([''], { type: 'text/javascript' })));
        }"""
        )
    worker = worker_info.value
    connection = server.wait_for_web_socket()
    with (
        page.expect_websocket() as page_socket_info,
        worker.expect_websocket() as socket_info,
    ):
        worker.evaluate(
            "url => { globalThis['socket'] = new WebSocket(url); }",
            f"ws://{server.HOST}/ws",
        )
        wait_for(page, connection)
    web_socket = socket_info.value
    assert page_socket_info.value == web_socket
    assert not web_socket.is_closed()
    with web_socket.expect_event("close"):
        if action == "terminate":
            page.evaluate("() => window['socketWorker'].terminate()")
        else:
            page.goto(server.PREFIX + "/title.html")
    assert web_socket.is_closed()
