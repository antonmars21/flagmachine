// app.js - Dynamic start sequences support
const state = { isRunning: false, raceStartTime: null, sequence: [], masterStartTime: "11:30", masterStartAuto: false };

// Resolve a bare flag filename to its URL (class/signal subfolders).
// The map is injected by index.html; falls back to the legacy flat path.
// Trigger a download without navigating away, keeping the click's user
// activation (synchronous a[download].click(); the fetch->blob->click after
// an await was silently blocked by Chrome/Brave as an "automatic" download).
// The server's Content-Disposition names the file.
function triggerDownload(url) {
    const a = document.createElement('a');
    a.href = url;
    a.download = '';
    document.body.appendChild(a);
    a.click();
    a.remove();
}

function flagUrl(name) {
    if (!name) return '';
    const map = window.FLAG_URL_MAP || {};
    return map[name] || `/static/flags/${name}`;
}

// Grid color classes for dynamic grids
const gridColorClasses = [
    'grid-primary', 'grid-secondary', 'grid-tertiary', 'grid-quaternary',
    'grid-quinary', 'grid-senary', 'grid-septenary', 'grid-octonary'
];

// Import sailors from the Sailwave boat_master.htm export
async function refreshSailwaveData() {
    const btn = document.getElementById('btn-refresh-sailwave');
    if (!btn) return;
    
    const originalText = btn.innerHTML;
    btn.innerHTML = '📥 Importing...';
    btn.disabled = true;
    
    try {
        const response = await fetch('/api/refresh-sailwave', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' }
        });
        
        const data = await response.json();
        
        if (data.status === 'success') {
            alert(`Sailwave sailors imported successfully!

` +
                  `Classes: ${data.imported.classes_new || 0} new, ${data.imported.classes_updated || 0} updated\n` +
                  `Sailors: ${data.imported.sailors_new || 0} new, ${data.imported.sailors_updated || 0} updated\n` +
                  `Total: ${data.imported.total_sailors || 0} sailors in database`);
        } else {
            alert(`Import failed: ${data.message || 'Unknown error'}`);
        }
    } catch (error) {
        alert(`Import failed: ${error.message}`);
    } finally {
        btn.innerHTML = originalText;
        btn.disabled = false;
    }
}

function getNextGridColorClass(currentGridCount) {
    return gridColorClasses[currentGridCount % gridColorClasses.length];
}

function getGridIndexFromColorClass(colorClass) {
    const index = gridColorClasses.indexOf(colorClass);
    return index >= 0 ? index + 1 : 1;
}

// ===== Countdown audio (Feature 6) - RO watches the startline, not the screen =====
let audioCtx = null;
let soundEnabled = localStorage.getItem('fm_sound_enabled') !== 'off';
const audioCues = {};  // row id -> { second: true } cues already played this run

// Browsers refuse audio until a user gesture - arm on any click/keypress so
// the START button click enables sound before the first cue fires.
function ensureAudioContext() {
    if (!audioCtx) {
        const AC = window.AudioContext || window.webkitAudioContext;
        if (AC) audioCtx = new AC();
    }
    if (audioCtx && audioCtx.state === 'suspended') {
        audioCtx.resume().catch(() => {});
    }
}
document.addEventListener('pointerdown', ensureAudioContext);
document.addEventListener('keydown', ensureAudioContext);

function beep(freq, duration, delay = 0, gain = 0.35) {
    if (!soundEnabled || !audioCtx) return;
    const t = audioCtx.currentTime + delay;
    const osc = audioCtx.createOscillator();
    const g = audioCtx.createGain();
    osc.type = 'sine';
    osc.frequency.value = freq;
    g.gain.setValueAtTime(gain, t);
    g.gain.exponentialRampToValueAtTime(0.001, t + duration);
    osc.connect(g);
    g.connect(audioCtx.destination);
    osc.start(t);
    osc.stop(t + duration);
}

// Spoken countdown (browser speechSynthesis, Windows voices). Falls back to
// the beep pattern if speech synthesis is unavailable. Each phrase interrupts
// the previous one so rapid cues (5,4,3,2,1) stay on the beat.
let speechVoice = null;
function initSpeechVoice() {
    if (!('speechSynthesis' in window)) return;
    const pick = () => {
        const voices = speechSynthesis.getVoices();
        if (!voices.length) return;
        speechVoice = voices.find(v => /^en[-_](GB)/i.test(v.lang))
            || voices.find(v => /^en[-_](AU|NZ)/i.test(v.lang))
            || voices.find(v => /^en/i.test(v.lang))
            || null;
    };
    pick();
    speechSynthesis.onvoiceschanged = pick;
}
initSpeechVoice();

function say(text) {
    if (!soundEnabled || !('speechSynthesis' in window)) return false;
    try {
        speechSynthesis.cancel();  // interrupt any phrase still speaking
        const u = new SpeechSynthesisUtterance(text);
        if (speechVoice) u.voice = speechVoice;
        u.rate = 1.1;
        u.volume = 1;
        speechSynthesis.speak(u);
        return true;
    } catch (e) {
        return false;
    }
}

