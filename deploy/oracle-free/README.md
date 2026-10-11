# Oracle Always Free deployment

This deployment keeps the TikTok-to-YouTube route running on an Oracle Ampere
VM when the laptop is off. The installer never enables or starts the cloud
service, and a publisher-host record that travels with the state stops a
restored copy from publishing beside the original.

## 1. Create the VM

In Oracle Cloud, create an Always Free Ampere A1 compute instance with Ubuntu
24.04, at least 2 OCPUs and 12 GB RAM (the existing VM has 3 and 18 GB), and a
150 GB boot volume. Add only an SSH ingress
rule, restricted to your current public IP. Do not expose Ollama or any pipeline
port to the internet.

Keep the tenancy on pay-as-you-go only if you intentionally upgrade it. Oracle
may ask for a payment card for identity verification even when the selected
resources are Always Free. Capacity can be unavailable in some regions, and an
idle free instance can be reclaimed.

## 2. Upload the code and install dependencies

Clone the repository into the VM user's home directory, then run:

```bash
cd ~/AlcarazAttackPipeline
sudo ./deploy/oracle-free/bootstrap.sh
```

The bootstrap installs Python 3.11 (from the deadsnakes PPA, because Ubuntu
24.04's own Python is 3.12 and the project is tested on 3.11; it refuses a
virtual environment that is not 3.11), Linux ARM64 Node 22, Python dependencies, FFmpeg,
Tesseract, Remotion's browser, Ollama, both required local models, and 8 GB of
swap. It does not copy secrets or start the pipeline.

## 3. Check extraction from the VM

Before moving any state, confirm TikTok and YouTube metadata extraction works
from the Oracle datacenter IP; provider anti-bot behaviour is the main unproven
risk. If TikTok refuses plain requests, install the optional impersonation
backend and opt in on the VM only:

```bash
.venv/bin/python -m pip install -r requirements-impersonation.txt
```

then set `TIKTOK_DOWNLOAD_IMPERSONATION_ENABLED=true` in the VM's `.env` (step
4). yt-dlp then sends `--impersonate chrome` for TikTok URLs only. With the
setting on and `curl_cffi` missing, preflight fails every TikTok cycle instead
of fetching without impersonation. `curl_cffi` is deliberately not in
`requirements.txt` (it is in `requirements-impersonation.txt`, or pass
`--with-impersonation` to `bootstrap.sh`); the laptop does not need it.

Run `deploy/oracle-free/verify.sh` after the bootstrap and again after the state
is restored. It is read-only, prints one pass or fail line per check and exits
non-zero on any failure. Pass a TikTok video URL as its only argument to also run
one `yt_dlp --simulate` probe, with `--impersonate chrome` when the setting is on;
without a URL it never contacts TikTok.

## 4. Move private state safely

Order matters: stop the laptop, release it, back up, restore, claim, then start
the VM. Never run the laptop and cloud publishers together.

On the laptop, stop the live service, release publishing, and create a fresh
encrypted backup. The uninstall command removes the LaunchAgent definition
after stopping it, so save the deployed command or plist first for rollback:

```bash
.venv/bin/python manage_launch_agent.py \
  --label com.alcarazattack.pipeline.tiktok-to-youtube uninstall
.venv/bin/python manage_publisher_host.py release
.venv/bin/python backup_private_state.py create --project-root "$PWD"
```

`release` rewrites `runs/publisher-host.json` as released. From then on the
laptop refuses to publish, even if its supervisor is restarted by mistake. The
backup carries that released record to the VM.

Copy the new `.aapbackup` archive and its separate backup key to the VM using
`scp`. Never place the backup key in Git. On the VM, verify and extract into a
new staging directory (the extraction command creates it):

```bash
.venv/bin/python backup_private_state.py verify /path/to/state.aapbackup \
  --key-file /path/to/backup-key
.venv/bin/python backup_private_state.py extract /path/to/state.aapbackup \
  --key-file /path/to/backup-key --output-dir ~/pipeline-restore
rsync -a --exclude manifest.json ~/pipeline-restore/ ~/AlcarazAttackPipeline/
chmod 600 ~/AlcarazAttackPipeline/.env
```

Delete the transferred key and archive from the VM after restore. Keep the
original encrypted backup and key in separate trusted locations.

Edit the restored `.env` with the keys in `oracle.env.example`. At minimum set
`SOURCE_CREATOR_TEXT_OCR_ENGINE=tesseract`: the laptop's `macos_vision` cannot
run on Linux, and the pipeline refuses to analyse sources rather than read
"no OCR text" as "no watermark".

Then claim publishing for the VM:

```bash
cd ~/AlcarazAttackPipeline
.venv/bin/python manage_publisher_host.py status
.venv/bin/python manage_publisher_host.py claim
```

`status` should show `"status": "released"` from the laptop. `claim` succeeds
directly on a released record. If it reports that another machine actively owns
the record, the laptop was not released: go back and release it. Use
`claim --force` only when the laptop is unreachable and you are certain its
supervisor is stopped.

## 5. Verify, then cut over

Install the unit. The installer refuses unless this VM is the recorded
publisher, then runs route preflight plus the watermark and queue canaries. It
writes and reloads the unit but neither enables nor starts it:

```bash
cd ~/AlcarazAttackPipeline
sudo ./deploy/oracle-free/install-service.sh
```

If verification succeeds and the laptop service is still stopped, enable and
start the cloud service:

```bash
sudo systemctl enable --now alcaraz-attack-pipeline.service
sudo systemctl --no-pager --full status alcaraz-attack-pipeline.service
sudo journalctl -u alcaraz-attack-pipeline.service -n 100 --no-pager
```

Reboot once and confirm the unit returns to `active (running)`. Keep the laptop
copy stopped.

## Publisher-host guard

Each live cycle checks `runs/publisher-host.json` in preflight, and the publish
node checks it again before any rights or provider call. Publishing is refused
when the record is missing, unreadable, released, or names another machine, or
when this machine's identity cannot be read. The identity is a digest of
`/etc/machine-id` on Linux or the IOPlatformUUID on macOS, never something
stored under `runs/`, so a restored backup cannot carry the laptop's identity.

A missing record is claimed for the current machine at supervisor start and in
live preflight. That is how an existing single-host install adopts the guard;
it is also why the record must travel in the backup (it does) and why the
installer refuses a VM that has not explicitly claimed.

`PUBLISHER_HOST_GUARD_OVERRIDE=true` lets a machine publish while the record
names another machine. It is audited as `publisher_host_guard_overridden` and
should stay off. It does not cover a missing or unreadable record.

The guard only sees state that travels with the backup. It cannot detect an
unreleased laptop that keeps its own `runs/`, so the release step is required.

## Rollback

Stop and disable the cloud unit, run `manage_publisher_host.py release` on the
VM, take a backup there, restore it on the laptop, run
`manage_publisher_host.py claim` on the laptop, then reinstall the LaunchAgent.
