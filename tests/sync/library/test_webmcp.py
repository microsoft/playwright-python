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

"""Port of tests/library/webmcp.spec.ts."""

import re
import time
from typing import Any, Callable, Dict, Generator, List

import pytest

from playwright._impl import protocol_types as channels
from playwright.sync_api import Browser, BrowserType, Error, Page
from tests.server import Server, TestServerRequest
from tests.utils import REGISTER_ANNOTATED_WEB_MCP_TOOL

pytestmark = pytest.mark.skip_browser("webkit")


@pytest.fixture(scope="module")
def browser(
    browser_name: str, browser_type: BrowserType, launch_arguments: Dict
) -> Generator[Browser, None, None]:
    # Port of test.use({ launchOptions }) that enables WebMCP.
    if browser_name == "webkit":
        pytest.skip("WebKit does not implement WebMCP")
    options: Dict = (
        {
            "firefox_user_prefs": {
                "dom.modelcontext.enabled": True,
                "dom.modelcontext.testing.enabled": True,
            }
        }
        if browser_name == "firefox"
        else {"args": ["--enable-features=WebMCP,WebMCPv2"]}
    )
    browser = browser_type.launch(**launch_arguments, **options)
    yield browser
    browser.close()


@pytest.fixture(scope="module")
def browser_major_version(browser: Browser) -> int:
    return int(browser.version.split(".")[0])


def register_script(tools: str) -> str:
    return f"""<script>
    const modelContext = document.modelContext || navigator.modelContext;
    {REGISTER_ANNOTATED_WEB_MCP_TOOL}
    {tools}
  </script>"""


ADD = """
  registerAnnotatedTool({
    name: 'add',
    description: 'Adds two numbers',
    inputSchema: { type: 'object', properties: { a: { type: 'number' }, b: { type: 'number' } }, required: ['a', 'b'] },
    async execute(input) { return { content: [{ type: 'text', text: String(input.a + input.b) }] }; },
  }, { readOnly: true });
"""

ADD_SCHEMA = {
    "type": "object",
    "properties": {"a": {"type": "number"}, "b": {"type": "number"}},
    "required": ["a", "b"],
}


def serve(server: Server, path: str, body: str) -> None:
    def handle(request: TestServerRequest) -> None:
        request.setResponseCode(200)
        request.setHeader("Content-Type", "text/html")
        request.write(f"<title>WebMCP</title>{body}".encode())
        request.finish()

    server.set_route(path, handle)


def register_echo(text: str) -> str:
    return register_script(
        f"""
    modelContext.registerTool({{
      name: 'echo',
      description: 'Echoes',
      async execute() {{ return {{ content: [{{ type: 'text', text: '{text}' }}] }}; }},
    }});
  """
    )


def register_named_echo(text: str) -> str:
    return register_script(
        f"""
    modelContext.registerTool({{
      name: 'echo-{text}',
      description: 'Echoes {text}',
      async execute() {{ return {{ content: [{{ type: 'text', text: '{text}' }}] }}; }},
    }});
  """
    )


def test_WM_001_should_list_tools_registered_by_the_page(
    page: Page, server: Server
) -> None:
    serve(
        server,
        "/",
        register_script(
            ADD
            + """
    modelContext.registerTool({
      name: 'noop',
      description: 'Does nothing',
      async execute() {},
    });
  """
        ),
    )
    page.goto(server.PREFIX + "/")

    # Browsers list tools in their own order.
    tools = sorted(page.webmcp.tools(), key=lambda tool: tool["name"])
    assert tools == [
        {
            "name": "add",
            "description": "Adds two numbers",
            "inputSchema": ADD_SCHEMA,
            "annotations": {"readOnly": True},
        },
        {
            "name": "noop",
            "description": "Does nothing",
        },
    ]


def test_WM_002_should_report_no_tools_when_the_page_registers_none(
    page: Page, server: Server
) -> None:
    page.goto(server.EMPTY_PAGE)
    assert page.webmcp.tools() == []


def test_WM_003_should_call_a_tool(page: Page, server: Server) -> None:
    serve(server, "/", register_script(ADD))
    page.goto(server.PREFIX + "/")

    assert page.webmcp.call_tool("add", {"a": 2, "b": 40}) == {
        "content": [{"type": "text", "text": "42"}]
    }


