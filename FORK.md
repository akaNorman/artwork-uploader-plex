# Ranked mode (fork of NakedRoboticCore/artwork-curator)

Upstream was mscodemonkey/artwork-uploader-plex (Artwork Uploader for Plex) up to v1.7.1, then moved to
NakedRoboticCore/artwork-curator and was renamed Artwork Curator. Updates are merged from there.

This fork adds **ranked mode**: a faster, ranking-aware way to keep Plex in step with a fixed list of
followed ThePosterDB users. Everything else behaves exactly as upstream.

## What it does

With **Ranked mode** switched on in Settings, a bulk run of a file of ThePosterDB user URLs works like this:

1. **Ranking = the order of the users in the bulk file.** The top line is the most preferred user.
2. **New uploads only.** Each user's cached index is brought up to date (the same incremental crawl as
   *Cache TPDb user pages*). No other ThePosterDB requests are made for posters it already knows.
3. **One listing per Plex library.** Every cached poster is matched to your libraries in memory, instead
   of searching every library in Plex for every poster on every run (the reason upstream runs took hours).
4. **Best poster per slot.** For each item, the main poster and *each season poster separately* come from
   the highest-ranked user who has one; within a user, their newest upload wins. When none of the users has
   a poster for something, it's left alone.
5. **Only changes are applied.** A slot whose winner is the same as last time costs nothing. A changed
   winner is written to the Kometa asset folder **and** uploaded to Plex immediately, so Plex updates at
   once and Kometa's next run applies the same file instead of reverting it.
6. **Nothing is deleted.** A poster file that gets replaced is moved to
   `config/replaced_assets/<run time>/<library>/<folder>/`.
7. **Seasons not in Plex yet** are saved to the asset folder (if *Stage assets* is on) and uploaded as soon
   as Plex has the season.

Sonarr/Radarr imports (the webhook) use the same ranking and the same apply step once ranked mode is live. With ranked mode on, upstream's
"apply staged assets on Sonarr import" Kometa shortcut is not used, so imports always go through ranking.

## Dry run

*Ranked mode dry run* is on by default. A dry run makes every decision, then writes a CSV report to
`config/ranked_reports/` (action, item, slot, chosen user, poster page link) and changes nothing in Plex or
in the asset folders. Nothing else changes anything either: lines in the bulk file that aren't ThePosterDB
user URLs are skipped (not run the normal way), and Sonarr/Radarr imports are logged and skipped.

The first dry run is slow (a one-off): to know whether a poster already in an asset folder is the winner, it
downloads each winner once to compare checksums. Checksums and poster-page TMDb IDs are remembered, so the
real run and every later run don't fetch them again.

## Matching rules

- Same title **and** same year as a Plex item: trusted.
- Title matches but the year is one out (or missing): the poster page on ThePosterDB is read once, only
  if that poster would win, to confirm the TMDb ID.
- A title that matches several different items (same-name remakes): the poster page is read once.
- Title matches exactly one item but the years are further apart (ThePosterDB and Plex can disagree, e.g. a
  show's production year vs its first airing): used only if its poster page carries that item's TMDb ID.
  The page is read once, only if that poster would win, and a page without a TMDb ID doesn't count.
- If a poster page that's needed can't be read, the slot is left alone for that run rather than given to a
  lower-ranked user.
- An asset folder used by more than one different item in a library (films side by side in one folder, loose
  files in the library root) is never written to, since Kometa would put that poster on all of them. These
  show as `skip` in the report.
- A user listed twice in the bulk file keeps their first (higher) place.

## Artwork tab: picking a different poster

With ranked mode on, the **Artwork** tab lists every film and show that has posters from the ranked users.
Open one to see its main poster and each season, with every option best-ranked first, next to the file in
the Kometa asset folder now.

- **Click a poster to use it.** It's *pinned* for the item in every library that holds it (Movies and
  Movies 4K, say) and applied straight away, written to the asset folder and uploaded to Plex, with the file it
  replaces moved to the backup folder as usual. Every ranked run, the daily one and Sonarr/Radarr imports,
  then keeps it.
- **Unpin** hands the slot back to the ranking, again straight away.
- With the dry run on, a pick is saved but nothing changes until the dry run is off. During a ranked run, a
  pick is saved and the next run applies it.
- A pinned poster that disappears from ThePosterDB leaves the slot as it is. It doesn't fall back to the ranking.
- The list is built from the cache and never reads a ThePosterDB page; it's rebuilt every 30 minutes, or
  with **Refresh**. A poster whose item can only be decided by reading its page doesn't show until a ranked
  run has read it.
- Thumbnails are made the first time a poster is shown (one paced download each) and kept in
  `config/artwork_thumbs/`.

Pins live in the `ranked_pins` table of `config/asset_index.db`.

## Settings page fixes

- Saving settings no longer overwrites schedules with the page's (possibly older) copy of them. Schedules
  are saved by their own add and delete buttons.
- Saving with webhooks switched off no longer empties the webhook token.

## Writing files

The new poster is written in full first; only then is the old file moved to the backup folder. A backup never
overwrites an earlier backup (a second one in the same folder becomes `poster.1.jpg`, and so on).

## State

Ranked mode keeps its state in four tables in `config/asset_index.db`:
`ranked_asset_meta`, `ranked_applied`, `ranked_order`, `ranked_pins` (hand-picked posters). Deleting those tables makes the next run treat
everything as new (it will compare against the asset folders again; nothing is lost).

## Docker image

`.github/workflows/fork-image.yml` builds `ghcr.io/<owner>/artwork-uploader:ranked` on every push to the
`ranked-mode` branch (after the tests pass), plus a `ranked-<commit>` tag for rolling back.

The image keeps the app in `/artwork-uploader`, where upstream moved it to `/artwork-curator` in v1.7.2, so
a container set up before the rename keeps its config, bulk_imports and logs mappings unchanged. Keep the
fork's `WORKDIR` and `VOLUME` lines in the Dockerfile when merging upstream.
