"""Move selected races from one score.db to another (data synch between the
test laptop and the club Dell), 2026-12-30.

Why this exists: the two machines' score.db files diverged after race 85 -
the same race_id means a DIFFERENT race on each machine - so a plain file
copy would destroy data. This tool copies the TARGET database to a new output
file and inserts only the selected source races into it, remapping race_ids
(and lap_record ids referenced by capture_actions) to avoid collisions.

Safety rules (do not weaken):
- NEVER modifies --source or --target in place; the result is written to
  --out, which must not already exist.
- Class references are remapped by class NAME (boat_classes numbering
  differs between machines; e.g. 'Feva' is id 15 on the Dell, 16 here).
- Sailors already in the target registry win (production registry); missing
  sailors are copied from the source with class_id remapped.
- Built-in verification re-checks row counts, foreign keys and that every
  pre-existing target row is byte-identical after the merge; exits non-zero
  on any failure.

Usage:
    python scripts/move_races_between_dbs.py --source tempref/score_scratch_sailwave.db \
        --target "score - master 20161210.db" --dates 2026-12-12,2026-12-19 \
        --out "score - master 20161210_synced-2026-12-30.db"
"""
import argparse
import os
import shutil
import sqlite3
import sys

# Tables that carry race data, in dependency order. 'pk' is the autoincrement
# column omitted on insert; 'race_fk' the column holding race_id (None for the
# races table itself); extra remaps handled explicitly below.
RACE_TABLES = ['races', 'race_sailors', 'race_class_starts', 'race_open_starts',
               'lap_records', 'capture_actions']


def columns(conn, table):
    return [r[1] for r in conn.execute(f'PRAGMA table_info("{table}")')]


def race_date(conn, race_id):
    row = conn.execute(
        'SELECT MIN(start_time) FROM (SELECT start_time FROM race_class_starts '
        'WHERE race_id=? UNION ALL SELECT start_time FROM race_open_starts '
        'WHERE race_id=?)', (race_id, race_id)).fetchone()
    return (row[0] or '')[:10]


