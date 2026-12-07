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

"""Port of tests/library/screencast.spec.ts."""

import asyncio
import base64
import io
import os
import time
from pathlib import Path
from typing import Any, Dict, List

import pytest
from PIL import Image

from playwright.async_api import (
    Browser,
    BrowserType,
    Error,
    Page,
    ScreencastFrame,
    ViewportSize,
)
from tests.helpers.video_player import (
    VideoPlayer,
    expect_frames,
    expect_red_frames,
    is_almost_white,
)
from tests.server import Server
from tests.utils import TARGET_CLOSED_ERROR_MESSAGE

from ..utils import utils

# All the tests of the file are slow upstream (test.slow() at the top of the file).
pytestmark = pytest.mark.slow


async def ensure_some_frames(page: Page) -> None:
    """Port of ensureSomeFrames() in tests/config/utils.ts."""
    await utils.rafraf(page, 100)
    await page.screenshot()


async def sleep(page: Page, ms: float) -> None:
    """Like `await new Promise(f => setTimeout(f, ms))`: no message to the driver."""
    await asyncio.sleep(ms / 1000)


def jpeg_dimensions(buffer: bytes) -> Dict[str, int]:
    with Image.open(io.BytesIO(buffer)) as image:
        assert image.format == "JPEG"
        return {"width": image.width, "height": image.height}


async def test_SC_001_screencast_start_delivers_frames_via_on_frame_callback(
    browser: Browser, server: Server, browser_name: str, is_mac: bool, headless: bool
) -> None:
    if browser_name == "firefox" and is_mac and not headless:
        pytest.skip("fixme: wrong frame size in headed Firefox on Mac")

    context = await browser.new_context(viewport={"width": 1000, "height": 400})
    page = await context.new_page()

    frames: List[bytes] = []
    size: ViewportSize = {"width": 500, "height": 400}
    await page.screencast.start(
        on_frame=lambda frame: frames.append(frame["data"]), size=size
    )
    await page.goto(server.EMPTY_PAGE)
    await page.evaluate("() => document.body.style.backgroundColor = 'red'")
    await ensure_some_frames(page)
    await page.screencast.stop()

    assert len(frames) > 0
    for frame in frames:
        # Each frame must be a valid JPEG (starts with FF D8)
        assert frame[0] == 0xFF
        assert frame[1] == 0xD8
    # Chromium scales the first frame against the window size it had before the viewport
    # was applied, so only the last frame is reliably scaled down to fit the maximum size.
    dimensions = jpeg_dimensions(frames[-1])
    assert dimensions["width"] == 500
    assert dimensions["height"] == 200

    await context.close()


async def test_SC_002_applies_backpressure_while_async_on_frame_callback_is_pending(
    browser: Browser, server: Server
) -> None:
    context = await browser.new_context(viewport={"width": 500, "height": 400})
    page = await context.new_page()

    loop = asyncio.get_running_loop()
    callback_done: "asyncio.Future[None]" = loop.create_future()
    first_frame_received: "asyncio.Future[None]" = loop.create_future()
    frame_count = 0
    last_frame_timestamp = 0.0

    async def on_frame(frame: ScreencastFrame) -> None:
        nonlocal frame_count, last_frame_timestamp
        frame_count += 1
        last_frame_timestamp = time.monotonic()
        if not first_frame_received.done():
            first_frame_received.set_result(None)
        await callback_done

    await page.screencast.start(on_frame=on_frame)
    await page.goto(server.EMPTY_PAGE)
    await page.evaluate(
        """() => {
    const animate = () => {
      document.body.style.backgroundColor = document.body.style.backgroundColor === 'red' ? 'blue' : 'red';
      requestAnimationFrame(animate);
    };
    requestAnimationFrame(animate);
  }"""
    )
    await first_frame_received
    deadline = time.monotonic() + 30
    while (time.monotonic() - last_frame_timestamp) * 1000 <= 1000:
        assert time.monotonic() < deadline
        await sleep(page, 100)

    frames_while_blocked = frame_count
    await ensure_some_frames(page)
    assert frame_count == frames_while_blocked

    callback_done.set_result(None)
    deadline = time.monotonic() + 30
    while True:
        await page.evaluate(
            """() => {
      document.body.style.backgroundColor = document.body.style.backgroundColor === 'red' ? 'blue' : 'red';
    }"""
        )
        await ensure_some_frames(page)
        if frame_count > frames_while_blocked:
            break
        assert time.monotonic() < deadline

    await page.screencast.stop()
    await context.close()


