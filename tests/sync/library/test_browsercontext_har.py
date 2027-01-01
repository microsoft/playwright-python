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

"""Port of tests/library/browsercontext-har.spec.ts."""

import io
import json
import re
import zipfile
from pathlib import Path
from typing import Any, Callable

import pytest

from playwright.sync_api import Browser, BrowserContext, Error, Route, expect
from tests.server import Server, TestServerRequest
from tests.utils import must


def echo_body(request: TestServerRequest) -> None:
    request.write(request.post_body or b"")
    request.finish()


def test_HA_124_should_follow_a_har_subresource_redirect_with_a_fragment(
    context: BrowserContext, assetdir: Path, tmp_path: Path
) -> None:
    har_path = tmp_path / "redirect.har"
    har = (assetdir / "har-fulfill.har").read_text(encoding="utf-8")
    har_path.write_text(
        har.replace(
            '"value": "http://no.playwright/script2.js"',
            '"value": "http://no.playwright/script2.js#section"',
        ),
        encoding="utf-8",
    )
    context.route_from_har(har_path)
    page = context.new_page()
    page.goto("http://no.playwright/")
    assert page.evaluate("window.value") == "foo"


def test_HA_068_should_context_route_from_har_matching_the_method_and_following_redirects(
    context: BrowserContext, assetdir: Path
) -> None:
    path = assetdir / "har-fulfill.har"
    context.route_from_har(path)
    page = context.new_page()
    page.goto("http://no.playwright/")
    # HAR contains a redirect for the script that should be followed automatically.
    assert page.evaluate("window.value") == "foo"
    # HAR contains a POST for the css file that should not be used.
    expect(page.locator("body")).to_have_css("background-color", "rgb(255, 0, 0)")


def test_HA_069_should_page_route_from_har_matching_the_method_and_following_redirects(
    context: BrowserContext, assetdir: Path
) -> None:
    path = assetdir / "har-fulfill.har"
    page = context.new_page()
    page.route_from_har(path)
    page.goto("http://no.playwright/")
    # HAR contains a redirect for the script that should be followed automatically.
    assert page.evaluate("window.value") == "foo"
    # HAR contains a POST for the css file that should not be used.
    expect(page.locator("body")).to_have_css("background-color", "rgb(255, 0, 0)")


def test_HA_070_fallback_continue_should_continue_when_not_found_in_har(
    context: BrowserContext, server: Server, assetdir: Path
) -> None:
    path = assetdir / "har-fulfill.har"
    context.route_from_har(path, not_found="fallback")
    page = context.new_page()
    page.goto(server.PREFIX + "/one-style.html")
    expect(page.locator("body")).to_have_css("background-color", "rgb(255, 192, 203)")


def test_HA_071_by_default_should_abort_requests_not_found_in_har(
    context: BrowserContext, server: Server, assetdir: Path
) -> None:
    path = assetdir / "har-fulfill.har"
    context.route_from_har(path)
    page = context.new_page()
    with pytest.raises(Error):
        page.goto(server.EMPTY_PAGE)


def test_HA_072_fallback_continue_should_continue_requests_on_bad_har(
    context: BrowserContext, server: Server, tmp_path: Path
) -> None:
    path = tmp_path / "test.har"
    path.write_text(json.dumps({"log": {}}), encoding="utf-8")
    context.route_from_har(path, not_found="fallback")
    page = context.new_page()
    page.goto(server.PREFIX + "/one-style.html")
    expect(page.locator("body")).to_have_css("background-color", "rgb(255, 192, 203)")


def fulfill_no_playwright(route: Route) -> None:
    assert route.request.url == "http://no.playwright/"
    route.fulfill(
        status=200,
        content_type="text/html",
        body='<script src="./script.js"></script><div>hello</div>',
    )


def test_HA_073_should_only_handle_requests_matching_url_filter(
    context: BrowserContext, assetdir: Path
) -> None:
    path = assetdir / "har-fulfill.har"
    context.route_from_har(path, not_found="fallback", url="**/*.js")
    page = context.new_page()
    context.route("http://no.playwright/", fulfill_no_playwright)
    page.goto("http://no.playwright/")
    # HAR contains a redirect for the script that should be followed automatically.
    assert page.evaluate("window.value") == "foo"
    expect(page.locator("body")).to_have_css("background-color", "rgba(0, 0, 0, 0)")


