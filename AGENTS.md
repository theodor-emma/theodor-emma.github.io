# Notes for agents working on this repo

Read `README.md` first: it covers the layout, running the site and the backend,
the tests and deploying. This file covers what the README does not: how the
pieces behave, the rules that are easy to break, how changes have been verified,
and what is still open.

## Ground rules

- **Never stop or kill a process by port.** The owners run their dev backend on
  `:8000` (and the site often on `:8002`). For your own tests use other ports
  (e.g. backend `:8001`, site `:8765`) and stop only the processes you started.
- **This repository is public** (it backs GitHub Pages). Never commit guest data:
  no names, emails, phone numbers, spreadsheet links, database dumps or admin
  secrets. `backend/.env` and `backend/dumps/` are git-ignored; keep them so.
- Commit and push only when asked.
- Every user-facing text exists in **English, French and Romanian**. Change all
  three together. Conventions: Romanian uses the formal "dumneavoastră" form
  ("Vă rugăm să …", "Vizitați …"); French uses "vous"; English short dates are
  `DD/MM/YYYY` (not US order).

## How it fits together

- `docs/` is the static site (GitHub Pages, no build step). `docs/rsvp/api-base.js`
  picks the API from the hostname: `localhost` → `http://localhost:8000`, a
  private LAN IP → that host on `:8000`, anything else → `https://api-rsvp.theodor-emma.fr`.
- `backend/` is FastAPI + MongoDB (`pymongo`). `invite_model.py` defines the
  shape of an invitation and is shared by the API, `seed_example.py` and
  `migrate_invites.py`; its module docstring is the reference for the fields.
- An **invitation** has one code, a list of named guests (each adult or child,
  "child" meaning 12 or younger), and either a number of extra guests the
  invitees may add themselves (`extra_guests_allowed`, max 8) or "and your
  children" (`extras_are_children`). Max 12 named people per invitation.
  Each guest answers individually: attending, diet, allergies, choir, Sunday
  brunch, and the Friday pizza party when `pizza_party_invited` is set.
- Per-invitation settings (set by the hosts, not the guests): label (how the
  invitation is addressed), language, emails, responsible person, pizza party,
  extra guests / children. Everything else is per guest.
- When no label is given, names are joined with a shared surname given once:
  "Jean & Claire Martin", "Anne & Louis de La Fontaine"
  (`_address_names`). Everyone keeps at least their first word.

### Codes and guest access

- Codes come from `KEY_ALPHABET`, which avoids look-alike characters; typed
  look-alikes (`0/O/Q`, `1/I/L`, …) are corrected (`canonical_key`).
- Unknown codes are rate-limited per IPv4 address or per IPv6 /64
  (`guess_limiter`, 10/min and 20/h, `backend/rate_limit.py`). An address that
  can't be parsed is counted under one shared name, never let through.
- Every guest request (open, rsvp, gift) also counts against its code
  (`code_limiter`, 30/min and 300/h per code). Someone holding one valid code
  cannot flood the database or the audit log, and other invitations are
  unaffected.
- Guest requests load the invitation without its `history`
  (`load_invite(..., with_history=False)`): only admin routes read it.
- The guests' message is capped at 19,999 characters and 40,000 bytes. History
  and audit entries keep only its first 500 characters plus its length
  (`shorten_notes`), so resubmitting a long message cannot inflate the
  document.
- At startup the backend ensures a unique index on `invites.key`.
- The guest API (`public_invite`) returns only what the form needs: never the
  emails, the responsible person, the tracking fields or the history. `notes`
  are the guests' own special instructions, so they are returned.

### Tracking and history

Each invitation stores `first_opened_at`, `last_opened_at`, `open_count`,
`first_submitted_at`, `last_submitted_at`, `submission_count`, and a bounded
`history` (newest 100 entries): one entry for **every** guest submission, even one
that changed nothing, and one for each admin edit that changed something. An entry
stores only the differences. `GET /admin/invites/{key}/history` returns it newest
first; the admin page shows it in a "View (n)" window.

### Admin API

- Every admin route takes the secret as the `X-Admin-Key` header (what the admin
  page sends, so it never lands in access logs) or, for scripts, the `admin_key`
  query parameter. The header wins. It goes through the `AdminAccess`
  dependency (`require_admin`): constant-time
  comparison on bytes, then `admin_limiter` (10 wrong keys/min, 30/h per
  address; checking and counting happen in one locked step, `attempt()`).
