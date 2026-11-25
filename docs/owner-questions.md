---
owner: roy-elia
status: active
last_updated: 2026-11-24
source_of_truth: local
tags: [owner-questions]
---
# Open owner questions

Moved verbatim from `AGENTS.md` ("Owner questions") on 2026-11-24 so the
always-loaded router stays under 150 lines. Section numbers (§) refer to the rules
in `AGENTS.md`.

1. Which host publishes today, the Mac LaunchAgents or the Oracle VM? §1 and §3
   describe the Mac; `state/alcaraz-attack-pipeline/ORACLE_MIGRATION_NOTES.md`
   records a cutover on 2026-10-14 with the keep-or-roll-back decision open.
2. `.claude/settings.json` still registers `.claude/hooks/block-main-checkout-edits.sh`
   (absolute path) for edits and Bash, while §1 (background in `docs/working-rules-reference.md`) says the rule is no longer
   enforced mechanically. Which statement is current?
3. Where do tickets and bugs live: GitHub Issues, `docs/next-steps.md`, or elsewhere?
4. Who besides the owner is an authorized Telegram reviewer, if anyone?
5. Which copy of the privacy policy and terms is the record: `docs/` here or the
   public alcaraz-attack-policies site?