async def test_SC_003_on_frame_receives_viewport_size(
    browser: Browser, server: Server, browser_name: str, is_mac: bool, headless: bool
) -> None:
    if browser_name == "firefox" and is_mac and not headless:
        pytest.skip("fixme: wrong frame size in headed Firefox on Mac")

    context = await browser.new_context(viewport={"width": 1000, "height": 400})
    page = await context.new_page()

    frames: List[Dict[str, Any]] = []
    await page.screencast.start(
        on_frame=lambda frame: frames.append(
            {
                "timestamp": frame["timestamp"],
                "viewportWidth": frame["viewportWidth"],
                "viewportHeight": frame["viewportHeight"],
            }
        ),
        size={"width": 500, "height": 400},
    )
    await page.goto(server.EMPTY_PAGE)
    await ensure_some_frames(page)
    await page.screencast.stop()

    assert len(frames) > 0
    for frame in frames:
        assert frame["viewportWidth"] == 1000
        assert frame["viewportHeight"] == 400
        assert isinstance(frame["timestamp"], (int, float))

    await context.close()


async def test_SC_004_start_throws_if_screencast_is_already_started(
    browser: Browser,
) -> None:
    context = await browser.new_context(viewport={"width": 500, "height": 400})
    page = await context.new_page()

    await page.screencast.start(on_frame=lambda frame: None)
    with pytest.raises(Error, match="Screencast is already started"):
        await page.screencast.start(on_frame=lambda frame: None)

    await page.screencast.stop()
    await context.close()


async def test_SC_005_start_allows_restart_with_different_options_after_stop(
    browser: Browser,
) -> None:
    context = await browser.new_context(viewport={"width": 500, "height": 400})
    page = await context.new_page()

    await page.screencast.start(
        on_frame=lambda frame: None, size={"width": 500, "height": 400}
    )
    await page.screencast.stop()
    # Different options should succeed once the previous screencast is stopped.
    await page.screencast.start(
        on_frame=lambda frame: None, size={"width": 320, "height": 240}
    )
    await page.screencast.stop()
    await context.close()


async def test_SC_006_start_returns_a_disposable_that_stops_screencast(
    browser: Browser, server: Server
) -> None:
    context = await browser.new_context(viewport={"width": 500, "height": 400})
    page = await context.new_page()

    frames: List[bytes] = []
    await page.screencast.start(
        on_frame=lambda frame: frames.append(frame["data"]),
        size={"width": 500, "height": 400},
    )
    await page.goto(server.EMPTY_PAGE)
    await page.evaluate("() => document.body.style.backgroundColor = 'red'")
    await ensure_some_frames(page)
    await page.screencast.stop()

    frame_count_after_dispose = len(frames)
    assert frame_count_after_dispose > 0

    # No more frames should arrive after dispose.
    await page.evaluate("() => document.body.style.backgroundColor = 'blue'")
    await ensure_some_frames(page)
    assert len(frames) == frame_count_after_dispose

    await context.close()


async def test_SC_007_start_stop_twice_without_path_creates_two_files_in_artifacts_dir(
    browser_type: BrowserType, launch_arguments: Dict, tmp_path: Path
) -> None:
    artifacts_dir = tmp_path / "artifacts"
    browser = await browser_type.launch(**launch_arguments, artifacts_dir=artifacts_dir)
    size: ViewportSize = {"width": 800, "height": 800}
    context = await browser.new_context(viewport=size)
    page = await context.new_page()

    await page.screencast.start(path=tmp_path / "video1.webm", size=size)
    await page.evaluate("() => document.body.style.backgroundColor = 'red'")
    await ensure_some_frames(page)
    await page.screencast.stop()

    await page.screencast.start(path=tmp_path / "video2.webm", size=size)
    await page.evaluate("() => document.body.style.backgroundColor = 'blue'")
    await ensure_some_frames(page)
    await page.screencast.stop()

    video_files = [f for f in os.listdir(artifacts_dir) if f.endswith(".webm")]
    assert len(video_files) == 2

    await context.close()
    await browser.close()


