---
name: playwright-release-draft
description: Prepare the draft GitHub release of v1.xx.0 of Playwright Python on a release branch that exists. Translates the release notes of v1.xx.0 of microsoft/playwright, from a draft or a published release, to Python, keeps only the features that the Python package of the branch has, and saves the result as a draft release, in place of an old draft. For v1.xx.1 and later, use playwright-patch-release. Never publishes the release.
---

# Preparing the release draft of Playwright Python

In this skill, `release-1.xx` is the release branch (for example `release-1.66`), and
`v1.xx.0` is the release: its tag here, and the tag of the release of
`microsoft/playwright` that it follows. The upstream notes are the release notes of
`v1.xx.0` of `microsoft/playwright`. `.upstream/` is the checkout of
`microsoft/playwright` at the commit in `DRIVER_VERSION`
(`python scripts/upstream.py checkout`). Only read from it: do not commit or switch
branches there.

The result is a draft release `v1.xx.0` on `release-1.xx`. Its notes are the upstream
notes in Python: with the Python API and Python samples, without what Python does not
have, and without what the package of the branch does not have.

This skill only writes the draft: it makes no commit and opens no pull request. The
`playwright-release` skill has the other steps of a release: the bugs, the roll and the
release branch. For `v1.xx.1` and later, use the `playwright-patch-release` skill.

Remotes: find the remote for `microsoft/playwright-python` with `git remote -v`. The
commands below call it `upstream`. In a clone of `microsoft/playwright-python`, it
is `origin`.

Never publish the release: see step 6.

## 1. The branch

Fetch the branch and the tags, and move to the tip of the branch:

```sh
git fetch upstream release-1.xx --tags
git tag --list 'v1.xx.*'          # must print nothing
git checkout --detach FETCH_HEAD && python scripts/upstream.py checkout
```

A `v1.xx.*` tag exists: `v1.xx.0` is released. Stop and say so.

The driver of the branch must be the driver of the release: a commit of `release-1.xx`
of `microsoft/playwright`, with the version `1.xx.y` of `playwright-core`:

```sh
git -C .upstream fetch origin release-1.xx
git -C .upstream merge-base --is-ancestor "$(cat DRIVER_VERSION)" FETCH_HEAD && echo "on release-1.xx"
git -C .upstream show "$(cat DRIVER_VERSION)":packages/playwright-core/package.json | grep '"version"'
```

When it is not, for example when the version is `1.xx.0-next`, the branch is not ready:
it needs a roll to `release-1.xx` first (the `playwright-roll` skill, or the
`Bidaily: roll Playwright PR` workflow with `release-1.xx` as its `branch` input). Stop
and say so. Do not write notes for a driver that is not the release.

## 2. The upstream notes

The upstream notes are the source: they are the list of what the release advertises.
Save them to a file.

**As the Playwright bot**, on CI. The task has the notes, after the line
`Upstream release notes:`. In `$CONTEXT_FILE`, each line of them starts with `> `:
remove it. Do not look for the release on GitHub: a draft release is not public.

**As a person at a computer**, with `gh` logged in:

```sh
gh release view v1.xx.0 --repo microsoft/playwright --json body --jq .body > <upstream-notes-file>
```

`gh` finds a draft only for an account that can push to `microsoft/playwright`. When
there is no release `v1.xx.0`, stop and say so: the `minor` run of
`.github/workflows/publish_manual.yml` of `microsoft/playwright` saves the draft.

## 3. Translate the notes

The items of the upstream notes are each highlight (a `##` section with an emoji in its
title), and each bullet of `## New APIs`, `## Breaking Changes ⚠️` and
`## Announcements`. For each item, decide if it is for Python:

- Python does not have the test runner (`@playwright/test`, `test.*`, the config,
  fixtures, projects, reporters, the options of `npx playwright test`), UI mode, the
  HTML report, component testing, the VS Code extension, TypeScript-only features and
  the `devices` descriptors. Remove these.
