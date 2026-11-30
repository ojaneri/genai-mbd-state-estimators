import pandas as pd
"""Analysis of the revision runs (run_r2.py). Builds every number of the revised Section V from the per-seed
results.json and run_*.npz files and writes LaTeX table bodies + a JSON summary.

Usage: python r2_analysis.py <out_root> <tex_out_dir>
<out_root>/<target>/main      main jobs (10 seeds x 4 fractions), all candidates + gate
<out_root>/<target>/curve     --no-gen dense real-only curves
<out_root>/<target>/abl_*     audit ablations;  <out_root>/shift_* shift experiments
"""
import json, os, sys, glob, numpy as np
from scipy import stats
ROOT, TEX = sys.argv[1], sys.argv[2]; os.makedirs(TEX, exist_ok=True)
TARGETS = [('veh1', 'Vehicle 1, fuel flow (mL/min)'), ('veh2', 'Vehicle 2, fuel flow (cm$^3$/min)'), ('cell', 'Cell SOC, laboratory (\\%)'),
           ('bess', 'BESS: BMS-SOC virtual sensor, field (\\%)'), ('besst', 'BESS: cell temperature, field ($^\\circ$C)')]
FR = [0.01, 0.02, 0.05, 0.1]
UNIT = {'veh1': 1, 'veh2': 1, 'cell': 100, 'bess': 100, 'besst': 1}           # SOC reported in percentage points
RESOL = {'veh1': 0.1, 'veh2': 0.1, 'cell': None, 'bess': 1.0, 'besst': 1.0}  # sensor/reference resolution in reported units
SESOI = 5.0   # smallest effect size of interest, % relative MAE (preregistered in PREREG-R2.md)
GATE = ['real', 'physonly', 'gen_rfill_w0.3', 'genphys_rfill_w0.3', 'hyb_resid_w0.3', 'hyb_feat_real', 'hyb_feat_w0.3']
LAB = {'real': 'Real only', 'real_full': 'Real only, 100\\% of fraction', 'gen_rfill_w0.3': 'DDPM', 'boot_rfill_w0.3': 'Bootstrap',
       'aug_rfill_w0.3': 'Simple augmentation', 'physonly': 'Physics', 'genphys_rfill_w0.3': 'DDPM, physics labels',
       'hyb_resid_w0.3': 'Physics + DDPM residual', 'hyb_feat_real': 'Physics input, real only', 'hyb_feat_w0.3': 'Physics input + DDPM', 'gate': 'Gate'}

def load(d):
    out = []
    for f in sorted(glob.glob(f'{d}/**/results.json', recursive=True)):
        r = json.load(open(f)); base = os.path.dirname(f)
        for run in r['runs']:
            run['_npz'] = f"{base}/run_s{run['seed']}_f{run['frac']:g}.npz"; run['_meta'] = r['meta']; out.append(run)
    # de-duplicate (seed, frac) keeping the last
    u = {}
    for run in out: u[(run['seed'], run['frac'])] = run
    return [u[k] for k in sorted(u)]
REFIT = True   # PREREG amendment 2: estimators are refitted on all drawn sessions; '@full' variants are the reported ones
def mae(run, k, refit=None):
    refit = REFIT if refit is None else refit
    if k == 'gate': return run.get('auto_test_MAE_refit', run['auto_test_MAE']) if refit else run['auto_test_MAE']
    if k == 'real_full': return run['v']['real_full']['test_MAE']
    if refit and f'{k}@full' in run['v']: return run['v'][f'{k}@full']['test_MAE']
    return run['v'][k]['test_MAE'] if k in run['v'] else np.nan
def holm(p):
    p = np.asarray(p, float); o = np.argsort(p); m = len(p); adj = np.empty(m); run = 0
    for i, j in enumerate(o): run = max(run, min(1, (m - i) * p[j])); adj[j] = run
    return adj
def tost(c, margin):
    """Paired equivalence test on relative changes c (%): H0 |mean| >= margin. Returns p."""
    n = len(c); se = c.std(ddof=1) / np.sqrt(n)
    if se == 0: return 0.0 if abs(c.mean()) < margin else 1.0
    p1 = 1 - stats.t.cdf((c.mean() + margin) / se, n - 1); p2 = stats.t.cdf((c.mean() - margin) / se, n - 1)
    return float(max(p1, p2))

