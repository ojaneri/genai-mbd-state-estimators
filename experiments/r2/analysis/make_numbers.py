"""Turn r2_summary.json into LaTeX macros (generated/numbers.tex), table bodies (generated/tab_*.tex) and
figures (Figures/generated/r2_*.pdf). Every number of the revised Section V comes from here.
Usage: python make_numbers.py <r2_summary.json> <article_root>
"""
import json, sys, os, numpy as np
S = json.load(open(sys.argv[1])); ROOT = sys.argv[2]
G = f'{ROOT}/generated'; F = f'{ROOT}/Figures/generated'; os.makedirs(G, exist_ok=True); os.makedirs(F, exist_ok=True)
FR = ['0.01', '0.02', '0.05', '0.1']; FRL = ['1\\%', '2\\%', '5\\%', '10\\%']
NAME = {'veh1': 'Vehicle 1, fuel flow (mL/min)', 'veh2': 'Vehicle 2, fuel flow (mL/min)', 'cell': 'Cell SOC, laboratory (points)',
        'bess': 'BESS: BMS-SOC virtual sensor, field (points)', 'besst': 'BESS: cell temperature, field ($^\\circ$C)'}
SHORT = {'veh1': 'Vehicle 1', 'veh2': 'Vehicle 2', 'cell': 'Cell SOC', 'bess': 'BESS SOC', 'besst': 'BESS temp.'}
mac = []
def M(key, val): mac.append('\\expandafter\\def\\csname rv@%s\\endcsname{%s}' % (key, val))
def pct(x, d=1): return ('$%+.*f$' % (d, x)).replace('+-', '-')
def fmt(x, t): return f'{x:.3f}' if t == 'besst' else (f'{x:.2f}' if t in ('veh1', 'cell', 'bess') else f'{x:.1f}')
main = S['main']; T = [t for t in ['veh1', 'veh2', 'cell', 'bess', 'besst'] if t in main]
def fk(f): return str(float(f))
def row(t, f): return main[t].get(fk(f)) or main[t].get(f)

# ---------------- Table: main results
L = []
ROWS = [('gen_rfill_w0.3', 'DDPM'), ('boot_rfill_w0.3', 'Bootstrap'), ('aug_rfill_w0.3', 'Simple augm.'), ('physonly', 'Physics'),
        ('hyb_resid_w0.3', 'Physics + DDPM res.'), ('hyb_feat_w0.3', 'Physics input + DDPM'), ('gate', 'Gate')]
for t in T:
    L.append('\\midrule\n\\multicolumn{5}{l}{\\textit{%s}} \\\\' % NAME[t])
    L.append('Real only & ' + ' & '.join(fmt(row(t, f)['real'], t) if row(t, f) else '--' for f in FR) + ' \\\\')
    for k, lab in ROWS:
        cells = []
        for f in FR:
            r = row(t, f)
            cells.append(f"{pct(r[k]['mean'])} ({r[k]['worse']})" if r and k in r else '--')
        L.append(f'{lab} & ' + ' & '.join(cells) + ' \\\\')
    for f, fl in zip(FR, ['a', 'b', 'c', 'd']):
        r = row(t, f)
        if not r: continue
        M(f'{t}/n/{f}', r['n']); M(f'{t}/real/{f}', fmt(r['real'], t))
        for k, _ in ROWS:
            if k in r: M(f'{t}/{k}/{f}', pct(r[k]['mean'])); M(f'{t}/{k}/{f}/worse', r[k]['worse']); M(f'{t}/{k}/{f}/abs', fmt(r[k]['abs'], t))
        M(f'{t}/nval/{f}', f"{r['n_val'][0]}--{r['n_val'][1]:,}".replace(',', '\\,')); M(f'{t}/nvaltrips/{f}', f"{r['n_val_trips'][0]}--{r['n_val_trips'][1]}")
open(f'{G}/tab_cross.tex', 'w').write('\n'.join(L[0:]) + '\n')
nseeds = sorted({row(t, f)['n'] for t in T for f in FR if row(t, f)}); M('nseeds', '--'.join(map(str, [nseeds[0], nseeds[-1]])) if len(nseeds) > 1 else nseeds[0] if nseeds else '?')

