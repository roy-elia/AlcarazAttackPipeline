---
owner: roy-elia
status: active
last_updated: 2026-11-30
source_of_truth: local
tags: [architecture]
---
# AlcarazAttackPipeline architecture

How the code fits together, written from a static reading of `main` on 2026-11-30. Nothing was built or run. Operational detail, measurements and history are in `docs/pipeline-reference.md`; where the two differ, check the code. Update this file in place when a component, data flow or invariant changes.

## Components
| Part | Where | Role |
|---|---|---|
| Pipeline graph | `graph.py`, `models.py`, `config.py` | State, settings, nodes and routing |
| Agents | `agents/` | Node logic |
| Services | `services/` | Providers, ledgers, checkpoints, review and publishing |
| Renderer | `watermark/` | Remotion project (Node) |
| Metadata | `metadata_engine/`, `config/sources.yaml` | Metadata engine and its source configuration |
| Workers and operator tools | `*.py` at the root | Long-running workers and command-line tools |
| Deployment | `deploy/` | VM service, timers and bootstrap scripts |
| Tests | `tests/` | pytest suite |

## Pipeline flow
`run_pipeline.py` builds the state, reserves budget, runs the graph and stops at completion or at an interrupt.

```text
preflight -> scout -> strategy -> render -> trend_intelligence -> optimize
          -> publication_options -> approval -> publish
                                    approval -> revision -> optimize | render | strategy
```

- `preflight`, `scout`, `strategy`, `render`, `publication_options`, `approval` and `revision` can each end the run.
- `strategy` can go straight to `optimize`, and a failed render can return to `strategy`.
- Revision rounds are capped.
- `retry_publish.py` runs a one-node publish graph. `simulate_pipeline.py` runs the pipeline with isolated, mocked services.

## Review and publishing
- `approval_worker.py` reads the interrupt, sends review rounds over Telegram and resumes the graph.
- With the publish queue enabled, an approval is queued and `publish_queue_worker.py` resumes it inside the posting window.

## Processes
- `supervisor.py` runs the workers (TikTok handoff, OAuth health, queue dispatch, prospects, source health, performance, competitor, scheduler, approval). Most are conditional on settings.
- `scheduler.py` starts a pipeline run only after its resource, window, cadence, cap, queue and budget gates pass. Child processes run without a shell, with an allowlisted environment that excludes Anthropic secrets.
- The feedback worker and the optional operations dashboard are long-lived sidecars. The dashboard listens on loopback only.

## State
- Settings default to files under `runs/`: ledgers, registry, budgets, API spend, caches and OAuth tokens (paths are defined in `config.py`).
- Checkpoints and several ledgers are relocated into per-category private directories (`services/checkpoint_security.py`, `services/publish_ledger.py`). Pickle fallback for checkpoints is off.
- `runs/` and `.env` resolve against the current directory (see `AGENTS.md`).

## External services
Telegram, YouTube upload and Analytics, the YouTube Data API (metadata engine), yt-dlp source discovery and downloads (`services/downloader.py`), Google Fonts at render time (`watermark/`), TikTok, Ollama, OpenAI-compatible and Anthropic language models, Apify, SociaVault and healthchecks.io. Which are active depends on `.env`; the code default for the language model provider differs from the value in `.env.example`.

## Invariants
- An approval is bound to digests of the video and the post details, and both are re-hashed before sending and publishing.
- A reviewer needs a matching chat and an allowed user ID.
- One exception to human review: opt-in auto-approval when the edit moved off a detected source watermark. It is off by default and disabled under the strict quality profile.
- Live publishing requires approval, a publisher host record (an override exists), a rights grant and attribution.
- The publish ledger claims a post before the provider is changed, and keeps source and content unique per destination.
- Live publishing refuses mock Telegram or renderer settings and requires confirmed rights and approved accounts.

## Build, test and deploy
- Python 3.11: compile check, Ruff and pytest with `MOCK_MODE=true`. Node 22 in `watermark/`: `npm ci`, lint, test. See `.github/workflows/ci.yml`; commands and local traps are in `AGENTS.md`.
- Server: an Oracle Ubuntu ARM VM, set up by the scripts in `deploy/oracle-free/`; systemd runs the supervisor and timers run backup, performance review and digest. A separate weekly timer (`deploy/metadata-engine/`, Sundays 22:00 Toronto) runs the metadata engine's collect and analyze. See `docs/decisions/2026-10-10-oracle-always-free-host.md`.
- Local macOS: `manage_launch_agent.py` installs a LaunchAgent.
- Which host publishes today is an open owner question.
