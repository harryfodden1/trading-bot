#!/bin/sh
# Runs every check. Nothing here needs a token or touches any account.
# Usage, from the repo folder:  sh tests/run_all.sh
set -e
fail() { echo "CHECKS FAILED"; exit 1; }
python3 tests/test_paper_trades.py > /tmp/_t.txt 2>&1 || { tail -5 /tmp/_t.txt; fail; }; tail -1 /tmp/_t.txt
python3 tests/test_books.py > /tmp/_t.txt 2>&1 || { tail -5 /tmp/_t.txt; fail; }; tail -1 /tmp/_t.txt
python3 tests/test_positioning.py > /tmp/_t.txt 2>&1 || { tail -5 /tmp/_t.txt; fail; }; tail -1 /tmp/_t.txt
python3 tests/test_order_agent.py > /tmp/_t.txt 2>&1 || { tail -5 /tmp/_t.txt; fail; }; tail -1 /tmp/_t.txt
python3 tests/test_slow_books.py > /tmp/_t.txt 2>&1 || { tail -5 /tmp/_t.txt; fail; }; tail -1 /tmp/_t.txt
python3 tests/test_workflow.py > /tmp/_t.txt 2>&1 || { tail -5 /tmp/_t.txt; fail; }; tail -1 /tmp/_t.txt
python3 tests/test_no_secrets.py > /tmp/_t.txt 2>&1 || { tail -5 /tmp/_t.txt; fail; }; tail -1 /tmp/_t.txt
SITE=$(mktemp -d)/site
python3 tests/make_sample_site.py "$SITE" > /dev/null
python3 tests/page_check.py "$SITE" "$(dirname "$SITE")" | grep -E "scrollW [0-9]+ errors"
echo "Screenshots in $(dirname "$SITE")"
