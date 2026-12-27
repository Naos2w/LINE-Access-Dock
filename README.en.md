# LINE Access Dock

A Windows companion for manually managing AI read-only access to LINE Desktop.

[繁體中文](README.md)

- A small AI button expands the local permission panel; collapsing stops chat-list scans.
- Batch grants and revocations with a single Apply, local backups and restore previews.
- Optional current-user Windows startup watcher, with no continuous chat synchronization.
- Dedicated MCP adapter exposes only `get_status`, `list_allowed_chats`, and `read_messages`.

## Download and install

Download the versioned ZIP and SHA256SUMS.txt from [Releases](https://github.com/Naos2w/LINE-Access-Dock/releases). Compare the ZIP hash with Get-FileHash -Algorithm SHA256 before extracting to a dedicated user-owned folder. This source installer requires Git and network access for pinned dependencies; no prebuilt executable is bundled. Use 64-bit Python 3.12. Review scripts before running them.

## Requirements and install

Windows x64, LINE Desktop, Python 3.12, Git, and the .NET Framework C# compiler.

```powershell
.\Install.ps1 -AutoStart -StartNow
```

Omit `-AutoStart` for manual launch. Existing installations' shortcuts are not overwritten. An empty local policy is created on first install; never commit the real policy, logs, backups or credentials.

For MCP integration, configure a stdio client to launch the checkout's `.venv\Scripts\python.exe` with the absolute path to `readonly_server.py`. Only allow the three tools above. The installer does not edit client configuration.

## License

Original project code is licensed under [MIT](LICENSE). The upstream MIT notice is preserved in [LICENSE-UPSTREAM](LICENSE-UPSTREAM).

## Safety and limitations

No message sending, DLL injection, LINE modification, or background chat synchronization. The adapter only reads already-open, explicitly allowed chats; group chats may need separate windows. Name-based identity and upstream UI changes have limitations; do not authorize ambiguous or truncated names. Unread-state preservation cannot be guaranteed for every LINE version.

To update, run `Uninstall.ps1` to stop this checkout's UI and remove its shortcuts, disconnect any running MCP client, pull changes with `git pull --ff-only`, and reinstall. Local configuration and backups are retained.

For a ZIP upgrade: disconnect the MCP client, run the old Uninstall.ps1, verify the new ZIP checksum, extract over the existing installation directory, then run Install.ps1 with your preferred flags. Keep a separate local backup of the old source and readonly-config.json. Uninstall preserves the local venv, configuration and backups. NoShortcuts is for isolated tests and cannot launch the UI.

Run synthetic tests using `.\.venv\Scripts\python.exe -m unittest discover -s tests -v`. Upstream: [accessible-LINE](https://github.com/tingtmu/accessible-LINE) 2.8.0, pinned to `0bdde66e9e2e6169f4a3252194b5762ae638b4d4`; MIT notice: [LICENSE-UPSTREAM](LICENSE-UPSTREAM). Not affiliated with LINE.

### Update checks
From v0.1.1, open Edit > Check update. The public GitHub release is queried only on demand; confirmation is required before downloading and applying. No chat data is transmitted. Disconnect MCP first. Use manual upgrade for Git checkouts, changed dependencies, watcher source, or package manifest. Release SHA-256 is verified (not an independent signature); failed source replacement attempts rollback. v0.1.0 requires a manual upgrade first.
## Photo reading (v0.2.0)

Open Edit > Photo permissions and separately approve a text-allowlisted chat. Any change to the text policy invalidates photo grants. Manually open the approved chat (groups require their own popped-out window) and keep it foreground with the entire photo message visible. Ask the AI to list visible photos and read selected indices with explicit consent. Returns bounded JPEG MCP image blocks for vision-capable clients; image crops may include message-row metadata, not original media. Only the target LINE window is captured in memory, no auto-open, scrolling, cache scanning, background sync or local image files. If the UI does not expose stable photo bounds, the tool fails closed. Keep photo-permissions.json private. v0.1.1 requires a manual upgrade because the package manifest changes.

## On-demand photo history scan (v0.2.1)

Use scan_photos only for an already-open, foreground, separately photo-approved chat, with explicit consent for content and scrolling. Searches toward older messages: at most 3 photos and 8 scroll rounds (6 by default). No chat switching, physical cursor movement, original media download, or background sync. Stops on user input, permission or window changes; attempts viewport restoration when safe and reports position_restored. Complete history and exact restoration are not guaranteed. The original read_photos remains scroll-free.

Separate search and restoration time budgets; visible row anchors verify position within 2 pixels. Suspected unloaded neutral placeholder tiles are conservatively skipped and reported as unavailable_candidates (candidate occurrences, not unique photos); detection is heuristic. No opening or downloading originals.

Up to eight scan rounds (one to four wheel notches per round), calibrated from observed displacement and slowed near photo rows; wheel_notches reports the actual search input.


## Date/sender multi-batch search (v0.3.0)

Call search_photo_batches with action=start, inclusive YYYY-MM-DD range and optional exact sender. Continue with the same chat and opaque session_id, explicit content/scroll consent, and no changed filters until more=false (including restoration). At most 3 images per batch, 64 scan rounds, 100 unique captured images, and a 366-day interval. After 5 minutes idle, explicitly cancel to attempt safe restoration. Start from the latest message in an already-open foreground separately approved chat. Do not interact with the Windows desktop between batches. No background work; position restoration occurs only at search completion or explicit cancel. User interaction, authorization changes, a changed window, or MCP termination can prevent restoration. Unknown dates/senders and unloaded or oversized photos are not treated as matched. Exact duplicate crops are skipped across batches; perceptual similarities are flagged, not removed. Only viewport state, hashes and compact descriptors are retained in memory, not image files. Coverage is incomplete if the date boundary is not verified or candidates are unavailable. Existing scan_photos remains single-batch with immediate restoration. No chat opening, read-mark actions, sending or original-file downloads; LINE's own foreground read behavior is outside MCP control.

Optional per-tile preview: explicitly set confirm_preview=true on start and every continue, with an exact sender and an independently opened group window. Only identified, date/sender-verified thumbnail cells may be activated. Verify the native LINE viewer and match its selected image against the thumbnail before returning it, then close the viewer. Never browse its unlabelled media timeline or click save/download. LINE may load or cache a preview internally. First scan newer to older, stitching only the same verified message in row-local coordinates; overlapping pixels must agree. Temporary in-memory canvases are capped at 16 MiB and released as soon as their layouts are identified. Read the individual cells while navigating back along the verified route, without maximizing. Retain only cell geometry, compact thumbnail signatures and completion flags. Check the current visible thumbnail against its stitched signature before activation. Ambiguous, clipped or mismatched cells are not counted as read; incomplete_messages reports unresolved coverage. Complete verification requires the date boundary, every identified cell and position restoration. Explicitly opt in with allow_thumbnail_fallback=true on start and every continue to return a re-verified visible thumbnail when native preview matching fails; safety failures still stop. Each image reports quality=preview or thumbnail and preview_verified; preview_tiles_read and thumbnail_tiles_read are separate. coverage_verified verifies tile coverage and restoration, while complete_verified still requires all tiles to have verified previews. For changing thumbnail edges, compare a bounded core signature within the same verified cell and reject ambiguous matches. Retry once when a preview fails to open or a thumbnail temporarily differs, and avoid matching unchanged preview frames repeatedly. Coverage across other LINE versions and album layouts is not guaranteed.

### v0.3.1 preview stability

Prefer matching the photo region after identifying the native viewer's title bar and side letterboxing, without lowering the image-match threshold. When Windows / Qt temporarily exposes an invalid foreground window or process ID during preview opening, recheck the identity within a bounded wait without forcing focus. After closing, wait for the original group to regain foreground and keep checking user input. Stop on an unrelated window or authorization change. Previews are not original files and may still include LINE UI or overlays.

### v0.3.2 photo search diagnostics

Aborted searches return a fixed reason code and phase, distinguishing user input, policy changes, window or layout verification problems, timeouts and unclassified errors. Arbitrary exception text and tracebacks are never returned. The search stops without further scrolling and the original position may not be restored. Existing bounded preview retries and safety guards remain unchanged.
