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

"""Port of tests/library/chromium/connect-over-cdp.spec.ts."""

import asyncio
import concurrent.futures
import json
import os
import platform
import re
import signal
import sys
import urllib.parse
import urllib.request
from contextlib import suppress
from pathlib import Path
from typing import Any, Callable, Dict, Generator, List, Optional

import pytest

from playwright._impl._async_base import mapping as api_mapping
from playwright._impl.utils.tasks import fire_and_forget
from playwright.async_api import (
    Browser,
    BrowserType,
    Error,
    Page,
    Playwright,
    async_playwright,
    expect,
)
from tests.helpers.proxy_server import ProxyServer
from tests.helpers.remote_server import ChildProcess, RemoteServer
from tests.server import Server, TestServerRequest, WebSocketProtocol, find_free_port

pytestmark = pytest.mark.only_browser("chromium")


@pytest.fixture
def port() -> int:
    """Port of `9339 + testInfo.workerIndex`: a free port for --remote-debugging-port."""
    return find_free_port()


@pytest.fixture
def proxy_server() -> Generator[ProxyServer, None, None]:
    proxy = ProxyServer()
    yield proxy
    proxy.stop()


async def launch(
    browser_type: BrowserType, launch_arguments: Dict, port: int, *args: str
) -> Browser:
    return await browser_type.launch(
        **launch_arguments, args=[f"--remote-debugging-port={port}", *args]
    )


def http_get(url: str) -> str:
    """Port of the http.get() calls: the body of a GET request."""
    with urllib.request.urlopen(url) as response:
        return response.read().decode()


async def start_playwright_with_env(
    monkeypatch: pytest.MonkeyPatch, env: Dict[str, str]
) -> Playwright:
    """Starts a new Playwright whose driver has env in its environment.

    Upstream sets process.env in the test process, which runs the Playwright server.
    The Python driver is another process, and it reads its environment when it starts.
    """
    with monkeypatch.context() as patch:
        for name, value in env.items():
            patch.setenv(name, value)
        return await async_playwright().start()


async def test_CD_001_should_connect_to_an_existing_cdp_session(
    browser_type: BrowserType,
    launch_arguments: Dict,
    tmp_path: Path,
    is_linux: bool,
) -> None:
    config_home = tmp_path / "config"
    user_data_dir = config_home / "google-chrome"
    browser_server = await browser_type.launch_persistent_context(
        user_data_dir, **launch_arguments, args=["--remote-debugging-port=0"]
    )
    try:
        # The browser writes this file some time after the launch, and not atomically.
        active_port = ""
        # Python: expect.poll() with the upstream expectation timeout.
        deadline = asyncio.get_running_loop().time() + 10
        while (
            not re.match(r"^\d+\n/devtools/browser/.+", active_port)
            and asyncio.get_running_loop().time() < deadline
        ):
            try:
                active_port = (user_data_dir / "DevToolsActivePort").read_text()
            except OSError:
                active_port = ""
            if not re.match(r"^\d+\n/devtools/browser/.+", active_port):
                await asyncio.sleep(0.1)
        assert re.match(r"^\d+\n/devtools/browser/.+", active_port)
        port = active_port.split("\n")[0]
        cdp_browser = await browser_type.connect_over_cdp(
            endpoint_url=f"http://127.0.0.1:{port}/",
        )
        contexts = cdp_browser.contexts
        assert len(contexts) == 1
        await cdp_browser.close()

        url_browser = await browser_type.connect_over_cdp(
            "remote-debugging://chromium?"
            + urllib.parse.urlencode({"userDataDir": str(user_data_dir)})
        )
        assert len(url_browser.contexts) == 1
        await url_browser.close()

        if is_linux:
            environments: List[Dict[str, Optional[str]]] = [
                {
                    "CHROME_USER_DATA_DIR": "",
                    "CHROME_CONFIG_HOME": "",
                    "XDG_CONFIG_HOME": str(config_home),
                },
                {
                    "CHROME_USER_DATA_DIR": "",
                    "CHROME_CONFIG_HOME": str(config_home),
                    "XDG_CONFIG_HOME": str(tmp_path / "unused-config"),
                },
                {
                    "CHROME_USER_DATA_DIR": str(user_data_dir),
                    "CHROME_CONFIG_HOME": str(tmp_path / "unused-config"),
                    "XDG_CONFIG_HOME": str(tmp_path / "unused-xdg-config"),
                },
            ]
            for env in environments:
                # Python: use the Python client in the child process.
                child = ChildProcess(
                    [
                        sys.executable,
                        "-c",
                        """
import asyncio
from playwright.async_api import async_playwright

async def main():
    async with async_playwright() as playwright:
        browser = await playwright.chromium.connect_over_cdp('chrome')
        print('contexts: ' + str(len(browser.contexts)))
        await browser.close()

asyncio.run(main())
""",
                    ],
                    env=env,
                )
                assert await asyncio.to_thread(child.exit_code) == 0, child.output
                assert "contexts: 1" in child.output
    finally:
        await browser_server.close()


async def test_CD_002_should_connect_when_an_existing_page_has_no_renderer(
    browser_type: BrowserType, launch_arguments: Dict, port: int, server: Server
) -> None:
    browser_server = await launch(browser_type, launch_arguments, port)
    try:
        # Prepare a page without a renderer, e.g. one discarded by the Memory Saver.
        cdp_browser1 = await browser_type.connect_over_cdp(
            endpoint_url=f"http://127.0.0.1:{port}/",
        )
        context1 = cdp_browser1.contexts[0]
        healthy_page1 = await context1.new_page()
        await healthy_page1.goto(server.PREFIX + "/title.html")
        crashed_page1 = await context1.new_page()
        await crashed_page1.goto(server.EMPTY_PAGE)
        async with crashed_page1.expect_event("crash"):
            crash_task = asyncio.create_task(crashed_page1.goto("chrome://crash"))
        with suppress(Error):
            await crash_task
        await cdp_browser1.close()

        # Connecting again should not hang on the page without a renderer,
        # and should not report it at all.
        cdp_browser2 = await browser_type.connect_over_cdp(
            endpoint_url=f"http://127.0.0.1:{port}/",
        )
        pages = cdp_browser2.contexts[0].pages
        assert [page.url for page in pages] == [server.PREFIX + "/title.html"]
        assert await pages[0].title() == "Woof-Woof"
        await cdp_browser2.close()
    finally:
        await browser_server.close()


