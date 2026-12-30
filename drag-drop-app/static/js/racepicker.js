/**
 * Step 2 - RO end-of-day review + combined Sailwave download.
 * Shared by the RO page (app.js) and the finish sheets (finishsheet.js);
 * load this file BEFORE those scripts.
 *
 * Flow (all End Race buttons on both pages behave the same):
 *   End Race -> auto-download of that race's CSV (existing behaviour)
 *            -> choice modal:
 *                 race with results:    [Review results] [Reset for next race]
 *                 race with NO results: note "No results recorded" + [Continue]
 *   Review  -> race picker -> download REVIEW CSV (RaceID/UID keys; the RO
 *              edits only Code / Laps / FinishTime in LibreOffice)
 *   Import reviewed CSV button -> file picker -> POST /api/import-reviewed-csv
 *   Export for Sailwave -> race picker -> ONE combined CSV for 2+ races
 * (RO decision 2026-12-30: review/import/export buttons and the Review
 * option exist ONLY on the finish sheets, not on the Race Start page).
 */

/* ---------- small shared helpers ---------- */

function rpEsc(s) {
    return String(s == null ? '' : s)
        .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

/**
 * Download WITHOUT navigating away and WITHOUT losing the click's user
 * activation: a synchronous a[download].click() on the (same-origin,
 * attachment) URL. Same technique as the pages' triggerDownload - kept
 * local so this file works on any page. Call from a click handler, not
 * after an await.
 */
function rpDownload(url) {
    const a = document.createElement('a');
    a.href = url;
    a.download = '';
    document.body.appendChild(a);
    a.click();
    a.remove();
}

function rpCloseModals() {
    document.querySelectorAll('.modal-overlay').forEach(m => m.remove());
}

/* ---------- End Race choice modal ---------- */

/**
 * Shown after End Race (after the auto-download). opts:
 *   onReview(raceId)   - open the review picker for this race
 *   onAbandon(raceId)  - mark the race ABANDONED (e.g. wind dropped), then
 *                        usually reset for the next race
 *   onReset()          - the page's own reset flow
 * A race with no recorded laps and no finishes shows a plain note instead.
 * Abandoned is a legitimate status (RO decision 2026-12-30): recorded and
 * labelled, the race still numbers and exports normally.
 */
function showEndRaceChoice(raceId, hasResults, opts) {
    opts = opts || {};
    // RO decision 2026-12-30: the Race Start page passes allowReview:false -
    // reviewing/finalising only from the finish sheets
    const allowReview = opts.allowReview !== false;
    rpCloseModals();
    const overlay = document.createElement('div');
    overlay.className = 'modal-overlay';
    if (!hasResults) {
        overlay.innerHTML = `
            <div class="modal-box">
                <div class="modal-header"><h3>Race ended</h3></div>
                <div class="modal-body">
                    <p>No results recorded for this race - nothing to review.</p>
                    <p>Continue to reset, ready for the next race.</p>
                </div>
                <div class="modal-footer">
                    <button class="btn btn-submit" id="rp-continue">Continue</button>
                </div>
            </div>`;
        document.body.appendChild(overlay);
        overlay.querySelector('#rp-continue').addEventListener('click', () => {
            overlay.remove();
            if (opts.onReset) opts.onReset();
        });
        return;
    }
    overlay.innerHTML = `
        <div class="modal-box">
            <div class="modal-header"><h3>Race ended - what next?</h3></div>
            <div class="modal-body">
                <p>Results are saved in the score database.</p>
                ${allowReview ? `<p><b>Review results</b> - download this race (tick more races
                for an end-of-day review), correct Code / Laps / FinishTime in
                LibreOffice, then import the file back.</p>` : ''}
                <p><b>Race Abandoned</b> - wind dropped or the race was
                abandoned: the status is saved in the score database (the
                race still exports normally).</p>
                <p><b>Reset for next race</b> - clear the sheet and carry on.</p>
            </div>
            <div class="modal-footer">
                ${allowReview ? '<button class="btn btn-submit" id="rp-review">Review results</button>' : ''}
                <button class="btn" id="rp-abandoned">Race Abandoned</button>
                <button class="btn" id="rp-reset">Reset for next race</button>
            </div>
        </div>`;
    document.body.appendChild(overlay);
    const reviewBtn = overlay.querySelector('#rp-review');
    if (reviewBtn) reviewBtn.addEventListener('click', () => {
        overlay.remove();
        if (opts.onReview) opts.onReview(raceId);
    });
    overlay.querySelector('#rp-abandoned').addEventListener('click', async () => {
        if (!confirm('Mark this race as ABANDONED (e.g. wind dropped)?\nThe status is saved in the score database; the race still exports normally.')) return;
        overlay.remove();
        if (opts.onAbandon) await opts.onAbandon(raceId);
    });
    overlay.querySelector('#rp-reset').addEventListener('click', () => {
        overlay.remove();
        if (opts.onReset) opts.onReset();
    });
}

/** Mark a race abandoned (POST /api/races/<id>/abandoned). Throws on failure. */
async function markRaceAbandoned(raceId) {
    const resp = await fetch(`/api/races/${raceId}/abandoned`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ abandoned: true })
    });
    const d = await resp.json();
    if (d.status !== 'success') throw new Error(d.message || 'failed');
    return d;
}

