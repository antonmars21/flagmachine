"""Regression test for the standalone output.blw export (RO decision 2026-12-30).

/api/export-blw?race_ids=a,b,c builds output.blw from a copy of the club
template .blw (BLW_TEMPLATE_PATH): scaffolding (ser*/scr*/column/ui/prize)
and ALL competitor definitions kept, template races + results stripped, the
ticked races appended as RAW records only (rst/rft/rele/rlps/rcod + the
rrestyp/rdisc/srat/rrset convention records). NO calculated fields (rpos,
rpts, rcor, comptotal, compnett, comprank) are ever written - Sailwave
calculates all scoring when the RO opens the file.

Conventions verified against A_Series_2026-2027_unscored.blw:
- records are "key","value","competitorIndex","raceIndex" (CRLF lines)
- RO amendment 2026-12-30 (after the first Sailwave test): ONLY sailors in
  the registry of the ticked races are included - template competitors who
  sail none of them are dropped entirely (their DNC records inflated the
  scored points), and result records are written ONLY for actual
  (sailor, race) participations, never for races not sailed
- finishers: rst/rft/rele/rlps + rrestyp=4; coded non-finishers: rcod +
  rrestyp=3; times HH:MM:SS, elapsed H:MM:SS
- competitor matching: sail number + class, then helm name + class;
  unmatched sailors are appended as new competitors (fresh indices)

Runs against a scratch copy of score.db - real DB untouched.
"""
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

SCRATCH = 'tempref/score_export_blw.db'
shutil.copy('score.db', SCRATCH)
import app as m  # noqa: E402
m.DB_PATH = SCRATCH
m.init_finishsheet_tables()
m.recording_state['active'] = False

from scripts.export_helper import build_fixture_xlsx, cal_text  # noqa: E402

conn = sqlite3.connect(SCRATCH)
c = conn.cursor()
# Hermetic: clear the race history copied from the live DB
for table in ('capture_actions', 'lap_records', 'race_sailors',
              'race_class_starts', 'race_open_starts', 'races'):
    c.execute(f'DELETE FROM {table}')

# Classes + four test sailors: three match the fixture template competitors
# (by sail no + class + name), one (Dave New) matches nobody -> appended.
for cls in ('Ilca 6', 'Starling'):
    c.execute('INSERT OR IGNORE INTO boat_classes (class_name) VALUES (?)', (cls,))
ilca_id = c.execute("SELECT class_id FROM boat_classes WHERE class_name='Ilca 6'").fetchone()[0]
stars_id = c.execute("SELECT class_id FROM boat_classes WHERE class_name='Starling'").fetchone()[0]
SAILORS = [
    ('UID-ALICE', 'Alice Smith', 'Alice', '111', 'Ilca 6', ilca_id),    # template comp 10
    ('UID-BOB', 'Bob Jones', 'Bob', '222', 'Ilca 6', ilca_id),          # template comp 11
    ('UID-CAROL', 'Carol White', 'Carol', '333', 'Starling', stars_id), # template comp 12
    ('UID-DAVE', 'Dave New', 'Dave', '444', 'Ilca 6', ilca_id),         # no template match
]
for uid, name, short, sail_no, boat_class, class_id in SAILORS:
    c.execute('''INSERT OR REPLACE INTO sailors
                 (uid, sailor_name, short_name, sail_no, boat_class, handicap,
                  seed, class_id, racing_today, status)
                 VALUES (?, ?, ?, ?, ?, 1.0, 0, ?, 0, 'racing')''',
              (uid, name, short, sail_no, boat_class, class_id))

# Fixture calendar with labels so RaceNo is deterministic (1, 2)
RACE_DAY = datetime(2026, 10, 17, 13, 45, 0)
tempdir = tempfile.mkdtemp(prefix='blwtest_')
fixture_cal = os.path.join(tempdir, 'HYC Calendar fixture.xlsx')
build_fixture_xlsx(fixture_cal, [
    (cal_text(RACE_DAY.date()), 0.5625, 'Test Series (1, 2) club racing'),
])
m.find_calendar_file = lambda calendar_path=None: fixture_cal


def make_race(start_dt):
    c.execute("INSERT INTO races (status) VALUES ('ENDED')")
    rid = c.execute("SELECT MAX(race_id) FROM races").fetchone()[0]
    c.execute("INSERT INTO race_class_starts (race_id, class_id, start_time, source, sequence_number) "
              "VALUES (?, ?, ?, 'flag_machine', 1)",
              (rid, ilca_id, start_dt.isoformat()))
    c.execute("INSERT INTO race_class_starts (race_id, class_id, start_time, source, sequence_number) "
              "VALUES (?, ?, ?, 'flag_machine', 2)",
              (rid, stars_id, start_dt.isoformat()))
    return rid


