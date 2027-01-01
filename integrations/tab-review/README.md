# EmberOS Tab Review

This optional extension reviews tabs in the current browser window. It works offline without the EmberOS service. It keeps each review in the popup until you finish it or close the popup.

## Install from local files

Use a desktop browser that supports Manifest V3 extensions. Keep the `tab-review` folder in place while the extension is in use.

### Chrome, Chromium or Edge

1. Open `chrome://extensions` or `edge://extensions` in the browser.
2. Turn on **Developer mode**.
3. Select **Load unpacked**.
4. Select the `integrations/tab-review` folder.
5. Open **EmberOS Tab Review** from the toolbar or its extensions menu.

### Firefox

1. Open `about:debugging#/runtime/this-firefox`.
2. Select **Load Temporary Add-on**.
3. Select `integrations/tab-review/manifest.json`.
4. Open **EmberOS Tab Review** from the toolbar or its extensions menu.

Firefox removes the temporary extension when the browser restarts.

## Review tabs

1. Select **Review tabs**.
2. Allow tab access at the browser prompt.
3. Check the tab count for the current window.
4. Select each tab that you want to close.
5. Select **Review selection**.
6. Check the title and position of each tab on the final list.

   **Caution.** Tab closure can cause loss of unsaved changes. Use **Back** to change your selection.

7. Select **Close** with the tab count to confirm the list.

The extension offers tabs that the browser last accessed at least 24 hours ago. It excludes active, pinned, audible and private tabs. It also excludes tabs with an unknown age, an unknown protective state or an unverified page. If the browser omits last use times, the popup gives the count and offers no tabs.

The review expires 5 minutes after the tab scan. The extension checks each selected tab again before it requests closure. If a check fails, start a new review. The browser checks and closes tabs in separate steps, so a tab can still change between those steps.

If the browser cannot confirm closure, check the tab bar before you try again. Use the browser's **Reopen closed tab** control if you need to recover a tab. The browser controls which tabs it can restore.

## Tab access

The browser grant lets the extension read tab titles and page addresses. The extension uses the titles in the review and compares the addresses in memory before closure. It stores no tab data. Use the browser's extension controls to revoke access or remove the extension.