// Voice countdown for the TOTAL time of a start event (bug 25): the first
// flag of the sequence is read out when the event starts, then the whole
// minutes remaining, 15 seconds, 10 seconds and the last 5 seconds.
// 0 / flag down: long low horn - unchanged, it cuts through wind noise.
const NUM_WORDS = { 1: 'one', 2: 'two', 3: 'three', 4: 'four', 5: 'five',
                    6: 'six', 7: 'seven', 8: 'eight', 9: 'nine', 10: 'ten' };
const WARN_WORDS = { 15: 'fifteen seconds', 10: 'ten seconds' };

function cueMinute(sec) {
    const m = Math.round(sec / 60);
    if (!say((NUM_WORDS[m] || String(m)) + (m === 1 ? ' minute' : ' minutes'))) beep(880, 0.15);
}
function cueWarning(sec) {
    if (!say(WARN_WORDS[sec])) { beep(660, 0.12); beep(660, 0.12, 0.18); }
}
function cueTick(sec) {
    if (!say(NUM_WORDS[sec])) beep(1320, 0.07);
}
function cueHorn()    { beep(220, 1.2, 0, 0.5); beep(220, 1.2, 0.02, 0.4); }

const flagAnnounced = {};  // row id -> true once its flag-change announcement spoke

function resetAudioCues() {
    Object.keys(audioCues).forEach(k => delete audioCues[k]);
    Object.keys(flagAnnounced).forEach(k => delete flagAnnounced[k]);
    if ('speechSynthesis' in window) {
        try { speechSynthesis.cancel(); } catch (e) { /* ignore */ }
    }
}

/**
 * Flag-change announcement (bug 25, per RO diagram 2026-10-22): every time a
 * flag is raised the voice reads THE FLAG NAME plus the time remaining in
 * the START EVENT at that moment - e.g. a 3x1min event says
 * 'Ilca 6. Three minutes.' (t=0), 'P. Two minutes.' (t=1:00),
 * 'Ilca 6. One minute.' (t=2:00).
 */
function playFlagChangeCue(row, eventRemainingSec) {
    if (!soundEnabled) return;
    if (flagAnnounced[row.id]) return;
    flagAnnounced[row.id] = true;
    const cueSec = Math.ceil(eventRemainingSec);
    const m = Math.round(cueSec / 60);
    const total = (NUM_WORDS[m] || String(m)) + (m === 1 ? ' minute' : ' minutes');
    const phrase = `${(row && row.label) || 'Start'}. ${total}`;
    if (!say(phrase)) { beep(660, 0.12); beep(660, 0.12, 0.18); }
}

/**
 * Per-flag countdown cues (bug 25 amended): EVERY flag's own sub-timer gets
 * its whole minutes, 15 seconds, 10 seconds and the last 5 seconds
 * (5, 4, 3, 2, 1) - the flag officer needs these beats to raise the next
 * flag and drop the last one. The flag-down horn at 0 is unchanged.
 */
function playRowCues(item, rem) {
    if (!soundEnabled) return;
    const cueSec = Math.ceil(rem);
    const fired = audioCues[item.id] || (audioCues[item.id] = {});
    if (fired[cueSec] || cueSec <= 0) return;
    fired[cueSec] = true;
    if (cueSec % 60 === 0) {
        cueMinute(cueSec);
    } else if (cueSec === 15 || cueSec === 10) {
        cueWarning(cueSec);
    } else if (cueSec >= 1 && cueSec <= 5) {
        cueTick(cueSec);
    }
}

function createGrid(gridIndex) {
    const container = document.getElementById('event-grids-container');
    const colorClass = getNextGridColorClass(gridIndex - 1);
    
    const grid = document.createElement('div');
    grid.className = `event-grid ${colorClass}`;
    grid.dataset.gridIndex = gridIndex;
    grid.id = `event-grid-${gridIndex}`;
    
    grid.innerHTML = `
        <div class="event-grid-header">
            <h3>Start ${gridIndex}</h3>
            <div class="grid-meta">
                <span class="grid-countdown-label">Total Countdown: </span>
                <span class="grid-timer" id="timer-grid-${gridIndex}">00:00</span>
            </div>
            <button class="btn-remove-grid" data-grid-index="${gridIndex}" title="Remove Start Sequence">✕</button>
        </div>
        <div class="flag-drop-zone" id="drop-zone-${gridIndex}" data-grid-index="${gridIndex}"></div>
    `;

    container.appendChild(grid);

    // Add event listeners for the new grid's drop zone and remove button
    const dropZone = grid.querySelector('.flag-drop-zone');
    setupDropZone(dropZone);
    
    const removeBtn = grid.querySelector('.btn-remove-grid');
    removeBtn.addEventListener('click', () => {
        if (state.isRunning) {
            alert('Cannot remove grids while race is running');
            return;
        }
        removeGrid(gridIndex);
    });
    
    return grid;
}

function removeGrid(gridIndex) {
    const grid = document.getElementById(`event-grid-${gridIndex}`);
    const dropZone = document.getElementById(`drop-zone-${gridIndex}`);
    
    if (grid && dropZone) {
        // Remove all rows in this grid's drop zone
        const rows = dropZone.querySelectorAll('.event-row');
        rows.forEach(row => {
            const rowId = row.id;
            state.sequence = state.sequence.filter(s => s.id !== rowId);
        });
        
        // Remove the grid and drop zone
        grid.remove();
        
        // Renumber remaining grids if needed (optional - could keep original numbering)
        updateGridNumbering();
        
        syncToServer();
    }
}

