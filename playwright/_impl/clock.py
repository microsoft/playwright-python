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

"""Port of packages/playwright-core/src/client/clock.ts.

Python: Clock is not a ChannelOwner, so it keeps the event loop of its context for
the generated API. A number time is Unix time in seconds in the Python API, not in
milliseconds, and a Date is a datetime. Ticks are milliseconds, as upstream.
"""

import datetime
import math
from typing import (
    TYPE_CHECKING,
    Awaitable,
    Callable,
    Optional,
    TypedDict,
    TypeVar,
    Union,
)

from playwright._impl._back_links import back_links
from playwright._impl.channel_owner import ApiCallOptions, ApiZone, api_call
from playwright._impl.errors import Error
from playwright._impl.isomorphic.string_utils import js_string
from playwright._impl.timeout_settings import NO_TIMEOUT

if TYPE_CHECKING:  # pragma: no cover
    from playwright._impl.browser_context import BrowserContext

R = TypeVar("R")


# Python: the context has this object; see back_links() in _back_links.py.
@back_links("_browser_context")
class Clock:
    def __init__(self, browser_context: "BrowserContext") -> None:
        self._browser_context = browser_context
        # Python: the generated API reads the event loop and the dispatcher fiber of
        # each object.
        self._loop = browser_context._loop
        self._dispatcher_fiber = browser_context._dispatcher_fiber

    def _wrap_api_call(
        self,
        func: Callable[[ApiZone], Awaitable[R]],
        options: Optional[ApiCallOptions] = None,
    ) -> Awaitable[R]:
        # Python: include the API name in errors raised before the channel call.
        return self._browser_context._wrap_api_call(func, options)

    async def install(
        self, time: Optional[Union[float, str, datetime.datetime]]
    ) -> None:
        params = parse_time(time) if time is not None else _TimeParams()
        await self._browser_context._channel.clockInstall(
            timeNumber=params.get("timeNumber"),
            timeString=params.get("timeString"),
            timeout=NO_TIMEOUT,
        )

    @api_call()
    async def fast_forward(self, ticks: Union[int, str]) -> None:
        params = parse_ticks(ticks)
        await self._browser_context._channel.clockFastForward(
            ticksNumber=params["ticksNumber"],
            ticksString=params["ticksString"],
            timeout=NO_TIMEOUT,
        )

    async def pause_at(self, time: Union[float, str, datetime.datetime]) -> None:
        params = parse_time(time)
        await self._browser_context._channel.clockPauseAt(
            timeNumber=params.get("timeNumber"),
            timeString=params.get("timeString"),
            timeout=NO_TIMEOUT,
        )

    async def resume(self) -> None:
        await self._browser_context._channel.clockResume(timeout=NO_TIMEOUT)

    @api_call()
    async def run_for(self, ticks: Union[int, str]) -> None:
        params = parse_ticks(ticks)
        await self._browser_context._channel.clockRunFor(
            ticksNumber=params["ticksNumber"],
            ticksString=params["ticksString"],
            timeout=NO_TIMEOUT,
        )

    async def set_fixed_time(self, time: Union[float, str, datetime.datetime]) -> None:
        params = parse_time(time)
        await self._browser_context._channel.clockSetFixedTime(
            timeNumber=params.get("timeNumber"),
            timeString=params.get("timeString"),
            timeout=NO_TIMEOUT,
        )

    async def set_system_time(self, time: Union[float, str, datetime.datetime]) -> None:
        params = parse_time(time)
        await self._browser_context._channel.clockSetSystemTime(
            timeNumber=params.get("timeNumber"),
            timeString=params.get("timeString"),
            timeout=NO_TIMEOUT,
        )


class _TimeParams(TypedDict, total=False):
    timeNumber: int
    timeString: str


class _TicksParams(TypedDict):
    ticksNumber: Optional[float]
    ticksString: Optional[str]


def parse_time(time: Union[float, str, datetime.datetime]) -> _TimeParams:
    if isinstance(time, (int, float)):
        # Python: a number is Unix time in seconds; the protocol takes
        # milliseconds. Remove the float error of the product before the truncation.
        return {"timeNumber": int(round(time * 1_000, 3))}
    if isinstance(time, str):
        return {"timeString": time}
    # Python: a datetime is always valid. Use integer arithmetic to avoid losing
    # milliseconds to float rounding, and truncate sub-milliseconds towards zero.
    if time.utcoffset() is None:
        time = time.astimezone()
    delta = time - datetime.datetime(1970, 1, 1, tzinfo=datetime.timezone.utc)
    microseconds = delta // datetime.timedelta(microseconds=1)
    milliseconds = abs(microseconds) // 1_000
    return {"timeNumber": -milliseconds if microseconds < 0 else milliseconds}


def parse_ticks(ticks: Union[int, str]) -> _TicksParams:
    # Python: reject non-finite ticks before JSON serialization; upstream rejects
    # them in the server, but JSON cannot carry NaN or Infinity to the driver.
    if isinstance(ticks, float) and not math.isfinite(ticks):
        raise Error(f"Invalid ticks: {js_string(ticks)}")
    return {
        "ticksNumber": ticks if isinstance(ticks, (int, float)) else None,
        "ticksString": ticks if isinstance(ticks, str) else None,
    }
