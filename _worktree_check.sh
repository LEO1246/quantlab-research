set -euo pipefail
cd /d/quant-s0-dev
test "$(git branch --show-current)" = sprint0/wt-dev
test ! -e _worktree_test.txt
test ! -e /d/quant-s0-test/_worktree_dev.txt
test ! -e /d/quant/_worktree_dev.txt
test ! -e /d/quant/_worktree_test.txt
printf 'PASS worktree marker isolation\n'
cd /d/quant-s0-test
test "$(git branch --show-current)" = sprint0/wt-test
python -B _sprint0_poc.py
git add -- _worktree_test.txt
git diff --cached --check
git commit -m 'PoC: test worktree marker'
cd /d/quant-s0-dev
python -B _sprint0_poc.py
git add -- _worktree_dev.txt _worktree_check.sh
git diff --cached --check
git commit -m 'PoC: development worktree marker and verification script'
base=$(git rev-parse HEAD)
git switch -c sprint0/wt-integration
git merge --no-ff --no-commit sprint0/wt-test
test -f _worktree_dev.txt && test -f _worktree_test.txt
git diff --cached --check
python -B _sprint0_poc.py
git commit -m 'PoC: integrate the two worktrees' -m 'Evidence: both markers present, staged whitespace check passed, five assertions and both fault controls passed.'
merge=$(git rev-parse HEAD)
git revert --no-edit -m 1 "$merge"
test "$(git rev-parse HEAD^{tree})" = "$(git rev-parse "$base^{tree}")"
test ! -e _worktree_test.txt
python -B _sprint0_poc.py
printf 'PASS rollback tree equality: %s\n' "$base"
git log -3 --oneline
git -C /d/quant status --short --branch
