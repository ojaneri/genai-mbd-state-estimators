"""Leakage test (R1.5). For every R2 results.json under <out_root>, recompute from the raw dataset:
  1. the scaling bounds from the training pool only, and check they equal the stored ones;
  2. that no drawn training/validation session is a test session;
  3. that, had the test set been included, the bounds would differ (the test has power to detect the leak);
  4. that audit thresholds are reproducible from the training part of the drawn sessions only (fuel: slew limits).
Exit code 1 on any failure. Usage: python test_leakage.py <out_root> <data_root>
"""
import sys, json, glob, os, numpy as np, pandas as pd
OUT, DATA = sys.argv[1], sys.argv[2]
DS = {'data': 'data', 'data_itabira': 'data_itabira', 'data_lghg2': 'data_lghg2', 'data_bess': 'data_bess', 'data_besstemp': 'data_besstemp'}
CHS = {'fuel': ['SPEED', 'RPM', 'THROTTLE_POS', 'REAL_FUEL_USAGE_ML_MIN'], 'battery': ['CURRENT', 'VOLTAGE', 'TEMP', 'SOC'], 'bess_temp': ['CURRENT', 'VOLTAGE', 'TREF', 'TCELL']}
fails = 0; cache = {}
for f in sorted(glob.glob(f'{OUT}/**/results.json', recursive=True)):
    r = json.load(open(f)); m = r['meta']
    if m.get('runner') != 'run_r2': continue
    dom = m['domain']; CH = CHS[dom]; key = (m['dataset'], dom)
    if key not in cache:
        df = pd.read_csv(f"{DATA}/{DS[m['dataset']]}/dataset.csv", usecols=['timestamp', 'segment_id', 'segment_file'] + CH)
        df['timestamp'] = pd.to_datetime(df['timestamp'], format='ISO8601'); df['segment_file'] = df.segment_file.astype(str)
        if dom == 'fuel': df.loc[df.SPEED > 200, 'SPEED'] = np.nan
        df = df.sort_values(['segment_file', 'timestamp'])
        if dom != 'fuel':
            meta = json.load(open(f"{DATA}/{DS[m['dataset']]}/meta.json")) if os.path.exists(f"{DATA}/{DS[m['dataset']]}/meta.json") else {}
            if meta.get('cells_series', 1) != 1: df['VOLTAGE'] = df['VOLTAGE'] / meta['cells_series']
            df['segment_file'] = df.segment_file + '_c' + (df.groupby('segment_file').cumcount() // 600).astype(str)
        df[CH] = df.groupby('segment_file')[CH].transform(lambda s: s.ffill().bfill()); cache[key] = df
    df = cache[key]
    test = set(m['test_file_names']); d2 = df[df.segment_id.isin(m['pool_segments'] + m['test_segments'])].dropna(subset=CH)
    trips = dict(tuple(d2.groupby('segment_file')))
    def in_pool(fn, g):
        if g.segment_id.iloc[0] not in m['pool_segments']: return False
        if m.get('racks_train') and fn.split('_c')[0].split('_')[-1].lstrip('R') not in m['racks_train'].split(','): return False
        if m.get('temps_train') and fn.split('_')[0] not in m['temps_train'].split(','): return False
        return True
    pool = [fn for fn, g in trips.items() if in_pool(fn, g)]
    lo = pd.concat([trips[x] for x in pool])[CH].quantile(0.001).values
    ok1 = np.allclose(lo, m['scale_lo'], rtol=1e-9, atol=1e-12)
    lo_all = d2[CH].quantile(0.001).values; power = not np.allclose(lo_all, m['scale_lo'])
    ok2 = all(not (set(run['files']) & test) for run in r['runs'])
    ok4 = True
    if dom == 'fuel':
        for run in r['runs'][:2]:
            parts = [trips[x][CH].values[:int(round(len(trips[x]) * 0.8))] for x in run['files']]
            ds = np.concatenate([np.abs(np.diff(p[:, 0])) for p in parts if len(p) > 1])
            ok4 &= bool(np.isclose(np.quantile(ds, m['audit_pct']), run['audit_limits']['dspeed']))
    status = 'PASS' if (ok1 and ok2 and ok4) else 'FAIL'; fails += status == 'FAIL'
    print(f"{status} {os.path.relpath(f, OUT)}: bounds_from_pool={ok1} no_test_in_draws={ok2} thresholds_from_train_part={ok4} (leak would be detectable: {power})")
sys.exit(1 if fails else 0)
