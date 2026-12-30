"""Step 2 regression test (2026-12-30): RO end-of-day review round-trip +
combined Sailwave download + excluded races.

Covers:
1) /api/export-review-csv - ONE review CSV for the picked races, RaceID/UID
   key columns first, RAW database values in Code/Laps/FinishTime (so a
   no-op round-trip changes nothing), times HH:MM:SS.
2) /api/import-reviewed-csv - all-or-nothing validate-then-write; blank cell
   clears the field; finish times compare at second precision (original ISO
   with microseconds preserved); change summary old->new.
3) /api/export-race-csv?race_ids=a,b,c - one combined CSV, header once,
   races in earliest-start order, RaceNo per race.
4) Abandoned races (RO decision 2026-12-30, replaces the earlier 'excluded'
   flag): POST /api/races/<id>/abandoned; a legitimate status (e.g. wind
   dropped) - recorded + [ABANDONED] label in /api/races, but the race
   still numbers and exports normally (single + combined, normal RaceNo);
   the End Race choice modal offers a 'Race Abandoned' option.
5) /api/end-race returns has_results (laps or finishes recorded) for the
   End Race choice modal.
6) RO decisions 2026-12-30: races are PROVISIONAL (status label only) until
   a review import finalises them (races.finalised_at date stamp); every
   sailor row the import writes gets a last_edited date stamp (the audit
   trail), shown as the read-only LastEdited column in the review CSV; a
   failed import finalises nothing.

Runs against a scratch copy of score.db - real DB untouched.
"""
import csv
import io
import os
import re
import shutil
import sqlite3
import sys
import tempfile
from datetime import datetime, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.chdir(ROOT)

SCRATCH = 'tempref/score_review_flow.db'
shutil.copy('score.db', SCRATCH)
import app as m  # noqa: E402
m.DB_PATH = SCRATCH
m.init_finishsheet_tables()  # migrate the scratch copy (additive, idempotent)
m.recording_state['active'] = False

from scripts.seed_test_sailors import seed_fixture_sailors  # noqa: E402
from scripts.export_helper import build_fixture_xlsx, cal_text, get_results_csv  # noqa: E402

conn = sqlite3.connect(SCRATCH)
c = conn.cursor()
seed_fixture_sailors(conn)
# Hermetic: clear the race history copied from the live DB
for table in ('capture_actions', 'lap_records', 'race_sailors',
              'race_class_starts', 'race_open_starts', 'races'):
    c.execute(f'DELETE FROM {table}')

# Fixture calendar WITH a label list: the day's races carry Sailwave race
# numbers 4, 5, 6
RACE_DAY = datetime(2026, 10, 17, 13, 45, 0)
tempdir = tempfile.mkdtemp(prefix='reviewflow_')
fixture_cal = os.path.join(tempdir, 'HYC Calendar fixture.xlsx')
build_fixture_xlsx(fixture_cal, [
    (cal_text(RACE_DAY.date()), 0.5625, 'A Series (4, 5, 6) club racing'),
])
m.find_calendar_file = lambda calendar_path=None: fixture_cal

starling_id = c.execute(
    "SELECT class_id FROM boat_classes WHERE class_name LIKE '%Starling%'").fetchone()[0]
uids = [r[0] for r in c.execute(
    "SELECT uid FROM sailors WHERE class_id = ? LIMIT 3", (starling_id,)).fetchall()]
assert len(uids) == 3, f'need 3 fixture Starling sailors, got {uids}'


def make_race(start_dt):
    c.execute("INSERT INTO races (status) VALUES ('ENDED')")
    rid = c.execute("SELECT MAX(race_id) FROM races").fetchone()[0]
    c.execute("INSERT INTO race_class_starts (race_id, class_id, start_time, source, sequence_number) "
              "VALUES (?, ?, ?, 'flag_machine', 1)",
              (rid, starling_id, start_dt.isoformat()))
    return rid


# Race 1 of the day (-> label 4): three sailors in different states
race1 = make_race(RACE_DAY)
# A: finished, 2 laps, finish WITH microseconds (second-precision no-op test)
finish_a = (RACE_DAY + timedelta(minutes=32, seconds=56, microseconds=123000)).isoformat()
c.execute("INSERT INTO race_sailors (race_id, uid, lap_count, finish_time, code) VALUES (?, ?, 2, ?, '')",
          (race1, uids[0], finish_a))
