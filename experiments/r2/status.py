"""Status of the R2 queue and of the machine, as Markdown for the 15-minute report."""
import sys; sys.stdout.reconfigure(encoding="utf-8")
import os, json, re, subprocess, time, psutil
HERE = os.path.dirname(os.path.abspath(__file__))
jobs = []
for ln in open(f'{HERE}/jobs.txt', encoding='utf-8'):
    ln = ln.strip()
    if ln and not ln.startswith('#'):
        n, k, a = [x.strip() for x in ln.split('|', 2)]; jobs.append((n, a.split()[1]))
log = open(f'{HERE}/queue.log', encoding='utf-8').read().splitlines() if os.path.exists(f'{HERE}/queue.log') else []
_st = max([i for i, l in enumerate(log) if ' start: ' in l] or [0])
while _st > 0 and ' adopt ' in log[_st - 1]: _st -= 1
log = log[_st:]
ended = {}; launched = {}
for l in log:
    m = re.match(r'(\S+ \S+) end (\S+) rc=(-?\d+) (\d+)s', l)
    if m: ended[m.group(2)] = (int(m.group(3)), int(m.group(4)))
    m = re.match(r'(\S+ \S+) (?:launch|adopt) ([^\s:]+)', l)
    if m: launched[m.group(2)] = m.group(1)
done = [n for n, _ in jobs if n in ended and ended[n][0] == 0]
failed = [n for n, _ in jobs if n in ended and ended[n][0] != 0]
running = [n for n, _ in jobs if n in launched and n not in ended]
def _complete(out):
    try: return 'runtime_s' in json.load(open(f'{out}/results.json'))['meta']
    except Exception: return False
done += [n for n, o in jobs if n not in done and n not in launched and _complete(o)]
pending = [n for n, o in jobs if n not in launched and n not in done]
def runs_in(out):
    f = f'{out}/results.json'
    try: return len(json.load(open(f))['runs'])
    except Exception: return 0
def last_line(out):
    try: return [l for l in open(f'{out}.log', encoding='utf-8').read().strip().splitlines() if l.startswith('seed ')][-1][:160]
    except Exception: return ''
cpu = psutil.cpu_percent(interval=2); mem = psutil.virtual_memory()
try:
    g = subprocess.run(['nvidia-smi', '--query-gpu=utilization.gpu,memory.used,memory.total,temperature.gpu', '--format=csv,noheader,nounits'],
                       capture_output=True, text=True, timeout=10).stdout.strip().split(', ')
    gpu = f'{g[0]}% · VRAM {int(g[1]) / 1024:.1f}/{int(g[2]) / 1024:.0f} GB · {g[3]} °C'
except Exception: gpu = 'n/a'
mine = [p for p in psutil.process_iter(['cmdline', 'memory_info']) if p.info['cmdline'] and any('run_r2' in c or 'jobqueue' in c for c in p.info['cmdline'])]
pm = sum(p.info['memory_info'].rss for p in mine) / 2 ** 30
dot = lambda v, a, b: '🟢' if v < a else ('🟡' if v < b else '🔴')
print(f"**{time.strftime('%d/%m %H:%M')}** · ✅ {len(done)} · 🔄 {len(running)} · ⏳ {len(pending)} · ❌ {len(failed)} de {len(jobs)} jobs")
for n, o in jobs:
    if n in running: print(f'RUNNING {n} runs={runs_in(o)} since={launched[n]} last="{last_line(o)}"')
for n in done[-3:]: print(f'DONE {n} ' + (f'{ended[n][1] / 3600:.1f}h' if n in ended else '(earlier session)'))
for n in failed: print(f'FAILED {n} rc={ended[n][0]}')
print('NEXT ' + ', '.join(pending[:4]))
print(f"LOAD cpu={cpu:.0f}% {dot(cpu, 50, 70)} mem={mem.percent:.0f}% ({mem.used / 2**30:.1f}/{mem.total / 2**30:.0f} GB) {dot(mem.percent, 60, 80)} gpu={gpu} jobs_rss={pm:.1f}GB nproc={len(mine)}")
