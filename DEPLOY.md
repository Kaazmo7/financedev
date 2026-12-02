# Deploying to Fly.io

`fly.toml` is already in the repo. Edit `app` (must be globally unique on Fly) and
`primary_region` there first if you want something other than `financedev` / `ewr`. Below,
replace `financedev` with your app name.

## 1. Create the app and its volume

```bash
fly apps create financedev          # or: fly launch --no-deploy  (keep the existing fly.toml)
fly volumes create financedev_data --region ewr --size 1
```

The volume name must match `[mounts] source` in `fly.toml`, and its region must match
`primary_region`. 1 GB is plenty for a single-user SQLite file. SQLite lives on this one
volume, so run exactly one machine (`fly scale count 1` if you ever see two).

## 2. Set secrets

```bash
fly secrets set \
  DJANGO_SECRET_KEY="$(python -c 'import secrets; print(secrets.token_urlsafe(50))')" \
  DJANGO_ALLOWED_HOSTS=financedev.fly.dev \
  DJANGO_CSRF_TRUSTED_ORIGINS=https://financedev.fly.dev
```

`DJANGO_DEBUG` stays `False`: it's set in `fly.toml` `[env]` (settings default it to on when
unset, so don't remove that line). With it off, the app refuses to boot without
`DJANGO_SECRET_KEY` and turns on secure cookies, HTTPS redirect, and HSTS.

## 3. Deploy

```bash
fly deploy
```

## 4. Create a superuser

```bash
fly ssh console
cd /app && python manage.py createsuperuser
```

## Backups

Your data is the single SQLite file at `$DJANGO_DB_PATH` (`/data/db.sqlite3`) on the volume.

```bash
# Raw DB file (do it when you're not using the app, so the copy is consistent):
fly ssh sftp get /data/db.sqlite3 ./financedev-backup.sqlite3

# Or the app's JSON + CSV export, written onto the volume, then pulled down:
fly ssh console -C "python /app/manage.py export_data --out-dir /data/backups"
fly ssh sftp shell        # then: get /data/backups/<file>
```

## Why `migrate` runs in `entrypoint.sh`, not `release_command`

Fly's `release_command` runs in a temporary machine that does **not** mount volumes, so a
migrate there would hit an empty disk instead of `/data/db.sqlite3`. `entrypoint.sh` runs
`migrate` and the seed commands on every boot of the real machine, which has the volume.
Don't add a `[deploy] release_command`.