def test_WM_004_should_return_is_error_results_as_is(
    page: Page, server: Server
) -> None:
    serve(
        server,
        "/",
        register_script(
            """
    modelContext.registerTool({
      name: 'broken',
      description: 'Always fails',
      async execute() { return { content: [{ type: 'text', text: 'nope' }], isError: true }; },
    });
  """
        ),
    )
    page.goto(server.PREFIX + "/")

    assert page.webmcp.call_tool("broken") == {
        "content": [{"type": "text", "text": "nope"}],
        "isError": True,
    }


def test_WM_005_should_throw_when_the_tool_throws(
    page: Page, server: Server, browser_name: str
) -> None:
    serve(
        server,
        "/",
        register_script(
            """
    modelContext.registerTool({
      name: 'throwing',
      description: 'Throws',
      async execute() { throw new Error('boom'); },
    });
  """
        ),
    )
    page.goto(server.PREFIX + "/")

    with pytest.raises(Error) as exc_info:
        page.webmcp.call_tool("throwing")
    # Chromium before 162 does not report the error that the tool threw.
    assert re.search(
        (
            r"the invocation failed|Tool execution failed|ToolExecutionError: boom"
            if browser_name == "chromium"
            else r"boom"
        ),
        exc_info.value.message,
    )


def test_WM_006_should_throw_for_an_unknown_tool(page: Page, server: Server) -> None:
    serve(server, "/", register_script(ADD))
    page.goto(server.PREFIX + "/")

    with pytest.raises(Error) as exc_info:
        page.webmcp.call_tool("missing")
    assert 'No WebMCP tool named "missing"' in exc_info.value.message
    assert "Available tools: add" in exc_info.value.message


def test_WM_007_should_time_out_when_the_tool_does_not_settle(
    page: Page, server: Server
) -> None:
    serve(
        server,
        "/",
        register_script(
            """
    modelContext.registerTool({
      name: 'stuck',
      description: 'Never resolves',
      execute() { return new Promise(() => {}); },
    });
  """
        ),
    )
    page.goto(server.PREFIX + "/")

    with pytest.raises(Error) as exc_info:
        page.webmcp.call_tool("stuck", {}, timeout=500)
    assert "Timeout 500ms exceeded" in exc_info.value.message


def test_WM_008_should_drop_tools_after_navigation(page: Page, server: Server) -> None:
    serve(server, "/", register_script(ADD))
    page.goto(server.PREFIX + "/")
    assert len(page.webmcp.tools()) == 1

    page.goto(server.EMPTY_PAGE)
    assert page.webmcp.tools() == []
    with pytest.raises(Error) as exc_info:
        page.webmcp.call_tool("add", {"a": 1, "b": 1})
    assert "The frame does not register any WebMCP tools" in exc_info.value.message


def test_WM_009_should_list_a_tool_registered_after_load(
    page: Page, server: Server
) -> None:
    serve(server, "/", register_script(ADD))
    page.goto(server.PREFIX + "/")
    assert len(page.webmcp.tools()) == 1

    page.evaluate(
        """() => {
      const modelContext = document.modelContext || navigator.modelContext;
      modelContext.registerTool({ name: 'late', description: 'Registered later', async execute() {} });
    }"""
    )
    tools = sorted(page.webmcp.tools(), key=lambda tool: tool["name"])
    assert [tool["name"] for tool in tools] == ["add", "late"]


def test_WM_010_should_list_tools_while_a_tool_is_running(
    page: Page, server: Server, sync_gather: Callable[..., Any]
) -> None:
    serve(
        server,
        "/",
        register_script(
            ADD
            + """
    modelContext.registerTool({
      name: 'gated',
      description: 'Resolves when released',
      execute() { return new Promise(resolve => window.release = () => resolve({ content: [{ type: 'text', text: 'released' }] })); },
    });
  """
        ),
    )
    page.goto(server.PREFIX + "/")

    def list_tools_and_release() -> None:
        page.wait_for_function("() => !!window.release")
        assert len(page.webmcp.tools()) == 2
        page.evaluate("() => window.release()")

    [result, _] = sync_gather(
        lambda: page.webmcp.call_tool("gated"), list_tools_and_release
    )
    assert result == {"content": [{"type": "text", "text": "released"}]}