S = dict(main={}, stats={}, gate={}, curve={}, equiv={}, audit={}, fid={}, sens={}, abl={}, shift={})
for t, _ in TARGETS:
    runs = load(f'{ROOT}/{t}/main')
    if not runs: continue
    S['main'][t] = {}
    for f in FR:
        rs = [r for r in runs if abs(r['frac'] - f) < 1e-9]
        if not rs: continue
        row = dict(n=len(rs), real=float(np.mean([mae(r, 'real') for r in rs])) * UNIT[t], real_full=float(np.mean([mae(r, 'real_full') for r in rs])) * UNIT[t],
                   n_val=[min(r['n_val'] for r in rs), max(r['n_val'] for r in rs)], n_val_trips=[min(r['n_val_trips'] for r in rs), max(r['n_val_trips'] for r in rs)])
        for k in ['gen_rfill_w0.3', 'boot_rfill_w0.3', 'aug_rfill_w0.3', 'physonly', 'genphys_rfill_w0.3', 'hyb_resid_w0.3', 'hyb_feat_real', 'hyb_feat_w0.3', 'gate', 'real_full']:
            c = np.array([(mae(r, k) / mae(r, 'real') - 1) * 100 for r in rs])
            row[k] = dict(mean=float(np.mean(c)), worse=int((c > 0).sum()), abs=float(np.mean([mae(r, k) for r in rs])) * UNIT[t], c=c.tolist())
        S['main'][t][f] = row

# ---------------- statistics: families per target = {DDPM vs real, gate vs real, DDPM vs bootstrap} x 4 fractions; Holm within family
for t in S['main']:
    runs = load(f'{ROOT}/{t}/main'); fam = []
    for comp, a, b in (('ddpm_vs_real', 'gen_rfill_w0.3', 'real'), ('gate_vs_real', 'gate', 'real'), ('ddpm_vs_boot', 'gen_rfill_w0.3', 'boot_rfill_w0.3')):
        for f in FR:
            rs = [r for r in runs if abs(r['frac'] - f) < 1e-9]
            if len(rs) < 3: continue
            A = np.array([mae(r, a) for r in rs]); B = np.array([mae(r, b) for r in rs]); c = (A / B - 1) * 100
            ci = stats.t.interval(0.95, len(c) - 1, loc=c.mean(), scale=stats.sem(c)) if c.std() > 0 else (c.mean(), c.mean())
            try: pw = float(stats.wilcoxon(c).pvalue)
            except ValueError: pw = 1.0
            d_abs = float(np.mean(A - B)) * UNIT[t]
            fam.append(dict(comp=comp, frac=f, n=len(c), mean=float(c.mean()), ci=[float(ci[0]), float(ci[1])], dz=float(c.mean() / c.std(ddof=1)) if c.std() > 0 else 0.0,
                            p_t=float(stats.ttest_1samp(c, 0).pvalue), p_w=pw, p_tost=tost(c, SESOI), d_abs=d_abs, worse=int((c > 0).sum())))
    adj = holm([x['p_t'] for x in fam])
    for x, pa in zip(fam, adj):
        x['p_holm'] = float(pa)
        res = RESOL[t]
        practical = abs(x['mean']) >= SESOI and (res is None or abs(x['d_abs']) >= 0.5 * res)
        if x['p_holm'] < 0.05 and practical: x['class'] = 'relevant'
        elif x['p_holm'] < 0.05: x['class'] = 'significant, below SESOI'
        elif x['p_tost'] < 0.05: x['class'] = 'equivalent (|effect| < SESOI)'
        else: x['class'] = 'inconclusive'
    S['stats'][t] = fam