- For an API, `langs` in `.upstream/docs/src/api/` decides, and nothing else. No `langs`
  means every language. Options that methods share are in `params.md`. Do not judge by
  the name of an API: in 1.66, the option `locateOnlyVisible` of `browser.newContext()`
  is `langs: js`, although it is not an API of the test runner.
- An item can be for Python in part. A highlight that shows a library feature through
  `playwright.config.ts` stays: show the API call. A bullet that names three APIs keeps
  the APIs that Python has.

`docs/src/release-notes-python.md` on `release-1.xx` of `microsoft/playwright` has the
same release for Python, in docs markdown. It is the text that playwright.dev shows:

```sh
git -C .upstream fetch origin release-1.xx
git -C .upstream show FETCH_HEAD:docs/src/release-notes-python.md \
  | awk '/^## Version /{p = ($0 == "## Version 1.xx")} p'
```

Use it as a help, not as the source:

- Take the Python sample and the Python text of an item from it.
- It can have an item that the upstream notes do not have: a change that only the
  Python port has. Keep the item, in the section where it is.
- It can miss an item that is for Python, or it can have no `## Version 1.xx` section.
  Then translate the item from the upstream notes yourself, and say so in the summary:
  playwright.dev misses it too.

Write the notes to a file, in GitHub markdown:

- Keep the structure and the order of the upstream notes: the highlights, then
  `## New APIs` with its `###` groups, `## Breaking Changes ⚠️`, `## Announcements` and
  `## Browser Versions`. Leave out a group or a section that has no item left.
