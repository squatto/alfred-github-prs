#!/usr/bin/env python3
"""GitHub PRs for Alfred: a Script Filter backed by the `gh` CLI.

Usage (from Alfred):
    ghpr.py filter [query]   Script Filter output (JSON on stdout)
    ghpr.py refresh          Rebuild the "recent PRs" cache (run in the background)

Stdlib only, and Python 3.9 compatible, because Alfred runs /usr/bin/python3.
"""

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

SCRIPT = os.path.abspath(__file__)
WORKFLOW_DIR = os.path.dirname(SCRIPT)
CACHE_DIR = os.environ.get("alfred_workflow_cache") or os.path.expanduser(
    "~/Library/Caches/com.runningwithcrayons.Alfred/Workflow Data/local.github-prs"
)
RECENT_CACHE = os.path.join(CACHE_DIR, "recent.json")
LOGIN_CACHE = os.path.join(CACHE_DIR, "login.json")
REFRESH_LOCK = os.path.join(CACHE_DIR, "refresh.lock")
REFRESH_ERROR = os.path.join(CACHE_DIR, "refresh-error.json")

RECENT_TTL = 120  # seconds before the recent list is refreshed in the background
LOCK_TTL = 45  # seconds a refresh may run before another one is allowed
ERROR_BACKOFF = 60  # seconds to wait after a failed refresh before trying again
GH_TIMEOUT = 20  # seconds per gh call

PR_FIELDS = """
fragment P on PullRequest {
  id number title url state isDraft updatedAt headRefName
  author { login }
  repository { nameWithOwner }
}
"""
# Review decision and CI cost about 1.5s per dozen PRs, so they're fetched separately and only
# for open PRs: in the background refresh for the recent list, and for open search results.
STATUS_FIELDS = """
fragment S on PullRequest {
  id reviewDecision
  commits(last: 1) { nodes { commit { statusCheckRollup { state } } } }
}
"""
SEARCH_QUERY = PR_FIELDS + """
query($q: String!, $n: Int!) {
  search(query: $q, type: ISSUE, first: $n) { nodes { ...P } }
}
"""
STATUS_QUERY = STATUS_FIELDS + """
query($ids: [ID!]!) { nodes(ids: $ids) { ...S } }
"""
STATUS_BATCH = 30

STATE_EMOJI = {"draft": "📝 draft", "open": "🟢 open", "merged": "🟣 merged", "closed": "🔴 closed"}
REVIEW_LABEL = {
    "APPROVED": "✅ approved",
    "CHANGES_REQUESTED": "❌ changes requested",
    "REVIEW_REQUIRED": "🔍 needs review",
}
CI_LABEL = {
    "SUCCESS": "✔︎ CI passing",
    "FAILURE": "✖︎ CI failing",
    "ERROR": "✖︎ CI failing",
    "PENDING": "⏳ CI running",
    "EXPECTED": "⏳ CI running",
}
ROLE_LABEL = {
    "author": "✍️ author",
    "assignee": "📌 assignee",
    "review-requested": "👀 review requested",
    "reviewed": "✅ reviewed",
}
WAITING_LABEL = "👀 waiting on your review"
# Not followed by ".<digit>", so version numbers like ZOD-4.6.7 aren't mistaken for keys.
JIRA_KEY = re.compile(r"\b([A-Z][A-Z0-9]{1,9}-\d+)\b(?!\.\d)")
ROLE_ORDER = ["review-requested", "author", "assignee", "reviewed"]


class GhError(Exception):
    def __init__(self, title, subtitle="", arg=None, copy=None):
        super().__init__(title)
        self.title = title
        self.subtitle = subtitle
        self.arg = arg  # URL opened by ⏎
        self.copy = copy  # text copied by ⌘⏎ (defaults to arg)


# --------------------------------------------------------------------------- config


def env(name, default=""):
    value = os.environ.get(name)
    return default if value is None else value.strip()


def env_flag(name, default=False):
    value = env(name)
    if value == "":
        return default
    return value.lower() in ("1", "true", "yes", "on")


def split_list(value):
    return [part for part in re.split(r"[\s,]+", value) if part]