# ---------------- gate reliability (post-hoc on saved validation predictions)
def selectors(run, Z, idx_w=None, trips=None, rng=None):
    """Return dict selector -> chosen candidate, using validation subset idx_w (window indices)."""
    y = Z['val_y'][idx_w]; fid = Z['val_fid'][idx_w]
    cand = [k for k in GATE if f'val_pred__{k}' in Z]
    err = {k: np.abs(Z[f'val_pred__{k}'][idx_w] - y) for k in cand}
    m = {k: err[k].mean() for k in cand}
    ch = {}
    ch['gate7'] = min(cand, key=m.get)
    ch['gate2'] = min(['real', 'gen_rfill_w0.3'], key=m.get)
    # one-standard-error rule: keep real unless the best beats it by more than one SE of the paired difference
    best = ch['gate7']; d = err[best] - err['real']
    ch['gate_1se'] = best if (best != 'real' and d.mean() + d.std(ddof=1) / np.sqrt(max(len(d), 2)) < 0) else 'real'
    # conservative: paired block bootstrap over validation trips; accept best only if P(better than real) >= 0.9
    ut = np.unique(fid)
    if len(ut) >= 2:
        per = np.array([d[fid == u].sum() for u in ut]); cnt = np.array([(fid == u).sum() for u in ut])
        bs = rng.integers(0, len(ut), (500, len(ut))); dm = per[bs].sum(1) / cnt[bs].sum(1)
        ch['gate_cons'] = best if (best != 'real' and (dm < 0).mean() >= 0.9) else 'real'
    else: ch['gate_cons'] = 'real'
    return ch
NMIN_TRIPS = None
for t in S['main']:
    runs = load(f'{ROOT}/{t}/main'); rng = np.random.default_rng(0); G = dict(choice={}, bias=[], curve={}, sel={})
    for r in runs:
        if not os.path.exists(r['_npz']): continue
        Z = dict(np.load(r['_npz'])); nv = len(Z['val_y'])
        if nv == 0: continue
        test = {k: mae(r, k) for k in GATE}; tbest = min(test, key=test.get); tfull = mae(r, 'real_full')   # refitted test errors
        full = selectors(r, Z, np.arange(nv), rng=rng)
        ntr = int(len(np.unique(Z['val_fid'])))
        for s, k in full.items(): G['sel'].setdefault(s, []).append(dict(frac=r['frac'], rel=(test[k] / test['real'] - 1) * 100, rel_full=(test[k] / tfull - 1) * 100, regret=(test[k] / test[tbest] - 1) * 100, n_trips=ntr))
        G['choice'].setdefault(r['frac'], []).append(full['gate7'])
        ch = full['gate7']; G['bias'].append(dict(frac=r['frac'], val=r['v'][ch]['val_MAE'], test=test[ch], val_real=r['v']['real']['val_MAE'], test_real=test['real']))
        # reliability vs validation size: subsample whole trips (k) and windows (n)
        ut = np.unique(Z['val_fid'])
        for k in (1, 2, 3, 5, 8, 12, 20, 50):
            if k > len(ut): continue
            for _ in range(50):
                sel = rng.choice(ut, k, replace=False); iw = np.where(np.isin(Z['val_fid'], sel))[0]
                if len(iw) < 2: continue
                cs = selectors(r, Z, iw, rng=rng)
                for s, c in cs.items():
                    G['curve'].setdefault(s, {}).setdefault(k, []).append(((test[c] / test['real'] - 1) * 100, (test[c] / test[tbest] - 1) * 100, c == tbest, (test[c] / tfull - 1) * 100))
    out = {}
    for s, dk in G['curve'].items():
        out[s] = {k: dict(p_worse_full=float(np.mean([x[3] > 0 for x in v])), p_worse5_full=float(np.mean([x[3] > 5 for x in v])), mean_rel_full=float(np.mean([x[3] for x in v])), p_worse=float(np.mean([x[0] > 0 for x in v])), p_worse5=float(np.mean([x[0] > 5 for x in v])), mean_rel=float(np.mean([x[0] for x in v])),
                          q95_regret=float(np.quantile([x[1] for x in v], 0.95)), p_best=float(np.mean([x[2] for x in v])), n=len(v)) for k, v in sorted(dk.items())}
    sel = {s: dict(p_worse_full=float(np.mean([x['rel_full'] > 0 for x in v])), p_worse5_full=float(np.mean([x['rel_full'] > 5 for x in v])), worst_full=float(np.max([x['rel_full'] for x in v])), mean_rel_full=float(np.mean([x['rel_full'] for x in v])), p_worse=float(np.mean([x['rel'] > 0 for x in v])), worst=float(np.max([x['rel'] for x in v])), mean_rel=float(np.mean([x['rel'] for x in v])),
                   med_regret=float(np.median([x['regret'] for x in v])), max_regret=float(np.max([x['regret'] for x in v]))) for s, v in G['sel'].items()}
    b = G['bias']
    bias = dict(chosen_val_minus_test_rel=float(np.mean([(x['val'] - x['test']) / x['test'] for x in b]) * 100),
                real_val_minus_test_rel=float(np.mean([(x['val_real'] - x['test_real']) / x['test_real'] for x in b]) * 100))
    from collections import Counter
    S['gate'][t] = dict(curve=out, selectors=sel, bias=bias, choices={str(f): dict(Counter(v)) for f, v in G['choice'].items()})