- Routes: `GET /admin/responses`, `POST /admin/invites`, `POST /admin/invites/bulk`,
  `PATCH /admin/invites/{key}`, `DELETE /admin/invites/{key}`,
  `GET /admin/invites/{key}/history`, `POST /admin/invites/{key}/clear`.
- **Clear answer** (`POST …/clear`, "Clear answer" in the Edit window, shown when
  the invitation was answered or at least opened): the invitation goes back to
  "never opened". Every invited guest goes back to "no answer" (attending, diet,
  allergies, choir, brunch and pizza are reset), and the guests the invitees added
  and their message are removed. First/last opened, first/last submitted and both
  counts are emptied. The code, the people invited and the history stay. The
  history gets an entry with `"action": "cleared"` whose changes include the
  dates and counts that were forgotten. Returns 400 for an invitation never
  opened or answered.
- **Emails**: the `email` field holds one or several addresses as a plain string,
  `"a@x.fr, b@y.fr"`. `clean_email` splits on commas and semicolons, drops what
  is not plausibly an address, drops repeats (ignoring case) and caps the total at
  320 characters. The admin page shows them as plain text, with no `mailto:` links
  and no sending: invitations will mostly go out over WhatsApp, so emails are only
  a reference.

### Audit log

`backend/audit.py`: every change is appended as one JSON line (relaxed Extended
JSON) to `AUDIT_LOG`, by default `DUMP_DIR/audit.jsonl`. The actions are `create`
(the whole invitation; bulk adds log one line each, with `bulk`), `edit`, `clear`
and `rsvp` (field-by-field changes; every guest submission is logged, even an
unchanged one), `open`, and `delete` (the whole invitation as it was). The file
is mode 0600 in a 0700 folder, is never rotated, and a write failure is logged
without failing the request. Tests point it at a temporary file (the autouse
`audit` fixture in `conftest.py`).

### Database dumps

`backend/backup.py`: at start and then every `DUMP_INTERVAL_SECONDS` (default
3600; `0` disables), a background thread dumps every collection as relaxed
Extended JSON, zstd level 19, to `DUMP_DIR/dump-YYYYMMDDTHHMMSSZ.json.zst`.
It is skipped when the uncompressed JSON equals the latest dump. Files are 0600
in a 0700 folder, written to a temporary file then renamed. A failure is logged,
never raised. Old dumps are never deleted.

### Deploying the backend

`backend/refresh_backend.sh [branch]` (default `main`; there is no `master`
branch): validates the branch name, then over ssh does `git fetch --prune`,
`git checkout`, `git pull --ff-only`, restarts `backend.service` (systemd user unit)
and prints its status. It does not run the tests. `run.sh` runs `uv sync --no-dev`
before starting, so new dependencies (e.g. `zstandard`) are installed if the unit
starts through `run.sh`.

## Guest pages (`docs/rsvp/rsvp.js`)

- The code comes from `?invite=` or is typed. A wrong typed code shows a
  message under the input; a wrong code from a link shows the error screen.
  Entering a code updates the URL (`history.replaceState`) without reloading.
- "Try again" after a failure retries what failed: loading the invitation
  (`loadingKey`) or submitting (back to the notes screen).
- Guests added through the extra-guest allowance may not repeat a name already on
  the invitation (`nameKey` ignores case, `ß`/`ss` and repeated spaces).
- The age choice (adult/child) for an added guest can be un-chosen and exposes
  `aria-pressed`.
- Names and the guests' own comment are marked `translate="no"` + `notranslate`
  (`keepAsTyped`, and the `.guest-name` / `.invite-label` spans). Otherwise a
  browser translating the page rewrites them: a child called "Gene" on the French
  page became "Embarrassed" (French "gêné"). Do the same for any new place that
  shows a name or a guest's text.
