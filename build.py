#!/usr/bin/env python3
"""Generate src/info.plist and package dist/GitHub PRs.alfredworkflow.

Run: python3 build.py   (then double-click the .alfredworkflow to install or update it)
"""

import os
import plistlib
import zipfile

ROOT = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(ROOT, "src")
DIST = os.path.join(ROOT, "dist")
VERSION = "1.1.0"

# Fixed UIDs so re-importing updates the installed workflow in place.
FILTER = "6F1C2B0A-1E4D-4C3B-9A51-0F7E2D8B1A01"
OPEN_URL = "6F1C2B0A-1E4D-4C3B-9A51-0F7E2D8B1A02"
CLIPBOARD = "6F1C2B0A-1E4D-4C3B-9A51-0F7E2D8B1A03"
NOTIFY = "6F1C2B0A-1E4D-4C3B-9A51-0F7E2D8B1A04"

CMD, ALT, CTRL, SHIFT, FN = 1048576, 524288, 262144, 131072, 8388608

README = """Search GitHub pull requests with the gh CLI.

pr                 Recent PRs you wrote, are assigned to, or review.
                   PRs waiting on your review are pinned to the top.
pr 1234            PRs numbered 1234 in your configured orgs/repos
pr main#1234       That PR in a specific repo (owner/repo#1234 works too)
pr <GitHub URL>    Look up a pasted PR link
pr some words      Search PR titles

Open PRs show their review decision and CI status.

⏎ open in browser · ⌘⏎ copy URL · ⌥⏎ copy owner/repo#123
⇧⏎ copy Markdown link · ⌃⏎ copy branch name · ⌥⌘⏎ or fn⏎ open the Jira ticket
⇧ Quick Look · ⌘C copy URL · ⌘L Large Type

Requires the GitHub CLI signed in: brew install gh && gh auth login
"""


def connection(destination, modifiers=0, subtext=""):
    return {
        "destinationuid": destination,
        "modifiers": modifiers,
        "modifiersubtext": subtext,
        "vitoclose": False,
    }