async def test_SC_008_start_should_work_when_record_video_is_set(
    browser: Browser, tmp_path: Path
) -> None:
    auto_dir = tmp_path / "auto"
    manual_dir = tmp_path / "manual"
    context = await browser.new_context(record_video_dir=auto_dir)
    page = await context.new_page()

    await page.screencast.start(path=manual_dir / "video.webm")
    await page.evaluate("() => document.body.style.backgroundColor = 'blue'")
    await ensure_some_frames(page)
    await page.screencast.stop()
    video_files1 = [f for f in os.listdir(manual_dir) if f.endswith(".webm")]
    assert len(video_files1) == 1

    await context.close()
    video_files2 = [f for f in os.listdir(auto_dir) if f.endswith(".webm")]
    assert len(video_files2) == 1


async def test_SC_009_start_should_record_video_with_the_requested_fps(
    browser: Browser, tmp_path: Path
) -> None:
    context = await browser.new_context()
    page = await context.new_page()
    video_path = tmp_path / "video.webm"
    await page.screencast.start(path=video_path, fps=60)
    await ensure_some_frames(page)
    await page.screencast.stop()
    assert VideoPlayer(video_path).fps == 60
    await context.close()


async def test_SC_010_start_should_throw_on_invalid_fps(
    page: Page, tmp_path: Path
) -> None:
    with pytest.raises(Error) as exc_info:
        await page.screencast.start(path=tmp_path / "video.webm", fps=-1)
    assert '"fps" must be a positive number, got -1' in exc_info.value.message


async def test_SC_011_start_should_fail_when_another_recording_is_in_progress(
    page: Page, tmp_path: Path
) -> None:
    await page.screencast.start(path=tmp_path / "video.webm")
    with pytest.raises(Error) as exc_info:
        await page.screencast.start(path=tmp_path / "video2.webm")
    assert "Screencast is already started" in exc_info.value.message


async def test_SC_012_stop_should_not_fail_when_no_recording_is_in_progress(
    browser: Browser,
) -> None:
    context = await browser.new_context()
    page = await context.new_page()
    # stop() is a no-op when screencast is not started.
    await page.screencast.stop()
    await context.close()


async def test_SC_013_start_should_finish_when_page_is_closed(
    browser: Browser, tmp_path: Path
) -> None:
    context = await browser.new_context()
    page = await context.new_page()
    video_path = tmp_path / "video.webm"
    await page.screencast.start(path=video_path, size={"width": 800, "height": 800})
    await page.evaluate("() => document.body.style.backgroundColor = 'red'")
    await ensure_some_frames(page)
    await page.close()
    with pytest.raises(Error) as exc_info:
        await page.screencast.stop()
    assert TARGET_CLOSED_ERROR_MESSAGE in exc_info.value.message
    await context.close()


async def test_SC_014_empty_video(browser: Browser, tmp_path: Path) -> None:
    size: ViewportSize = {"width": 800, "height": 800}
    context = await browser.new_context(viewport=size)
    page = await context.new_page()
    video_path = tmp_path / "empty-video.webm"
    await page.screencast.start(path=video_path, size=size)
    await page.screencast.stop()
    await context.close()
    expect_frames(video_path, size, is_almost_white)


async def test_SC_015_start_dispose_stops_recording(
    browser: Browser, tmp_path: Path
) -> None:
    size: ViewportSize = {"width": 800, "height": 800}
    context = await browser.new_context(viewport=size)
    page = await context.new_page()
    video_path = tmp_path / "dispose-video.webm"
    async with await page.screencast.start(path=video_path, size=size):
        await page.evaluate("() => document.body.style.backgroundColor = 'red'")
        await ensure_some_frames(page)
    expect_red_frames(video_path, size)
    await context.close()


