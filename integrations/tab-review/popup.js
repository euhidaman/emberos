"use strict";

const api = typeof browser === "undefined" ? chrome : browser;
const scope = {currentWindow: true, windowType: "normal"};
const permission = {permissions: ["tabs"]};
const element = (id) => document.getElementById(id);
const scan = element("scan");
const status = element("status");
const summary = element("summary");
const choose = element("choose");
const choices = element("choices");
const preview = element("preview");
const confirm = element("confirm");
const targets = element("targets");
const back = element("back");
const close = element("close");

let review;
let selection = [];
const checked = new Set();

function tabCount(count) {
    return `${count} ${count === 1 ? "tab" : "tabs"}`;
}

function tabDetails(tab) {
    const detail = document.createElement("span");
    const title = document.createElement("bdi");
    const meta = document.createElement("span");
    const days = Math.floor((review.readAt - tab.lastAccessed) / TabReview.day);
    title.className = "title";
    title.textContent = tab.title;
    meta.className = "meta";
    meta.textContent = `Tab ${tab.index + 1} · Last used ${days} ${days === 1 ? "day" : "days"} ago`;
    detail.append(title, meta);
    return detail;
}

function clearReview() {
    review = undefined;
    selection = [];
    checked.clear();
    choices.replaceChildren();
    targets.replaceChildren();
    preview.disabled = true;
    choose.hidden = true;
    confirm.hidden = true;
    summary.hidden = false;
}

scan.addEventListener("click", async () => {
    if (scan.disabled || !confirm.hidden) return;
    clearReview();
    scan.disabled = true;
    status.textContent = "";
    try {
        if (!await api.permissions.request(permission)) {
            status.textContent = "Tab access is off. Allow access to review tabs.";
            return;
        }

        const tabs = await api.tabs.query(scope);
        review = TabReview.inspect(tabs, Date.now());
        for (const tab of review.tabs) {
            const item = document.createElement("li");
            const label = document.createElement("label");
            const box = document.createElement("input");
            box.type = "checkbox";
            box.autocomplete = "off";
            box.checked = false;
            box.addEventListener("change", () => {
                if (box.checked) checked.add(tab.id);
                else checked.delete(tab.id);
                preview.disabled = checked.size === 0;
            });
            label.append(box, tabDetails(tab));
            item.append(label);
            choices.append(item);
        }

        let message = `${tabCount(review.count)} in this window. `;
        message += review.tabs.length ? `${tabCount(review.tabs.length)} available for review.` :
            "No tabs qualify for review.";
        if (review.unknownAge) {
            message += ` The browser gave no valid last use time for ${tabCount(review.unknownAge)}.`;
        }
        status.textContent = message;
        scan.textContent = "Refresh tab list";
        if (review.tabs.length) {
            choose.hidden = false;
            element("choose-heading").focus();
        }
    } catch {
        clearReview();
        status.textContent = "The browser could not provide the tab list. Review tabs again.";
    } finally {
        scan.disabled = false;
        if (choose.hidden) scan.focus();
    }
});

preview.addEventListener("click", () => {
    if (!review || choose.hidden || checked.size === 0) return;
    selection = review.tabs.filter((tab) => checked.has(tab.id));
    for (const tab of selection) {
        const item = document.createElement("li");
        const detail = tabDetails(tab);
        detail.className = "detail";
        item.append(detail);
        targets.append(item);
    }
    close.textContent = `Close ${tabCount(selection.length)}`;
    summary.hidden = true;
    choose.hidden = true;
    confirm.hidden = false;
    element("confirm-heading").focus();
});

back.addEventListener("click", () => {
    if (confirm.hidden || back.disabled) return;
    selection = [];
    targets.replaceChildren();
    confirm.hidden = true;
    summary.hidden = false;
    choose.hidden = false;
    preview.focus();
});

close.addEventListener("click", async () => {
    if (confirm.hidden || close.disabled || !review || selection.length === 0) return;
    close.disabled = true;
    back.disabled = true;
    let message = "Tab access is off. Review tabs again.";
    try {
        if (await api.permissions.contains(permission)) {
            message = "The browser could not check the tabs. Review tabs again.";
            const current = await api.tabs.query(scope);
            const ids = TabReview.approvedIds(selection, current, review.readAt, Date.now());
            message = "The tabs changed or the review expired. Review tabs again.";
            if (ids) {
                message = "The browser could not confirm closure. Check your tabs before you try again.";
                await api.tabs.remove(ids);
                message = `Closed ${tabCount(ids.length)}.`;
            }
        }
    } catch {
        // Keep the message for the step that failed.
    } finally {
        clearReview();
        status.textContent = message;
        close.disabled = false;
        back.disabled = false;
        scan.focus();
    }
});
