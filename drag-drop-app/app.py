"""
Session 4: Finish Sheet v1.1 - Race Officer Control + Sailor Tracking
Runs on localhost:5000 with Flag Machine and Finish Sheet integrated
"""
import os
import re
import json
import sqlite3
import threading
import time
from datetime import datetime
from flask import Flask, render_template, request, jsonify

app = Flask(__name__)

# Serializes race auto-creation and roster locking: simultaneous class-start
# POSTs (multi-flag start event) must not each create their own race (bug 21).
RACE_STATE_LOCK = threading.Lock()

# ==================== TEST RECORDING (bug reproduction) ====================
# Records the API calls produced by UI button clicks so a race-day session can
# be replayed instantly (scripts/replay_race.py) without waiting for countdowns.
# Toggle from the browser:
#   start: http://localhost:5000/api/test/record?action=start
#   stop:  http://localhost:5000/api/test/record?action=stop
RECORDING_DIR = os.path.join(os.path.dirname(__file__), 'tempref')
RECORDING_PATH = os.path.join(RECORDING_DIR, 'recording.jsonl')
RECORD_NOISE = {
    '/api/display-state', '/api/race-status', '/api/get-elapsed-time',
    '/api/sailors-registry', '/api/sailors-for-onwater',
    '/api/refresh-sailwave-status', '/api/test/record',
    '/update-status', '/update-live-timer',  # 100ms countdown pollers
}
recording_state = {'active': False}
recording_lock = threading.Lock()

@app.before_request
def _capture_request():
    """Grab the raw request body while it's still readable (for recording)."""
    if recording_state['active'] and request.path not in RECORD_NOISE \
            and not request.path.startswith('/static'):
        request._record_body = request.get_data(as_text=True)
    return None

@app.after_request
def _log_recorded_request(response):
    """Append each captured request to the recording as one JSON line."""
    if recording_state['active'] and getattr(request, '_record_body', None) is not None:
        try:
            with recording_lock:  # dev server is threaded - serialize appends
                with open(RECORDING_PATH, 'a', encoding='utf-8') as f:
                    f.write(json.dumps({
                        't': datetime.now().isoformat(),
                        'method': request.method,
                        'path': request.path,
                        'body': request._record_body,
                        'status': response.status_code,
                    }) + '\n')
        except OSError:
            pass
    return response

@app.route('/api/test/record')
def test_record_toggle():
    """Start/stop recording of UI API calls (for instant replay later)."""
    action = request.args.get('action', 'status')
    if action == 'start':
        os.makedirs(RECORDING_DIR, exist_ok=True)
        with open(RECORDING_PATH, 'w', encoding='utf-8') as f:
            pass  # truncate for a fresh recording
        recording_state['active'] = True
        return jsonify({"status": "recording", "path": RECORDING_PATH})
    if action == 'stop':
        recording_state['active'] = False
        return jsonify({"status": "stopped", "path": RECORDING_PATH})
    return jsonify({
        "status": "recording" if recording_state['active'] else "idle",
        "path": RECORDING_PATH,
    })

DB_PATH = 'score.db'
FLAGS_FOLDER = os.path.join(os.path.dirname(__file__), 'static', 'flags')
# Flags are split into classflags/ and signalflags/ (2026-10-16) so a preparatory
# signal flag (p.png, blue peter) can never be confused with a boat class flag
# (pclass.png, P Class). The flat folder is honoured as a legacy fallback so an
# old extract without the subfolders keeps working.
CLASS_FLAGS_SUBDIR = 'classflags'
SIGNAL_FLAGS_SUBDIR = 'signalflags'
FLAG_EXTENSIONS = ('.png', '.jpg', '.jpeg', '.svg')

def _scan_flag_folders():
    """Return {group: [bare filenames]} for every flag image on disk.
    Groups: 'class' and 'signal' when the split folders exist; with no
    subfolders (legacy layout) all flat files report as 'class'."""
    groups = {}
    for sub, group in ((CLASS_FLAGS_SUBDIR, 'class'), (SIGNAL_FLAGS_SUBDIR, 'signal')):
        path = os.path.join(FLAGS_FOLDER, sub)
        if os.path.isdir(path):
            files = [f for f in os.listdir(path)
                     if f.lower().endswith(FLAG_EXTENSIONS)
                     and os.path.isfile(os.path.join(path, f))]
            if files:
                groups[group] = files
    if not groups and os.path.isdir(FLAGS_FOLDER):
        flat = [f for f in os.listdir(FLAGS_FOLDER)
                if f.lower().endswith(FLAG_EXTENSIONS)
                and os.path.isfile(os.path.join(FLAGS_FOLDER, f))]
        if flat:
            groups['class'] = flat
    return groups

def flag_url(filename):
    """Resolve a bare flag filename to its URL: classflags/ then signalflags/
    subfolder, else the legacy flat path. Bare filenames stay in the DB and
    the start sequence, so class matching and recorded sessions are unaffected."""
    if not filename:
        return None
    for sub in (CLASS_FLAGS_SUBDIR, SIGNAL_FLAGS_SUBDIR):
        if os.path.exists(os.path.join(FLAGS_FOLDER, sub, filename)):
            return f'/static/flags/{sub}/{filename}'
    return f'/static/flags/{filename}'
SAILWAVE_DB_FOLDER = r'C:\Users\Public\Documents\Sailwave\Flagmachine_database'

# ==================== RACE CALENDAR (regatta/series naming) ====================

CALENDAR_MONTHS = {'jan': 1, 'feb': 2, 'mar': 3, 'apr': 4, 'may': 5, 'jun': 6,
                   'jul': 7, 'aug': 8, 'sep': 9, 'oct': 10, 'nov': 11, 'dec': 12}
# A calendar row counts as racing when one of these appears in the event name
CALENDAR_RACING_WORDS = ('racing', 'regatt', 'series', 'points race', 'mark foy',
                         'club sailing', 'club race')
# ... unless one of these does (training, coaching, admin, social)
CALENDAR_EXCLUDE_WORDS = ('coaching', 'learn to sail', 'lts', 'training', 'meeting',
                          'committee', 'open day', 'working bee', 'rigging',
                          'planning', 'first aid', 'optisail', 'school holiday',
                          'no sailing', 'no hyc', 'info session', 'muster',
                          'powerboat', 'end of term', 'icebreaker', 'refresher')


def find_calendar_file():
    """Locate the HYC race calendar workbook (HYC Calendar*.xlsx): first in
    the APP folder - the calendar ships with the app and is the copy the club
    maintains (2026-12-30 directive: all files come from the app directory,
    so the RO's fixed calendar is the one actually read) - then the Sailwave
    database folder as fallback (bug 29: the Dell once had no calendar in its
    Sailwave folder, so every export silently lost its series name)."""
    for folder in (os.path.dirname(os.path.abspath(__file__)), SAILWAVE_DB_FOLDER):
        try:
            files = [f for f in os.listdir(folder)
                     if f.lower().startswith('hyc calendar') and f.lower().endswith('.xlsx')]
        except OSError:
            continue
        if files:
            return os.path.join(folder, sorted(files)[0])
    return None


def _xlsx_rows(xlsx_path):
    """Yield (date_text, time_text, event) per worksheet row. Stdlib-only
    xlsx reader (zip + XML) so no extra dependency is needed."""
    import zipfile
    import xml.etree.ElementTree as ET
    M = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'
    with zipfile.ZipFile(xlsx_path) as z:
        shared = []
        if 'xl/sharedStrings.xml' in z.namelist():
            root = ET.fromstring(z.read('xl/sharedStrings.xml'))
            for si in root.findall(f'{{{M}}}si'):
                shared.append(''.join(t.text or '' for t in si.iter(f'{{{M}}}t')))
        sheets = sorted(n for n in z.namelist()
                        if re.match(r'xl/worksheets/sheet[0-9]+[.]xml', n))
        if not sheets:
            return []
        root = ET.fromstring(z.read(sheets[0]))
        rows = []
        for row in root.iter(f'{{{M}}}row'):
            vals = []
            for c in row.findall(f'{{{M}}}c'):
                v = c.find(f'{{{M}}}v')
                val = v.text if v is not None else ''
                if c.get('t') == 's' and val != '':
                    val = shared[int(val)]
                vals.append(val or '')
            while len(vals) < 3:
                vals.append('')
            rows.append(vals[:3])
        return rows


def _parse_calendar_date(text):
    """'Wed 14 Oct 26' -> date(2026, 10, 14). Date ranges ('Mon 25 - Fri 29
    Jan 27') and TBC rows return None - they are never club racing events."""
    if not text:
        return None
    m = re.match(r'^(?:Mon|Tues|Wed|Thurs|Fri|Sat|Sun)[a-z]*\s+(\d{1,2})\s+([A-Za-z]+)\s+(\d{2})$',
                 text.strip())
    if not m:
        return None
    mon = m.group(2)[:3].lower()
    if mon not in CALENDAR_MONTHS:
        return None
    try:
        return datetime(2000 + int(m.group(3)), CALENDAR_MONTHS[mon], int(m.group(1))).date()
    except ValueError:
        return None