def test_HA_074_should_only_context_route_from_har_requests_matching_url_filter(
    context: BrowserContext, assetdir: Path
) -> None:
    path = assetdir / "har-fulfill.har"
    context.route_from_har(path, url="**/*.js")
    page = context.new_page()
    context.route("http://no.playwright/", fulfill_no_playwright)
    page.goto("http://no.playwright/")
    # HAR contains a redirect for the script that should be followed automatically.
    assert page.evaluate("window.value") == "foo"
    expect(page.locator("body")).to_have_css("background-color", "rgba(0, 0, 0, 0)")


def test_HA_075_should_only_page_route_from_har_requests_matching_url_filter(
    context: BrowserContext, assetdir: Path
) -> None:
    path = assetdir / "har-fulfill.har"
    page = context.new_page()
    page.route_from_har(path, url="**/*.js")
    context.route("http://no.playwright/", fulfill_no_playwright)
    page.goto("http://no.playwright/")
    # HAR contains a redirect for the script that should be followed automatically.
    assert page.evaluate("window.value") == "foo"
    expect(page.locator("body")).to_have_css("background-color", "rgba(0, 0, 0, 0)")


def test_HA_076_should_apply_overrides_before_routing_from_har(
    context: BrowserContext, assetdir: Path
) -> None:
    # https://github.com/microsoft/playwright/issues/29190
    path = assetdir / "har-fulfill.har"
    context.route_from_har(path, url="**/*.js")
    page = context.new_page()

    def redirect_script(route: Route) -> None:
        route.fallback(url="http://no.playwright/script2.js")

    def fulfill_page(route: Route) -> None:
        route.fulfill(
            status=200,
            content_type="text/html",
            body='<script src="http://no.playwright/my-script.js"></script><div>hello</div>',
        )

    context.route("http://no.playwright/my-script.js", redirect_script)
    context.route("http://test.example/", fulfill_page)
    page.goto("http://test.example/")
    # HAR contains script2.js that sets the value.
    assert page.evaluate("window.value") == "foo"


def test_HA_077_should_support_regex_filter(
    context: BrowserContext, assetdir: Path
) -> None:
    path = assetdir / "har-fulfill.har"
    context.route_from_har(path, url=re.compile(r".*(\.js|.*\.css|no.playwright\/)$"))
    page = context.new_page()
    page.goto("http://no.playwright/")
    assert page.evaluate("window.value") == "foo"
    expect(page.locator("body")).to_have_css("background-color", "rgb(255, 0, 0)")


def test_HA_078_new_page_should_fulfill_from_har_matching_the_method_and_following_redirects(
    browser: Browser, assetdir: Path
) -> None:
    path = assetdir / "har-fulfill.har"
    page = browser.new_page()
    page.route_from_har(path)
    page.goto("http://no.playwright/")
    # HAR contains a redirect for the script that should be followed automatically.
    assert page.evaluate("window.value") == "foo"
    # HAR contains a POST for the css file that should not be used.
    expect(page.locator("body")).to_have_css("background-color", "rgb(255, 0, 0)")
    page.close()


def test_HA_079_should_change_document_url_after_redirected_navigation(
    context: BrowserContext, assetdir: Path
) -> None:
    path = assetdir / "har-redirect.har"
    context.route_from_har(path)
    page = context.new_page()
    with page.expect_navigation() as navigation_info:
        page.goto("https://theverge.com/")
    page.wait_for_url("https://www.theverge.com/")
    response = navigation_info.value
    expect(page).to_have_url("https://www.theverge.com/")
    assert must(response).request.url == "https://www.theverge.com/"
    assert page.evaluate("() => location.href") == "https://www.theverge.com/"


def test_HA_080_should_change_document_url_after_redirected_navigation_on_click(
    server: Server, context: BrowserContext, assetdir: Path
) -> None:
    path = assetdir / "har-redirect.har"
    context.route_from_har(path, url=re.compile(r".*theverge.*"))
    page = context.new_page()
    page.goto(server.EMPTY_PAGE)
    page.set_content('<a href="https://theverge.com/">click me</a>')
    with page.expect_navigation() as navigation_info:
        page.click("text=click me")
    response = navigation_info.value
    expect(page).to_have_url("https://www.theverge.com/")
    assert must(response).request.url == "https://www.theverge.com/"
    assert page.evaluate("() => location.href") == "https://www.theverge.com/"