function updateGridNumbering() {
    // Re-number all grids to maintain sequential numbering
    const grids = document.querySelectorAll('.event-grid');
    grids.forEach((grid, index) => {
        const newIndex = index + 1;
        grid.dataset.gridIndex = newIndex;
        grid.id = `event-grid-${newIndex}`;
        
        const header = grid.querySelector('.event-grid-header h3');
        if (header) header.textContent = `Start ${newIndex}`;
        
        const dropZone = grid.querySelector('.flag-drop-zone');
        if (dropZone) {
            dropZone.id = `drop-zone-${newIndex}`;
            dropZone.dataset.gridIndex = newIndex;
        }
        
        const timer = grid.querySelector('.grid-timer');
        if (timer) timer.id = `timer-grid-${newIndex}`;
        
        const removeBtn = grid.querySelector('.btn-remove-grid');
        if (removeBtn) {
            removeBtn.dataset.gridIndex = newIndex;
            removeBtn.addEventListener('click', () => {
                if (state.isRunning) {
                    alert('Cannot remove grids while race is running');
                    return;
                }
                removeGrid(newIndex);
            });
        }
        
        // Update sequence items that live in this grid to the new index,
        // so class-start reports the same Start number as shown here
        state.sequence.forEach(item => {
            if (grid.querySelector('#' + item.id)) {
                item.grid_index = newIndex;
            }
        });
    });
}

function getCurrentGridCount() {
    return document.querySelectorAll('.event-grid').length;
}

function setupDropZone(dropZone) {
    if (!dropZone) return;
    
    dropZone.addEventListener('dragover', e => {
        if (state.isRunning) return;
        e.preventDefault();
        dropZone.style.backgroundColor = '#e8f5e9';
        dropZone.style.borderColor = '#4caf50';
    });
    
    dropZone.addEventListener('dragleave', e => {
        if (e.target === dropZone) {
            dropZone.style.backgroundColor = '#ffffff';
            dropZone.style.borderColor = '#bbb';
        }
    });
    
    dropZone.addEventListener('drop', e => {
        e.preventDefault();
        if (state.isRunning) return;
        dropZone.style.backgroundColor = '#ffffff';
        dropZone.style.borderColor = '#bbb';
        const data = JSON.parse(e.dataTransfer.getData('card-data'));
        const gridIndex = parseInt(dropZone.dataset.gridIndex) || 1;
        const rowId = 'row_' + Date.now();
        const row = createRow(rowId, data, gridIndex);
        dropZone.appendChild(row);
        state.sequence.push({
            id: rowId, label: data.label, flag_image: data.flag, secondary_flag_image: null, tertiary_flag_image: null,
            countdown_minutes: data.minutes, status: 'PENDING', grid_index: gridIndex,
            current_remaining_seconds: data.minutes * 60
        });
        syncToServer();
    });
}

// Bug 31: the RO page came up EMPTY after navigating back from a finish
// sheet (or refreshing) even though the server still holds the start
// sequence - the finish sheets keep their columns from it. Rebuild every
// grid and row from the server-rendered sequence so no flag or setting is
// lost. Runtime fields (status, remaining seconds) are NOT restored: a
// reloaded page shows the sequence ready; the countdown itself runs in the
// RO tab that pressed Start.
function restoreSequenceFromServer() {
    const items = window.INITIAL_SEQUENCE || [];
    if (!items.length || state.sequence.length) return;

    let maxGrid = 1;
    items.forEach(it => { maxGrid = Math.max(maxGrid, it.grid_index || 1); });
    for (let g = 1; g <= maxGrid; g++) {
        if (!document.getElementById('event-grid-' + g)) createGrid(g);
    }

    items.forEach(it => {
        const gridIndex = it.grid_index || 1;
        const zone = document.getElementById('drop-zone-' + gridIndex);
        if (!zone) return;
        const minutes = it.countdown_minutes || 1;
        const row = createRow(it.id, { label: it.label, flag: it.flag_image, minutes }, gridIndex);
        // Secondary + tertiary flags (up to 3 flags per start event)
        [['secondary_flag_image', '.secondary-flag-box'],
         ['tertiary_flag_image', '.tertiary-flag-box']].forEach(([field, sel]) => {
            if (it[field]) {
                const box = row.querySelector(sel);
                if (box) box.innerHTML = `<img src="${flagUrl(it[field])}" alt="Flag" style="width: 40px; height: 35px; object-fit: contain;">`;
            }
        });
        zone.appendChild(row);
        state.sequence.push({
            id: it.id, label: it.label, flag_image: it.flag_image,
            secondary_flag_image: it.secondary_flag_image || null,
            tertiary_flag_image: it.tertiary_flag_image || null,
            countdown_minutes: minutes, status: 'PENDING',
            grid_index: gridIndex, current_remaining_seconds: minutes * 60
        });
    });
}

