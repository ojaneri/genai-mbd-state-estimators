#!/usr/bin/env python3
"""Revision runner (R2) for the OJVT resubmission. Derived from run3.py (submitted version kept as
run3_submitted.py). Changes, each answering a reviewer point:

  F1 (R1.5)  min-max scaling bounds come from the TRAINING POOL only (never the test segments).
  F2 (R1.2/R1.5) audit thresholds come from the training part (first 80 %) of the sampled fraction
             only - the data a practitioner would actually hold - at percentile --audit-pct.
  F3 (R1.4)  the regressors' random_state follows the seed, so a seed varies subset, generator and
             regressor.
  R1.3/R2.2  every candidate is trained on the same 80 % part; validation predictions and per-test-file
             errors of every candidate are saved (npz) so that gate analyses are post-hoc.
  R1.2       --no-audit and --audit-pct for the audit ablation; samples of accepted/rejected/real windows
             are saved for the dynamics (residual) check.
  R2.3       --racks-train/--racks-test (BESS cross-rack) and --temps-train/--temps-test (cell
             leave-one-temperature-out).
  R2.4       --no-gen: real-only learning curve points (no generator), for the dense curves.

One generator per (seed, fraction), trained on the 80 % part. Candidates (all on the 80 % part):
  real, physonly, gen_rfill_w0.3 (DDPM), genphys_rfill_w0.3, hyb_resid_w0.3, hyb_feat_real, hyb_feat_w0.3
  (the seven gate candidates), plus controls boot_rfill_w0.3 (block bootstrap, audited), aug_rfill_w0.3
  (scaling + noise), and real_full (real only, trained on 100 % of the fraction, no validation hold-out).

Usage: python run_r2.py <data_dir> <out_dir> --domain fuel|battery|bess_temp --seeds 0,1 --fracs 0.01,0.02
       [--res-auto] [--test-segs 7-8 --pool-segs 1-6] [--iters 50000 --hidden 128] [--audit-pct 0.999]
       [--no-audit] [--no-gen] [--no-fidelity] [--racks-train 1,5 --racks-test 9]
       [--temps-train a,b --temps-test c]
"""
import os, sys, json, time, hashlib
os.environ.setdefault('OMP_NUM_THREADS', '2')
import numpy as np, pandas as pd
import torch; torch.set_num_threads(int(os.environ['OMP_NUM_THREADS']))
from sklearn.ensemble import HistGradientBoostingRegressor, HistGradientBoostingClassifier
from sklearn.model_selection import cross_val_score
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gens

def arg(k, d, cast=str):
    return cast(sys.argv[sys.argv.index(k) + 1]) if k in sys.argv else d
SRC, OUT = sys.argv[1], sys.argv[2]; os.makedirs(OUT, exist_ok=True)
SEEDS = [int(x) for x in arg('--seeds', '0').split(',')]
FRACS = [float(x) for x in arg('--fracs', '0.01,0.02,0.05,0.1').split(',')]
ITERS = arg('--iters', 50000, int); HIDDEN = arg('--hidden', 128, int)
DOMAIN = arg('--domain', 'fuel'); AUDIT_PCT = arg('--audit-pct', 0.999, float)
ES = arg('--es', 'auto'); ESK = {'auto': 'auto', 'off': False, 'on': True}[ES]   # regressor early stopping for every candidate: auto (sklearn default, on above 10k rows), off, on (amendment 5)
NO_AUDIT = '--no-audit' in sys.argv; NO_GEN = '--no-gen' in sys.argv; FID = '--no-fidelity' not in sys.argv
VAL_FRAC = 0.2; L, STRIDE = 24, 4
FEAT = ['SPEED', 'RPM', 'THROTTLE_POS']; TGT = 'REAL_FUEL_USAGE_ML_MIN'; CH = FEAT + [TGT]
TEST_SEGS, POOL_SEGS = [18, 19, 20, 21, 22], list(range(8, 18))
CHUNK = None
if DOMAIN == 'battery':
    FEAT = ['CURRENT', 'VOLTAGE', 'TEMP']; TGT = 'SOC'; CH = FEAT + [TGT]
    TEST_SEGS, POOL_SEGS = [9, 10, 11, 12], list(range(1, 9)); CHUNK = 600
elif DOMAIN == 'bess_temp':
    FEAT = ['CURRENT', 'VOLTAGE', 'TREF']; TGT = 'TCELL'; CH = FEAT + [TGT]
    TEST_SEGS, POOL_SEGS = [7, 8], list(range(1, 7)); CHUNK = 600
