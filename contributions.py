"""Collect public contributions. Keep editorial copy separate from API metadata."""

import functools
import html
import json
import os
import re
import urllib.parse
import urllib.request

USER = "zerotohero3"
QUERY = f"is:pr is:closed is:public author:{USER} -user:{USER} -user:digitalinnovationone"
# Some repositories disable PR pages temporarily. Their default branch still
# carries the author's commits and the original PR numbers.
MIRRORS = ("ChromeDevTools/chrome-devtools-mcp",)
HIDE = set()  # "owner/repo#123"

# Reading order. Within a project, new contributions go above the existing ones.
PROJECTS = {
    "curl/curl": "curl",
    "puppeteer/puppeteer": "Puppeteer",
    "ChromeDevTools/chrome-devtools-mcp": "Chrome DevTools MCP",
    "tailwindlabs/tailwindcss": "Tailwind CSS",
    "webpack/webpack": "webpack",
    "mozilla/pdf.js": "Mozilla PDF.js",
    "modelcontextprotocol/csharp-sdk": "MCP C# SDK",
}

# A concrete example or outcome per change. Until a new PR gets a line here,
# use its original title as plain text.
NOTES = {
    "curl/curl#23684": "Fixed a Digest authentication bug where <code>Area Restrita</code> worked and <code>Área Restrita</code> failed.",
    "curl/curl#23682": "Stopped <code>--socks5 host:80</code> from silently connecting to port 1080.",
    "puppeteer/puppeteer#15830": "Added <code>Target.close()</code> to close popups and workers directly.",
    "ChromeDevTools/chrome-devtools-mcp#3357": "Kept stale requests out of the network log after a page was restored from cache.",
    "ChromeDevTools/chrome-devtools-mcp#3338": "Stopped a circular <code>Error.cause</code> from blocking the entire tool queue.",
    "tailwindlabs/tailwindcss#20658": "Kept a single color in <code>color-mix()</code> from crashing the build.",
    "webpack/webpack#23090": "Fixed production builds for cyclic re-exports between CommonJS and ES modules.",
    "mozilla/pdf.js#22417": "Aligned PostScript stacks so operators read the result instead of padding zeros.",
    "modelcontextprotocol/csharp-sdk#1917": "Restored cancellation notifications so a caller can stop a remote handler.",
}


def api(path):
    req = urllib.request.Request(f"https://api.github.com/{path}", headers={"Accept": "application/vnd.github+json"})
    if token := os.environ.get("GITHUB_TOKEN"):
        req.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(req, timeout=20) as res:
        return json.load(res)


def pages(path, *, search=False):
    sep = "&" if "?" in path else "?"
    page = 1
    while True:
        data = api(f"{path}{sep}per_page=100&page={page}")
        if search:
            if data["incomplete_results"] or data["total_count"] > 1000:
                raise RuntimeError("Incomplete GitHub search. Snapshot left untouched.")
            yield from data["items"]
            if page * 100 >= data["total_count"]:
                break
        else:
            yield from data
            if len(data) < 100:
                break
        page += 1


@functools.cache
def branch(repo):
    return urllib.parse.quote(api(f"repos/{repo}")["default_branch"], safe="")


def landed(repo, number):
    """curl applies patches itself. Only accept a closing commit by this user
    that is an ancestor of the default branch, never a bare 'closed' event."""
    closes = [e for e in pages(f"repos/{repo}/issues/{number}/events")
              if e["event"] == "closed" and e.get("commit_id")]
    if not closes:
        return None
    sha = closes[-1]["commit_id"]
    if (api(f"repos/{repo}/commits/{sha}").get("author") or {}).get("login") != USER:
        return None
    status = api(f"repos/{repo}/compare/{sha}...{branch(repo)}?per_page=1")["status"]
    if status in ("ahead", "identical"):
        return {"merged": closes[-1]["created_at"], "via": "commit", "sha": sha}


def key(pr):
    return f'{pr["repo"]}#{pr["number"]}'


def discover(previous):
    # Search indexes can lose older entries. Preserve confirmed changes and
    # fail loudly on API errors before writing anything to disk.
    found = {key(pr): pr for pr in previous}
    merged_refs = set()
    for item in pages("search/issues?q=" + urllib.parse.quote(QUERY), search=True):
        repo = item["repository_url"].split("/repos/")[1]
        pr = dict(repo=repo, number=item["number"], title=item["title"])
        ref = key(pr)
        details = item["pull_request"]
        if "merged_at" not in details:
            details = api(f"repos/{repo}/pulls/{pr['number']}")
        if merged := details["merged_at"]:
            merged_refs.add(ref)
            found[ref] = dict(pr, merged=merged, via="merge")
        elif ref not in found and (commit := landed(repo, item["number"])):
            found[ref] = {**pr, **commit}
    for repo in MIRRORS:
        for c in pages(f"repos/{repo}/commits?author={USER}"):
            commit = c["commit"]
            m = re.fullmatch(r"(.+) \(#(\d+)\)", commit["message"].splitlines()[0])
            # A PR may be indexed as closed even when the patch landed.
            if m and f"{repo}#{m[2]}" not in merged_refs:
                pr = dict(repo=repo, number=int(m[2]), title=m[1], via="commit",
                          merged=commit["committer"]["date"], sha=c["sha"])
                found[key(pr)] = pr
    return sorted(found.values(), key=lambda p: (p["merged"], key(p)), reverse=True)


def groups(prs):
    by_repo = {}
    for pr in prs:
        if key(pr) not in HIDE:
            by_repo.setdefault(pr["repo"], []).append(pr)
    # Surface new projects first. Keep the curated list in editorial order.
    new = [repo for repo in by_repo if repo not in PROJECTS]
    return {repo: by_repo[repo] for repo in [*new, *PROJECTS] if repo in by_repo}


def entry(pr):
    repo, number = pr["repo"], pr["number"]
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo) or not isinstance(number, int):
        raise ValueError("Invalid GitHub reference")
    url = f"https://github.com/{repo}/pull/{number}"
    applied = ""
    if pr["via"] == "commit":
        if not re.fullmatch("[0-9a-f]{40}", pr["sha"]):
            raise ValueError("Invalid commit SHA")
        commit = f'https://github.com/{repo}/commit/{pr["sha"]}'
        applied = f' <sup>applied&nbsp;as&nbsp;<a href="{commit}">{pr["sha"][:7]}</a></sup>'
    description = NOTES.get(key(pr), html.escape(" ".join(pr["title"].split())))
    return f'<a href="{url}">#{number}</a> {description}{applied}'


def section(grouped):
    rows = []
    for repo, prs in grouped.items():
        title = html.escape(PROJECTS.get(repo, repo))
        lines = "<br>\n".join(entry(pr) for pr in prs)
        rows.append(f"<h3>{title}</h3>\n<p>{lines}</p>")
    return "\n\n".join(rows)