async def test_CD_003_should_connect_when_the_opener_of_an_existing_page_has_no_renderer(
    browser_type: BrowserType, launch_arguments: Dict, port: int, server: Server
) -> None:
    # The popup should be in a different process to survive the crash of the opener.
    browser_server = await launch(
        browser_type, launch_arguments, port, "--site-per-process"
    )
    try:
        cdp_browser1 = await browser_type.connect_over_cdp(
            endpoint_url=f"http://127.0.0.1:{port}/",
        )
        crashed_page1 = await cdp_browser1.contexts[0].new_page()
        await crashed_page1.goto(server.EMPTY_PAGE)
        async with crashed_page1.expect_popup() as popup_info:
            await crashed_page1.evaluate(
                "url => { window.open(url); }",
                server.CROSS_PROCESS_PREFIX + "/title.html",
            )
        popup1 = await popup_info.value
        await popup1.wait_for_load_state()
        async with crashed_page1.expect_event("crash"):
            crash_task = asyncio.create_task(crashed_page1.goto("chrome://crash"))
        with suppress(Error):
            await crash_task
        await cdp_browser1.close()

        # Connecting again should not report the opener, and should not wait for it.
        cdp_browser2 = await browser_type.connect_over_cdp(
            endpoint_url=f"http://127.0.0.1:{port}/",
        )
        pages = cdp_browser2.contexts[0].pages
        assert [page.url for page in pages] == [
            server.CROSS_PROCESS_PREFIX + "/title.html"
        ]
        assert await pages[0].title() == "Woof-Woof"
        assert await pages[0].opener() is None
        await cdp_browser2.close()
    finally:
        await browser_server.close()


async def test_CD_004_should_connect_when_an_existing_page_has_been_discarded(
    browser_type: BrowserType,
    launch_arguments: Dict,
    port: int,
    create_user_data_dir: Any,
    server: Server,
    is_mac: bool,
) -> None:
    if is_mac and platform.machine().lower() in ("arm64", "aarch64"):
        pytest.skip(
            'fixme: The "Urgent Discard" link is sometimes disabled on the macOS arm64 bot. Not reproducible locally.'
        )
    user_data_dir: Path = create_user_data_dir()
    # chrome://discards is an internal debug page that is only available with this pref.
    (user_data_dir / "Local State").write_text(
        json.dumps({"internal_only_uis_enabled": True})
    )
    context = await browser_type.launch_persistent_context(
        user_data_dir,
        **{
            **launch_arguments,
            "headless": False,
            # Emulating the viewport of a discarded tab crashes the browser in
            # WebContentsImpl::SetDeviceEmulationSize, because it has no view.
            "no_viewport": True,
            "args": [
                f"--remote-debugging-port={port}",
                # Chrome refuses to discard tabs with DevTools attached, and we attach to all of them.
                "--enable-features=AllowDevtoolsConnectedDiscard",
            ],
        },
    )
    try:
        victim_url = server.PREFIX + "/title.html"
        victim = await context.new_page()
        await victim.goto(victim_url)
        discards = await context.new_page()
        await discards.goto("chrome://discards/")
        # Discarding replaces the tab's WebContents, but the url in the table survives.
        row = discards.get_by_role("row", name=victim_url)
        # This click hangs on the macOS bots sometimes. The timeout makes the error show the call log.
        await row.get_by_text("Urgent Discard").click(timeout=10000)
        await expect(row).to_contain_text("discarded")
        # The renderer process is shut down asynchronously after the discard.
        await discards.wait_for_timeout(3000)
        # Upstream attaches the discards rows and /json/list to the report here.

        # Connecting should not hang on the discarded page, and the page should not be reported.
        cdp_browser = await browser_type.connect_over_cdp(
            endpoint_url=f"http://127.0.0.1:{port}/",
        )
        pages = cdp_browser.contexts[0].pages
        assert sorted(page.url for page in pages) == sorted(
            ["about:blank", discards.url]
        )
        await cdp_browser.close()
    finally:
        await context.close()


async def test_CD_006_should_reject_pending_cdp_session_calls_when_the_browser_is_killed(
    browser_type: BrowserType, browser_name: str, launch_arguments: Dict, port: int
) -> None:
    # browserType.launchServer() is not in the Python API: RemoteServer runs it in
    # the driver's Node.js.
    browser_server = RemoteServer(
        browser_name,
        {**launch_arguments, "args": [f"--remote-debugging-port={port}"]},
    )
    try:
        cdp_browser = await browser_type.connect_over_cdp(
            endpoint_url=f"http://127.0.0.1:{port}/",
        )
        context = cdp_browser.contexts[0]
        page = await context.new_page()
        session = await context.new_cdp_session(page)
        send_task = asyncio.create_task(
            session.send(
                "Runtime.evaluate",
                {"expression": "new Promise(() => {})", "awaitPromise": True},
            )
        )
        await asyncio.sleep(0)
        # Port of browserServer.kill(): kills the browser process.
        os.kill(
            int(browser_server.out("pid")),
            getattr(signal, "SIGKILL", signal.SIGTERM),
        )
        with pytest.raises(Error) as exc_info:
            await send_task
        assert "Target page, context or browser has been closed" in (
            exc_info.value.message
        )
    finally:
        browser_server.close()


async def test_CD_061_should_emit_close_event_on_cdp_sessions_when_connect_over_cdp_disconnects(
    browser_type: BrowserType, port: int, launch_arguments: Dict
) -> None:
    browser_server = await launch(browser_type, launch_arguments, port)
    try:
        cdp_browser = await browser_type.connect_over_cdp(f"http://127.0.0.1:{port}/")
        context = cdp_browser.contexts[0]
        page = await context.new_page()
        page_session = await context.new_cdp_session(page)
        browser_session = await cdp_browser.new_browser_cdp_session()
        page_closed: List[Any] = []
        browser_closed: List[Any] = []
        page_session.on("close", lambda s: page_closed.append(s))
        browser_session.on("close", lambda s: browser_closed.append(s))
        await cdp_browser.close()
        assert page_closed == [page_session]
        assert browser_closed == [browser_session]
    finally:
        await browser_server.close()