race1 = make_race(RACE_DAY)
race2 = make_race(RACE_DAY + timedelta(hours=1))
# race1: Alice finisher (2 laps), Bob finisher (1 lap), Carol DNF (1 lap, no
# finish), Dave DNS (0 laps, no finish)
c.execute("INSERT INTO race_sailors (race_id, uid, lap_count, finish_time, code) VALUES (?, ?, 2, ?, '')",
          (race1, 'UID-ALICE', (RACE_DAY + timedelta(minutes=45)).isoformat()))
c.execute("INSERT INTO race_sailors (race_id, uid, lap_count, finish_time, code) VALUES (?, ?, 1, ?, '')",
          (race1, 'UID-BOB', (RACE_DAY + timedelta(minutes=50)).isoformat()))
c.execute("INSERT INTO race_sailors (race_id, uid, lap_count, finish_time, code) VALUES (?, ?, 1, NULL, '')",
          (race1, 'UID-CAROL'))
c.execute("INSERT INTO race_sailors (race_id, uid, lap_count, finish_time, code) VALUES (?, ?, 0, NULL, '')",
          (race1, 'UID-DAVE'))
# race2: only Alice sails - Bob/Carol/Dave get NO records for race 2
c.execute("INSERT INTO race_sailors (race_id, uid, lap_count, finish_time, code) VALUES (?, ?, 3, ?, '')",
          (race2, 'UID-ALICE', (RACE_DAY + timedelta(hours=1, minutes=40)).isoformat()))
conn.commit()
conn.close()

# Fixture template .blw - pattern-faithful to the club's real template:
# scaffolding + 4 competitors (indices 10,11,12,13) + 2 template races
# (indices 5,6) with result records that MUST be stripped.
# Eve Long (13) is in the template but sails NONE of the ticked races and is
# not in the registry - under the RO amendment her records must be dropped.
TEMPLATE = os.path.join(tempdir, 'template.blw')
COMP_FLAGS = ['compalias', 'compexclude', 'compmedicalflag', 'comphigh']
lines = [
    '"serversion","2.38.02","",""',
    '"serevent","Test Series","",""',
    '"scrname","Low Point","",""',
    '"scrpointssystem","1","",""',
]
for idx, helm, sailno, cls in (('10', 'Alice Smith', '111', 'Ilca 6'),
                               ('11', 'Bob Jones', '222', 'Ilca 6'),
                               ('12', 'Carol White', '333', 'Starling'),
                               ('13', 'Eve Long', '555', 'Starling')):
    lines.append(f'"comphelmname","{helm}","{idx}",""')
    lines.append(f'"compsailno","{sailno}","{idx}",""')
    lines.append(f'"compclass","{cls}","{idx}",""')
    for flag in COMP_FLAGS:
        lines.append(f'"{flag}","0","{idx}",""')
for ridx, rank in (('5', '1'), ('6', '2')):
    lines.append(f'"racerank","{rank}","","{ridx}"')
    lines.append(f'"racesailed","1","","{ridx}"')
    lines.append(f'"racestart","||Place|Start 1|||0||0|0||||1","","{ridx}"')
# template result records (must be stripped from the output)
lines += [
    '"rst","13:45:00","10","5"',
    '"rft","14:30:00","10","5"',
    '"rele","0:45:00","10","5"',
    '"rlps","2","10","5"',
    '"rrestyp","4","10","5"',
    '"rdisc","0","10","5"',
    '"srat","0","10","5"',
    '"rrset","0","10","5"',
    '"rcod","DNF","11","6"',
    '"rrestyp","3","11","6"',
    '"rpos","1","10","5"',      # calculated key - must never appear in output
    '"rpts","1","10","5"',
    '"comptotal","10","10",""',  # calculated comp key - must be stripped
]
lines.append('"column","1|AltSailNo|15|No|No|40||","",""')
lines.append('"ui","1|0|0","",""')
with open(TEMPLATE, 'w', encoding='latin-1', newline='') as f:
    f.write('\r\n'.join(lines) + '\r\n')
m.BLW_TEMPLATE_PATH = TEMPLATE

client = m.app.test_client()


