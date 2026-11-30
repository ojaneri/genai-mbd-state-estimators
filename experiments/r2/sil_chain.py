"""Software-in-the-loop chain (R1.1): the estimator selected by the utility gate (exported by run_r2.py
--export-c) is turned into standalone C (feature computation, physics terms, tree ensemble), compiled with
gcc, and fed the raw held-out test trips sample by sample, as an ECU task would be. Checks numerical
equivalence with the Python model and measures execution time per step and static memory.
Usage: python sil_chain.py <export_dir> <data_dir>
"""
import json, os, sys, subprocess, time, glob, numpy as np, pandas as pd
EXP, SRC = sys.argv[1], sys.argv[2]
GCC = os.environ.get('GCC', 'C:/msys64/mingw64/bin/gcc.exe')
spec_f = sorted(glob.glob(f'{EXP}/model_s*_f*.json'))[0]; spec = json.load(open(spec_f)); tag = os.path.basename(spec_f)[6:-5]
ref = np.load(f'{EXP}/pyref_{tag}.npz')
assert spec['domain'] == 'fuel', 'C generator implemented for the fuel-flow domain'
L = spec['L']; lo, hi = spec['lo'], spec['hi']; kind = spec['kind']; nfeat = 34 if kind == 'hgb_with_phys_feature' else 33
# ---- C source
T = spec['trees']; offs, nodes = [], []
for t in T: offs.append(len(nodes)); nodes += t
c = ['#include <stdio.h>', '#include <stdlib.h>', '#include <math.h>', '#include <windows.h>',
     f'#define L {L}', f'#define NF {nfeat}', f'#define NT {len(T)}',
     'typedef struct { double thr, val; int feat, left, right, leaf; } node_t;',
     'static const node_t N[] = {' + ','.join('{%r,%r,%d,%d,%d,%d}' % (float(n['num_threshold']), float(n['value']), int(n['feature_idx']), int(n['left']), int(n['right']), int(n['is_leaf'])) for n in nodes) + '};',
     'static const int OFF[] = {' + ','.join(map(str, offs)) + '};',
     'static const double LO[4] = {%s}, HI[4] = {%s};' % (','.join(map(repr, lo)), ','.join(map(repr, hi))),
     'static const double BASE = %r;' % spec['baseline']]
pc = spec['phys_coef'] or [0] * 7
c += ['static const double PC[7] = {%s};' % ','.join(map(repr, pc)),
      'static double sc(double x, int c){ double y=(x-LO[c])/(HI[c]-LO[c]); return y<0?0:(y>1?1:y); }',
      'static double ens(const double *x){ double s=BASE; for(int t=0;t<NT;t++){ int i=OFF[t]; while(!N[i].leaf){ i = OFF[t] + (x[N[i].feat] <= N[i].thr ? N[i].left : N[i].right); } s+=N[i].val; } return s; }',
      # buffer of the last L raw input samples (speed, rpm, throttle)
      'static double B[L][3]; static int nb=0;',
      'static double step(double sp, double rpm, double th){',
      '  if(nb==0){ for(int k=0;k<L;k++){B[k][0]=sp;B[k][1]=rpm;B[k][2]=th;} nb=1; }',
      '  else { for(int k=0;k<L-1;k++){B[k][0]=B[k+1][0];B[k][1]=B[k+1][1];B[k][2]=B[k+1][2];} B[L-1][0]=sp;B[L-1][1]=rpm;B[L-1][2]=th; }',
      '  double x[NF]; int f=0; double s[L][3];',
      '  for(int k=0;k<L;k++) for(int c=0;c<3;c++) s[k][c]=(double)(float)sc(B[k][c],c);   /* single-precision storage, as the Python windows */',
      '  for(int k=L-8;k<L;k++) for(int c=0;c<3;c++) x[f++]=s[k][c];',
      '  double m[3]={0,0,0}; for(int c=0;c<3;c++){ for(int k=0;k<L;k++) m[c]+=s[k][c]; m[c]/=L; x[f++]=(float)m[c]; }',
      '  for(int c=0;c<3;c++){ double v=0; for(int k=0;k<L;k++) v+=(s[k][c]-m[c])*(s[k][c]-m[c]); x[f++]=(float)sqrt(v/L); }',
      '  for(int c=0;c<3;c++) x[f++]=(float)(s[L-1][c]-s[L-9][c]);',
      # physics terms on unscaled (but clipped, as in Python) last sample
      '  double u[2][3]; for(int j=0;j<2;j++) for(int c=0;c<3;c++) u[j][c]=s[L-2+j][c]*(HI[c]-LO[c])+LO[c];',
      '  double v=u[1][0]/3.6, a=u[1][0]/3.6-u[0][0]/3.6, R=u[1][1], TH=u[1][2];',
      '  double ph=PC[0]+PC[1]*R+PC[2]*TH+PC[3]*R*TH/100+PC[4]*v+PC[5]*v*v*v+PC[6]*v*(a>0?a:0);',
      '  double y;']
if kind == 'hgb':
    c += ['  y = ens(x)*(HI[3]-LO[3])+LO[3];']