# B: 1 lap, no finish, stored code EMPTY (raw review value must stay blank -
#    the automatic DNF is an export-time recompute, not a stored value)
c.execute("INSERT INTO race_sailors (race_id, uid, lap_count, finish_time, code) VALUES (?, ?, 1, NULL, '')",
          (race1, uids[1]))
# C: 0 laps, no finish, stored MANUAL code DSQ
c.execute("INSERT INTO race_sailors (race_id, uid, lap_count, finish_time, code) VALUES (?, ?, 0, NULL, 'DSQ')",
          (race1, uids[2]))
# Race 2 of the day, later start (-> label 5): sailor A finished
race2 = make_race(RACE_DAY + timedelta(hours=1))
c.execute("INSERT INTO race_sailors (race_id, uid, lap_count, finish_time, code) VALUES (?, ?, 1, ?, '')",
          (race2, uids[0], (RACE_DAY + timedelta(hours=1, minutes=30)).isoformat()))
# Race 3 of the day (-> label 6): started but NO sailors/laps (has_results=false)
race3 = make_race(RACE_DAY + timedelta(hours=2))
conn.commit()
conn.close()

client = m.app.test_client()
HTTP_TIME = re.compile(r'^\d{2}:\d{2}:\d{2}$')


def read_csv(resp):
    return list(csv.reader(io.StringIO(get_results_csv(resp))))


def db_rows():
    """Snapshot of race_sailors for change detection."""
    cn = sqlite3.connect(SCRATCH)
    rows = cn.execute('''SELECT race_id, uid, lap_count, finish_time, code, last_edited
                         FROM race_sailors ORDER BY race_id, uid''').fetchall()
    cn.close()
    return rows


def race_stamps():
    """Snapshot of races.finalised_at for change detection."""
    cn = sqlite3.connect(SCRATCH)
    rows = dict(cn.execute('SELECT race_id, finalised_at FROM races').fetchall())
    cn.close()
    return rows


# --- 1. review CSV: keys first, RAW values, HH:MM:SS ------------------------
resp = client.get(f'/api/export-review-csv?race_ids={race1}')
assert resp.status_code == 200, resp.get_data(as_text=True)
rows = read_csv(resp)
header = rows[0]
assert header[:2] == ['RaceID', 'UID'], f'key columns must come first: {header}'
assert header == ['RaceID', 'UID', 'Fleet', 'Class', 'SailNo', 'HelmName', 'Handicap',
                 'Series', 'Race', 'StartTime', 'FinishTime', 'Elapsed', 'Laps',
                 'LapTimes', 'Code', 'LastEdited'], f'unexpected review header: {header}'
data = [dict(zip(header, r)) for r in rows[1:]]
assert len(data) == 3, f'expected 3 sailors, got {len(data)}'
assert all(r['RaceID'] == str(race1) for r in data), 'RaceID key column filled'
by_uid = {r['UID']: r for r in data}
ra = by_uid[uids[0]]
assert ra['Laps'] == '2', f"raw laps: {ra}"
assert ra['FinishTime'] == '14:17:56' and HTTP_TIME.match(ra['FinishTime']), ra
assert ra['Code'] == '', f"raw stored code (blank), not recomputed: {ra}"
rb = by_uid[uids[1]]
assert rb['Laps'] == '1' and rb['FinishTime'] == '' and rb['Code'] == '', \
    f'raw values for the no-finish sailor (no automatic DNF in the review file): {rb}'
rc = by_uid[uids[2]]
assert rc['Code'] == 'DSQ', f'manual stored code shown raw: {rc}'
disp = resp.headers.get('Content-Disposition', '')
assert 'REVIEW' in disp and '.csv' in disp, disp
# RO decision 2026-12-30: races are PROVISIONAL until the review import
labels0 = {r['race_id']: r for r in client.get('/api/races').get_json()['races']}
assert labels0[race1]['finalised_at'] is None, labels0[race1]
assert '[PROVISIONAL]' in labels0[race1]['label'], labels0[race1]['label']
print('PASS: review CSV has RaceID/UID keys first, raw Code/Laps/FinishTime, HH:MM:SS times')
print('PASS: races start PROVISIONAL (status label only, finalised_at NULL)')