async def test_CD_007_should_write_traces_to_provided_artifacts_dir_on_connect_over_cdp(
    browser_type: BrowserType, launch_arguments: Dict, port: int, tmp_path: Path
) -> None:
    browser_server = await launch(browser_type, launch_arguments, port)
    artifacts_dir = tmp_path / "custom-artifacts"
    try:
        cdp_browser = await browser_type.connect_over_cdp(
            endpoint_url=f"http://127.0.0.1:{port}/",
            artifacts_dir=artifacts_dir,
        )
        # Upstream also checks toImpl(cdpBrowser).options.artifactsDir and tracesDir,
        # which are server internals. The files below show the same.

        context = cdp_browser.contexts[0]
        await context.tracing.start(name="cdp-trace", snapshots=True, screenshots=True)
        page = await context.new_page()
        await page.set_content("<button>Hello</button>")
        # The trace file of a discarded chunk is removed, check it before the chunk stops.
        deadline = asyncio.get_running_loop().time() + 5
        while not (artifacts_dir / "cdp-trace.trace").exists():
            assert asyncio.get_running_loop().time() < deadline
            await asyncio.sleep(0.1)
        await context.tracing.stop_chunk()

        assert (artifacts_dir / "cdp-trace.network").exists()
        assert (artifacts_dir / "resources").exists()

        disconnected: "asyncio.Future[Browser]" = (
            asyncio.get_running_loop().create_future()
        )
        cdp_browser.once(
            "disconnected", lambda browser: disconnected.set_result(browser)
        )
        await asyncio.gather(disconnected, browser_server.close())

        assert artifacts_dir.exists()
    finally:
        with suppress(Error):
            await browser_server.close()


async def test_CD_008_should_connect_over_cdp_and_manage_downloads_in_default_context(
    browser_type: BrowserType,
    launch_arguments: Dict,
    port: int,
    server: Server,
    tmp_path: Path,
) -> None:
    def handle(request: TestServerRequest) -> None:
        request.setHeader("Content-Type", "application/octet-stream")
        request.setHeader("Content-Disposition", "attachment; filename=file.txt")
        request.write(b"Hello world")
        request.finish()

    server.set_route("/downloadWithFilename", handle)

    browser_server = await launch(browser_type, launch_arguments, port)

    try:
        browser = await browser_type.connect_over_cdp(
            endpoint_url=f"http://127.0.0.1:{port}/",
        )
        page = await browser.contexts[0].new_page()
        await page.set_content(
            f'<a href="{server.PREFIX}/downloadWithFilename">download</a>'
        )

        async with page.expect_download() as download_info:
            await page.click("a")
        download = await download_info.value
        assert download.page is page
        assert download.url == f"{server.PREFIX}/downloadWithFilename"
        assert download.suggested_filename == "file.txt"

        user_path = tmp_path / "download.txt"
        await download.save_as(user_path)
        assert user_path.exists()
        assert user_path.read_text() == "Hello world"
    finally:
        await browser_server.close()


async def test_CD_009_should_connect_to_an_existing_cdp_session_twice(
    browser_type: BrowserType, launch_arguments: Dict, port: int, server: Server
) -> None:
    browser_server = await launch(browser_type, launch_arguments, port)
    try:
        cdp_browser1 = await browser_type.connect_over_cdp(
            endpoint_url=f"http://127.0.0.1:{port}/",
        )
        cdp_browser2 = await browser_type.connect_over_cdp(
            endpoint_url=f"http://127.0.0.1:{port}/",
        )
        contexts1 = cdp_browser1.contexts
        assert len(contexts1) == 1
        [context1] = contexts1
        page1 = await context1.new_page()
        await page1.goto(server.EMPTY_PAGE)

        contexts2 = cdp_browser2.contexts
        assert len(contexts2) == 1
        [context2] = contexts2
        page2 = await context2.new_page()
        await page2.goto(server.EMPTY_PAGE)

        assert len(context1.pages) == 2
        assert len(context2.pages) == 2

        await page1.evaluate("() => alert('dialog race')")
        assert await context2.pages[0].title() == ""

        await cdp_browser1.close()
        await cdp_browser2.close()
    finally:
        await browser_server.close()


async def test_CD_010_should_connect_to_existing_page_with_iframe_and_navigate(
    browser_type: BrowserType, launch_arguments: Dict, port: int, server: Server
) -> None:
    browser_server = await launch(browser_type, launch_arguments, port)
    try:
        context1 = await browser_server.new_context()
        page = await context1.new_page()
        await page.goto(server.PREFIX + "/frames/one-frame.html")
        cdp_browser = await browser_type.connect_over_cdp(f"http://127.0.0.1:{port}/")
        contexts = cdp_browser.contexts
        assert len(contexts) == 1
        await contexts[0].pages[0].goto(server.EMPTY_PAGE)
        await cdp_browser.close()
    finally:
        await browser_server.close()


async def test_CD_011_should_connect_to_existing_service_workers(
    browser_type: BrowserType, launch_arguments: Dict, port: int, server: Server
) -> None:
    browser_server = await launch(browser_type, launch_arguments, port)
    try:
        cdp_browser1 = await browser_type.connect_over_cdp(
            endpoint_url=f"http://127.0.0.1:{port}",
        )
        context = cdp_browser1.contexts[0]
        page = await cdp_browser1.contexts[0].new_page()
        async with context.expect_event("serviceworker") as worker_info:
            await page.goto(server.PREFIX + "/serviceworkers/empty/sw.html")
        worker = await worker_info.value
        assert (
            await worker.evaluate("() => self.toString()")
            == "[object ServiceWorkerGlobalScope]"
        )
        await cdp_browser1.close()

        cdp_browser2 = await browser_type.connect_over_cdp(
            endpoint_url=f"http://127.0.0.1:{port}",
        )
        context2 = cdp_browser2.contexts[0]
        assert len(context2.service_workers) == 1
        await cdp_browser2.close()
    finally:
        await browser_server.close()