elif kind == 'phys_plus_res':
    if spec['choice'] == 'physonly':
        c += ['  y = ph + ens(x); if(y<0) y=0; { double z=(y-LO[3])/(HI[3]-LO[3]); z=z<0?0:(z>1?1:z); y=z*(HI[3]-LO[3])+LO[3]; }']
    else:
        c += ['  y = ph + ens(x);']
else:
    c += ['  x[f++]=(ph-LO[3])/(HI[3]-LO[3]); y = ens(x)*(HI[3]-LO[3])+LO[3];']
c += ['  return y<0?0:y; }',
      'int main(int argc,char**argv){ FILE*fi=fopen(argv[1],"rb"); FILE*fo=fopen(argv[2],"wb"); int n; LARGE_INTEGER q0,q1,fq; QueryPerformanceFrequency(&fq); double tmax=0,tsum=0; long cnt=0;',
      '  while(fread(&n,sizeof(int),1,fi)==1){ nb=0; for(int i=0;i<n;i++){ double r[3]; fread(r,sizeof(double),3,fi); QueryPerformanceCounter(&q0); double y=step(r[0],r[1],r[2]); QueryPerformanceCounter(&q1);',
      '    double dt=(double)(q1.QuadPart-q0.QuadPart)/fq.QuadPart; tsum+=dt; if(dt>tmax) tmax=dt; cnt++; fwrite(&y,sizeof(double),1,fo);} }',
      '  fclose(fi); fclose(fo); printf("{\\"steps\\": %ld, \\"mean_us\\": %.4f, \\"max_us\\": %.4f}\\n", cnt, 1e6*tsum/cnt, 1e6*tmax); return 0; }']
os.makedirs(f'{EXP}/sil', exist_ok=True)
open(f'{EXP}/sil/estimator.c', 'w').write('\n'.join(c) + '\n')
exe = f'{EXP}/sil/estimator.exe'
env = dict(os.environ, PATH=os.path.dirname(GCC) + os.pathsep + os.environ['PATH'])
cp = subprocess.run([GCC, '-O2', '-std=c99', '-o', exe, f'{EXP}/sil/estimator.c', '-lm'], capture_output=True, text=True, env=env)
assert cp.returncode == 0, cp.stderr
subprocess.run([GCC, '-O2', '-std=c99', '-c', '-o', f'{EXP}/sil/estimator.o', f'{EXP}/sil/estimator.c'], check=True, env=env)
# ---- test trips, raw, in the runner's order
df = pd.read_csv(f'{SRC}/dataset.csv', usecols=['timestamp', 'segment_id', 'segment_file', 'SPEED', 'RPM', 'THROTTLE_POS', 'REAL_FUEL_USAGE_ML_MIN'])
df['timestamp'] = pd.to_datetime(df['timestamp'], format='ISO8601'); df['segment_file'] = df.segment_file.astype(str)
df.loc[df.SPEED > 200, 'SPEED'] = np.nan; df = df.sort_values(['segment_file', 'timestamp'])
CH = ['SPEED', 'RPM', 'THROTTLE_POS', 'REAL_FUEL_USAGE_ML_MIN']
df[CH] = df.groupby('segment_file')[CH].transform(lambda s: s.ffill().bfill()); df = df.dropna(subset=CH)
trips = {f: g for f, g in df.groupby('segment_file')}
with open(f'{EXP}/sil/in.bin', 'wb') as fi:
    for f in spec['test_files']:
        a = trips[f][CH[:3]].values.astype(np.float64); fi.write(np.int32(len(a)).tobytes()); fi.write(a.tobytes())
out = subprocess.run([exe, f'{EXP}/sil/in.bin', f'{EXP}/sil/out.bin'], capture_output=True, text=True, check=True).stdout
tim = json.loads(out); yc = np.fromfile(f'{EXP}/sil/out.bin', dtype=np.float64)
yp = np.concatenate([ref[f'pred__{f}'] for f in spec['test_files']]); yt = np.concatenate([trips[f][CH[3]].values for f in spec['test_files']])
d = np.abs(yc - yp); ts = []
res = dict(steps_diff_gt_1e3=float((d > 1e-3).mean()), p99_abs_diff=float(np.quantile(d, 0.99)), choice=spec['choice'], kind=kind, seed=spec['seed'], frac=spec['frac'], n_trees=len(T), n_nodes=len(nodes), test_steps=int(len(yc)),
           max_abs_diff_c_vs_python=float(np.max(np.abs(yc - yp))), mae_c=float(np.mean(np.abs(yc - yt))), mae_python=float(np.mean(np.abs(yp - yt))),
           test_MAE_runner=spec['test_MAE_python'], mean_step_us=tim['mean_us'], max_step_us=tim['max_us'],
           static_table_bytes=len(nodes) * 32, object_bytes=os.path.getsize(f'{EXP}/sil/estimator.o'),
           gcc=subprocess.run([GCC, '--version'], capture_output=True, text=True, env=env).stdout.splitlines()[0])
json.dump(res, open(f'{EXP}/sil/sil_result.json', 'w'), indent=1); print(json.dumps(res, indent=1))