# ---------------- dense real-only curves and measured equivalence (R2.4)
for t in S['main']:
    cr = load(f'{ROOT}/{t}/curve') + [r for r in load(f'{ROOT}/{t}/main')]
    if not cr: continue
    by = {}
    for r in cr: by.setdefault(round(r['frac'], 4), {})[r['seed']] = mae(r, 'real_full')   # real only on all drawn sessions
    fr = np.array(sorted(by)); S['curve'][t] = {str(f): dict(mean=float(np.mean(list(by[f].values()))) * UNIT[t], n=len(by[f])) for f in fr}
    seeds = sorted(set.intersection(*[set(by[f]) for f in fr])) if len(fr) else []
    def eq_frac(curve_f, curve_e, e):
        # monotone envelope of the measured curve, then log-linear interpolation between measured neighbours
        ce = np.minimum.accumulate(curve_e)
        if e >= ce[0]: return ('<', curve_f[0])
        if e < ce[-1]: return ('>', curve_f[-1])
        j = np.where(ce <= e)[0][0]; f0, f1, e0, e1 = curve_f[j - 1], curve_f[j], ce[j - 1], ce[j]
        return ('=', float(np.exp(np.log(f0) + (e - e0) / (e1 - e0) * (np.log(f1) - np.log(f0)))) if e0 != e1 else float(f1))
    runs = load(f'{ROOT}/{t}/main'); S['equiv'][t] = {}
    rng = np.random.default_rng(1)
    for f in FR:
        rs = {r['seed']: r for r in runs if abs(r['frac'] - f) < 1e-9}
        sm = sorted(set(rs) & set(seeds))   # paired: the curve is averaged over the same seeds as the DDPM runs
        if len(sm) < 3: continue
        fr_up = fr[fr >= f - 1e-12]   # equivalence is searched only at fractions >= f; no gain -> '<' (factor <= 1)
        ce = np.array([np.mean([by[x][s] for s in sm]) for x in fr_up]); e = np.mean([mae(rs[s], 'gen_rfill_w0.3') for s in sm])
        point = eq_frac(fr_up, ce, e)
        boots = []
        for _ in range(1000):
            ss = rng.choice(sm, len(sm))   # resample seeds jointly for the curve and the DDPM runs
            cb = np.array([np.mean([by[x][s] for s in ss]) for x in fr_up]); eb = np.mean([mae(rs[s], 'gen_rfill_w0.3') for s in ss])
            q = eq_frac(fr_up, cb, eb); boots.append(q[1] if q[0] == '=' else (f if q[0] == '<' else fr_up[-1] * 1.001))
        # leave-one-point-out interpolation error of the curve (justifies interpolation between measured points)
        lopo = []; ce_all = np.array([np.mean([by[x][s] for s in sm]) for x in fr])
        for j in range(1, len(fr) - 1):
            fx = np.delete(fr, j); cx = np.delete(ce_all, j); q = eq_frac(fx, cx, ce_all[j])
            if q[0] == '=': lopo.append(abs(np.log(q[1] / fr[j])))
        S['equiv'][t][f] = dict(kind=point[0], frac=point[1], factor=(point[1] / f) if point[0] == '=' else None,
                                ci=[float(np.quantile(boots, 0.025)), float(np.quantile(boots, 0.975))],
                                lopo_mean_abs_log=float(np.mean(lopo)) if lopo else None, measured_fracs=[float(x) for x in fr])

