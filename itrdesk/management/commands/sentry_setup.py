"""Create (or reuse) the Sentry project through the Sentry API and write its DSN into .env.

    python manage.py sentry_setup                       # one org/team: picks them automatically
    python manage.py sentry_setup --org my-org --team my-team --project itr-desk
    python manage.py sentry_setup --test                # also send a test event

Needs SENTRY_AUTH_TOKEN in .env: a User Auth Token from sentry.io -> Settings -> Account -> API ->
User Auth Tokens, with scopes org:read, team:read, project:read, project:write.
The token is only read from .env; it is never printed or written anywhere else.
"""

import json
import os
import re
import urllib.error
import urllib.request
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

API = "https://sentry.io/api/0"


class Command(BaseCommand):
    help = "Create the Sentry project via the API and write SENTRY_DSN / SENTRY_ORG_SLUG into .env."

    def add_arguments(self, parser):
        parser.add_argument("--org", help="Organization slug (default: your only org).")
        parser.add_argument("--team", help="Team slug (default: the org's first team).")
        parser.add_argument("--project", default="itr-desk", help="Project slug (default: itr-desk).")
        parser.add_argument("--test", action="store_true", help="Send a test event after setup.")

    def _call(self, method, url, body=None):
        req = urllib.request.Request(url, method=method, headers={
            "Authorization": f"Bearer {self.token}", "Content-Type": "application/json",
            "User-Agent": "itr-desk-setup"}, data=json.dumps(body).encode() if body is not None else None)
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, json.loads(r.read() or b"null")
        except urllib.error.HTTPError as e:
            detail = e.read().decode(errors="replace")[:300]
            return e.code, {"detail": detail}

    def handle(self, *args, org=None, team=None, project="itr-desk", test=False, **opts):
        self.token = (os.environ.get("SENTRY_AUTH_TOKEN") or os.environ.get("SENTRY_TOKEN") or "").strip()
        if not self.token:
            raise CommandError("Add SENTRY_AUTH_TOKEN to .env (sentry.io -> Settings -> Account -> API -> "
                               "User Auth Tokens; scopes org:read, team:read, project:read, project:write).")

        status, orgs = self._call("GET", f"{API}/organizations/?member=1")
        if status != 200:
            raise CommandError(f"Listing organizations failed ({status}): {orgs.get('detail', orgs)}")
        if org:
            chosen = next((o for o in orgs if o["slug"] == org), None)
            if not chosen:
                raise CommandError(f"Org '{org}' not found. Yours: {', '.join(o['slug'] for o in orgs)}")
        elif len(orgs) == 1:
            chosen = orgs[0]
        else:
            raise CommandError(f"Several orgs; pass --org. Yours: {', '.join(o['slug'] for o in orgs) or 'none'}")
        org = chosen["slug"]
        # EU / other-region orgs must be called on their region host (e.g. https://de.sentry.io).
        base = (chosen.get("links") or {}).get("regionUrl", "https://sentry.io").rstrip("/") + "/api/0"
        self.stdout.write(f"org: {org}  ({base})")

        status, existing = self._call("GET", f"{base}/projects/{org}/{project}/")
        if status == 200:
            self.stdout.write(f"project: {project} already exists, reusing it")
        else:
            status, teams = self._call("GET", f"{base}/organizations/{org}/teams/")
            if status != 200:
                raise CommandError(f"Listing teams failed ({status}): {teams.get('detail', teams)}")
            if team is None:
                if not teams:
                    raise CommandError("This org has no teams; create one in Sentry or pass --team.")
                team = teams[0]["slug"]
            status, created = self._call("POST", f"{base}/teams/{org}/{team}/projects/",
                                         {"name": "ITR Desk", "slug": project, "platform": "python-django"})
            if status not in (200, 201):
                raise CommandError(f"Creating the project failed ({status}): {created.get('detail', created)}")
            project = created["slug"]
            self.stdout.write(self.style.SUCCESS(f"project: created {project} (team {team}, platform python-django)"))

        status, keys = self._call("GET", f"{base}/projects/{org}/{project}/keys/")
        if status != 200 or not keys:
            raise CommandError(f"Reading the project's client keys failed ({status}).")
        dsn = keys[0]["dsn"]["public"]

        env = Path(settings.BASE_DIR) / ".env"
        text = env.read_text(encoding="utf-8") if env.exists() else ""
        for key, value in (("SENTRY_DSN", dsn), ("SENTRY_ORG_SLUG", org)):
            line = f"{key}={value}"
            if re.search(rf"(?m)^{key}=.*$", text):
                text = re.sub(rf"(?m)^{key}=.*$", lambda _: line, text)
            else:
                text = text.rstrip("\n") + ("\n" if text else "") + line + "\n"
        env.write_text(text, encoding="utf-8")
        self.stdout.write(self.style.SUCCESS(
            f"wrote SENTRY_DSN ({dsn.split('@')[0][:14]}…@{dsn.split('@')[-1]}) and SENTRY_ORG_SLUG={org} to .env"))

        if test:
            import sentry_sdk
            sentry_sdk.init(dsn=dsn, traces_sample_rate=1.0)
            with sentry_sdk.start_span(name="sentry_setup test", attributes={"sentry.op": "test"}):
                event_id = sentry_sdk.capture_message("ITR Desk: Sentry setup test event", level="info")
            sentry_sdk.flush(timeout=10)
            self.stdout.write(f"sent test event {event_id}; check Issues in project {project}")
        self.stdout.write("Restart runserver so Django picks up the new DSN.")
