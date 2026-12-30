"""Regression test for the DEFAULT Sailwave import CSV export (2026-12-30).

The default /api/export-race-csv format is now the Sailwave File+Import Race
Results layout (sailwave.com 'How do I import a list of race results'):
    RaceNo, Class, SailNo, HelmName, Start, Finish, Laps, Code,
    RaceName, PublishedRaceDate, PublishedRaceTime
- Times are HH:MM:SS (Sailwave calculates elapsed itself).
- RaceNo comes from the calendar day's label list ('A Series (4, 5, 6)
  club racing'): the day's races in start order take those numbers.
- Laps: a sailor who finished always exports at least 1 (finishing at the
  end of lap 1 records lap_count 0 - export-time fix until the recording
  logic is corrected).
- Code: automatic codes (blank/DNS/DNF) are recomputed from current data per
  the RO-clarified rule (2026-12-30): finished -> blank; no finish + 1+ laps
  -> DNF; no finish + 0 laps -> DNS. A stored code outside that set (e.g.
  DSQ) is respected.
- ?format=full keeps the previous club-record layout; ?format=detailed the
  legacy human-readable one.

Runs against a scratch copy of score.db - real DB untouched.
"""
import os
import re
import shutil
import sqlite3
import sys
from datetime import datetime, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.chdir(ROOT)

SCRATCH = 'tempref/score_sailwave_import.db'
shutil.copy('score.db', SCRATCH)
import app as m  # noqa: E402
m.DB_PATH = SCRATCH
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
# numbers 4, 5, 6 (the club calendar labels each series day)
RACE_DAY = datetime(2026, 10, 17, 13, 45, 0)
import tempfile  # noqa: E402
tempdir = tempfile.mkdtemp(prefix='swimport_')
fixture_cal = os.path.join(tempdir, 'HYC Calendar fixture.xlsx')
build_fixture_xlsx(fixture_cal, [
    (cal_text(RACE_DAY.date()), 0.5625, 'A Series (4, 5, 6) club racing'),
])
m.find_calendar_file = lambda calendar_path=None: fixture_cal

starling_id = c.execute(
    "SELECT class_id FROM boat_classes WHERE class_name LIKE '%Starling%'").fetchone()[0]
uids = [r[0] for r in c.execute(
    "SELECT uid FROM sailors WHERE class_id = ? LIMIT 4", (starling_id,)).fetchall()]
assert len(uids) == 4, f'need 4 fixture Starling sailors, got {uids}'


def make_race(start_dt):
    c.execute("INSERT INTO races (status) VALUES ('ENDED')")
    rid = c.execute("SELECT MAX(race_id) FROM races").fetchone()[0]
    c.execute("INSERT INTO race_class_starts (race_id, class_id, start_time, source, sequence_number) "
              "VALUES (?, ?, ?, 'flag_machine', 1)",
              (rid, starling_id, start_dt.isoformat()))
    return rid


# Race 1 of the day (-> label 4): four sailors in different states
race1 = make_race(RACE_DAY)
finish1 = (RACE_DAY + timedelta(minutes=32, seconds=56)).isoformat()
# A: finished but lap_count 0 (the finish-at-end-of-lap-1 bug) -> exports Laps 1
c.execute("INSERT INTO race_sailors (race_id, uid, lap_count, finish_time, code) VALUES (?, ?, 0, ?, '')",
          (race1, uids[0], finish1))
# B: finished with 2 laps -> Laps 2
c.execute("INSERT INTO race_sailors (race_id, uid, lap_count, finish_time, code) VALUES (?, ?, 2, ?, '')",
          (race1, uids[1], (RACE_DAY + timedelta(minutes=40)).isoformat()))
# C: 1 lap, no finish, stored code EMPTY -> recomputed DNF (new rule)
c.execute("INSERT INTO race_sailors (race_id, uid, lap_count, finish_time, code) VALUES (?, ?, 1, NULL, '')",
          (race1, uids[2]))
# D: 0 laps, no finish, stored code EMPTY -> recomputed DNS (new rule:
# signed on but did not start)
c.execute("INSERT INTO race_sailors (race_id, uid, lap_count, finish_time, code) VALUES (?, ?, 0, NULL, '')",
          (race1, uids[3]))
# E: any other sailor, 0 laps, no finish, stored MANUAL code DSQ -> respected
row_e = c.execute('''SELECT s.uid, COALESCE(bc.class_name, s.boat_class) AS cls
                     FROM sailors s LEFT JOIN boat_classes bc ON s.class_id = bc.class_id
                     WHERE s.uid NOT IN (?, ?, ?, ?) LIMIT 1''',
                  uids).fetchone()
uid_e, class_e = row_e[0], row_e[1]
c.execute("INSERT INTO race_sailors (race_id, uid, lap_count, finish_time, code) VALUES (?, ?, 0, NULL, 'DSQ')",
          (race1, uid_e))
# Race 2 of the day, later start (-> label 5)
race2 = make_race(RACE_DAY + timedelta(hours=1))
c.execute("INSERT INTO race_sailors (race_id, uid, lap_count, finish_time, code) VALUES (?, ?, 1, ?, '')",
          (race2, uids[0], (RACE_DAY + timedelta(hours=1, minutes=30)).isoformat()))
