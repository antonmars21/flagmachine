<!-- This is a Kanban Board file created with MD Kanban extension -->
<!-- GitHub: https://github.com/jebakumarj/md-kanban -->
<!-- VS Code Extension: Search "MD Kanban" in the extension store (ID: jeddak.md-kanban) -->

# Kanban Board

## To Do

## In Progress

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