- No title line, no version, no date: GitHub shows them. The notes of
  [v1.65.0](https://github.com/microsoft/playwright-python/releases/tag/v1.65.0) show
  the shape.
- Links: `https://playwright.dev/docs/<path>` becomes
  `https://playwright.dev/python/docs/<path>`, with the same path and anchor. The anchor
  has the names of the docs, not the Python names.
- Link text has the Python names: `browser_type.connect_over_cdp()`, `locator.first`
  for a member that `_generated.py` declares with `@property`, `page.on("dialog")`,
  `expect(locator).to_be_visible()`, and `` `launch_options` `` for an option.
- Samples are in Python, with the sync API, in a `python` block:
  `page.screencast.start(path="video.mp4")`.
- The text has the Python names and values too: `launch_options`, `True`, `None`,
  "list", "dict". A name that is not of the Playwright API stays: a query parameter of a
  URL, an HTML attribute, JavaScript that runs in the page.
- Commands: `playwright install chrome`, not `npx playwright install chrome`.

The `playwright-release-notes` skill of `microsoft/playwright`
(`.upstream/.claude/skills/playwright-release-notes/SKILL.md`) has all the rules: the
Python code style in its step 2, and the links of each kind of member in its step 3.
Step 3 also tells how to convert the docs markdown of `release-notes-python.md`: its
link macros and its headings.

`## Browser Versions` has the three browsers with the versions of `README.md` of the
branch. A roll generates them from the driver, so they are the browsers that the
package installs:

```sh
grep 'GEN:.*-version' README.md
```

The names are `Chromium`, `Mozilla Firefox` and `WebKit`. When the upstream notes have
another version, `README.md` wins: say so in the summary. Keep the lines of the stable
channels as they are in the upstream notes.

## 4. Check that the port has each item

The notes must not advertise what the package of the branch does not have. Build and
install the package of the branch as `AGENTS.md` says, with Chromium. Then check each
item of your notes, also an item that comes from `release-notes-python.md`.

**An API**: a method, a property, an event or an option. Both generated APIs must have
it under its Python name: the method or the property is a member of the class, the
option is a parameter of the method, and the event is an overload of `on` of the class.

```sh
python - <<'EOF'
import inspect
from playwright.async_api import _generated as async_api
from playwright.sync_api import _generated as sync_api
for api in (sync_api, async_api):
    print("launch_options" in inspect.signature(api.BrowserType.connect).parameters)
    print(isinstance(inspect.getattr_static(api.Locator, "first"), property))
EOF
grep -n 'Literal\["dialog"\]' playwright/sync_api/_generated.py playwright/async_api/_generated.py
```

**A sample**: run it. Put it in a script with what it needs: `sync_playwright()`, a
Chromium browser, a page with content. It must run without an error and do what the
text says: after the MP4 sample, `video.mp4` is an MP4 file. When a sample needs what
the runner does not have, such as the Playwright Extension in Chrome, check each call
of the sample as an API, and mark the item as not run.

**A behavior** that has no new API, such as most breaking changes: show it with a short
script that does what the item says. Or run the ported test of the upstream change:
find the test in `.upstream/tests/`, and its port in `tests/async/` or `tests/sync/` by
its title in snake_case. A port with `xfail(reason="python: ...")` is a known bug of
the client: the port does not have the item. When the behavior cannot show on the
runner, such as an install on Linux arm64, the code of `.upstream/` is the evidence:
mark the item as not run.

When the port does not have an item that is for Python, remove the item from the notes.
This is a gap of the port. Do not fix it in this task. Put it first in the summary,
with the check that failed: a maintainer decides to fix the port and to prepare the
draft again, or to release without the item.

## 5. Check the notes

- Each item of the upstream notes is in your notes, or in your list of the items that
  you left out, with the reason: not for Python, with the rule of step 3, or a gap of
  the port.
- Each item of your notes passed step 4, or is in your list of the items that you did
  not run.
- Each link opens: do the link check of step 3 of the `playwright-release-notes` skill.
  While the upstream release is a draft, playwright.dev can be without the docs of 1.xx:
  the anchor of a new API is then missing there. Check that
  `.upstream/docs/src/api/` declares that member for Python, and list the link in the
  summary.
- The browser versions are the versions of `README.md` of the branch.
- Nothing of Node.js is left. Run the two scans of that step 3, for every language and
  for Python, and this one. They print nothing:

  ```sh
  grep -nE 'playwright\.dev/docs/|```(js|ts|javascript|typescript)|npx |@playwright/test|\bawait\b' <notes-file>
  ```

## 6. The draft release

Save the notes as a draft release with the tag `v1.xx.0`, the title `v1.xx.0` and the
target `release-1.xx`. A draft of `v1.xx.0` from an earlier run has old notes: the new
draft replaces it. Never delete or change a published release.

**As the Playwright bot**, on CI. You have no token and no `gh`: you cannot save the
release yourself. Leave one `release` call in `calls.json`, and the Post step of the
bot saves the draft:

```json
{ "call": "release", "repo": "microsoft/playwright-python", "tag": "v1.xx.0", "target": "release-1.xx", "bodyFile": "release-notes.md" }
```

The call deletes the old draft of `v1.xx.0` and saves the new one. It fails when the
tag exists or when the release is published. The notes have no footer. The lists of
steps 4 and 5 go into the summary, not into the notes.

**As a person at a computer**, with `gh` logged in. First check that the old release
is a draft:

```sh
gh release view v1.xx.0 --repo microsoft/playwright-python --json isDraft --jq .isDraft
gh release delete v1.xx.0 --repo microsoft/playwright-python --yes    # only when the line above prints true
gh release create v1.xx.0 --repo microsoft/playwright-python --draft \
  --target release-1.xx --title v1.xx.0 --notes-file <notes-file>
gh release list --repo microsoft/playwright-python --limit 3          # v1.xx.0 shows as Draft
```

Give the user the URL of the draft and the three lists: the gaps of the port, the
items that you left out with the reason for each, and the items that you did not run.
Your work ends here. Do not publish the release: never run `gh release create` without
`--draft`, and never run `gh release edit --draft=false`. Publishing creates the tag
and starts `.github/workflows/publish.yml`, which builds the wheels and uploads them to
PyPI after a reviewer approves the `pypi` environment. Never run that workflow, and
never approve the environment.