# ---------------- Table: statistics (DDPM vs real; gate vs real) with Holm and SESOI class
CL = {'relevant': 'R', 'significant, below SESOI': 'S', 'equivalent (|effect| < SESOI)': 'E', 'inconclusive': 'I'}
L = []
for t in T:
    st = S['stats'].get(t, [])
    for i, f in enumerate(FR):
        a = next((x for x in st if x['comp'] == 'ddpm_vs_real' and abs(x['frac'] - float(f)) < 1e-9), None)
        g = next((x for x in st if x['comp'] == 'gate_vs_real' and abs(x['frac'] - float(f)) < 1e-9), None)
        b = next((x for x in st if x['comp'] == 'ddpm_vs_boot' and abs(x['frac'] - float(f)) < 1e-9), None)
        if not a: continue
        ps = lambda p: f'{p:.3f}' if p >= 0.001 else '$<$0.001'
        L.append(f"{SHORT[t] if i == 0 else ''} & {FRL[i]} & {pct(a['mean'])} [{pct(a['ci'][0])}, {pct(a['ci'][1])}] & ${a['dz']:+.2f}$ & {ps(a['p_holm'])} & {CL[a['class']]}"
                 + (f" & {pct(g['mean'])} & {ps(g['p_holm'])} & {CL[g['class']]}" if g else ' & -- & -- & --')
                 + (f" & {CL[b['class']]}" if b else ' & --') + ' \\\\')
        for x, nm in ((a, 'ddpm'), (g, 'gate'), (b, 'boot')):
            if x: M(f'{t}/{nm}/{f}/class', CL[x['class']]); M(f'{t}/{nm}/{f}/pholm', ps(x['p_holm'])); M(f'{t}/{nm}/{f}/ci', f"[{pct(x['ci'][0])}, {pct(x['ci'][1])}]")
    L.append('\\midrule')
open(f'{G}/tab_stats.tex', 'w').write('\n'.join(L[:-1]) + '\n')
cnt = {c: sum(1 for t in T for x in S['stats'].get(t, []) if x['comp'] == 'ddpm_vs_real' and CL[x['class']] == c) for c in 'RSEI'}
for c, v in cnt.items(): M(f'count/ddpm/{c}', v)

# ---------------- gate reliability: selectors and N_min
L = []; nmin = {}
for t in T:
    g = S['gate'].get(t)
    if not g: continue
    sel = g['selectors']
    def s(k, f): return f"{sel[k][f]:.0f}" if k in sel else '--'
    L.append(f"{SHORT[t]} & " + ' & '.join(f"{100 * sel[k]['p_worse_full']:.0f} / {pct(sel[k]['worst_full'])}" if k in sel else '--' for k in ['gate7', 'gate2', 'gate_1se', 'gate_cons']) + ' \\\\')
    for k in sel: M(f'{t}/sel/{k}/pworse5full', f"{100 * sel[k].get('p_worse5_full', float('nan')):.0f}"); M(f'{t}/sel/{k}/pworsefull', f"{100 * sel[k]['p_worse_full']:.0f}"); M(f'{t}/sel/{k}/worstfull', pct(sel[k]['worst_full'])); M(f'{t}/sel/{k}/meanfull', pct(sel[k]['mean_rel_full'])); M(f'{t}/sel/{k}/pworse', f"{100 * sel[k]['p_worse']:.0f}"); M(f'{t}/sel/{k}/worst', pct(sel[k]['worst'])); M(f'{t}/sel/{k}/mean', pct(sel[k]['mean_rel'])); M(f'{t}/sel/{k}/medregret', f"{sel[k]['med_regret']:.1f}"); M(f'{t}/sel/{k}/maxregret', f"{sel[k]['max_regret']:.1f}")
    M(f'{t}/bias/chosen', pct(g['bias']['chosen_val_minus_test_rel'])); M(f'{t}/bias/real', pct(g['bias']['real_val_minus_test_rel']))
    cur = g['curve'].get('gate7', {})
    ks = sorted(int(k) for k in cur)
    ok = [k for k in ks if cur[str(k)]['p_worse_full'] <= 0.05 and all(cur[str(j)]['p_worse_full'] <= 0.05 for j in ks if j >= k)]
    nmin[t] = min(ok) if ok else None
    ok5 = [k for k in ks if all(cur[str(j)].get('p_worse5_full', 1) <= 0.05 for j in ks if j >= k)]
    M(f'{t}/nmin5', min(ok5) if ok5 else 'not reached')
    for k in ks: M(f'{t}/curve/{k}/pworse', f"{100 * cur[str(k)]['p_worse_full']:.0f}"); M(f'{t}/curve/{k}/pworse1', f"{100 * cur[str(k)]['p_worse_full']:.1f}"); M(f'{t}/curve/{k}/pworse5', f"{100 * cur[str(k)].get('p_worse5_full', float('nan')):.0f}")