document.addEventListener('DOMContentLoaded', () => {
    // Bug 31: rebuild the start sequence the server still holds (navigating
    // back from a station or refreshing must not lose the flags/settings)
    restoreSequenceFromServer();

    // Add refresh button handler
    const refreshBtn = document.getElementById('btn-refresh-sailwave');
    if (refreshBtn) {
        refreshBtn.addEventListener('click', refreshSailwaveData);
    }
    
    // Set up existing library cards for dragging
    document.querySelectorAll('.library-card').forEach(card => {
        card.addEventListener('dragstart', e => {
            if (state.isRunning) { e.preventDefault(); return; }
            e.dataTransfer.effectAllowed = 'copy';
            e.dataTransfer.setData('card-data', JSON.stringify({
                label: card.dataset.label, flag: card.dataset.flag, minutes: parseInt(card.dataset.minutes) || 1
            }));
        });
    });

    // Set up existing drop zones
    document.querySelectorAll('.flag-drop-zone').forEach(zone => {
        setupDropZone(zone);
    });

    // Add button for creating new grids
    const addGridBtn = document.getElementById('btn-add-grid');
    if (addGridBtn) {
        addGridBtn.addEventListener('click', () => {
            if (state.isRunning) {
                alert('Cannot add grids while race is running');
                return;
            }
            const nextIndex = getCurrentGridCount() + 1;
            createGrid(nextIndex);
        });
    }

    // Set up remove buttons for existing grids
    document.querySelectorAll('.btn-remove-grid').forEach(btn => {
        btn.addEventListener('click', () => {
            if (state.isRunning) {
                alert('Cannot remove grids while race is running');
                return;
            }
            const gridIndex = parseInt(btn.dataset.gridIndex);
            removeGrid(gridIndex);
        });
    });

    document.getElementById('btn-start').addEventListener('click', startCountdown);

    document.getElementById('btn-stop').addEventListener('click', () => {
        state.isRunning = false;
        lockUI(false);
        fetch('/execute-control', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ action: 'STOP' }) }).catch(console.error);
        updateStatusBadge('PAUSED');
    });

    document.getElementById('btn-reset').addEventListener('click', () => {
        resetAudioCues();
        state.isRunning = false;
        state.raceStartTime = null;
        state.sequence.forEach(s => { s.status = 'PENDING'; s.current_remaining_seconds = s.countdown_minutes * 60; });
        document.querySelectorAll('.event-row').forEach(row => {
            row.className = 'event-row state-pending';
            const d = row.querySelector('.live-countdown-display');
            if (d) d.textContent = '00:00';
        });
        document.querySelectorAll('.grid-timer').forEach(t => t.textContent = '00:00');
        document.getElementById('race-duration-display').textContent = '00:00:00';
        lockUI(false);
        fetch('/execute-control', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ action: 'RESET' }) }).catch(console.error);
        fetch('/api/reset-race', { method: 'POST' }).catch(console.error);
        updateStatusBadge('READY');
    });

    document.getElementById('btn-end-race').addEventListener('click', async () => {
        state.isRunning = false;
        lockUI(false);
        fetch('/execute-control', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ action: 'END_RACE' }) }).catch(console.error);
        // Kanban "export to csv failed": End Race auto-downloads both files
        // (results CSV + series template when the date has a series).
        try {
            const resp = await fetch('/api/end-race', { method: 'POST' });
            const data = await resp.json();
            if (data.status === 'success' && data.race_id) {
                triggerDownload(`/api/export-race-csv?race_id=${data.race_id}`);
                triggerDownload(`/api/export-series-template?race_id=${data.race_id}`);
                // Step 2: End Race choice - Review or Reset (same behaviour
                // on every End Race button, both pages). A race with no
                // recorded results shows a plain "no results" note instead.
                showEndRaceChoice(data.race_id, data.has_results, {
                    onReview: (rid) => openRacePicker('review', { preselect: rid }),
                    onAbandon: async (rid) => {
                        // RO decision 2026-12-30: 'Race Abandoned' at End Race -
                        // save the status, then reset for the next race
                        try {
                            await markRaceAbandoned(rid);
                        } catch (e) {
                            console.error('Mark abandoned failed:', e);
                            alert('Could not save the abandoned status - please try again.');
                            return;
                        }
                        document.getElementById('btn-reset').click();
                    },
                    onReset: () => document.getElementById('btn-reset').click()
                });
            }
        } catch (e) {
            console.error('Auto export after End Race failed:', e);
        }
        updateStatusBadge('ENDED');
    });

    // Step 2: end-of-day review + reviewed-CSV import + Sailwave export
    // (shared race picker in racepicker.js)
    const btnReview = document.getElementById('btn-review');
    if (btnReview) btnReview.addEventListener('click', () => openRacePicker('review'));
    wireImportReviewedButton('btn-import-reviewed', 'import-reviewed-file');
    const btnExportSailwave = document.getElementById('btn-export-sailwave');
    if (btnExportSailwave) btnExportSailwave.addEventListener('click', () => openRacePicker('export'));

    // Master start time + auto-start (kanban "Master time clock not working"):
    // the server renders the stored values into the inputs; changes are pushed
    // back via /update-settings so they survive a page reload/restart.
    const masterStartInput = document.getElementById('master-start-input');
    const masterStartAutoBox = document.getElementById('master-start-auto');
    if (masterStartInput) {
        if (masterStartInput.value) state.masterStartTime = masterStartInput.value;
        masterStartInput.addEventListener('change', e => {
            state.masterStartTime = e.target.value;
            fetch('/update-settings', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ master_start_time: state.masterStartTime })
            }).catch(console.error);
        });
    }
    if (masterStartAutoBox) {
        state.masterStartAuto = masterStartAutoBox.checked;
        masterStartAutoBox.addEventListener('change', e => {
            state.masterStartAuto = e.target.checked;
            fetch('/update-settings', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ master_start_auto: state.masterStartAuto })
            }).catch(console.error);
        });
    }

    // Sound on/off toggle (Feature 6) - remembered between sessions
    const soundBtn = document.getElementById('btn-sound');
    function updateSoundBtn() {
        if (soundBtn) soundBtn.textContent = soundEnabled ? '🔊 Sound On' : '🔇 Sound Off';
    }
    if (soundBtn) {
        updateSoundBtn();
        soundBtn.addEventListener('click', () => {
            soundEnabled = !soundEnabled;
            localStorage.setItem('fm_sound_enabled', soundEnabled ? 'on' : 'off');
            ensureAudioContext();
            updateSoundBtn();
            if (soundEnabled) cueMinute(60);  // audible confirmation
        });
    }

    // Display mode toggle buttons
    document.getElementById('btn-mode-flags').addEventListener('click', () => setDisplayMode('flags'));
    document.getElementById('btn-mode-both').addEventListener('click', () => setDisplayMode('both'));
    document.getElementById('btn-mode-number').addEventListener('click', () => setDisplayMode('number'));

    updateClock();
    setInterval(updateClock, 1000);
    setInterval(updateCountdown, 100);
    setInterval(syncRaceDurationFromServer, 1000);
    syncRaceDurationFromServer();
    // Bug 4: one End Race anywhere stops the timers on every page
    setInterval(syncRaceStateFromServer, 500);
});

