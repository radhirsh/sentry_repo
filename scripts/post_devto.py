"""Create or update the DEV.to submission from docs/devto-post.md via the Forem API.

New articles start as a DRAFT unless --publish is given; updates never unpublish. The article id is kept in var/devto_article.json,
so re-running updates the same draft instead of creating a new one. Needs DEVTO_API_KEY in .env.
"""
import argparse, json, os, sys, urllib.request, urllib.error
from pathlib import Path
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env")
STATE = ROOT / "var" / "devto_article.json"
RAW = "https://raw.githubusercontent.com/radhirsh/sentry_repo/main/"
TITLE = "We Climbed Everest with an Open-Weight Tax Agent, and Sentry Traced Every Step 🏔️"
TAGS = ["devchallenge", "sentrychallenge", "ai", "agents"]


def call(method, url, payload=None):
    req = urllib.request.Request(url, method=method, data=json.dumps(payload).encode() if payload else None,
                                 headers={"api-key": os.environ["DEVTO_API_KEY"], "Content-Type": "application/json",
                                          "Accept": "application/vnd.forem.api-v1+json", "User-Agent": "itr-desk-publisher"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        sys.exit(f"DEV API {e.code}: {e.read().decode(errors='replace')[:400]}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--publish", action="store_true", help="publish publicly (default: draft)")
    args = ap.parse_args()
    article = {"title": TITLE, "body_markdown": (ROOT / "docs" / "devto-post.md").read_text(encoding="utf-8"),
               "tags": TAGS, "main_image": RAW + "docs/images/cover.png",
               "description": "An open-weight AI tax agent with MCP tools, pypdf+AI document intake and evals, traced end to end with Sentry Agent Tracing."}
    if args.publish:
        article["published"] = True
    # Without --publish the field is left out: a new article starts as a draft, and an
    # already-published one stays live (sending published=false would unpublish it).
    state = json.loads(STATE.read_text()) if STATE.exists() else {}
    if state.get("id"):
        res = call("PUT", f"https://dev.to/api/articles/{state['id']}", {"article": article})
    else:
        res = call("POST", "https://dev.to/api/articles", {"article": article})
    STATE.parent.mkdir(exist_ok=True)
    STATE.write_text(json.dumps({"id": res["id"], "url": res.get("url")}))
    live = bool(res.get("published") or res.get("published_at"))  # PUT responses omit "published"
    print(f"{'PUBLISHED' if live else 'DRAFT saved'}: id={res['id']} url={res.get('url')}")


if __name__ == "__main__":
    main()
