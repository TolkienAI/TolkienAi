cd /home/errin/tolkienai || exit 1
echo "=== PID 2243380 ==="
ps -p 2243380 -o pid,ppid,etime,cmd 2>&1
echo "=== ANY CLAUDE -p ==="
ps aux | grep -E 'claude -p|claude.*-p' | grep -v grep || echo none
echo "=== GIT LOG ==="
git log -1 --oneline 2>&1
git log --oneline -3 2>&1
echo "=== BUILDER REPORT ==="
ls -l docs/BUILDER-REPORT.md 2>&1
echo "=== SLICE B LOGS ==="
ls -l --time-style=full-iso logs/sliceB-run.json logs/sliceB-run.err 2>&1
echo "=== ERR TAIL ==="
tail -n 30 logs/sliceB-run.err 2>&1
echo "=== JSON TAIL ==="
tail -c 2000 logs/sliceB-run.json 2>&1
echo "=== LIMIT GREP ==="
grep -iE 'limit|resets|usage limit|5-hour' logs/sliceB-run.err logs/sliceB-run.json 2>&1 | tail -n 20 || echo no-limit-mentions
echo "=== SERVICE ==="
systemctl --user is-active tolkienai 2>&1
echo "=== GIT STATUS ==="
git status --short 2>&1 | head -n 30
