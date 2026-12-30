<!-- This is a Kanban Board file created with MD Kanban extension -->
<!-- GitHub: https://github.com/jebakumarj/md-kanban -->
<!-- VS Code Extension: Search "MD Kanban" in the extension store (ID: jeddak.md-kanban) -->

# Kanban Board

## To Do

#### Lap count 0 on finish - fix the recording logic (export workaround shipped)
<!-- id: task-1782867600000-902 -->
2026-12-30: a sailor who finishes at the end of lap 1 records lap_count 0 (finish captured without a lap record). Pervasive in real data (e.g. all 21 finishers of one Dec 4 race, most XMAS/Points finishers). EXPORT-TIME workaround shipped 2026-12-30: exports force Laps>=1 for anyone with a finish time (app.py export_laps, both 'sailwave' and 'full' formats). THIS card is the real fix: correct the lap/finish recording so lap_count is right in score.db itself (record-lap/mark-finish logic + finish sheet display), then remove the export workaround. Regression test required; human test with a real 1-lap race.

#### Pre-existing test fragility: test_stale_station_assignments.py
<!-- id: task-1782867600000-903 -->
2026-12-30 (found during Sailwave export work): asserts clear_stale_station_assignments() clears exactly 2 rows, but the live score.db now carries 3 stale class_station_assignments rows (data drift since the test was written) -> exit 1. Not caused by the export changes (score.db byte-identical, no station code touched). Fix: make the test build its own fixture assignments instead of depending on live DB row counts.

## In Progress

#### Step 2: RO end-of-day review + combined Sailwave download
<!-- id: task-1782872400000-905 -->
2026-12-30 (directed: "thats good lets go" after the agreed flowchart): End Race (all buttons, both pages) -> auto-download (existing) -> choice modal [Review results | Reset for next race]; a race with no laps and no finishes shows a "No results recorded - continue" note instead (/api/end-race now returns has_results). Review -> shared race picker (new static/js/racepicker.js) -> ONE review CSV (/api/export-review-csv?race_ids=...) with RaceID/UID keys first and RAW Code/Laps/FinishTime values (no-op round-trip = zero changes); RO edits only Code/Laps/FinishTime in LibreOffice (blank = clear). Import reviewed CSV button -> POST /api/import-reviewed-csv: whole-file validation, all-or-nothing (any bad row -> line-numbered errors, nothing written), one transaction + old->new change summary, finish times compared at second precision (original ISO microseconds preserved). Export for Sailwave -> picker + "Combine into one file" -> /api/export-race-csv?race_ids=a,b,c = ONE CSV (header once, earliest-start order, RaceNo per race). Excluded flag per race (races.excluded migration + POST /api/races/<id>/excluded, toggle in the picker): abandoned/false-start races are skipped by numbering and exports and do NOT consume calendar labels - fixes the Nov 7/Nov 14 RaceNo collision. WORKFLOW NOTE: mark abandoned races excluded BEFORE exporting (numbers shift on exclude). Regression: scripts/test_review_flow.py (new) ALL PASS + full suite 31/31 PASS. AWAITING RO HUMAN TEST (Ctrl+F5 both pages, server restarted): end race with results -> Review -> edit CSV -> Import -> summary; end race with no finishes -> note; combine 2 races -> one Sailwave import; exclude an abandoned race -> numbering skips it. Then objective 3 (season standings chart) and the catch-up dataset.

#### Sailwave import CSV export (objective 1) - default format + calendar labels + lap fix
<!-- id: task-1782867600000-904 -->
2026-12-30 (directed: "progress with dev"): /api/export-race-csv DEFAULT is now the Sailwave File+Import Race Results layout: RaceNo, Class, SailNo, HelmName, Start, Finish, Laps, Code + RaceName/PublishedRaceDate/PublishedRaceTime (Sailwave >=2.28.9; club runs 2.38.02). Times HH:MM:SS (Sailwave computes elapsed). RaceNo from the calendar day's label list ('A Series (4, 5, 6) club racing' -> that day's races in start order get 4,5,6; extras continue past the last label - abandoned starts are excluded by the future RO review step). Codes per RO-clarithmed rule 2026-12-30 (Race_code_rules.md): finished -> blank; no finish + 1+ recorded laps -> DNF; no finish + 0 laps -> DNS; automatic codes always recomputed at export, manual codes (DSQ etc.) respected. Laps forced >=1 for finishers (export-time fix, see 'Lap count 0 on finish' card); RO confirmed exports use recorded laps as-is. ?format=full keeps the previous club-record layout, ?format=detailed the legacy one. Export dialog (finishsheet.js) gained a Format choice defaulting to 'Sailwave import CSV (final)'. find_calendar_file now searches the APP folder first (directive: all files from the app dir; the RO-fixed calendar is the one read), Sailwave folder as fallback. /api/races labels use the same numbers. Regression: scripts/test_export_sailwave_import.py (new) ALL PASS + full suite 30/30 PASS (test_stale_station_assignments.py is live-data-dependent - own card). AWAITING RO human test: re-export the Points races 19-12-2026 and check DNS codes + laps; then End Race -> the downloaded CSV imports directly via Sailwave File+Import Race Results. NOTE to observe: Nov 7 had 5 starts but the calendar labels only (4,5,6) - the abandoned 12:45/12:54 starts consume labels 4,5 and Nov 14's labels (7,8,9) then COLLIDE with Nov 7's extras 7,8 - do not import both days together until the review step exists or the abandoned records are removed.