# ---------------- audit per tier, thresholds, sensitivity, fidelity
for t in S['main']:
    runs = load(f'{ROOT}/{t}/main')
    S['audit'][t] = dict(syn=np.mean([r['audit_tiers'] + [r['audit_pass']] for r in runs], 0).tolist(), real=np.mean([r['audit_tiers_real'] + [r['audit_pass_real']] for r in runs], 0).tolist(),
                         boot=float(np.mean([r['audit_pass_boot'] for r in runs])), limits_example={str(r['frac']): r['audit_limits'] for r in runs if r['seed'] == 0})
    sens = [r['audit_sens'] for r in runs if 'audit_sens' in r]
    if sens:
        S['sens'][t] = {k: float(np.mean([s[k]['detected'] for s in sens])) * 100 for k in sens[0]}
        S.setdefault('sens_dyn', {})[t] = {k: float(np.nanmean([s[k].get('detected_with_dyn', np.nan) for s in sens])) * 100 for k in sens[0]}
    dp = [r for r in runs if r.get('dyn_pass_syn') is not None and r.get('dyn_pass_real_val') is not None]
    if dp: S.setdefault('dyn', {})[t] = dict(syn=float(np.mean([r['dyn_pass_syn'] for r in dp])), syn_acc=float(np.mean([r['dyn_pass_syn_accepted'] for r in dp if r['dyn_pass_syn_accepted'] is not None])),
                                            real_val=float(np.mean([r['dyn_pass_real_val'] for r in dp if r['dyn_pass_real_val'] is not None])))
    # dynamics check: Wasserstein distance of physics residuals, synthetic vs real validation, relative to bootstrap
    wd = []
    for r in runs:
        if not os.path.exists(r['_npz']): continue
        Z = np.load(r['_npz'])
        if 'phys_res_syn' in Z and len(Z['phys_res_real_val']) > 20:
            rv = Z['phys_res_real_val']; b95 = np.quantile(np.abs(rv), 0.95)
            wd.append((stats.wasserstein_distance(Z['phys_res_syn'], rv), stats.wasserstein_distance(Z['phys_res_boot'], rv) if len(Z['phys_res_boot']) else np.nan,
                       float((np.abs(Z['phys_res_syn']) <= b95).mean()), float((np.abs(rv) <= b95).mean())))
    if wd: S.setdefault('resid', {})[t] = dict(w_syn=float(np.nanmean([x[0] for x in wd])) * UNIT[t], w_boot=float(np.nanmean([x[1] for x in wd])) * UNIT[t],
                                               in_band_syn=float(np.mean([x[2] for x in wd])), in_band_real=float(np.mean([x[3] for x in wd])))
    fr_ = [r for r in runs if 'discr_id_gen' in r]
    if fr_:
        rho = stats.spearmanr([r['discr_id_gen'] for r in fr_], [(mae(r, 'gen_rfill_w0.3') / mae(r, 'real') - 1) for r in fr_])
        S['fid'][t] = dict(gen=[min(r['discr_id_gen'] for r in fr_), max(r['discr_id_gen'] for r in fr_)], real=[min(r['discr_id_real'] for r in fr_), max(r['discr_id_real'] for r in fr_)],
                           dyn_gen=[min(r['discr_id_dyn_gen'] for r in fr_), max(r['discr_id_dyn_gen'] for r in fr_)], dyn_real=[min(r['discr_id_dyn_real'] for r in fr_), max(r['discr_id_dyn_real'] for r in fr_)],
                           spearman=float(rho.correlation), spearman_p=float(rho.pvalue), n=len(fr_))
    for ab in sorted(glob.glob(f'{ROOT}/{t}/abl_*')):
        ar = load(ab); name = os.path.basename(ab)
        if not ar: continue
        S['abl'].setdefault(t, {})[name] = {str(f): dict(ddpm=float(np.mean([(mae(r, 'gen_rfill_w0.3') / mae(r, 'real') - 1) * 100 for r in ar if abs(r['frac'] - f) < 1e-9])),
                                                         gate=float(np.mean([(mae(r, 'gate') / mae(r, 'real') - 1) * 100 for r in ar if abs(r['frac'] - f) < 1e-9])),
                                                         audit_pass=float(np.mean([r['audit_pass'] for r in ar if abs(r['frac'] - f) < 1e-9])), n=sum(abs(r['frac'] - f) < 1e-9 for r in ar))
                                                for f in sorted({r['frac'] for r in ar})}
        # paired against the default audit (same seed = same drawn sessions and real baseline): change of the DDPM's test error, % of the default
        M0 = {(r['seed'], round(r['frac'], 4)): r for r in load(f'{ROOT}/{t}/main')}
        for f, x in S['abl'][t][name].items():
            d = np.array([(mae(r, 'gen_rfill_w0.3') / mae(M0[(r['seed'], round(r['frac'], 4))], 'gen_rfill_w0.3') - 1) * 100 for r in ar
                          if abs(r['frac'] - float(f)) < 1e-9 and (r['seed'], round(r['frac'], 4)) in M0])
            if len(d) >= 2:
                bs = np.random.default_rng(0).choice(d, (4000, len(d))).mean(1)
                x.update(paired=float(d.mean()), paired_ci=[float(np.percentile(bs, 2.5)), float(np.percentile(bs, 97.5))], paired_n=int(len(d)))