# multi-race review download: one header, both races' rows
resp = client.get(f'/api/export-review-csv?race_ids={race1},{race2}')
rows = read_csv(resp)
assert rows[0][:2] == ['RaceID', 'UID']
race_ids_in_file = {r[0] for r in rows[1:]}
assert race_ids_in_file == {str(race1), str(race2)}, race_ids_in_file
assert sum(1 for r in rows if r and r[0] == 'RaceID') == 1, 'header written once'
print('PASS: multi-race review CSV combines races under one header')

# --- 2. no-op round-trip: no sailor rows written, races finalised -----------
before = db_rows()
review_body = get_results_csv(client.get(f'/api/export-review-csv?race_ids={race1},{race2}'))
resp = client.post('/api/import-reviewed-csv', data=review_body,
                   content_type='text/csv')
data = resp.get_json()
assert resp.status_code == 200 and data['status'] == 'success', data
assert data['updated'] == 0, f'no-op round-trip must change no sailor rows: {data}'
assert db_rows() == before, 'sailor rows must be untouched by a no-op round-trip'
# RO decision 2026-12-30: importing a reviewed CSV finalises every race it
# contains - even when no sailor row needed changing
assert data['finalised'] == sorted([race1, race2]), data
fin = race_stamps()
assert fin[race1] and fin[race2], f'reviewed races must be finalised: {fin}'
print('PASS: no-op round-trip writes no sailor rows (second-precision compare) but finalises the reviewed races')

# --- 3. edited round-trip writes exactly the edited fields ------------------
rows = read_csv(client.get(f'/api/export-review-csv?race_ids={race1}'))
header = rows[0]
ix = {name: header.index(name) for name in ('RaceID', 'UID', 'Code', 'Laps', 'FinishTime')}
edited = [header]
for r in rows[1:]:
    r = list(r)
    if r[ix['UID']] == uids[0]:
        r[ix['Code']] = 'DSQ'          # blank -> DSQ
        r[ix['Laps']] = '3'            # 2 -> 3
        # FinishTime untouched (must keep original ISO incl. microseconds)
    elif r[ix['UID']] == uids[1]:
        r[ix['Code']] = 'dnf'          # case-insensitive
        r[ix['FinishTime']] = '14:30:00'  # blank -> new finish
    elif r[ix['UID']] == uids[2]:
        r[ix['Code']] = ''             # clear the manual DSQ
    edited.append(r)
buf = io.StringIO()
csv.writer(buf).writerows(edited)
resp = client.post('/api/import-reviewed-csv', data=buf.getvalue(),
                   content_type='text/csv')
data = resp.get_json()
assert resp.status_code == 200 and data['status'] == 'success', data
assert data['updated'] == 3, f'expected 3 updated rows: {data}'
summary = ' | '.join('; '.join(ch['changes']) for ch in data['changes'])
assert 'DSQ' in summary and 'Laps 2 -> 3' in summary and '14:30:00' in summary, summary
cn = sqlite3.connect(SCRATCH)
ra = cn.execute('SELECT lap_count, finish_time, code FROM race_sailors WHERE race_id=? AND uid=?',
                (race1, uids[0])).fetchone()
assert ra[0] == 3 and ra[2] == 'DSQ', ra
assert ra[1] == finish_a, f'untouched finish must keep original ISO+microseconds: {ra[1]!r} vs {finish_a!r}'
rb = cn.execute('SELECT lap_count, finish_time, code FROM race_sailors WHERE race_id=? AND uid=?',
                (race1, uids[1])).fetchone()
assert rb[2] == 'DNF' and rb[1] == '2026-10-17T14:30:00', rb
rc = cn.execute('SELECT code FROM race_sailors WHERE race_id=? AND uid=?',
                (race1, uids[2])).fetchone()