class Config:
    def __init__(self):
        self.owners = split_list(env("gh_owners"))
        self.include_personal = env_flag("gh_include_personal", True)
        self.recent_state = env("gh_recent_state", "all") or "all"
        self.team_reviews = env_flag("gh_team_reviews", False)
        try:
            self.max_results = max(1, int(float(env("gh_max_results", "9") or 9)))
        except ValueError:
            self.max_results = 9
        try:
            self.pinned_reviews = max(0, int(float(env("gh_pinned_reviews", "3") or 3)))
        except ValueError:
            self.pinned_reviews = 3
        self.jira_base_url = env("gh_jira_base_url").rstrip("/")
        self.jira_projects = {key.upper() for key in split_list(env("gh_jira_projects"))}
        self.repos = []
        for repo in split_list(env("gh_repos")):
            repo = repo.strip("/")
            if "/" not in repo:
                # Bare repo names are allowed when there is exactly one owner to pin them to.
                if len(self.owners) != 1:
                    continue
                repo = "%s/%s" % (self.owners[0], repo)
            self.repos.append(repo)

    def scoped(self):
        """True when searches are limited to specific orgs, users or repos."""
        return bool(self.owners or self.repos)

    def fingerprint(self):
        raw = json.dumps(
            [self.owners, self.repos, self.include_personal, self.recent_state, self.team_reviews]
        )
        return hashlib.sha1(raw.encode()).hexdigest()


# --------------------------------------------------------------------------- gh


def gh_path():
    configured = env("gh_path")
    if configured:
        return os.path.expanduser(configured)
    search_path = os.pathsep.join(
        [os.environ.get("PATH", ""), "/opt/homebrew/bin", "/usr/local/bin", "/usr/bin"]
    )
    found = shutil.which("gh", path=search_path)
    if not found:
        raise GhError(
            "GitHub CLI (gh) not found",
            "Install it with `brew install gh`, or set its path in the workflow configuration",
            "https://cli.github.com",
        )
    return found


def run_gh(args):
    """Run gh and return (stdout, stderr, returncode). Never prompts."""
    child_env = dict(os.environ)
    child_env.update({"GH_PROMPT_DISABLED": "1", "GH_NO_UPDATE_NOTIFIER": "1", "NO_COLOR": "1"})
    try:
        proc = subprocess.run(
            [gh_path()] + args,
            capture_output=True,
            text=True,
            timeout=GH_TIMEOUT,
            env=child_env,
        )
    except subprocess.TimeoutExpired:
        raise GhError("GitHub took too long to answer", "Try again in a moment")
    except OSError as error:
        raise GhError(
            "Could not run the GitHub CLI",
            "%s (check the gh path in the workflow configuration)" % error.strerror,
            "https://cli.github.com",
        )
    return proc.stdout, proc.stderr, proc.returncode


def raise_for_auth(stderr):
    lowered = stderr.lower()
    if "gh auth login" in lowered or "not logged" in lowered or "401" in lowered:
        raise GhError(
            "gh is not signed in to GitHub",
            "Run `gh auth login` in a terminal · ⌘⏎ copies the command",
            "https://cli.github.com/manual/gh_auth_login",
            "gh auth login",
        )


def graphql(query, variables):
    """Run a GraphQL query. Returns `data`, keeping partial data when some fields fail."""
    args = ["api", "graphql", "-f", "query=" + query]
    for key, value in variables.items():
        if isinstance(value, list):
            for element in value:  # gh builds a JSON array from repeated key[]=value flags
                args += ["-f", "%s[]=%s" % (key, element)]
            continue
        flag = "-F" if isinstance(value, int) else "-f"
        args += [flag, "%s=%s" % (key, value)]
    stdout, stderr, code = run_gh(args)
    try:
        payload = json.loads(stdout) if stdout.strip() else {}
    except ValueError:
        payload = {}
    data = payload.get("data")
    if data is None:
        raise_for_auth(stderr)
        message = stderr.strip().splitlines()[-1] if stderr.strip() else "exit code %d" % code
        raise GhError("GitHub request failed", message[:200])
    return data


def search_prs(query, count):
    data = graphql(SEARCH_QUERY, {"q": query, "n": count})
    return [node for node in (data.get("search") or {}).get("nodes") or [] if node]