/* ---------- race picker (review download / Sailwave export) ---------- */

/**
 * mode 'review': download ONE review CSV for the ticked races
 *                (/api/export-review-csv?race_ids=...).
 * mode 'export': Sailwave export - two or more ticked races ALWAYS download
 *                as ONE combined CSV (?race_ids=a,b,c, a single Sailwave
 *                import); a single ticked race downloads its CSV (+ series
 *                template) as before.
 * opts.preselect: race id to tick initially (e.g. the just-ended race).
 * Every race row also has an "abandoned" toggle (RO decision 2026-12-30:
 * a legitimate status - e.g. wind dropped). Abandoned races are labelled
 * [ABANDONED] but still number and export normally.
 */
async function openRacePicker(mode, opts) {
    opts = opts || {};
    const isReview = mode === 'review';
    let races = [];
    try {
        const r = await fetch('/api/races');
        const d = await r.json();
        if (d.status === 'success') races = d.races;
    } catch (e) {
        console.error('Error loading race list:', e);
    }
    if (!races.length) {
        alert('No races recorded yet - nothing to pick.');
        return;
    }

    rpCloseModals();
    const overlay = document.createElement('div');
    overlay.className = 'modal-overlay';
    overlay.innerHTML = `
        <div class="modal-box">
            <div class="modal-header">
                <h3>${isReview ? 'Review races - download REVIEW CSV' : 'Export for Sailwave'}</h3>
                <button class="close-btn" id="rp-close">✕</button>
            </div>
            <div class="modal-body" style="max-height: 50vh; overflow: auto;">
                <p style="margin: 0 0 8px 0;">${isReview
                    ? 'Tick the races to review. The file downloads with RaceID/UID key columns - edit only <b>Code</b>, <b>Laps</b> and <b>FinishTime</b> in LibreOffice (blank cell = clear that field), save, then use "Import reviewed CSV".'
                    : 'Tick the races to export. The default format downloads <b>ONE standalone Sailwave .blw file</b> (output.blw) - open it in Sailwave and score. CSV formats: two or more races download as one combined CSV.'}</p>
                ${isReview ? '' : `
                <label style="display: flex; gap: 8px; align-items: center; padding: 4px 0 8px 0;">
                    <span>Format:</span>
                    <select id="rp-format">
                        <option value="blw" selected>Sailwave .blw file (native - output.blw)</option>
                        <option value="sailwave">Sailwave import CSV</option>
                        <option value="full">Full CSV (club records)</option>
                    </select>
                </label>`}
                ${races.map(r => `
                    <div style="display: flex; gap: 8px; align-items: center; padding: 4px 0;">
                        <input type="checkbox" class="rp-race-cb" value="${r.race_id}" ${r.race_id === opts.preselect ? 'checked' : ''}>
                        <span style="flex: 1;">${rpEsc(r.label)}${r.status === 'RUNNING' ? ' (running)' : ''}</span>
                        <label style="display: flex; gap: 4px; align-items: center; font-size: 0.85em;" title="Abandoned race (e.g. wind dropped) - recorded and labelled, still numbers and exports normally">
                            <input type="checkbox" class="rp-abandoned-cb" value="${r.race_id}" ${r.abandoned ? 'checked' : ''}>
                            <span>abandoned</span>
                        </label>
                    </div>`).join('')}
            </div>
            <div class="modal-footer">
                <button class="btn btn-submit" id="rp-download">${isReview ? 'Download REVIEW CSV' : 'Download'}</button>
            </div>
        </div>`;
    document.body.appendChild(overlay);

    overlay.querySelector('#rp-close').addEventListener('click', () => overlay.remove());

    // Abandoned toggle: written straight through to the server
    overlay.querySelectorAll('.rp-abandoned-cb').forEach(cb => {
        cb.addEventListener('change', async () => {
            const rid = cb.value;
            try {
                const resp = await fetch(`/api/races/${rid}/abandoned`, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ abandoned: cb.checked })
                });
                const d = await resp.json();
                if (d.status !== 'success') throw new Error(d.message || 'failed');
                const race = races.find(r => String(r.race_id) === String(rid));
                if (race) {
                    race.abandoned = cb.checked;
                    race.label = (cb.checked ? '[ABANDONED] ' : '') + race.label.replace(/^\[ABANDONED\] /, '');
                }
            } catch (e) {
                console.error('Abandoned toggle failed:', e);
                cb.checked = !cb.checked;
                alert('Could not save the abandoned flag - please try again.');
            }
        });
    });

    overlay.querySelector('#rp-download').addEventListener('click', () => {
        const ids = [...overlay.querySelectorAll('.rp-race-cb:checked')].map(cb => cb.value);
        if (!ids.length) { alert('Tick at least one race.'); return; }
        if (isReview) {
            // One review CSV for all ticked races (keys first, raw values)
            rpDownload(`/api/export-review-csv?race_ids=${ids.join(',')}`);
            overlay.remove();
            return;
        }
        const fmt = overlay.querySelector('#rp-format').value;
        const byId = Object.fromEntries(races.map(r => [String(r.race_id), r]));
        // RO decision 2026-12-30: .blw export is ALWAYS one standalone
        // output.blw file (single or multiple races); CSV: 2+ races always
        // download as ONE combined CSV, a single race keeps results+template.
        if (fmt === 'blw') {
            rpDownload(`/api/export-blw?race_ids=${ids.join(',')}`);
        } else if (ids.length > 1) {
            rpDownload(`/api/export-race-csv?race_ids=${ids.join(',')}&format=${fmt}`);
        } else {
            const rid = ids[0];
            rpDownload(`/api/export-race-csv?race_id=${rid}&format=${fmt}`);
            if (byId[rid] && byId[rid].series) {
                rpDownload(`/api/export-series-template?race_id=${rid}`);
            }
        }
        overlay.remove();
    });
}