def test_HA_081_should_go_back_to_redirected_navigation(
    context: BrowserContext, assetdir: Path, server: Server
) -> None:
    path = assetdir / "har-redirect.har"
    context.route_from_har(path, url=re.compile(r".*theverge.*"))
    page = context.new_page()
    page.goto("https://theverge.com/")
    page.goto(server.EMPTY_PAGE)
    expect(page).to_have_url(server.EMPTY_PAGE)
    response = page.go_back()
    expect(page).to_have_url("https://www.theverge.com/")
    assert must(response).request.url == "https://www.theverge.com/"
    assert page.evaluate("() => location.href") == "https://www.theverge.com/"


def test_HA_082_should_go_forward_to_redirected_navigation(
    context: BrowserContext, assetdir: Path, server: Server
) -> None:
    path = assetdir / "har-redirect.har"
    context.route_from_har(path, url=re.compile(r".*theverge.*"))
    page = context.new_page()
    page.goto(server.EMPTY_PAGE)
    expect(page).to_have_url(server.EMPTY_PAGE)
    page.goto("https://theverge.com/")
    expect(page).to_have_url("https://www.theverge.com/")
    page.go_back()
    expect(page).to_have_url(server.EMPTY_PAGE)
    response = page.go_forward()
    expect(page).to_have_url("https://www.theverge.com/")
    assert must(response).request.url == "https://www.theverge.com/"
    assert page.evaluate("() => location.href") == "https://www.theverge.com/"


def test_HA_083_should_reload_redirected_navigation(
    context: BrowserContext, assetdir: Path, server: Server
) -> None:
    path = assetdir / "har-redirect.har"
    context.route_from_har(path, url=re.compile(r".*theverge.*"))
    page = context.new_page()
    page.goto("https://theverge.com/")
    expect(page).to_have_url("https://www.theverge.com/")
    response = page.reload()
    expect(page).to_have_url("https://www.theverge.com/")
    assert must(response).request.url == "https://www.theverge.com/"
    assert page.evaluate("() => location.href") == "https://www.theverge.com/"


def test_HA_084_should_fulfill_from_har_with_content_in_a_file(
    context: BrowserContext, assetdir: Path
) -> None:
    path = assetdir / "har-sha1.har"
    context.route_from_har(path)
    page = context.new_page()
    page.goto("http://no.playwright/")
    assert page.content() == "<html><head></head><body>Hello, world</body></html>"


def test_HA_085_should_round_trip_har_zip(
    context_factory: Callable[..., BrowserContext],
    server: Server,
    tmp_path: Path,
) -> None:
    har_path = tmp_path / "har.ZIP"
    context1 = context_factory(record_har_mode="minimal", record_har_path=har_path)
    page1 = context1.new_page()
    page1.goto(server.PREFIX + "/one-style.html")
    context1.close()

    har_dir = tmp_path / "har"
    with zipfile.ZipFile(har_path) as zip_file:
        zip_file.extractall(har_dir)
    log = json.loads((har_dir / "har.har").read_text(encoding="utf-8"))["log"]
    assert isinstance(log["entries"][0]["response"]["content"]["_file"], str)

    context2 = context_factory()
    context2.route_from_har(har_path, not_found="abort")
    page2 = context2.new_page()
    page2.goto(server.PREFIX + "/one-style.html")
    assert "hello, world!" in page2.content()
    expect(page2.locator("body")).to_have_css("background-color", "rgb(255, 192, 203)")

    # Python: zipfile builds the in-memory archive instead of yazl's output stream.
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as zip_file:
        for entry in har_dir.iterdir():
            zip_file.write(
                entry, "Recording.HAR" if entry.name == "har.har" else entry.name
            )
    uppercase_har_path = tmp_path / "uppercase.har.zip"
    uppercase_har_path.write_bytes(output.getvalue())

    context2.unroute_all(behavior="wait")
    context2.route_from_har(uppercase_har_path, not_found="abort")
    page2.reload()
    assert "hello, world!" in page2.content()
    expect(page2.locator("body")).to_have_css("background-color", "rgb(255, 192, 203)")


def test_HA_114_should_reject_a_malformed_har_zip(
    context_factory: Callable[..., BrowserContext], tmp_path: Path
) -> None:
    # Python: zipfile builds the in-memory archive instead of yazl's output stream.
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as zip_file:
        zip_file.writestr("aa/x.har", b"{}")
    # yauzl reports '..' in an entry name as an 'error' event while reading entries.
    zip_data = output.getvalue().replace(b"aa/x.har", b"../x.har")
    har_path = tmp_path / "malformed.har.zip"
    har_path.write_bytes(zip_data)

    context = context_factory()
    with pytest.raises(Error) as exc_info:
        context.route_from_har(har_path)
    assert "invalid relative path: ../x.har" in exc_info.value.message


