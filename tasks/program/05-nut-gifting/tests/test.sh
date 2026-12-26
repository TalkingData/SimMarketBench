#!/bin/bash
set -euo pipefail
chmod 0700 /tests
cd /opt/marketing-task
exec /usr/bin/env -i PATH=/usr/local/bin:/usr/bin:/bin LANG=C.UTF-8 OPENBLAS_NUM_THREADS=1 \
    /usr/local/bin/python3 -I /tests/verify.py