async def test_CD_012_should_connect_over_a_ws_endpoint(
    browser_type: BrowserType, launch_arguments: Dict, port: int, server: Server
) -> None:
    browser_server = await launch(browser_type, launch_arguments, port)
    try:
        json_text = http_get(f"http://127.0.0.1:{port}/json/version/")
        cdp_browser = await browser_type.connect_over_cdp(
            endpoint_url=json.loads(json_text)["webSocketDebuggerUrl"],
        )
        contexts = cdp_browser.contexts
        assert len(contexts) == 1
        await cdp_browser.close()

        # Upstream also connects with the deprecated wsEndpoint option, which is
        # JavaScript-only: Python passes the same URL as the endpoint URL.
        cdp_browser2 = await browser_type.connect_over_cdp(
            json.loads(json_text)["webSocketDebuggerUrl"],
        )
        contexts2 = cdp_browser2.contexts
        assert len(contexts2) == 1
        await cdp_browser2.close()
    finally:
        await browser_server.close()


async def test_CD_013_should_send_extra_headers_with_connect_request(
    browser_type: BrowserType, server: Server
) -> None:
    def on_connection(ws: WebSocketProtocol) -> None:
        ws.events.once("message", lambda *_: ws.sendClose())

    server.once_web_socket_connection(on_connection)
    with server.expect_request("/ws") as request_info:
        with suppress(Error):
            await browser_type.connect_over_cdp(
                endpoint_url=f"ws://localhost:{server.PORT}/ws",
                headers={
                    "User-Agent": "Playwright",
                    "foo": "bar",
                },
            )
    request = request_info.value
    assert request.getHeader("user-agent") == "Playwright"
    assert request.getHeader("foo") == "bar"

    with server.expect_request("/json/version/") as request_info:
        with suppress(Error):
            await browser_type.connect_over_cdp(
                endpoint_url=f"http://localhost:{server.PORT}",
                headers={
                    "User-Agent": "Playwright",
                    "foo": "bar",
                },
            )
    request = request_info.value
    assert request.getHeader("user-agent") == "Playwright"
    assert request.getHeader("foo") == "bar"


async def test_CD_014_should_keep_url_parameters_when_adding_json_version(
    browser_type: BrowserType, server: Server
) -> None:
    with server.expect_request("/browser/json/version/?foo=bar") as request_info:
        with suppress(Error):
            await browser_type.connect_over_cdp(
                f"http://localhost:{server.PORT}/browser/?foo=bar"
            )
    assert request_info.value


async def test_CD_015_should_append_json_version_with_a_slash_if_there_isnt_one(
    browser_type: BrowserType, server: Server
) -> None:
    with server.expect_request("/browser/json/version/?foo=bar") as request_info:
        with suppress(Error):
            await browser_type.connect_over_cdp(
                f"http://localhost:{server.PORT}/browser?foo=bar"
            )
    assert request_info.value


async def test_CD_016_should_send_default_user_agent_header_with_connect_request(
    browser_type: BrowserType, playwright: Playwright, server: Server
) -> None:
    # Port of getUserAgent(): the driver sends the same User-Agent with global fetch.
    request_context = await playwright.request.new_context()
    with server.expect_request("/empty.html") as user_agent_request:
        await request_context.get(server.EMPTY_PAGE)
    await request_context.dispose()
    user_agent = user_agent_request.value.getHeader("user-agent")
    assert user_agent

    def on_connection(ws: WebSocketProtocol) -> None:
        ws.events.once("message", lambda *_: ws.sendClose())

    server.once_web_socket_connection(on_connection)
    with server.expect_request("/ws") as request_info:
        with suppress(Error):
            await browser_type.connect_over_cdp(
                endpoint_url=f"ws://localhost:{server.PORT}/ws",
                headers={
                    "foo": "bar",
                },
            )
    request = request_info.value
    assert request.getHeader("user-agent") == user_agent
    assert request.getHeader("foo") == "bar"


async def test_CD_017_should_report_all_pages_in_an_existing_browser(
    browser_type: BrowserType, launch_arguments: Dict, port: int
) -> None:
    browser_server = await launch(browser_type, launch_arguments, port)
    try:
        cdp_browser = await browser_type.connect_over_cdp(
            endpoint_url=f"http://127.0.0.1:{port}/",
        )
        contexts = cdp_browser.contexts
        assert len(contexts) == 1
        for _ in range(3):
            await contexts[0].new_page()
        await cdp_browser.close()

        cdp_browser2 = await browser_type.connect_over_cdp(
            endpoint_url=f"http://127.0.0.1:{port}/",
        )
        assert len(cdp_browser2.contexts[0].pages) == 3

        await cdp_browser2.close()
    finally:
        await browser_server.close()