/* ---------- import reviewed CSV ---------- */

/** POST the chosen review CSV back; alert the change summary or errors. */
async function importReviewedCsvFile(file) {
    if (!file) return;
    let text;
    try {
        text = await file.text();
    } catch (e) {
        alert('Could not read the file.');
        return;
    }
    try {
        const resp = await fetch('/api/import-reviewed-csv', {
            method: 'POST',
            headers: { 'Content-Type': 'text/csv' },
            body: text
        });
        const data = await resp.json();
        if (data.status === 'success') {
            const lines = (data.changes || []).map(c =>
                `Race ${c.race_id} / ${c.uid}: ${c.changes.join('; ')}`);
            alert(`Import complete - ${data.updated} sailor row(s) updated.`
                + (lines.length ? '\n\n' + lines.join('\n')
                                : '\n\nNo changes - the file matched the database.')
                + (data.finalised && data.finalised.length
                    ? '\n\nRace(s) ' + data.finalised.join(', ') + ' marked FINALISED.'
                    : ''));
        } else {
            const errs = (data.errors || []).join('\n');
            alert((data.message || 'Import failed.') + (errs ? '\n\n' + errs : ''));
        }
    } catch (e) {
        console.error('Import reviewed CSV failed:', e);
        alert('Import failed - could not reach the server.');
    }
}

/** Wire an "Import reviewed CSV" button to its hidden file input. */
function wireImportReviewedButton(btnId, inputId) {
    const btn = document.getElementById(btnId);
    const input = document.getElementById(inputId);
    if (!btn || !input) return;
    btn.addEventListener('click', () => input.click());
    input.addEventListener('change', () => {
        const f = input.files && input.files[0];
        input.value = '';
        if (f) importReviewedCsvFile(f);
    });
}