/**
 * Sync the RACE DURATION display from the server's authoritative elapsed-time endpoint
 * (same source Finish Sheet uses). This keeps both pages showing the same time and
 * ensures the duration survives page reloads/navigation and freezes correctly at race end.
 */
function syncRaceDurationFromServer() {
    fetch('/api/get-elapsed-time').then(r => r.json()).then(data => {
        if (data.status === 'success') {
            const totalSeconds = data.elapsed_seconds;
            const hh = Math.floor(totalSeconds / 3600);
            const mm = Math.floor((totalSeconds % 3600) / 60);
            const ss = totalSeconds % 60;
            document.getElementById('race-duration-display').textContent =
                `${String(hh).padStart(2, '0')}:${String(mm).padStart(2, '0')}:${String(ss).padStart(2, '0')}`;
        }
    }).catch(() => {});
}

/**
 * Bug 4: Start / End Race / Reset are ONE shared control across every page.
 * The RO page mirrors the server's control state:
 * - ENDED from any page -> stop this page's countdown/timers, STATE: ENDED.
 * - RUNNING from any page (RO flag machine OR a finish sheet's Start Race
 *   manual backup) -> STATE: RUNNING.
 * - READY after a reset -> STATE: READY.
 */
let raceEndedSynced = false;
let lastSyncedStatus = null;
function syncRaceStateFromServer() {
    fetch('/api/race-status').then(r => r.json()).then(data => {
        const ended = !!data.race_ended || data.fm_status === 'ENDED';
        // A race counts as RUNNING whichever start button created it -
        // race_id is the truth for manual-backup starts (bug 4 regression
        // 2026-10-23: the finish-sheet Start Race left fm_status READY and
        // the RO page showed READY while the race was live).
        const raceActive = !!data.race_id && !ended;
        const serverState = ended ? 'ENDED'
            : (data.fm_status === 'RUNNING' || raceActive) ? 'RUNNING'
            : (data.fm_status === 'PAUSED' ? 'PAUSED' : 'READY');
        if (ended && !raceEndedSynced) {
            raceEndedSynced = true;
            state.isRunning = false;      // stops the countdown tick + all sub-timers
            resetAudioCues();
            lockUI(false);
        } else if (!ended && raceEndedSynced && serverState === 'READY') {
            raceEndedSynced = false;
        } else if (ended) {
            raceEndedSynced = true;
        }
        // Bug 31: resume a countdown that was running when the page was left
        // or reloaded. The server remembers when Start was pressed (epoch
        // ms), so the clock CONTINUES from the real elapsed time instead of
        // resetting. The first tick catches up silently and re-fires any
        // class start that completed while the page was away, backdated to
        // its true crossing time (the server keeps the first start it
        // recorded, so nothing duplicates).
        if (!state.isRunning && !state.raceStartTime && data.fm_countdown_started_ms
                && data.fm_status === 'RUNNING' && !ended && state.sequence.length) {
            state.isRunning = true;
            state.raceStartTime = data.fm_countdown_started_ms;
            state.catchUpTick = true;
            lockUI(true);
        }
        // Mirror the shared STATE badge so every page shows the same state
        if (serverState !== lastSyncedStatus) {
            updateStatusBadge(serverState);
        }
    }).catch(() => {});
}