def test_HA_086_should_produce_extracted_zip(
    context_factory: Callable[..., BrowserContext],
    server: Server,
    tmp_path: Path,
) -> None:
    har_path = tmp_path / "har.har"
    context1 = context_factory(
        record_har_mode="minimal", record_har_path=har_path, record_har_content="attach"
    )
    page1 = context1.new_page()
    page1.goto(server.PREFIX + "/one-style.html")
    context1.close()

    assert har_path.exists()
    har = har_path.read_text(encoding="utf-8")
    assert "background-color" not in har

    context2 = context_factory()
    context2.route_from_har(har_path, not_found="abort")
    page2 = context2.new_page()
    page2.goto(server.PREFIX + "/one-style.html")
    assert "hello, world!" in page2.content()
    expect(page2.locator("body")).to_have_css("background-color", "rgb(255, 192, 203)")


def test_HA_087_should_round_trip_extracted_har_zip(
    context_factory: Callable[..., BrowserContext],
    server: Server,
    tmp_path: Path,
) -> None:
    har_path = tmp_path / "har.zip"
    context1 = context_factory(record_har_mode="minimal", record_har_path=har_path)
    page1 = context1.new_page()
    page1.goto(server.PREFIX + "/one-style.html")
    context1.close()

    har_dir = tmp_path / "hardir"
    with zipfile.ZipFile(har_path) as zip_file:
        zip_file.extractall(har_dir)

    context2 = context_factory()
    context2.route_from_har(har_dir / "har.har")
    page2 = context2.new_page()
    page2.goto(server.PREFIX + "/one-style.html")
    assert "hello, world!" in page2.content()
    expect(page2.locator("body")).to_have_css("background-color", "rgb(255, 192, 203)")


def test_HA_088_should_round_trip_har_with_post_data(
    context_factory: Callable[..., BrowserContext],
    server: Server,
    tmp_path: Path,
) -> None:
    server.set_route("/echo", echo_body)

    har_path = tmp_path / "har.zip"
    context1 = context_factory(record_har_mode="minimal", record_har_path=har_path)
    page1 = context1.new_page()
    page1.goto(server.EMPTY_PAGE)
    fetch_function = """async (body) => {
        const response = await fetch('/echo', { method: 'POST', body });
        return await response.text();
    }"""

    assert page1.evaluate(fetch_function, "1") == "1"
    assert page1.evaluate(fetch_function, "2") == "2"
    assert page1.evaluate(fetch_function, "3") == "3"
    context1.close()

    server.reset()
    context2 = context_factory()
    context2.route_from_har(har_path)
    page2 = context2.new_page()
    page2.goto(server.EMPTY_PAGE)
    assert page2.evaluate(fetch_function, "1") == "1"
    assert page2.evaluate(fetch_function, "2") == "2"
    assert page2.evaluate(fetch_function, "3") == "3"
    result: Any
    try:
        result = page2.evaluate(fetch_function, "4")
    except Error as error:
        result = error
    assert result


def test_HA_089_should_record_overridden_requests_to_har(
    context_factory: Callable[..., BrowserContext],
    server: Server,
    tmp_path: Path,
) -> None:
    # https://github.com/microsoft/playwright/issues/29190
    server.set_route("/echo", echo_body)

    har_path = tmp_path / "har.zip"
    context1 = context_factory(record_har_mode="minimal", record_har_path=har_path)
    page1 = context1.new_page()
    page1.goto(server.EMPTY_PAGE)
    fetch_function = """async (arg) => {
        const response = await fetch(arg.path, { method: 'POST', body: arg.body });
        return await response.text();
    }"""

    def handle(route: Route) -> None:
        route.fallback(
            url=server.PREFIX + "/echo",
            post_data=int(must(route.request.post_data)) + 10,
        )

    page1.route("**/echo_redir", handle)
    assert page1.evaluate(fetch_function, {"path": "/echo_redir", "body": "1"}) == "11"
    assert page1.evaluate(fetch_function, {"path": "/echo_redir", "body": "2"}) == "12"
    context1.close()

    server.reset()
    context2 = context_factory()
    context2.route_from_har(har_path)
    page2 = context2.new_page()
    page2.goto(server.EMPTY_PAGE)
    assert page2.evaluate(fetch_function, {"path": "/echo", "body": "11"}) == "11"
    assert page2.evaluate(fetch_function, {"path": "/echo", "body": "12"}) == "12"


