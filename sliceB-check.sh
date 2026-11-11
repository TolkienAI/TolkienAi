echo "=== PID 2243380 ==="
ps -p 2243380 -o pid,ppid,etime,cmd 2>&1
echo "=== ALL CLAUDE/NODE ==="
ps aux | grep -iE 'claude|node' | grep -v grep || echo none
echo "=== SLICE B LOGS ==="
ls -l --time-style=full-iso logs/sliceB-run.json logs/sliceB-run.err
stat -c '%y %s %n' logs/sliceB-run.json logs/sliceB-run.err
echo "=== TOKIENAI SERVICE ==="
systemctl --user is-active tolkienai 2>&1
echo "=== RECENT CLAUDE HISTORY ==="
ps aux | head -30