def current_login():
    cached = read_json(LOGIN_CACHE)
    if cached.get("login") and time.time() - cached.get("at", 0) < 86400:
        return cached["login"]
    stdout, stderr, code = run_gh(["api", "user", "--jq", ".login"])
    login = stdout.strip()
    if code != 0 or not login:
        raise_for_auth(stderr)
        raise GhError("Could not read your GitHub login", (stderr.strip() or "gh api user failed")[:200])
    write_json(LOGIN_CACHE, {"login": login, "at": time.time()})
    return login


def fetch_status(prs):
    """Attach `status` ({review, ci}) to the open PRs in prs that don't have one yet."""
    pending = [pr for pr in prs if pr_state(pr) in ("open", "draft") and "status" not in pr and pr.get("id")]
    for start in range(0, len(pending), STATUS_BATCH):
        batch = pending[start : start + STATUS_BATCH]
        data = graphql(STATUS_QUERY, {"ids": [pr["id"] for pr in batch]})
        found = {node["id"]: node for node in data.get("nodes") or [] if node}
        for pr in batch:
            node = found.get(pr["id"])
            if node:
                pr["status"] = status_of(node)
    return prs


def status_of(node):
    commits = (node.get("commits") or {}).get("nodes") or []
    rollup = ((commits[0].get("commit") or {}).get("statusCheckRollup") or {}) if commits else {}
    return {"review": node.get("reviewDecision"), "ci": rollup.get("state")}


def cache_login():
    """Your login from the cache, without a network call (the recent list just used it)."""
    return read_json(LOGIN_CACHE).get("login") or read_json(RECENT_CACHE).get("login") or "@me"


def parallel(fn, items):
    """Run fn over items concurrently. GitHub runs aliased searches serially, so this is
    several times faster than putting every search into one GraphQL request."""
    if not items:
        return []
    with ThreadPoolExecutor(max_workers=min(8, len(items))) as pool:
        return list(pool.map(fn, items))


# --------------------------------------------------------------------------- scope


def scope_qualifiers(config, login):
    """Search qualifiers for the configured orgs, users and repos.

    GitHub ORs qualifiers of the same family together, so `org:A repo:A/x` matches all of A.
    A repo list therefore replaces its owner's org qualifier instead of sitting beside it.
    """
    repo_owners = {repo.split("/")[0].lower() for repo in config.repos}
    owners_lower = {owner.lower() for owner in config.owners}
    quals = ["repo:%s" % repo for repo in config.repos]
    quals += ["user:%s" % owner for owner in config.owners if owner.lower() not in repo_owners]
    me = login.lower()
    if quals:
        if config.include_personal and me not in owners_lower and me not in repo_owners:
            quals.append("user:%s" % login)
    elif not config.include_personal:
        quals.append("-user:%s" % login)
    return quals


def build_query(config, login, *terms):
    return " ".join(["is:pr"] + scope_qualifiers(config, login) + [t for t in terms if t])


# --------------------------------------------------------------------------- cache


def read_json(path):
    try:
        with open(path) as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return {}


def write_json(path, payload):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as handle:
        json.dump(payload, handle)
    os.replace(tmp, path)


def fetch_recent(config):
    login = current_login()
    review_qualifier = "review-requested" if config.team_reviews else "user-review-requested"
    state = "is:open" if config.recent_state == "open" else ""
    # (role, qualifier, state filter). Review requests are searched twice: across all states
    # for history, and open-only so an old request still waiting on you isn't pushed out of
    # the newest 30 by closed PRs (those feed the pinned "waiting on your review" rows).
    roles = [
        ("author", "author:@me", state),
        ("assignee", "assignee:@me", state),
        ("review-requested", review_qualifier + ":@me", state),
        ("review-requested", review_qualifier + ":@me", "is:open"),
        ("reviewed", "reviewed-by:@me", state),
    ]

    def run(role):
        name, qualifier, role_state = role
        return name, search_prs(build_query(config, login, qualifier, role_state, "sort:updated-desc"), 30)

    merged = {}
    for name, nodes in parallel(run, roles):
        for node in nodes:
            entry = merged.setdefault(node["url"], dict(node, roles=[]))
            if name not in entry["roles"]:
                entry["roles"].append(name)
    for entry in merged.values():
        # Each search returns only its newest 30, so derive authorship from the PR itself.
        if ((entry.get("author") or {}).get("login") or "").lower() == login.lower():
            entry["roles"] = ["author"] + [r for r in entry["roles"] if r not in ("author", "reviewed")]
    items = sorted(merged.values(), key=lambda pr: pr.get("updatedAt") or "", reverse=True)
    return login, items