def test_HA_090_should_disambiguate_by_header(
    context_factory: Callable[..., BrowserContext],
    server: Server,
    tmp_path: Path,
) -> None:
    def echo_baz(request: TestServerRequest) -> None:
        request.write((request.getHeader("baz") or "").encode())
        request.finish()

    server.set_route("/echo", echo_baz)

    har_path = tmp_path / "har.zip"
    context1 = context_factory(record_har_mode="minimal", record_har_path=har_path)
    page1 = context1.new_page()
    page1.goto(server.EMPTY_PAGE)

    fetch_function = """async (bazValue) => {
        const response = await fetch('/echo', {
            method: 'POST',
            body: '',
            headers: {
                foo: 'foo-value',
                bar: 'bar-value',
                baz: bazValue,
            }
        });
        return await response.text();
    }"""

    assert page1.evaluate(fetch_function, "baz1") == "baz1"
    assert page1.evaluate(fetch_function, "baz2") == "baz2"
    assert page1.evaluate(fetch_function, "baz3") == "baz3"
    context1.close()

    context2 = context_factory()
    context2.route_from_har(har_path)
    page2 = context2.new_page()
    page2.goto(server.EMPTY_PAGE)
    assert page2.evaluate(fetch_function, "baz1") == "baz1"
    assert page2.evaluate(fetch_function, "baz2") == "baz2"
    assert page2.evaluate(fetch_function, "baz3") == "baz3"
    assert page2.evaluate(fetch_function, "baz4") == "baz1"


def test_HA_091_should_update_har_zip_for_context(
    context_factory: Callable[..., BrowserContext],
    server: Server,
    tmp_path: Path,
) -> None:
    har_path = tmp_path / "har.zip"
    context1 = context_factory()
    context1.route_from_har(har_path, update=True)
    page1 = context1.new_page()
    page1.goto(server.PREFIX + "/one-style.html")
    context1.close()

    context2 = context_factory()
    context2.route_from_har(har_path, not_found="abort")
    page2 = context2.new_page()
    page2.goto(server.PREFIX + "/one-style.html")
    assert "hello, world!" in page2.content()
    expect(page2.locator("body")).to_have_css("background-color", "rgb(255, 192, 203)")


def test_HA_092_should_ignore_boundary_when_matching_multipart_form_data_body(
    context_factory: Callable[..., BrowserContext],
    server: Server,
    tmp_path: Path,
) -> None:
    # https://github.com/microsoft/playwright/issues/31495
    def handle_empty(request: TestServerRequest) -> None:
        request.setHeader("Content-Type", "text/html")
        request.write(
            b"""
      <form id="form" action="form.html" enctype="multipart/form-data" method="POST">
      <input id="file" type="file" multiple />
      <button type="submit">Upload</button>
      </form>"""
        )
        request.finish()

    def handle_form(request: TestServerRequest) -> None:
        request.setHeader("Content-Type", "text/html")
        request.write(b"<div>done</div>")
        request.finish()

    server.set_route("/empty.html", handle_empty)
    server.set_route("/form.html", handle_form)

    har_path = tmp_path / "har.zip"
    context1 = context_factory()
    context1.route_from_har(har_path, update=True)
    page1 = context1.new_page()
    page1.goto(server.PREFIX + "/empty.html")
    with server.expect_request("/form.html") as request_info:
        page1.locator("button").click()
        expect(page1.locator("div")).to_have_text("done")
    req = request_info.value
    assert b"---" in must(req.post_body)
    context1.close()

    context2 = context_factory()
    context2.route_from_har(har_path, not_found="abort")
    page2 = context2.new_page()
    page2.goto(server.PREFIX + "/empty.html")
    with page2.expect_request(re.compile(r".*form.html")) as request_promise:
        page2.locator("button").click()
    request = request_promise.value
    assert request.response()
    assert request.failure is None
    expect(page2.locator("div")).to_have_text("done")


def test_HA_093_should_record_single_set_cookie_headers(
    context_factory: Callable[..., BrowserContext],
    server: Server,
    tmp_path: Path,
) -> None:
    # https://github.com/microsoft/playwright/issues/31495
    def handle(request: TestServerRequest) -> None:
        request.setHeader("Content-Type", "text/html")
        request.responseHeaders.setRawHeaders("set-cookie", ["first=foo"])
        request.finish()

    server.set_route("/empty.html", handle)

    har_path = tmp_path / "har.zip"
    context1 = context_factory()
    context1.route_from_har(har_path, update=True)
    page1 = context1.new_page()
    page1.goto(server.EMPTY_PAGE)
    cookie1 = page1.evaluate("() => document.cookie")
    assert cookie1 == "first=foo"
    context1.close()

    context2 = context_factory()
    context2.route_from_har(har_path, not_found="abort")
    page2 = context2.new_page()
    page2.goto(server.EMPTY_PAGE)
    cookie2 = page2.evaluate("() => document.cookie")
    assert cookie2 == "first=foo"