assert rc[0] == '', f'blank cell must clear the code: {rc}'
cn.close()
# RO decision 2026-12-30: edited rows carry a last_edited date stamp and
# the import finalises the race
assert data['finalised'] == [race1], data
cn = sqlite3.connect(SCRATCH)
stamps = dict(cn.execute('SELECT uid, last_edited FROM race_sailors WHERE race_id=?', (race1,)).fetchall())
race2_stamp = cn.execute('SELECT last_edited FROM race_sailors WHERE race_id=?', (race2,)).fetchone()[0]
cn.close()
assert all(stamps.get(u) for u in uids), f'edited rows must carry last_edited: {stamps}'
assert race2_stamp is None, f'untouched race rows keep last_edited NULL: {race2_stamp}'
labels1 = {r['race_id']: r for r in client.get('/api/races').get_json()['races']}
assert labels1[race1]['finalised_at'] and '[FINALISED' in labels1[race1]['label'], labels1[race1]
rows_chk = read_csv(client.get(f'/api/export-review-csv?race_ids={race1}'))
li = rows_chk[0].index('LastEdited')
assert all(r[li] for r in rows_chk[1:]), 'LastEdited column must show the date stamps'
print('PASS: edited round-trip writes Code/Laps/FinishTime, keeps untouched ISO, summary old->new')
print('PASS: edited rows date-stamped (last_edited), race FINALISED, label + review CSV show it')

# --- 4. blank cells clear fields --------------------------------------------
rows = read_csv(client.get(f'/api/export-review-csv?race_ids={race1}'))
header = rows[0]
ix = {name: header.index(name) for name in ('UID', 'Code', 'Laps', 'FinishTime')}
edited = [header]
for r in rows[1:]:
    r = list(r)
    if r[ix['UID']] == uids[0]:
        r[ix['Code']] = ''           # clear DSQ
        r[ix['Laps']] = ''           # blank -> 0
        r[ix['FinishTime']] = ''      # clear the finish
    edited.append(r)
buf = io.StringIO()
csv.writer(buf).writerows(edited)
resp = client.post('/api/import-reviewed-csv', data=buf.getvalue(), content_type='text/csv')
data = resp.get_json()
assert resp.status_code == 200 and data['updated'] == 1, data
cn = sqlite3.connect(SCRATCH)
ra = cn.execute('SELECT lap_count, finish_time, code FROM race_sailors WHERE race_id=? AND uid=?',
                (race1, uids[0])).fetchone()
cn.close()
assert ra == (0, None, ''), f'blank cells must clear laps/finish/code: {ra}'
print('PASS: blank cells clear Code / Laps / FinishTime')

# --- 5. all-or-nothing validation -------------------------------------------
before = db_rows()
fin_before = race_stamps()
good_row = [str(race1), uids[0], 'Starling', 'Starling', '1', 'A', '', 'A Series', 'Race 4',
            '13:45:00', '14:17:56', '', '2', '', 'DSQ']
bad_rows = [
    ['999999', uids[0], '', '', '', '', '', '', '', '', '', '', '2', '', 'DSQ'],   # unknown RaceID
    [str(race1), 'NO_SUCH_UID', '', '', '', '', '', '', '', '', '', '', '2', '', 'DSQ'],  # unknown UID
    [str(race1), uids[1], '', '', '', '', '', '', '', '', '', '', '1', '', 'XYZ'],  # bad code
    [str(race1), uids[1], '', '', '', '', '', '', '', '', '', '', 'abc', '', ''],   # bad laps
    [str(race1), uids[1], '', '', '', '', '', '', '', '', '25:99:99', '', '1', '', ''],  # bad time
]
header = ['RaceID', 'UID', 'Fleet', 'Class', 'SailNo', 'HelmName', 'Handicap',
          'Series', 'Race', 'StartTime', 'FinishTime', 'Elapsed', 'Laps', 'LapTimes', 'Code']
buf = io.StringIO()
csv.writer(buf).writerows([header, good_row] + bad_rows)
resp = client.post('/api/import-reviewed-csv', data=buf.getvalue(), content_type='text/csv')
data = resp.get_json()
assert resp.status_code == 400, f'invalid file must 400: {resp.status_code}'
assert data['status'] == 'error' and len(data['errors']) == 5, data
assert 'nothing was written' in data['message'], data['message']
assert db_rows() == before, 'NOTHING may be written when any row is invalid'
assert race_stamps() == fin_before, 'a failed import must not finalise anything'
print('PASS: all-or-nothing - 5 bad rows listed, valid row NOT written either')

# missing required column -> 400
resp = client.post('/api/import-reviewed-csv',
                   data='RaceID,UID,Code\n1,abc,DSQ\n', content_type='text/csv')
data = resp.get_json()
assert resp.status_code == 400 and 'Missing required column' in data['message'], data
print('PASS: missing required columns rejected with a clear message')

