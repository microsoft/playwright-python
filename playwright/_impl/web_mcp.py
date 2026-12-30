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

"""Port of packages/playwright-core/src/client/webmcp.ts.

Python: WebMCP is not a ChannelOwner, so it keeps the event loop of its frame for the
generated API. The WebMCPTool type is the TypedDict of the Python API,
playwright/_impl/_api_structures.py.
"""

from typing import TYPE_CHECKING, Any, List, Optional, cast

from playwright._impl._api_structures import WebMCPTool
from playwright._impl.event_emitter import EventEmitter, Listener
from playwright._impl.events import Events
from playwright._impl.js_handle import parse_result, serialize_argument

if TYPE_CHECKING:  # pragma: no cover
    from playwright._impl.frame import Frame
    from playwright._impl.page import Page


class WebMCP(EventEmitter):
    def __init__(self, frame: "Frame") -> None:
        super().__init__()
        self._frame = frame
        # Python: the generated API reads the event loop and the dispatcher fiber of
        # each object.
        self._loop = frame._loop
        self._dispatcher_fiber = frame._dispatcher_fiber

    def add_listener(
        self, type: str, listener: Listener, omit_args: Optional[bool] = None
    ) -> "WebMCP":
        # Python: accept the options of EventEmitter; WebMCP does not use omitArgs.
        super().add_listener(type, listener, omit_args)
        self._update_subscription(type)
        return self

    # Python: EventEmitter.on() is a method, not an alias of add_listener().
    def on(
        self, type: str, listener: Listener, omit_args: Optional[bool] = None
    ) -> "WebMCP":
        return self.add_listener(type, listener, omit_args)

    def prepend_listener(
        self, type: str, listener: Listener, omit_args: Optional[bool] = None
    ) -> "WebMCP":
        super().prepend_listener(type, listener, omit_args)
        self._update_subscription(type)
        return self

    def remove_listener(self, type: str, listener: Listener) -> "WebMCP":
        super().remove_listener(type, listener)
        self._update_subscription(type)
        return self

    def _update_subscription(self, event: str) -> None:
        if event != Events.WebMCP.ToolsUpdated:
            return
        # All frames share the subscription of the page.
        # Python: the upstream non-null assertion; every WebMCP frame has a page.
        page = cast("Page", self._frame._page)
        page._update_subscription(
            event,
            any(frame.webmcp.listener_count(event) for frame in page.frames),
        )

    async def tools(self, timeout: Optional[float]) -> List[WebMCPTool]:
        tools = (
            await self._frame._channel.webmcpTools(
                timeout=self._frame._timeout(timeout)
            )
        )["tools"]
        return cast(List[WebMCPTool], tools)

    async def call_tool(self, name: str, input: Any, timeout: Optional[float]) -> Any:
        result = (
            await self._frame._channel.webmcpCallTool(
                name=name,
                input=serialize_argument(input),
                timeout=self._frame._timeout(timeout),
            )
        )["result"]
        return parse_result(result)
