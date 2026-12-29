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

from unittest.mock import patch

from playwright._impl.isomorphic.url_match import resolve_glob_base
from playwright.sync_api import Page, expect


def test_route_should_preserve_idn_joiners(page: Page) -> None:
    # Regression test for https://github.com/microsoft/playwright-python/issues/3452.
    # Regression test for https://github.com/microsoft/playwright-python/issues/3402.
    host = "\u0915\u094d\u200d\u0937.\u0628\u064e\u200c\u0628.com"
    page.route("**/*", lambda route: route.fulfill(body="not matched"))
    page.route(f"http://{host}/**", lambda route: route.fulfill(body="ok"))
    for i in range(50):
        page.route(f"http://ads{i}.example.com/**", lambda route: route.abort())
    page.goto(f"http://{host}/x")
    expect(page.locator("body")).to_have_text("ok")
    with patch(
        "playwright._impl.isomorphic.url_match.resolve_glob_base",
        wraps=resolve_glob_base,
    ) as resolve:
        assert (
            page.evaluate(
                """() => Promise.all(Array.from({length: 20}, (_, i) =>
                fetch('/file' + i).then(r => r.text())))"""
            )
            == ["ok"] * 20
        )
        resolve.assert_not_called()
