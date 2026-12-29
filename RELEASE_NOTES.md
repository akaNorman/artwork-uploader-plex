## What's Changed in Artwork Curator v1.7.7

### Path Mappings (PRs #12 & #14 by @Thoroslives)
* **More accurate path matching:** Path mappings now match full folder segments instead of partial text, and the most specific matching rule is chosen when multiple rules apply. Rules also no longer chain into one another unexpectedly.
* **Clearer error messages:** Errors for missing TV folders now report the original path instead of its parent directory.
* **Documentation:** Fixed the JSON example in the README and added a test to keep it valid.
* **Safe path handling:** Fixed an issue where quotes in path mapping fields could truncate values or inject HTML markup when rendered in the settings interface.
* **NOTE**: Previous

### Security & Log Privacy (PR #13 by @Thoroslives)
* **Hidden credentials in logs:** Notification channel credentials (Apprise URLs) and Plex tokens are now masked or removed from console logs, web UI logs, run logs, and error messages.
* **Cleaner auth & config logging:** Stopped logging full user session data, OIDC callback query parameters, and sensitive payloads from configuration and UI update events.
* **NOTE**: Older logs generated before this change may still contain secrets. Consider changing credentials if you had shared app logs before this version.

### Plex Library Indexing & Recovery (PR #15 by @Thoroslives)
* **Thread safety:** Library index updates are now atomic and protected against race conditions during concurrent lookups.
* **Better failure recovery:** Transient Plex errors no longer wipe out already-loaded libraries unless the server URL or token changes. Timeouts are handled more cleanly, a single missing library no longer blocks the rest from loading, and library availability is now ensured before processing webhooks and ZIP uploads.

### Scheduler Reliability (PR #16 by @Thoroslives)
* **Stricter validation:** Malformed schedule entries are now rejected on save and safely skipped during startup and catch-up.
* **Protected schedule state:** Saving general settings can no longer overwrite server-managed schedules. Editing a schedule preserves its run history, and failed edits or deletions automatically roll back instead of dropping the job.
* **Consistent persistence & catch-up:** Interval schedules now keep their next run time across restarts, catch-up runs properly record their execution time, and runs are only logged after the necessary lock and Plex libraries are acquired.
* **NOTE**: Some schedules edited by hand will stop working. A daily time has to be HH:MM and an interval has to be a whole number. The app now skips an entry such as 02:00:00 or 1.5 at start-up, and logs a line about it. Schedules created on the web UI are fine.

### Bug Fixes
* **Docker settings UI crash when Kometa base path is undefined:** Fixed an race condition when `kometa_base` was not defined in a Docker environment that would prevent the UI from loading properly. [#18](https://github.com/NakedRoboticCore/artwork-curator/issues/18)