def test_HA_094_should_record_multiple_set_cookie_headers(
    context_factory: Callable[..., BrowserContext],
    server: Server,
    tmp_path: Path,
) -> None:
    # https://github.com/microsoft/playwright/issues/31495
    def handle(request: TestServerRequest) -> None:
        request.setHeader("Content-Type", "text/html")
        request.responseHeaders.setRawHeaders("set-cookie", ["first=foo", "second=bar"])
        request.finish()

    server.set_route("/empty.html", handle)

    har_path = tmp_path / "har.zip"
    context1 = context_factory()
    context1.route_from_har(har_path, update=True)
    page1 = context1.new_page()
    page1.goto(server.EMPTY_PAGE)
    cookie1 = page1.evaluate("() => document.cookie")
    assert "; ".join(sorted(cookie1.split("; "))) == "first=foo; second=bar"
    context1.close()

    context2 = context_factory()
    context2.route_from_har(har_path, not_found="abort")
    page2 = context2.new_page()
    page2.goto(server.EMPTY_PAGE)
    cookie2 = page2.evaluate("() => document.cookie")
    assert "; ".join(sorted(cookie2.split("; "))) == "first=foo; second=bar"


def test_HA_095_should_update_har_zip_for_page(
    context_factory: Callable[..., BrowserContext],
    server: Server,
    tmp_path: Path,
) -> None:
    har_path = tmp_path / "har.zip"
    context1 = context_factory()
    page1 = context1.new_page()
    page1.route_from_har(har_path, update=True)
    page1.goto(server.PREFIX + "/one-style.html")
    context1.close()

    context2 = context_factory()
    page2 = context2.new_page()
    page2.route_from_har(har_path, not_found="abort")
    page2.goto(server.PREFIX + "/one-style.html")
    assert "hello, world!" in page2.content()
    expect(page2.locator("body")).to_have_css("background-color", "rgb(255, 192, 203)")


def test_HA_118_should_only_update_har_for_requests_reaching_the_page_route(
    context_factory: Callable[..., BrowserContext],
    server: Server,
    tmp_path: Path,
) -> None:
    har_path = tmp_path / "test.har"
    context = context_factory()
    page = context.new_page()
    page.goto(server.EMPTY_PAGE)
    page.route_from_har(har_path, url="**/api/**", update=True, update_content="embed")
    server.set_route("/api/recorded", lambda r: (r.write(b"recorded"), r.finish()))

    def handler(route: Route) -> None:
        if route.request.url.endswith("/mocked"):
            return route.fulfill(body="mocked")
        return route.fallback()

    page.route("**/api/**", handler)
    assert page.evaluate("() => fetch('/api/mocked').then(r => r.text())") == "mocked"
    assert (
        page.evaluate("() => fetch('/api/recorded').then(r => r.text())") == "recorded"
    )
    context.close()
    log = json.loads(har_path.read_text(encoding="utf-8"))["log"]
    assert [entry["request"]["url"] for entry in log["entries"]] == [
        server.PREFIX + "/api/recorded"
    ]


def test_HA_119_should_update_and_replay_a_mock_after_the_har_route(
    context_factory: Callable[..., BrowserContext],
    server: Server,
    tmp_path: Path,
) -> None:
    har_path = tmp_path / "test.har"
    context1 = context_factory()
    page1 = context1.new_page()
    page1.route(
        "**/api/mocked",
        lambda route: route.fulfill(body="mocked", content_type="text/plain"),
    )
    page1.route_from_har(har_path, url="**/api/**", update=True, update_content="embed")
    page1.goto(server.EMPTY_PAGE)
    assert page1.evaluate("() => fetch('/api/mocked').then(r => r.text())") == "mocked"
    context1.close()
    log = json.loads(har_path.read_text(encoding="utf-8"))["log"]
    assert [entry["response"]["content"]["text"] for entry in log["entries"]] == [
        "mocked"
    ]

    context2 = context_factory()
    page2 = context2.new_page()
    page2.route_from_har(har_path, url="**/api/**")
    page2.goto(server.EMPTY_PAGE)
    assert page2.evaluate("() => fetch('/api/mocked').then(r => r.text())") == "mocked"