def test_WM_011_should_list_declarative_tools(
    page: Page, server: Server, browser_name: str
) -> None:
    if browser_name != "chromium":
        pytest.skip("Only Chromium implements declarative tools")
    serve(
        server,
        "/",
        """
    <form toolname="subscribe" tooldescription="Subscribes to the newsletter">
      <input name="email" type="email">
      <button>Subscribe</button>
    </form>
  """,
    )
    page.goto(server.PREFIX + "/")

    tools = page.webmcp.tools()
    assert len(tools) == 1
    assert tools[0]["name"] == "subscribe"
    assert tools[0]["description"] == "Subscribes to the newsletter"
    input_schema = tools[0]["inputSchema"]
    assert input_schema
    assert input_schema["type"] == "object"
    assert input_schema["properties"] == {"email": {"type": "string"}}

    # A declarative tool waits for the user to submit the form.
    with pytest.raises(Error) as exc_info:
        page.webmcp.call_tool("subscribe", {"email": "me@example.com"}, timeout=500)
    assert "Timeout 500ms exceeded" in exc_info.value.message


def test_WM_012_should_scope_tools_to_their_frame(
    page: Page, server: Server, browser_name: str
) -> None:
    if browser_name == "firefox":
        pytest.skip(
            "Firefox does not support registering WebMCP tools in iframes yet, https://bugzilla.mozilla.org/show_bug.cgi?id=2019743"
        )
    serve(server, "/", register_script(ADD) + '<iframe src="/frame.html"></iframe>')
    serve(
        server,
        "/frame.html",
        register_script(
            """
    modelContext.registerTool({
      name: 'subscribe',
      description: 'Subscribes to the newsletter',
      async execute() { return { content: [{ type: 'text', text: 'subscribed' }] }; },
    });
  """
        ),
    )
    page.goto(server.PREFIX + "/")

    child_frame = page.frames[1]
    main_tools = page.webmcp.tools()
    assert len(main_tools) == 1
    assert main_tools[0]["name"] == "add"
    child_tools = child_frame.webmcp.tools()
    assert len(child_tools) == 1
    assert child_tools[0]["name"] == "subscribe"
    assert child_frame.webmcp.call_tool("subscribe") == {
        "content": [{"type": "text", "text": "subscribed"}]
    }

    with pytest.raises(Error) as exc_info:
        page.webmcp.call_tool("subscribe")
    assert 'No WebMCP tool named "subscribe"' in exc_info.value.message
    assert "Available tools: add" in exc_info.value.message


def test_WM_013_should_call_same_name_tools_in_their_own_frame(
    page: Page, server: Server, browser_name: str
) -> None:
    if browser_name == "firefox":
        pytest.skip(
            "Firefox does not support registering WebMCP tools in iframes yet, https://bugzilla.mozilla.org/show_bug.cgi?id=2019743"
        )
    serve(server, "/", register_echo("main") + '<iframe src="/frame.html"></iframe>')
    serve(server, "/frame.html", register_echo("frame"))
    page.goto(server.PREFIX + "/")
    child_frame = page.frames[1]

    assert page.webmcp.call_tool("echo") == {
        "content": [{"type": "text", "text": "main"}]
    }
    assert child_frame.webmcp.call_tool("echo") == {
        "content": [{"type": "text", "text": "frame"}]
    }


def test_WM_014_should_list_and_call_tools_in_cross_origin_and_nested_frames(
    page: Page, server: Server, browser_name: str
) -> None:
    if browser_name == "firefox":
        pytest.skip(
            "Firefox does not support registering WebMCP tools in iframes yet, https://bugzilla.mozilla.org/show_bug.cgi?id=2019743"
        )
    serve(
        server,
        "/",
        register_named_echo("main")
        + f'<iframe allow="tools" src="{server.CROSS_PROCESS_PREFIX}/frame.html"></iframe>',
    )
    serve(
        server,
        "/frame.html",
        register_named_echo("frame") + '<iframe src="/nested.html"></iframe>',
    )
    serve(server, "/nested.html", register_named_echo("nested"))
    page.goto(server.PREFIX + "/")

    [main_frame, frame, nested] = page.frames
    assert main_frame.webmcp.tools() == [
        {"name": "echo-main", "description": "Echoes main"}
    ]
    assert frame.webmcp.tools() == [
        {"name": "echo-frame", "description": "Echoes frame"}
    ]
    assert nested.webmcp.tools() == [
        {"name": "echo-nested", "description": "Echoes nested"}
    ]
    assert frame.webmcp.call_tool("echo-frame") == {
        "content": [{"type": "text", "text": "frame"}]
    }
    assert nested.webmcp.call_tool("echo-nested") == {
        "content": [{"type": "text", "text": "nested"}]
    }