async def test_SC_040_start_should_record_a_page_opened_in_the_background(
    browser: Browser, browser_name: str, tmp_path: Path
) -> None:
    if browser_name == "firefox":
        pytest.skip(
            "fixme: Firefox records the selected tab, see https://github.com/microsoft/playwright-browsers/issues/2779"
        )
    size: ViewportSize = {"width": 800, "height": 800}
    context = await browser.new_context(viewport=size)
    await context.new_page()
    page = await context.new_page(background=True)
    video_path = tmp_path / "background-video.webm"
    await page.screencast.start(path=video_path, size=size)
    await page.evaluate("() => document.body.style.backgroundColor = 'red'")
    await ensure_some_frames(page)
    await page.screencast.stop()
    expect_red_frames(video_path, size)
    await context.close()


async def test_SC_039_start_should_record_mp4_video_in_chromium(
    browser: Browser,
    browser_type: BrowserType,
    browser_name: str,
    tmp_path: Path,
    launch_arguments: Dict,
) -> None:
    context = await browser.new_context(viewport={"width": 1000, "height": 400})
    page = await context.new_page()
    video_path = tmp_path / "video.mp4"
    if browser_name != "chromium":
        with pytest.raises(Error) as exc_info:
            await page.screencast.start(path=video_path)
        assert (
            "Recording mp4 video is not supported in this browser"
            in exc_info.value.message
        )
        # The failed start does not block the next one.
        await page.screencast.start(path=tmp_path / "video.webm")
        await page.screencast.stop()
        await context.close()
        return

    # Frames are delivered together with the mp4 recording.
    frames: List[bytes] = []
    await page.screencast.start(
        path=video_path,
        size={"width": 500, "height": 400},
        on_frame=lambda frame: frames.append(frame["data"]),
    )
    await page.evaluate("() => document.body.style.backgroundColor = 'red'")
    await ensure_some_frames(page)
    await page.screencast.stop()
    assert len(frames) > 0

    data = video_path.read_bytes()
    assert b"av01" in data
    video = await page.evaluate(
        """async base64 => {
    const video = document.createElement('video');
    video.src = 'data:video/mp4;base64,' + base64;
    await new Promise((resolve, reject) => {
      video.onloadedmetadata = resolve;
      video.onerror = () => reject(new Error('Failed to load the video'));
    });
    return { width: video.videoWidth, height: video.videoHeight, duration: video.duration };
  }""",
        base64.b64encode(data).decode(),
    )
    assert video["width"] == 500
    assert video["height"] == 200
    assert video["duration"] > 0

    # The second recording works after the first one is stopped.
    video_path2 = tmp_path / "video2.mp4"
    await page.screencast.start(path=video_path2)
    await page.screencast.stop()
    assert b"av01" in video_path2.read_bytes()

    await context.close()

    # Page close and context close save a recording that was not stopped. As with WebM,
    # the video stays in artifactsDir, it is not copied to the path.
    artifacts_dir = tmp_path / "artifacts"
    browser2 = await browser_type.launch(
        **launch_arguments, artifacts_dir=artifacts_dir
    )
    context2 = await browser2.new_context()
    page1 = await context2.new_page()
    page2 = await context2.new_page()
    # Read artifactsDir only when no recording runs. The file of a running recording
    # is open for writing, and it gets the video data before the recording stops.

    def saved_videos() -> List[Path]:
        return [
            file for file in artifacts_dir.iterdir() if b"av01" in file.read_bytes()
        ]

    await page1.screencast.start(path=tmp_path / "video3.mp4")
    await page1.close()
    assert len(saved_videos()) == 1
    await page2.screencast.start(path=tmp_path / "video4.mp4")
    await context2.close()
    assert len(saved_videos()) == 2
    await browser2.close()
