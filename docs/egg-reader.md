# Hosted egg-slip reader and workbook links

Google Drive is the working location for the original egg-slip scans and saved transcription reports. The master workbook and its **Full List** CSV export supply the catalogue for transcription. The public reader displays the scans and transcription data mirrored to the website. [Open Egg Slip Record Search](https://cmbirds.org/egg-reader/).

## How the website loads cards

Readers can search by E-number or scientific name, browse by family, or open a workbook link. The reader starts with a blank search page. When someone requests a record, the site's JavaScript loads `catalogue.json`, then the matching species data and the requested card's JPEGs from the website. Catalogue and record data are published as JSON. The browser loads the mirrored images directly from the site, without a Google Apps Script request for each image. A record can include several physical cards or sides. The page labels catalogue-only information and retained incomplete readings separately from completed transcriptions.

The current transcription labels additional images Scan B, Scan C and so on. It displays transcription notes with the annotations for the relevant scan and places the review note last. The date row carries links to ORNIS, Atlas and Old transcriptions where available. Earlier transcriptions retain their saved wording and section headings. A link specifying both an E-number and a species must match the same catalogue entry. Search by E-number alone to see all matching species.

## Publish reviewed data

Use the current checkouts of `museum-transcription` and `ericlaslo-website` side by side. For another location set `$env:CMBIRDS_WEBSITE` to the website checkout. Use Python 3.11 or later and Node.js. Uploads use the website publisher's existing SFTP setup, verified host key and saved login or interactive prompt. Data transfers also require rclone. Keep the ignored `private/egg-publish/` folder private and backed up with the reviewed evidence.

Run these commands in **museum-transcription**. Each upload rechecks the selected release, so the offline check is optional.

| Task | PowerShell command |
|---|---|
| Check the selected review offline | `python publish_eggs.py check` |
| Publish reviewed data and its egg sitemap | `python publish_eggs.py publish` |
| Force a fresh hash check of all remote dependencies | `python publish_eggs.py publish --full` |
| Repair the sitemap from the current hosted catalogue | `python publish_eggs.py repair-sitemap` |

### What the progress messages mean

The publisher first checks the local release and hashes the local files. It then lists the hosted directories over SFTP. **Zero new dependencies** means all paths already exist. Every existing file without a matching receipt still needs a content check. The publisher reads the complete file over SFTP into memory and computes SHA-256 on this computer, using up to four SFTP channels. Network latency, directory checks and download volume can make a first run slow.

Every 10 seconds the current phase reports completed files or folders, percentage, elapsed time, average rate and estimated time left **for that phase**. The timer continues during a slow read. The estimate starts after the first completion and can change as file sizes vary. A completed hash phase is only one step in publication. Wait for final verification of the catalogue and sitemap.

The shared workstation lock in the website checkout's `local/correspondence.lock` covers the entire command, including the offline check. Publication also holds the hosted `.egg-publication.lock` directory throughout remote verification, transfers and the sitemap switch. A competing website command can stop with a lock error. Wait for the first command to finish and retry. A local lock file can remain on disk after the operating system releases the lock.

### What is safe to reuse

The release manifest describes the expected contents. Only a completed verification creates a usable local receipt in `private/egg-publish/verified.json`. The publisher checks the receipt checksum, destination and catalogue, then compares the path, hosted size, modification time and expected digest for each dependency. A missing, invalid or inapplicable receipt requires fresh reads. Missing files are transferred and checked by reading them back. A second inventory must agree before the receipt is saved. An interrupted first pass must start verification again.

The fast path assumes immutable published dependencies. A change outside the publisher that preserves both size and modification time can escape the metadata check. Run `python publish_eggs.py publish --full` for a fresh content audit **and publication** if that is a concern. This invalidates the previous receipt first, so a failed audit cannot leave an ordinary retry trusting stale evidence. Both modes stop on a conflicting existing file. Save a changed scan at a new path and preserve the old evidence. The publisher never copies reader files out of a release.

On failure, check the reported operation, path and underlying error. For an rclone batch, the preceding rclone diagnostics identify individual file errors. Resolve the cause before retrying. Keep the receipt private on the publishing workstation.

### Select a new review

Review saved reports and scan associations before exporting. A new Drive report alone cannot replace an approved reading or its history. The preparation input is a generated review export containing a full `egg-reader/catalogue.json` and its new referenced files under `egg-reader/data/` and `scans/eggs/`. Existing files are reused from the private pool. A first import needs the complete dependency set. No manually assembled upload list or preview HTML is needed.

For example, with the new approved export in `private/next-review` and the **expected preceding** catalogue saved in `private/previous`, run the following from the project root.

```powershell
python publish_eggs.py prepare --source private/next-review --base private/previous/egg-reader/catalogue.json
python publish_eggs.py check
```

The base may also be the 64-character SHA-256 of the preceding catalogue. Never substitute a new base just to override a mismatch. Compare and reconcile intervening edits first. For verified renames, add `--redirects private/next-review/retired-egg-scans.json`. The JSON maps each former public JPEG path to an object with `target` and `sha256` for its byte-identical replacement. Existing server rules are retained. The publisher checks both copies and the installed rule before retiring a former path.

Preparation follows every record, card, history file, scan and related link, validates the sitemap and selects a sealed release in `private/egg-publish/ready.json` only after those checks pass. A failed import leaves the previous selection available. On a new computer restore the private pool, releases and ready pointer together, or prepare from a complete approved export. Keep the original review evidence separately. The website's old collection rebuild is disabled.

### Migration and recovery

This workstation's reviewed Family update was imported locally with `.venv\Scripts\python.exe private/egg-review/publish_family_update.py migrate`. This is a one-time compatibility path for the historical review. The original `publish_review.py` and `publish_family_update.py` checks retain their review-specific requirements. Their publication paths now use the data-only publisher. Use the tracked commands above for future releases.

- Run one publisher at a time, in either order. Publishers share the website workstation lock and an exclusive SFTP directory lock. A forced shutdown can leave `public_html/birds/.egg-publication.lock` behind. Confirm there is no active writer before removing only that empty lock directory.
- On an interruption, rerun the same command. Files already verified can be reused. The prior catalogue stays active until its replacement's dependencies have been checked. A retry also accepts the exact target if the switch already occurred. A missing catalogue, invalid master index or unexpected release stops the operation.
- A failed redirect or sitemap step is a failed publication. Rerun the data command for unfinished redirects. If only the egg sitemap is stale, use `repair-sitemap`. It reads the active catalogue directly over SFTP and transfers no scans or transcriptions. It also works without a selected local review.
- The website's generator creates `sitemap-eggs-1.xml`, then another part for each 40,000 addresses. It includes E-number, uncatalogued card, family and species routes. The reader landing page belongs to the website page sitemap. Only a changed list of egg references requires an edit to the current master index. Concurrent changes stop the operation. Retry against the latest index. Other collections' sitemap files and entries are left alone.

### Publish the reader

Only edit the website's `dist/egg-reader/` and `dist/assets/` sources. This includes the Zeros notes in `dist/egg-reader/zeros-scan-notes.json`, navigation, analytics, styles, titles, descriptions and Open Graph metadata. Preserve one canonical from `assets/discovery.js` with all required identifiers, leading zeros and placement parameters. The old `hosted_reader/` copy in this project is historical. Never stage it for upload.

From **ericlaslo-website**, run `python publish_webpage.py prepare --web-only --eggs` for a local reader check. Run `python publish_webpage.py publish --web-only --eggs` to publish just the reader and its shared assets, or `python publish_webpage.py publish --web-only` for the whole website. The legacy Family command with `--reader-only` delegates to this same website code. Neither website command transfers egg data, scans or scan redirects. A full website publish generates the egg sitemap from the hosted catalogue.

After publishing, check a known record with a scan, the family and species links, and the notes on [E8063](https://cmbirds.org/egg-reader/?e=E8063) and [E1943](https://cmbirds.org/egg-reader/?e=E1943). Keep the [legacy Apps Script viewer guide](../apps_script/transcription_viewer/README.md) for historical links only.

## Update workbook links

On **Full List**, column **O (Scan Link)** opens the original scan in Drive and uses Drive sharing permissions. Column **P (Transcribed)** opens the hosted reader. The source columns are **N (catalogNumber)**, **C (Family)** and **G (Scientific Name)**. Confirm the headers before editing either workbook.

For existing `HYPERLINK` formulas, replace the URL through `/exec`, leaving `?e=`, the row references, and the link label in place. Copy the existing deployment URL from the formula bar so the search matches that workbook. Use `https://cmbirds.org/egg-reader/` as the replacement. Work only in the **Transcribed** data range so blank cells, other columns and hyperlinks to Drive are preserved.

- **Native Google Sheet.** Open **Edit → Find and replace**. Set **Search** to **Specific range** and enter `'Full List'!P2:P`, or select the data cells in P with the range picker. Enable **Also search within formulas**. Leave regular expressions and whole-cell matching off. Find and replace one link, check it, then replace the remaining matches. [Google Sheets Find and Replace help](https://support.google.com/docs/answer/62754).
- **Excel workbook.** Open the `.xlsx` in desktop Excel for Windows. On **Full List**, select the populated range in column P, press **Ctrl+H**, and set **Within** to **Sheet**. Replace the same URL text in the selected formulas. Check one link before replacing the rest, then save in `.xlsx` format. The formula below uses `ENCODEURL`, which Excel for the web and Excel for Mac do not support. [Excel Find and Replace help](https://support.microsoft.com/en-us/excel/get-started/find-or-replace-text-and-numbers-on-a-worksheet) · [ENCODEURL availability](https://support.microsoft.com/en-us/office/encodeurl-function-07c7fb90-7c60-4bff-8687-fac50fe33d0e).

A row 2 formula in Google Sheets or Excel for Windows looks like this:

```text
=HYPERLINK("https://cmbirds.org/egg-reader/?e="&ENCODEURL(N2)&"&family="&ENCODEURL(C2)&"&species="&ENCODEURL(G2),"View")
```

If a transcription cell contains an inserted hyperlink instead of a formula, edit its link address or replace that cell with the formula for its row. Preserve leading zeros in the catalogue number. After saving each workbook, open a **Transcribed** link to check the E-number and a **Scan Link** to check the Drive destination. Use a record you know is published in the web mirror.

**Egg Scan Linker** is separate from the legacy public viewer. The inspected `Egg_Scan_Linker.gs` builds the Drive scan index and writes the **Scan Link** column. Editing **Transcribed** formulas is a workbook change. The scan linker can continue generating Drive links as before.