for sh in sorted(glob.glob(f'{ROOT}/shift_*')):
    ar = load(sh); name = os.path.basename(sh)
    if not ar: continue
    S['shift'][name] = {str(f): {k: float(np.mean([(mae(r, k) / mae(r, 'real') - 1) * 100 for r in ar if abs(r['frac'] - f) < 1e-9])) for k in ['gen_rfill_w0.3', 'physonly', 'hyb_resid_w0.3', 'hyb_feat_w0.3', 'gate', 'boot_rfill_w0.3']}
                        | dict(real=float(np.mean([mae(r, 'real') for r in ar if abs(r['frac'] - f) < 1e-9])), n=sum(abs(r['frac'] - f) < 1e-9 for r in ar))
                        for f in sorted({r['frac'] for r in ar})}

sf = f'{ROOT}/veh1/sil/sil/sil_result.json'
if os.path.exists(sf): S['sil'] = json.load(open(sf))
# trip-subset overlap between seeds (unit of replication, R1.4)
for t in S['main']:
    runs = load(f'{ROOT}/{t}/main'); ov = {}
    for f in FR:
        rs = [set(r['files']) for r in runs if abs(r['frac'] - f) < 1e-9]
        j = [len(a & b) / len(a | b) for i, a in enumerate(rs) for b in rs[i + 1:]]
        if j: ov[str(f)] = float(np.mean(j))
    S.setdefault('overlap', {})[t] = ov

# per-tank fuel volume against the pump (amendment 4): vehicle 1 test tanks, every candidate integrated over each tank
TK = f'{ROOT}/tank_veh1'
if os.path.isdir(TK):
    pump = pd.read_csv(os.path.join(os.environ.get('VEH1_DATA', 'D:/artigos/genai-mbd-exp/data'), 'refueling_history.csv')).set_index('Segment_id')['Refueling']
    rows = []
    for r in load(TK):
        tk = r['_meta'].get('tank'); Z = np.load(r['_npz']) if os.path.exists(r['_npz']) else None
        if not tk or Z is None: continue
        seg = np.array(tk['seg']); tanks = sorted(set(seg))
        P = np.array([pump[t + 2] for t in tanks])       # refuelling after tank t (Segment_id = t + 2 in refueling_history)
        def per_tank(v): v = np.asarray(v); return np.array([v[seg == t].sum() for t in tanks])
        ch = r['auto_choice'] + '@full'
        cands = dict(ecu=tk['ecu'], ref=tk['ref'], real_full=Z['test_vol__real@full'] if 'test_vol__real@full' in Z else Z['test_vol__real_full'],
                     ddpm=Z['test_vol__gen_rfill_w0.3@full'], gate=Z[f'test_vol__{ch}'] if f'test_vol__{ch}' in Z else None)
        row = dict(seed=r['seed'], frac=r['frac'])
        for k, v in cands.items():
            if v is None: continue
            e = (per_tank(v) / P - 1) * 100; row[k + '_abs'] = float(np.abs(e).mean()); row[k + '_sgn'] = float(e.mean())
        rows.append(row)
    if rows:
        T = pd.DataFrame(rows); S['tank'] = {}
        for f, g in T.groupby('frac'):
            S['tank'][str(f)] = {c: float(g[c].mean()) for c in g.columns if c.endswith(('_abs', '_sgn'))} | dict(n=int(len(g)))

json.dump(S, open(f'{TEX}/r2_summary.json', 'w'), indent=1, default=float)
print('written', f'{TEX}/r2_summary.json')