conn.commit()
conn.close()

client = m.app.test_client()
HTTP_TIME = re.compile(r'^\d{2}:\d{2}:\d{2}$')

# --- default format is the Sailwave import layout ---------------------------
resp = client.get(f'/api/export-race-csv?race_id={race1}')
assert resp.status_code == 200, resp.get_data(as_text=True)
body = get_results_csv(resp)
lines = body.strip().splitlines()
header = lines[0]
assert header == ('RaceNo,Class,SailNo,HelmName,Start,Finish,Laps,Code,'
                  'RaceName,PublishedRaceDate,PublishedRaceTime'), f'unexpected header: {header!r}'
print('PASS: default header is the Sailwave import layout')

rows = [dict(zip(header.split(','), l.split(','))) for l in lines[1:]]
assert len(rows) == 5, f'expected 5 sailors, got {len(rows)}'
_name_conn = sqlite3.connect(SCRATCH)
names = dict(_name_conn.execute(
    f"SELECT uid, sailor_name FROM sailors WHERE uid IN ({','.join('?' * (len(uids) + 1))})",
    list(uids) + [uid_e]).fetchall())
_name_conn.close()
for r in rows:
    assert r['RaceNo'] == '4', f"label numbering: first race of the day must be RaceNo 4, got {r['RaceNo']}"
    assert r['RaceName'] == 'Race 4', r
    assert r['PublishedRaceDate'] == '17/10/2026', r
    assert HTTP_TIME.match(r['PublishedRaceTime']), f"PublishedRaceTime not HH:MM:SS: {r['PublishedRaceTime']!r}"
for r in rows:
    if r['HelmName'] != names[uid_e]:
        assert r['Class'] == 'Starling', r
print('PASS: RaceNo from calendar labels (4), RaceName/PublishedRaceDate/PublishedRaceTime filled')

by_uid_name = {r['HelmName']: r for r in rows}
rA = by_uid_name[names[uids[0]]]
assert rA['Laps'] == '1', f"0-lap finisher must export Laps 1 (got {rA['Laps']})"
assert HTTP_TIME.match(rA['Start']) and HTTP_TIME.match(rA['Finish']), f'times not HH:MM:SS: {rA}'
assert rA['Start'] == RACE_DAY.strftime('%H:%M:%S'), rA
assert rA['Finish'] == (RACE_DAY + timedelta(minutes=32, seconds=56)).strftime('%H:%M:%S'), rA
assert rA['Code'] == '', rA
rB = by_uid_name[names[uids[1]]]
assert rB['Laps'] == '2', f"2-lap finisher must keep Laps 2 (got {rB['Laps']})"
rC = by_uid_name[names[uids[2]]]
assert rC['Code'] == 'DNF' and rC['Finish'] == '' and rC['Laps'] == '1', \
    f'1 lap + no finish must recompute DNF: {rC}'
rD = by_uid_name[names[uids[3]]]
assert rD['Code'] == 'DNS', f'0 laps + no finish must recompute DNS: {rD}'
rE = by_uid_name[names[uid_e]]
assert rE['Code'] == 'DSQ', f'manual stored code must be respected: {rE}'
assert rE['Class'] == class_e, rE
print('PASS: HH:MM:SS times, 0->1 lap fix, recomputed DNF/DNS per clarified rule, manual code respected')

# --- second race of the same day takes the next label -----------------------
resp = client.get(f'/api/export-race-csv?race_id={race2}')
body2 = get_results_csv(resp)
row2 = body2.strip().splitlines()[1].split(',')
assert row2[0] == '5', f'second race of the day must be RaceNo 5, got {row2[0]}'
assert row2[8] == 'Race 5', row2
print('PASS: same-day races take consecutive labels (4 then 5)')

# --- /api/races list uses the same numbers ----------------------------------
data = client.get('/api/races').get_json()
labels = {r['race_id']: r for r in data['races']}
assert labels[race1]['race_number'] == 4, labels[race1]
assert labels[race2]['race_number'] == 5, labels[race2]
assert 'Race 4' in labels[race1]['label'], labels[race1]['label']
print('PASS: /api/races labels carry the same label-based race numbers')

# --- filename still series-named --------------------------------------------
disp = resp.headers.get('Content-Disposition', '')
assert 'A Series' in disp and '.csv' in disp, disp
print(f'PASS: filename series-named: {disp}')

# --- format=full and format=detailed still available -------------------------
full = get_results_csv(client.get(f'/api/export-race-csv?race_id={race1}&format=full'))
assert full.splitlines()[0].startswith('Fleet,Class,SailNo,HelmName,Handicap,Series,Race,'), \
    full.splitlines()[0]
detailed = get_results_csv(client.get(f'/api/export-race-csv?race_id={race1}&format=detailed'))
assert 'Sequence' in detailed.splitlines()[0] and 'Lap Times' in detailed.splitlines()[0]
print('PASS: ?format=full (previous layout) and ?format=detailed (legacy) still available')

shutil.rmtree(tempdir)
os.remove(SCRATCH)
print()
print('ALL SAILWAVE IMPORT FORMAT CHECKS PASS')