open(f'{G}/tab_gate.tex', 'w').write('\n'.join(L) + '\n')
NM = [v for v in nmin.values() if v is not None]
M('nmin', max(NM) if NM and all(v is not None for v in nmin.values()) else ('$>$' + str(max(int(k) for t in S['gate'] for k in S['gate'][t]['curve'].get('gate7', {'50': 0}))) if S['gate'] else '?'))
for t, v in nmin.items(): M(f'{t}/nmin', v if v is not None else 'not reached')

# ---------------- equivalence
L = []
for t in T:
    e = S['equiv'].get(t, {})
    cells = []
    for f in FR:
        x = e.get(fk(f)) or e.get(f)
        if not x: cells.append('--'); continue
        lo_, hi_ = x['ci']
        if x['kind'] == '=': c = f"{100 * x['frac']:.1f}\\% ($\\times${x['factor']:.1f}) [{100 * lo_:.1f}, {100 * hi_:.1f}]"
        elif x['kind'] == '<': c = f"$<${100 * x['frac']:.0f}\\%"
        else: c = f"$>${100 * x['frac']:.0f}\\%"
        M(f'{t}/equiv/{f}', c)
        if x['kind'] == '=':
            M(f'{t}/equiv/{f}/frac', f"{100 * x['frac']:.1f}"); M(f'{t}/equiv/{f}/factor', f"{x['factor']:.1f}"); M(f'{t}/equiv/{f}/ci', f"{100 * lo_:.1f}--{100 * hi_:.1f}")
            _cls = lambda comp: next((y['class'] for y in S['stats'].get(t, []) if y['comp'] == comp and abs(y['frac'] - float(f)) < 1e-9), '')
            _cred = _cls('ddpm_vs_real') == 'relevant' and _cls('ddpm_vs_boot') == 'relevant'
            _hi = '$>$30' if hi_ >= 0.2999 else f"{100 * hi_:.1f}"
            c = '\\begin{tabular}[c]{@{}c@{}}' + f"{100 * x['frac']:.1f} ($\\times${x['factor']:.1f})" + ('' if _cred else '$^\\dagger$') + '\\\\ {[}' + f"{100 * lo_:.1f}, " + _hi + '{]}\\end{tabular}'
        cells.append(c)
        M(f'{t}/equiv/{f}/excl1', 'yes' if (x['kind'] == '=' and lo_ > float(f)) else 'no')
    L.append(f'{SHORT[t]} & ' + ' & '.join(cells) + ' \\\\')
    lop = [x['lopo_mean_abs_log'] for x in e.values() if x.get('lopo_mean_abs_log') is not None]
    if lop: M(f'{t}/lopo', f'{100 * (np.exp(lop[0]) - 1):.0f}')
open(f'{G}/tab_equiv.tex', 'w').write('\n'.join(L) + '\n')

# ---------------- audit per tier, thresholds, sensitivity
L = []
for t in T:
    a = S['audit'][t]; L.append(f'{SHORT[t]} & ' + ' & '.join(f'{100 * s_:.1f}/{100 * r_:.1f}' for s_, r_ in zip(a['syn'], a['real'])) + ' \\\\')
    M(f'{t}/audit/syn', f"{100 * a['syn'][-1]:.1f}"); M(f'{t}/audit/real', f"{100 * a['real'][-1]:.1f}"); M(f'{t}/audit/boot', f"{100 * a['boot']:.1f}")
open(f'{G}/tab_audit.tex', 'w').write('\n'.join(L) + '\n')
PERT = [('none', 'none (real held-out windows)'), ('time_reverse', 'time reversal'), ('time_shuffle', 'time shuffle'), ('target_drift_2pct', 'target drift, 2\\% of range'),
        ('target_drift_10pct', 'target drift, 10\\% of range'), ('target_scale_1.2', 'target $\\times$1.2'), ('input0_spike_3x', 'input spike, 3$\\times$ slew limit'),
        ('input0_sign_flip', 'sign flip of first input'), ('target_decoupled', 'target decoupled from inputs'), ('smoothing_5', '5-point smoothing (benign)'), ('noise_1step', 'noise of one sensor step (benign)')]
