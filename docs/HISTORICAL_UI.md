# Historical interface

`historical_ui/index.html` preserves the historical HTML layout and CSS. The original JavaScript modules are retained as inert source references (`type="text/plain"`, `data-historical-src`), so opening the page does not run bootstrap requests, poll jobs, read saved workbench drafts or connect to a backend.

The small `offline.js` adapter adds a visible offline notice, disables processing/data-entry controls, and supports the existing Process/Results view navigation. Empty channel lists and processing panels reflect the absent backend schema/catalog; this is a layout review, not a populated workflow demonstration. No synthetic processing result is presented as a historical run.

A restrictive page policy blocks connections, remote resources and form submission. Historical links to omitted private project notes now lead to this file. A browser inspection checked the page at 1440 by 1100 pixels, with the notice, sidebar, material inputs and review panel visible. The check used a file URL and no HTTP listener.

The retained `app/server.py` and `app/launcher.py` document the former local API and startup behavior. Their main entry points are disabled. Import-time job directory creation was removed, and historical operation-manager construction was moved into an explicit function so importing the source does not inspect operating-system processes.
