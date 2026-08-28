#!/bin/sh
set -e

if [ -n "$DJANGO_DB_PATH" ]; then
  mkdir -p "$(dirname "$DJANGO_DB_PATH")"
fi

python manage.py migrate --noinput
python manage.py seed_categories
python manage.py seed_contribution_limits

# Optional: auto-create a superuser on first boot if these env vars are set.
if [ -n "$DJANGO_SUPERUSER_USERNAME" ] && [ -n "$DJANGO_SUPERUSER_PASSWORD" ]; then
  python manage.py createsuperuser --noinput || true
fi

exec gunicorn financedev.wsgi:application --bind 0.0.0.0:8000 --workers 2