def info_plist():
    objects = [
        {
            "uid": FILTER,
            "type": "alfred.workflow.input.scriptfilter",
            "version": 3,
            "config": {
                "keyword": "pr",
                "withspace": True,
                "argumenttype": 1,  # argument optional: bare `pr` lists recent PRs
                "argumenttreatemptyqueryasnil": True,
                "argumenttrimmode": 0,
                "title": "Search your GitHub pull requests",
                "subtext": "Number, repo#number, URL, or words from the title",
                "runningsubtext": "Asking GitHub…",
                "type": 0,  # /bin/bash
                "scriptargtype": 1,  # query passed as $1
                "script": '/usr/bin/python3 ghpr.py filter "$1"',
                "scriptfile": "",
                "escaping": 102,
                "queuemode": 2,  # terminate the previous run when the query changes
                "queuedelaymode": 1,  # wait until typing pauses
                "queuedelaycustom": 3,
                "queuedelayimmediatelyinitially": True,  # bare `pr` runs at once
                "alfredfiltersresults": False,
                "alfredfiltersresultsmatchmode": 0,
            },
        },
        {
            "uid": OPEN_URL,
            "type": "alfred.workflow.action.openurl",
            "version": 1,
            # The query is already a complete URL, so it must not be percent-encoded again.
            "config": {"browser": "", "spaces": "", "url": "{query}", "skipqueryencode": True, "skipvarencode": False},
        },
        {
            "uid": CLIPBOARD,
            "type": "alfred.workflow.output.clipboard",
            "version": 3,
            "config": {"clipboardtext": "{query}", "autopaste": False, "transient": False, "ignoredynamicplaceholders": False},
        },
        {
            "uid": NOTIFY,
            "type": "alfred.workflow.output.notification",
            "version": 1,
            "config": {
                "title": "GitHub PRs",
                "text": "Copied {var:copied}",
                "onlyshowifquerypopulated": True,
                "lastpathcomponent": False,
                "removeextension": False,
            },
        },
    ]
    connections = {
        FILTER: [
            connection(OPEN_URL),
            connection(CLIPBOARD, CMD, "Copy URL to clipboard"),
            connection(CLIPBOARD, ALT, "Copy owner/repo#number to clipboard"),
            connection(CLIPBOARD, SHIFT, "Copy Markdown link to clipboard"),
            connection(CLIPBOARD, CTRL, "Copy branch name to clipboard"),
            connection(OPEN_URL, CMD | ALT, "Open the Jira ticket"),
            connection(OPEN_URL, FN, "Open the Jira ticket"),
        ],
        CLIPBOARD: [connection(NOTIFY)],
    }
    uidata = {
        FILTER: {"xpos": 40, "ypos": 120},
        OPEN_URL: {"xpos": 300, "ypos": 40},
        CLIPBOARD: {"xpos": 300, "ypos": 200},
        NOTIFY: {"xpos": 500, "ypos": 200},
    }
    user_config = [
        {
            "variable": "gh_owners",
            "type": "textfield",
            "label": "Orgs / Users",
            "description": "Limit searches to repos owned by these GitHub orgs or users (comma or space separated). Leave blank to search everything you can see.",
            "config": {"default": "", "placeholder": "my-org, another-org", "required": False, "trim": True},
        },
        {
            "variable": "gh_include_personal",
            "type": "checkbox",
            "label": "Personal Repos",
            "description": "Also search repos owned by your own GitHub account. Unchecked with no orgs above, your personal repos are excluded.",
            "config": {"default": True, "text": "Include my personal repos", "required": False},
        },
        {
            "variable": "gh_repos",
            "type": "textarea",
            "label": "Limit to Repos",
            "description": "Only search these repos inside their orgs (one per line, or comma separated). Use owner/repo, or just the repo name when exactly one org is listed above. Orgs above with no repo listed here are still searched in full.",
            "config": {"default": "", "required": False, "trim": True, "verticalsize": 4},
        },
        {
            "variable": "gh_recent_state",
            "type": "popupbutton",
            "label": "Recent PRs Show",
            "description": "Which PRs appear when you type `pr` with nothing after it.",
            "config": {"default": "all", "pairs": [["Open, merged and closed", "all"], ["Open only", "open"]]},
        },
        {
            "variable": "gh_team_reviews",
            "type": "checkbox",
            "label": "Team Reviews",
            "description": "Count review requests made to a team you're on (e.g. through CODEOWNERS), not only requests made to you.",
            "config": {"default": False, "text": "Include team review requests", "required": False},
        },
        {
            "variable": "gh_pinned_reviews",
            "type": "slider",
            "label": "Pinned Review Requests",
            "description": "How many PRs waiting on your review to pin to the top of the recent list (0 turns pinning off). If more are waiting, a row opens them all on GitHub.",
            "config": {"defaultvalue": 3, "minvalue": 0, "maxvalue": 9, "markercount": 10, "showmarkers": True, "onlystoponmarkers": True},
        },
        {
            "variable": "gh_max_results",
            "type": "slider",
            "label": "Maximum Result Count",
            "description": "The maximum number of PRs to list.",
            "config": {"defaultvalue": 9, "minvalue": 3, "maxvalue": 21, "markercount": 7, "showmarkers": True, "onlystoponmarkers": True},
        },
        {
            "variable": "gh_jira_base_url",
            "type": "textfield",
            "label": "Jira URL",
            "description": "Your Jira site. ⌥⌘⏎ on a PR opens the Jira key found in its title (or else its branch name) here.",
            "config": {"default": "", "placeholder": "https://yourcompany.atlassian.net", "required": False, "trim": True},
        },
        {
            "variable": "gh_jira_projects",
            "type": "textfield",
            "label": "Jira Projects",
            "description": "Optional. Only treat keys from these projects as Jira keys (comma or space separated), so things like SHA-256 are never mistaken for one.",
            "config": {"default": "", "placeholder": "ABC, DEF", "required": False, "trim": True},
        },
        {
            "variable": "gh_path",
            "type": "textfield",
            "label": "gh Path",
            "description": "Only needed if gh isn't in /opt/homebrew/bin or /usr/local/bin.",
            "config": {"default": "", "placeholder": "/opt/homebrew/bin/gh", "required": False, "trim": True},
        },
    ]
    return {
        "bundleid": "local.alfred.github-prs",
        "name": "GitHub PRs",
        "description": "Find GitHub pull requests with the gh CLI",
        "category": "Productivity",
        "createdby": "squatto",
        "webaddress": "https://github.com/squatto/alfred-github-prs",
        "version": VERSION,
        "readme": README,
        "objects": objects,
        "connections": connections,
        "uidata": uidata,
        "userconfigurationconfig": user_config,
        "variablesdontexport": [],
        "disabled": False,
    }


def main():
    with open(os.path.join(SRC, "info.plist"), "wb") as handle:
        plistlib.dump(info_plist(), handle, sort_keys=True)
    os.makedirs(DIST, exist_ok=True)
    target = os.path.join(DIST, "GitHub PRs.alfredworkflow")
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for folder, _, files in os.walk(SRC):
            for name in sorted(files):
                if name.startswith(".") or name.endswith(".pyc"):
                    continue
                path = os.path.join(folder, name)
                archive.write(path, os.path.relpath(path, SRC))
    print("built", os.path.relpath(target, ROOT))


if __name__ == "__main__":
    main()