def move_races(source_path, target_path, out_path, dates):
    """Copy target -> out, then insert the source races whose earliest start
    falls on one of `dates` (YYYY-MM-DD). Returns a report dict."""
    if os.path.exists(out_path):
        raise SystemExit(f'Refusing to overwrite existing output: {out_path}')
    for p in (source_path, target_path):
        if not os.path.exists(p):
            raise SystemExit(f'Database not found: {p}')

    shutil.copy(target_path, out_path)
    src = sqlite3.connect(source_path)
    src.row_factory = sqlite3.Row
    dst = sqlite3.connect(out_path)
    dst.row_factory = sqlite3.Row
    report = {'moved': [], 'sailors_added': [], 'classes_added': [],
              'sailor_discrepancies': [], 'warnings': []}

    # ---- class_id remap by NAME (numbering differs between machines) ----
    dst_classes = {r['class_name']: r['class_id'] for r in dst.execute(
        'SELECT class_id, class_name FROM boat_classes')}
    src_classes = {r['class_id']: r['class_name'] for r in src.execute(
        'SELECT class_id, class_name FROM boat_classes')}
    class_map = {}

    def target_class_id(src_class_id):
        if src_class_id is None:
            return None
        if src_class_id in class_map:
            return class_map[src_class_id]
        name = src_classes.get(src_class_id)
        if name is None:
            raise SystemExit(f'source class_id {src_class_id} has no boat_classes row')
        if name in dst_classes:
            class_map[src_class_id] = dst_classes[name]
        else:
            row = src.execute('SELECT * FROM boat_classes WHERE class_id=?',
                              (src_class_id,)).fetchone()
            cols = [c for c in columns(dst, 'boat_classes') if c != 'class_id']
            cur = dst.execute(
                f"INSERT INTO boat_classes ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                [row[c] for c in cols])
            class_map[src_class_id] = cur.lastrowid
            dst_classes[name] = cur.lastrowid
            report['classes_added'].append(name)
        return class_map[src_class_id]

    # ---- pick the source races on the requested dates, in start order ----
    picked = []
    for r in src.execute('SELECT race_id FROM races ORDER BY race_id'):
        rid = r['race_id']
        d = race_date(src, rid)
        if d in dates:
            first = src.execute(
                'SELECT MIN(start_time) FROM (SELECT start_time FROM race_class_starts '
                'WHERE race_id=? UNION ALL SELECT start_time FROM race_open_starts '
                'WHERE race_id=?)', (rid, rid)).fetchone()[0]
            picked.append((first or '', rid))
    picked.sort()
    if not picked:
        raise SystemExit(f'No source races found on dates {sorted(dates)}')

    # ---- sailors: copy missing uids; target registry wins on conflicts ----
    needed_uids = set()
    for _, rid in picked:
        needed_uids.update(r['uid'] for r in src.execute(
            'SELECT uid FROM race_sailors WHERE race_id=?', (rid,)))
    dst_sailor_cols = columns(dst, 'sailors')
    for uid in sorted(needed_uids):
        srow = src.execute('SELECT * FROM sailors WHERE uid=?', (uid,)).fetchone()
        if srow is None:
            report['warnings'].append(f'sailor {uid} referenced by a moved race '
                                      'has no sailors row in source - skipped')
            continue
        existing = dst.execute('SELECT * FROM sailors WHERE uid=?', (uid,)).fetchone()
        if existing is None:
            vals = []
            for c in dst_sailor_cols:
                v = srow[c] if c in srow.keys() else None
                if c == 'class_id':
                    v = target_class_id(v)
                vals.append(v)
            dst.execute(
                f"INSERT INTO sailors ({','.join(dst_sailor_cols)}) VALUES ({','.join('?' * len(dst_sailor_cols))})",
                vals)
            report['sailors_added'].append(uid)
        else:
            for col in ('sailor_name', 'sail_no', 'short_name'):
                if col in srow.keys() and srow[col] != existing[col]:
                    report['sailor_discrepancies'].append(
                        f'{uid}: source {col}={srow[col]!r} vs target {col}={existing[col]!r} '
                        '(target kept)')
            src_cname = src_classes.get(srow['class_id'])
            dst_cname = next((n for n, i in dst_classes.items()
                              if i == existing['class_id']), None)
            if src_cname != dst_cname:
                report['sailor_discrepancies'].append(
                    f'{uid}: source class={src_cname!r} vs target class={dst_cname!r} '
                    '(target kept)')

    # ---- snapshot pre-existing target rows for the post-merge check ----
    old_race_ids = {r['race_id'] for r in dst.execute('SELECT race_id FROM races')}
    old_max = max(old_race_ids) if old_race_ids else 0

    def snapshot(conn, ids):
        snap = {}
        for t in RACE_TABLES:
            cols = columns(conn, t)
            fk = 'race_id'
            rows = conn.execute(
                f"SELECT * FROM {t} WHERE {fk} IN ({','.join('?' * len(ids))}) ORDER BY 1",
                sorted(ids)).fetchall() if ids else []
            snap[t] = [tuple(r) for r in rows]
        snap['sailors'] = [tuple(r) for r in conn.execute(
            'SELECT * FROM sailors ORDER BY uid')]
        snap['boat_classes'] = [tuple(r) for r in conn.execute(
            'SELECT * FROM boat_classes ORDER BY class_id')]
        return snap

    before = snapshot(dst, old_race_ids)

    # ---- insert the races with remapped ids ----
    race_id_map = {}
    lap_id_map = {}
    for _, src_rid in picked:
        rrow = src.execute('SELECT * FROM races WHERE race_id=?', (src_rid,)).fetchone()
        cols = [c for c in columns(dst, 'races') if c != 'race_id']
        cur = dst.execute(
            f"INSERT INTO races ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
            [rrow[c] for c in cols])
        new_rid = cur.lastrowid
        race_id_map[src_rid] = new_rid

        for t in ('race_sailors', 'race_class_starts', 'race_open_starts'):
            tcols = [c for c in columns(dst, t) if c != 'id']
            for row in src.execute(f'SELECT * FROM {t} WHERE race_id=?', (src_rid,)):
                vals = []
                for c in tcols:
                    v = row[c]
                    if c == 'race_id':
                        v = new_rid
                    elif c == 'class_id':
                        v = target_class_id(v)
                    vals.append(v)
                dst.execute(
                    f"INSERT INTO {t} ({','.join(tcols)}) VALUES ({','.join('?' * len(tcols))})",
                    vals)

        lcols = [c for c in columns(dst, 'lap_records') if c != 'id']
        for row in src.execute('SELECT * FROM lap_records WHERE race_id=? ORDER BY id',
                               (src_rid,)):
            vals = [new_rid if c == 'race_id' else row[c] for c in lcols]
            cur = dst.execute(
                f"INSERT INTO lap_records ({','.join(lcols)}) VALUES ({','.join('?' * len(lcols))})",
                vals)
            lap_id_map[row['id']] = cur.lastrowid

        ccols = [c for c in columns(dst, 'capture_actions') if c != 'id']
        for row in src.execute('SELECT * FROM capture_actions WHERE race_id=? ORDER BY id',
                               (src_rid,)):
            vals = []
            for c in ccols:
                v = row[c]
                if c == 'race_id':
                    v = new_rid
                elif c == 'ref_id' and v is not None:
                    if v not in lap_id_map:
                        report['warnings'].append(
                            f'capture_action ref_id {v} (source race {src_rid}) has no '
                            'matching lap_record - set to NULL')
                        v = None
                    else:
                        v = lap_id_map[v]
                vals.append(v)
            dst.execute(
                f"INSERT INTO capture_actions ({','.join(ccols)}) VALUES ({','.join('?' * len(ccols))})",
                vals)
        report['moved'].append((src_rid, new_rid, race_date(src, src_rid)))

    dst.commit()

    # ---- verification ----
    failures = []
    after = snapshot(dst, old_race_ids)
    for t in before:
        if t in ('sailors', 'boat_classes'):
            # pre-existing rows must be unchanged; additions are appended after
            before_rows = {r[0]: r for r in before[t]}
            for r in after[t]:
                if r[0] in before_rows and before_rows[r[0]] != r:
                    failures.append(f'pre-existing {t} row {r[0]} changed')
        elif before[t] != after[t]:
            failures.append(f'pre-existing {t} rows changed')

    for src_rid, new_rid, d in report['moved']:
        for t in ('race_sailors', 'race_class_starts', 'race_open_starts',
                  'lap_records', 'capture_actions'):
            a = src.execute(f'SELECT COUNT(*) FROM {t} WHERE race_id=?',
                            (src_rid,)).fetchone()[0]
            b = dst.execute(f'SELECT COUNT(*) FROM {t} WHERE race_id=?',
                            (new_rid,)).fetchone()[0]
            if a != b:
                failures.append(f'race {src_rid}->{new_rid} {t}: source {a} vs out {b}')
        orphan = dst.execute(
            'SELECT COUNT(*) FROM race_sailors rs LEFT JOIN sailors s ON rs.uid=s.uid '
            'WHERE rs.race_id=? AND s.uid IS NULL', (new_rid,)).fetchone()[0]
        if orphan:
            failures.append(f'race {new_rid}: {orphan} race_sailors rows with no sailors row')
        orphan = dst.execute(
            'SELECT COUNT(*) FROM race_class_starts rcs LEFT JOIN boat_classes bc '
            'ON rcs.class_id=bc.class_id WHERE rcs.race_id=? AND bc.class_id IS NULL',
            (new_rid,)).fetchone()[0]
        if orphan:
            failures.append(f'race {new_rid}: {orphan} class starts with no boat_classes row')

    total = dst.execute('SELECT COUNT(*) FROM races').fetchone()[0]
    if total != len(old_race_ids) + len(report['moved']):
        failures.append(f'race count {total} != {len(old_race_ids)} + {len(report["moved"])}')

    src.close()
    dst.close()
    report['failures'] = failures
    report['old_max_race_id'] = old_max
    return report


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument('--source', required=True, help='DB to move races FROM (read-only)')
    p.add_argument('--target', required=True, help='DB to move races INTO (read-only; copied to --out)')
    p.add_argument('--dates', required=True, help='comma-separated YYYY-MM-DD race dates to move')
    p.add_argument('--out', required=True, help='output DB path (must not exist)')
    args = p.parse_args()
    dates = {d.strip() for d in args.dates.split(',') if d.strip()}
    report = move_races(args.source, args.target, args.out, dates)

    print('=== MOVE REPORT ===')
    for src_rid, new_rid, d in report['moved']:
        print(f'  source race {src_rid} ({d}) -> new race_id {new_rid}')
    print(f"  sailors added to target registry: {report['sailors_added'] or 'none'}")
    print(f"  classes added to target: {report['classes_added'] or 'none'}")
    for w in report['sailor_discrepancies']:
        print(f'  registry discrepancy (target kept): {w}')
    for w in report['warnings']:
        print(f'  WARNING: {w}')
    if report['failures']:
        print('=== VERIFICATION FAILED ===')
        for f in report['failures']:
            print(f'  FAIL: {f}')
        sys.exit(1)
    print('=== VERIFICATION PASSED: pre-existing rows unchanged, counts and '
          'foreign keys OK ===')
    print(f"Output: {args.out}")


if __name__ == '__main__':
    main()
