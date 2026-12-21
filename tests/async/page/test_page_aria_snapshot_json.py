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

"""Port of tests/page/page-aria-snapshot-json.spec.ts."""

import re
from typing import Any, Callable, Dict, List, Literal, Optional, Union

from playwright.async_api import Page, expect
from tests.server import Server, TestServerRequest
from tests.utils import must

NodeJSON = Dict[str, Any]


def find_node(
    nodes: List[Union[NodeJSON, str]], predicate: Callable[[NodeJSON], bool]
) -> Optional[NodeJSON]:
    for node in nodes:
        if isinstance(node, str):
            continue
        if predicate(node):
            return node
        result = find_node(node.get("children") or [], predicate)
        if result is not None:
            return result
    return None


async def test_AR_096_should_snapshot_roles_names_and_text(
    page: Page, server: Server
) -> None:
    await page.set_content(
        """
    <h1>title</h1>
    <ul aria-label="my list">
      <li>one</li>
      <li>two</li>
    </ul>
  """
    )
    assert await page.aria_snapshot_json() == [
        {"role": "heading", "name": "title", "level": 1},
        {
            "role": "list",
            "name": "my list",
            "children": [
                {"role": "listitem", "text": "one"},
                {"role": "listitem", "text": "two"},
            ],
        },
    ]

    def handler(request: TestServerRequest) -> None:
        request.setHeader("Content-Type", "image/svg+xml")
        request.write(
            b'<svg xmlns="http://www.w3.org/2000/svg" width="400" height="200"><text x="10" y="30">hello</text></svg>'
        )
        request.finish()

    server.set_route("/snapshot.svg", handler)
    await page.goto(server.PREFIX + "/snapshot.svg")
    assert await page.evaluate("() => document.body") is None
    assert await page.aria_snapshot_json(timeout=2000) == [
        {"role": "img", "text": "hello"}
    ]
    assert await page.aria_snapshot(mode="ai", timeout=2000) == await page.locator(
        ":root"
    ).aria_snapshot(mode="ai")


async def test_AR_097_should_snapshot_flags_as_properties(page: Page) -> None:
    await page.set_content(
        """
    <input type="checkbox" title="Check" checked required>
    <button disabled aria-required="true">Click</button>
    <input type="email" aria-label="Email" required aria-required="false">
    <textarea aria-label="Notes" required></textarea>
    <select aria-label="Country" required></select>
    <div role="textbox" aria-label="Custom" aria-required="TrUe"></div>
    <input aria-label="Optional" aria-required="false">
  """
    )
    assert await page.aria_snapshot_json() == [
        {"role": "checkbox", "name": "Check", "checked": True, "required": True},
        {"role": "button", "name": "Click", "disabled": True},
        {"role": "textbox", "name": "Email", "required": True},
        {"role": "textbox", "name": "Notes", "required": True},
        {"role": "combobox", "name": "Country", "required": True},
        {"role": "textbox", "name": "Custom", "required": True},
        {"role": "textbox", "name": "Optional"},
    ]
    assert (
        await page.locator("body").aria_snapshot()
        == '''- checkbox "Check" [checked] [required]
- button "Click" [disabled]
- textbox "Email" [required]
- textbox "Notes" [required]
- combobox "Country" [required]
- textbox "Custom" [required]
- textbox "Optional"'''
    )
    await expect(page).to_match_aria_snapshot(
        """
    - textbox "Email" [required]
    - textbox "Custom" [required=true]
    - textbox "Optional" [required=false]
  """
    )
    await expect(page).not_to_match_aria_snapshot('- textbox "Email" [required=false]')
    await expect(page).not_to_match_aria_snapshot('- textbox "Optional" [required]')


async def test_AR_098_should_snapshot_link_url_and_textbox_value(page: Page) -> None:
    await page.set_content(
        """
    <a href="https://example.com/">Link</a>
    <input title="Input" value="hello">
  """
    )
    assert await page.aria_snapshot_json() == [
        {"role": "link", "name": "Link", "url": "https://example.com/"},
        {"role": "textbox", "name": "Input", "text": "hello"},
    ]


async def test_AR_099_should_snapshot_text_fragments_in_children(page: Page) -> None:
    await page.set_content('<p>Hello <a href="/link">world</a> again</p>')
    assert await page.aria_snapshot_json() == [
        {
            "role": "paragraph",
            "children": [
                "Hello",
                {"role": "link", "name": "world", "url": "/link"},
                "again",
            ],
        }
    ]


async def test_AR_100_should_snapshot_top_level_text_fragments_as_text_nodes(
    page: Page,
) -> None:
    await page.set_content("Hello <button>One</button> again")
    assert await page.aria_snapshot_json() == [
        {"role": "text", "text": "Hello"},
        {"role": "button", "name": "One"},
        {"role": "text", "text": "again"},
    ]


async def test_AR_101_should_generate_refs_in_ai_mode(page: Page) -> None:
    await page.set_content(
        """
    <button>One</button>
    <button>Two</button>
  """
    )
    assert await page.aria_snapshot_json(mode="ai") == [
        {
            "role": "generic",
            "active": True,
            "ref": "e1",
            "children": [
                {"role": "button", "name": "One", "ref": "e2"},
                {"role": "button", "name": "Two", "ref": "e3"},
            ],
        }
    ]
    await expect(page.get_by_ref("e2")).to_have_text("One")