def parse_blw(body):
    """Parse output.blw text into a list of (key, value, f2, f3) tuples."""
    out = []
    for line in body.split('\r\n'):
        if not line.strip():
            continue
        parts = re.findall(r'"([^"]*)"', line)
        parts += [''] * (4 - len(parts))
        out.append((parts[0], parts[1], parts[2], parts[3]))
    return out


def records(recs, key, f2=None, f3=None):
    return [r for r in recs if r[0] == key
            and (f2 is None or r[2] == f2) and (f3 is None or r[3] == f3)]


# --- 1. combined export: one file, raw records only --------------------------
resp = client.get(f'/api/export-blw?race_ids={race1},{race2}')
assert resp.status_code == 200, resp.get_data(as_text=True)[:400]
disp = resp.headers.get('Content-Disposition', '')
assert 'filename="output.blw"' in disp, disp
body = resp.get_data(as_text=True)
assert '\r\n' in body, 'blw lines must be CRLF terminated'
recs = parse_blw(body)
keys = {r[0] for r in recs}

# scaffolding preserved
for k in ('serversion', 'serevent', 'scrname', 'scrpointssystem', 'column', 'ui'):
    assert k in keys, f'scaffolding key {k} missing from output'
# competitor definitions kept ONLY for registry sailors of the ticked races:
# Alice/Bob/Carol (10/11/12) + Dave appended; Eve Long (13, template-only,
# sails nothing) dropped entirely
assert len(records(recs, 'comphelmname')) == 4, '3 registry + 1 new competitor expected'
assert not [r for r in recs if r[2] == '13'], 'Eve Long (template comp 13) must be dropped entirely'
assert not [r for r in recs if r[1] == 'Eve Long'], 'Eve Long must not appear anywhere in output'
# template races + results STRIPPED: no record may reference race 5 or 6
assert not [r for r in recs if r[3] in ('5', '6')], 'template race indices must be stripped'
assert not records(recs, 'rpos') and not records(recs, 'rpts') and not records(recs, 'rcor'), \
    'calculated keys must never be written'
assert not records(recs, 'comptotal') and not records(recs, 'compnett') and not records(recs, 'comprank'), \
    'calculated comp keys must be stripped'
print('PASS: scaffolding + competitors kept, template races/results stripped, no calculated keys')

# new races appended with fresh indices 1,2 and our RaceNo from calendar labels
ranks = records(recs, 'racerank')
assert sorted(r[3] for r in ranks) == ['1', '2'], ranks
assert sorted(r[1] for r in ranks) == ['1', '2'], f'RacNo from calendar labels: {ranks}'
assert len(records(recs, 'racesailed')) == 2
assert len(records(recs, 'racestart')) == 2
assert records(recs, 'racestart')[0][1] == '||Place|Start 1|||0||0|0||||1', 'template racestart reused'
print('PASS: ticked races appended with fresh indices, RaceNo from calendar labels, template racestart reused')

# competitor matching: Alice/Bob/Carol keep template indices 10/11/12
alice = records(recs, 'comphelmname', f2='10')
assert alice and alice[0][1] == 'Alice Smith', alice
# Dave New appended as a NEW competitor with a fresh index (14 - template
# now runs to 13, and Eve's dropped index is NOT reused)
dave = [r for r in records(recs, 'comphelmname') if r[1] == 'Dave New']
assert len(dave) == 1 and dave[0][2] == '14', f'Dave must be appended as competitor 14: {dave}'
for flag in COMP_FLAGS + ['compsailno', 'compclass']:
    assert records(recs, flag, f2='14'), f'new competitor missing {flag}'
print('PASS: competitor matching by sail no + class + name; unmatched sailor appended (index 14); template-only competitor dropped')

# finisher records (Alice, race 1 -> f3='1', competitor 10)
r = {k: records(recs, k, f2='10', f3='1') for k in
     ('rst', 'rft', 'rele', 'rlps', 'rrestyp', 'rdisc', 'srat', 'rrset')}
assert r['rst'][0][1] == '13:45:00', r['rst']
assert r['rft'][0][1] == '14:30:00', r['rft']
assert r['rele'][0][1] == '0:45:00', f"elapsed H:MM:SS: {r['rele']}"
assert r['rlps'][0][1] == '2', r['rlps']
assert r['rrestyp'][0][1] == '4', r['rrestyp']
assert r['rdisc'][0][1] == '0' and r['srat'][0][1] == '0' and r['rrset'][0][1] == '0'
assert not records(recs, 'rcod', f2='10', f3='1'), 'finisher with blank code gets no rcod'
# Bob finisher race1: 1 lap
export_laps_bob = records(recs, 'rlps', f2='11', f3='1')
assert export_laps_bob[0][1] == '1', export_laps_bob
print('PASS: finisher records rst/rft/rele/rlps/rrestyp=4 with template conventions')