L = []
for k, lab in PERT:
    vals = []
    for t in T:
        s_ = S['sens'].get(t, {})
        vals.append(f"{s_[k]:.0f}" if k in s_ else '--')
        if k in s_: M(f'{t}/sens/{k}', f"{s_[k]:.0f}")
    L.append(f'{lab} & ' + ' & '.join(vals) + ' \\\\')
open(f'{G}/tab_auditsens.tex', 'w').write('\n'.join(L) + '\n')
if 'sens_dyn' in S:
    for t, d in S['sens_dyn'].items():
        for k, v in d.items(): M(f'{t}/sensdyn/{k}', f'{v:.0f}')
for t in T:
    a = S['audit'][t]['limits_example']
    for f, lim in a.items():
        for k, v in lim.items():
            if isinstance(v, (int, float)): M(f'{t}/lim/{f}/{k}', f'{v:.3g}')
TH = {'veh1': [('dspeed', 'speed slew, km/h/s'), ('drpm', 'engine-speed slew, rpm/s'), ('idle_lo', 'idle flow, low'), ('idle_hi', 'idle flow, high'), ('ratio_hi', 'flow/engine speed')],
      'veh2': [('dspeed', 'speed slew, km/h/s'), ('drpm', 'engine-speed slew, rpm/s'), ('idle_lo', 'idle flow, low'), ('idle_hi', 'idle flow, high'), ('ratio_hi', 'flow/engine speed')],
      'cell': [('cc_win', 'charge-count residual per window'), ('dv', 'voltage slew, V'), ('di', 'current slew, A'), ('dt_win', 'temperature drift, $^\\circ$C')],
      'bess': [('cc_win', 'charge-count residual per window'), ('dv', 'cell-voltage slew, V'), ('di', 'current slew, A'), ('dt_win', 'temperature drift, $^\\circ$C'), ('i_max', 'current limit, A')],
      'besst': [('dtc_win', 'cell drift, $^\\circ$C'), ('dtr_win', 'reference drift, $^\\circ$C'), ('dv', 'voltage slew, V'), ('di', 'current slew, A'), ('gap', 'cell--reference gap, $^\\circ$C')]}
L = []
for t in T:
    le = S['audit'][t]['limits_example']; f1 = le.get('0.01') or le.get(min(le, key=float)) if le else None; f4 = le.get('0.1') or le.get(max(le, key=float)) if le else None
    if not f1: continue
    for i, (k, lab) in enumerate(TH[t]):
        if k in f1: L.append(f"{SHORT[t] if i == 0 else ''} & {lab} & {f1[k]:.3g} & {f4[k]:.3g} \\\\")
    L.append('\\midrule')
open(f'{G}/tab_thresholds.tex', 'w').write('\n'.join(L[:-1]) + '\n')
# fidelity
for t in T:
    x = S['fid'].get(t)
    if not x: continue
    M(f'{t}/fid/gen', f"{x['gen'][0]:.2f}--{x['gen'][1]:.2f}"); M(f'{t}/fid/real', f"{x['real'][0]:.2f}--{x['real'][1]:.2f}")
    M(f'{t}/fid/dyngen', f"{x['dyn_gen'][0]:.2f}--{x['dyn_gen'][1]:.2f}"); M(f'{t}/fid/dynreal', f"{x['dyn_real'][0]:.2f}--{x['dyn_real'][1]:.2f}")
    M(f'{t}/fid/rho', f"{x['spearman']:+.2f}"); M(f'{t}/fid/rhop', f"{x['spearman_p']:.2f}")
# ablations and shifts
for t, d in S.get('abl', {}).items():
    for name, byf in d.items():
        for f, v in byf.items():
            M(f'{t}/{name}/{f}/ddpm', pct(v['ddpm'])); M(f'{t}/{name}/{f}/gate', pct(v['gate'])); M(f'{t}/{name}/{f}/pass', f"{100 * v['audit_pass']:.0f}"); M(f'{t}/{name}/{f}/rej', f"{100 - 100 * v['audit_pass']:.0f}")
            if 'paired' in v: M(f'{t}/{name}/{f}/paired', pct(v['paired'])); M(f'{t}/{name}/{f}/pairedci', f"[{pct(v['paired_ci'][0])}, {pct(v['paired_ci'][1])}]"); M(f'{t}/{name}/{f}/pairedn', str(v['paired_n']))