def test_HA_120_should_update_and_replay_har_with_fallback_url_and_header_overrides(
    context_factory: Callable[..., BrowserContext],
    server: Server,
    tmp_path: Path,
) -> None:
    server.set_route(
        "/api/echo",
        lambda r: (r.write(must(r.getHeader("x-value")).encode()), r.finish()),
    )
    har_path = tmp_path / "test.har"
    for update in [True, False]:
        context = context_factory()
        page = context.new_page()
        page.route_from_har(
            har_path, url="**/api/**", update=update, update_content="embed"
        )
        page.route(
            "**/original/*",
            lambda route: route.fallback(
                url=server.PREFIX + "/api/echo",
                headers={
                    **route.request.headers,
                    "x-value": route.request.url.split("/")[-1],
                },
            ),
        )
        page.goto(server.EMPTY_PAGE)
        assert (
            page.evaluate("() => fetch('/original/first').then(r => r.text())")
            == "first"
        )
        assert (
            page.evaluate("() => fetch('/original/second').then(r => r.text())")
            == "second"
        )
        context.close()
        server.set_route("/api/echo", lambda r: (r.write(b"not from HAR"), r.finish()))


def test_HA_121_should_update_and_replay_har_redirect_chains(
    context_factory: Callable[..., BrowserContext],
    server: Server,
    tmp_path: Path,
) -> None:
    server.set_redirect("/api/redirect", "/api/target")
    server.set_route("/api/target", lambda r: (r.write(b"redirected"), r.finish()))
    har_path = tmp_path / "test.har"
    context1 = context_factory()
    page1 = context1.new_page()
    page1.route_from_har(har_path, url="**/api/**", update=True, update_content="embed")
    page1.goto(server.EMPTY_PAGE)
    assert (
        page1.evaluate("() => fetch('/api/redirect').then(r => r.text())")
        == "redirected"
    )
    context1.close()
    log = json.loads(har_path.read_text(encoding="utf-8"))["log"]
    assert [entry["request"]["url"] for entry in log["entries"]] == [
        server.PREFIX + "/api/redirect",
        server.PREFIX + "/api/target",
    ]
    server.reset()
    context2 = context_factory()
    page2 = context2.new_page()
    page2.route_from_har(har_path, url="**/api/**")
    page2.goto(server.EMPTY_PAGE)
    assert (
        page2.evaluate("() => fetch('/api/redirect').then(r => r.text())")
        == "redirected"
    )


def test_HA_122_should_only_update_context_har_for_requests_falling_back_from_page_routes(
    context_factory: Callable[..., BrowserContext],
    server: Server,
    tmp_path: Path,
) -> None:
    har_path = tmp_path / "test.har"
    context = context_factory()
    context.route_from_har(
        har_path, url="**/api/**", update=True, update_content="embed"
    )
    page = context.new_page()
    page.route("**/api/mocked", lambda route: route.fulfill(body="mocked"))
    server.set_route("/api/recorded", lambda r: (r.write(b"recorded"), r.finish()))
    page.goto(server.EMPTY_PAGE)
    assert page.evaluate("() => fetch('/api/mocked').then(r => r.text())") == "mocked"
    assert (
        page.evaluate("() => fetch('/api/recorded').then(r => r.text())") == "recorded"
    )
    context.close()
    log = json.loads(har_path.read_text(encoding="utf-8"))["log"]
    assert [entry["request"]["url"] for entry in log["entries"]] == [
        server.PREFIX + "/api/recorded"
    ]


def test_HA_123_should_not_attach_request_bodies_for_requests_bypassing_the_har_route(
    context_factory: Callable[..., BrowserContext],
    server: Server,
    tmp_path: Path,
) -> None:
    har_path = tmp_path / "har" / "test.har"
    context = context_factory()
    page = context.new_page()
    page.goto(server.EMPTY_PAGE)
    page.route_from_har(har_path, url="**/api/**", update=True, update_content="attach")
    page.route("**/api/mocked", lambda route: route.fulfill(body="mocked"))
    server.set_route("/api/recorded", lambda r: (r.write(b"recorded"), r.finish()))
    page.evaluate(
        "() => fetch('/api/mocked', { method: 'POST', body: 'unrecorded body' }).then(r => r.text())"
    )
    page.evaluate(
        "() => fetch('/api/recorded', { method: 'POST', body: 'recorded body' }).then(r => r.text())"
    )
    context.close()
    log = json.loads(har_path.read_text(encoding="utf-8"))["log"]
    assert len(log["entries"]) == 1
    assert sorted(p.name for p in har_path.parent.iterdir()) == sorted(
        [
            "test.har",
            log["entries"][0]["request"]["postData"]["_file"],
            log["entries"][0]["response"]["content"]["_file"],
        ]
    )