# Carol DNF race1 (competitor 12): rcod + rrestyp=3, no rft
assert records(recs, 'rcod', f2='12', f3='1')[0][1] == 'DNF'
assert records(recs, 'rrestyp', f2='12', f3='1')[0][1] == '3'
assert not records(recs, 'rft', f2='12', f3='1'), 'DNF must not have a finish time'
assert records(recs, 'rlps', f2='12', f3='1')[0][1] == '1'
# Dave DNS race1 (competitor 14): rcod DNS + rrestyp=3, rlps 0
assert records(recs, 'rcod', f2='14', f3='1')[0][1] == 'DNS'
assert records(recs, 'rrestyp', f2='14', f3='1')[0][1] == '3'
assert records(recs, 'rlps', f2='14', f3='1')[0][1] == '0'
print('PASS: coded non-finisher records rcod + rrestyp=3 (DNF and DNS)')

# RO amendment: NO records for races a sailor did not sail. Bob/Carol/Dave
# have no race-2 rows, so nothing may be written for them at f3='2' -
# in particular no DNC/rrestyp=0 sets (those inflated Sailwave's points).
for ci in ('11', '12', '14'):
    assert not [r for r in recs if r[2] == ci and r[3] == '2'], \
        f'competitor {ci} must have NO records for race 2'
# rrestyp only for actual participations: race1 has 4 sailors, race2 has 1
assert len(records(recs, 'rrestyp')) == 5, f"expected 5 rrestyp records: {len(records(recs, 'rrestyp'))}"
print('PASS: no records for non-participations; rrestyp only for actual (sailor, race) rows (4+1=5)')

# --- 2. single race export ----------------------------------------------------
resp = client.get(f'/api/export-blw?race_ids={race1}')
assert resp.status_code == 200
recs1 = parse_blw(resp.get_data(as_text=True))
assert sorted({r[3] for r in records(recs1, 'racerank')}) == ['1'], 'single race -> one race index'
assert not [r for r in recs1 if r[3] == '2'], 'single export must not include race 2'
print('PASS: single-race export produces one-race output.blw')

# --- 3. error cases -----------------------------------------------------------
resp = client.get('/api/export-blw?race_ids=999999')
assert resp.status_code == 400, 'unknown race id must 400'
resp = client.get('/api/export-blw')
assert resp.status_code == 400, 'no race_ids must 400'
m.BLW_TEMPLATE_PATH = os.path.join(tempdir, 'nonexistent.blw')
resp = client.get(f'/api/export-blw?race_ids={race1}')
assert resp.status_code == 400 and 'template not found' in resp.get_json()['message'].lower()
m.BLW_TEMPLATE_PATH = TEMPLATE
print('PASS: unknown id / no ids / missing template all rejected with clear errors')

# --- 4. template path config: START.bat env var wins over module default ------
m.BLW_TEMPLATE_PATH = os.path.join(tempdir, 'nonexistent-default.blw')
os.environ['BLW_TEMPLATE_PATH'] = TEMPLATE
assert m._blw_template_path() == TEMPLATE, 'env var must win over module default'
resp = client.get(f'/api/export-blw?race_ids={race1}')
assert resp.status_code == 200, 'export must use the env-var template'
os.environ['BLW_TEMPLATE_PATH'] = os.path.join(tempdir, 'missing-env.blw')
resp = client.get(f'/api/export-blw?race_ids={race1}')
assert resp.status_code == 400 and 'missing-env' in resp.get_json()['message'], \
    'error must name the env-var path so a misconfigured START.bat is diagnosable'
del os.environ['BLW_TEMPLATE_PATH']
assert m._blw_template_path() == m.BLW_TEMPLATE_PATH, 'unset env falls back to the module default'
m.BLW_TEMPLATE_PATH = TEMPLATE
print('PASS: BLW_TEMPLATE_PATH env var (START.bat location config) overrides the module default; unset falls back')

shutil.rmtree(tempdir)
os.remove(SCRATCH)
print()
print('ALL OUTPUT.BLW EXPORT CHECKS PASS')