BATT = DOMAIN in ('battery', 'bess_temp')
BMETA = json.load(open(f'{SRC}/meta.json')) if (BATT and os.path.exists(f'{SRC}/meta.json')) else {}
BCAP, BDT, BNS = BMETA.get('cap_ah', 3.0), BMETA.get('dt_s', 1.0), BMETA.get('cells_series', 1)
def _segs(txt): return sorted({i for p in txt.split(',') for i in (range(int(p.split('-')[0]), int(p.split('-')[1]) + 1) if '-' in p else [int(p)])})
if '--test-segs' in sys.argv: TEST_SEGS = _segs(arg('--test-segs', ''))
if '--pool-segs' in sys.argv: POOL_SEGS = _segs(arg('--pool-segs', ''))
RACKS_TR = arg('--racks-train', None); RACKS_TE = arg('--racks-test', None)
TEMPS_TR = arg('--temps-train', None); TEMPS_TE = arg('--temps-test', None)
t0 = time.time()

# ------------------------------------------------------------------ data
TANK = '--tank-totals' in sys.argv   # per-tank fuel volume vs the pump (fuel-level case on public data, amendment 4)
df = pd.read_csv(f'{SRC}/dataset.csv', usecols=['timestamp', 'segment_id', 'segment_file'] + CH + (['FUEL_USAGE_ML_MIN'] if TANK else []))
df['timestamp'] = pd.to_datetime(df['timestamp'], format='ISO8601')
df['segment_file'] = df.segment_file.astype(str)
if DOMAIN == 'fuel': df.loc[df.SPEED > 200, 'SPEED'] = np.nan
df = df.sort_values(['segment_file', 'timestamp'])
if BATT:
    if BNS != 1: df['VOLTAGE'] = df['VOLTAGE'] / BNS
    df['base_file'] = df.segment_file
    df['segment_file'] = df.segment_file + '_c' + (df.groupby('segment_file').cumcount() // CHUNK).astype(str)
df[CH] = df.groupby('segment_file')[CH].transform(lambda s: s.ffill().bfill())
df = df[df.segment_id.isin(POOL_SEGS + TEST_SEGS)].dropna(subset=CH)
df['dt'] = df.groupby('segment_file').timestamp.diff().dt.total_seconds().fillna(0).clip(0, 5)
trips = {f: g for f, g in df.groupby('segment_file')}
def _rack(f): return f.split('_c')[0].split('_')[-1].lstrip('R')
def _temp(f): return f.split('_')[0]
def in_pool(f, g):
    if g.segment_id.iloc[0] not in POOL_SEGS: return False
    if RACKS_TR and _rack(f) not in RACKS_TR.split(','): return False
    if TEMPS_TR and _temp(f) not in TEMPS_TR.split(','): return False
    return True
def in_test(f, g):
    if g.segment_id.iloc[0] not in TEST_SEGS: return False
    if RACKS_TE and _rack(f) not in RACKS_TE.split(','): return False
    if TEMPS_TE and _temp(f) not in TEMPS_TE.split(','): return False
    return True
pool = sorted(f for f, g in trips.items() if in_pool(f, g))
test = sorted(f for f, g in trips.items() if in_test(f, g))
assert not set(pool) & set(test)
poolrows = pd.concat([trips[f] for f in pool])
# F1: scaling bounds from the training pool only (the sensor range seen in training-period data)
lo, hi = poolrows[CH].quantile(0.001).values, poolrows[CH].quantile(0.999).values
def scale(a): return np.clip((a - lo) / (hi - lo), 0, 1)
def unscale(a): return a * (hi - lo) + lo
RES = np.array([1.0, 0.25, 100 / 255, 0.1])
if '--res-auto' in sys.argv or BATT:
    _r = []
    for c in CH:
        u = np.unique(poolrows[c].dropna().round(6).values); dd = np.diff(u); _r.append(float(np.median(dd[dd > 1e-9])))
    RES = np.array(_r)
def quantize(Wsc): return scale(np.round(unscale(Wsc) / RES) * RES).astype(np.float32)
def dequantize(Wsc, rng): return scale(unscale(Wsc) + rng.uniform(-0.5, 0.5, Wsc.shape) * RES).astype(np.float32)
def win(a, stride=STRIDE): return [a[i:i + L] for i in range(0, len(a) - L + 1, stride)]
f32 = lambda X: np.array(X, dtype=np.float32).reshape(-1, L, len(CH))
N_FULL = sum(max(0, (len(trips[f]) - L) // STRIDE + 1) for f in pool)
def feats(W):
    x = W[:, :, :3]
    return np.concatenate([x[:, -8:, :].reshape(len(x), -1), x.mean(1), x.std(1), x[:, -1] - x[:, -9]], 1)

# ------------------------------------------------------------------ physical audit, thresholds from TRAINING data only (F2)
def limits(parts):
    """parts: list of raw (unscaled) arrays (n_i, C), the training part of each sampled trip/chunk."""
    q = lambda x, p=AUDIT_PCT: float(np.quantile(x, p)) if len(x) else float('inf')
    cat = np.concatenate(parts); dif = lambda c: np.concatenate([np.abs(np.diff(a[:, c])) for a in parts if len(a) > 1])
    if DOMAIN == 'fuel':
        sp, rpm, fl = cat[:, 0], cat[:, 1], cat[:, 3]; idle = fl[(sp < 1) & (rpm > 600) & (rpm < 1100)]
        return dict(dspeed=q(dif(0)), drpm=q(dif(1)), idle_lo=float(np.quantile(idle, 0.01)) if len(idle) >= 20 else -np.inf,
                    idle_hi=float(np.quantile(idle, 0.99)) if len(idle) >= 20 else np.inf, ratio_hi=q(fl / (rpm + 1)), n_idle=int(len(idle)))
    if DOMAIN == 'battery':
        cw, tw = [], []
        for a in parts:
            if len(a) < L: continue
            I, S, T = a[:, 0], a[:, 3], a[:, 2]
            cs = np.r_[0, np.cumsum(I)]
            for k in range(L - 1, len(a)):
                cw.append(abs((S[k] - S[k - L + 1]) - (cs[k + 1] - cs[k - L + 2]) * BDT / 3600 / BCAP)); tw.append(abs(T[k] - T[k - L + 1]))
        rest = cat[np.abs(cat[:, 0]) < 0.1]; bins = np.linspace(0, 1.0, 21); band = {}
        if len(rest):
            b = np.digitize(rest[:, 3], bins)
            for k in np.unique(b):
                v = rest[b == k, 1]
                if len(v) >= 10: band[int(k)] = (float(np.quantile(v, 0.005)), float(np.quantile(v, 0.995)))
        return dict(cc_win=max(q(np.array(cw)), 0.01), dv=q(dif(1)), di=q(dif(0)), dt_win=max(q(np.array(tw)), 1.0),
                    i_max=20.0 if not BMETA else 1.2 * q(np.abs(cat[:, 0])), rest_band=band)
    tcw, trw = [], []
    for a in parts:
        if len(a) < L: continue
        tcw.append(np.abs(a[L - 1:, 3] - a[:len(a) - L + 1, 3])); trw.append(np.abs(a[L - 1:, 2] - a[:len(a) - L + 1, 2]))
    tcw = np.concatenate(tcw) if tcw else np.zeros(1); trw = np.concatenate(trw) if trw else np.zeros(1)
    return dict(i_max=1.2 * q(np.abs(cat[:, 0])), dv=q(dif(1)), di=q(dif(0)), dtc_win=max(q(tcw), 0.5), dtr_win=max(q(trw), 0.5),
                gap=q(np.abs(cat[:, 3] - cat[:, 2])) + 1.0)

def audit(Wsc, LIM):
    """Returns (ok mask, list of five tier masks)."""
    W = unscale(Wsc)
    if DOMAIN == 'fuel':
        sp, rpm, th, fl = [W[:, :, i] for i in range(4)]
        t1 = (sp >= 0).all(1) & (sp <= 200).all(1) & (rpm >= 0).all(1) & (rpm <= 6500).all(1) & (fl >= 0).all(1)
        t2 = ~((rpm < 400) & (fl > 2)).any(1)
        idl = (sp < 1) & (rpm > 600) & (rpm < 1100)
        t3 = ~(idl & ((fl < LIM['idle_lo']) | (fl > LIM['idle_hi']))).any(1)
        t4 = (np.abs(np.diff(sp, axis=1)) <= LIM['dspeed']).all(1) & (np.abs(np.diff(rpm, axis=1)) <= LIM['drpm']).all(1)
        t5 = (fl / (rpm + 1) <= LIM['ratio_hi']).all(1)
    elif DOMAIN == 'battery':
        I, V, T, S = [W[:, :, i] for i in range(4)]
        t1 = (V >= 2.4).all(1) & (V <= 4.25).all(1) & (S >= -0.01).all(1) & (S <= 1.02).all(1) & (np.abs(I) <= LIM['i_max']).all(1)
        t2 = np.abs((S[:, -1] - S[:, 0]) - I[:, 1:].sum(1) * BDT / 3600 / BCAP) <= LIM['cc_win']
        t3 = (np.abs(np.diff(V, axis=1)) <= LIM['dv']).all(1) & (np.abs(np.diff(I, axis=1)) <= LIM['di']).all(1)
        t4 = np.abs(T[:, -1] - T[:, 0]) <= LIM['dt_win']
        bins = np.linspace(0, 1.0, 21); b = np.digitize(S, bins)
        lo5 = np.full(23, np.nan); hi5 = np.full(23, np.nan)
        for k, (a_, b_) in LIM['rest_band'].items(): lo5[k], hi5[k] = a_, b_
        bb = np.clip(b, 0, 22); ok = np.isnan(lo5[bb]) | ((V >= lo5[bb]) & (V <= hi5[bb]))
        t5 = (~(np.abs(I) < 0.1) | ok).all(1)
    else:
        I, V, TR, TC = [W[:, :, i] for i in range(4)]
        t1 = (V >= 2.4).all(1) & (V <= 4.25).all(1) & (np.abs(I) <= LIM['i_max']).all(1) & (TC > -30).all(1) & (TC < 70).all(1)
        t2 = np.abs(TC[:, -1] - TC[:, 0]) <= LIM['dtc_win']
        t3 = (np.abs(np.diff(V, axis=1)) <= LIM['dv']).all(1) & (np.abs(np.diff(I, axis=1)) <= LIM['di']).all(1)
        t4 = np.abs(TR[:, -1] - TR[:, 0]) <= LIM['dtr_win']
        t5 = (np.abs(TC - TR) <= LIM['gap']).all(1)
    tiers = [t1, t2, t3, t4, t5]
    return t1 & t2 & t3 & t4 & t5, tiers

def simple_aug(W, n, rng):
    A = W[rng.integers(0, len(W), n)].copy()
    A = A * rng.uniform(0.9, 1.1, (n, 1, A.shape[2])) + rng.normal(0, 0.03, A.shape)
    return np.clip(A, 0, 1).astype(np.float32)

# ------------------------------------------------------------------ test set (stride 1, padded front, as submitted)
Xtest = []
for f in test:
    a = scale(trips[f][CH].values); a2 = np.vstack([np.repeat(a[:1], L - 1, 0), a])
    Xtest.append((f, np.lib.stride_tricks.sliding_window_view(a2, (L, len(CH))).reshape(-1, L, len(CH)).astype(np.float32)))
def _cond(g):
    if DOMAIN == 'fuel': return g['SPEED'].values > 80
    return (g['TEMP'] if 'TEMP' in g else g['TREF']).values < 5
def _unsc_y(ysc): return unscale(np.c_[np.zeros((len(ysc), 3)), ysc])[:, 3]
def evaluate(model, VALW):
    pr = lambda W: model.predict_windows(W) if hasattr(model, 'predict_windows') else model.predict(feats(W))
    sums, ns, cerr, vols = [], [], [], []
    for f, Wt in Xtest:
        p = np.clip(_unsc_y(pr(Wt)), 0, None) if DOMAIN == 'fuel' else _unsc_y(pr(Wt))
        e = np.abs(p - trips[f][TGT].values); sums.append(float(e.sum())); ns.append(len(e)); cerr.append(e[_cond(trips[f])])
        if TANK: vols.append(float((p * trips[f]['dt'].values).sum() / 60000.0))   # litres over this trip
    ce = np.concatenate(cerr)
    out = dict(test_MAE=float(np.sum(sums) / np.sum(ns)), cond_MAE=float(ce.mean()) if len(ce) else None)
    if TANK: out['_vols'] = vols
    vp = None
    if VALW is not None and len(VALW):
        vp = np.clip(_unsc_y(pr(VALW)), 0, None) if DOMAIN == 'fuel' else _unsc_y(pr(VALW))
        out['val_MAE'] = float(np.abs(vp - unscale(VALW)[:, -1, 3]).mean())
    return out, np.array(sums, dtype=np.float64), vp

# ------------------------------------------------------------------ physics-structured models (as submitted)
def phys_labeler(Wr, seed):
    U = unscale(Wr)
    if DOMAIN == 'battery':
        def terms(U):
            I, V, T = U[:, -1, 0], U[:, -1, 1], U[:, -1, 2]; Im = U[:, -8:, 0].mean(1)
            return np.stack([np.ones_like(V), V, V ** 2, V ** 3, I, I * T, Im, Im * T, T, V * T], -1)
        coef, *_ = np.linalg.lstsq(terms(U), U[:, -1, 3], rcond=None); phys = lambda Ws: terms(unscale(Ws)) @ coef; clip0 = True
    elif DOMAIN == 'bess_temp':
        def terms(U):
            I, V, TR = U[:, -1, 0], U[:, -1, 1], U[:, -1, 2]
            return np.stack([np.ones_like(I), TR, I, I ** 2, (U[:, -8:, 0] ** 2).mean(1), (U[:, :, 0] ** 2).mean(1), V], -1)
        coef, *_ = np.linalg.lstsq(terms(U), U[:, -1, 3], rcond=None); phys = lambda Ws: terms(unscale(Ws)) @ coef; clip0 = False
    else:
        v = U[:, :, 0] / 3.6; rpm, thr, fl = U[:, :, 1], U[:, :, 2], U[:, :, 3]; a = np.diff(v, axis=1, prepend=v[:, :1])
        def terms(v, a, rpm, thr): return np.stack([np.ones_like(v), rpm, thr, rpm * thr / 100, v, v ** 3, v * np.clip(a, 0, None)], -1)
        coef, *_ = np.linalg.lstsq(terms(v, a, rpm, thr).reshape(-1, 7), fl.reshape(-1), rcond=None)
        pl = lambda U: terms(U[:, -1, 0] / 3.6, U[:, -1, 0] / 3.6 - U[:, -2, 0] / 3.6, U[:, -1, 1], U[:, -1, 2]) @ coef
        phys = lambda Ws: pl(unscale(Ws)); clip0 = True
    res = HistGradientBoostingRegressor(max_iter=200, random_state=seed, early_stopping=ESK).fit(feats(Wr), U[:, -1, 3] - phys(Wr))
    def relabel(Ws):
        y = phys(Ws) + res.predict(feats(Ws)); y = np.clip(y, 0, None) if clip0 else y
        W2 = Ws.copy(); W2[:, -1, 3] = np.clip((y - lo[3]) / (hi[3] - lo[3]), 0, 1); return W2
    relabel.phys = phys; relabel.coef = [float(c) for c in coef]; relabel.res = res
    return relabel

def discr(A, B, seed):
    n = min(len(A), len(B), 4000); r = np.random.default_rng(seed)
    a = A[r.choice(len(A), n, replace=False)]; b = B[r.choice(len(B), n, replace=False)]
    X = np.r_[a.reshape(n, -1), b.reshape(n, -1)]; y = np.r_[np.zeros(n), np.ones(n)]
    return float(abs(cross_val_score(HistGradientBoostingClassifier(max_iter=200, random_state=seed), X, y, cv=5).mean() - 0.5))
def discr_channels(A, B, seed):
    out = {}
    for c, name in enumerate(CH):
        n = min(len(A), len(B), 4000); r = np.random.default_rng(seed)
        a = A[r.choice(len(A), n, replace=False), :, c]; b = B[r.choice(len(B), n, replace=False), :, c]
        out[name] = float(abs(cross_val_score(HistGradientBoostingClassifier(max_iter=100, random_state=seed), np.r_[a, b], np.r_[np.zeros(n), np.ones(n)], cv=3).mean() - 0.5))
    return out
def repeat_frac(W): return [float((np.abs(np.diff(unscale(W)[:, :, c], axis=1)) < 1e-9).mean()) for c in range(len(CH))]

GATE = ['real', 'physonly', 'gen_rfill_w0.3', 'genphys_rfill_w0.3', 'hyb_resid_w0.3', 'hyb_feat_real', 'hyb_feat_w0.3']
code_hash = hashlib.sha256(open(__file__, 'rb').read()).hexdigest()
res = dict(meta=dict(runner='run_r2', code_sha256=code_hash, argv=sys.argv[1:], domain=DOMAIN, dataset=os.path.basename(os.path.normpath(SRC)),
                     test_segments=TEST_SEGS, pool_segments=POOL_SEGS, racks_train=RACKS_TR, racks_test=RACKS_TE, temps_train=TEMPS_TR, temps_test=TEMPS_TE,
                     pool_files=len(pool), test_files=len(test), n_full_windows=N_FULL, scale_lo=lo.tolist(), scale_hi=hi.tolist(), res_sensor=RES.tolist(),
                     iters=ITERS, hidden=HIDDEN, audit_pct=AUDIT_PCT, no_audit=NO_AUDIT, no_gen=NO_GEN, es=ES, seeds=SEEDS, fracs=FRACS, val_frac=VAL_FRAC,
                     torch=torch.__version__, cuda=torch.cuda.is_available(), gpu=torch.cuda.get_device_name(0) if torch.cuda.is_available() else None,
                     test_file_names=test), runs=[])

if TANK:
    res['meta']['tank'] = dict(files=test, seg=[int(trips[f].segment_id.iloc[0]) for f in test],
        ref=[float((trips[f][TGT].values * trips[f]['dt'].values).sum() / 60000.0) for f in test],
        ecu=[float((trips[f]['FUEL_USAGE_ML_MIN'].fillna(0).values * trips[f]['dt'].values).sum() / 60000.0) for f in test])

for seed in SEEDS:
    rng = np.random.default_rng(seed)
    for frac in FRACS:
        tr0 = time.time()
        files = list(rng.choice(pool, max(1, int(round(frac * len(pool)))), replace=False))
        parts_tr, A, B, Bf, Wall = [], [], [], [], []
        for k, f in enumerate(files):
            raw = trips[f][CH].values; a = scale(raw); n = len(a); cut = int(round(n * (1 - VAL_FRAC)))
            parts_tr.append(raw[:cut]); A += win(a[:cut]); vb = win(a[cut:]); B += vb; Bf += [k] * len(vb); Wall += win(a)
        Wr, VALW, Wall = f32(A), f32(B), f32(Wall); val_fid = np.array(Bf, dtype=np.int32)
        LIM = limits(parts_tr)
        n_fill = max(0, N_FULL - len(Wr))
        run = dict(seed=seed, frac=frac, files=[str(x) for x in files], n_real=len(Wr), n_val=len(VALW), n_val_trips=int(len(np.unique(val_fid))),
                   n_real_full=len(Wall), n_fill=n_fill, audit_limits={k: v for k, v in LIM.items() if k != 'rest_band'}, v={})
        store = dict(val_y=unscale(VALW)[:, -1, 3].astype(np.float32) if len(VALW) else np.zeros(0, np.float32), val_fid=val_fid)
        MODELS = {}
        def put(name, model, extra=None):
            MODELS[name] = model
            out, sums, vp = evaluate(model, VALW)
            if extra: out.update(extra)
            if '_vols' in out: store[f'test_vol__{name}'] = np.array(out.pop('_vols'))
            run['v'][name] = out; store[f'test_sum__{name}'] = sums
            if vp is not None: store[f'val_pred__{name}'] = vp.astype(np.float32)
        mk = lambda: HistGradientBoostingRegressor(max_iter=300, random_state=seed, early_stopping=ESK)
        fit = lambda W, w=None: mk().fit(feats(W), W[:, -1, 3], sample_weight=w)
        put('real', fit(Wr)); put('real_full', fit(Wall))
        if ES != 'auto':   # amendment 5: the real-only references with early stopping forced on (10 % internal split of the real windows)
            _es = lambda W: HistGradientBoostingRegressor(max_iter=300, random_state=seed, early_stopping=True).fit(feats(W), W[:, -1, 3])
            put('real_es', _es(Wr)); put('real_full_es', _es(Wall))
        _, rt = audit(Wr, LIM); run['audit_tiers_real'] = [float(t.mean()) for t in rt]; run['audit_pass_real'] = float(np.mean(np.all(rt, 0)))
        # dynamics tier (R1.2): the window's target must agree with the physics-structured model (linear part, fitted on the
        # training part) within the AUDIT_PCT quantile of the real training residual. Always measured; filters only with --audit-dyn.
        rl = phys_labeler(Wr, seed); run['phys_coef'] = rl.coef
        _r_real = np.abs(unscale(Wr)[:, -1, 3] - rl.phys(Wr)); DYN_THR = float(np.quantile(_r_real, AUDIT_PCT)); run['dyn_thr'] = DYN_THR
        dyn_ok = lambda W: np.abs(unscale(W)[:, -1, 3] - rl.phys(W)) <= DYN_THR
        if '--audit-sens' in sys.argv:   # R1.2: what the audit detects - known violations injected into real held-out windows
            rs = np.random.default_rng(seed + 41)
            pool_t = np.concatenate([Wt[::L] for _, Wt in Xtest]); Wt0 = pool_t[rs.choice(len(pool_t), min(3000, len(pool_t)), replace=False)]
            U0 = unscale(Wt0); rngv = (hi - lo)
            def P(fn):
                U = fn(U0.copy()); return np.clip((U - lo) / rngv, 0, 1).astype(np.float32)
            def drift(U, d): U[:, :, 3] += np.linspace(0, d, L)[None] * rngv[3]; return U
            def spike(U, c, k):
                lim = LIM.get({'fuel': 'dspeed', 'battery': 'di', 'bess_temp': 'di'}[DOMAIN]); U[:, L // 2, c] += k * lim; return U
            def decouple(U): U[:, :, 3] = U[rs.permutation(len(U)), :, 3]; return U
            def smooth(U):
                k = np.ones(5) / 5
                for c in range(U.shape[2]): U[:, :, c] = np.apply_along_axis(lambda x: np.convolve(np.r_[x[:2], x, x[-2:]], k, 'valid'), 1, U[:, :, c])
                return U
            pert = {'none': lambda U: U, 'time_reverse': lambda U: U[:, ::-1], 'time_shuffle': lambda U: U[:, rs.permutation(L)],
                    'target_drift_2pct': lambda U: drift(U, 0.02), 'target_drift_10pct': lambda U: drift(U, 0.10),
                    'target_scale_1.2': lambda U: (U.__setitem__((slice(None), slice(None), 3), U[:, :, 3] * 1.2), U)[1],
                    'input0_spike_3x': lambda U: spike(U, 0, 3.0), 'target_decoupled': decouple,
                    'input0_sign_flip': lambda U: (U.__setitem__((slice(None), slice(None), 0), -U[:, :, 0]), U)[1],
                    'smoothing_5': smooth, 'noise_1step': lambda U: U + rs.normal(0, 1, U.shape) * RES}
            run['audit_sens'] = {}
            for name, fn in pert.items():
                Wp = P(fn); ok_, tr_ = audit(Wp, LIM); dk = dyn_ok(Wp)
                run['audit_sens'][name] = dict(detected=float(1 - ok_.mean()), tiers_fail=[float(1 - t.mean()) for t in tr_], dyn_fail=float(1 - dk.mean()), detected_with_dyn=float(1 - (ok_ & dk).mean()))
        if not NO_GEN:
            g = gens.DDPM(len(CH), hidden=HIDDEN, seed=seed)
            tg = time.time(); g.fit(dequantize(Wr, np.random.default_rng(seed + 7)), iters=ITERS); run['gen_seconds'] = time.time() - tg
            raw = quantize(g.sample(int(n_fill * 1.6) + 2000, L))
            ok, tiers = audit(raw, LIM); run['audit_tiers'] = [float(t.mean()) for t in tiers]; run['audit_pass'] = float(ok.mean())
            dk = dyn_ok(raw); run['dyn_pass_syn'] = float(dk.mean()); run['dyn_pass_syn_accepted'] = float(dk[ok].mean()) if ok.any() else None
            run['dyn_pass_real_val'] = float(dyn_ok(VALW).mean()) if len(VALW) else None
            if '--audit-dyn' in sys.argv: ok = ok & dk
            if NO_AUDIT: ok = np.ones(len(raw), bool)
            syn = raw[ok]; S = syn[:min(n_fill, len(syn))]; run['n_syn'] = len(S)
            braw = gens.BlockBootstrap(4, seed=seed).fit(Wr).sample(int(n_fill * 1.2) + 2000, L)
            bok, btiers = audit(braw, LIM); run['audit_pass_boot'] = float(bok.mean())
            Sb = braw[bok][:n_fill]
            Sa = simple_aug(Wr, n_fill, rng)
            wts = lambda S_: np.r_[np.ones(len(Wr)), np.full(len(S_), 0.3)]
            put('gen_rfill_w0.3', fit(np.r_[Wr, S], wts(S)), dict(n_syn=len(S)))
            put('boot_rfill_w0.3', fit(np.r_[Wr, Sb], wts(Sb)), dict(n_syn=len(Sb)))
            put('aug_rfill_w0.3', fit(np.r_[Wr, Sa], wts(Sa)), dict(n_syn=len(Sa)))
            class _Phys:
                kind = 'phys_plus_res'; hgb = rl.res
                def predict_windows(self, Wt): return rl(Wt)[:, -1, 3]
            put('physonly', _Phys())
            Sp = rl(S); put('genphys_rfill_w0.3', fit(np.r_[Wr, Sp], wts(Sp)), dict(n_syn=len(Sp)))
            _phys = rl.phys; _sc = lambda y: (y - lo[3]) / (hi[3] - lo[3]); _y = lambda W: unscale(W)[:, -1, 3]
            Ah = np.r_[Wr, S]; _res = HistGradientBoostingRegressor(max_iter=200, random_state=seed, early_stopping=ESK).fit(feats(Ah), _y(Ah) - _phys(Ah), sample_weight=wts(S))
            class _HR:
                kind = 'phys_plus_res'; hgb = _res
                def predict_windows(self, Wt): return _sc(_phys(Wt) + _res.predict(feats(Wt)))
            put('hyb_resid_w0.3', _HR(), dict(n_syn=len(S)))
            def _hf(Ax, w=None):
                m = mk().fit(np.c_[feats(Ax), _sc(_phys(Ax))], Ax[:, -1, 3], sample_weight=w)
                class _HF:
                    kind = 'hgb_with_phys_feature'; hgb = m
                    def predict_windows(self, Wt): return m.predict(np.c_[feats(Wt), _sc(_phys(Wt))])
                return _HF()
            put('hyb_feat_real', _hf(Wr)); put('hyb_feat_w0.3', _hf(np.r_[Wr, S], wts(S)), dict(n_syn=len(S)))
            cand = [k for k in GATE if run['v'][k].get('val_MAE') is not None]
            # PREREG amendment 1: with no validation windows the gate abstains; its refit is then real-only on all drawn sessions (real@full = real_full)
            ch = min(cand, key=lambda k: run['v'][k]['val_MAE']) if cand else 'real'; run.update(auto_choice=ch, auto_abstain=not cand, auto_test_MAE=run['v'][ch]['test_MAE'])
            # PREREG amendment 2: select on the 80/20 split, then REFIT the configuration on all drawn sessions (100 %).
            # Every candidate is refitted, so that the refit of any post-hoc choice can be evaluated. The synthetic windows
            # are those of the generator trained on the 80 % part (the generator is not retrained).
            wF = lambda S_: np.r_[np.ones(len(Wall)), np.full(len(S_), 0.3)]
            rlF = phys_labeler(Wall, seed); phF = rlF.phys
            def putF(name, model):
                out, sums, _ = evaluate(model, None)
                if '_vols' in out: store[f'test_vol__{name}@full'] = np.array(out.pop('_vols'))
                run['v'][name + '@full'] = out; store[f'test_sum__{name}@full'] = sums
            putF('real', MODELS['real_full']); putF('gen_rfill_w0.3', fit(np.r_[Wall, S], wF(S)))
            putF('boot_rfill_w0.3', fit(np.r_[Wall, Sb], wF(Sb))); putF('aug_rfill_w0.3', fit(np.r_[Wall, Sa], wF(Sa)))
            class _PhysF:
                def predict_windows(self, Wt): return rlF(Wt)[:, -1, 3]
            putF('physonly', _PhysF()); SpF = rlF(S); putF('genphys_rfill_w0.3', fit(np.r_[Wall, SpF], wF(SpF)))
            AhF = np.r_[Wall, S]; _resF = HistGradientBoostingRegressor(max_iter=200, random_state=seed, early_stopping=ESK).fit(feats(AhF), _y(AhF) - phF(AhF), sample_weight=wF(S))
            class _HRF:
                def predict_windows(self, Wt): return _sc(phF(Wt) + _resF.predict(feats(Wt)))
            putF('hyb_resid_w0.3', _HRF())
            def _hfF(Ax, w=None):
                m = mk().fit(np.c_[feats(Ax), _sc(phF(Ax))], Ax[:, -1, 3], sample_weight=w)
                class _HF2:
                    def predict_windows(self, Wt): return m.predict(np.c_[feats(Wt), _sc(phF(Wt))])
                return _HF2()
            putF('hyb_feat_real', _hfF(Wall)); putF('hyb_feat_w0.3', _hfF(np.r_[Wall, S], wF(S)))
            run['auto_test_MAE_refit'] = run['v'][ch + '@full']['test_MAE']
            if '--export-c' in sys.argv:   # R1.1: export the gate's choice for the software-in-the-loop chain (sil_chain.py)
                mdl = MODELS[ch]; kind = getattr(mdl, 'kind', 'hgb'); hg = getattr(mdl, 'hgb', mdl)
                trees = [[{k: (v.item() if hasattr(v, 'item') else v) for k, v in zip(nd.dtype.names, nd)} for nd in pr[0].nodes] for pr in hg._predictors]
                spec = dict(domain=DOMAIN, choice=ch, kind=kind, L=L, lo=lo.tolist(), hi=hi.tolist(), phys_coef=rl.coef if kind != 'hgb' else None,
                            baseline=float(np.ravel(hg._baseline_prediction)[0]), trees=trees, seed=seed, frac=frac,
                            test_MAE_python=run['v'][ch]['test_MAE'], test_files=test)
                json.dump(spec, open(f"{arg('--export-c', OUT)}/model_s{seed}_f{frac:g}.json", 'w'), default=float)
                np.savez_compressed(f"{arg('--export-c', OUT)}/pyref_s{seed}_f{frac:g}.npz", **{f'pred__{f}': np.clip(_unsc_y(mdl.predict_windows(Wt) if hasattr(mdl, 'predict_windows') else mdl.predict(feats(Wt))), 0, None) if DOMAIN == 'fuel' else _unsc_y(mdl.predict_windows(Wt) if hasattr(mdl, 'predict_windows') else mdl.predict(feats(Wt))) for f, Wt in Xtest})
            # samples for the dynamics check (R1.2): real training, accepted and rejected synthetic, unscaled
            rs = np.random.default_rng(seed + 31)
            pick = lambda X, k: X[rs.choice(len(X), min(k, len(X)), replace=False)] if len(X) else X
            store['smp_real'] = unscale(pick(Wr, 2000)).astype(np.float32); store['smp_syn'] = unscale(pick(syn, 2000)).astype(np.float32)
            store['smp_rej'] = unscale(pick(raw[~audit(raw, LIM)[0]], 500)).astype(np.float32)
            # physics residual distributions for the dynamics check (Wasserstein), unscaled target units
            store['phys_res_real_val'] = (unscale(VALW)[:, -1, 3] - rl.phys(VALW)).astype(np.float32) if len(VALW) else np.zeros(0, np.float32)
            store['phys_res_syn'] = (unscale(syn)[:, -1, 3] - rl.phys(syn)).astype(np.float32)[:20000]
            store['phys_res_boot'] = (unscale(Sb)[:, -1, 3] - rl.phys(Sb)).astype(np.float32)[:20000] if len(Sb) else np.zeros(0, np.float32)
            if FID and len(syn) > 100:
                rest = [f for f in pool if f not in set(files)]
                if rest:
                    Wh = f32(sum((win(scale(trips[f][CH].values)) for f in rest), []))
                    Wh = Wh[np.random.default_rng(seed + 21).choice(len(Wh), min(len(Wh), 8000), replace=False)]
                    dyn = lambda W: W - W.mean(1, keepdims=True)
                    run.update(discr_id_gen=discr(Wh, syn, seed), discr_id_real=discr(Wh, Wr, seed), discr_id_boot=discr(Wh, Sb, seed) if len(Sb) > 100 else None,
                               discr_id_dyn_gen=discr(dyn(Wh), dyn(syn), seed), discr_id_dyn_real=discr(dyn(Wh), dyn(Wr), seed),
                               discr_ch_gen=discr_channels(Wh, syn, seed), discr_ch_real=discr_channels(Wh, Wr, seed),
                               repeat_frac_real=repeat_frac(Wr), repeat_frac_gen=repeat_frac(syn))
        run['seconds'] = time.time() - tr0
        np.savez_compressed(f'{OUT}/run_s{seed}_f{frac:g}.npz', **store)
        res['runs'].append(run)
        r_ = run['v']['real']['test_MAE']; gtxt = f"ddpm {run['v']['gen_rfill_w0.3']['test_MAE']:.4g} gate {run['auto_choice']} {run['auto_test_MAE']:.4g} audit {run['audit_pass']:.3f}" if not NO_GEN else ''
        print(f"seed {seed} frac {frac}: real {r_:.4g} real_full {run['v']['real_full']['test_MAE']:.4g} {gtxt} nval {len(VALW)} | {run['seconds']:.0f}s total {time.time()-t0:.0f}s", flush=True)
        json.dump(res, open(f'{OUT}/results.json', 'w'), indent=1, default=float)
res['meta']['runtime_s'] = time.time() - t0
json.dump(res, open(f'{OUT}/results.json', 'w'), indent=1, default=float)
print('done', f'{time.time()-t0:.0f}s')
