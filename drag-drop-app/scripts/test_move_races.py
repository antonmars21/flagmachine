"""Regression test for scripts/move_races_between_dbs.py (2026-12-30 data synch).

Runs the race-move tool on SCRATCH COPIES of the real databases (never the
originals) and asserts:
- the move verifies clean (no failures),
- the expected races move with remapped ids (no collision with target ids),
- pre-existing target races are untouched,
- every moved race's sailors/classes resolve in the output DB,
- a second run to the same output path is refused.

Uses the real master + dev-laptop DB copies when present (the data shape is
the point of the test); skips with a message otherwise.

Run: python scripts/test_move_races.py
"""
import os
import shutil
import sqlite3
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'scripts'))
os.chdir(ROOT)

from move_races_between_dbs import move_races  # noqa: E402

MASTER = 'score - master 20161210.db'
DEV = 'score.db'
DATES = {'2026-12-12', '2026-12-19'}
SCRATCH_M = 'tempref/test_move_master.db'
SCRATCH_D = 'tempref/test_move_dev.db'
OUT = 'tempref/test_move_out.db'

failures = []


def check(cond, msg):
    print(('PASS  ' if cond else 'FAIL  ') + msg)
    if not cond:
        failures.append(msg)


def main():
    if not (os.path.exists(MASTER) and os.path.exists(DEV)):
        print('SKIP: real master/dev DBs not present - nothing to test against')
        return 0
    for p in (SCRATCH_M, SCRATCH_D, OUT):
        if os.path.exists(p):
            os.remove(p)
    shutil.copy(MASTER, SCRATCH_M)
    shutil.copy(DEV, SCRATCH_D)

    src = sqlite3.connect(SCRATCH_D)
    expected = {}  # src race_id -> (date, sailor count)
    for (rid,) in src.execute('SELECT race_id FROM races'):
        st = src.execute(
            'SELECT MIN(start_time) FROM (SELECT start_time FROM race_class_starts '
            'WHERE race_id=? UNION ALL SELECT start_time FROM race_open_starts '
            'WHERE race_id=?)', (rid, rid)).fetchone()[0]
        if st and st[:10] in DATES:
            n = src.execute('SELECT COUNT(*) FROM race_sailors WHERE race_id=?',
                            (rid,)).fetchone()[0]
            expected[rid] = (st[:10], n)
    src.close()
    check(len(expected) == 8, f'fixture: 8 source races on the 2 dates (got {len(expected)})')

    tgt = sqlite3.connect(SCRATCH_M)
    old_count = tgt.execute('SELECT COUNT(*) FROM races').fetchone()[0]
    old_max = tgt.execute('SELECT MAX(race_id) FROM races').fetchone()[0]
    old_sailors = tgt.execute('SELECT COUNT(*) FROM sailors').fetchone()[0]
    tgt.close()

    report = move_races(SCRATCH_D, SCRATCH_M, OUT, DATES)
    check(not report['failures'], f'move verification clean {report["failures"]}')
    check(len(report['moved']) == len(expected),
          f'moved {len(report["moved"])} races (expected {len(expected)})')

    out = sqlite3.connect(OUT)
    out.row_factory = sqlite3.Row
    new_count = out.execute('SELECT COUNT(*) FROM races').fetchone()[0]
    check(new_count == old_count + len(expected),
          f'race count {new_count} == {old_count} + {len(expected)}')

    # id remap: no moved race keeps a colliding id; all new ids > old max
    for src_rid, new_rid, d in report['moved']:
        check(new_rid > old_max, f'source race {src_rid} remapped to {new_rid} (> old max {old_max})')
        check(d in DATES, f'new race {new_rid} dated {d}')
        n = out.execute('SELECT COUNT(*) FROM race_sailors WHERE race_id=?',
                        (new_rid,)).fetchone()[0]
        check(n == expected[src_rid][1],
              f'race {src_rid}->{new_rid} sailor count {n} == source {expected[src_rid][1]}')
        orphans = out.execute(
            'SELECT COUNT(*) FROM race_sailors rs LEFT JOIN sailors s ON rs.uid=s.uid '
            'WHERE rs.race_id=? AND s.uid IS NULL', (new_rid,)).fetchone()[0]
        check(orphans == 0, f'race {new_rid}: no orphan sailor refs')

    # pre-existing target races untouched (spot check: oldest and newest)
    orig = sqlite3.connect(SCRATCH_M)
    for rid in (52, old_max):
        a = orig.execute(
            'SELECT COUNT(*) FROM race_sailors WHERE race_id=?', (rid,)).fetchone()[0]
        b = out.execute('SELECT COUNT(*) FROM race_sailors WHERE race_id=?',
                        (rid,)).fetchone()[0]
        check(a == b, f'pre-existing race {rid} sailor count unchanged ({a})')
    orig.close()

    new_sailors = out.execute('SELECT COUNT(*) FROM sailors').fetchone()[0]
    check(new_sailors >= old_sailors,
          f'sailor registry grew or stayed ({old_sailors} -> {new_sailors})')
    out.close()

    # second run to the same output must be refused
    try:
        move_races(SCRATCH_D, SCRATCH_M, OUT, DATES)
        check(False, 'second run to existing output refused')
    except SystemExit:
        check(True, 'second run to existing output refused')

    for p in (SCRATCH_M, SCRATCH_D, OUT):
        if os.path.exists(p):
            os.remove(p)

    print()
    if failures:
        print(f'FAILED: {len(failures)} check(s)')
        return 1
    print('ALL CHECKS PASSED')
    return 0


if __name__ == '__main__':
    sys.exit(main())
