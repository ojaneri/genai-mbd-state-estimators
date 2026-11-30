"""Rebuild the key numbers of the SUBMITTED manuscript (OJVT-2026-10-0916, Tables 3, 4, 6) from the
per-seed result files of the submitted jobs, to verify the analysis before the leakage-fixed rerun (F6).
Usage: python reproduce_submitted.py D:/artigos/genai-mbd-exp/code/out
"""
import json, sys, numpy as np
from scipy import stats
OUT = sys.argv[1]
J = lambda j: json.load(open(f'{OUT}/{j}/results.json'))['runs']
def m(r, k): return r['v'][k]['flow_MAE'] if k in r['v'] else None
def rel(job, var, base='real', fr=None):
    rows = {}
    for r in J(job):
        if m(r, var) is None: continue
        rows.setdefault(r['frac'], []).append((m(r, var) / m(r, base) - 1) * 100)
    return rows
FR = [0.01, 0.02, 0.05, 0.1]
targets = {'Vehicle 1': dict(ddpm='J012', boot='J014_boot', phys='J012', res='J024_opel', gate='J026_auto_opel'),
           'Vehicle 2': dict(ddpm='J025_ita', boot='J039_ita_boot', phys='J025_ita', gate='J036_ita_auto'),
           'Cell SOC': dict(ddpm='J023_bat', boot='J021_batboot', phys='J023_bat', res='J023_bat', gate='J027_auto_bat'),
           'BESS SOC': dict(ddpm='J032b_bess', boot='J033b_bessboot', phys='J032b_bess', res='J032b_bess', gate='J034b_bessauto'),
           'BESS temp': dict(ddpm='J035c_besstemp', boot='J040_besstemp_boot', phys='J035c_besstemp')}
print('Table 3 (tab:cross) rebuilt: mean % change vs real-only (seeds worse)')
for t, d in targets.items():
    real = {}
    for r in J(d['ddpm']): real.setdefault(r['frac'], []).append(m(r, 'real'))
    print(f'\n{t}: real-only MAE', ' '.join(f'{np.mean(real[f]):.4g}' for f in FR))
    for lab, var in (('ddpm', 'gen_rfill_w0.3'), ('boot', 'gen_rfill_w0.3'), ('phys', 'physonly'), ('res', 'hyb_resid_w0.3')):
        if lab not in d: continue
        try: x = rel(d[lab], var)
        except FileNotFoundError: print('  missing', d[lab]); continue
        print(f'  {lab:5s}', ' '.join(f'{np.mean(x[f]):+.1f}({sum(v > 0 for v in x[f])})' if f in x else '   -   ' for f in FR))
    if 'gate' in d:
        x = {}
        for r in J(d['gate']): x.setdefault(r['frac'], []).append((r['auto_test_MAE'] / m(r, 'real') - 1) * 100)
        print('  gate ', ' '.join(f'{np.mean(x[f]):+.1f}({sum(v > 0 for v in x[f])})' for f in FR))
print('\nTable 4 (tab:stats) rebuilt: DDPM vs real, mean change [95% CI], d_z, paired t p (on MAE)')
for t, d in targets.items():
    for f in FR:
        rs = [r for r in J(d['ddpm']) if r['frac'] == f]
        a = np.array([m(r, 'gen_rfill_w0.3') for r in rs]); b = np.array([m(r, 'real') for r in rs]); c = (a / b - 1) * 100
        ci = stats.t.interval(0.95, len(c) - 1, loc=c.mean(), scale=stats.sem(c))
        print(f'{t:10s} {f:5.2f} {c.mean():+6.1f} [{ci[0]:+.1f}, {ci[1]:+.1f}] dz {c.mean() / c.std(ddof=1):+.2f} p(MAE) {stats.ttest_rel(a, b).pvalue:.3g} p(rel) {stats.ttest_1samp(c, 0).pvalue:.3g}')