def expect_poll(page: Page, actual: Callable[[], Any], expected: Any) -> None:
    """Port of expect.poll(actual).toEqual(expected)."""
    deadline = time.monotonic() + 5
    for interval in [0.1, 0.25, 0.5]:
        if actual() == expected:
            return
        page.wait_for_timeout(interval * 1000)
    while actual() != expected and time.monotonic() < deadline:
        page.wait_for_timeout(1000)
    assert actual() == expected


def test_WM_028_should_list_consequential_and_untrusted_content_annotations(
    page: Page, server: Server, browser_name: str, browser_major_version: int
) -> None:
    if browser_name != "chromium" or browser_major_version < 154:
        pytest.skip("The consequential annotation needs Chromium 154 or later")
    serve(
        server,
        "/",
        register_script(
            """
    registerAnnotatedTool({
      name: 'checkout',
      description: 'Places the order',
      inputSchema: { type: 'object' },
      async execute() {},
    }, { consequential: true });
    registerAnnotatedTool({
      name: 'reviews',
      description: 'Lists the reviews',
      inputSchema: { type: 'object' },
      async execute() {},
    }, { readOnly: true, untrustedContent: true });
  """
        ),
    )
    page.goto(server.PREFIX + "/")
    tools = sorted(page.webmcp.tools(), key=lambda tool: tool["name"])
    assert tools == [
        {
            "name": "checkout",
            "description": "Places the order",
            "inputSchema": {"type": "object"},
            "annotations": {"consequential": True},
        },
        {
            "name": "reviews",
            "description": "Lists the reviews",
            "inputSchema": {"type": "object"},
            "annotations": {"readOnly": True, "untrustedContent": True},
        },
    ]


@pytest.mark.only_browser("chromium")
def test_WM_016_web_mcp_events_should_emit_toolsupdated_during_page_load(
    page: Page, server: Server
) -> None:
    serve(server, "/", register_script(ADD))
    events: List[List[Any]] = []
    page.webmcp.on("toolsupdated", lambda *args: events.append(list(args)))
    page.goto(server.PREFIX + "/")
    expect_poll(page, lambda: events, [[]])
    assert page.webmcp.tools() == [
        {
            "name": "add",
            "description": "Adds two numbers",
            "inputSchema": ADD_SCHEMA,
            "annotations": {"readOnly": True},
        }
    ]


@pytest.mark.only_browser("chromium")
def test_WM_017_web_mcp_events_should_emit_toolsupdated_without_listing_tools_first(
    page: Page, server: Server
) -> None:
    page.goto(server.EMPTY_PAGE)
    updates: List[None] = []
    page.webmcp.on("toolsupdated", lambda: updates.append(None))
    page.evaluate(
        """() => {
      const modelContext = document.modelContext || navigator.modelContext;
      modelContext.registerTool({ name: 'late', description: 'Registered later', async execute() {} });
    }"""
    )
    expect_poll(page, lambda: len(updates), 1)
    assert page.webmcp.tools() == [{"name": "late", "description": "Registered later"}]
    page.evaluate(
        """() => {
      const modelContext = document.modelContext || navigator.modelContext;
      modelContext.registerTool({ name: 'later', description: 'Registered after listing', async execute() {} });
    }"""
    )
    expect_poll(page, lambda: len(updates), 2)


@pytest.mark.only_browser("chromium")
def test_WM_018_web_mcp_events_should_emit_toolsupdated_when_a_tool_is_removed(
    page: Page, server: Server
) -> None:
    page.goto(server.EMPTY_PAGE)
    page.evaluate(
        """async schema => {
      const modelContext = document.modelContext || navigator.modelContext;
      const controller = window.controller = new AbortController();
      await modelContext.registerTool({
        name: 'add',
        description: 'Adds two numbers',
        inputSchema: schema,
        annotations: { readOnlyHint: true },
        async execute() {},
      }, { signal: controller.signal });
    }""",
        ADD_SCHEMA,
    )
    updates: List[None] = []
    page.webmcp.on("toolsupdated", lambda: updates.append(None))
    page.evaluate("() => window.controller.abort()")
    expect_poll(page, lambda: len(updates), 1)
    assert page.webmcp.tools() == []


