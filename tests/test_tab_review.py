"""Test the local extension without a browser or browser data."""
from html.parser import HTMLParser
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


EXTENSION = Path(__file__).resolve().parents[1] / "integrations" / "tab-review"


class PopupResources(HTMLParser):
    def __init__(self):
        super().__init__()
        self.resources = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "script":
            self.resources.append(attrs["src"])
        if tag == "link":
            self.resources.append(attrs["href"])


def javascript_checks():
    logic = (EXTENSION / "review.js").read_text(encoding="utf-8")
    popup = (EXTENSION / "popup.js").read_text(encoding="utf-8")
    return logic + "\nfunction mount(document, browser) {\n" + popup + "\n}\n" + r"""
function equal(actual, expected, name) {
    if (JSON.stringify(actual) !== JSON.stringify(expected)) throw new Error(name);
}

const now = 1760000000000;
const day = TabReview.day;
const tab = (id, patch = {}) => ({
    id, index: id - 1, windowId: 4, title: `Page ${id}`, url: `about:blank#${id}`,
    active: false, pinned: false, audible: false, incognito: false,
    status: "complete", lastAccessed: now - day, ...patch
});
const first = tab(1);
const second = tab(2, {lastAccessed: now - 2 * day});

function checkLogic() {
    const review = TabReview.inspect([
        first, second, tab(3, {pinned: true}), tab(4, {audible: true}),
        tab(5, {active: true}), tab(6, {incognito: true}),
        tab(7, {lastAccessed: now - day + 1}), tab(8, {lastAccessed: undefined}),
        tab(9, {lastAccessed: now + 1}), tab(10, {audible: undefined}),
        tab(11, {lastAccessed: 0}), tab(12, {incognito: undefined})
    ], now);
    equal(review.count, 10, "Count regular tabs");
    equal(review.unknownAge, 3, "Count unknown ages");
    equal(review.tabs.map((item) => item.id), [2, 1], "Sort by last use time");
    const validate = (selected, current, time = now) =>
        TabReview.approvedIds(selected, current, review.readAt, time);
    equal(validate([review.tabs[1]], [first, second]), [1], "Use only selected IDs");
    equal(validate([], [first]), null, "Require selection");
    equal(validate(review.tabs, [first]), null, "Reject missing tab");
    equal(validate(review.tabs, [first, second, first]), null, "Reject duplicate tab ID");
    equal(validate([review.tabs[0], review.tabs[0]], [second]), null, "Reject duplicate selection");
    for (const change of [
        {id: 5}, {windowId: 3}, {index: 5}, {title: "New title"}, {url: "about:blank#new"},
        {lastAccessed: now - day - 1}, {lastAccessed: now}, {lastAccessed: undefined},
        {active: true}, {pinned: true}, {audible: true}, {incognito: true}, {active: undefined},
        {status: "loading"}, {pendingUrl: "about:blank#pending"}, {url: undefined}
    ]) {
        equal(validate(review.tabs, [tab(1, change), second]), null, "Reject changed tab");
    }
    equal(validate(review.tabs, [first, second], now + 300000), null, "Reject expired review");
    equal(validate(review.tabs, [first, second], now - 1), null, "Reject clock reversal");
}

function mockPopup() {
    function node() {
        return {
            children: [], events: {},
            append(...children) { this.children.push(...children); },
            replaceChildren() { this.children = []; },
            addEventListener(name, callback) { this.events[name] = callback; },
            focus() {}
        };
    }
    const nodes = new Map();
    const get = (id) => {
        if (!nodes.has(id)) nodes.set(id, node());
        return nodes.get(id);
    };
    const document = {getElementById: get, createElement: node};
    get("choose").hidden = get("confirm").hidden = get("preview").disabled = true;
    const state = {tabs: [first, second], grant: true, reads: 0, removed: []};
    mount(document, {
        permissions: {request: () => state.grant, contains: () => state.grant},
        tabs: {
            query(scope) {
                equal(scope, {currentWindow: true, windowType: "normal"}, "Use current window");
                state.reads++;
                return state.tabs;
            },
            remove(ids) {
                state.removed.push(ids);
                if (state.removeError) throw new Error("Browser error");
            }
        }
    });
    return {get, state};
}

async function checkPopup() {
    const {get, state} = mockPopup();
    const click = (id) => get(id).events.click();
    const pick = () => {
        const box = get("choices").children[0].children[0].children[0];
        equal(box.checked, false, "Leave checkbox unchecked");
        box.checked = true;
        box.events.change();
    };
    equal(state.reads, 0, "Wait for user consent");
    state.grant = false;
    await click("scan");
    equal(state.reads, 0, "Respect denied access");
    state.grant = true;
    state.tabs = [tab(1, {lastAccessed: undefined})];
    await click("scan");
    equal(get("choose").hidden, true, "Protect tabs with unknown age");
    equal(get("status").textContent.startsWith("1 tab in this window."), true, "Show real count");

    state.tabs = [first, second];
    await click("scan");
    await click("preview");
    equal(get("confirm").hidden, true, "Block empty final review");
    pick();
    await click("preview");
    equal(get("targets").children.length, 1, "Show exact selection");
    await click("back");
    await click("close");
    equal(state.removed, [], "Back cancels final approval");
    await click("preview");
    state.tabs = [first, tab(2, {audible: true})];
    await click("close");
    equal(state.removed, [], "Stop after a protective state change");

    state.tabs = [first, second];
    await click("scan");
    pick();
    await click("preview");
    state.grant = false;
    await click("close");
    equal(state.removed, [], "Stop if the user revokes access");

    state.grant = true;
    state.tabs = [first, second];
    await click("scan");
    pick();
    await click("preview");
    const reads = state.reads;
    await click("close");
    await click("close");
    equal(state.reads, reads + 1, "Recheck before closure");
    equal(state.removed, [[2]], "Close only the selected tab once");

    await click("scan");
    pick();
    await click("preview");
    state.removeError = true;
    await click("close");
    equal(get("status").textContent.includes("could not confirm"), true, "Show closure error");
    await click("close");
    equal(state.removed, [[2], [2]], "Require a new review after a closure error");
}

Date.now = () => now;
checkLogic();
return checkPopup();
"""


class TabReviewTests(unittest.TestCase):
    def test_manifest_and_popup_use_only_local_resources(self):
        manifest = json.loads((EXTENSION / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(set(manifest), {
            "manifest_version", "name", "version", "description", "incognito",
            "optional_permissions", "action", "content_security_policy",
        })
        self.assertEqual(manifest["manifest_version"], 3)
        self.assertEqual(manifest["incognito"], "not_allowed")
        self.assertEqual(manifest["optional_permissions"], ["tabs"])
        self.assertIn("connect-src 'none'", manifest["content_security_policy"]["extension_pages"])
        popup = PopupResources()
        popup.feed((EXTENSION / manifest["action"]["default_popup"]).read_text(encoding="utf-8"))
        self.assertEqual(popup.resources, ["popup.css", "review.js", "popup.js"])
        for name in popup.resources:
            self.assertTrue((EXTENSION / name).is_file())

    @unittest.skipUnless(shutil.which("node"), "Node.js is unavailable")
    def test_review_and_popup_with_mock_tabs(self):
        script = "(async () => {\n" + javascript_checks() + "\n})().catch(error => {\n"
        script += "console.error(error); process.exitCode = 1;\n});\n"
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run(
                ["node", "-"], input=script, cwd=directory, text=True,
                capture_output=True, timeout=10,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