function setDisplayMode(mode) {
    fetch('/set-display-mode', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ mode: mode })
    }).then(r => r.json()).then(data => {
        if (data.status === 'success') {
            document.querySelectorAll('.btn-mode').forEach(b => b.classList.remove('active'));
            document.getElementById(`btn-mode-${mode}`).classList.add('active');
        }
    }).catch(console.error);
}

function createRow(rowId, data, gridIndex) {
    const row = document.createElement('div');
    row.id = rowId;
    row.className = 'event-row state-pending';
    row.dataset.rowId = rowId;
    row.draggable = true;
    row.innerHTML = `
        <div class="event-row-col col-primary-flag">
            <div class="drag-handle">⋮⋮</div>
            <div class="flag-preview-box">
                <img src="${flagUrl(data.flag)}" alt="${data.label}" style="width: 40px; height: 35px; object-fit: contain;">
            </div>
        </div>
        <div class="event-row-col col-secondary-flag">
            <div class="secondary-flag-box" data-row-id="${rowId}" draggable="false" style="width: 50px; height: 40px; background: #ddd; border: 2px dashed #999; border-radius: 4px; display: flex; align-items: center; justify-content: center; font-size: 12px; color: #666; cursor: copy;">
                <span>+Flag</span>
            </div>
        </div>
        <div class="event-row-col col-tertiary-flag">
            <div class="tertiary-flag-box" data-row-id="${rowId}" draggable="false" style="width: 50px; height: 40px; background: #ddd; border: 2px dashed #999; border-radius: 4px; display: flex; align-items: center; justify-content: center; font-size: 12px; color: #666; cursor: copy;">
                <span>+Flag</span>
            </div>
        </div>
        <div class="event-row-col col-metadata">
            <div class="class-label">${data.label}</div>
            <div class="status-badge">state-pending</div>
        </div>
        <div class="event-row-col col-timer">
            <div style="display: flex; align-items: center; gap: 8px;">
                <div class="live-countdown-display" style="font-family: monospace; font-size: 20px; font-weight: bold; color: #f59e0b; min-width: 50px;">00:00</div>
                <div style="display: flex; flex-direction: column; gap: 3px;">
                    <input type="number" class="minutes-editor" value="${data.minutes}" min="1" data-row-id="${rowId}" style="width: 50px; padding: 4px; font-size: 12px;">
                    <span style="font-size: 11px; color: #94a3b8;">mins</span>
                </div>
            </div>
            <button class="btn-remove-card" data-row-id="${rowId}" style="position: absolute; right: 0; top: 50%; transform: translateY(-50%); background: none; border: none; color: #ef4444; font-size: 20px; cursor: pointer; opacity: 0.7;">✕</button>
        </div>
    `;
    row.querySelector('.minutes-editor').addEventListener('change', e => {
        let m = parseInt(e.target.value);
        if (m < 1 || isNaN(m)) { m = 1; e.target.value = 1; }
        const item = state.sequence.find(s => s.id === rowId);
        if (item) { item.countdown_minutes = m; item.current_remaining_seconds = m * 60; }
    });
    row.querySelector('.btn-remove-card').addEventListener('click', () => {
        if (state.isRunning) return;
        row.remove();
        state.sequence = state.sequence.filter(s => s.id !== rowId);
        syncToServer();
    });

    // Secondary/tertiary flag box drop handlers (up to 3 flags per row)
    row.querySelectorAll('.secondary-flag-box, .tertiary-flag-box').forEach(box => {
        const flagField = box.classList.contains('tertiary-flag-box') ? 'tertiary_flag_image' : 'secondary_flag_image';
        box.addEventListener('dragover', e => {
            e.preventDefault();
            e.stopPropagation();
            e.dataTransfer.dropEffect = 'copy';
            box.style.backgroundColor = '#90caf9';
            box.style.borderColor = '#1976d2';
        });
        box.addEventListener('dragleave', e => {
            e.stopPropagation();
            box.style.backgroundColor = '#ddd';
            box.style.borderColor = '#999';
        });
        box.addEventListener('drop', e => {
            e.preventDefault();
            e.stopPropagation();
            box.style.backgroundColor = '#ddd';
            box.style.borderColor = '#999';
            try {
                const cardData = e.dataTransfer.getData('card-data');
                if (!cardData) {
                    console.warn('No card data in drop');
                    return;
                }
                const d = JSON.parse(cardData);
                const item = state.sequence.find(s => s.id === rowId);
                if (item) {
                    item[flagField] = d.flag;
                    box.innerHTML = `<img src="${flagUrl(d.flag)}" alt="Flag" style="width: 40px; height: 35px; object-fit: contain;">`;
                    syncToServer();
                }
            } catch (err) {
                console.error('Flag drop failed:', err);
            }
        });
    });

    row.addEventListener('dragstart', e => {
        if (state.isRunning) { e.preventDefault(); return; }
        e.dataTransfer.effectAllowed = 'move';
        e.dataTransfer.setData('reorder-row', rowId);
    });
    row.addEventListener('dragover', e => { if (state.isRunning) return; e.preventDefault(); e.dataTransfer.dropEffect = 'move'; });
    row.addEventListener('drop', e => {
        if (state.isRunning) return;
        e.preventDefault();
        const sr = e.dataTransfer.getData('reorder-row');
        if (sr) { const srow = document.getElementById(sr); if (srow && srow.parentNode === row.parentNode) { row.parentNode.insertBefore(srow, row); syncToServer(); } }
    });
    return row;
}

