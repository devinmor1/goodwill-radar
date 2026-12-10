#!/bin/sh
# Unpacks the app bundle shipped inside the compose file, installs pinned deps once (cached in a volume), then runs.
set -e
ROLE="$1"
mkdir -p /app /deps
rm -rf /app/app /app/static
base64 -d /bundle.b64 | tar -xz -C /app
cd /app
HASH=$(sha1sum requirements.txt | cut -c1-12)
if [ "$ROLE" = "web" ]; then
  if [ ! -f "/deps/.ok-$HASH" ]; then
    echo "installing dependencies ($HASH)"
    rm -rf /deps/venv && python -m venv /deps/venv
    /deps/venv/bin/pip install -q --no-cache-dir -r requirements.txt
    touch "/deps/.ok-$HASH"
  fi
  exec /deps/venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8000 --proxy-headers --forwarded-allow-ips='*'
else
  i=0
  while [ ! -f "/deps/.ok-$HASH" ]; do i=$((i+1)); [ $i -gt 120 ] && echo "deps never appeared" && exit 1; sleep 5; done
  exec /deps/venv/bin/python -m app.worker
fi
