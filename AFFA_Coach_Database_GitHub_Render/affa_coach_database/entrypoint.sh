#!/bin/sh
set -e

cd /app

python manage.py migrate --noinput

python manage.py createsuperuser --noinput || true

python manage.py collectstatic --noinput

PORT="${PORT:-10000}"
exec gunicorn config.wsgi:application --bind "0.0.0.0:${PORT}" --workers 2 --threads 4 --timeout 120