@pytest.mark.only_browser("chromium")
def test_WM_019_web_mcp_events_should_track_tools_registered_again_under_the_same_name(
    page: Page, server: Server
) -> None:
    page.goto(server.EMPTY_PAGE)
    updates: List[None] = []
    page.webmcp.on("toolsupdated", lambda: updates.append(None))
    page.evaluate(
        """async () => {
      const modelContext = document.modelContext || navigator.modelContext;
      for (const description of ['First registration', 'Second registration']) {
        const controller = new AbortController();
        await modelContext.registerTool({ name: 'echo', description, async execute() {} }, { signal: controller.signal });
        controller.abort();
      }
    }"""
    )
    expect_poll(page, lambda: len(updates), 4)
    assert page.webmcp.tools() == []


@pytest.mark.only_browser("chromium")
def test_WM_020_web_mcp_events_should_reset_tools_on_navigation_without_emitting_toolsupdated(
    page: Page, server: Server
) -> None:
    serve(server, "/", register_script(ADD))
    page.goto(server.PREFIX + "/")
    updates: List[None] = []
    page.webmcp.on("toolsupdated", lambda: updates.append(None))
    page.goto(server.EMPTY_PAGE)
    assert page.webmcp.tools() == []
    assert len(updates) == 0


def scope_events(page: Page, server: Server, cross_origin: bool) -> None:
    # Python: the two iterations of the upstream crossOrigin loop.
    main_updates: List[None] = []
    child_updates: List[None] = []
    origin = server.CROSS_PROCESS_PREFIX if cross_origin else server.PREFIX
    serve(server, "/", f'<iframe allow="tools" src="{origin}/frame.html"></iframe>')
    serve(server, "/frame.html", "")
    page.goto(server.PREFIX + "/")
    child_frame = page.frames[1]
    page.webmcp.on("toolsupdated", lambda: main_updates.append(None))
    child_frame.webmcp.on("toolsupdated", lambda: child_updates.append(None))
    page.evaluate(
        """() => {
      const modelContext = document.modelContext || navigator.modelContext;
      modelContext.registerTool({ name: 'add', description: 'Adds two numbers', async execute() {} });
    }"""
    )
    child_frame.evaluate(
        """() => {
      const modelContext = document.modelContext || navigator.modelContext;
      modelContext.registerTool({ name: 'add', description: 'Adds in the child frame', async execute() {} });
    }"""
    )
    expect_poll(page, lambda: len(main_updates), 1)
    expect_poll(page, lambda: len(child_updates), 1)
    assert [tool["description"] for tool in page.webmcp.tools()] == ["Adds two numbers"]
    assert [tool["description"] for tool in page.frames[1].webmcp.tools()] == [
        "Adds in the child frame"
    ]
    page.locator("iframe").evaluate("iframe => iframe.remove()")
    assert len(child_updates) == 1
    assert len(main_updates) == 1


@pytest.mark.only_browser("chromium")
def test_WM_021_web_mcp_events_should_scope_events_to_same_origin_frames(
    page: Page, server: Server
) -> None:
    scope_events(page, server, False)


@pytest.mark.only_browser("chromium")
def test_WM_022_web_mcp_events_should_scope_events_to_cross_origin_frames(
    page: Page, server: Server
) -> None:
    scope_events(page, server, True)


@pytest.mark.only_browser("chromium")
def test_WM_023_web_mcp_events_should_emit_toolsupdated_for_declarative_tools(
    page: Page, server: Server
) -> None:
    page.goto(server.EMPTY_PAGE)
    updates: List[None] = []
    page.webmcp.on("toolsupdated", lambda: updates.append(None))
    page.set_content(
        """
      <form toolname="subscribe" tooldescription="Subscribes to the newsletter">
        <input name="email" type="email">
        <button>Subscribe</button>
      </form>
    """
    )
    expect_poll(page, lambda: len(updates), 1)
    tools = page.webmcp.tools()
    assert len(tools) == 1
    assert tools[0]["name"] == "subscribe"
    assert tools[0]["description"] == "Subscribes to the newsletter"
    schema = tools[0]["inputSchema"]
    assert schema is not None
    assert schema["type"] == "object"
    assert schema["properties"] == {"email": {"type": "string"}}