# --- 6. combined Sailwave export ---------------------------------------------
# deliberately out of order: must come out in earliest-start order
resp = client.get(f'/api/export-race-csv?race_ids={race2},{race1}')
assert resp.status_code == 200, resp.get_data(as_text=True)
body = get_results_csv(resp)
assert body.count('RaceNo,Class,SailNo') == 1, 'header must appear exactly once'
lines = body.strip().splitlines()
race_nos = [l.split(',')[0] for l in lines[1:]]
assert race_nos == ['4', '4', '4', '5'], f'earliest-start order, RaceNo per race: {race_nos}'
disp = resp.headers.get('Content-Disposition', '')
assert 'combined' in disp.lower() or 'races' in disp.lower(), disp
print(f'PASS: combined export - one header, earliest-start order, RaceNos {race_nos}: {disp}')

# unknown id in race_ids -> 400
resp = client.get(f'/api/export-race-csv?race_ids={race1},999999')
assert resp.status_code == 400, 'unknown race id must 400'
# malformed race_ids -> 400
resp = client.get('/api/export-race-csv?race_ids=abc')
assert resp.status_code == 400, 'malformed race_ids must 400'
print('PASS: unknown/malformed race_ids rejected')

# --- 7. abandoned races (RO decision 2026-12-30, replaces 'excluded') --------
# abandoned is a legitimate status (e.g. wind dropped): recorded + labelled,
# but the race still numbers and exports NORMALLY
resp = client.post(f'/api/races/{race2}/abandoned', json={'abandoned': True})
assert resp.status_code == 200 and resp.get_json()['abandoned'] is True, resp.get_json()

data = client.get('/api/races').get_json()
labels = {r['race_id']: r for r in data['races']}
assert labels[race2]['abandoned'] is True, labels[race2]
assert labels[race2]['label'].startswith('[ABANDONED]'), labels[race2]['label']
assert labels[race1]['abandoned'] is False
# numbering: abandoned races number normally (they still consume labels)
assert labels[race1]['race_number'] == 4, labels[race1]
assert labels[race2]['race_number'] == 5, labels[race2]
assert labels[race3]['race_number'] == 6, labels[race3]
print('PASS: abandoned flag stored, [ABANDONED] label, numbering unchanged (numbers normally)')

# abandoned races export normally - single and combined
resp = client.get(f'/api/export-race-csv?race_id={race2}')
assert resp.status_code == 200, f'abandoned race must export normally: {resp.status_code}'
row2 = get_results_csv(resp).strip().splitlines()[1].split(',')
assert row2[0] == '5', f'abandoned race keeps its normal RaceNo: {row2[0]}'
resp = client.get(f'/api/export-review-csv?race_ids={race2}')
assert resp.status_code == 200, 'abandoned race review download must work'
resp = client.get(f'/api/export-race-csv?race_ids={race1},{race2}')
assert resp.status_code == 200
race_nos = [l.split(',')[0] for l in get_results_csv(resp).strip().splitlines()[1:]]
assert race_nos == ['4', '4', '4', '5'], f'abandoned race included in combined export: {race_nos}'
# un-abandon clears the flag and label
resp = client.post(f'/api/races/{race2}/abandoned', json={'abandoned': False})
assert resp.get_json()['abandoned'] is False
labels = {r['race_id']: r for r in client.get('/api/races').get_json()['races']}
assert labels[race2]['abandoned'] is False and not labels[race2]['label'].startswith('[ABANDONED]'), labels[race2]
print('PASS: abandoned races export normally (single + combined, normal RaceNo), un-abandon clears flag + label')

# --- 8. /api/end-race has_results ----------------------------------------------
m.app_state['race_id'] = race3
m.app_state['race_ended'] = False
resp = client.post('/api/end-race')
data = resp.get_json()
assert resp.status_code == 200 and data['has_results'] is False, \
    f'race with no laps/finishes must report has_results=false: {data}'
m.app_state['race_id'] = race1
m.app_state['race_ended'] = False
resp = client.post('/api/end-race')
data = resp.get_json()
assert resp.status_code == 200 and data['has_results'] is True, \
    f'race with results must report has_results=true: {data}'
m.app_state['race_id'] = None
m.app_state['race_ended'] = False
print('PASS: /api/end-race reports has_results for the End Race choice modal')

shutil.rmtree(tempdir)
os.remove(SCRATCH)
print()
print('ALL STEP-2 REVIEW FLOW CHECKS PASS')