/**
 * Start the countdown (Start button AND the master-clock auto-start both use
 * this, so an automatic start behaves exactly like pressing Start).
 */
function startCountdown() {
    if (state.isRunning || state.sequence.length === 0) return;
    resetAudioCues();
    state.isRunning = true;
    state.raceStartTime = Date.now();
    // Do NOT preset row 0's status to ACTIVE here: the flag-change
    // announcement (bug 25) fires when the countdown tick sees a row go
    // PENDING -> ACTIVE. Presetting it hides that transition, so the
    // opening 'flag. Total time.' never speaks. The tick runs within
    // 100ms and flips it anyway.
    state.sequence[0].grid_index = state.sequence[0].grid_index || 1;
    syncToServer();
    fetch('/update-status', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ active_id: state.sequence[0].id, grid_index: state.sequence[0].grid_index })
    }).catch(console.error);
    fetch('/execute-control', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ action: 'START', countdown_started_ms: state.raceStartTime })
    }).catch(console.error);
    updateStatusBadge('RUNNING');
    lockUI(true);
}

function updateCountdown() {
    if (!state.isRunning || !state.raceStartTime) return;
    const e = Math.floor((Date.now() - state.raceStartTime) / 1000);
    // Bug 31: first tick after a resume (page reloaded mid-countdown) -
    // flags that went up/down while the page was away must NOT blast all
    // their horns and announcements at once; the visual state and the class
    // starts still catch up (starts are idempotent on the server).
    const catchUp = !!state.catchUpTick;
    let hasAnyActive = false;
    
    // SEQUENTIAL across grids: Start 1's rows run first, then Start 2's rows begin
    // only once Start 1 is fully complete. Single shared cumulative clock, ordered
    // by grid_index (grid 1 before grid 2), preserving each grid's internal row order.
    const orderedSequence = state.sequence.slice().sort((a, b) => (a.grid_index || 1) - (b.grid_index || 1));
    
    // Rows that went ACTIVE on this very tick = a flag was just RAISED. The
    // flag-change announcement speaks now (flag name + event time remaining)
    // and the row's own coinciding minute call is suppressed so it doesn't
    // talk over the announcement.
    const justRaisedRows = new Set();
    
    let cum = 0;
    orderedSequence.forEach(it => {
        const dur = it.countdown_minutes * 60, start = cum, end = cum + dur, rem = Math.max(0, end - e);
        const os = it.status;
        it.status = e < start ? 'PENDING' : e < end ? 'ACTIVE' : 'CLEAR';
        it.current_remaining_seconds = it.status === 'PENDING' ? dur : it.status === 'ACTIVE' ? rem : 0;
        if (it.status === 'ACTIVE' || it.status === 'PENDING') hasAnyActive = true;
        if (os !== 'ACTIVE' && it.status === 'ACTIVE') {
            justRaisedRows.add(it.id);
            fetch('/update-status', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ active_id: it.id, grid_index: it.grid_index }) }).catch(console.error);
        }
        if (os !== 'CLEAR' && it.status === 'CLEAR') {
            if (!catchUp) cueHorn();  // flag down - the RO hears the sub-timer finish
            // A sub-timer completed. The class START is the end of the start
            // event's FULL flag sequence (class flag, +P, D flag...), so only
            // notify the Finish Sheet when the LAST row of this grid completes.
            // One POST with ALL the grid's flags: the server records a start for
            // each boat class it recognises and ignores signal flags (p.png, Dflag).
            const grid = it.grid_index || 1;
            const gridRows = orderedSequence.filter(r => (r.grid_index || 1) === grid);
            const lastOfGrid = gridRows[gridRows.length - 1];
            if (lastOfGrid && lastOfGrid.id === it.id) {
                const flags = [];
                gridRows.forEach(r => {
                    if (r.flag_image) flags.push(r.flag_image);
                    if (r.secondary_flag_image) flags.push(r.secondary_flag_image);
                    if (r.tertiary_flag_image) flags.push(r.tertiary_flag_image);
                });
                // Bug 31: send the TRUE crossing time (the row's scheduled
                // end on the countdown clock). On a normal tick it is 'now'
                // within 100ms; catching up after a reload it backdates
                // starts that completed while the page was away.
                fetch('/api/class-start', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ flag_images: flags, sequence_number: grid, started_at_ms: state.raceStartTime + end * 1000 }) }).catch(console.error);
            }
        }
        const re = document.getElementById(it.id);
        if (re) {
            re.className = `event-row state-${it.status.toLowerCase()}`;
            const de = re.querySelector('.live-countdown-display');
            if (de) { const mm = Math.floor(it.current_remaining_seconds / 60), ss = it.current_remaining_seconds % 60; de.textContent = `${String(mm).padStart(2, '0')}:${String(ss).padStart(2, '0')}`; }
        }
        cum = end;
    });
    
    // Per-grid "Total Countdown" display: time remaining until that grid's own rows
    // are all complete, accounting for the wait while earlier grids are still running.
    // Bug 25 (per RO diagram): every flag RAISE announces the flag name + the
    // event time remaining at that moment ('Ilca 6. Three minutes.' ->
    // 'P. Two minutes.' -> 'Ilca 6. One minute.'); the 15s / 10s / last-5s
    // ticks then run against EACH flag's own sub-timer so the flag officer
    // can drop the flag on the beat. Horn at flag-down unchanged.
    const grids = {}; orderedSequence.forEach(it => { const g = it.grid_index || 1; if (!grids[g]) grids[g] = []; grids[g].push(it); });
    let ag = null, at = 0;
    Object.entries(grids).forEach(([gi, rs]) => {
        let tot = 0, hap = false, active = false;
        rs.forEach(r => { if (r.status === 'ACTIVE' || r.status === 'PENDING') { tot += r.current_remaining_seconds || r.countdown_minutes * 60; hap = true; } if (r.status === 'ACTIVE') active = true; });
        if (active) {
            rs.forEach(r => {
                if (r.status !== 'ACTIVE') return;
                if (justRaisedRows.has(r.id)) {
                    // Flag just raised: 'P. Two minutes.' (flag + event time
                    // remaining), then suppress this row's coinciding minute
                    // call so it doesn't talk over the announcement.
                    if (!catchUp) playFlagChangeCue(r, tot);
                    const fired = audioCues[r.id] || (audioCues[r.id] = {});
                    fired[Math.ceil(r.current_remaining_seconds)] = true;
                    return;
                }
                if (!catchUp) playRowCues(r, r.current_remaining_seconds);
            });
        }
        const te = document.getElementById(`timer-grid-${gi}`);
        if (te) { const mm = Math.floor(tot / 60), ss = tot % 60; te.textContent = `${String(mm).padStart(2, '0')}:${String(ss).padStart(2, '0')}`; }
        if (hap && ag === null) { ag = parseInt(gi); at = Math.max(0, Math.ceil(tot / 60)); }
    });
    if (hasAnyActive && ag !== null) {
        fetch('/update-status', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ grid_index: ag }) }).catch(console.error);
        fetch('/update-live-timer', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ live_timer: String(at) }) }).catch(console.error);
    } else if (!hasAnyActive) {
        fetch('/update-live-timer', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ live_timer: '0' }) }).catch(console.error);
    }
    // Bug 31: the catch-up tick is over - normal ticks speak their cues again
    state.catchUpTick = false;
}