@pytest.mark.only_browser("chromium")
def test_WM_024_web_mcp_events_should_emit_toolsupdated_when_declarative_tools_are_removed(
    page: Page, server: Server
) -> None:
    serve(
        server,
        "/",
        '<form toolname="subscribe" tooldescription="Subscribes to the newsletter"><button>Subscribe</button></form>',
    )
    page.goto(server.PREFIX + "/")
    updates: List[None] = []
    page.webmcp.on("toolsupdated", lambda: updates.append(None))
    page.locator("form").evaluate("form => form.remove()")
    expect_poll(page, lambda: len(updates), 1)
    assert page.webmcp.tools() == []


@pytest.mark.only_browser("chromium")
def test_WM_025_web_mcp_events_should_subscribe_only_while_tool_event_listeners_are_present(
    page: Page, server: Server
) -> None:
    page.goto(server.EMPTY_PAGE)
    protocol_updates: List[None] = []

    def on_protocol_update(event: channels.PageWebmcpToolsUpdatedEvent) -> None:
        protocol_updates.append(None)

    page._impl_obj._channel.onWebmcpToolsUpdated(on_protocol_update)
    once_updates: List[None] = []
    page.webmcp.once("toolsupdated", lambda: once_updates.append(None))
    page.evaluate(
        """async () => {
      const modelContext = document.modelContext || navigator.modelContext;
      const controller = window.controller = new AbortController();
      await modelContext.registerTool({ name: 'echo', description: 'Echoes', async execute() {} }, { signal: controller.signal });
    }"""
    )
    expect_poll(page, lambda: len(once_updates), 1)
    assert len(protocol_updates) == 1
    page.evaluate("() => window.controller.abort()")
    assert page.webmcp.tools() == []
    assert len(protocol_updates) == 1
    updates: List[None] = []

    def on_updated() -> None:
        updates.append(None)

    page.webmcp.on("toolsupdated", on_updated)
    page.webmcp.on("toolsupdated", on_updated)
    page.webmcp.remove_listener("toolsupdated", on_updated)
    page.evaluate(
        """() => {
      const modelContext = document.modelContext || navigator.modelContext;
      modelContext.registerTool({ name: 'echo', description: 'Echoes', async execute() {} });
    }"""
    )
    expect_poll(page, lambda: len(updates), 1)
    assert len(once_updates) == 1
    assert len(protocol_updates) == 2
    page.webmcp.remove_listener("toolsupdated", on_updated)
    page.evaluate(
        """() => {
      const modelContext = document.modelContext || navigator.modelContext;
      modelContext.registerTool({ name: 'late', description: 'Registered later', async execute() {} });
    }"""
    )
    assert len(page.webmcp.tools()) == 2
    assert len(protocol_updates) == 2


@pytest.mark.only_browser("chromium")
def test_WM_026_web_mcp_events_should_keep_events_in_one_frame_when_another_frame_removes_its_listener(
    page: Page, server: Server
) -> None:
    serve(server, "/", f'<iframe src="{server.PREFIX}/frame.html"></iframe>')
    serve(server, "/frame.html", "")
    page.goto(server.PREFIX + "/")
    child_frame = page.frames[1]
    child_updates: List[None] = []

    def on_main_updated() -> None:
        pass

    page.webmcp.on("toolsupdated", on_main_updated)
    child_frame.webmcp.on("toolsupdated", lambda: child_updates.append(None))
    page.webmcp.remove_listener("toolsupdated", on_main_updated)
    child_frame.evaluate(
        """() => {
      const modelContext = document.modelContext || navigator.modelContext;
      modelContext.registerTool({ name: 'add', description: 'Adds two numbers', async execute() {} });
    }"""
    )
    expect_poll(page, lambda: len(child_updates), 1)


@pytest.mark.only_browser("chromium")
def test_WM_027_web_mcp_events_should_emit_toolsupdated_in_a_cross_origin_frame_attached_after_subscribing(
    page: Page, server: Server
) -> None:
    serve(server, "/frame.html", "")
    page.goto(server.EMPTY_PAGE)
    page.webmcp.on("toolsupdated", lambda: None)
    page.set_content(
        f'<iframe allow="tools" src="{server.CROSS_PROCESS_PREFIX}/frame.html"></iframe>'
    )
    child_frame = page.frames[1]
    child_updates: List[None] = []
    child_frame.webmcp.on("toolsupdated", lambda: child_updates.append(None))
    child_frame.evaluate(
        """() => {
      const modelContext = document.modelContext || navigator.modelContext;
      modelContext.registerTool({ name: 'add', description: 'Adds two numbers', async execute() {} });
    }"""
    )
    expect_poll(page, lambda: len(child_updates), 1)
