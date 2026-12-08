"""Repro for kanban card "record to get edit":
"load rob, open class, load some ilca, start the race, score and end the
race, SReg, rob change sail no click save - does not stick".

Drives the full reported flow over the API on a SCRATCH copy of score.db
(never the live DB): add Rob + some Ilca sailors, sign them on, start the
race, record a lap + finish, end the race, then edit Rob's sail number from
the Sailor Registry (PUT /api/edit-sailor) and verify it sticks (registry
GET + raw DB row).
"""

import os
import shutil
import sqlite3
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.chdir(ROOT)

SCRATCH = 'tempref/score_repro_sailno.db'
shutil.copy('score.db', SCRATCH)

import app as m
m.DB_PATH = SCRATCH
m.app_state['race_id'] = None
m.app_state['race_start_timestamp'] = None
m.app_state['class_start_times'] = {}
m.app_state['open_start_time'] = None
m.app_state['race_ended'] = False
m.app_state['race_end_timestamp'] = None
m.app_state['status'] = 'READY'
m.app_state['sequence'] = []

client = m.app.test_client()

conn = sqlite3.connect(SCRATCH)
conn.execute("DELETE FROM sailors WHERE sailor_name LIKE 'Repro %'")
conn.commit()
conn.close()


def add(name, short, no, cls):
    r = client.post('/api/add-sailor', json={
        'sailor_name': name, 'short_name': short, 'sail_no': no,
        'boat_class': cls, 'handicap': 1.0, 'seed': 0})
    print('add', short, '->', r.status_code, r.get_json())
    assert r.status_code == 200, r.get_json()


add('Repro Rob', 'Rob', 'R001', 'Ilca 6')
add('Repro Anna', 'Anna', 'R002', 'Ilca 6')
add('Repro Ben', 'Ben', 'R003', 'Ilca 6')

conn = sqlite3.connect(SCRATCH)
uids = {r[1]: r[0] for r in conn.execute(
    "SELECT uid, short_name FROM sailors WHERE sailor_name LIKE 'Repro %'").fetchall()}
conn.close()
rob_uid = uids['Rob']
print('uids:', uids)

for uid in uids.values():
    r = client.post('/api/toggle-racing', json={'uid': uid, 'racing_today': True})
    assert r.status_code == 200

# "start the race"
r = client.post('/api/start-race', json={})
print('start-race ->', r.status_code, r.get_json())
assert r.status_code == 200

# "score": a lap and a finish for Rob
r = client.post('/api/record-lap', json={'uid': rob_uid, 'station': 1})
print('record-lap ->', r.status_code, r.get_json())
r = client.post('/api/mark-finish', json={'uid': rob_uid, 'station': 1})
print('mark-finish ->', r.status_code, r.get_json())

# "end the race"
r = client.post('/api/end-race')
print('end-race ->', r.status_code, r.get_json())
assert r.status_code == 200

# "SReg, rob change sail no, click save"
r = client.put(f'/api/edit-sailor/{rob_uid}', json={
    'sailor_name': 'Repro Rob', 'short_name': 'Rob', 'sail_no': 'R999',
    'boat_class': 'Ilca 6', 'handicap': 1.0, 'seed': 0})
print('edit-sailor ->', r.status_code, r.get_json())

r = client.get('/api/sailors-registry')
reg = [s for s in r.get_json()['sailors'] if s['uid'] == rob_uid]
print('registry row after edit:', reg)

conn = sqlite3.connect(SCRATCH)
dbrow = conn.execute('SELECT uid, sail_no, boat_class FROM sailors WHERE uid=?',
                     (rob_uid,)).fetchall()
conn.close()
print('db row after edit:', dbrow)

ok = (r.status_code == 200 and reg and reg[0]['sail_no'] == 'R999'
      and dbrow and dbrow[0][1] == 'R999')
print('\nRESULT:', 'STICKS' if ok else 'DOES NOT STICK')
os.remove(SCRATCH)
sys.exit(0 if ok else 1)
