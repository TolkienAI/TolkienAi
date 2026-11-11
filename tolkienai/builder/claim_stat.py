"""Print the three numbers a builder report must state, counted the way the
chief will count them: every change in this staging folder against the base
commit, new files included, ignored files left out.

Run inside staging:  python3 <control-dir>/claim_stat.py <base-commit>
Standard library only.
"""

import os
import subprocess
import sys
import tempfile


def main(argv):
    if len(argv) != 1:
        print("usage: claim_stat.py <base-commit>")
        return 2
    base = argv[0]
    with tempfile.TemporaryDirectory() as tmp:
        env = dict(os.environ, GIT_INDEX_FILE=os.path.join(tmp, "index"))

        def git(*args):
            return subprocess.run(["git", *args], env=env, check=True, stdout=subprocess.PIPE).stdout

        git("read-tree", base)
        git("add", "-A", ".")
        files = added = removed = 0
        for line in git("diff", "--cached", "--no-renames", "--numstat", "-z", base).split(b"\0"):
            parts = line.split(b"\t", 2)
            if len(parts) == 3:
                files += 1
                added += int(parts[0]) if parts[0].isdigit() else 0
                removed += int(parts[1]) if parts[1].isdigit() else 0
    print(f"files-changed: {files}\nlines-added: {added}\nlines-removed: {removed}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
