# Private State Backups

The repository excludes runtime state and credentials from Git. Use
`backup_private_state.py` to create an authenticated, encrypted snapshot of:

- `.env`
- OAuth refresh tokens
- rights, publishing, review, budget, and performance ledgers
- LangGraph checkpoint databases

The archive uses AES-256-GCM. Any modification or incorrect key causes
verification to fail.

## Create the key once

```bash
.venv/bin/python backup_private_state.py init-key
```

The default key is `runs/.secrets/private-backup.key`, with mode `0600`. Store a
second copy of this key in a password manager or another secure location. Do not
store the key beside an off-device backup.

## Create and verify a backup

```bash
.venv/bin/python backup_private_state.py create
.venv/bin/python backup_private_state.py verify runs/backups/<archive>.aapbackup
```

Backups default to `runs/backups/` and are excluded from Git. Copy the encrypted
`.aapbackup` file to a separate trusted storage location after creation.

## Inspect a recovery safely

Extraction never overwrites live state. It requires a new output directory:

```bash
.venv/bin/python backup_private_state.py extract \
  runs/backups/<archive>.aapbackup \
  --output-dir /tmp/alcaraz-state-restore
```

Stop the supervisor before manually restoring databases. Verify the extracted
manifest and replace live files deliberately rather than copying the whole
directory over a running pipeline.
