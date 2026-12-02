# GitHub PRs for Alfred

An [Alfred](https://www.alfredapp.com/) workflow for finding GitHub pull requests, in the spirit of [Jira for Alfred](https://github.com/caleb531/jira-for-alfred). Type `pr` to see the PRs you're working on, or look one up by number, `repo#number`, link, or title.

Everything goes through the [GitHub CLI](https://cli.github.com/), so there's no token to paste: if `gh auth status` works in your terminal, this works.

## Features

- **Your recent PRs** with nothing typed: PRs you wrote, are assigned to, were asked to review, or reviewed, newest first.
- **Review requests pinned on top**: the newest PRs waiting on your review come first, followed by a row that opens your whole review queue on GitHub.
- **Status at a glance**: open PRs show their review decision (✅ approved, ❌ changes requested, 🔍 needs review) and CI result (✔︎ passing, ✖︎ failing, ⏳ running).
- **Lookups** by number, `repo#number`, `owner/repo#number`, a pasted PR link, or words from the title.
- **Scoped to the orgs and repos you care about**, so a search in a large org doesn't drown you in other teams' PRs.
- **Jira shortcut**: open the Jira ticket named in a PR's title or branch.
- **Fast**: the recent list is cached and refreshed in the background, so `pr` shows up instantly after the first run.

## Requirements

- macOS with [Alfred](https://www.alfredapp.com/) 5 or later and the [Powerpack](https://www.alfredapp.com/powerpack/)
- The GitHub CLI, signed in:

  ```bash
  brew install gh
  gh auth login
  ```

- Apple's `/usr/bin/python3` (it comes with the Xcode Command Line Tools: `xcode-select --install`). The workflow uses only the standard library.

## Install

Download `GitHub-PRs.alfredworkflow` from the [latest release](https://github.com/squatto/alfred-github-prs/releases/latest) and double-click it. Alfred asks you to import the workflow and then shows its configuration sheet. To update, install a newer release the same way; your settings are kept.

To build it from source instead:

```bash
git clone https://github.com/squatto/alfred-github-prs.git
cd alfred-github-prs
python3 build.py
open "dist/GitHub PRs.alfredworkflow"
```

## Use

| Type | Shows |
|---|---|
| `pr` | Your recent PRs, tagged ✍️ author, 📌 assignee, 👀 review requested or ✅ reviewed. PRs waiting on your review are pinned on top |
| `pr 1234` or `pr #1234` | PRs numbered 1234 in your configured orgs and repos, PRs you're involved in first |
| `pr api#1234` or `pr my-org/api#1234` | That exact PR |
| `pr https://github.com/…/pull/1234` | The PR at a pasted link |
| `pr fix login` | PRs with those words in the title |

| Key | Action |
|---|---|
| ⏎ | Open the PR in your browser |
| ⌘⏎ | Copy the URL |
| ⌥⏎ | Copy `owner/repo#123` |
| ⇧⏎ | Copy a Markdown link |
| ⌃⏎ | Copy the branch name |
| ⌥⌘⏎ or fn⏎ | Open the Jira ticket named in the title (or else the branch) |
| ⇧ (tap) or ⌘Y | Quick Look |
| ⌘C / ⌘L | Copy the URL / show it in Large Type |

## Configure

In Alfred → Workflows → GitHub PRs → **Configure Workflow…**:

| Setting | What it does |
|---|---|
| **Orgs / Users** | Limit searches to repos owned by these orgs or users. Blank searches everything you can see |
| **Personal Repos** | Include repos owned by your own account |
| **Limit to Repos** | Only search these repos (`owner/repo`, or just `repo` when one org is listed). A repo list *replaces* the full search of its org, because GitHub ORs `org:` and `repo:` qualifiers together. Orgs with no repo listed are still searched in full |
| **Recent PRs Show** | Open, merged and closed PRs, or open only |
| **Team Reviews** | Also count review requests sent to your teams (e.g. through CODEOWNERS) |
| **Pinned Review Requests** | How many waiting reviews to pin to the top (0 turns pinning off) |
| **Maximum Result Count** | How many PRs to list |
| **Jira URL** | Your Jira site, e.g. `https://yourcompany.atlassian.net`, for ⌥⌘⏎ |
| **Jira Projects** | Optional. Only treat keys from these projects as Jira keys, so things like `SHA-256` are never mistaken for one |
| **gh Path** | Only needed if `gh` isn't in `/opt/homebrew/bin` or `/usr/local/bin` |

## How it stays fast

GitHub runs aliased GraphQL searches one after another, so the recent list runs its searches as parallel `gh` calls instead (about 2 seconds in all). Review and CI status is fetched only for open PRs, in a background refresh, so it never slows down `pr`. The list is cached for 2 minutes. After that, Alfred shows the cached list at once while a detached process refreshes it, and the Script Filter's `rerun` picks up the new data. If a refresh fails, the cached list stays up with a row explaining why, and retries back off for a minute.

## Develop

```bash
python3 make_icons.py   # regenerate src/icon.png and src/icons/*.png
python3 build.py        # write src/info.plist and dist/GitHub PRs.alfredworkflow
bash test.sh "1234" gh_owners=my-org gh_repos="api web"   # run the filter the way Alfred does
```

`test.sh` runs the Script Filter with a minimal environment and Apple's Python, passes settings as environment variables (the same names Alfred uses), and prints the timing and the items it returns.

`src/info.plist` is generated by `build.py`; edit `build.py` rather than the plist.

## License

[MIT](LICENSE)