L = []
SH = {'shift_cell_loto_n20': 'Cell, $-20\\,^\\circ$C held out', 'shift_cell_loto_40': 'Cell, 40\\,$^\\circ$C held out', 'shift_bess_rack9': 'BESS SOC, rack 9 held out'}
for name, byf in S.get('shift', {}).items():
    for f, v in byf.items():
        L.append(f"{SH.get(name, name)} & {100 * float(f):.0f}\\% & {v['real'] * (100 if 'cell' in name or 'bess' in name else 1):.2f} & " + ' & '.join(pct(v[k]) for k in ['gen_rfill_w0.3', 'boot_rfill_w0.3', 'physonly', 'hyb_resid_w0.3', 'hyb_feat_w0.3', 'gate']) + ' \\\\')
        for k in ['gen_rfill_w0.3', 'physonly', 'hyb_resid_w0.3', 'hyb_feat_w0.3', 'gate']: M(f'{name}/{f}/{k}', pct(v[k]))
open(f'{G}/tab_shift.tex', 'w').write('\n'.join(L) + '\n')
LT = []
for f, v in S.get('tank', {}).items():
    for k in ['ecu', 'ref', 'real_full', 'ddpm', 'gate']:
        if k + '_abs' in v: M(f'tank/{f}/{k}', f"{v[k + '_abs']:.1f}"); M(f'tank/{f}/{k}/sgn', pct(v[k + '_sgn']))
    LT.append(f"{100 * float(f):.0f}\\% & {v.get('real_full_abs', float('nan')):.1f} & {v.get('ddpm_abs', float('nan')):.1f} & {v.get('gate_abs', float('nan')):.1f} \\\\")
if S.get('tank'):
    v0 = next(iter(S['tank'].values())); M('tank/ecu', f"{v0['ecu_abs']:.1f}"); M('tank/ecu/sgn', pct(v0['ecu_sgn'])); M('tank/ref', f"{v0['ref_abs']:.1f}"); M('tank/ref/sgn', pct(v0['ref_sgn']))
open(f'{G}/tab_tank.tex', 'w').write('\n'.join(LT) + '\n')
for t, x in S.get('resid', {}).items():
    M(f'{t}/resid/wsyn', f"{x['w_syn']:.2g}"); M(f'{t}/resid/wboot', f"{x['w_boot']:.2g}")
    M(f'{t}/resid/bandsyn', f"{100 * x['in_band_syn']:.0f}"); M(f'{t}/resid/bandreal', f"{100 * x['in_band_real']:.0f}")
for t, x in S.get('overlap', {}).items():
    for f, v in x.items(): M(f'{t}/overlap/{f}', f'{100 * v:.0f}')
    if x: M(f'{t}/overlap/max', f'{100 * max(x.values()):.0f}')
for t, d in S['main'].items():   # ranges over fractions, for prose
    for k in ['gen_rfill_w0.3', 'boot_rfill_w0.3', 'physonly', 'hyb_resid_w0.3', 'hyb_feat_w0.3', 'gate', 'aug_rfill_w0.3']:
        vals = [d[f][k]['mean'] for f in d if k in d[f]]
        if vals: M(f'{t}/{k}/range', f'${min(vals):+.1f}$ to ${max(vals):+.1f}$')