// Master-clock auto-start (kanban "Master time clock not working"): with
// "Auto-start" ticked and a Master Start Time set, the sequence starts by
// itself when the system clock reaches that time - the pre-rewrite behaviour
// (the old 1s clock tick compared HH:MM against the input and fired the start).
// Fires at most once per clock minute (lastAutoStartKey) and only while the
// shared state is READY with a sequence built and no countdown running.
let lastAutoStartKey = null;
function updateClock() {
    const n = new Date(), hh = String(n.getHours()).padStart(2, '0'), mm = String(n.getMinutes()).padStart(2, '0'), ss = String(n.getSeconds()).padStart(2, '0');
    document.getElementById('live-system-clock').textContent = `${hh}:${mm}:${ss}`;
    if (state.masterStartAuto && !state.isRunning && !state.raceStartTime
            && state.sequence.length
            && (!lastSyncedStatus || lastSyncedStatus === 'READY')
            && state.masterStartTime
            && `${hh}:${mm}` === state.masterStartTime) {
        const key = `${n.getFullYear()}-${n.getMonth()}-${n.getDate()} ${hh}:${mm}`;
        if (lastAutoStartKey !== key) {
            lastAutoStartKey = key;
            startCountdown();
        }
    }
}

function updateStatusBadge(st) {
    const b = document.getElementById('global-status-badge');
    b.textContent = `STATE: ${st}`;
    b.className = `badge status-${st.toLowerCase()}`;
    lastSyncedStatus = st;   // the poller mirrors the server state through this
}

function lockUI(lk) {
    document.querySelectorAll('.flag-drop-zone').forEach(z => { z.style.pointerEvents = lk ? 'none' : 'auto'; z.style.opacity = lk ? '0.6' : '1'; });
    document.querySelectorAll('.event-row').forEach(r => {
        const h = r.querySelector('.drag-handle'), rb = r.querySelector('.btn-remove-card'), ri = r.querySelector('.minutes-editor');
        if (h) { h.style.opacity = lk ? '0.3' : '1'; h.style.cursor = lk ? 'not-allowed' : 'row-resize'; }
        if (rb) { rb.style.opacity = lk ? '0.3' : '0.7'; rb.disabled = lk; }
        if (ri) { ri.disabled = lk; ri.style.cursor = lk ? 'not-allowed' : 'text'; }
        r.draggable = !lk;
    });
    // Also disable add/remove grid buttons when locked
    const addBtn = document.getElementById('btn-add-grid');
    if (addBtn) addBtn.disabled = lk;
    document.querySelectorAll('.btn-remove-grid').forEach(btn => {
        btn.disabled = lk;
        btn.style.opacity = lk ? '0.3' : '0.7';
    });
}

function syncToServer() {
    const seq = Array.from(document.querySelectorAll('.event-row')).map(r => state.sequence.find(s => s.id === r.dataset.rowId)).filter(Boolean);
    fetch('/update-sequence', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ sequence: seq }) }).catch(console.error);
}