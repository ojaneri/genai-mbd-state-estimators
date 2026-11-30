"""Job queue for the R2 runs on the desktop (RTX 3060, 16 GB RAM). Runs jobs from jobs.txt in order with
LANES parallel lanes; jobs tagged 'heavy' (BESS) never run two at a time. A job is skipped when its
results.json already holds every (seed, frac) it asks for. Log: queue.log.
jobs.txt line:  <name> | <light|heavy> | <arguments to run_r2.py>
"""
import subprocess, time, json, os, shlex, sys, atexit
HERE = os.path.dirname(os.path.abspath(__file__))
# the venv's python.exe is a launcher that spawns a second process; call the base interpreter with the venv's packages
PY = getattr(sys, '_base_executable', sys.executable)
VENV_SITE = os.path.join(sys.prefix, 'Lib', 'site-packages')
LANES = int(os.environ.get('LANES', '1'))            # one job at a time (resource cap: ~50-60 % of the machine)
THREADS = os.environ.get('THREADS', '4')             # 4 of 12 logical CPUs for numpy/torch/HGB
LOCK = f'{HERE}/jobqueue.lock'
if os.path.exists(LOCK):
    try:
        pid = int(open(LOCK).read().strip()); os.kill(pid, 0); sys.exit(f'queue already running (pid {pid})')
    except (OSError, ValueError): pass
open(LOCK, 'w').write(str(os.getpid())); atexit.register(lambda: os.path.exists(LOCK) and os.remove(LOCK))
def jobs():
    out = []
    for ln in open(f'{HERE}/jobs.txt', encoding='utf-8'):
        ln = ln.strip()
        if not ln or ln.startswith('#'): continue
        name, kind, args = [x.strip() for x in ln.split('|', 2)]; out.append((name, kind, shlex.split(args)))
    return out
def done(args):
    outdir = args[1]; f = f'{outdir}/results.json'
    if not os.path.exists(f): return False
    try: r = json.load(open(f))
    except Exception: return False
    if 'runtime_s' not in r['meta']: return False
    gs = lambda k, d: args[args.index(k) + 1] if k in args else d
    want = {(int(s), float(x)) for s in gs('--seeds', '0').split(',') for x in gs('--fracs', '0.01,0.02,0.05,0.1').split(',')}
    have = {(x['seed'], x['frac']) for x in r['runs']}
    return want <= have
def log(msg):
    with open(f'{HERE}/queue.log', 'a', encoding='utf-8') as f: f.write(time.strftime('%Y-%m-%d %H:%M:%S ') + msg + '\n')
import psutil
class _Adopted:   # a run_r2 job started by an earlier queue instance; wait for it instead of relaunching it
    def __init__(self, pid): self.p = psutil.Process(pid); self.returncode = None
    def poll(self):
        if self.p.is_running() and self.p.status() != psutil.STATUS_ZOMBIE: return None
        self.returncode = 0; return 0
def live_outdirs():
    out = {}
    for pr in psutil.process_iter(['pid', 'cmdline']):
        c = pr.info['cmdline'] or []
        if any(x.endswith('run_r2.py') for x in c):
            i = next(i for i, x in enumerate(c) if x.endswith('run_r2.py'))
            if len(c) > i + 2: out[os.path.normpath(c[i + 2])] = pr.info['pid']
    return out
running = {}; failed = False
live = live_outdirs()
for name, kind, args in jobs():
    if os.path.normpath(args[1]) in live:
        running[name] = (_Adopted(live[os.path.normpath(args[1])]), kind, time.time()); log(f'adopt {name} pid {live[os.path.normpath(args[1])]}')
def fresh_pending():   # re-read jobs.txt, so that jobs can be added while the queue runs
    return [j for j in jobs() if j[0] not in running and not done(j[2]) and os.path.normpath(j[2][1]) not in live_outdirs()]
pending = fresh_pending()
log(f'start: {len(pending)} pending, lanes {LANES}')
while (pending or running) and not failed:
    for n, (p, kind, t0) in list(running.items()):
        if p.poll() is not None:
            log(f'end {n} rc={p.returncode} {time.time() - t0:.0f}s'); del running[n]
            if p.returncode != 0:   # never relaunch in a loop: a failed job stops the queue for inspection
                log('stopping queue after a failed job'); pending.clear(); failed = True
    if not failed and len(running) < LANES: pending = fresh_pending()
    heavy_on = any(k == 'heavy' for _, k, _ in running.values())
    while len(running) < LANES and pending:
        low_mem = psutil.virtual_memory().available < float(os.environ.get('HEAVY_FREE_GB', '4.5')) * 2 ** 30
        idx = next((i for i, j in enumerate(pending) if not (j[1] == 'heavy' and (heavy_on or low_mem))), None)
        if idx is None and low_mem and not running and not getattr(sys, '_lowmem_logged', False):
            log('waiting: heavy job needs free RAM'); sys._lowmem_logged = True
        if idx is None: break
        name, kind, args = pending.pop(idx); sys._lowmem_logged = False
        if done(args): continue
        os.makedirs(args[1], exist_ok=True)
        lf = open(f'{args[1]}.log', 'a', encoding='utf-8')
        env = dict(os.environ, OMP_NUM_THREADS=THREADS, MKL_NUM_THREADS=THREADS, OPENBLAS_NUM_THREADS=THREADS,
                   PYTHONPATH=VENV_SITE + os.pathsep + os.environ.get('PYTHONPATH', ''))
        p = subprocess.Popen([PY, '-u', f'{HERE}/run_r2.py'] + args, stdout=lf, stderr=subprocess.STDOUT, cwd=HERE, env=env,
                             creationflags=getattr(subprocess, 'BELOW_NORMAL_PRIORITY_CLASS', 0))
        running[name] = (p, kind, time.time()); log(f'launch {name}: {" ".join(args)}')
        heavy_on = heavy_on or kind == 'heavy'
    time.sleep(20)
log('queue empty')