def test_HA_096_should_update_har_zip_for_page_with_different_options(
    context_factory: Callable[..., BrowserContext],
    server: Server,
    tmp_path: Path,
) -> None:
    har_path = tmp_path / "har.zip"
    context1 = context_factory()
    page1 = context1.new_page()
    page1.route_from_har(
        har_path, update=True, update_content="embed", update_mode="full"
    )
    page1.goto(server.PREFIX + "/one-style.html")
    context1.close()

    context2 = context_factory()
    page2 = context2.new_page()
    page2.route_from_har(har_path, not_found="abort")
    page2.goto(server.PREFIX + "/one-style.html")
    assert "hello, world!" in page2.content()
    expect(page2.locator("body")).to_have_css("background-color", "rgb(255, 192, 203)")


def test_HA_097_should_update_extracted_har_zip_for_page(
    context_factory: Callable[..., BrowserContext],
    server: Server,
    tmp_path: Path,
) -> None:
    har_path = tmp_path / "har.har"
    context1 = context_factory()
    page1 = context1.new_page()
    page1.route_from_har(har_path, update=True)
    page1.goto(server.PREFIX + "/one-style.html")
    context1.close()

    context2 = context_factory()
    page2 = context2.new_page()
    page2.route_from_har(har_path, not_found="abort")
    page2.goto(server.PREFIX + "/one-style.html")
    assert "hello, world!" in page2.content()
    expect(page2.locator("body")).to_have_css("background-color", "rgb(255, 192, 203)")


def test_HA_098_page_unroute_all_should_stop_page_route_from_har(
    context_factory: Callable[..., BrowserContext],
    server: Server,
    assetdir: Path,
) -> None:
    har_path = assetdir / "har-fulfill.har"
    context1 = context_factory()
    page1 = context1.new_page()
    # The har file contains requests for another domain, so the router
    # is expected to abort all requests.
    page1.route_from_har(har_path, not_found="abort")
    with pytest.raises(Error):
        page1.goto(server.EMPTY_PAGE)
    page1.unroute_all(behavior="wait")
    response = page1.goto(server.EMPTY_PAGE)
    assert must(response).ok


def test_HA_099_context_unroute_all_should_stop_context_route_from_har(
    context_factory: Callable[..., BrowserContext],
    server: Server,
    assetdir: Path,
) -> None:
    har_path = assetdir / "har-fulfill.har"
    context1 = context_factory()
    page1 = context1.new_page()
    # The har file contains requests for another domain, so the router
    # is expected to abort all requests.
    context1.route_from_har(har_path, not_found="abort")
    with pytest.raises(Error):
        page1.goto(server.EMPTY_PAGE)
    context1.unroute_all(behavior="wait")
    response = page1.goto(server.EMPTY_PAGE)
    assert must(response).ok


def test_HA_100_should_ignore_aborted_requests(
    context_factory: Callable[..., BrowserContext],
    server: Server,
    tmp_path: Path,
) -> None:
    # https://github.com/microsoft/playwright/issues/29311
    path = tmp_path / "test.har"
    server.set_route("/x", lambda request: request.loseConnection())
    context1 = context_factory()
    context1.route_from_har(path, update=True)
    page1 = context1.new_page()
    page1.goto(server.EMPTY_PAGE)
    with server.expect_request("/x") as request_info:
        req = page1.evaluate(
            "url => fetch(url).catch(e => 'cancelled')", server.PREFIX + "/x"
        )
    assert request_info.value
    assert req == "cancelled"
    context1.close()

    server.reset()

    def handle(request: TestServerRequest) -> None:
        request.setResponseCode(200)
        request.setHeader("Content-Type", "text/plain")
        request.write(b"test")
        request.finish()

    server.set_route("/x", handle)
    context2 = context_factory()
    context2.route_from_har(path)
    page2 = context2.new_page()
    page2.goto(server.EMPTY_PAGE)
    # Start the fetch, wait for 1s, then check whether the fetch has settled: this
    # races the fetch against the timeout, like Promise.race() upstream.
    eval_promise = page2.evaluate_handle(
        "url => ({ promise: fetch(url).catch(e => 'cancelled') })",
        server.PREFIX + "/x",
    )
    page2.wait_for_timeout(1000)
    result = eval_promise.evaluate(
        "holder => Promise.race([holder.promise, 'timeout'])"
    )
    assert result == "timeout"