- **Reply deadline (1 March 2027)** is written by hand in two files:
  - `docs/rsvp/index.html`, in three languages each: the "Not sure yet?" box on
    both first screens (`.unsure-box`), the line above the send button
    (`.before-send`), and the summary's "You can change your answer until …".
  - `docs/rsvp/invite-pdf.js`: `replyBy` in the three `STRINGS` (the PDF).

  Change the date in both. It is only shown: answers are still accepted after
  it. The box exists because guests hesitated to answer while unsure they could
  come: it tells them, before they answer, that they can change it later.
- Invitations with two or more people skip the yes/no question and open on
  "who is coming" (`screen-attendance`). Screens fade in, so in tests wait for
  the button to be visible before clicking.

## Admin page (`docs/rsvp/admin.html`)

- One file, plain JS, AG Grid **31.3.4 community** from jsDelivr.
- **Login**: the key can be given in the address, as `admin.html#key=…` (preferred:
  it is never sent to any server) or `admin.html?key=…`. It is removed from the
  address at once, and other parameters and anchors are kept. Otherwise the page
  uses the key remembered in localStorage (`wedding_admin_key`). A wrong key in
  the address shows the login form, without forgetting a remembered good key. Two tabs:
  Invitations and Guests.
- `cellDataType: false` on purpose: otherwise AG Grid guesses yes/no columns are
  booleans and draws checkboxes.
- Every column is sortable and has a floating filter matching its type: text,
  number, or date. Date filters compare by day. "Clear filters" resets them, and
  switching tabs clears them.
- **Columns picker** ("Columns" button): one checkbox per column, plus Show all /
  Hide all. Hidden columns are stored per tab in localStorage under
  `wedding_admin_hidden_columns`. Hiding a column also clears its filter, so rows
  never vanish without a visible filter.
- **Widths**: each column is measured to fit its header name (canvas
  `measureText` with the header's computed font, plus room for the sort icon, min
  72px). This happens only on first load and on tab switch, so widths set by hand
  survive Refresh. The actions column has a fixed width. When the fitted columns
  are narrower than the grid, they share the free space in proportion to their
  width. Columns are fitted again when the window is resized or columns are
  shown or hidden; they never shrink below their name, so the table scrolls
  instead.
- **Default columns**: `DEFAULT_HIDDEN` lists the columns hidden on each tab until
  a choice is saved in this browser. On Invitations those are the per-guest
  details, the email, and the first-opened / first-submitted / count columns.
  The picker's "Default" link restores the default.
- **Compact chrome**: the page header is one row, and the filter row is 32px
  (`floatingFiltersHeight`) with 22px inputs. The page-wide input style would
  otherwise make the filter row tall.
- **Tooltips**: hovering a cell whose text is cut off shows the full value
  (`cutOffText`, after 250 ms). AG Grid hides hover tooltips only when the mouse
  leaves the cell, which scrolling never triggers, so `hideTooltipsOnScroll`
  sends the last hovered cell a `mouseleave` on any scroll. Tooltips fade out
  over 1 s with the class `ag-tooltip-hiding`: in tests, count only
  `.ag-tooltip:not(.ag-tooltip-hiding)`.
- **Row numbers**: the pinned `rownum` column numbers the rows in the order shown.
  `updateRowNumbers` renumbers them on every model update, and sizes the column
  to the widest number. Like `actions`, it is in `FIXED_COLS`, so it is never
  fitted, picked or exported.
- **CSV export** (`safeCell`) puts a `'` before text starting with `= + - @`, a tab
  or a carriage return (plain numbers excepted) to stop spreadsheet formula
  injection. Exports include every column, hidden or not.
- Dates show as `DD/MM/YYYY HH:MM` (`shortDate`).
- **"+ Add a list"** takes one invitation per line, for example:
  `Famille Duval: Paul Duval, Léa Duval (child) +2 [fr] <a@x.fr, b@y.fr> {Clotilde} +pizza`.
  Here `Label:` gives the address, `(child)` marks anyone 12 or younger, and
  `+N` or `+children` sets the extra guests. `[en|fr|ro]` is the language,
  `<…>` the emails, `{…}` the responsible person and `+pizza` the Friday party.
  Lines starting with `#` are ignored. The preview flags bad lines, and saving
  is disabled until they are fixed.
- **Details window**: clicking a row (not a button in it, and not while text is
  selected) opens everything about the invitation: settings, link, answer, dates
  and counts, and a card per person with their full answer. On the Guests tab
  it opens the guest's invitation with their card highlighted (guest rows carry
  `guest_id`). It has Edit and History buttons.