async def test_CD_018_should_connect_via_https(
    browser_type: BrowserType,
    launch_arguments: Dict,
    port: int,
    https_server: Server,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    browser_server = await launch(browser_type, launch_arguments, port)
    json_text = http_get(f"http://127.0.0.1:{port}/json/version/")

    def handle(request: TestServerRequest) -> None:
        request.setResponseCode(200)
        request.write(json_text.encode())
        request.finish()

    https_server.set_route("/json/version/", handle)
    # https://stackoverflow.com/a/21961005/552185
    # NODE_NO_WARNINGS is suppressCertificateWarning().
    playwright = await start_playwright_with_env(
        monkeypatch, {"NODE_TLS_REJECT_UNAUTHORIZED": "0", "NODE_NO_WARNINGS": "1"}
    )
    try:
        cdp_browser = await playwright.chromium.connect_over_cdp(
            f"https://localhost:{https_server.PORT}/"
        )
        contexts = cdp_browser.contexts
        assert len(contexts) == 1
        for _ in range(3):
            await contexts[0].new_page()
        await cdp_browser.close()
    finally:
        await playwright.stop()
        await browser_server.close()


async def test_CD_019_should_return_valid_browser_from_context_browser(
    browser_type: BrowserType, launch_arguments: Dict, port: int
) -> None:
    browser_server = await launch(browser_type, launch_arguments, port)
    try:
        cdp_browser = await browser_type.connect_over_cdp(
            endpoint_url=f"http://127.0.0.1:{port}/",
        )
        contexts = cdp_browser.contexts
        assert len(contexts) == 1
        assert contexts[0].browser is cdp_browser

        context2 = await cdp_browser.new_context()
        assert context2.browser is cdp_browser

        await cdp_browser.close()
    finally:
        await browser_server.close()


async def test_CD_055_should_work_with_registered_selector_engines(
    playwright: Playwright,
    browser_type: BrowserType,
    launch_arguments: Dict,
    port: int,
) -> None:
    browser_server = await launch(browser_type, launch_arguments, port)
    try:
        existing_page = await browser_server.new_page()
        await existing_page.set_content("<div>existing</div>")
        await existing_page.evaluate("() => console.log(document.querySelector('div'))")
        # Python: invoke the engine factory, as the JS function argument does.
        await playwright.selectors.register(
            "cdpTag",
            """(() => ({
      query: (root, selector) => root.querySelector(selector),
      queryAll: (root, selector) => Array.from(root.querySelectorAll(selector)),
    }))()""",
        )
        cdp_browser = await browser_type.connect_over_cdp(f"http://127.0.0.1:{port}/")
        assert (
            await cdp_browser.contexts[0].pages[0].locator("cdpTag=div").text_content()
            == "existing"
        )
        page = await cdp_browser.contexts[0].new_page()
        await page.set_content("<div>hello</div>")
        assert await page.locator("cdpTag=div").text_content() == "hello"
        await cdp_browser.close()
    finally:
        await browser_server.close()


async def test_CD_056_should_respect_the_test_id_attribute_in_strict_mode_errors(
    playwright: Playwright,
    browser_type: BrowserType,
    launch_arguments: Dict,
    port: int,
) -> None:
    browser_server = await launch(browser_type, launch_arguments, port)
    try:
        playwright.selectors.set_test_id_attribute("data-foo")
        cdp_browser = await browser_type.connect_over_cdp(f"http://127.0.0.1:{port}/")
        page = await cdp_browser.contexts[0].new_page()
        await page.set_content(
            '<button data-foo="a">x</button><button data-foo="b">x</button>'
        )
        with pytest.raises(Error) as exc_info:
            await page.locator("button").click()
        # Python: strict mode errors name the Python locator API.
        assert 'aka get_by_test_id("a")' in exc_info.value.message
        await cdp_browser.close()
    finally:
        playwright.selectors.set_test_id_attribute("data-testid")
        await browser_server.close()


async def test_CD_020_should_report_an_expected_error_when_the_endpoint_url_returns_a_non_expected_status_code(
    browser_type: BrowserType, server: Server
) -> None:
    def handle(request: TestServerRequest) -> None:
        request.setResponseCode(404)
        request.write(json.dumps({"webSocketDebuggerUrl": "dont-use-me"}).encode())
        request.finish()

    server.set_route("/json/version/", handle)
    with pytest.raises(Error) as exc_info:
        await browser_type.connect_over_cdp(
            endpoint_url=server.PREFIX,
        )
    assert (
        f"Unexpected status 404 when connecting to {server.PREFIX}/json/version/"
        in exc_info.value.message
    )


async def test_CD_021_should_report_an_expected_error_when_the_endpoint_url_json_web_socket_debugger_url_is_undefined(
    browser_type: BrowserType, server: Server
) -> None:
    def handle(request: TestServerRequest) -> None:
        # JSON.stringify() leaves out an undefined property.
        request.write(json.dumps({}).encode())
        request.finish()

    server.set_route("/json/version/", handle)
    with pytest.raises(Error) as exc_info:
        await browser_type.connect_over_cdp(
            endpoint_url=server.PREFIX,
        )
    assert "Invalid URL" in exc_info.value.message


async def test_CD_022_should_connect_to_an_existing_cdp_session_when_passed_as_a_first_argument(
    browser_type: BrowserType, launch_arguments: Dict, port: int
) -> None:
    browser_server = await launch(browser_type, launch_arguments, port)
    try:
        cdp_browser = await browser_type.connect_over_cdp(f"http://127.0.0.1:{port}/")
        contexts = cdp_browser.contexts
        assert len(contexts) == 1
        await cdp_browser.close()
    finally:
        await browser_server.close()


async def test_CD_023_should_use_proxy_with_connect_over_cdp(
    browser_type: BrowserType, launch_arguments: Dict, port: int, server: Server
) -> None:
    def handle(request: TestServerRequest) -> None:
        request.write(b"<html><title>Served by the proxy</title></html>")
        request.finish()

    server.set_route("/target.html", handle)
    browser_server = await launch(browser_type, launch_arguments, port)
    try:
        cdp_browser = await browser_type.connect_over_cdp(f"http://127.0.0.1:{port}/")
        context = await cdp_browser.new_context(
            proxy={"server": f"localhost:{server.PORT}"}
        )
        page = await context.new_page()
        await page.goto("http://non-existent.test/target.html")
        assert await page.title() == "Served by the proxy"
        await cdp_browser.close()
    finally:
        await browser_server.close()


async def test_CD_024_should_use_env_proxy_with_connect_over_cdp_discovery_request(
    server: Server, proxy_server: ProxyServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    proxy_server.forward_to(server.PORT)

    playwright = await start_playwright_with_env(
        monkeypatch, {"HTTP_PROXY": proxy_server.URL}
    )
    try:
        with pytest.raises(Error) as exc_info:
            await playwright.chromium.connect_over_cdp(server.PREFIX)
        assert (
            f"Unexpected status 404 when connecting to {server.PREFIX}/json/version/"
            in exc_info.value.message
        )
        assert proxy_server.request_urls == [f"{server.PREFIX}/json/version/"]
    finally:
        await playwright.stop()


async def test_CD_025_should_send_target_host_header_when_using_env_http_proxy_with_connect_over_cdp(
    server: Server, proxy_server: ProxyServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    proxy_server.forward_to(server.PORT)

    playwright = await start_playwright_with_env(
        monkeypatch, {"HTTP_PROXY": proxy_server.URL}
    )
    try:
        with pytest.raises(Error) as exc_info:
            await playwright.chromium.connect_over_cdp(server.PREFIX)
        assert (
            f"Unexpected status 404 when connecting to {server.PREFIX}/json/version/"
            in exc_info.value.message
        )
        assert proxy_server.request_hosts == [server.HOST]
    finally:
        await playwright.stop()


async def test_CD_026_should_be_able_to_connect_via_localhost(
    browser_type: BrowserType, launch_arguments: Dict, port: int
) -> None:
    browser_server = await launch(browser_type, launch_arguments, port)
    try:
        cdp_browser = await browser_type.connect_over_cdp(f"http://localhost:{port}")
        contexts = cdp_browser.contexts
        assert len(contexts) == 1
        await cdp_browser.close()
    finally:
        await browser_server.close()


async def test_CD_027_emulate_media_should_not_be_affected_by_second_connect_over_cdp_with_no_defaults(
    browser_type: BrowserType, launch_arguments: Dict, port: int
) -> None:
    browser_server = await launch(browser_type, launch_arguments, port)
    try:

        async def is_print(page: Page) -> bool:
            return await page.evaluate("() => matchMedia('print').matches")

        browser1 = await browser_type.connect_over_cdp(f"http://localhost:{port}")
        context1 = await browser1.new_context()
        page1 = await context1.new_page()
        await page1.emulate_media(media="print")
        assert await is_print(page1) is True
        browser2 = await browser_type.connect_over_cdp(
            f"http://localhost:{port}", no_defaults=True
        )
        assert await is_print(page1) is True
        await asyncio.gather(browser1.close(), browser2.close())
    finally:
        await browser_server.close()


async def test_CD_028_should_allow_tracing_over_cdp_session(
    browser_type: BrowserType, launch_arguments: Dict, port: int, tmp_path: Path
) -> None:
    browser_server = await launch(browser_type, launch_arguments, port)
    try:
        cdp_browser = await browser_type.connect_over_cdp(
            endpoint_url=f"http://127.0.0.1:{port}/",
        )
        [context] = cdp_browser.contexts
        await context.tracing.start(screenshots=True, snapshots=True)
        page = await context.new_page()
        await page.evaluate("() => 2 + 2")
        trace_zip = tmp_path / "trace.zip"
        await context.tracing.stop(path=trace_zip)
        await cdp_browser.close()
        assert trace_zip.exists()
    finally:
        await browser_server.close()


async def test_CD_029_set_input_files_should_preserve_last_modified_timestamp(
    browser_type: BrowserType, launch_arguments: Dict, port: int, assetdir: Path
) -> None:
    browser_server = await launch(browser_type, launch_arguments, port)
    try:
        cdp_browser = await browser_type.connect_over_cdp(
            endpoint_url=f"http://127.0.0.1:{port}/",
        )
        [context] = cdp_browser.contexts
        page = await context.new_page()
        await page.set_content("<input type=file multiple=true/>")
        input = page.locator("input")
        files = ["file-to-upload.txt", "file-to-upload-2.txt"]
        await input.set_input_files([assetdir / f for f in files])
        assert await input.evaluate("e => [...e.files].map(f => f.name)") == files
        timestamps: List[float] = await input.evaluate(
            "e => [...e.files].map(f => f.lastModified)"
        )
        expected_timestamps = [
            round(os.stat(assetdir / file).st_mtime_ns / 1_000_000) for file in files
        ]
        # On Linux browser sometimes reduces the timestamp by 1ms: 1696272058110.0715  -> 1696272058109 or even
        # rounds it to seconds in WebKit: 1696272058110 -> 1696272058000.
        for i in range(len(timestamps)):
            assert (
                abs(timestamps[i] - expected_timestamps[i]) <= 1000
            ), f"expected: {expected_timestamps}; actual: {timestamps}"
        await cdp_browser.close()
    finally:
        await browser_server.close()


async def test_CD_031_should_print_custom_ws_close_error(
    browser_type: BrowserType, server: Server
) -> None:
    def handle_ws(ws: WebSocketProtocol) -> None:
        ws.events.on(
            "message",
            lambda payload, is_binary: ws.sendClose(code=4123, reason="Oh my!"),
        )

    server.once_web_socket_connection(handle_ws)
    with pytest.raises(Error) as exc_info:
        await browser_type.connect_over_cdp(f"ws://localhost:{server.PORT}/ws")
    assert "Browser logs:\n\nOh my!\n" in exc_info.value.message


async def test_CD_033_should_get_title_and_url_of_existing_page(
    browser_type: BrowserType, launch_arguments: Dict, port: int, server: Server
) -> None:
    browser_server = await launch(browser_type, launch_arguments, port)
    browsers: List[Browser] = []
    try:
        cdp_browser = await browser_type.connect_over_cdp(
            endpoint_url=f"http://127.0.0.1:{port}/",
        )
        browsers.append(cdp_browser)
        [context] = cdp_browser.contexts
        page = await context.new_page()
        await page.goto(server.EMPTY_PAGE)
        await page.evaluate("() => document.title = 'my title'")

        cdp_browser = await browser_type.connect_over_cdp(
            endpoint_url=f"http://127.0.0.1:{port}/",
        )
        browsers.append(cdp_browser)

        [context] = cdp_browser.contexts
        [page] = context.pages
        assert page.url == server.EMPTY_PAGE
        assert await page.title() == "my title"
    finally:
        for browser in browsers:
            await browser.close()
        await browser_server.close()


async def test_CD_034_should_skip_default_overrides_with_no_defaults(
    browser_type: BrowserType, launch_arguments: Dict, port: int, server: Server
) -> None:
    browser_server = await launch(browser_type, launch_arguments, port)
    try:
        browser = await browser_type.connect_over_cdp(
            endpoint_url=f"http://127.0.0.1:{port}/",
            no_defaults=True,
        )
        default_context = browser.contexts[0]
        page = await default_context.new_page()

        # Browser.setDownloadBehavior was not sent, so no Playwright download event fires.
        def handle(request: TestServerRequest) -> None:
            request.setHeader("Content-Type", "application/octet-stream")
            request.setHeader("Content-Disposition", "attachment; filename=file.txt")
            request.write(b"Hello world")
            request.finish()

        server.set_route("/download", handle)
        await page.set_content(f'<a href="{server.PREFIX}/download">download</a>')
        saw_download = False

        def on_download(download: Any) -> None:
            nonlocal saw_download
            saw_download = True

        page.on("download", on_download)
        await page.click("a")
        await page.wait_for_timeout(500)
        assert saw_download is False

        await browser.close()
    finally:
        await browser_server.close()


async def test_CD_035_no_defaults_should_not_affect_new_contexts(
    browser_type: BrowserType, launch_arguments: Dict, port: int
) -> None:
    browser_server = await launch(browser_type, launch_arguments, port)
    try:
        browser = await browser_type.connect_over_cdp(
            endpoint_url=f"http://127.0.0.1:{port}/",
            no_defaults=True,
        )

        # New contexts should still get normal Playwright defaults.
        new_context = await browser.new_context()
        page = await new_context.new_page()
        has_focus = await page.evaluate("() => document.hasFocus()")
        assert has_focus is True

        await new_context.close()
        await browser.close()
    finally:
        await browser_server.close()


async def test_CD_058_should_click_in_a_background_page_with_no_defaults(
    browser_type: BrowserType, launch_arguments: Dict, port: int
) -> None:
    browser_server = await launch(browser_type, launch_arguments, port)
    try:
        browser = await browser_type.connect_over_cdp(
            endpoint_url=f"http://127.0.0.1:{port}/", no_defaults=True
        )
        default_context = browser.contexts[0]
        page = await default_context.new_page()
        await page.set_content(
            """<button onclick="this.textContent = 'Clicked'">Click me</button>"""
        )
        other_page = await default_context.new_page()
        await other_page.bring_to_front()

        await page.get_by_role("button").click(timeout=5000)
        await expect(page.get_by_role("button")).to_have_text("Clicked")

        await browser.close()
    finally:
        await browser_server.close()


async def test_CD_054_should_not_wait_for_a_busy_page_longer_than_max_page_attach_time(
    browser_type: BrowserType, server: Server, launch_arguments: Dict, port: int
) -> None:
    # The busy page should not share a renderer with the other page.
    browser_server = await launch(
        browser_type, launch_arguments, port, "--site-per-process"
    )
    try:
        cdp_browser1 = await browser_type.connect_over_cdp(
            endpoint_url=f"http://127.0.0.1:{port}/",
        )
        context1 = cdp_browser1.contexts[0]
        page1 = await context1.new_page()
        await page1.goto(server.CROSS_PROCESS_PREFIX + "/title.html")
        busy_page1 = await context1.new_page()
        await busy_page1.goto(server.EMPTY_PAGE)
        async with busy_page1.expect_event(
            "console", predicate=lambda message: message.text == "busy"
        ):
            fire_and_forget(
                busy_page1.evaluate(
                    """() => {
                    console.log('busy');
                    const start = Date.now();
                    while (Date.now() - start < 5000) {}
                }"""
                )
            )
        # Python: the option is undocumented; call the implementation directly.
        cdp_browser2: Browser = api_mapping.from_impl(
            await browser_type._impl_obj.connect_over_cdp(
                endpoint_url=f"http://127.0.0.1:{port}/",
                timeout=None,
                slow_mo=None,
                headers=None,
                is_local=None,
                no_defaults=None,
                artifacts_dir=None,
                max_page_attach_time=500,
            )
        )
        context2 = cdp_browser2.contexts[0]
        pages = context2.pages
        assert [page.url for page in pages] == [
            server.CROSS_PROCESS_PREFIX + "/title.html"
        ]
        assert await pages[0].title() == "Woof-Woof"
        # The busy page is reported when its renderer responds again.
        busy_page2 = await context2.wait_for_event("page")
        assert busy_page2.url == server.EMPTY_PAGE
        assert await busy_page2.evaluate("() => 1 + 1") == 2
        await cdp_browser2.close()
        await cdp_browser1.close()
    finally:
        await browser_server.close()


async def test_CD_059_should_not_attribute_a_child_frame_request_to_the_main_frame_when_connecting_to_a_busy_page(
    browser_type: BrowserType, server: Server, launch_arguments: Dict, port: int
) -> None:
    def handle(request: TestServerRequest) -> None:
        request.setHeader("Content-Type", "text/html")
        request.write(b"<button>child</button>")
        request.finish()

    server.set_route("/child.html", handle)
    browser_server = await launch(browser_type, launch_arguments, port)
    try:
        host_page = await browser_server.new_page()
        await host_page.goto(server.EMPTY_PAGE)
        await host_page.set_content("<button>main</button>")
        # The page is busy while we connect, so the frame tree arrives late. The request
        # for the iframe is reported by the browser process, before the frame tree.
        await host_page.evaluate(
            """() => {
      const busy = ms => {
        const start = performance.now();
        while (performance.now() - start < ms) {}
      };
      setTimeout(() => {
        busy(1500);
        const iframe = document.createElement('iframe');
        iframe.name = 'child';
        iframe.src = '/child.html';
        document.body.appendChild(iframe);
        busy(500);
      }, 0);
    }"""
        )
        cdp_browser = await browser_type.connect_over_cdp(f"http://127.0.0.1:{port}/")
        page = next(
            page
            for context in cdp_browser.contexts
            for page in context.pages
            if page.url == server.EMPTY_PAGE
        )
        await page.get_by_role("button", name="main").click(timeout=5000)
        await page.frame_locator("iframe").get_by_role("button", name="child").click(
            timeout=5000
        )
        await cdp_browser.close()
    finally:
        await browser_server.close()


async def test_CD_057_should_connect_to_an_existing_page_that_activated_a_prerender(
    browser_type: BrowserType,
    create_user_data_dir: Callable[[], Path],
    headless: bool,
    server: Server,
    browser_channel: Optional[str],
) -> None:
    if browser_channel:
        pytest.skip("Test default channel only")

    # Chromium does not prerender in a tab with a DevTools session attached, so the tab
    # must prerender and activate before anything connects to it. Launch the browser
    # without Playwright and open the tab through the http endpoint.
    # Page A clicks the link only after page B started to prerender. A click before
    # that is a regular navigation, and the test does not test anything.
    # Python: server handlers run on the reactor thread, so use a thread-safe future.
    prerender_started: concurrent.futures.Future[None] = concurrent.futures.Future()

    def started(request: TestServerRequest) -> None:
        prerender_started.set_result(None)
        request.finish()

    def wait_for_prerender(request: TestServerRequest) -> None:
        prerender_started.add_done_callback(lambda _: request.finish())

    server.set_route("/prerender-started", started)
    server.set_route("/wait-for-prerender", wait_for_prerender)

    def page_a(request: TestServerRequest) -> None:
        request.setHeader("Content-Type", "text/html")
        request.write(
            b"""
      <script type="speculationrules">{"prerender":[{"source":"list","urls":["/prerender-b.html"]}]}</script>
      <a id="go" href="/prerender-b.html">go</a>
      <script>fetch('/wait-for-prerender').then(() => go.click())</script>
    """
        )
        request.finish()

    def page_b(request: TestServerRequest) -> None:
        request.setHeader("Content-Type", "text/html")
        request.write(
            b"""
      <title>Page B</title><button onclick="alert('hi')">button</button>
      <script>if (document.prerendering) fetch('/prerender-started')</script>
    """
        )
        request.finish()

    server.set_route("/prerender-a.html", page_a)
    server.set_route("/prerender-b.html", page_b)
    browser_process = ChildProcess(
        [
            browser_type.executable_path,
            *(["--headless=new"] if headless else []),
            "--remote-debugging-port=0",
            "--user-data-dir=" + str(create_user_data_dir()),
            "--no-first-run",
            "--no-default-browser-check",
            "--no-sandbox",
            # Without these, the browser can wait for the system key storage and never load the page.
            "--password-store=basic",
            "--use-mock-keychain",
        ]
    )
    try:
        # The browser prints the endpoint when it starts to listen.
        await asyncio.to_thread(
            browser_process.wait_for_output, "DevTools listening on ws://"
        )
        endpoint = re.search(
            r"DevTools listening on ws://([^/]+)/", browser_process.output
        )
        assert endpoint
        endpoint_url = f"http://{endpoint[1]}/"
        request = urllib.request.Request(
            endpoint_url + "json/new?" + server.PREFIX + "/prerender-a.html",
            method="PUT",
        )

        def new_target() -> str:
            with urllib.request.urlopen(request) as response:
                return str(json.load(response)["id"])

        target_id = await asyncio.to_thread(new_target)
        # Wait for the tab to activate the prerendered page.
        deadline = asyncio.get_running_loop().time() + 10
        while True:
            targets = json.loads(
                await asyncio.to_thread(http_get, endpoint_url + "json/list")
            )
            target_url = next(
                (target["url"] for target in targets if target["id"] == target_id), None
            )
            if (
                target_url == server.PREFIX + "/prerender-b.html"
                or asyncio.get_running_loop().time() > deadline
            ):
                break
            await asyncio.sleep(0.1)
        assert target_url == server.PREFIX + "/prerender-b.html"

        cdp_browser = await browser_type.connect_over_cdp(endpoint_url)
        page = next(
            (
                page
                for page in cdp_browser.contexts[0].pages
                if page.url == server.PREFIX + "/prerender-b.html"
            ),
            None,
        )
        assert page
        assert await page.title() == "Page B"
        # Make sure the page was actually prerendered, otherwise this test is not testing anything.
        assert (
            await page.evaluate(
                "() => performance.getEntriesByType('navigation')[0].activationStart"
            )
            > 0
        )
        assert await page.locator("button").bounding_box()
        session = await page.context.new_cdp_session(page.main_frame)
        assert (
            await session.send("Runtime.evaluate", {"expression": "document.title"})
        )["result"]["value"] == "Page B"
        async with page.expect_event("dialog") as dialog_info:
            click = asyncio.ensure_future(page.locator("button").click())
        dialog = await dialog_info.value
        assert dialog.message == "hi"
        await dialog.dismiss()
        await click
        await cdp_browser.close()
    finally:
        browser_process.kill()


async def test_CD_053_should_connect_when_another_client_inspects_a_terminated_shared_worker(
    browser_type: BrowserType, server: Server, launch_arguments: Dict, port: int
) -> None:
    pytest.skip("fixme")
    browser = await launch(browser_type, launch_arguments, port)
    try:
        # Another client inspects the shared worker.
        page = await browser.new_page()
        inspector = await browser.new_browser_cdp_session()
        worker_created: asyncio.Future[str] = asyncio.get_running_loop().create_future()

        def on_target_created(event: Dict[str, Any]) -> None:
            if event["targetInfo"]["type"] == "shared_worker":
                worker_created.set_result(event["targetInfo"]["targetId"])

        inspector.on("Target.targetCreated", on_target_created)
        await inspector.send("Target.setDiscoverTargets", {"discover": True})
        await page.goto(server.PREFIX + "/shared-worker/shared-worker.html")
        assert await page.evaluate("window.sharedWorkerResponsePromise") == "echo:hello"
        worker_target_id = await worker_created
        await inspector.send(
            "Target.attachToTarget", {"targetId": worker_target_id, "flatten": True}
        )

        # The last client of the shared worker goes away, so the worker is terminated.
        # The inspector stays attached, so the worker target lingers without a browser context.
        await page.close()
        # Python: poll the CDP target list instead of expect.poll.
        deadline = asyncio.get_running_loop().time() + 5
        while True:
            targets = await inspector.send("Target.getTargets")
            if not any(
                info["targetId"] == worker_target_id for info in targets["targetInfos"]
            ):
                break
            assert asyncio.get_running_loop().time() < deadline
            await asyncio.sleep(0.1)

        # A new client auto-attaches to the lingering worker target.
        cdp_browser = await browser_type.connect_over_cdp(f"http://127.0.0.1:{port}/")
        page2 = await cdp_browser.contexts[0].new_page()
        assert await page2.evaluate("1 + 1") == 2
        await cdp_browser.close()
    finally:
        await browser.close()