def remove_quietly(path):
    try:
        os.remove(path)
    except OSError:
        pass


def refresh_recent(config, with_status=True):
    try:
        login, items = fetch_recent(config)
        if with_status:
            try:
                fetch_status(items)
            except GhError:
                pass  # status is a nice-to-have; still save the fresh list without it
        write_json(
            RECENT_CACHE,
            {"at": time.time(), "config": config.fingerprint(), "login": login, "items": items},
        )
        remove_quietly(REFRESH_ERROR)
    except GhError as error:
        # Remembered so a stale list stops respawning refreshes and can say why it is stale.
        write_json(REFRESH_ERROR, {"at": time.time(), "title": error.title, "subtitle": error.subtitle})
        raise
    finally:
        try:
            os.remove(REFRESH_LOCK)
        except OSError:
            pass


def refresh_running():
    try:
        return time.time() - os.path.getmtime(REFRESH_LOCK) < LOCK_TTL
    except OSError:
        return False


def start_background_refresh():
    if refresh_running():
        return
    os.makedirs(CACHE_DIR, exist_ok=True)
    with open(REFRESH_LOCK, "w") as handle:
        handle.write(str(os.getpid()))
    # Fully detached: new session, no inherited stdio, so Alfred is not left waiting on it.
    subprocess.Popen(
        [sys.executable, SCRIPT, "refresh"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        close_fds=True,
    )


def load_recent(config):
    """Return (items, still_refreshing, failure). Serves stale data instantly and refreshes
    behind it; `failure` describes a recent failed refresh, during which none is retried."""
    cache = read_json(RECENT_CACHE)
    if cache.get("config") != config.fingerprint() or "items" not in cache:
        # Nothing usable yet: fetch the list in the foreground, then let a background refresh
        # add CI and review status so the first `pr` isn't slowed down by it.
        refresh_recent(config, with_status=False)
        cache = read_json(RECENT_CACHE)
        start_background_refresh()
        return cache.get("items", []), True, None
    if time.time() - cache.get("at", 0) > RECENT_TTL:
        failure = read_json(REFRESH_ERROR)
        if failure and time.time() - failure.get("at", 0) < ERROR_BACKOFF:
            return cache["items"], False, failure
        start_background_refresh()
        return cache["items"], True, None
    return cache["items"], refresh_running(), None


# --------------------------------------------------------------------------- formatting


def relative_time(iso):
    if not iso:
        return ""
    try:
        then = datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return ""
    # Kept short: open PRs also show review and CI status, and Alfred cuts long subtitles.
    seconds = (datetime.now(timezone.utc) - then).total_seconds()
    if seconds < 3600:
        return "just now" if seconds < 120 else "%dm ago" % (seconds // 60)
    days = int(seconds // 86400)
    if days == 0:
        return "%dh ago" % (seconds // 3600)
    if days == 1:
        return "yesterday"
    if days < 30:
        return "%dd ago" % days
    if days < 365:
        return "%dmo ago" % (days // 30)
    return then.strftime("%b %-d, %Y")


def pr_state(pr):
    state = (pr.get("state") or "").lower()
    if state == "open" and pr.get("isDraft"):
        return "draft"
    return state if state in STATE_EMOJI else "open"


def icon_for(state):
    path = os.path.join(WORKFLOW_DIR, "icons", state + ".png")
    return {"path": path} if os.path.exists(path) else {"path": "icon.png"}


# Look-alikes of Jira keys that show up in PR titles and branches (UTF-8, SHA-256, CVE-2024-…).
NOT_JIRA = {"UTF", "SHA", "ISO", "RFC", "CVE", "GHSA", "PEP", "PSR", "TLS", "HTTP", "ES", "MD", "AES"}


def jira_key(pr, config):
    """The first Jira key in the PR title, else in its branch name (e.g. jdoe/ABC-123-fix-login).

    Branches are matched as written: uppercasing them would turn bot branches like
    dependabot/npm/zod-4.6.7 into keys. With Jira Projects set, the known project list makes
    a lowercase branch key (abc-123) safe to accept."""
    branch = pr.get("headRefName") or ""
    for text in (pr.get("title") or "", branch.upper() if config.jira_projects else branch):
        for key in JIRA_KEY.findall(text):
            project = key.split("-")[0]
            if config.jira_projects:
                if project in config.jira_projects:
                    return key
            elif project not in NOT_JIRA:
                return key
    return None


def jira_mod(pr, config):
    key = jira_key(pr, config)
    if not key:
        return {"valid": False, "subtitle": "No Jira key in the title or branch"}
    if not config.jira_base_url:
        return {"valid": False, "subtitle": "Set the Jira URL in the workflow configuration to open %s" % key}
    return {"arg": "%s/browse/%s" % (config.jira_base_url, key), "subtitle": "Open %s in Jira" % key}


def status_labels(pr, state):
    status = pr.get("status") or {}
    if state not in ("open", "draft") or not status:
        return []
    labels = []
    if state == "open" and status.get("review") in REVIEW_LABEL:
        labels.append(REVIEW_LABEL[status["review"]])
    if status.get("ci") in CI_LABEL:
        labels.append(CI_LABEL[status["ci"]])
    return labels


def waiting_on_me(pr):
    """An open, non-draft PR with a review request to you that you haven't answered yet.
    (GitHub drops the pending request once you submit a review.)"""
    roles = pr.get("roles") or []
    return pr_state(pr) == "open" and "review-requested" in roles and "author" not in roles


def pr_item(pr, config, show_roles=False):
    repo = pr["repository"]["nameWithOwner"]
    ref = "%s#%d" % (repo, pr["number"])
    url = pr["url"]
    title = pr.get("title") or ref
    author = (pr.get("author") or {}).get("login") or "ghost"
    state = pr_state(pr)
    waiting = show_roles and waiting_on_me(pr)
    parts = ["%s by 👤 %s" % (ref, author), STATE_EMOJI[state]]
    if waiting:
        parts.append(WAITING_LABEL)  # early, so Alfred's truncation of long subtitles keeps it
    parts += status_labels(pr, state)
    parts.append("🕐 " + relative_time(pr.get("updatedAt")))
    if show_roles and pr.get("roles"):
        roles = sorted(set(pr["roles"]), key=ROLE_ORDER.index)
        labels = []
        for role in roles:
            if role == "review-requested":
                if waiting:
                    continue
                if state not in ("open", "draft"):
                    # Still "requested" on a closed PR, but nothing is waiting on you.
                    labels.append("👀 reviewer")
                    continue
            labels.append(ROLE_LABEL[role])
        if labels:
            parts.append(", ".join(labels))
    markdown = "[%s: %s](%s)" % (ref, title.replace("[", "\\[").replace("]", "\\]"), url)
    branch = pr.get("headRefName") or ""
    return {
        "title": title,
        "subtitle": " · ".join(part for part in parts if part),
        "arg": url,
        "icon": icon_for(state),
        "quicklookurl": url,
        "text": {"copy": url, "largetype": "%s\n%s" % (ref, title)},
        "variables": {"pr_url": url, "pr_ref": ref, "pr_title": title, "copied": "URL"},
        "mods": {
            "cmd": {"arg": url, "subtitle": "Copy URL to clipboard", "variables": {"copied": "URL"}},
            "alt": {"arg": ref, "subtitle": "Copy “%s” to clipboard" % ref, "variables": {"copied": ref}},
            "shift": {
                "arg": markdown,
                "subtitle": "Copy Markdown link to clipboard",
                "variables": {"copied": "Markdown link"},
            },
            "ctrl": {
                "arg": branch,
                "valid": bool(branch),
                "subtitle": "Copy branch “%s” to clipboard" % branch if branch else "No branch name",
                "variables": {"copied": "branch name"},
            },
            # fn is a single-key fallback in case an Alfred version ignores combined modifiers.
            "cmd+alt": jira_mod(pr, config),
            "fn": jira_mod(pr, config),
        },
    }


def message_item(title, subtitle="", arg=None, copy=None):
    """A non-PR row (errors, empty results). ⏎ opens arg; ⌘⏎ copies `copy` (or arg)."""
    item = {"title": title, "subtitle": subtitle, "valid": arg is not None, "icon": {"path": "icon.png"}}
    if arg is not None:
        item["arg"] = arg
        copy = copy or arg
        item["mods"] = {
            "cmd": {"arg": copy, "subtitle": "Copy “%s” to clipboard" % copy, "variables": {"copied": copy}}
        }
    return item


def github_search_url(query):
    return "https://github.com/pulls?" + urllib.parse.urlencode({"q": query})


# --------------------------------------------------------------------------- modes


def dedupe(prs):
    seen = set()
    for pr in prs:
        if pr["url"] not in seen:
            seen.add(pr["url"])
            yield pr


def add_status(prs, recent, limit=5):
    """Give open search results their CI/review status: from the recent cache when it has them,
    otherwise one batched lookup for up to `limit` PRs. Status is a nice-to-have, so a failed
    lookup just leaves it out."""
    known = {pr["url"]: pr["status"] for pr in recent if "status" in pr}
    for pr in prs:
        if pr["url"] in known:
            pr["status"] = known[pr["url"]]
    missing = [pr for pr in prs if pr_state(pr) in ("open", "draft") and "status" not in pr]
    try:
        fetch_status(missing[:limit])
    except GhError:
        pass
    return prs


def mode_recent(config):
    items, refreshing, failure = load_recent(config)
    # The newest few PRs waiting on your review are pinned on top. Pinning all of them could
    # fill the list with old bot PRs, so any beyond the cap stay in date order and a summary
    # row opens the whole queue on GitHub.
    waiting = [pr for pr in items if waiting_on_me(pr)]
    cap = min(config.pinned_reviews, config.max_results)
    if len(waiting) > cap:
        cap = min(cap, config.max_results - 1)  # leave room for the summary row
    pinned = waiting[:cap]
    rest = [pr for pr in items if pr not in pinned]
    output = [pr_item(pr, config, show_roles=True) for pr in pinned]
    if len(waiting) > len(pinned) and pinned:
        review = "review-requested" if config.team_reviews else "user-review-requested"
        query = build_query(config, cache_login(), "is:open", "-is:draft", review + ":@me", "sort:updated-desc")
        output.append(
            message_item(
                # The review search returns at most 30, so a full page may mean more.
                "%s PRs are waiting on your review" % ("30+" if len(waiting) >= 30 else len(waiting)),
                "⏎ opens them all on GitHub",
                github_search_url(query),
            )
        )
    room = max(config.max_results - len(output), 0)
    output += [pr_item(pr, config, show_roles=True) for pr in rest[:room]]
    if not output:
        output = [message_item("No recent PRs found", "⏎ opens your PRs on GitHub", "https://github.com/pulls")]
    if failure:
        output.append(
            message_item(
                "Showing cached PRs: %s" % failure.get("title", "refresh failed"),
                failure.get("subtitle", ""),
            )
        )
    return output, refreshing


def resolve_repo(name, config, recent):
    """Turn `repo` or `owner/repo` into candidate nameWithOwner strings."""
    if "/" in name:
        return [name]
    lowered = name.lower()
    candidates = [repo for repo in config.repos if repo.split("/")[1].lower() == lowered]
    candidates += [
        pr["repository"]["nameWithOwner"]
        for pr in recent
        if pr["repository"]["nameWithOwner"].split("/")[1].lower() == lowered
    ]
    candidates += ["%s/%s" % (owner, name) for owner in config.owners]
    return list(dict.fromkeys(candidates))  # unique, order kept


def lookup_exact(repos, number):
    if not repos:
        return []
    fields = []
    for index, repo in enumerate(repos[:10]):
        owner, name = repo.split("/", 1)
        fields.append(
            'r%d: repository(owner: %s, name: %s) { pullRequest(number: %d) { ...P ...S } }'
            % (index, json.dumps(owner), json.dumps(name), number)
        )
    # A single PR is cheap enough to fetch its CI and review status in the same request.
    data = graphql(PR_FIELDS + STATUS_FIELDS + "query { %s }" % " ".join(fields), {})
    found = []
    for index in range(len(fields)):
        pr = ((data.get("r%d" % index) or {}).get("pullRequest")) if data else None
        if pr:
            pr["status"] = status_of(pr)
            found.append(pr)
    return found


def mode_repo_number(repo, number, config, recent):
    prs = lookup_exact(resolve_repo(repo, config, recent), number)
    if not prs:
        return [message_item("No PR %s#%d found" % (repo, number), "Check the repo name and number")]
    return [pr_item(pr, config) for pr in prs]


def mode_number(digits, config, recent):
    number = int(digits)
    login = current_login()
    # Instant matches from the recent cache: exact number first, then numbers starting with it.
    local_exact = [pr for pr in recent if pr["number"] == number]
    local_prefix = [pr for pr in recent if str(pr["number"]).startswith(digits) and pr["number"] != number]

    def run(extra):
        nodes = search_prs(build_query(config, login, extra, digits), 20)
        return [pr for pr in nodes if pr["number"] == number]

    # A bare number ranks exact PR-number matches first. PRs you're involved in go on top.
    # With no orgs or repos configured, "everyone" would be all of public GitHub, so skip it.
    searches = ["involves:@me", ""] if config.scoped() else ["involves:@me"]
    mine, everyone = (parallel(run, searches) + [[]])[:2]
    involved = sorted(mine, key=lambda pr: pr.get("updatedAt") or "", reverse=True)
    others = sorted(everyone, key=lambda pr: pr.get("updatedAt") or "", reverse=True)
    prs = list(dedupe(local_exact + involved + others + local_prefix))[: config.max_results]
    if not prs:
        query = build_query(config, login, digits)
        return [message_item("No PR #%s found" % digits, "⏎ searches GitHub instead", github_search_url(query))]
    add_status(prs, recent)
    return [pr_item(pr, config, show_roles=pr in local_exact or pr in local_prefix) for pr in prs]


def mode_text(text, config, recent):
    login = current_login()
    words = text.lower().split()

    def matches(pr):
        haystack = ("%s %s#%d" % (pr.get("title", ""), pr["repository"]["nameWithOwner"], pr["number"])).lower()
        return all(word in haystack for word in words)

    local = [pr for pr in recent if matches(pr)]
    # Unscoped title search would cover all of public GitHub; keep it to PRs you're involved in.
    involves = "" if config.scoped() else "involves:@me"
    remote = search_prs(
        build_query(config, login, involves, text, "in:title", "sort:updated-desc"), config.max_results
    )
    prs = list(dedupe(local + remote))[: config.max_results]
    if not prs:
        query = build_query(config, login, involves, text, "in:title")
        return [message_item("No PRs match “%s”" % text, "⏎ searches GitHub instead", github_search_url(query))]
    add_status(prs, recent)
    return [pr_item(pr, config, show_roles=pr in local) for pr in prs]


PR_URL = re.compile(r"github\.com/([^/\s]+/[^/\s]+)/pull/(\d+)", re.I)
REPO_REF = re.compile(r"^([\w.-]+(?:/[\w.-]+)?)\s*#\s*(\d+)$")
NUMBER = re.compile(r"^#?(\d+)$")


def script_filter(query):
    config = Config()
    query = query.strip()
    refreshing = False
    try:
        if not query:
            items, refreshing = mode_recent(config)
        else:
            cache = read_json(RECENT_CACHE)
            recent = cache.get("items", []) if cache.get("config") == config.fingerprint() else []
            url = PR_URL.search(query)
            ref = REPO_REF.match(query)
            number = NUMBER.match(query)
            if url:
                items = mode_repo_number(url.group(1), int(url.group(2)), config, recent)
            elif ref:
                items = mode_repo_number(ref.group(1), int(ref.group(2)), config, recent)
            elif number:
                items = mode_number(number.group(1), config, recent)
            else:
                items = mode_text(query, config, recent)
    except GhError as error:
        items = [message_item(error.title, error.subtitle, error.arg, error.copy)]
    output = {"items": items}
    if refreshing:
        output["rerun"] = 1  # pick up the background refresh once it lands
    return output


def main(argv):
    command = argv[1] if len(argv) > 1 else "filter"
    if command == "refresh":
        try:
            refresh_recent(Config())
        except GhError:
            pass
        return 0
    query = " ".join(argv[2:]) if len(argv) > 2 else ""
    json.dump(script_filter(query), sys.stdout, ensure_ascii=False)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