- An invitation with no named guests opens in Edit with one empty row.
  Delete asks for confirmation.

## Importing the guest list

The owners keep the guest list in a private spreadsheet. **Do not copy it or
its link into the repo.**

**Test invitations:** production also holds three sample invitations for
end-to-end testing, one per language ("TEST – English/Français/Română",
responsible **Test**). They are not in the sheet: leave them out when comparing
production with it.

**It was imported into production on 2026-11-30** (161 invitations, one bulk
request). Bulk adds never check for duplicates, so for later changes edit the
invitations in the admin page, or add only the new rows.

The production admin secret exists only in the server's `backend/.env`. An import
from a script ran *on the server* against `http://127.0.0.1:8000`, so the secret
never left it. It has one row per invitation:

- Columns map to the bulk-add line as follows: adults' and children's names,
  "Au copii" (→ `+children`), "Extra" (→ `+N`), language (Romana/Franceza/Engleza
  → `ro`/`fr`/`en`), responsible person, pizza, email(s), and the under-12 count.
- Rows with **Invitat = Nu are not invited**. Skip them. Also skip rows whose
  cells carry a note telling Claude to ignore them or not add them.
- **Which children are under 12:** in the children's column, children are listed
  oldest first, youngest last. When the sheet gives N children under 12, mark the
  **last N** listed with `(child)`. The ones before them are 12 or older (adults
  for the form). People in the adults' column are adults.
- A row with "Au copii" and no children named becomes `+children`. The guests then
  add their children and give each one's age, so the under-12 count is not needed.
- Before importing, the owners need to decide some rows, so ask them rather than
  guessing:
  - rows with both "Au copii" and a number in "Extra": the format takes one or
    the other;
  - children listed with no under-12 count: the rule below cannot apply;
  - missing surnames and missing or "?" emails. Emails are optional.

## Verifying changes

- Backend: `cd backend && uv run pytest` (mongomock, no database needed). All tests
  are expected to pass; there were 170 at the time of writing.
- Front end: the previous checks ran headless Chromium (Playwright) against a
  throwaway stack:
  - the real `main:app` on a spare port, with `mongomock` patched in place of
    `MongoClient`, a test `ADMIN_SECRET` and seeded invitations;
  - `docs/` served on another spare port, with `rsvp/api-base.js` overridden to
    point at that backend.

  Walk the guest flow (code → answers → submit → resubmit) and the admin page
  (login, filters, edit, bulk add, history, columns), and fail on any `pageerror`.
  Stop only the processes you started.
- Background note: `uv run` in a background job has been seen to exit silently;
  run `backend/.venv/bin/python` directly instead.

## Security notes

- Production's nginx (`/etc/nginx/sites-enabled/api-rsvp.theodor-emma.fr`) passes
  `X-Forwarded-For $proxy_add_x_forwarded_for`. uvicorn (`--forwarded-allow-ips=127.0.0.1`)
  takes the rightmost untrusted address, so clients can't fake their address.
  nginx has no `limit_req`, and the request body limit is nginx's default 1 MB.
- `/docs`, `/redoc` and `/openapi.json` exist only with `API_DOCS=1`.
- CORS defaults to the live site's origins. Production's `.env` must not set
  `CORS_ORIGINS=*`.
- The admin page's CDN scripts and the info page's Leaflet/QR files carry SRI
  `integrity` hashes. Changing a version means recomputing its hash
  (`curl -sL URL | openssl dgst -sha384 -binary | openssl base64 -A`).
- The audit log stops growing at 1 GB (a warning in the server log).

## Open items

- **Times are shown one hour early (Paris)**: `MongoClient` in `backend/main.py`
  is created without `tz_aware=True`, so dates come back naive and the browser
  treats them as local time. Fix: pass `tz_aware=True`, or tag UTC when
  serialising.
- Offered, not decided:
  - stricter surname-particle merging in `_address_names`;
  - dump retention, or a copy of the dumps off the server;
  - making the CSV export follow the visible columns.
- Known rough edges:
  - "Hide all" on the Guests tab leaves an empty grid, because that tab has no
    actions column;
  - floating filter boxes are narrow on short-named columns.