def _parse_calendar_time(val):
    """Calendar time cell -> (hour, minute). Excel stores times of day as a
    fraction of 24h (0.75 = 18:00); text cells look like '16:30-19:30'.
    Returns None when there is no usable time."""
    if val is None:
        return None
    s = str(val).strip()
    if not s:
        return None
    try:
        frac = float(s)
        if 0 < frac < 1:
            mins = round(frac * 24 * 60)
            return (mins // 60) % 24, mins % 60
    except ValueError:
        pass
    m = re.match(r'(\d{1,2}):(\d{2})', s)
    if m:
        return int(m.group(1)), int(m.group(2))
    return None


_CALENDAR_EVENTS_CACHE = {}


def _calendar_events_by_date(calendar_path=None):
    """date -> event name for EVERY racing date in the calendar. Same rules
    as the single-date lookup: non-racing rows are skipped, and the latest
    start-time row of a day wins (Wednesday rule: the 18:00 Twilight row
    beats any earlier row of the same day). One xlsx parse for all dates,
    so series race numbering can look up every race with one read.
    Cached per (path, mtime) so /api/races does not re-parse the workbook
    once per race."""
    path = calendar_path or find_calendar_file()
    if not path or not os.path.exists(path):
        return {}
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        mtime = None
    key = (path, mtime)
    if key in _CALENDAR_EVENTS_CACHE:
        return _CALENDAR_EVENTS_CACHE[key]
    events = {}
    current_date = None  # empty date cells inherit the previous row's date
    for date_text, time_text, event in _xlsx_rows(path):
        d = _parse_calendar_date(date_text)
        if d:
            current_date = d
        ev = (event or '').strip()
        if not ev or not current_date:
            continue
        low = ev.lower()
        if any(w in low for w in CALENDAR_EXCLUDE_WORDS):
            continue
        if not any(w in low for w in CALENDAR_RACING_WORDS):
            continue
        t = _parse_calendar_time(time_text)
        prev = events.get(current_date)
        # latest start time wins (None = no usable time, always loses)
        if prev is None or (t is not None and (prev[1] is None or t > prev[1])):
            events[current_date] = (ev, t)
    result = {d: ev for d, (ev, t) in events.items()}
    _CALENDAR_EVENTS_CACHE[key] = result
    return result


def _calendar_racing_dates(calendar_path=None):
    """[(date, event_name, (hour, minute)), ...] for every racing date in the
    calendar, sorted by date. Unlike _calendar_events_by_date this keeps the
    scheduled start time - needed for the series import template."""
    path = calendar_path or find_calendar_file()
    if not path or not os.path.exists(path):
        return []
    events = {}
    current_date = None
    for date_text, time_text, event in _xlsx_rows(path):
        d = _parse_calendar_date(date_text)
        if d:
            current_date = d
        ev = (event or '').strip()
        if not ev or not current_date:
            continue
        low = ev.lower()
        if any(w in low for w in CALENDAR_EXCLUDE_WORDS):
            continue
        if not any(w in low for w in CALENDAR_RACING_WORDS):
            continue
        t = _parse_calendar_time(time_text)
        prev = events.get(current_date)
        if prev is None or (t is not None and (prev[1] is None or t > prev[1])):
            events[current_date] = (ev, t)
    return sorted((d, ev, t) for d, (ev, t) in events.items())


def get_calendar_event_for_date(target_date, calendar_path=None):
    """Return the regatta/series name for a date from the HYC race calendar,
    or None when the calendar/file/date has no racing event.

    Wednesday rule (agreed with the RO): only the Twilight race (from 6pm)
    is picked, never the earlier training/coaching session - the latest
    start time wins, so the 18:00 Twilight row beats any earlier row of
    the same day."""
    return _calendar_events_by_date(calendar_path).get(target_date)


def _race_date(race_id):
    """The calendar-matching date of a race: its earliest recorded start
    (class or open), falling back to today."""
    conn = get_db_connection()
    c = conn.cursor()
    c.execute('''SELECT MIN(start_time) FROM (
                     SELECT MIN(start_time) AS start_time FROM race_class_starts WHERE race_id = ?
                     UNION ALL
                     SELECT MIN(start_time) AS start_time FROM race_open_starts WHERE race_id = ?
                 )''', (race_id, race_id))
    row = c.fetchone()
    conn.close()
    if row and row[0]:
        try:
            return datetime.fromisoformat(row[0]).date()
        except ValueError:
            pass
    return datetime.now().date()


def _race_ordinal_of_day(race_id, race_date):
    """1-based position of this race among the day's started races (by
    earliest recorded start), so multi-race days (e.g. the three Saturday
    races) get distinct export filenames - R2, R3... after the first."""
    conn = get_db_connection()
    c = conn.cursor()
    c.execute('''
        SELECT r.race_id AS rid, MIN(s.start_time) AS st
        FROM races r
        JOIN (
            SELECT race_id, start_time FROM race_class_starts
            UNION ALL
            SELECT race_id, start_time FROM race_open_starts
        ) s ON s.race_id = r.race_id
        GROUP BY r.race_id
    ''')
    same_day = []
    for row in c.fetchall():
        if not row['st']:
            continue
        try:
            if datetime.fromisoformat(row['st']).date() == race_date:
                same_day.append(row['rid'])
        except ValueError:
            continue
    conn.close()
    same_day.sort()
    try:
        return same_day.index(race_id) + 1
    except ValueError:
        return 1


def _series_race_number(race_id):
    """Sailwave race number of this race WITHIN its series: incremental
    across the whole series (e.g. Twilight Series runs R1, R2, R3... every
    Wednesday over the weeks), NOT per day. Every started race whose date
    maps to the same calendar series counts, ordered by earliest recorded
    start - so numbers stay stable as new races are added. Returns None
    when the race's date has no calendar series."""
    events = _calendar_events_by_date()
    race_date = _race_date(race_id)
    series = events.get(race_date)
    if not series:
        return None
    conn = get_db_connection()
    c = conn.cursor()
    c.execute('''
        SELECT r.race_id AS rid, MIN(s.start_time) AS st
        FROM races r
        JOIN (
            SELECT race_id, start_time FROM race_class_starts
            UNION ALL
            SELECT race_id, start_time FROM race_open_starts
        ) s ON s.race_id = r.race_id
        GROUP BY r.race_id
    ''')
    same_series = []
    for row in c.fetchall():
        if not row['st']:
            continue
        try:
            d = datetime.fromisoformat(row['st']).date()
        except ValueError:
            continue
        if events.get(d) == series:
            same_series.append((row['st'], row['rid']))
    conn.close()
    same_series.sort()
    for number, (_, rid) in enumerate(same_series, 1):
        if rid == race_id:
            return number
    return None


def _calendar_race_labels(event_name):
    """Intended series race numbers for a calendar day, parsed from the event
    name's parenthetical list: 'A Series (4, 5, 6) club racing' -> [4, 5, 6].
    The club calendar labels each series day with the race numbers that day's
    races carry in Sailwave (2026-12-30). Returns None when the event name
    carries no numeric list."""
    m = re.search(r'\(([^)]*)\)', event_name or '')
    if not m:
        return None
    nums = [int(p) for p in (x.strip() for x in m.group(1).split(',')) if p.isdigit()]
    return nums or None


def _export_race_number(race_id, race_date=None):
    """Sailwave RaceNo for exports and the /api/races list. When the race
    date's calendar event carries a label list ('A Series (4, 5, 6) club
    racing'), the day's races in start order take those numbers in order;
    races beyond the list continue from the last label. Abandoned races
    (RO decision 2026-12-30) number normally like any other race.
    Without labels, fall back to the series-continuous number, then the
    race-of-day ordinal."""
    race_date = race_date or _race_date(race_id)
    event = get_calendar_event_for_date(race_date)
    labels = _calendar_race_labels(event) if event else None
    if labels:
        ordinal = _race_ordinal_of_day(race_id, race_date)
        if ordinal <= len(labels):
            return labels[ordinal - 1]
        return labels[-1] + (ordinal - len(labels))
    return _series_race_number(race_id) or _race_ordinal_of_day(race_id, race_date)


def _export_filename(event_name, race_id, race_date, ordinal=1):
    """CSV filename named by regatta/series + matched date (feature 6).
    The suffix is the race's number within the series (R2, R3...) - or the
    race-of-day number when the date has no calendar series - so the day's
    races never overwrite each other in the downloads folder."""
    if event_name:
        safe = re.sub(r'[<>:"/\\|?*]', '', event_name).strip()
        safe = re.sub(r'\s+', ' ', safe)
        suffix = f' R{ordinal}' if ordinal > 1 else ''
        return f'{safe}{suffix} {race_date.strftime("%d-%m-%Y")}.csv'
    return f'race_{race_id}_results.csv'

def get_db_connection():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def init_finishsheet_tables():
    """Initialize finish sheet database tables."""
    conn = get_db_connection()
    c = conn.cursor()
    
    c.execute('''CREATE TABLE IF NOT EXISTS boat_classes (
        class_id     INTEGER PRIMARY KEY AUTOINCREMENT,
        class_name   TEXT UNIQUE NOT NULL,
        flag_image   TEXT,
        color_hex    TEXT DEFAULT '#0369a1',
        created_at   TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )''')
    
    c.execute('''CREATE TABLE IF NOT EXISTS races (
        race_id INTEGER PRIMARY KEY AUTOINCREMENT,
        start_time TEXT,
        end_time TEXT,
        status TEXT DEFAULT 'READY',
        class_groups TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )''')
    
    # Backward-compat: add end_time column if races table pre-existed without it
    c.execute("PRAGMA table_info(races)")
    race_columns = [col[1] for col in c.fetchall()]
    if 'end_time' not in race_columns:
        c.execute('ALTER TABLE races ADD COLUMN end_time TEXT')
    
    # sail_no is deliberately NOT unique: one sailor commonly races several
    # classes with the SAME sail number (Ilca 4/6/7 share a number). Uniqueness
    # is per CLASS and enforced by add/edit-sailor (see migrate_sail_no_shared_across_classes).
    c.execute('''CREATE TABLE IF NOT EXISTS sailors (
        uid TEXT PRIMARY KEY,
        sailor_name TEXT,
        short_name TEXT,
        sail_no TEXT,
        boat_class TEXT,
        handicap REAL,
        seed INTEGER,
        class_id INTEGER,
        FOREIGN KEY(class_id) REFERENCES boat_classes(class_id)
    )''')
    
    c.execute('''CREATE TABLE IF NOT EXISTS race_sailors (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        race_id INTEGER,
        uid TEXT,
        lap_count INTEGER DEFAULT 0,
        finish_time TEXT,
        placement INTEGER,
        code TEXT,
        FOREIGN KEY(race_id) REFERENCES races(race_id),
        FOREIGN KEY(uid) REFERENCES sailors(uid)
    )''')

    # Backward-compat: add code column if race_sailors pre-existed without it
    c.execute("PRAGMA table_info(race_sailors)")
    rs_columns = [col[1] for col in c.fetchall()]
    if 'code' not in rs_columns:
        c.execute('ALTER TABLE race_sailors ADD COLUMN code TEXT')

    # Backward-compat: races.abandoned (RO decision 2026-12-30: a legitimate
    # racing status - e.g. wind dropped mid-race). REPLACES the earlier
    # 'excluded' flag, which only handled old test data. Abandoned races are
    # recorded and labelled but number and export normally.
    c.execute("PRAGMA table_info(races)")
    r_columns = [col[1] for col in c.fetchall()]
    if 'abandoned' not in r_columns:
        if 'excluded' in r_columns:
            c.execute('ALTER TABLE races RENAME COLUMN excluded TO abandoned')
        else:
            c.execute('ALTER TABLE races ADD COLUMN abandoned INTEGER DEFAULT 0')
    if 'finalised_at' not in r_columns:
        # Step 2 (RO decision 2026-12-30): NULL = provisional; set when the
        # RO review import finalises the race
        c.execute('ALTER TABLE races ADD COLUMN finalised_at TEXT')

    # Step 2 audit (RO decision 2026-12-30): last-edited date stamp per
    # race_sailors row, set whenever the RO review import writes that row
    c.execute("PRAGMA table_info(race_sailors)")
    rs_columns2 = [col[1] for col in c.fetchall()]
    if 'last_edited' not in rs_columns2:
        c.execute('ALTER TABLE race_sailors ADD COLUMN last_edited TEXT')
    
    c.execute('''CREATE TABLE IF NOT EXISTS lap_records (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        race_id INTEGER,
        uid TEXT,
        lap_number INTEGER,
        timestamp TEXT,
        FOREIGN KEY(race_id) REFERENCES races(race_id),
        FOREIGN KEY(uid) REFERENCES sailors(uid)
    )''')
    
    c.execute('''CREATE TABLE IF NOT EXISTS race_class_starts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        race_id INTEGER NOT NULL,
        class_id INTEGER NOT NULL,
        start_time TEXT NOT NULL,
        sequence_number INTEGER DEFAULT 1,
        source TEXT DEFAULT 'flag_machine',
        FOREIGN KEY(race_id) REFERENCES races(race_id),
        FOREIGN KEY(class_id) REFERENCES boat_classes(class_id),
        UNIQUE(race_id, class_id)
    )''')
    
    # Open Category start per race (race_class_starts.class_id is NOT NULL,
    # so the open fleet's start lives in its own table)
    c.execute('''CREATE TABLE IF NOT EXISTS race_open_starts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        race_id INTEGER NOT NULL UNIQUE,
        start_time TEXT NOT NULL,
        sequence_number INTEGER DEFAULT 1,
        source TEXT DEFAULT 'flag_machine',
        FOREIGN KEY(race_id) REFERENCES races(race_id)
    )''')
    
    # Class-to-station assignments for the multi-station finish sheet (feature 4).
    # class_key: 'c<class_id>' for a class column, 'open' for Open Category.
    # Server-truth, kept for the whole day (across races) until toggled again.
    c.execute('''CREATE TABLE IF NOT EXISTS class_station_assignments (
        class_key TEXT PRIMARY KEY,
        station INTEGER NOT NULL,
        updated_at TEXT
    )''')
    
    # Per-station capture log for the Step Back feature (feature 4): every
    # lap/finish is logged with the station that captured it, so each screen
    # reverses only its own most recent action. Nothing is hard-deleted -
    # undone actions stay in the log so Restore can re-apply them with the
    # ORIGINAL timestamp.
    c.execute('''CREATE TABLE IF NOT EXISTS capture_actions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        race_id INTEGER NOT NULL,
        uid TEXT NOT NULL,
        action TEXT NOT NULL,
        station INTEGER,
        timestamp TEXT NOT NULL,
        lap_number INTEGER,
        ref_id INTEGER,
        undone INTEGER DEFAULT 0,
        undone_at TEXT,
        FOREIGN KEY(race_id) REFERENCES races(race_id),
        FOREIGN KEY(uid) REFERENCES sailors(uid)
    )''')
    
    # Backward-compat: add sequence_number column if it doesn't exist
    c.execute("PRAGMA table_info(race_class_starts)")
    race_class_columns = [col[1] for col in c.fetchall()]
    if 'sequence_number' not in race_class_columns:
        c.execute('ALTER TABLE race_class_starts ADD COLUMN sequence_number INTEGER DEFAULT 1')
    
    conn.commit()
    conn.close()


def migrate_sail_no_shared_across_classes():
    """Kanban "check sailor editing": the old schema had `sail_no TEXT UNIQUE`,
    but one sailor commonly races SEVERAL classes with the SAME sail number
    (Ilca 4/6/7 share a number). Setting a second class entry to the shared
    number (e.g. John Ilca 6 -> 224440 while John Ilca 7 already has it) died
    with an uncaught IntegrityError (HTTP 500) and the RO saw no message - the
    edit "could not be made". Rebuild the sailors table WITHOUT the unique
    constraint on sail_no; duplicates within ONE class are rejected by
    add-sailor / edit-sailor with a friendly message instead.

    Idempotent: no-op when no unique index on sail_no alone exists. All rows
    and columns are preserved (the table is rebuilt from its own PRAGMA
    table_info, following the CREATE-new/COPY/DROP/RENAME pattern)."""
    conn = get_db_connection()
    c = conn.cursor()
    try:
        c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='sailors'")
        if not c.fetchone():
            return False
        unique_sail_no = False
        for idx in c.execute('PRAGMA index_list(sailors)').fetchall():
            if idx['unique']:
                icols = [r['name'] for r in
                         c.execute('PRAGMA index_info("%s")' % idx['name']).fetchall()]
                if icols == ['sail_no']:
                    unique_sail_no = True
        if not unique_sail_no:
            return False
        defs = []
        for col in c.execute('PRAGMA table_info(sailors)').fetchall():
            d = '"%s" %s' % (col['name'], col['type'] or 'TEXT')
            if col['notnull']:
                d += ' NOT NULL'
            if col['dflt_value'] is not None:
                d += ' DEFAULT %s' % col['dflt_value']
            if col['pk']:
                d += ' PRIMARY KEY'
            defs.append(d)
        c.execute('CREATE TABLE sailors_migrated (%s)' % ', '.join(defs))
        c.execute('INSERT INTO sailors_migrated SELECT * FROM sailors')
        c.execute('DROP TABLE sailors')
        c.execute('ALTER TABLE sailors_migrated RENAME TO sailors')
        conn.commit()
        print('[schema] sailors.sail_no UNIQUE constraint removed - a sail '
              'number may be shared across classes (Ilca 4/6/7), unique per class')
        return True
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


init_finishsheet_tables()
migrate_sail_no_shared_across_classes()

def reconcile_sailor_class_ids():
    """Re-sync sailors.class_id with boat_classes, matched by boat_class name
    (case-insensitive). Fixes stale class_id values (e.g. left behind by an
    older Sailwave import) that would otherwise place sailors in the wrong
    finish-sheet class column. Sailors whose boat_class has no matching
    boat class get class_id NULL, which groups them into the Open Category.
    Idempotent - only updates rows where class_id currently disagrees."""
    conn = get_db_connection()
    c = conn.cursor()
    c.execute('''
        UPDATE sailors
        SET class_id = (
            SELECT bc.class_id FROM boat_classes bc
            WHERE LOWER(bc.class_name) = LOWER(sailors.boat_class)
        )
        WHERE class_id IS NOT (
            SELECT bc.class_id FROM boat_classes bc
            WHERE LOWER(bc.class_name) = LOWER(sailors.boat_class)
        )
    ''')
    fixed = c.rowcount
    conn.commit()
    conn.close()
    if fixed:
        print(f"[registry] Reconciled class_id for {fixed} sailor(s)")

reconcile_sailor_class_ids()

# Some classes are known by a different flag filename than their class name
FLAG_NAME_ALIASES = {
    '37': 'farr3point7.png',  # '3.7' class -> Farr 3.7 flag
}

def reconcile_class_flag_images():
    """Scan the CLASS flag folder at startup and repair boat_classes.flag_image.
    For each boat class whose flag_image is NULL or does not exactly match
    a file in the flags folder, try to find an image whose name matches the
    class name (normalized: lowercase, ignore spaces/punctuation).
    Classes with no matching image keep flag_image NULL - their sailors
    group into the Open Category until a flag is added."""
    # Only class flags are scanned (plus the legacy flat folder): signal
    # flags (p.png, Dflag, ...) must never attach to a boat class.
    files = _scan_flag_folders().get('class', [])
    if not files:
        return

    def norm(s):
        return re.sub(r'[^a-z0-9]', '', s.lower())

    files_by_norm = {norm(os.path.splitext(f)[0]): f for f in files}

    conn = get_db_connection()
    c = conn.cursor()
    c.execute('SELECT class_id, class_name, flag_image FROM boat_classes')
    fixed = 0
    for row in c.fetchall():
        fi = row['flag_image']
        if fi and fi in files:
            continue  # current flag exists on disk - leave it alone
        key = norm(row['class_name'])
        match = files_by_norm.get(key) or FLAG_NAME_ALIASES.get(key)
        if match:
            c.execute('UPDATE boat_classes SET flag_image = ? WHERE class_id = ?',
                      (match, row['class_id']))
            fixed += 1
            print(f"[flags] {row['class_name']}: flag_image -> {match}")
    conn.commit()
    conn.close()
    if fixed:
        print(f"[flags] Repaired flag images for {fixed} class(es)")


def find_class_flag_image(class_name):
    """Best-match CLASS flag image for a class name, or None. Only the class
    flag folder is considered (signal flags can never attach to a boat
    class), and openclass.png can never be a boat class flag - Open Category
    is a virtual column, not a class."""
    files = _scan_flag_folders().get('class', [])

    def norm(s):
        return re.sub(r'[^a-z0-9]', '', s.lower())

    files_by_norm = {norm(os.path.splitext(f)[0]): f for f in files}
    key = norm(class_name)
    match = files_by_norm.get(key) or FLAG_NAME_ALIASES.get(key)
    if match and norm(os.path.splitext(match)[0]) == 'openclass':
        return None
    return match


def ensure_boat_class_id(c, class_name):
    """Look up a boat class by name (case-insensitive) on an open cursor,
    creating it when missing (with its class flag when one exists on disk).
    add/edit-sailor use this so a manually added class never strands its
    sailors in Open Category (bugs 33/34: 'Ilca 4' sailors had class_id NULL
    because no boat_classes row existed)."""
    class_name = (class_name or '').strip()
    if not class_name:
        return None
    row = c.execute('SELECT class_id FROM boat_classes WHERE LOWER(class_name) = LOWER(?)',
                    (class_name,)).fetchone()
    if row:
        return row['class_id']
    flag_image = find_class_flag_image(class_name)
    c.execute('INSERT INTO boat_classes (class_name, flag_image, color_hex) VALUES (?, ?, ?)',
              (class_name, flag_image, '#0369a1'))
    print(f"[classes] created '{class_name}' (flag: {flag_image or 'none'})")
    return c.lastrowid


def repair_missing_boat_classes():
    """Create boat_classes rows for sailor boat_class values that have none
    (bugs 33/34). Manually added sailors (add/edit sailor on the sheet) and
    tidied rosters can reference classes that were never created, so the RO
    can drag the class flag (e.g. ilca4.png) into a start event and it
    matches NO class - no column is created and the sailors' class_id stays
    NULL, grouping them into Open Category. Every distinct sailor boat_class
    gets a class row (flag image auto-matched from the class flag folder)
    and the sailors are linked to it. Classes with no flag image keep their
    sailors in Open Category, which is correct: no flag = no start."""
    conn = get_db_connection()
    c = conn.cursor()
    c.execute("SELECT DISTINCT boat_class FROM sailors "
              "WHERE boat_class IS NOT NULL AND TRIM(boat_class) <> ''")
    names = [r['boat_class'].strip() for r in c.fetchall()]
    created = 0
    linked = 0
    for name in names:
        row = c.execute('SELECT class_id FROM boat_classes WHERE LOWER(class_name) = LOWER(?)',
                        (name,)).fetchone()
        if row:
            class_id = row['class_id']
        else:
            flag_image = find_class_flag_image(name)
            c.execute('INSERT INTO boat_classes (class_name, flag_image, color_hex) '
                      'VALUES (?, ?, ?)', (name, flag_image, '#0369a1'))
            class_id = c.lastrowid
            created += 1
            print(f"[classes] created '{name}' (flag: {flag_image or 'none'})")
        linked += c.execute(
            'UPDATE sailors SET class_id = ? '
            'WHERE class_id IS NULL AND LOWER(boat_class) = LOWER(?)',
            (class_id, name)).rowcount
    conn.commit()
    conn.close()
    if created or linked:
        print(f"[classes] repair: {created} class(es) created, {linked} sailor(s) linked")


reconcile_class_flag_images()
repair_missing_boat_classes()

def get_dynamic_asset_library():
    """Flag library for the RO picker: CLASS FLAGS first, then SIGNAL FLAGS,
    so the class/signal split is visible on screen (no P vs P-Class
    confusion). Each asset carries the bare filename (flag_image - used for
    all class matching and recorded sessions) plus its resolved flag_url."""
    assets = []
    for group in ('class', 'signal'):
        for filename in _scan_flag_folders().get(group, []):
            base_name, _ = os.path.splitext(filename)
            clean_label = base_name.replace('_', ' ').replace('-', ' ').title()
            # RO hotfix 2026-10-16: every row in a start event defaults to 1 minute
            default_minutes = 1
            assets.append({
                "label": clean_label,
                "flag_image": filename,
                "flag_url": flag_url(filename),
                "group": group,
                "default_minutes": default_minutes
            })
    return assets

app_state = {
    "master_start_time": "11:30",
    # Kanban "Master time clock not working": when True, the RO page
    # auto-starts the sequence when the system clock reaches master_start_time
    # (the pre-rewrite behaviour, restored 2026-11-05 - now opt-in via the
    # "Auto-start" checkbox next to the time input).
    "master_start_auto": False,
    "status": "READY",
    "race_duration": "00:00:00",
    "active_grid": None,
    "sequence": [],
    "display_mode": "flags",
    "race_id": None,
    "race_start_timestamp": None,
    "class_start_times": {},
    "open_start_time": None,
    "race_ended": False,
    "race_end_timestamp": None,
    # Bug 31: when the RO pressed Start (epoch ms) so a reloaded RO page can
    # RESUME the countdown instead of resetting it; None = no countdown running
    "fm_countdown_started_ms": None,
    "sheet_version": 1
}

def _end_race_internal():
    """Shared logic: stop all timers, record end_time on the race, freeze state.
    Called from both Flag Machine's End Race button and Finish Sheet's End Race button.
    Idempotent - safe to call multiple times.
    """
    race_id = app_state.get('race_id')
    if not race_id or app_state.get('race_ended'):
        return
    
    now_iso = datetime.now().isoformat()
    conn = get_db_connection()
    c = conn.cursor()
    c.execute('UPDATE races SET end_time = ?, status = ? WHERE race_id = ?', (now_iso, 'ENDED', race_id))
    conn.commit()
    conn.close()
    
    app_state['race_ended'] = True
    app_state['race_end_timestamp'] = now_iso

def get_active_class_ids_from_sequence():
    """Return the set of class_ids whose flag_image appears anywhere in the
    current Flag Machine Start Sequence (any grid). Case-insensitive match.
    """
    flag_images = set()
    for item in app_state.get('sequence', []):
        # Match ALL flags in the start event: primary + secondary + tertiary
        # (multiple classes can share one start, e.g. Ilca 6 + Ilca 7)
        for fi in (item.get('flag_image'), item.get('secondary_flag_image'), item.get('tertiary_flag_image')):
            if fi:
                flag_images.add(fi)
    if not flag_images:
        return set()
    
    conn = get_db_connection()
    c = conn.cursor()
    ids = set()
    for fi in flag_images:
        c.execute('SELECT class_id FROM boat_classes WHERE LOWER(flag_image) = LOWER(?)', (fi,))
        row = c.fetchone()
        if row:
            ids.add(row['class_id'])
    conn.close()
    return ids


def get_class_sequence_mapping():
    """Return a dict mapping class_id to sequence_number based on current Flag Machine sequence.
    For classes in the current sequence, use their grid_index as sequence_number.
    For classes that have already started (in race_class_starts), use their stored sequence_number.
    """
    mapping = {}
    
    # First, get sequence numbers from race_class_starts for classes that have already started
    race_id = app_state.get('race_id')
    if race_id:
        conn = get_db_connection()
        c = conn.cursor()
        c.execute('SELECT class_id, sequence_number FROM race_class_starts WHERE race_id = ?', (race_id,))
        for row in c.fetchall():
            if row['class_id'] is not None:
                mapping[row['class_id']] = row['sequence_number']
        conn.close()
    
    # Then, get sequence numbers from current Flag Machine sequence for classes that haven't started
    conn = get_db_connection()
    c = conn.cursor()
    for item in app_state.get('sequence', []):
        grid_index = item.get('grid_index', 1)
        # Match ALL flags in the start event: primary + secondary + tertiary
        for flag_image in (item.get('flag_image'), item.get('secondary_flag_image'), item.get('tertiary_flag_image')):
            if not flag_image:
                continue
            c.execute('SELECT class_id FROM boat_classes WHERE LOWER(flag_image) = LOWER(?)', (flag_image,))
            row = c.fetchone()
            if row and row['class_id'] not in mapping:  # Don't override already-started classes
                mapping[row['class_id']] = grid_index
    conn.close()
    
    return mapping

OPEN_FLAG_NAMES = {'openclass'}


def open_flag_in_sequence():
    """True if an open-class flag (openclass.*) appears in the current Flag
    Machine sequence (primary or secondary slot). When present, the RO
    controls when the Open Category starts: it activates when that start
    event fires. Without an open flag, the Open Category activates with the
    race's first start."""
    for item in app_state.get('sequence', []):
        for fi in (item.get('flag_image'), item.get('secondary_flag_image'), item.get('tertiary_flag_image')):
            if fi:
                base = os.path.splitext(os.path.basename(fi))[0].lower()
                if base in OPEN_FLAG_NAMES:
                    return True
    return False


def open_class_started():
    """Whether Open Category sailors may record laps/finishes yet."""
    if app_state.get('open_start_time'):
        return True
    if open_flag_in_sequence():
        return False
    return bool(app_state.get('race_id'))


def _race_last_activity(c, race_id):
    """Latest recorded activity time (local ISO) for a race: class starts,
    open start, laps. Used to tell a mid-race restart (minutes old, adopt it)
    from an abandoned crash (hours/days old, close it)."""
    latest = None
    c.execute('''SELECT MAX(start_time) AS t FROM race_class_starts WHERE race_id = ?''', (race_id,))
    row = c.fetchone()
    if row and row['t']:
        latest = row['t']
    c.execute('SELECT MAX(start_time) AS t FROM race_open_starts WHERE race_id = ?', (race_id,))
    row = c.fetchone()
    if row and row['t'] and (latest is None or row['t'] > latest):
        latest = row['t']
    c.execute('SELECT MAX(timestamp) AS t FROM lap_records WHERE race_id = ?', (race_id,))
    row = c.fetchone()
    if row and row['t'] and (latest is None or row['t'] > latest):
        latest = row['t']
    return latest


def recover_running_race(max_age_hours=12):
    """Bug 27: race state (race_id, class_start_times, open_start_time) is
    memory-only, so a mid-race server restart orphaned the RUNNING race -
    the finish sheet's manual Start Race then created a DUPLICATE race (24
    Oct: race 67 kept RUNNING while race 68 was started and ended), and the
    real race could never be ended or exported. Called at app start only
    (never at import - regression scripts swap DB_PATH after importing):
    - A RUNNING race with activity in the last max_age_hours is ADOPTED back
      into app_state, so End Race / laps / export all target the live race.
    - Older RUNNING races were abandoned by a crash (nobody pressed End
      Race) and are closed as ENDED so they stop blocking the new session.
    """
    conn = get_db_connection()
    c = conn.cursor()
    try:
        c.execute("SELECT race_id FROM races WHERE status = 'RUNNING' ORDER BY race_id")
        running = [row['race_id'] for row in c.fetchall()]
        if not running:
            return None
        now = datetime.now()
        adopted = None
        for race_id in running:  # newest first
            last = _race_last_activity(c, race_id)
            try:
                age_hours = ((now - datetime.fromisoformat(last)).total_seconds() / 3600
                             if last else 999)
            except ValueError:
                age_hours = 999
            if age_hours > max_age_hours:
                # Abandoned mid-race crash: close it at its last activity time
                # (frozen, like a normal End Race) instead of dragging a stale
                # race into the new session.
                c.execute('UPDATE races SET end_time = ?, status = ? WHERE race_id = ?',
                          (last or now.isoformat(), 'ENDED', race_id))
                conn.commit()
                print(f"[race {race_id}] RUNNING but stale ({age_hours:.1f}h old) - "
                      f"marked ENDED (bug 27 recovery)")
                continue
            # Recent race: adopt it back into memory so the sheet keeps
            # scoring the SAME race after the restart.
            c.execute('''SELECT class_id, start_time FROM race_class_starts
                         WHERE race_id = ?''', (race_id,))
            class_start_times = {str(row['class_id']): row['start_time']
                                for row in c.fetchall() if row['class_id'] is not None}
            c.execute('''SELECT start_time FROM race_open_starts
                         WHERE race_id = ? ORDER BY start_time LIMIT 1''', (race_id,))
            orow = c.fetchone()
            app_state['race_id'] = race_id
            app_state['race_start_timestamp'] = (
                class_start_times and min(class_start_times.values())
                or (orow['start_time'] if orow else None)
                or now.isoformat())
            app_state['class_start_times'] = class_start_times
            app_state['open_start_time'] = orow['start_time'] if orow else None
            app_state['race_ended'] = False
            app_state['race_end_timestamp'] = None
            app_state['status'] = 'RUNNING'
            adopted = race_id
            print(f"[race {race_id}] RUNNING race recovered after restart "
                  f"(bug 27) - laps/finishes/export continue this race")
        return adopted
    finally:
        conn.close()


# ==================== FLAG MACHINE ROUTES ====================

@app.route('/')
def index():
    assets = get_dynamic_asset_library()
    flag_url_map = {a['flag_image']: a['flag_url'] for a in assets}
    return render_template(
        'index.html', state=app_state,
        class_assets=[a for a in assets if a['group'] == 'class'],
        signal_assets=[a for a in assets if a['group'] == 'signal'],
        flag_url_map=flag_url_map)

@app.route('/update-sequence', methods=['POST'])
def update_sequence():
    payload = request.get_json()
    if payload and 'sequence' in payload:
        app_state['sequence'] = payload['sequence']
        return jsonify({"status": "success", "sequence": app_state['sequence']})
    return jsonify({"status": "error"}), 400

@app.route('/update-settings', methods=['POST'])
def update_settings():
    payload = request.get_json()
    if not payload:
        return jsonify({"status": "error", "message": "No payload provided"}), 400
    if 'master_start_time' in payload or 'master_start_auto' in payload:
        if 'master_start_time' in payload:
            app_state['master_start_time'] = payload['master_start_time']
        if 'master_start_auto' in payload:
            app_state['master_start_auto'] = bool(payload['master_start_auto'])
        return jsonify({"status": "success",
                        "master_start_time": app_state['master_start_time'],
                        "master_start_auto": app_state['master_start_auto']})
    if 'card_id' in payload and 'countdown_minutes' in payload:
        card_id = payload['card_id']
        try:
            mins = int(payload['countdown_minutes'])
        except ValueError:
            return jsonify({"status": "error", "message": "Invalid duration value"}), 400
        for item in app_state["sequence"]:
            if item["id"] == card_id:
                item["countdown_minutes"] = mins
                return jsonify({"status": "success", "updated": f"card_{card_id}_duration"})
        return jsonify({"status": "error", "message": "Card not found"}), 404
    return jsonify({"status": "error", "message": "Unknown adjustment target"}), 400

@app.route('/update-status', methods=['POST'])
def update_status():
    payload = request.get_json()
    if not payload:
        return jsonify({"status": "error"}), 400
    if 'status' in payload and 'active_id' not in payload:
        app_state['status'] = payload['status']
        return jsonify({"status": "success", "global_status": app_state['status']})
    if 'active_id' in payload:
        active_id = payload['active_id']
        grid_index = payload.get('grid_index')
        app_state['active_grid'] = grid_index
        for item in app_state['sequence']:
            item['status'] = "ACTIVE" if item['id'] == active_id else "PENDING"
        return jsonify({"status": "success"})
    return jsonify({"status": "error"}), 400

@app.route('/execute-control', methods=['POST'])
def execute_control():
    payload = request.get_json()
    if not payload or 'action' not in payload:
        return jsonify({"status": "error", "message": "Missing action directive"}), 400
    action = payload['action']
    if action == 'START':
        app_state['status'] = 'RUNNING'
        app_state['race_duration'] = '00:00:00'
        # Bug 31: remember when the countdown started (epoch ms, sent by the
        # RO page) so a reloaded/navigated-back RO page resumes the clock
        app_state['fm_countdown_started_ms'] = payload.get('countdown_started_ms')
    elif action == 'STOP':
        app_state['status'] = 'PAUSED'
        # Pause keeps the page's own timing; a later Start restarts the
        # countdown from zero (unchanged behaviour), so nothing to resume
        app_state['fm_countdown_started_ms'] = None
    elif action == 'RESET':
        app_state['status'] = 'READY'
        app_state['race_duration'] = '00:00:00'
        app_state['fm_countdown_started_ms'] = None
    elif action == 'END_RACE':
        app_state['status'] = 'ENDED'
        if 'duration' in payload:
            app_state['race_duration'] = payload['duration']
        app_state['fm_countdown_started_ms'] = None
        _end_race_internal()
    return jsonify({"status": "success", "current_state": app_state['status'], "race_duration": app_state['race_duration']})

@app.route('/set-display-mode', methods=['POST'])
def set_display_mode():
    payload = request.get_json()
    mode = payload.get('mode')
    if mode in ['flags', 'both', 'number']:
        app_state['display_mode'] = mode
        return jsonify({"status": "success", "display_mode": mode})
    return jsonify({"status": "error", "message": "Invalid mode"}), 400

@app.route('/display')
def outdoor_display():
    return render_template('display.html')

@app.route('/api/display-state')
def display_state():
    active_event = None
    for item in app_state.get('sequence', []):
        if item.get('status') == 'ACTIVE':
            active_event = item
            break
    display_mode = app_state.get('display_mode', 'flags')
    if active_event:
        grid_index = app_state.get('active_grid') or active_event.get('grid_index') or 1
        grid_name = f"Event Grid {grid_index}"
        return jsonify({
            "status": "RUNNING",
            "grid_name": grid_name,
            "flag_image": active_event.get('flag_image'),
            "secondary_flag_image": active_event.get('secondary_flag_image'),
            "flag_url": flag_url(active_event.get('flag_image')),
            "secondary_flag_url": flag_url(active_event.get('secondary_flag_image')),
            "live_timer": active_event.get('current_live_timer', '--:--'),
            "display_mode": display_mode
        })
    else:
        return jsonify({
            "status": "STANDBY", 
            "grid_name": "STANDBY", 
            "flag_image": "", 
            "secondary_flag_image": None,
            "flag_url": "",
            "secondary_flag_url": None,
            "live_timer": "--:--",
            "display_mode": display_mode
        })

@app.route('/update-live-timer', methods=['POST'])
def update_live_timer():
    payload = request.get_json()
    if payload and 'live_timer' in payload:
        for item in app_state.get('sequence', []):
            if item.get('status') == 'ACTIVE':
                item['current_live_timer'] = payload['live_timer']
                break
        return jsonify({"status": "success"})
    return jsonify({"status": "error"}), 400

# ==================== FINISH SHEET ROUTES ====================

@app.route('/finishsheet')
def finishsheet():
    """Render finish sheet UI for race officer scoring. The station number
    (?station=1|2, default 1) is passed to the template for the tab title;
    the JS reads the same URL parameter for the station identity."""
    station = request.args.get('station', type=int)
    if station not in (1, 2):
        station = 1
    return render_template('finishsheet.html', station=station)

def column_class_key(col):
    """Stable key for station assignment: 'c<class_id>' for a class
    column, 'open' for the Open Category column."""
    return 'open' if col.get('class_id') is None else 'c{}'.format(col['class_id'])

def get_station_assignments(ordered_columns):
    """Class->station map for the CURRENT sheet (server truth).
    Stored assignments (kept for the day, across races) win; columns with
    no stored assignment default by sheet position: the first 3 columns
    go to station 1, the remainder to station 2. Open Category counts as
    a normal (trailing) column, so it defaults to station 2 whenever
    3+ columns are on the sheet."""
    conn = get_db_connection()
    c = conn.cursor()
    c.execute('SELECT class_key, station FROM class_station_assignments')
    stored = {row['class_key']: row['station'] for row in c.fetchall()}
    conn.close()
    assignments = {}
    for idx, col in enumerate(ordered_columns):
        key = column_class_key(col)
        assignments[key] = stored.get(key, 1 if idx < 3 else 2)
    return assignments

@app.route('/api/sailors-for-onwater')
def sailors_for_onwater():
    """Get sailors for the Finish Sheet, grouped into DYNAMIC columns:
    - One column per boat class currently in the Flag Machine Start Sequence,
      ordered by sailor count descending (most sailors on the left).
    - Sailors whose class is NOT in the current sequence are bucketed into
      a trailing 'Open Category' column.
    - Only sailors marked 'racing_today' (via the registry sidebar) are included.
    - For classes that HAVE started, the roster is locked to whoever was
      signed on at that class's start moment (race_sailors). For classes that
      have NOT yet started, the list stays LIVE - reflecting registry checkbox
      changes in real time, even if a race has already been auto-created by
      another class starting.
    """
    conn = get_db_connection()
    c = conn.cursor()
    
    race_id = app_state.get('race_id')
    active_class_ids = get_active_class_ids_from_sequence()
    # A sequence that carries ANY flag (even openclass.png or a signal flag)
    # is a real start sequence: only classes whose flag is in it get a column,
    # everyone else is Open Category. Only a completely EMPTY sequence shows
    # every class grouped individually (pre-race setup view).
    sequence_has_flags = any(
        item.get('flag_image') or item.get('secondary_flag_image') or item.get('tertiary_flag_image')
        for item in app_state.get('sequence', [])
    )
    class_start_times = app_state.get('class_start_times', {})
    started_class_ids = {int(cid) for cid in class_start_times.keys()}
    
    # Get sequence number mapping for grouping classes by start sequence
    class_sequence_mapping = get_class_sequence_mapping()
    open_started = open_class_started()
    
    if race_id and started_class_ids:
        # Started classes: locked roster from race_sailors (whoever was signed on at start time)
        c.execute('''
            SELECT s.uid, s.sail_no, s.short_name, s.boat_class, s.seed, s.handicap,
                   rs.lap_count, rs.finish_time, rs.placement,
                   bc.class_id, bc.class_name, bc.flag_image, bc.color_hex,
                   rcs.sequence_number
            FROM sailors s
            JOIN race_sailors rs ON s.uid = rs.uid
            LEFT JOIN boat_classes bc ON s.class_id = bc.class_id
            LEFT JOIN race_class_starts rcs ON rcs.race_id = rs.race_id AND rcs.class_id = s.class_id
            WHERE rs.race_id = ? AND s.class_id IN ({})
            ORDER BY s.boat_class, s.seed
        '''.format(','.join('?' * len(started_class_ids))), (race_id, *started_class_ids))
        started_rows = c.fetchall()
    else:
        started_rows = []
    
    # Not-yet-started classes: LIVE from registry (racing_today), regardless of race_id.
    # Also includes sailors who signed on AFTER their class started (late sign-ons,
    # e.g. returning after boat repairs): their class is started but they are not in
    # the locked roster (race_sailors) yet, so they stay live until first lap/finish.
    # Bug 28: live rows must carry the REAL lap_count/finish_time from race_sailors
    # once the sailor has joined the roster (open-category sailors and late sign-ons
    # are ONLY ever served by this query - the started-classes query filters on
    # s.class_id, which is NULL for open sailors). A hardcoded 0 reset the on-sheet
    # lap counter on every poll/refresh, so scorers re-clicked and recorded
    # duplicate laps seconds apart (24 Oct: Gabrielle Marais, Europe/Open).
    if started_class_ids:
        c.execute('''
            SELECT s.uid, s.sail_no, s.short_name, s.boat_class, s.seed, s.handicap,
                   COALESCE(rs.lap_count, 0) as lap_count, rs.finish_time, rs.placement,
                   bc.class_id, bc.class_name, bc.flag_image, bc.color_hex,
                   NULL as sequence_number
            FROM sailors s
            LEFT JOIN boat_classes bc ON s.class_id = bc.class_id
            LEFT JOIN race_sailors rs ON rs.race_id = ? AND rs.uid = s.uid
            WHERE s.racing_today = 1
              AND (s.class_id IS NULL
                   OR s.class_id NOT IN ({})
                   OR s.uid NOT IN (SELECT uid FROM race_sailors WHERE race_id = ?))
            ORDER BY s.boat_class, s.seed
        '''.format(','.join('?' * len(started_class_ids))), (race_id, *started_class_ids, race_id))
    else:
        c.execute('''
            SELECT s.uid, s.sail_no, s.short_name, s.boat_class, s.seed, s.handicap,
                   COALESCE(rs.lap_count, 0) as lap_count, rs.finish_time, rs.placement,
                   bc.class_id, bc.class_name, bc.flag_image, bc.color_hex,
                   NULL as sequence_number
            FROM sailors s
            LEFT JOIN boat_classes bc ON s.class_id = bc.class_id
            LEFT JOIN race_sailors rs ON rs.race_id = ? AND rs.uid = s.uid
            WHERE s.racing_today = 1
            ORDER BY s.boat_class, s.seed
        ''', (race_id,))
    live_rows = c.fetchall()

    # Last lap timestamp per sailor for this race (tie-break for on-water ordering)
    last_lap_times = {}
    if race_id:
        c.execute('''
            SELECT uid, lap_number, timestamp FROM lap_records
            WHERE race_id = ? ORDER BY uid, lap_number
        ''', (race_id,))
        for lap_row in c.fetchall():
            last_lap_times[lap_row['uid']] = lap_row['timestamp']

    conn.close()
    
    rows = list(started_rows) + list(live_rows)
    
    sequence_groups = {}
    open_category_sailors = []
    
    # First, create empty groups for all classes in the current Flag Machine sequence
    # This ensures columns appear even for classes with no sailors.
    # Primary, secondary and tertiary flags all create a column (shared start).
    for item in app_state.get('sequence', []):
        grid_index = item.get('grid_index', 1)
        for flag_image in (item.get('flag_image'), item.get('secondary_flag_image'), item.get('tertiary_flag_image')):
            if not flag_image:
                continue
            conn_temp = get_db_connection()
            c_temp = conn_temp.cursor()
            c_temp.execute('SELECT class_id, class_name, flag_image, color_hex FROM boat_classes WHERE LOWER(flag_image) = LOWER(?)', (flag_image,))
            class_row = c_temp.fetchone()
            if class_row:
                class_id = class_row['class_id']
                group_key = (class_id, grid_index)
                if group_key not in sequence_groups:
                    sequence_groups[group_key] = {
                        'class_id': class_id,
                        'class_name': class_row['class_name'],
                        'flag_image': class_row['flag_image'],
                        'color_hex': class_row['color_hex'],
                        'sequence_number': grid_index,
                        'sailors': []
                    }
            conn_temp.close()
    
    for row in rows:
        class_id = row['class_id']
        start_time = class_start_times.get(str(class_id)) if class_id is not None else None
        sailor_dict = {
            'uid': row['uid'],
            'sail_no': row['sail_no'],
            'short_name': row['short_name'],
            'boat_class': row['boat_class'],
            'seed': row['seed'],
            'handicap': row['handicap'],
            'last_lap_time': last_lap_times.get(row['uid']),
            'lap_count': row['lap_count'],
            'finish_time': row['finish_time'],
            'placement': row['placement'],
            'class_id': class_id,
            'flag_image': row['flag_image'],
            'color_hex': row['color_hex'],
            'class_started': start_time is not None,
            'class_start_time': start_time,
            'open_category': False
        }
        
        # Get sequence number for this class
        sequence_number = row['sequence_number'] if row['sequence_number'] is not None else class_sequence_mapping.get(class_id, 1)
        
        # Add sequence_number to sailor dict
        sailor_dict['sequence_number'] = sequence_number
        
        # Determine if this sailor should be in a class column or open category
        # If class_id is None, always go to open category
        if class_id is None:
            sailor_dict['open_category'] = True
            sailor_dict['class_started'] = open_started
            open_category_sailors.append(sailor_dict)
        # If there are active classes in the sequence, only include classes that are in the sequence
        elif active_class_ids and class_id in active_class_ids:
            # Group by class + sequence for sequence-aware display
            group_key = (class_id, sequence_number)
            if group_key not in sequence_groups:
                sequence_groups[group_key] = {
                    'class_id': class_id,
                    'class_name': row['class_name'],
                    'flag_image': row['flag_image'],
                    'color_hex': row['color_hex'],
                    'sequence_number': sequence_number,
                    'sailors': []
                }
            sequence_groups[group_key]['sailors'].append(sailor_dict)
        # If the sequence is completely EMPTY (no flags at all), show all classes
        # grouped by class only (pre-race setup view). A sequence that has flags
        # but no class flag (open-only / signal-only) sends everyone to Open
        # Category below - otherwise an open-flag start would never match a
        # column and the stations could not activate at the start.
        elif not sequence_has_flags:
            # When no flags in sequence, group by class only (original behavior)
            group_key = (class_id, 1)  # Use sequence 1 for all
            if group_key not in sequence_groups:
                sequence_groups[group_key] = {
                    'class_id': class_id,
                    'class_name': row['class_name'],
                    'flag_image': row['flag_image'],
                    'color_hex': row['color_hex'],
                    'sequence_number': 1,
                    'sailors': []
                }
            sequence_groups[group_key]['sailors'].append(sailor_dict)
        else:
            # Class exists but not in current sequence - goes to open category
            sailor_dict['open_category'] = True
            sailor_dict['class_started'] = open_started
            open_category_sailors.append(sailor_dict)
    
    # Order sequence-class columns: by sequence number first, then by sailor count (most on left within same sequence)
    ordered_columns = sorted(sequence_groups.values(), key=lambda g: (g.get('sequence_number', 1), -len(g['sailors'])))
    
    if open_category_sailors:
        ordered_columns.append({
            'class_id': None,
            'class_name': 'Open Category',
            'flag_image': 'openclass.png',
            'color_hex': '#64748b',
            'sequence_number': 0,  # Open category has no sequence
            'sailors': open_category_sailors
        })
    
    # Multi-station finish sheet (feature 4): assign every column to a
    # station (stored toggle assignments win; default = first 3 columns
    # to station 1, remainder to station 2). A ?station=1/2 request
    # returns only that station's columns; without the parameter all
    # columns are returned (station=None).
    assignments = get_station_assignments(ordered_columns)
    for col in ordered_columns:
        col['class_key'] = column_class_key(col)
        col['station'] = assignments[col['class_key']]
    
    station = request.args.get('station', type=int)
    if station in (1, 2):
        ordered_columns = [col for col in ordered_columns if col['station'] == station]
    
    return jsonify({
        "status": "success",
        "columns": ordered_columns,
        "station": station,
        "assignments": assignments
    })

@app.route('/api/assign-class-station', methods=['POST'])
def assign_class_station():
    """Move a class column to the other station (finish-sheet column
    header toggle). Server-truth and kept for the whole day, across
    races, until toggled again. Bumping assignments_version makes every
    station's 500ms poller re-render its columns sub-second."""
    payload = request.get_json() or {}
    class_key = payload.get('class_key')
    try:
        station = int(payload.get('station'))
    except (TypeError, ValueError):
        station = 0
    if not class_key or station not in (1, 2):
        return jsonify({"status": "error",
                        "message": "class_key and station (1 or 2) required"}), 400
    conn = get_db_connection()
    c = conn.cursor()
    c.execute('''INSERT INTO class_station_assignments (class_key, station, updated_at)
                 VALUES (?, ?, ?)
                 ON CONFLICT(class_key) DO UPDATE
                 SET station = excluded.station, updated_at = excluded.updated_at''',
              (class_key, station, datetime.now().isoformat()))
    conn.commit()
    conn.close()
    # Bump the sheet version so every station's poller re-renders.
    app_state['sheet_version'] = app_state.get('sheet_version', 1) + 1
    return jsonify({"status": "success", "class_key": class_key, "station": station})

@app.route('/api/sailors-registry')
def sailors_registry():
    """Return the full sailor fleet with racing_today flag for the registry sidebar."""
    conn = get_db_connection()
    c = conn.cursor()
    c.execute('''
        SELECT uid, sailor_name, short_name, sail_no, boat_class, handicap, seed, racing_today
        FROM sailors
        ORDER BY racing_today ASC, boat_class ASC, short_name ASC
    ''')
    rows = c.fetchall()
    conn.close()
    
    sailors = [dict(row) for row in rows]
    return jsonify({"status": "success", "sailors": sailors})

@app.route('/api/toggle-racing', methods=['POST'])
def toggle_racing():
    """Mark/unmark a sailor as racing today (registry checkbox)."""
    payload = request.get_json() or {}
    uid = payload.get('uid')
    racing_today = 1 if payload.get('racing_today') else 0
    
    if not uid:
        return jsonify({"status": "error", "message": "uid required"}), 400
    
    conn = get_db_connection()
    c = conn.cursor()
    c.execute('UPDATE sailors SET racing_today = ? WHERE uid = ?', (racing_today, uid))
    conn.commit()
    conn.close()
    return jsonify({"status": "success"})

@app.route('/api/add-sailor', methods=['POST'])
def add_sailor():
    """Add a new sailor to the registry. UID is optional - auto-generated as
    SL-<sail_no> (Sailwave convention), suffixed -2/-3... if already taken."""
    payload = request.get_json() or {}
    uid = (payload.get('uid') or '').strip()
    sailor_name = (payload.get('sailor_name') or '').strip()
    short_name = (payload.get('short_name') or '').strip()
    sail_no = (payload.get('sail_no') or '').strip()
    boat_class = (payload.get('boat_class') or '').strip()
    handicap = payload.get('handicap', 1.0)
    seed = payload.get('seed', 0)
    
    if not sailor_name or not sail_no:
        return jsonify({"status": "error", "message": "Sailor Name and Sail No are required"}), 400
    
    conn = get_db_connection()
    c = conn.cursor()
    
    # A sail number must be unique WITHIN A CLASS, but one sailor may race
    # several classes with the SAME number (common across Ilca 4/6/7) - so a
    # duplicate only counts when the class matches too (kanban "check sailor
    # editing": sail_no is no longer globally UNIQUE in the schema).
    c.execute('SELECT uid, short_name FROM sailors WHERE sail_no = ? AND LOWER(boat_class) = LOWER(?)',
              (sail_no, boat_class or ''))
    dup_sail = c.fetchone()
    if dup_sail:
        conn.close()
        return jsonify({"status": "error",
                        "message": f"Sail number {sail_no} is already in the registry for "
                                   f"{boat_class} ({dup_sail['short_name']}, UID {dup_sail['uid']}). "
                                   f"Sign them on from the list instead of adding again - clear the "
                                   f"search box if you cannot see them. (The same number in a "
                                   f"DIFFERENT class is fine - add the other boat.)"}), 400
    
    if uid:
        c.execute('SELECT short_name FROM sailors WHERE uid = ?', (uid,))
        if c.fetchone():
            conn.close()
            return jsonify({"status": "error",
                            "message": f"UID '{uid}' already exists. Leave the UID box blank "
                                       f"and one will be chosen automatically."}), 400
    else:
        base = f'SL-{sail_no}'
        uid = base
        n = 2
        while c.execute('SELECT 1 FROM sailors WHERE uid = ?', (uid,)).fetchone():
            uid = f'{base}-{n}'
            n += 1
    
    try:
        # Get-or-create the class (bugs 33/34): a class typed here that does
        # not exist yet is created immediately with its class flag, so the
        # sailor can never be stranded classless in Open Category.
        class_id = ensure_boat_class_id(c, boat_class) if boat_class else None

        c.execute('''
            INSERT INTO sailors (uid, sailor_name, short_name, sail_no, boat_class, handicap, seed, class_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ''', (uid, sailor_name, short_name, sail_no, boat_class, float(handicap or 1.0), int(seed or 0), class_id))
        conn.commit()
        conn.close()
        return jsonify({"status": "success"})
    except sqlite3.IntegrityError:
        conn.close()
        return jsonify({"status": "error", "message": f"A sailor with UID '{uid}' already exists"}), 400

@app.route('/api/edit-sailor/<uid>', methods=['PUT'])
def edit_sailor(uid):
    """Edit an existing sailor's details."""
    payload = request.get_json() or {}
    sailor_name = (payload.get('sailor_name') or '').strip()
    short_name = (payload.get('short_name') or '').strip()
    sail_no = (payload.get('sail_no') or '').strip()
    boat_class = (payload.get('boat_class') or '').strip()
    handicap = payload.get('handicap', 1.0)
    seed = payload.get('seed', 0)
    
    if not sailor_name or not short_name or not sail_no or not boat_class:
        return jsonify({"status": "error", "message": "All fields required"}), 400
    
    conn = get_db_connection()
    c = conn.cursor()
    # Get-or-create the class (bugs 33/34) - see add_sailor
    class_id = ensure_boat_class_id(c, boat_class)

    # Same rule as add-sailor: the number must be unique within the class, but
    # MAY be shared with this sailor's other classes (Ilca 4/6/7 share a number
    # - kanban "check sailor editing"). Reject only a same-class collision with
    # a friendly message instead of an uncaught IntegrityError 500.
    c.execute('SELECT uid, short_name FROM sailors WHERE sail_no = ? AND LOWER(boat_class) = LOWER(?) AND uid != ?',
              (sail_no, boat_class or '', uid))
    dup_sail = c.fetchone()
    if dup_sail:
        conn.close()
        return jsonify({"status": "error",
                        "message": f"Sail number {sail_no} is already used by "
                                   f"{dup_sail['short_name']} in {boat_class}. The same number may be "
                                   f"shared across DIFFERENT classes (e.g. Ilca 4/6/7), but not twice "
                                   f"in one class."}), 400

    try:
        c.execute('''
            UPDATE sailors
            SET sailor_name=?, short_name=?, sail_no=?, boat_class=?, handicap=?, seed=?, class_id=?
            WHERE uid=?
        ''', (sailor_name, short_name, sail_no, boat_class, float(handicap or 1.0), int(seed or 0), class_id, uid))
        conn.commit()
    except sqlite3.IntegrityError:
        conn.rollback()
        conn.close()
        return jsonify({"status": "error",
                        "message": f"Could not save: a database constraint rejected the change "
                                   f"(sail number '{sail_no}'?)."}), 400
    conn.close()
    return jsonify({"status": "success"})

@app.route('/api/delete-sailor/<uid>', methods=['DELETE'])
def delete_sailor(uid):
    """Remove a sailor from the registry."""
    conn = get_db_connection()
    c = conn.cursor()
    c.execute('DELETE FROM sailors WHERE uid=?', (uid,))
    conn.commit()
    conn.close()
    return jsonify({"status": "success"})

@app.route('/api/start-race', methods=['POST'])
def start_race():
    """Manual backup: Start a new race with selected sailors, starting ALL classes immediately."""
    conn = get_db_connection()
    c = conn.cursor()
    
    payload = request.get_json()
    selected_sailors = payload.get('selected_sailors', [])
    
    try:
        # Create race record if none active (locked - bug 21)
        with RACE_STATE_LOCK:
            race_id = app_state.get('race_id')
            if not race_id:
                c.execute('INSERT INTO races (status) VALUES (?)', ('RUNNING',))
                conn.commit()
                race_id = c.lastrowid
                app_state['race_id'] = race_id
                app_state['race_start_timestamp'] = datetime.now().isoformat()
        
        # If no explicit selection passed, default to all sailors marked racing_today
        if not selected_sailors:
            c.execute('SELECT uid FROM sailors WHERE racing_today = 1')
            selected_sailors = [r['uid'] for r in c.fetchall()]
        
        # Add sailors to race (skip if already present)
        for uid in selected_sailors:
            c.execute('''
                SELECT id FROM race_sailors WHERE race_id = ? AND uid = ?
            ''', (race_id, uid))
            if not c.fetchone():
                c.execute('''
                    INSERT INTO race_sailors (race_id, uid, lap_count, placement)
                    VALUES (?, ?, 0, NULL)
                ''', (race_id, uid))
        conn.commit()
        
        # Manual backup override: start ALL boat classes immediately
        now_iso = datetime.now().isoformat()
        c.execute('SELECT class_id FROM boat_classes')
        all_class_ids = [row['class_id'] for row in c.fetchall()]
        
        for class_id in all_class_ids:
            c.execute('''
                INSERT OR IGNORE INTO race_class_starts (race_id, class_id, start_time, source)
                VALUES (?, ?, ?, 'manual_backup')
            ''', (race_id, class_id, now_iso))
            # Only set in-memory value if not already started (don't clobber earlier flag-machine start)
            if str(class_id) not in app_state['class_start_times']:
                c.execute('''
                    SELECT start_time FROM race_class_starts WHERE race_id = ? AND class_id = ?
                ''', (race_id, class_id))
                app_state['class_start_times'][str(class_id)] = c.fetchone()['start_time']

        # Manual backup starts the Open Category immediately too
        if not app_state.get('open_start_time'):
            app_state['open_start_time'] = now_iso
        
        # Bug 4: a race is RUNNING no matter which page started it - the
        # manual backup is a full start of every class, so the shared
        # control state (fm_status in /api/race-status) must say RUNNING,
        # keeping every page's start/end/reset buttons in sync.
        app_state['status'] = 'RUNNING'
        
        conn.commit()
        conn.close()
        
        return jsonify({"status": "success", "race_id": race_id})
    except Exception as e:
        conn.close()
        return jsonify({"status": "error", "message": str(e)}), 400

@app.route('/api/class-start', methods=['POST'])
def class_start():
    """Called by the Flag Machine when a start event (grid) countdown FULLY
    completes - i.e. after the last sub-timer of the flag sequence. Accepts
    flag_image (single flag, backward compatible) or flag_images (all flags
    of the start event). Each flag that matches a boat class records that
    class's start; openclass.* records the Open Category start; signal flags
    with no boat class behind them (p.png, Dflag, postpone...) are ignored.
    Auto-creates the race if none is active - under a lock, so simultaneous
    starts never create two races (bug 21).
    """
    payload = request.get_json() or {}
    sequence_number = payload.get('sequence_number', 1)

    # Bug 31: the RO page may reload mid-countdown; catching up on rows that
    # completed while it was away, it sends the TRUE crossing time so late
    # class starts are recorded accurately. Only accept the past (a
    # future/garbage value falls back to now).
    start_iso = datetime.now().isoformat()
    try:
        started_ms = int(payload.get('started_at_ms'))
        if 0 < started_ms <= time.time() * 1000 + 5000:
            start_iso = datetime.fromtimestamp(started_ms / 1000).isoformat()
    except (TypeError, ValueError, OSError, OverflowError):
        pass

    flags = payload.get('flag_images')
    if not flags and payload.get('flag_image'):
        flags = [payload['flag_image']]
    # Dedupe, preserve order, drop empties
    flags = [f for f in dict.fromkeys(flags) if f] if flags else []

    if not flags:
        return jsonify({"status": "error", "message": "flag_image required"}), 400

    conn = get_db_connection()
    c = conn.cursor()
    results = []
    try:
        with RACE_STATE_LOCK:
            # Auto-create race if none active (locked - bug 21)
            race_id = app_state.get('race_id')
            if not race_id:
                c.execute('INSERT INTO races (status) VALUES (?)', ('RUNNING',))
                conn.commit()
                race_id = c.lastrowid
                app_state['race_id'] = race_id
                app_state['race_start_timestamp'] = datetime.now().isoformat()

            for flag_image in flags:
                # Open-class flag: no boat class behind it - the Open Category
                # starts when this start event fires. First trigger wins.
                flag_base = os.path.splitext(os.path.basename(flag_image))[0].lower()
                if flag_base in OPEN_FLAG_NAMES:
                    if not app_state.get('open_start_time'):
                        app_state['open_start_time'] = start_iso
                        # Persist the open start so CSV exports keep the open
                        # fleet's start time (UNIQUE(race_id) -> idempotent)
                        c.execute('''
                            INSERT OR IGNORE INTO race_open_starts (race_id, start_time, sequence_number)
                            VALUES (?, ?, ?)
                        ''', (race_id, app_state['open_start_time'], sequence_number))
                    results.append({
                        "flag_image": flag_image,
                        "open_start": True,
                        "start_time": app_state['open_start_time']
                    })
                    continue

                # Look up boat class by flag_image (case-insensitive)
                c.execute('SELECT class_id, class_name FROM boat_classes WHERE LOWER(flag_image) = LOWER(?)', (flag_image,))
                row = c.fetchone()
                if not row:
                    # Signal flag (preparatory, D flag, postpone...) - not a class start
                    results.append({"flag_image": flag_image, "skipped": True})
                    continue

                class_id = row['class_id']
                class_name = row['class_name']

                # Lock in the roster ONLY for this class's sailors who are
                # racing_today right now (late sign-ons stay live - bug 14)
                c.execute('SELECT uid FROM sailors WHERE racing_today = 1 AND class_id = ?', (class_id,))
                class_uids = [r['uid'] for r in c.fetchall()]
                for uid in class_uids:
                    c.execute('SELECT id FROM race_sailors WHERE race_id = ? AND uid = ?', (race_id, uid))
                    if not c.fetchone():
                        c.execute('''
                            INSERT INTO race_sailors (race_id, uid, lap_count, placement)
                            VALUES (?, ?, 0, NULL)
                        ''', (race_id, uid))

                # Record class start time (idempotent - first trigger wins;
                # bug 31: backdated to the true crossing when catching up
                # after a reload)
                now_iso = start_iso
                c.execute('''
                    INSERT OR IGNORE INTO race_class_starts (race_id, class_id, start_time, sequence_number, source)
                    VALUES (?, ?, ?, ?, 'flag_machine')
                ''', (race_id, class_id, now_iso, sequence_number))
                c.execute('''
                    SELECT start_time FROM race_class_starts WHERE race_id = ? AND class_id = ?
                ''', (race_id, class_id))
                actual_start = c.fetchone()['start_time']
                app_state['class_start_times'][str(class_id)] = actual_start

                results.append({
                    "class_id": class_id,
                    "class_name": class_name,
                    "start_time": actual_start
                })

            conn.commit()
    except Exception as e:
        conn.close()
        return jsonify({"status": "error", "message": str(e)}), 400

    conn.close()
    return jsonify({
        "status": "success",
        "race_id": app_state.get('race_id'),
        "open_start": any(r.get('open_start') for r in results),
        "starts": results
    })


@app.route('/api/race-status')
def race_status():
    """Return current race/class-start status for Finish Sheet polling."""
    return jsonify({
        "status": "success",
        "race_id": app_state.get('race_id'),
        "race_start_timestamp": app_state.get('race_start_timestamp'),
        "class_start_times": app_state.get('class_start_times', {}),
        "open_started": open_class_started(),
        "open_start_time": app_state.get('open_start_time'),
        "open_flag_in_sequence": open_flag_in_sequence(),
        "race_ended": app_state.get('race_ended', False),
        "race_end_timestamp": app_state.get('race_end_timestamp'),
        "fm_status": app_state.get('status'),
        "fm_countdown_started_ms": app_state.get('fm_countdown_started_ms'),
        "sheet_version": app_state.get('sheet_version', 1)
    })


@app.route('/api/race-calendar-event')
def race_calendar_event():
    """Regatta/series name for a date from the HYC race calendar (feature 6).
    ?date=YYYY-MM-DD (default today). Used to name the Sailwave results export;
    also handy in the browser to sanity-check the calendar lookup."""
    date_param = request.args.get('date')
    target = None
    if date_param:
        try:
            target = datetime.strptime(date_param, '%Y-%m-%d').date()
        except ValueError:
            return jsonify({"status": "error",
                            "message": "date must be YYYY-MM-DD"}), 400
    if target is None:
        target = datetime.now().date()
    event = get_calendar_event_for_date(target)
    return jsonify({
        "status": "success" if event else "not_found",
        "date": target.isoformat(),
        "event": event,
        "calendar_file": find_calendar_file()
    })

@app.route('/api/lap-times/<uid>')
def get_lap_times(uid):
    """Get lap times for a specific sailor in the current race."""
    race_id = app_state.get('race_id')
    if not race_id:
        return jsonify({"status": "error", "message": "No active race"}), 400
    
    conn = get_db_connection()
    c = conn.cursor()
    
    c.execute('''
        SELECT lap_number, timestamp 
        FROM lap_records 
        WHERE race_id = ? AND uid = ? 
        ORDER BY lap_number
    ''', (race_id, uid))
    
    lap_records = c.fetchall()
    conn.close()
    
    lap_times = [{'lap_number': row['lap_number'], 'timestamp': row['timestamp']} for row in lap_records]
    
    return jsonify({"status": "success", "uid": uid, "lap_times": lap_times})

@app.route('/api/end-race', methods=['POST'])
def end_race():
    """Stop all timers and record the race's end time. Idempotent."""
    if not app_state.get('race_id'):
        return jsonify({"status": "error", "message": "No active race"}), 400
    
    _end_race_internal()
    app_state['status'] = 'ENDED'

    # Step 2: the End Race choice modal needs to know whether anything was
    # captured (laps or finishes) - a race with no results shows a
    # "no results recorded" note instead of the Review/Reset choice.
    race_id = app_state.get('race_id')
    conn = get_db_connection()
    c = conn.cursor()
    laps = c.execute('SELECT COUNT(*) FROM lap_records WHERE race_id = ?', (race_id,)).fetchone()[0]
    finishes = c.execute('SELECT COUNT(*) FROM race_sailors WHERE race_id = ? AND finish_time IS NOT NULL', (race_id,)).fetchone()[0]
    conn.close()

    return jsonify({
        "status": "success",
        "race_id": race_id,
        "race_end_timestamp": app_state.get('race_end_timestamp'),
        "has_results": (laps + finishes) > 0
    })

@app.route('/api/reset-race', methods=['POST'])
def reset_race():
    """Fully reset race state - clears race_id, class_start_times, end flags.
    This is the only action that actually zeroes the elapsed/duration timers.
    """
    app_state['race_id'] = None
    app_state['race_start_timestamp'] = None
    app_state['class_start_times'] = {}
    app_state['open_start_time'] = None
    app_state['race_ended'] = False
    app_state['race_end_timestamp'] = None
    app_state['status'] = 'READY'
    app_state['race_duration'] = '00:00:00'
    return jsonify({"status": "success"})


@app.route('/api/clear-registry', methods=['POST'])
def clear_registry():
    """Clear all racing_today flags for all sailors."""
    conn = get_db_connection()
    c = conn.cursor()
    c.execute("UPDATE sailors SET racing_today = 0")
    conn.commit()
    conn.close()
    return jsonify({"status": "success", "message": "All checkboxes cleared"})

@app.route('/api/reset-finish-sheet', methods=['POST'])
def reset_finish_sheet():
    """Reset the finish sheet for the next race of the day (bug 22).
    Clears the race state so the sheet is READY again. Recorded results
    (laps, finishes, race history) are kept in the database, and the Flag
    Machine sequence is never touched (Q3 decision). Requires the race to
    be ended first."""
    if app_state.get('race_id') and not app_state.get('race_ended'):
        return jsonify({
            "status": "error",
            "message": "Race is still running - end the race before resetting the finish sheet"
        }), 400
    app_state['race_id'] = None
    app_state['race_start_timestamp'] = None
    app_state['class_start_times'] = {}
    app_state['open_start_time'] = None
    app_state['race_ended'] = False
    app_state['race_end_timestamp'] = None
    app_state['status'] = 'READY'
    return jsonify({"status": "success", "message": "Finish sheet reset - ready for the next race"})


def build_series_template_csv(series_name, current_race_id):
    """Generate a Sailwave series-import CSV for the whole series that the
    current race belongs to. One row per racing date in the HYC calendar
    matching the series name, with RaceNo, RaceName, PublishedRaceDate,
    PublishedRaceTime - the fields Sailwave's race-results import (v2.28.9+)
    uses to create races with their scheduled dates and start times.
    Already-sailed races get their ACTUAL start time from the DB; future
    races get the calendar's scheduled time. Returns (csv_text, filename)."""
    import csv as csv_mod
    import io as io_mod

    racing_dates = _calendar_racing_dates()
    if not racing_dates:
        return '', None

    # All dates belonging to this series
    series_dates = [(d, ev, t) for d, ev, t in racing_dates if ev == series_name]
    if not series_dates:
        return '', None

    # Map series dates to recorded races in the DB (by earliest start date)
    conn = get_db_connection()
    c = conn.cursor()
    c.execute('''
        SELECT r.race_id AS rid, MIN(s.start_time) AS st
        FROM races r
        JOIN (
            SELECT race_id, start_time FROM race_class_starts
            UNION ALL
            SELECT race_id, start_time FROM race_open_starts
        ) s ON s.race_id = r.race_id
        GROUP BY r.race_id
        ORDER BY st
    ''')
    db_races = []  # [(date, race_id, earliest_start_iso)]
    for row in c.fetchall():
        if not row['st']:
            continue
        try:
            d = datetime.fromisoformat(row['st']).date()
            db_races.append((d, row['rid'], row['st']))
        except ValueError:
            continue
    conn.close()

    # Build series race numbers: every started race of the series counts,
    # ordered by earliest start (same rule as _series_race_number)
    series_race_numbers = {}  # race_id -> number
    series_db_dates = set()   # dates that have a recorded race
    n = 0
    for d, rid, st in sorted(db_races, key=lambda x: x[2]):
        if d in {sd[0] for sd in series_dates}:
            n += 1
            series_race_numbers[rid] = n
            series_db_dates.add(d)

    # Race number for each calendar date: sailed dates use the series race
    # number; unsailed dates continue the sequence after the last sailed one.
    last_sailed_no = max(series_race_numbers.values()) if series_race_numbers else 0
    out = io_mod.StringIO()
    w = csv_mod.writer(out)
    w.writerow(['Series', 'RaceNo', 'RaceName', 'PublishedRaceDate', 'PublishedRaceTime', 'Sailed'])
    unsailed_no = last_sailed_no
    for d, ev, t in series_dates:
        # Check if this date has a recorded race
        actual_start = None
        actual_race_id = None
        for bd, rid, st in db_races:
            if bd == d:
                actual_start = st
                actual_race_id = rid
                break
        if actual_race_id:
            race_no = series_race_numbers.get(actual_race_id, unsailed_no + 1)
        else:
            unsailed_no += 1
            race_no = unsailed_no
        if actual_start:
            try:
                dt = datetime.fromisoformat(actual_start)
                pub_date = dt.strftime('%Y-%m-%d')
                pub_time = dt.strftime('%H:%M:%S')
            except ValueError:
                pub_date = d.strftime('%Y-%m-%d')
                pub_time = f'{t[0]:02d}:{t[1]:02d}:00' if t else ''
            sailed = 'yes'
        else:
            pub_date = d.strftime('%Y-%m-%d')
            pub_time = f'{t[0]:02d}:{t[1]:02d}:00' if t else ''
            sailed = 'no'
        race_name = f'R{race_no}'
        w.writerow([ev, race_no, race_name, pub_date, pub_time, sailed])

    safe = re.sub(r'[<>:"/\\|?*]', '', series_name).strip()
    safe = re.sub(r'\s+', ' ', safe)
    filename = f'{safe}_series_template.csv'
    return out.getvalue(), filename


def _resolve_export_race_id(requested=None):
    """Which race an export targets: explicit ?race_id= wins; then the active
    race in memory; then the LAST recorded race in the DB. The fallback fixes
    "export failed" after End Race + Reset Finish Sheet (reset clears the
    in-memory race_id, but the RO still wants the just-finished race's CSV -
    the endpoint has always been documented as 'current/last race')."""
    conn = get_db_connection()
    try:
        if requested:
            row = conn.execute('SELECT race_id FROM races WHERE race_id = ?',
                               (requested,)).fetchone()
            return row['race_id'] if row else None
        race_id = app_state.get('race_id')
        if race_id:
            return race_id
        row = conn.execute('SELECT race_id FROM races ORDER BY race_id DESC LIMIT 1').fetchone()
        return row['race_id'] if row else None
    finally:
        conn.close()


# ---------- CSV export helpers (shared by single + combined downloads) ------

def _fmt_elapsed(finish_iso, start_iso):
    """Elapsed sail time as mm:ss.s (club convention, e.g. '32:56.3')."""
    if not finish_iso or not start_iso:
        return ''
    try:
        secs = (datetime.fromisoformat(finish_iso) - datetime.fromisoformat(start_iso)).total_seconds()
    except ValueError:
        return ''
    if secs < 0:
        secs = 0
    return f'{int(secs) // 60:02d}:{secs % 60:04.1f}'


def _fmt_clock(iso):
    """Timestamps as a 24h clock (HH:MM:SS) - raw ISO strings with
    microseconds are hard to read for the scorers."""
    try:
        return datetime.fromisoformat(iso).strftime('%H:%M:%S')
    except (ValueError, TypeError):
        return iso or ''


def _fmt_stamp(iso):
    """Date stamp as DD/MM/YYYY HH:MM:SS for the RO (blank when unset)."""
    try:
        return datetime.fromisoformat(iso).strftime('%d/%m/%Y %H:%M:%S')
    except (ValueError, TypeError):
        return ''


def _compute_result_code(start_iso, lap_count, finish_iso):
    """Sailwave result code (Race_code_rules.md, RO clarification
    2026-12-30): finished -> blank; no finish with 1+ recorded laps -> DNF;
    no finish with 0 recorded laps -> DNS (signed on but did not start)."""
    if finish_iso:
        return ''
    if lap_count and lap_count > 0:
        return 'DNF'
    return 'DNS'


def _export_laps_value(lap_count, finish_iso):
    """Laps for export: a sailor who finished always gets at least 1 -
    finishing at the end of lap 1 currently records lap_count 0 (kanban
    'lap count 0 on finish'). Export-time fix until the recording logic
    itself is corrected; non-finishers keep their recorded count."""
    laps = lap_count or 0
    if finish_iso and laps < 1:
        return 1
    return laps


def _gather_race_export(c, race_id):
    """Collect everything the CSV formats need for one race: the sailor
    rows, the open/first start fallback and the lap times by uid."""
    c.execute('''
        SELECT s.uid, bc.class_name, s.boat_class, s.sail_no, s.short_name,
               s.sailor_name, s.handicap,
               rcs.start_time as class_start_time,
               rs.lap_count, rs.finish_time, rs.code, rs.last_edited,
               r.end_time as race_end_time,
               rcs.sequence_number
        FROM race_sailors rs
        JOIN sailors s ON rs.uid = s.uid
        LEFT JOIN boat_classes bc ON s.class_id = bc.class_id
        LEFT JOIN race_class_starts rcs ON rcs.race_id = rs.race_id AND rcs.class_id = s.class_id
        JOIN races r ON r.race_id = rs.race_id
        WHERE rs.race_id = ?
        ORDER BY rcs.sequence_number, bc.class_name, s.sail_no
    ''', (race_id,))
    rows = c.fetchall()
    # Open-category sailors have no class start row - their start is the open
    # start, or the race's first start when no open flag was used
    c.execute('''SELECT start_time, sequence_number FROM race_open_starts
                 WHERE race_id = ? ORDER BY start_time LIMIT 1''', (race_id,))
    open_start = c.fetchone()
    if not open_start:
        c.execute('''SELECT start_time, sequence_number FROM race_class_starts
                     WHERE race_id = ? ORDER BY start_time LIMIT 1''', (race_id,))
        open_start = c.fetchone()
    c.execute('SELECT uid, lap_number, timestamp FROM lap_records WHERE race_id = ? ORDER BY uid, lap_number', (race_id,))
    lap_times_by_uid = {}
    for lr in c.fetchall():
        lap_times_by_uid.setdefault(lr['uid'], []).append(lr['timestamp'])
    return {'rows': rows, 'open_start': open_start, 'lap_times_by_uid': lap_times_by_uid}


def _race_start_fallback(data, row):
    """A sailor's start: their class start, else the open/first start."""
    return row['class_start_time'] or (data['open_start']['start_time'] if data['open_start'] else '')


def _effective_code(data, row, start, finish):
    """Export code: automatic codes (blank/DNS/DNF) are recomputed from
    current data so rule changes never leave stale values; a stored code
    outside the automatic set (e.g. DSQ marked by the RO) is respected."""
    stored = row['code'] or ''
    return stored if stored not in ('', 'DNS', 'DNF') \
        else _compute_result_code(start, row['lap_count'], finish)


def _write_detailed_rows(writer, data, regatta):
    """Legacy human-readable layout rows (header written by the caller)."""
    open_start = data['open_start']
    for row in data['rows']:
        uid = row['uid']
        lap_times = data['lap_times_by_uid'].get(uid, [])
        lap_times_str = '; '.join(_fmt_clock(t) for t in lap_times) if lap_times else ''
        row_start = _race_start_fallback(data, row)
        writer.writerow([
            regatta or '',
            row['sequence_number'] if row['sequence_number'] is not None else ((open_start['sequence_number'] if open_start else '') or ''),
            row['class_name'] or 'Unknown',
            row['short_name'],
            row['sail_no'],
            row_start,
            row['lap_count'],
            lap_times_str,
            row['finish_time'] or '',
            row['race_end_time'] or '',
            _compute_result_code(row_start, row['lap_count'], row['finish_time'])
        ])


def _write_full_rows(writer, data, regatta, race_label):
    """Previous club-record layout rows (header written by the caller)."""
    for row in data['rows']:
        uid = row['uid']
        start = _race_start_fallback(data, row)
        fleet = row['class_name'] or row['boat_class'] or 'Open'
        lap_times = '; '.join(_fmt_clock(t) for t in data['lap_times_by_uid'].get(uid, []))
        writer.writerow([
            fleet,
            fleet,
            row['sail_no'],
            row['sailor_name'] or row['short_name'],
            row['handicap'] if row['handicap'] is not None else '',
            regatta or '',
            race_label,
            start,
            row['finish_time'] or '',
            _fmt_elapsed(row['finish_time'], start),
            _export_laps_value(row['lap_count'], row['finish_time']),
            lap_times,
            _compute_result_code(start, row['lap_count'], row['finish_time'])
        ])


def _write_sailwave_rows(writer, data, race_number, race_date):
    """Sailwave File+Import Race Results rows (header written by the caller).
    Times HH:MM:SS; Sailwave calculates elapsed itself."""
    rows = data['rows']
    starts = [_race_start_fallback(data, r) for r in rows]
    starts = [s for s in starts if s]
    race_start = min(starts) if starts else ''
    for row in rows:
        start = _race_start_fallback(data, row)
        finish = row['finish_time'] or ''
        fleet = row['class_name'] or row['boat_class'] or 'Open'
        writer.writerow([
            race_number,
            fleet,
            row['sail_no'],
            row['sailor_name'] or row['short_name'],
            _fmt_clock(start),
            _fmt_clock(finish),
            _export_laps_value(row['lap_count'], finish),
            _effective_code(data, row, start, finish),
            f'Race {race_number}',
            race_date.strftime('%d/%m/%Y'),
            _fmt_clock(race_start),
        ])


def _parse_race_ids_arg():
    """Race ids from ?race_ids=a,b,c (combined download) or ?race_id=N.
    Returns None on a malformed race_ids parameter, [] when neither
    parameter is present (caller then applies its default resolution)."""
    raw = request.args.get('race_ids')
    if raw is not None:
        try:
            ids = [int(x) for x in raw.split(',') if x.strip()]
        except ValueError:
            return None
        return ids
    rid = request.args.get('race_id', type=int)
    return [rid] if rid else []


def _ordered_race_ids(c, race_ids):
    """Validate ids exist and order combined downloads by earliest start.
    Abandoned races (RO decision 2026-12-30) number and export normally -
    the status is recorded and labelled, not skipped. Returns
    (ordered_ids, error_response_or_None)."""
    placeholders = ','.join('?' * len(race_ids))
    known = {r[0] for r in c.execute(
        f'SELECT race_id FROM races WHERE race_id IN ({placeholders})', race_ids)}
    unknown = [r for r in race_ids if r not in known]
    if unknown:
        return None, (jsonify({"status": "error", "message": f'Unknown race id(s): {unknown}'}), 400)
    if len(race_ids) > 1:
        ph = ','.join('?' * len(race_ids))
        starts = {r[0]: (r[1] or '') for r in c.execute(
            f'''SELECT race_id, MIN(start_time) FROM (
                    SELECT race_id, start_time FROM race_class_starts WHERE race_id IN ({ph})
                    UNION ALL SELECT race_id, start_time FROM race_open_starts WHERE race_id IN ({ph}))
                 GROUP BY race_id''', race_ids + race_ids)}
        race_ids.sort(key=lambda r: (starts.get(r) or '9999', r))
    return race_ids, None


def _combined_export_filename(infos):
    """Filename for a multi-race download. infos: list of (regatta, date, number)."""
    regattas = {i[0] for i in infos}
    dates = [i[1] for i in infos]
    numbers = sorted(i[2] for i in infos if i[2] is not None)
    if len(regattas) == 1 and len(set(dates)) == 1:
        regatta = infos[0][0] or 'races'
        rng = f'R{numbers[0]}-R{numbers[-1]} ' if numbers else ''
        return f'{regatta} {dates[0].strftime("%d-%m-%Y")} {rng}combined.csv'
    if len(regattas) == 1:
        regatta = infos[0][0] or 'races'
        return (f'{regatta} {len(infos)} races '
                f'{min(dates).strftime("%d-%m-%Y")} to {max(dates).strftime("%d-%m-%Y")}.csv')
    return f'{len(infos)} races combined {min(dates).strftime("%d-%m-%Y")}.csv'


@app.route('/api/export-race-csv')
def export_race_csv():
    """Export current/last race as CSV. DEFAULT format ('sailwave') is the
    Sailwave File+Import Race Results layout (sailwave.com 'How do I import a
    list of race results'): RaceNo, Class, SailNo, HelmName, Start, Finish,
    Laps, Code plus RaceName/PublishedRaceDate/PublishedRaceTime (Sailwave
    >= 2.28.9; the club runs 2.38.02). Times are HH:MM:SS and Sailwave
    calculates elapsed itself. ?format=full keeps the previous club-record
    layout (Fleet, Class, ..., Series, Race, StartTime ISO, Elapsed,
    LapTimes); ?format=detailed keeps the legacy human-readable layout.
    RaceNo comes from the calendar day's label list ('A Series (4, 5, 6)
    club racing') when present, else the series-continuous number. The
    filename is named by the regatta/series matched from the HYC race
    calendar by the race date; without a calendar match it falls back to
    race_<id>_results.csv. ?race_id=N exports a specific past race;
    ?race_ids=a,b,c downloads ONE combined CSV for several races (step 2:
    header once, races in earliest-start order, RaceNo per race; abandoned
    races export normally). ALWAYS a
    plain CSV download - never a ZIP (kanban "export to csv failed"); the
    series template is its own endpoint."""
    import csv
    import io
    from flask import Response

    fmt = request.args.get('format') or 'sailwave'
    race_ids = _parse_race_ids_arg()
    if race_ids is None:
        return jsonify({"status": "error", "message": "Bad race_ids parameter"}), 400
    if not race_ids:
        # No explicit ids: current/last race resolution (existing behaviour)
        race_id = _resolve_export_race_id(request.args.get('race_id', type=int))
        race_ids = [race_id] if race_id else []
    if not race_ids:
        return jsonify({"status": "error", "message": "No race to export"}), 400

    conn = get_db_connection()
    c = conn.cursor()
    race_ids, err = _ordered_race_ids(c, race_ids)
    if err:
        conn.close()
        return err
    
    output = io.StringIO()
    writer = csv.writer(output)
    if fmt == 'detailed':
        writer.writerow(['Series', 'Sequence', 'Class', 'Sailor', 'Sail No', 'Start Time', 'Laps', 'Lap Times', 'Finish Time', 'Race End Time', 'Code'])
    elif fmt == 'full':
        writer.writerow(['Fleet', 'Class', 'SailNo', 'HelmName', 'Handicap', 'Series', 'Race', 'StartTime', 'FinishTime', 'Elapsed', 'Laps', 'LapTimes', 'Code'])
    else:
        writer.writerow(['RaceNo', 'Class', 'SailNo', 'HelmName', 'Start', 'Finish', 'Laps', 'Code', 'RaceName', 'PublishedRaceDate', 'PublishedRaceTime'])
    infos = []
    for rid in race_ids:
        data = _gather_race_export(c, rid)
        race_date = _race_date(rid)
        regatta = get_calendar_event_for_date(race_date)
        race_number = _export_race_number(rid, race_date)
        infos.append((regatta, race_date, race_number))
        if fmt == 'detailed':
            _write_detailed_rows(writer, data, regatta)
        elif fmt == 'full':
            _write_full_rows(writer, data, regatta, f'Race {race_number}')
        else:
            _write_sailwave_rows(writer, data, race_number, race_date)
    conn.close()

    if len(race_ids) == 1:
        regatta, race_date, race_number = infos[0]
        if fmt == 'detailed':
            filename = f"race_{race_ids[0]}_results.csv"
        else:
            filename = _export_filename(regatta, race_ids[0], race_date, race_number)
    else:
        filename = _combined_export_filename(infos)
    
    csv_data = output.getvalue()

    # Kanban "export to csv failed": the results CSV is ALWAYS returned as a
    # plain .csv download - never packaged in a ZIP (the RO imports/publishes
    # it directly). The series-template CSV is a separate download:
    # /api/export-series-template. ?format=detailed keeps the legacy
    # human-readable layout for the club's own record keeping.
    return Response(
        csv_data,
        mimetype='text/csv',
        # Quote the filename: series names contain spaces/parens, and an
        # unquoted filename is not a valid RFC 6266 token - Brave/Chrome then
        # reject the header and the download fails (2026-11-09 human test:
        # series races failed with "Check Internet connection", no-series
        # races with plain race_<id>_results.csv names worked).
        headers={'Content-Disposition': f'attachment; filename="{filename}"'}
    )


@app.route('/api/races/<int:race_id>/abandoned', methods=['POST'])
def set_race_abandoned(race_id):
    """RO decision 2026-12-30: mark/unmark a race as ABANDONED (a legitimate
    racing status - e.g. wind dropped mid-race). The status is recorded and
    labelled; the race still numbers and exports normally."""
    payload = request.get_json(silent=True) or {}
    abandoned = 1 if payload.get('abandoned') else 0
    conn = get_db_connection()
    c = conn.cursor()
    c.execute('SELECT race_id FROM races WHERE race_id = ?', (race_id,))
    if not c.fetchone():
        conn.close()
        return jsonify({"status": "error", "message": "Unknown race"}), 404
    c.execute('UPDATE races SET abandoned = ? WHERE race_id = ?', (abandoned, race_id))
    conn.commit()
    conn.close()
    return jsonify({"status": "success", "race_id": race_id, "abandoned": bool(abandoned)})


REVIEW_HEADER = ['RaceID', 'UID', 'Fleet', 'Class', 'SailNo', 'HelmName', 'Handicap',
                 'Series', 'Race', 'StartTime', 'FinishTime', 'Elapsed', 'Laps',
                 'LapTimes', 'Code', 'LastEdited']


@app.route('/api/export-review-csv')
def export_review_csv():
    """Step 2 review round-trip, part 1: download ONE review CSV for the
    picked races (?race_ids=a,b,c). Key columns RaceID/UID come first; the
    Code / Laps / FinishTime columns show the RAW database values so the RO
    edits exactly what will be written back (a no-op round-trip changes
    nothing). Times are HH:MM:SS text. The RO edits only Code / Laps /
    FinishTime in LibreOffice and uploads the file to
    /api/import-reviewed-csv."""
    import csv
    import io
    from flask import Response
    race_ids = _parse_race_ids_arg()
    if race_ids is None or not race_ids:
        return jsonify({"status": "error", "message": "Pick at least one race to review"}), 400
    conn = get_db_connection()
    c = conn.cursor()
    race_ids, err = _ordered_race_ids(c, race_ids)
    if err:
        conn.close()
        return err

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(REVIEW_HEADER)
    infos = []
    for rid in race_ids:
        data = _gather_race_export(c, rid)
        race_date = _race_date(rid)
        regatta = get_calendar_event_for_date(race_date)
        race_number = _export_race_number(rid, race_date)
        infos.append((regatta, race_date, race_number))
        for row in data['rows']:
            start = _race_start_fallback(data, row)
            finish = row['finish_time'] or ''
            fleet = row['class_name'] or row['boat_class'] or 'Open'
            lap_times = '; '.join(_fmt_clock(t) for t in data['lap_times_by_uid'].get(row['uid'], []))
            writer.writerow([
                rid,
                row['uid'],
                fleet,
                fleet,
                row['sail_no'],
                row['sailor_name'] or row['short_name'],
                row['handicap'] if row['handicap'] is not None else '',
                regatta or '',
                f'Race {race_number}',
                _fmt_clock(start),
                _fmt_clock(finish),
                _fmt_elapsed(finish, start),
                row['lap_count'] if row['lap_count'] is not None else 0,
                lap_times,
                row['code'] or '',
                _fmt_stamp(row['last_edited']),
            ])
    conn.close()

    if len(infos) == 1:
        regatta, race_date, _ = infos[0]
        filename = f"{regatta or 'race'} {race_date.strftime('%d-%m-%Y')} REVIEW.csv"
    else:
        dates = [i[1] for i in infos]
        filename = f"REVIEW {len(infos)} races {min(dates).strftime('%d-%m-%Y')}.csv"
    return Response(
        output.getvalue(),
        mimetype='text/csv',
        headers={'Content-Disposition': f'attachment; filename="{filename}"'}
    )


# Result codes the RO may type into the review CSV (Sailwave / RRS codes,
# case-insensitive; blank clears the code)
REVIEW_CODE_CANON = {c.upper(): c for c in [
    'DNS', 'DNF', 'DSQ', 'OCS', 'RET', 'RDG', 'RDGa', 'RDGb', 'NSC', 'BFD',
    'UFD', 'ZFP', 'SCP', 'DNC', 'DNE', 'DGM', 'DPI', 'OOD']}


def _parse_review_time(value, race_date):
    """Parse a reviewed FinishTime cell -> ISO datetime string, or None for
    a blank cell (blank = clear the finish). Accepts HH:MM:SS(.f), h:mm:ss
    AM/PM, HH:MM and full ISO timestamps."""
    v = (value or '').strip()
    if not v:
        return None
    try:
        return datetime.fromisoformat(v).isoformat()
    except ValueError:
        pass
    for fmt in ('%H:%M:%S.%f', '%H:%M:%S', '%I:%M:%S %p', '%H:%M', '%I:%M %p'):
        try:
            t = datetime.strptime(v.upper(), fmt).time()
            return datetime.combine(race_date, t).isoformat()
        except ValueError:
            continue
    raise ValueError(f'cannot parse time {value!r} (use HH:MM:SS)')


@app.route('/api/import-reviewed-csv', methods=['POST'])
def import_reviewed_csv():
    """Step 2 review round-trip, part 2: write an edited review CSV back to
    score.db. ALL-OR-NOTHING: the whole file is validated first; any bad row
    aborts with a list of errors and NOTHING is written. Writable fields per
    row (keyed by RaceID + UID): Code (whitelisted, case-insensitive, blank
    clears), Laps (whole number >= 0, blank = 0), FinishTime (HH:MM:SS etc.,
    blank clears). Rows absent from the file are unchanged; every other
    column is ignored. Finish times compare at second precision so a no-op
    round-trip writes no sailor rows. RO decisions 2026-12-30: every row
    actually written gets a last_edited date stamp (the audit trail), and
    every race with at least one valid row in the file is marked FINALISED
    (races.finalised_at) - until then it is provisional."""
    import csv
    import io
    raw = request.get_data().decode('utf-8-sig', errors='replace')
    try:
        rows = [r for r in csv.reader(io.StringIO(raw))
                if any((cell or '').strip() for cell in r)]
    except csv.Error as e:
        return jsonify({"status": "error", "message": f'CSV parse error: {e}'}), 400
    if not rows:
        return jsonify({"status": "error", "message": "Empty file"}), 400
    header = [h.strip() for h in rows[0]]
    lower = [h.lower() for h in header]
    needed = ['raceid', 'uid', 'code', 'laps', 'finishtime']
    missing = [n for n in needed if n not in lower]
    if missing:
        return jsonify({"status": "error",
                        "message": f'Missing required column(s): {", ".join(missing)}. '
                                   'Use the Review CSV download as the template.'}), 400
    idx = {n: lower.index(n) for n in needed}

    conn = get_db_connection()
    c = conn.cursor()
    errors = []
    planned = []  # (race_id, uid, code, laps, finish_write, changes)
    touched_races = set()  # races with at least one valid row in the file
    for lineno, row in enumerate(rows[1:], start=2):
        row = list(row) + [''] * (len(header) - len(row))

        def cell(name):
            i = idx[name]
            return (row[i] or '').strip() if i < len(row) else ''

        try:
            rid = int(cell('raceid'))
        except ValueError:
            errors.append(f'line {lineno}: RaceID {cell("raceid")!r} is not a number')
            continue
        uid = cell('uid')
        if not uid:
            errors.append(f'line {lineno}: UID is blank')
            continue
        if not c.execute('SELECT 1 FROM races WHERE race_id = ?', (rid,)).fetchone():
            errors.append(f'line {lineno}: unknown RaceID {rid}')
            continue
        rs = c.execute('''SELECT lap_count, finish_time, code FROM race_sailors
                          WHERE race_id = ? AND uid = ?''', (rid, uid)).fetchone()
        if not rs:
            errors.append(f'line {lineno}: sailor {uid} is not in race {rid}')
            continue
        code_raw = cell('code')
        if code_raw and code_raw.upper() not in REVIEW_CODE_CANON:
            errors.append(f'line {lineno}: unknown code {code_raw!r} '
                          f'(allowed: blank or {", ".join(sorted(REVIEW_CODE_CANON.values()))})')
            continue
        code = REVIEW_CODE_CANON.get(code_raw.upper(), '') if code_raw else ''
        laps_raw = cell('laps')
        if laps_raw == '':
            laps = 0
        else:
            try:
                laps = int(laps_raw)
                if laps < 0:
                    raise ValueError
            except ValueError:
                errors.append(f'line {lineno}: Laps {laps_raw!r} is not a whole number >= 0')
                continue
        try:
            finish_iso = _parse_review_time(cell('finishtime'), _race_date(rid))
        except ValueError as e:
            errors.append(f'line {lineno}: {e}')
            continue

        touched_races.add(rid)  # row fully valid - this race was reviewed
        cur_laps = rs['lap_count'] or 0
        cur_finish = rs['finish_time']
        cur_code = rs['code'] or ''
        changes = []
        if code != cur_code:
            changes.append(f'Code {cur_code or "(blank)"} -> {code or "(blank)"}')
        if laps != cur_laps:
            changes.append(f'Laps {cur_laps} -> {laps}')
        new_clock = _fmt_clock(finish_iso) if finish_iso else ''
        cur_clock = _fmt_clock(cur_finish) if cur_finish else ''
        if new_clock != cur_clock:
            changes.append(f'FinishTime {cur_clock or "(blank)"} -> {new_clock or "(blank)"}')
            finish_write = finish_iso
        else:
            finish_write = cur_finish  # unchanged clock time: keep original ISO
        if changes:
            planned.append((rid, uid, code, laps, finish_write, changes))

    if errors:
        conn.close()
        return jsonify({"status": "error",
                        "message": f'{len(errors)} row(s) invalid - nothing was written. Fix the file and import again.',
                        "errors": errors[:25]}), 400
    now_iso = datetime.now().isoformat(timespec='seconds')
    with conn:
        for rid, uid, code, laps, finish_write, _ in planned:
            c.execute('''UPDATE race_sailors SET code = ?, lap_count = ?, finish_time = ?, last_edited = ?
                         WHERE race_id = ? AND uid = ?''',
                      (code, laps, finish_write, now_iso, rid, uid))
        # RO decision 2026-12-30: importing a reviewed CSV finalises every
        # race it contains (provisional -> finalised, date-stamped)
        for rid in touched_races:
            c.execute('UPDATE races SET finalised_at = ? WHERE race_id = ?', (now_iso, rid))
    conn.close()
    return jsonify({
        "status": "success",
        "updated": len(planned),
        "finalised": sorted(touched_races),
        "changes": [{'race_id': rid, 'uid': uid, 'changes': ch}
                    for rid, uid, _, _, _, ch in planned][:50]
    })


# ==================== SAILWAVE .blw EXPORT (RO decision 2026-12-30) ====================
# output.blw: a STANDALONE Sailwave series file for the ticked races, built
# from a copy of the club's own template .blw. The template's scaffolding
# (ser*/scr*/column/ui/prize records) is kept; its races and results are
# stripped; ONLY sailors in the registry of the ticked races are included
# (their competitor definitions kept/appended, everyone else dropped - RO
# amendment 2026-12-30 after the first Sailwave test: non-registry
# competitors produced DNC records that inflated the scored points); the
# ticked races are appended as RAW records only (start/finish times, laps,
# codes) for actual participations. NO calculated fields (rpos/rpts/rcor/
# comptotal/compnett/comprank) are ever written - Sailwave calculates all
# scoring when the RO opens and scores the file (master rule).

# Built-in DEFAULT template path (RO default location 2026-12-30: the
# Sailwave Examples folder). Per-machine override: the BLW_TEMPLATE_PATH
# environment variable, set in START.bat / restart_flask.bat next to the other
# location config (APP_DIR etc.) - see _blw_template_path() below.
BLW_TEMPLATE_PATH = r'C:\Users\Public\Documents\Sailwave\Examples\A_Series_2026-2027_unscored.blw'
BLW_OUTPUT_FILENAME = 'output.blw'
# Keys stripped from the template: every 'r*' key is a race-definition or
# per-race-result record; these exact keys are calculated/setting records too.
BLW_STRIP_EXACT = {'srat', 'compnett', 'comptotal', 'comprank'}
BLW_RACESTART_DEFAULT = '||Place|Start 1|||0||0|0||||1'


def _blw_template_path():
    """Resolve the .blw template path for the output.blw export. The
    BLW_TEMPLATE_PATH environment variable (set per machine in START.bat /
    restart_flask.bat with the other location config) wins; otherwise the
    module default BLW_TEMPLATE_PATH above is used. Resolved at call time so
    a server restart picks up an edited .bat without touching app.py."""
    return os.environ.get('BLW_TEMPLATE_PATH') or BLW_TEMPLATE_PATH


def _blw_parse_line(line):
    """Split a .blw record line into (key, value, field2, field3)."""
    parts = re.findall(r'"([^"]*)"', line)
    parts += [''] * (4 - len(parts))
    return parts[0], parts[1], parts[2], parts[3]


def _blw_record(key, value, f2='', f3=''):
    return f'"{key}","{value}","{f2}","{f3}"'


def _blw_load_template(path):
    """Read the template .blw. Returns (scaffolding_lines, competitors,
    racestart_string). competitors: [{'index','helm','sailno','cls'}].
    Template race + result records are stripped; scaffolding is kept."""
    with open(path, 'r', encoding='latin-1', newline='') as f:
        lines = f.read().splitlines()
    scaffolding = []
    competitors = {}
    racestart = BLW_RACESTART_DEFAULT
    for line in lines:
        if not line.strip():
            continue
        key, value, f2, f3 = _blw_parse_line(line)
        if key == 'racestart' and value:
            racestart = value  # reuse the template's own start configuration
        if key.startswith('r') or key in BLW_STRIP_EXACT:
            continue
        scaffolding.append(line)
        if key.startswith('comp'):
            # any comp* record marks a competitor index (some template
            # competitors carry only flag records - no name/sailno/class)
            competitors.setdefault(f2, {'index': f2})
            if key in ('comphelmname', 'compsailno', 'compclass'):
                slot = {'comphelmname': 'helm', 'compsailno': 'sailno', 'compclass': 'cls'}[key]
                competitors[f2][slot] = value
    return scaffolding, list(competitors.values()), racestart


def _blw_norm(s):
    return re.sub(r'\s+', ' ', (s or '').strip().lower())


def _blw_match_competitor(comps, sail_no, cls, name):
    """Find the template competitor index for a score.db sailor: sail number
    + class first (name disambiguates), then helm name + class."""
    sn, cl, nm = _blw_norm(sail_no), _blw_norm(cls), _blw_norm(name)
    cands = [c for c in comps
             if _blw_norm(c.get('sailno')) == sn and _blw_norm(c.get('cls')) == cl]
    if len(cands) > 1 and nm:
        named = [c for c in cands if _blw_norm(c.get('helm')) == nm]
        if named:
            cands = named
    if cands:
        return cands[0]['index']
    if nm:
        cands = [c for c in comps
                 if _blw_norm(c.get('helm')) == nm and _blw_norm(c.get('cls')) == cl]
        if cands:
            return cands[0]['index']
    return None


def _blw_map_competitors(comps, sailors):
    """Map score.db uids to competitor indices, appending new competitor
    records for unmatched sailors. sailors: {uid: {sail_no, cls, name}}.
    Returns (uid_to_index, new_lines, all_comps)."""
    uid_to_index = {}
    new_lines = []
    all_comps = list(comps)
    next_index = max((int(c['index']) for c in comps if str(c['index']).isdigit()), default=0) + 1
    for uid, s in sailors.items():
        idx = _blw_match_competitor(all_comps, s['sail_no'], s['cls'], s['name'])
        if idx is None:
            idx = str(next_index)
            next_index += 1
            new_lines.append(_blw_record('comphelmname', s['name'], idx))
            new_lines.append(_blw_record('compsailno', s['sail_no'], idx))
            new_lines.append(_blw_record('compclass', s['cls'], idx))
            new_lines.append(_blw_record('compalias', '0', idx))
            new_lines.append(_blw_record('compexclude', '0', idx))
            new_lines.append(_blw_record('compmedicalflag', '0', idx))
            new_lines.append(_blw_record('comphigh', '0', idx))
            all_comps.append({'index': idx, 'helm': s['name'],
                              'sailno': s['sail_no'], 'cls': s['cls']})
        uid_to_index[uid] = idx
    return uid_to_index, new_lines, all_comps


def _blw_time_hms(iso):
    """ISO timestamp -> HH:MM:SS (template convention, colons)."""
    try:
        return datetime.fromisoformat(iso).strftime('%H:%M:%S')
    except (ValueError, TypeError):
        return ''


def _blw_elapsed(finish_iso, start_iso):
    """Elapsed as H:MM:SS (template convention: no leading zero on hours).
    Pure finish-minus-start subtraction of the RAW recorded times - all
    scoring (positions, points, corrected times, standings) stays Sailwave's."""
    try:
        secs = (datetime.fromisoformat(finish_iso) - datetime.fromisoformat(start_iso)).total_seconds()
    except (ValueError, TypeError):
        return ''
    secs = max(0, int(round(secs)))
    return f'{secs // 3600}:{(secs % 3600) // 60:02d}:{secs % 60:02d}'


@app.route('/api/export-blw')
def export_blw():
    """Download output.blw - a standalone Sailwave series file for the ticked
    races (?race_ids=a,b,c; a single id works too). Raw records only; the RO
    opens the file in Sailwave, which calculates all scoring."""
    from flask import Response
    race_ids = _parse_race_ids_arg()
    if race_ids is None:
        return jsonify({"status": "error", "message": "Bad race_ids parameter"}), 400
    if not race_ids:
        return jsonify({"status": "error", "message": "Tick at least one race to export"}), 400
    template_path = _blw_template_path()
    if not os.path.exists(template_path):
        return jsonify({"status": "error",
                        "message": f'BLW template not found: {template_path}'
                                   f' - check BLW_TEMPLATE_PATH in START.bat'}), 400
    conn = get_db_connection()
    c = conn.cursor()
    race_ids, err = _ordered_race_ids(c, race_ids)
    if err:
        conn.close()
        return err
    try:
        scaffolding, comps, racestart = _blw_load_template(template_path)
    except OSError as e:
        conn.close()
        return jsonify({"status": "error", "message": f'Could not read BLW template: {e}'}), 400

    race_data = {rid: _gather_race_export(c, rid) for rid in race_ids}
    sailors = {}
    for rid in race_ids:
        for row in race_data[rid]['rows']:
            sailors.setdefault(row['uid'], {
                'sail_no': row['sail_no'] or '',
                'cls': row['class_name'] or row['boat_class'] or '',
                'name': row['sailor_name'] or row['short_name'] or ''})
    uid_to_index, new_comp_lines, _all_comps = _blw_map_competitors(comps, sailors)
    conn.close()

    # RO decision 2026-12-30 (amendment after the first Sailwave test):
    # include ONLY sailors in the registry of the ticked races. Template
    # competitors who sail none of them are dropped entirely (their DNC
    # records inflated the scored points), and result records are written
    # ONLY for actual (sailor, race) participations - no DNC sets for
    # races a sailor did not sail.
    kept_indices = set(uid_to_index.values())
    kept_scaffolding = []
    for line in scaffolding:
        key, _value, f2, _f3 = _blw_parse_line(line)
        if key.startswith('comp') and f2 not in kept_indices:
            continue
        kept_scaffolding.append(line)

    out_lines = kept_scaffolding + new_comp_lines
    for n, rid in enumerate(race_ids, start=1):
        data = race_data[rid]
        race_date = _race_date(rid)
        race_number = _export_race_number(rid, race_date)
        rn = str(n)  # fresh race index (template races were stripped)
        out_lines.append(_blw_record('racerank', str(race_number), '', rn))
        out_lines.append(_blw_record('racesailed', '1', '', rn))
        out_lines.append(_blw_record('racestart', racestart, '', rn))
        for row in data['rows']:
            ci = uid_to_index.get(row['uid'])
            if ci is None:
                continue
            start = _race_start_fallback(data, row)
            finish = row['finish_time'] or ''
            laps = row['lap_count'] or 0
            code = _effective_code(data, row, start, finish)
            if finish:
                out_lines.append(_blw_record('rst', _blw_time_hms(start), ci, rn))
                out_lines.append(_blw_record('rft', _blw_time_hms(finish), ci, rn))
                out_lines.append(_blw_record('rele', _blw_elapsed(finish, start), ci, rn))
                out_lines.append(_blw_record('rlps', str(_export_laps_value(laps, finish)), ci, rn))
                out_lines.append(_blw_record('rrestyp', '4', ci, rn))
                if code:
                    out_lines.append(_blw_record('rcod', code, ci, rn))
            else:
                if code:
                    out_lines.append(_blw_record('rcod', code, ci, rn))
                out_lines.append(_blw_record('rlps', str(laps), ci, rn))
                out_lines.append(_blw_record('rrestyp', '3' if code else '0', ci, rn))
            out_lines.append(_blw_record('rdisc', '0', ci, rn))
            out_lines.append(_blw_record('srat', '0', ci, rn))
            out_lines.append(_blw_record('rrset', '0', ci, rn))

    body = ('\r\n'.join(out_lines) + '\r\n').encode('latin-1', errors='replace')
    return Response(
        body,
        mimetype='application/octet-stream',
        headers={'Content-Disposition': f'attachment; filename="{BLW_OUTPUT_FILENAME}"'}
    )


@app.route('/api/export-series-template')
def export_series_template():
    """The second of the "both files" pair as its OWN CSV download (never
    ZIPped together with the results - kanban "export to csv failed"):
    the Sailwave series-import template (RaceNo, RaceName, PublishedRaceDate,
    PublishedRaceTime) for the series the race belongs to. 404 when the
    race's date has no calendar series - the caller then downloads only the
    results CSV."""
    from flask import Response
    race_id = _resolve_export_race_id(request.args.get('race_id', type=int))
    if not race_id:
        return jsonify({"status": "error", "message": "No race to export"}), 400
    race_date = _race_date(race_id)
    regatta = get_calendar_event_for_date(race_date)
    if not regatta:
        # 204 (not a 404 JSON body): the End Race auto-download fires this
        # unconditionally, and an error body would be saved as a junk
        # "export-series-template" download. 204 = silent no-op.
        return '', 204
    series_csv, series_filename = build_series_template_csv(regatta, race_id)
    if not series_csv or not series_filename:
        return jsonify({"status": "error", "message": "Could not build the series template"}), 500
    return Response(
        series_csv,
        mimetype='text/csv',
        headers={'Content-Disposition': f'attachment; filename="{series_filename}"'}
    )


@app.route('/api/races')
def list_races():
    """Races for the export multi-select (kanban "export to csv failed": pick
    older race names/dates/numbers for amendment in Sailwave). Newest first."""
    conn = get_db_connection()
    c = conn.cursor()
    c.execute('SELECT race_id, start_time, end_time, status, abandoned, finalised_at FROM races ORDER BY race_id DESC LIMIT 100')
    rows = c.fetchall()
    conn.close()
    out = []
    for r in rows:
        rid = r['race_id']
        race_date = _race_date(rid)
        series = get_calendar_event_for_date(race_date) or ''
        number = _export_race_number(rid, race_date)
        abandoned = bool(r['abandoned'])
        finalised_at = r['finalised_at']
        label = f'Race {number} - {series or "no series"} - {race_date.strftime("%d-%m-%Y")} (#{rid})'
        if abandoned:
            label = '[ABANDONED] ' + label
        # RO decision 2026-12-30: status label only - provisional until the
        # RO review import finalises the race
        label += f' [FINALISED {_fmt_stamp(finalised_at)}]' if finalised_at else ' [PROVISIONAL]'
        out.append({
            'race_id': rid,
            'status': r['status'],
            'abandoned': abandoned,
            'finalised_at': finalised_at,
            'date': race_date.isoformat(),
            'end_time': r['end_time'],
            'series': series,
            'race_number': number,
            'label': label,
        })
    return jsonify({"status": "success", "races": out})

def _update_sailor_code(c, race_id, uid):
    """Recompute and store the Sailwave result code for one race_sailors row
    (Race_code_rules.md, RO clarification 2026-12-30: finished -> blank;
    no finish with 1+ recorded laps -> DNF; no finish with 0 laps -> DNS).
    Called after every lap / finish / undo / restore."""
    row = c.execute('''
        SELECT rs.lap_count, rs.finish_time
        FROM race_sailors rs
        WHERE rs.race_id = ? AND rs.uid = ?
    ''', (race_id, uid)).fetchone()
    if not row:
        return
    if row['finish_time']:
        code = ''
    elif row['lap_count'] and row['lap_count'] > 0:
        code = 'DNF'
    else:
        code = 'DNS'
    c.execute('UPDATE race_sailors SET code = ? WHERE race_id = ? AND uid = ?',
              (code, race_id, uid))


@app.route('/api/record-lap', methods=['POST'])
def record_lap():
    """Increment lap counter for a sailor. Requires sailor's class to have started."""
    conn = get_db_connection()
    c = conn.cursor()
    
    payload = request.get_json()
    race_id = app_state.get('race_id')
    uid = payload.get('uid')
    # Station that captured this (feature 4) - logged for per-screen Step Back
    try:
        station = int(payload.get('station'))
    except (TypeError, ValueError):
        station = None
    
    if not race_id or not uid:
        conn.close()
        return jsonify({"status": "error", "message": "No active race or invalid sailor"}), 400
    
    if app_state.get('race_ended'):
        conn.close()
        return jsonify({"status": "error", "message": "Race has ended"}), 400
    
    # Enforce: sailor's class must have started. Open-category sailors
    # (class not in the current Flag Machine sequence) are exempt - the
    # race start is their start.
    c.execute('SELECT class_id FROM sailors WHERE uid = ?', (uid,))
    srow = c.fetchone()
    class_id = srow['class_id'] if srow else None
    active_class_ids = get_active_class_ids_from_sequence()
    class_in_sequence = class_id is not None and class_id in active_class_ids
    if class_in_sequence and str(class_id) not in app_state.get('class_start_times', {}):
        conn.close()
        return jsonify({"status": "error", "message": "Class has not started yet"}), 400
    if not class_in_sequence and not open_class_started():
        conn.close()
        return jsonify({"status": "error", "message": "Open class has not started yet"}), 400
    
    # Double-capture guard (feature 4): the same sailor lapped twice within
    # 2 seconds is a double tap or both operators - reject it. Boats need
    # minutes per lap, so this never blocks a real lap.
    guard = c.execute('''SELECT timestamp FROM lap_records
                         WHERE race_id = ? AND uid = ?
                         ORDER BY lap_number DESC LIMIT 1''', (race_id, uid)).fetchone()
    if guard and guard['timestamp']:
        try:
            if (datetime.now() - datetime.fromisoformat(guard['timestamp'])).total_seconds() < 2:
                conn.close()
                return jsonify({"status": "error",
                                "message": "Lap already recorded for this sailor less than 2 seconds ago"}), 400
        except ValueError:
            pass
    
    try:
        # Ensure the sailor belongs to this race (open-category sailors are
        # not locked in by any class start, so join them on first interaction).
        # Locked: concurrent taps must not double-insert the sailor (bug 21).
        with RACE_STATE_LOCK:
            c.execute('SELECT id FROM race_sailors WHERE race_id = ? AND uid = ?', (race_id, uid))
            if not c.fetchone():
                c.execute('''
                    INSERT INTO race_sailors (race_id, uid, lap_count, placement)
                    VALUES (?, ?, 0, NULL)
                ''', (race_id, uid))

        # Increment lap count
        c.execute('''
            UPDATE race_sailors
            SET lap_count = lap_count + 1
            WHERE race_id = ? AND uid = ?
        ''', (race_id, uid))

        # Maintain the Sailwave result code (DNS/DNF per Race_code_rules.md)
        _update_sailor_code(c, race_id, uid)

        # Get new lap count
        lap_number = c.execute('''
            SELECT lap_count FROM race_sailors WHERE race_id = ? AND uid = ?
        ''', (race_id, uid)).fetchone()['lap_count']
        
        # Record lap
        lap_time = datetime.now().isoformat()
        cur = c.execute('''
            INSERT INTO lap_records (race_id, uid, lap_number, timestamp)
            VALUES (?, ?, ?, ?)
        ''', (race_id, uid, lap_number, lap_time))
        # Log the capture for per-station Step Back (feature 4)
        c.execute('''INSERT INTO capture_actions
                      (race_id, uid, action, station, timestamp, lap_number, ref_id)
                      VALUES (?, ?, 'lap', ?, ?, ?, ?)''',
                  (race_id, uid, station, lap_time, lap_number, cur.lastrowid))

        conn.commit()
        conn.close()

        return jsonify({"status": "success", "lap_count": lap_number, "last_lap_time": lap_time})
    except Exception as e:
        conn.close()
        return jsonify({"status": "error", "message": str(e)}), 400

@app.route('/api/mark-finish', methods=['POST'])
def mark_finish():
    """Mark a sailor as finished. Requires sailor's class to have started."""
    conn = get_db_connection()
    c = conn.cursor()
    
    payload = request.get_json()
    race_id = app_state.get('race_id')
    uid = payload.get('uid')
    # Station that captured this (feature 4) - logged for per-screen Step Back
    try:
        station = int(payload.get('station'))
    except (TypeError, ValueError):
        station = None
    
    if not race_id or not uid:
        conn.close()
        return jsonify({"status": "error", "message": "No active race or invalid sailor"}), 400
    
    if app_state.get('race_ended'):
        conn.close()
        return jsonify({"status": "error", "message": "Race has ended"}), 400
    
    # Enforce: sailor's class must have started. Open-category sailors
    # (class not in the current Flag Machine sequence) are exempt - the
    # race start is their start.
    c.execute('SELECT class_id FROM sailors WHERE uid = ?', (uid,))
    srow = c.fetchone()
    class_id = srow['class_id'] if srow else None
    active_class_ids = get_active_class_ids_from_sequence()
    class_in_sequence = class_id is not None and class_id in active_class_ids
    if class_in_sequence and str(class_id) not in app_state.get('class_start_times', {}):
        conn.close()
        return jsonify({"status": "error", "message": "Class has not started yet"}), 400
    if not class_in_sequence and not open_class_started():
        conn.close()
        return jsonify({"status": "error", "message": "Open class has not started yet"}), 400
    
    try:
        # Ensure the sailor belongs to this race (open-category sailors are
        # not locked in by any class start, so join them on first interaction).
        # Locked: concurrent taps must not double-insert the sailor (bug 21).
        with RACE_STATE_LOCK:
            c.execute('SELECT id FROM race_sailors WHERE race_id = ? AND uid = ?', (race_id, uid))
            if not c.fetchone():
                c.execute('''
                    INSERT INTO race_sailors (race_id, uid, lap_count, placement)
                    VALUES (?, ?, 0, NULL)
                ''', (race_id, uid))

        finish_time = datetime.now().isoformat()
        c.execute('''
            UPDATE race_sailors
            SET finish_time = ?
            WHERE race_id = ? AND uid = ?
        ''', (finish_time, race_id, uid))

        # Maintain the Sailwave result code (finished -> blank)
        _update_sailor_code(c, race_id, uid)

        # Log the capture for per-station Step Back (feature 4)
        c.execute('''INSERT INTO capture_actions
                      (race_id, uid, action, station, timestamp)
                      VALUES (?, ?, 'finish', ?, ?)''',
                  (race_id, uid, station, finish_time))
        
        conn.commit()
        conn.close()
        
        return jsonify({"status": "success", "finish_time": finish_time})
    except Exception as e:
        conn.close()
        return jsonify({"status": "error", "message": str(e)}), 400

def _normalize_station(payload):
    """Station param for undo/restore: must be 1 or 2."""
    try:
        station = int(payload.get('station'))
    except (TypeError, ValueError):
        station = 0
    return station if station in (1, 2) else None

@app.route('/api/undo-last', methods=['POST'])
def undo_last():
    """Step Back (feature 4): reverse THIS station's most recent capture.
    Lap: the logged lap record is removed and the lap count decremented.
    Finish: the finish time is cleared and the sailor returns to racing.
    The action stays in the log (undone=1) so /api/restore-last can
    re-apply it with the ORIGINAL timestamp. The undone action's time
    drops off the live sheet; all other times keep exact timestamps
    (agreed with the RO 2026-10-16)."""
    station = _normalize_station(request.get_json() or {})
    if station is None:
        return jsonify({"status": "error", "message": "station (1 or 2) required"}), 400
    race_id = app_state.get('race_id')
    if not race_id:
        return jsonify({"status": "error", "message": "No active race"}), 400
    conn = get_db_connection()
    c = conn.cursor()
    c.execute('''SELECT ca.*, s.short_name FROM capture_actions ca
                 JOIN sailors s ON s.uid = ca.uid
                 WHERE ca.race_id = ? AND ca.station = ? AND ca.undone = 0
                 ORDER BY ca.id DESC LIMIT 1''', (race_id, station))
    action = c.fetchone()
    if not action:
        conn.close()
        return jsonify({"status": "error",
                        "message": "Nothing to step back for this station"}), 404
    if action['action'] == 'lap':
        if not c.execute('SELECT id FROM lap_records WHERE id = ?',
                         (action['ref_id'],)).fetchone():
            conn.close()
            return jsonify({"status": "error",
                            "message": "That lap was already reversed"}), 409
        c.execute('DELETE FROM lap_records WHERE id = ?', (action['ref_id'],))
        c.execute('''UPDATE race_sailors SET lap_count = MAX(lap_count - 1, 0)
                     WHERE race_id = ? AND uid = ?''', (race_id, action['uid']))
    else:  # finish
        row = c.execute('''SELECT finish_time FROM race_sailors
                           WHERE race_id = ? AND uid = ?''',
                         (race_id, action['uid'])).fetchone()
        if (row['finish_time'] if row else None) != action['timestamp']:
            conn.close()
            return jsonify({"status": "error",
                            "message": "That finish was superseded by a later finish"}), 409
        c.execute('''UPDATE race_sailors SET finish_time = NULL
                     WHERE race_id = ? AND uid = ?''', (race_id, action['uid']))
    _update_sailor_code(c, race_id, action['uid'])
    c.execute('UPDATE capture_actions SET undone = 1, undone_at = ? WHERE id = ?',
              (datetime.now().isoformat(), action['id']))
    conn.commit()
    conn.close()
    app_state['sheet_version'] = app_state.get('sheet_version', 1) + 1
    return jsonify({
        "status": "success",
        "action": action['action'],
        "uid": action['uid'],
        "sailor": action['short_name'],
        "lap_number": action['lap_number'],
        "timestamp": action['timestamp'],
    })

@app.route('/api/restore-last', methods=['POST'])
def restore_last():
    """Restore this station's most recently undone capture with its
    ORIGINAL timestamp - the safety net behind instant Step Back."""
    station = _normalize_station(request.get_json() or {})
    if station is None:
        return jsonify({"status": "error", "message": "station (1 or 2) required"}), 400
    race_id = app_state.get('race_id')
    if not race_id:
        return jsonify({"status": "error", "message": "No active race"}), 400
    conn = get_db_connection()
    c = conn.cursor()
    c.execute('''SELECT ca.*, s.short_name FROM capture_actions ca
                 JOIN sailors s ON s.uid = ca.uid
                 WHERE ca.race_id = ? AND ca.station = ? AND ca.undone = 1
                 ORDER BY ca.undone_at DESC LIMIT 1''', (race_id, station))
    action = c.fetchone()
    if not action:
        conn.close()
        return jsonify({"status": "error",
                        "message": "Nothing undone to restore for this station"}), 404
    if action['action'] == 'lap':
        cur = c.execute('''INSERT INTO lap_records (race_id, uid, lap_number, timestamp)
                           VALUES (?, ?, ?, ?)''',
                         (race_id, action['uid'], action['lap_number'], action['timestamp']))
        c.execute('UPDATE capture_actions SET ref_id = ? WHERE id = ?',
                  (cur.lastrowid, action['id']))
        c.execute('''UPDATE race_sailors SET lap_count = lap_count + 1
                     WHERE race_id = ? AND uid = ?''', (race_id, action['uid']))
    else:  # finish
        row = c.execute('''SELECT finish_time FROM race_sailors
                           WHERE race_id = ? AND uid = ?''',
                         (race_id, action['uid'])).fetchone()
        if row and row['finish_time'] is not None:
            conn.close()
            return jsonify({"status": "error",
                            "message": "That sailor has finished again since - nothing restored"}), 409
        c.execute('''UPDATE race_sailors SET finish_time = ?
                     WHERE race_id = ? AND uid = ?''',
                  (action['timestamp'], race_id, action['uid']))
    _update_sailor_code(c, race_id, action['uid'])
    c.execute('UPDATE capture_actions SET undone = 0, undone_at = NULL WHERE id = ?',
              (action['id'],))
    conn.commit()
    conn.close()
    app_state['sheet_version'] = app_state.get('sheet_version', 1) + 1
    return jsonify({
        "status": "success",
        "action": action['action'],
        "uid": action['uid'],
        "sailor": action['short_name'],
        "lap_number": action['lap_number'],
        "timestamp": action['timestamp'],
    })

@app.route('/api/get-elapsed-time')
def get_elapsed_time():
    """Get elapsed time since the EARLIEST class start time (first flag to hit 00:00).
    Freezes at race_end_timestamp once the race has ended.
    """
    class_start_times = app_state.get('class_start_times', {})
    race_ended = app_state.get('race_ended', False)
    race_end_timestamp = app_state.get('race_end_timestamp')
    
    end_reference = datetime.fromisoformat(race_end_timestamp) if (race_ended and race_end_timestamp) else datetime.now()
    
    if class_start_times:
        earliest = min(class_start_times.values())
        start = datetime.fromisoformat(earliest)
        elapsed = end_reference - start
        seconds = max(0, int(elapsed.total_seconds()))
        return jsonify({
            "status": "success",
            "elapsed_seconds": seconds,
            "formatted": f"{seconds // 60:02d}:{seconds % 60:02d}",
            "frozen": race_ended
        })
    
    # Fallback: legacy race_start_timestamp (manual button before any class starts)
    if app_state.get('race_start_timestamp'):
        start = datetime.fromisoformat(app_state['race_start_timestamp'])
        elapsed = end_reference - start
        seconds = max(0, int(elapsed.total_seconds()))
        return jsonify({
            "status": "success",
            "elapsed_seconds": seconds,
            "formatted": f"{seconds // 60:02d}:{seconds % 60:02d}",
            "frozen": race_ended
        })
    return jsonify({"status": "error", "message": "No active race"}), 400

# ==================== SAILWAVE INTEGRATION ====================

def find_sailwave_source():
    """Locate the Sailwave competitor source file.
    Prefer the boat_master.htm listing (the club's actual Sailwave export,
    agreed with the RO 2026-10-16 - the 'Import Sailwave sailors' button
    reads it); fall back to Boats_Master.xml, then tempref/."""
    candidates = [
        # Sailwave writes Boats_master.htm; include case variants (some
        # setups match these case-sensitively)
        os.path.join(SAILWAVE_DB_FOLDER, 'Boats_master.htm'),
        os.path.join(SAILWAVE_DB_FOLDER, 'boat_master.htm'),
        os.path.join(os.path.dirname(__file__), 'tempref', 'boat_master.htm'),
        os.path.join(SAILWAVE_DB_FOLDER, 'Boats_Master.xml'),
        os.path.join(SAILWAVE_DB_FOLDER, 'boat_master.xml'),
        os.path.join(os.path.dirname(__file__), 'tempref', 'Boats_Master.xml'),
        os.path.join(os.path.dirname(__file__), 'tempref', 'boat_master.xml'),
    ]
    for p in candidates:
        if os.path.exists(p):
            return p
    return None


@app.route('/api/refresh-sailwave', methods=['POST'])
def refresh_sailwave():
    """
    Import/refresh sailor and boat class data from the Sailwave export.
    
    Reads boat_master.htm (the club's Sailwave HTML competitor list) when
    present, falling back to Boats_Master.xml, and updates score.db.
    
    Returns:
        {"status": "success", "message": "...", "imported": {...}}
    """
    import subprocess
    import sys
    
    # Path to the import script
    script_path = os.path.join(os.path.dirname(__file__), 'scripts', 'import_sailwave.py')
    
    # Check if import script exists
    if not os.path.exists(script_path):
        return jsonify({
            "status": "error",
            "message": f"Import script not found: {script_path}"
        }), 404
    
    # Locate the Sailwave XML source file (public folder first, then tempref)
    xml_path = find_sailwave_source()
    if not xml_path:
        return jsonify({
            "status": "error",
            "message": f"No boat_master.htm or Boats_Master.xml found in "
                       f"{SAILWAVE_DB_FOLDER} or the tempref/ folder."
        }), 404
    
    try:
        # Run the import script against the located source file
        result = subprocess.run(
            [sys.executable, script_path, '--xml-path', xml_path],
            capture_output=True,
            text=True,
            cwd=os.path.dirname(__file__)
        )
        
        if result.returncode == 0:
            # Parse the output to get statistics
            output_lines = result.stdout.split('\n')
            summary = {}
            
            for line in output_lines:
                if 'Boat Classes:' in line:
                    parts = line.strip().split(',')
                    for part in parts:
                        if 'new' in part:
                            summary['classes_new'] = int(part.split()[0])
                        elif 'updated' in part:
                            summary['classes_updated'] = int(part.split()[0])
                elif 'Sailors:' in line:
                    parts = line.strip().split(',')
                    for part in parts:
                        if 'new' in part:
                            summary['sailors_new'] = int(part.split()[0])
                        elif 'updated' in part:
                            summary['sailors_updated'] = int(part.split()[0])
                        elif 'skipped' in part:
                            summary['sailors_skipped'] = int(part.split()[0])
                elif 'Total Sailors in DB:' in line:
                    summary['total_sailors'] = int(line.strip().split(':')[-1].strip())
            
            return jsonify({
                "status": "success",
                "message": "Sailwave data refreshed successfully",
                "imported": summary,
                "output": result.stdout
            })
        else:
            return jsonify({
                "status": "error",
                "message": "Import failed",
                "error": result.stderr,
                "output": result.stdout
            }), 500
            
    except Exception as e:
        return jsonify({
            "status": "error",
            "message": f"Import failed: {str(e)}"
        }), 500


@app.route('/api/refresh-sailwave-status', methods=['GET'])
def refresh_sailwave_status():
    """
    Check if the Sailwave export (boat_master.htm preferred, else
    Boats_Master.xml) is available for import.
    
    Returns:
        {"status": "available" or "not_found", "path": "..."}
    """
    xml_path = find_sailwave_source()
    
    if xml_path:
        # Get file info
        stat = os.stat(xml_path)
        return jsonify({
            "status": "available",
            "path": xml_path,
            "size": stat.st_size,
            "modified": datetime.fromtimestamp(stat.st_mtime).isoformat()
        })
    else:
        return jsonify({
            "status": "not_found",
            "path": SAILWAVE_DB_FOLDER,
            "message": "boat_master.htm / Boats_Master.xml not found in the Sailwave database folder or tempref/."
        })


def clear_stale_station_assignments():
    """Station toggles are meant to be kept for the whole race DAY, but they
    persist in the DB across days/machines - stale toggles from a previous
    session left every current column on station 2, so Station 1 showed "No
    classes assigned" and ticked sailors never appeared on its sheet
    (report 2026-11-03, seen against v0.99 baseline - the loading code was
    unchanged, the DB rows were stale). Wipe them at startup when NO race is
    running (fresh day -> default split: first 3 columns on station 1); keep
    them while a race is RUNNING so a mid-day restart does not reshuffle the
    stations under the scorers. Returns the number of rows cleared."""
    conn = get_db_connection()
    c = conn.cursor()
    c.execute("SELECT COUNT(*) AS n FROM races WHERE status = 'RUNNING'")
    if c.fetchone()['n']:
        conn.close()
        return 0
    c.execute('DELETE FROM class_station_assignments')
    n = c.rowcount
    conn.commit()
    conn.close()
    return n


if __name__ == '__main__':
    # Bug 27: after a mid-race restart, adopt the RUNNING race from the DB
    # (recent) or close abandoned ones (stale) before serving. Runs in the
    # real entry point only - regression scripts import the module and swap
    # DB_PATH afterwards, so no import-time DB access may happen here.
    recover_running_race()
    cleared = clear_stale_station_assignments()
    if cleared:
        print(f"[stations] cleared {cleared} stale station assignment(s) from a previous day")
    app.run(host='localhost', port=5000, debug=True)