async def test_AR_102_should_mark_clickable_elements_with_cursor_in_ai_mode(
    page: Page,
) -> None:
    await page.set_content('<button style="cursor: pointer">One</button>')
    json = await page.aria_snapshot_json(mode="ai")
    button = find_node(json, lambda node: node["role"] == "button")
    assert must(button).get("cursor") == "pointer"


async def test_AR_103_should_snapshot_iframes_in_ai_mode(
    page: Page, server: Server
) -> None:
    def outer(request: TestServerRequest) -> None:
        request.setHeader("Content-Type", "text/html")
        request.write(
            f"""
      <button style="position:absolute;left:10px;top:15px;width:80px;height:20px">In frame</button>
      <iframe style="position:absolute;left:30px;top:40px;width:200px;height:100px;border:3px solid;padding:9px"
        src="{server.CROSS_PROCESS_PREFIX}/inner.html"></iframe>
    """.encode()
        )
        request.finish()

    def inner(request: TestServerRequest) -> None:
        request.setHeader("Content-Type", "text/html")
        request.write(
            b"""<button style="position:absolute;left:8px;top:8px;width:80px;height:20px" onclick="this.textContent='Clicked'">Nested</button>"""
        )
        request.finish()

    server.set_route("/outer.html", outer)
    server.set_route("/inner.html", inner)
    await page.set_content(
        f"""
    <h1>Hello</h1>
    <iframe style="position:absolute;left:400px;top:200px;width:300px;height:200px;border:5px solid;padding:7px"
      src="{server.PREFIX}/outer.html"></iframe>
  """
    )
    json = await page.aria_snapshot_json(mode="ai", boxes=True)
    iframe = find_node(json, lambda node: node["role"] == "iframe")
    assert must(iframe).get("ref")
    button = find_node(must(iframe)["children"], lambda node: node["role"] == "button")
    assert must(button).get("name") == "In frame"
    assert re.search(r"^f\d+e\d+$", must(button)["ref"])
    assert must(button).get("box") == {"x": 422, "y": 227, "width": 80, "height": 20}
    nested = must(
        find_node(must(iframe)["children"], lambda node: node.get("name") == "Nested")
    )
    assert nested.get("box") == {"x": 462, "y": 272, "width": 80, "height": 20}
    ai_locator_snapshot = await page.get_by_ref(nested["ref"]).aria_snapshot_json(
        mode="ai", boxes=True
    )
    assert (
        must(find_node(ai_locator_snapshot, lambda node: node["role"] == "button")).get(
            "box"
        )
        == nested["box"]
    )
    locator_snapshot = await page.get_by_ref(nested["ref"]).aria_snapshot_json(
        boxes=True
    )
    assert (
        must(find_node(locator_snapshot, lambda node: node["role"] == "button")).get(
            "box"
        )
        == nested["box"]
    )
    box = nested["box"]
    await page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    await expect(
        page.frame_locator("iframe").frame_locator("iframe").get_by_role("button")
    ).to_have_text("Clicked")


async def test_AR_180_should_snapshot_boxes_when_the_frame_has_no_bounding_box(
    page: Page,
) -> None:
    await page.set_content(
        """<iframe srcdoc="<button style='position:absolute;left:10px;top:15px;width:80px;height:20px'>In frame</button>"></iframe>"""
    )
    button = page.frame_locator("iframe").locator("button")
    await expect(button).to_have_count(1)
    await page.locator("iframe").evaluate("iframe => iframe.style.display = 'none'")
    assert await page.locator("iframe").bounding_box() is None
    modes: List[Literal["default", "ai"]] = ["default", "ai"]
    for mode in modes:
        without_boxes = await button.aria_snapshot_json(mode=mode)
        json = await button.aria_snapshot_json(mode=mode, boxes=True, timeout=2000)
        assert [
            {key: value for key, value in node.items() if key != "box"} for node in json
        ] == without_boxes
        if json:
            assert json[0]["box"] == {"x": 10, "y": 15, "width": 80, "height": 20}


async def test_AR_104_should_limit_depth(page: Page) -> None:
    await page.set_content("<ul><li><button>One</button></li></ul>")
    assert await page.aria_snapshot_json(depth=1) == [
        {"role": "list", "children": [{"role": "listitem"}]},
    ]


async def test_AR_105_should_include_boxes_when_requested(page: Page) -> None:
    await page.set_content("<button>One</button>")
    json = await page.aria_snapshot_json(boxes=True)
    button = find_node(json, lambda node: node["role"] == "button")
    box = must(button)["box"]
    assert box.keys() == {"x", "y", "width", "height"}
    assert all(isinstance(value, (int, float)) for value in box.values())
    assert box["width"] > 0
    assert box["height"] > 0


async def test_AR_106_should_snapshot_a_locator(page: Page) -> None:
    await page.set_content(
        """
    <h1>title</h1>
    <ul>
      <li>one</li>
      <li>two</li>
    </ul>
  """
    )
    assert await page.locator("ul").aria_snapshot_json() == [
        {
            "role": "list",
            "children": [
                {"role": "listitem", "text": "one"},
                {"role": "listitem", "text": "two"},
            ],
        }
    ]
