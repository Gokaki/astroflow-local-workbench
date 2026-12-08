# Historical interface

Open `historical_ui/index.html` to inspect the Process and Results layouts. The offline adapter supports navigation between those views and disables processing and data-entry controls. Edit recipes with [the command-line tool](../scripts/inspect_recipe.py).

The original JavaScript modules remain alongside the page as readable source. Their script tags use `type="text/plain"` and `data-historical-src`; the page loads `offline.js` for navigation. Its content policy blocks connections, remote resources and form submission. Library lists and processing panels are empty because this view has no connected catalog or service.

The initial browser check inspected the page at 1440 by 1100 pixels, including its offline notice, sidebar, material inputs and review panel. It used a local file URL. The corresponding screenshot and DOM record are kept with the preparation records.

The main entry points in `app/server.py` and `app/launcher.py` are disabled. Importing backend modules also avoids creating run directories or constructing operation managers that inspect system processes. See [configuration](CONFIGURATION.md) for the dependencies needed to test a native workflow.
