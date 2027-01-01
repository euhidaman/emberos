"use strict";

const TabReview = (function () {
    const day = 24 * 60 * 60 * 1000;
    const reviewLimit = 5 * 60 * 1000;

    function knownAge(tab, now) {
        return Number.isSafeInteger(tab.lastAccessed) &&
            tab.lastAccessed > 0 && tab.lastAccessed <= now;
    }

    function candidate(tab, now) {
        return tab.incognito === false && tab.active === false &&
            tab.pinned === false && tab.audible === false &&
            knownAge(tab, now) && now - tab.lastAccessed >= day &&
            Number.isSafeInteger(tab.id) && tab.id >= 0 &&
            Number.isSafeInteger(tab.windowId) && tab.windowId >= 0 &&
            Number.isSafeInteger(tab.index) && tab.index >= 0 &&
            tab.status === "complete" && tab.pendingUrl === undefined &&
            typeof tab.url === "string" && tab.url.length > 0 &&
            typeof tab.title === "string" && tab.title.trim().length > 0;
    }

    function inspect(tabs, now) {
        const regular = tabs.filter(function (tab) { return tab.incognito === false; });
        const candidates = regular.filter(function (tab) { return candidate(tab, now); });
        return {
            count: regular.length,
            unknownAge: regular.filter(function (tab) { return !knownAge(tab, now); }).length,
            readAt: now,
            tabs: candidates.map(function (tab) {
                return {
                    id: tab.id,
                    windowId: tab.windowId,
                    index: tab.index,
                    lastAccessed: tab.lastAccessed,
                    title: tab.title,
                    url: tab.url
                };
            }).sort(function (first, second) {
                return first.lastAccessed - second.lastAccessed || first.index - second.index;
            })
        };
    }

    function approvedIds(selection, current, readAt, now) {
        if (selection.length === 0 || now < readAt || now - readAt >= reviewLimit) {
            return null;
        }

        const byId = Object.create(null);
        for (const tab of current) {
            if (byId[tab.id]) return null;
            byId[tab.id] = tab;
        }

        const ids = [];
        for (const saved of selection) {
            const tab = byId[saved.id];
            if (!tab || !candidate(tab, now) ||
                tab.windowId !== saved.windowId || tab.index !== saved.index ||
                tab.lastAccessed !== saved.lastAccessed ||
                tab.url !== saved.url || tab.title !== saved.title) {
                return null;
            }
            ids.push(saved.id);
            delete byId[saved.id];
        }
        return ids;
    }

    return {day: day, inspect: inspect, approvedIds: approvedIds};
}());
