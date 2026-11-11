cd /home/errin/tolkienai
echo "=== GIT ==="
git log -1 --format='%H %s'
git status --porcelain | head -20
echo "=== PROC ==="
ps aux | grep -E 'claude' | grep -v grep || echo "no claude procs"
echo "=== RESUME REPORT ==="
ls -l docs/SLICE2-RESUME.md 2>&1
echo "=== LOGS ==="
ls -l logs/slice2-resume-run.json logs/slice2-resume-run.err 2>&1
tail -5 logs/slice2-resume-run.err 2>&1
echo "=== JSON MODEL ==="
python3 -c "
import json
try:
    d=json.load(open('logs/slice2-resume-run.json'))
    print(json.dumps(d.get('modelUsage') or d.get('model') or d, indent=0)[:800])
except Exception as e:
    print('json unreadable:', e)
" 2>&1
echo "=== LIMIT GREP ==="
grep -iE 'limit|resets|usage limit|5-hour' logs/slice2-resume-run.err logs/slice2-resume-run.json 2>/dev/null | tail -5 || echo "no limit hits"
echo "=== SLICE B ==="
ls -l docs/BUILDER-REPORT.md logs/sliceB-run.json logs/sliceB-run.err 2>&1