#### Data synch: move Dec 12 XMAS + Dec 19 Points races into the master DB
<!-- id: task-1782864000000-901 -->
2026-12-30 (directed by Anton): the test laptop and the Dell production DBs diverged after race 85 (same race_id = different race on each machine), so a file copy would destroy data. Master file 'score - master 20161210.db' (Dell current, races 52-112 through Dec 16) was behind by the two events recorded ONLY on the test laptop: HYC XMAS regatta 12-12-2026 (5 races) and Points series 19-12-2026 (3 races).
DONE 2026-12-30: scripts/move_races_between_dbs.py (new) moved the 8 races into a NEW file 'score - master 20161210_synced-2026-12-30.db' (originals untouched; backups in SessionDocs/backup_2026-12-30_pre-sync/, md5-verified). Race ids remapped 110-117 -> 113-120; classes remapped by NAME; 7 missing sailors + 2 classes (Frostply, Quest) added; target registry wins conflicts (4 discrepancies reported). Built-in verification PASS + scripts/test_move_races.py 40/40 PASS + end-to-end export of moved races 113/118 through the real /api/export-race-csv endpoint OK. Also fixed scripts/export_race_by_id.py filename-quote parsing (regression from 805017d).
AWAITING Anton's verification of the synced file, then delivery to the Dell (rename to score.db in C:\Users\Public\Documents\drag-drop-app). Next: catch-up Sailwave dataset from the synced DB; .blw writer; Sailwave CSV export format in app (format=sailwave, 0->1 lap fix for finishers, HH:MM:SS, RaceNo from calendar labels); app should read calendar from app dir not Sailwave folder.

#### bigger white drop zone in each Start box
<!-- id: task-1765200000001-101 -->
RO request 2026-12-08: the white drop zone in each Start box is only a few pixels of landing space once rows are in it - older race officers struggle to drop flags there. Make the drop area bigger; it must take any number of flags and grow. No labels - just expand it. (Earlier "... additional flags" band attempts were reverted at the RO's request.)
CODED 2026-12-08: CSS-only change in style.css - .flag-drop-zone min-height 110px -> 240px, padding 8px -> 12px, row gap back to compact 6px; zone grows with each dropped flag (flex column, no max-height). Plus .flag-drop-zone:not(:empty)::after: a 10px "... additional flags" hint at the lowest LEFT corner appears once the first flag is dropped (expansion starts). No HTML/JS changes. Regression: render check on scratch DB (240px/6px zones + ::after rule served) + app.js parse check + scripts/test_start_event.py PASS. Awaiting RO human test (Ctrl+F5): drag several flags into one Start box - rows stack and the white landing area stays big. See changelog "To Test (coded 2026-12-08)".

#### record to get edit
<!-- id: task-1793875762855-467 -->
the datbase appears to not release the sailor edit lock. 1) if rob started a race, then the race ended after the race edit his sail number.(last week observation) the edits dont save. 2) this week, edited jonh barnard ilca 6 sail no, saved correctly, any following edits did not save (appear editing locked)
FIXED 2026-11-09 (main f3a08a1+): root cause was the 2026-11-05 sail-no fixes never being merged to main (Dell ran old UNIQUE(sail_no) + stuck modal). Regression test_edit_after_race.py PASS (edits stick after race+reset, cross-class share OK). Awaiting RO human test on the Dell (git pull, Ctrl+F5) before Done.

#### Bug - eport to csv failed
<!-- id: task-1794209214091-5 -->
the export to csv failed: 1) find cause, this was perviously working, 2) when the user clicks end race, automatically make a .csv download, both files, Sailwave race/regatta import and the results, 3) do not zip, this creates more work for the RO who want to get and publsih the reults quickly. 4) (new functionality), when the user clicks export to csv, provide a multi select list of previosue race names and dates, and race numebr so they can get older data if needed for amendment to sailwave. - the is a link to the bug
<!-- priority: high -->
FIXED 2026-11-09 (main f3a08a1+): causes were ZIP-on-series-days + 400 after reset. Now plain CSV always, series template its own download, export falls back to last race, End Race auto-downloads both files, export button = multi-select of past races. Regression test_export_workflow.py PASS, suite 27/27. Awaiting RO human test (Ctrl+F5) before Done.

## Done
