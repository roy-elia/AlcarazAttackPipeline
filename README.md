# Alcaraz Attack Pipeline

[![CI](https://github.com/roy-elia/AlcarazAttackPipeline/actions/workflows/ci.yml/badge.svg)](https://github.com/roy-elia/AlcarazAttackPipeline/actions/workflows/ci.yml)

**[▶ Try the live demo](https://roy-elia.github.io/?demo=pipeline)** (about a minute, runs in the browser, nothing is published) · [Demo walkthrough](#live-demo) · More projects: [roy-elia.github.io](https://roy-elia.github.io)

## At a glance

| | |
|---|---|
| **What it is** | An AI pipeline that edits licensed tennis clips into YouTube Shorts and TikToks, and publishes nothing until a person approves it in Telegram |
| **Why it is interesting** | The AI does the work, but safety checks decide what can go live: licence checks, approval bound to the exact video, no double posts, hard spending caps |
| **Built with** | Python, LangGraph, SQLite, FFmpeg, Ollama, Remotion (TypeScript), Telegram Bot API, YouTube Data API |
| **Quality** | 2,200+ automated tests, run in CI on every push |
| **See it** | [Live demo](https://roy-elia.github.io/?demo=pipeline) · [Screenshots](#live-demo) · [Run it locally with everything mocked](#quickstart) |

## Overview

A human-in-the-loop content pipeline that turns **licensed** short-form tennis
footage into vertical edits and publishes them to YouTube Shorts or TikTok, but
only after a person approves the exact video and metadata in Telegram.

It is a multi-stage [LangGraph](https://github.com/langchain-ai/langgraph) state
machine of ten nodes, checkpointed to SQLite so a run can pause at the approval
gate and resume hours later in a different process. Discovery, vision, text
generation and rendering all run locally (yt-dlp, FFmpeg, Ollama, Remotion), so
the default configuration spends nothing. Most of the engineering went into the
parts that make unattended automation safe: rights checks, digest-bound
approvals, exactly-once publishing, hard spend caps and hardened local storage.

> This repository holds code only. It stores no match footage: downloads and
> renders live in the gitignored `runs/` directory on the operator's machine.

## Live demo

**[Open the demo](https://roy-elia.github.io/?demo=pipeline)**. It runs in the browser and publishes nothing. A laptop shows the YouTube channel and a phone shows the Telegram chat with the pipeline's review bot. The bot's messages are copied from this repository (`services/telegram.py`, `approval_worker.py`, `graph.py`).

1. **Read the approval request** on the phone. The bot says what is ready and where it will go. The reply below it lists the exact title, caption, hashtags and privacy setting that will be posted.
2. **Tap "Approve & Publish to YouTube".** The phone shows the checks that run before anything uploads, in order: the approval is recorded, the post is reserved once in the publish ledger, and the file's SHA-256 is checked against the approved render. Then the Short appears on the laptop's channel page.
3. **Tap "Replay the review", then "Reject".** Choose a reason, such as a weak hook or a bad title, and the bot shows which step of the pipeline will redo the work. "Other" saves the feedback and publishes nothing.

<table>
  <tr>
    <td align="center" width="50%"><img src="docs/screenshots/telegram-approval.png" alt="Telegram approval request from the pipeline bot: Ready to publish for YouTube Shorts, the Approve, Reject, Revise metadata, Add feedback and Name players buttons, and a reply with the exact post details: privacy public, title, caption and hashtags" width="300"></td>
    <td align="center" width="50%"><img src="docs/screenshots/telegram-published.png" alt="After approval: status Approved (Publishing Live), a Run complete update saying Published successfully, and the demo's list of checks: approval recorded, publish claimed, SHA-256 verified, uploading to YouTube, published" width="300"></td>
  </tr>
  <tr>
    <td align="center"><b>1. The review request.</b> Nothing posts until a person approves it.</td>
    <td align="center"><b>2. After Approve.</b> Each check must pass before the upload.</td>
  </tr>
</table>

The screenshots come from the demo and leave out the video preview, so the repository holds no match footage. The "Behind the scenes" list in the second image is an explanation added by the demo; the real bot sends the two status messages above it.

## How a run flows

`build_graph` in `graph.py` wires ten nodes. Every arrow to `END` is a
fail-closed exit: a run that cannot satisfy a gate stops instead of degrading.

```mermaid
flowchart TD
    START([START]) --> preflight
    preflight -->|checks pass| scout
    preflight -->|fail| END([END])
    scout -->|candidates found| strategy
    scout -->|none| END
    strategy -->|new cut| render
    strategy -->|hook-only revision| optimize
    strategy -->|fail| END
    render -->|rendered| trend_intelligence
    render -->|source failover| strategy
    render -->|fail| END
    trend_intelligence --> optimize
    optimize --> publication_options
    publication_options -->|ready| approval
    publication_options -->|fail| END
    approval{{"approval<br/>LangGraph interrupt()<br/>waits for Telegram"}}
    approval -->|approved, digests match| publish
    approval -->|rejected with a reason| revision
    approval -->|rejected| END
    revision -->|retitle| optimize
    revision -->|re-cut or trim| render
    revision -->|new source| strategy
    revision -->|rounds exhausted| END
    publish --> END
```

| Node | What it does | Main code |
|---|---|---|
| `preflight` | Validates config, credentials, local models and the renderer before any side effect | `services/preflight.py` |
| `scout` | Discovers recent clips from approved accounts, then filters on motion, duration, OCR and local vision | `services/scraper.py`, `services/media_analysis.py` |
| `strategy` | Writes a grounded `CreativeBrief`: clip window, hook, edit plan | `agents/strategist.py` |
| `render` | Renders a 1080x1920 edit with Remotion, detecting and avoiding source creator marks | `services/renderer.py`, `watermark/` |
| `trend_intelligence` | Ranks bounded public metadata signals for the optimizer | `agents/trend_intelligence.py` |
| `optimize` | Generates title, caption and tags, then validates them against platform rules | `graph.py`, `services/youtube_metadata_rules.py` |
| `publication_options` | Resolves privacy, disclosure and per-platform post settings | `graph.py` |
| `approval` | Pauses with `interrupt()`; the approval worker sends the video to Telegram and resumes the graph | `approval_worker.py`, `services/telegram.py` |
| `revision` | Maps a rejection reason to the cheapest node that can fix it, bounded to two rounds | `services/brief_revision.py` |
| `publish` | Claims the post in a transactional ledger, uploads, and records the provider result | `services/publisher.py`, `services/publish_ledger.py` |

## Key engineering

- **Rights ledger.** `services/rights_ledger.py` stores licence grants in SQLite,
  scoped by source account, source platform, destination platform, territory and
  validity window. Live publishing is refused unless an active, complete grant
  covers the exact route. A grant whose licensor or evidence reference is still the
  legacy "fill in" sentinel counts as having no real rights evidence and is
  rejected.
- **Digest-bound approvals.** The approval interrupt carries a SHA-256 of the
  rendered file and a second SHA-256 over everything that will be posted
  (`_approval_payload_sha256` in `graph.py`): destination, metadata and post
  options. `services/telegram.py` re-hashes the video before upload, and the
  graph refuses to resume when the reviewer's answer names a different render or
  different post details. Approving one thing can never publish another.
- **Transactional publish deduplication.** `PublishLedger.claim` in
  `services/publish_ledger.py` reserves the source, destination and content
  digest in one SQLite transaction before any upload. An upload whose outcome is
  uncertain is marked for operator reconciliation instead of being retried
  blindly, so the same clip cannot post twice. `services/publisher_host.py` also
  pins publishing to a single machine when state moves between hosts.
- **Spend limits.** `services/run_budget.py` reserves daily ceilings for scraper
  spend, scraper runs and renders before each side effect. `services/api_spend.py`
  reserves the worst-case cost of every Claude API call before sending it and
  settles from actual usage, so the ledger can overstate spend but never
  understate it. Both use `BEGIN IMMEDIATE`, so concurrent workers serialise.
- **Checkpoint security.** `services/checkpoint_security.py` opens LangGraph's
  SQLite checkpointer with pickle deserialization disabled, keeps state in
  owner-only (0600) files opened without following symlinks, and validates
  ownership through file descriptors.
- **Hardened I/O.** `services/subprocess_security.py` launches FFmpeg and
  Remotion with an allowlisted environment that carries no credentials;
  `services/url_security.py` rejects non-HTTPS source URLs and any that resolve
  to non-public addresses; secrets are `SecretStr` in `config.py` and redacted
  from audit logs by `services/audit.py`.
- **Source-mark avoidance.** A per-account template detector in
  `services/renderer.py` finds a source creator's mark, and
  `services/watermark_avoidance.py` moves or trims the edit onto footage the mark
  never covered. If it cannot, the render fails closed and the source is retired.

## Tech stack

- **Python 3.11:** LangGraph with the SQLite checkpointer, Pydantic v2 and
  pydantic-settings, httpx, aiosqlite, tenacity, cryptography, yt-dlp
- **Models:** Ollama (`qwen2.5` text, `qwen2.5vl` vision) by default; optional
  Claude API through the `anthropic` SDK behind a hard spend cap
- **Media:** FFmpeg, macOS Vision or Tesseract OCR, Remotion 4 (React 19,
  TypeScript) for composition and rendering
- **Integrations:** Telegram Bot API for review, YouTube Data API and TikTok
  Content Posting API for publishing
- **Tooling:** pytest and pytest-asyncio, Ruff, GitHub Actions

## Quickstart

Requires Python 3.11 and FFmpeg. Node.js is needed only for the Remotion project.

```bash
git clone https://github.com/roy-elia/AlcarazAttackPipeline.git
cd AlcarazAttackPipeline
python3.11 -m venv .venv
.venv/bin/pip install -r requirements.txt -r requirements-dev.txt

# End-to-end run in an isolated temp directory. Every external service
# (discovery, LLM, renderer, Telegram, publishers) is mocked.
.venv/bin/python simulate_pipeline.py
```

To go further, copy `.env.example` to `.env`; its defaults keep every paid or
public side effect mocked. [`docs/go-live.md`](docs/go-live.md) walks the staged
ladder from mocks to one authorized live destination, and
[`docs/operations.md`](docs/operations.md) documents every feature, setting and
command.

## Tests

2,200+ test functions across 160 test files. [`ci.yml`](.github/workflows/ci.yml)
runs them on every push and pull request, together with `compileall`, Ruff and
the Remotion project's lint, type-check and unit tests.

```bash
MOCK_MODE=true .venv/bin/python -m pytest -q
.venv/bin/ruff check .
npm ci --prefix watermark && npm run --prefix watermark lint && npm test --prefix watermark
```

A full render integration test (900 frames) is opt-in with
`RUN_RENDER_INTEGRATION=1`.

## Responsible use

- **Licensed or permissioned footage only.** Live publishing requires
  `SOURCE_RIGHTS_CONFIRMED=true`, an explicit approved-account list and an active
  rights-ledger grant for the exact source, destination and territory.
- **A human approves every publish.** Nothing posts without a Telegram approval
  bound to the exact video and metadata. The one exception is an opt-in,
  off-by-default setting for renders where a detected mark was avoided.
- **It never removes other creators' marks.** The pipeline detects a source
  creator's watermark in order to avoid it. It never erases, inpaints, blurs or
  covers that mark; if the edit cannot avoid it, the render fails. The only mark
  it adds is the channel's own sign-off.

## Repository layout

| Path | Contents |
|---|---|
| `graph.py`, `models.py`, `config.py` | Graph definition, state and schemas, typed settings |
| `agents/` | Strategist and trend-intelligence nodes |
| `services/` | Discovery, analysis, rendering, review, publishing, ledgers, security |
| `watermark/` | Remotion project (TypeScript) for the edit and the channel sign-off |
| `*_worker.py`, `scheduler.py`, `supervisor.py` | Approval, feedback and performance workers; scheduling |
| `manage_*.py` | Operator CLIs for rights, sources, keys, budgets and deployment |
| `deploy/` | systemd and VM deployment files |
| `docs/` | Operations guide, go-live ladder, architecture reference, field notes |
| `tests/` | pytest suite |

## License

[MIT](LICENSE)