if 'sil' in S:
    x = S['sil']; CHN = {'real': 'real only', 'physonly': 'physics only', 'gen_rfill_w0.3': 'real plus DDPM windows', 'genphys_rfill_w0.3': 'real plus DDPM windows relabeled by the physics model',
                         'hyb_resid_w0.3': 'physics with a DDPM-trained residual', 'hyb_feat_real': 'physics input, real only', 'hyb_feat_w0.3': 'physics input with DDPM windows'}
    M('sil/choice', CHN.get(x['choice'], x['choice'])); M('sil/mae_c', f"{x['mae_c']:.4f}"); M('sil/mae_python', f"{x['mae_python']:.4f}")
    M('sil/steps_diff_gt_1e3', f"{100 * x['steps_diff_gt_1e3']:.1f}\\%"); M('sil/maxdiff', f"{x['max_abs_diff_c_vs_python']:.2f}")
    M('sil/mean_step_us', f"{x['mean_step_us']:.1f}"); M('sil/max_step_us', f"{x['max_step_us']:.0f}"); M('sil/n_nodes', f"{x['n_nodes']:,}".replace(',', '\\,'))
    M('sil/n_trees', x['n_trees']); M('sil/kb', f"{x['static_table_bytes'] / 1024:.0f}"); M('sil/object_bytes', f"{x['object_bytes'] / 1024:.0f}\\,kB")
    M('sil/steps', f"{x['test_steps']:,}".replace(',', '\\,'))
open(f'{G}/numbers.tex', 'w').write('% generated by experiments/analysis/make_numbers.py - do not edit\n' + '\n'.join(mac) + '\n')

# ---------------- figures
import matplotlib; matplotlib.use('Agg'); import matplotlib.pyplot as plt
plt.rcParams.update({'font.size': 7, 'axes.linewidth': 0.5, 'pdf.fonttype': 42})
COL = {'gate7': '#1f4e79', 'gate2': '#6a9fd4', 'gate_1se': '#c55a11', 'gate_cons': '#548235'}
LABS = {'gate7': 'gate, 7 candidates', 'gate2': 'gate, real vs DDPM', 'gate_1se': 'one-SE rule', 'gate_cons': 'conservative (session bootstrap)'}
if S['gate']:
    fig, ax = plt.subplots(1, len(S['gate']), figsize=(7.16, 1.7), sharey=True)
    ax = np.atleast_1d(ax)
    for a_, t in zip(ax, [t for t in T if t in S['gate']]):
        for k, c in COL.items():
            cur = S['gate'][t]['curve'].get(k, {})
            if not cur: continue
            xs = sorted(int(x) for x in cur); a_.plot(xs, [100 * cur[str(x)]['p_worse_full'] for x in xs], '-o', ms=2, lw=0.9, color=c, label=LABS[k])
        a_.axhline(5, color='0.6', lw=0.5, ls='--'); a_.set_xscale('log'); a_.set_title(SHORT[t]); a_.set_xlabel('validation sessions')
        from matplotlib.ticker import NullFormatter, LogLocator, ScalarFormatter
        from matplotlib.ticker import FixedLocator, FixedFormatter; _tk = [1, 3, 10, 30]; a_.xaxis.set_major_locator(FixedLocator(_tk)); a_.xaxis.set_major_formatter(FixedFormatter([str(v) for v in _tk])); a_.xaxis.set_minor_formatter(NullFormatter())
    ax[0].set_ylabel('P(worse than real only,\nall drawn data), %')
    h, l = ax[0].get_legend_handles_labels()
    for a_ in ax[1:]:
        for hh, ll in zip(*a_.get_legend_handles_labels()):
            if ll not in l: h.append(hh); l.append(ll)
    fig.legend(h, l, loc='lower center', ncol=4, fontsize=6, frameon=False)
    fig.tight_layout(rect=(0, 0.1, 1, 1)); fig.savefig(f'{F}/r2_gate_reliability.pdf'); plt.close(fig)
if S['curve']:
    fig, ax = plt.subplots(1, len(S['curve']), figsize=(7.16, 1.6))
    ax = np.atleast_1d(ax)
    for a_, t in zip(ax, [t for t in T if t in S['curve']]):
        c = S['curve'][t]; xs = sorted(float(x) for x in c)
        a_.plot([100 * x for x in xs], [c[str(x) if str(x) in c else repr(x)]['mean'] for x in xs], '-o', ms=2, lw=0.9, color='0.3', label='real only, measured')
        dd = [(100 * float(f), row(t, f)['gen_rfill_w0.3']['abs']) for f in FR if row(t, f)]
        a_.plot(*zip(*dd), 's', ms=3, color='#1f4e79', label='real + DDPM')
        a_.set_xscale('log'); a_.set_title(SHORT[t]); a_.set_xlabel('real data, %')
    ax[0].legend(fontsize=5.5, frameon=False); fig.tight_layout(); fig.savefig(f'{F}/r2_curves.pdf'); plt.close(fig)
print('wrote', len(mac), 'macros')
