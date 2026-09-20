# Oracle Always Free deployment

This deployment keeps the TikTok-to-YouTube route running on an Oracle Ampere
VM when the laptop is off. It deliberately installs the cloud service without
starting it, so two publishers cannot run at once.

## 1. Create the VM

In Oracle Cloud, create an Always Free Ampere A1 compute instance with Ubuntu
24.04, 2 OCPUs, 12 GB RAM, and a 150 GB boot volume. Add only an SSH ingress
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

The bootstrap installs Linux ARM64 Node 22, Python dependencies, FFmpeg,
Tesseract, Remotion's browser, Ollama, both required local models, and 8 GB of
swap. It does not copy secrets or start the pipeline.

## 3. Move private state safely

The final backup must be made while the laptop supervisor is stopped. This
prevents a token or ledger from changing during transfer and prevents both
machines from publishing.

On the laptop, stop the live service and create a fresh encrypted backup. The
uninstall command removes the LaunchAgent definition after stopping it, so save
the deployed command or plist first for rollback:

```bash
.venv/bin/python manage_launch_agent.py \
  --label com.alcarazattack.pipeline.tiktok-to-youtube uninstall
.venv/bin/python backup_private_state.py create --project-root "$PWD"
```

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

## 4. Verify, then cut over

Install the unit. This runs route preflight plus the watermark and queue
canaries, enables startup after reboot, and leaves the service stopped:

```bash
cd ~/AlcarazAttackPipeline
sudo ./deploy/oracle-free/install-service.sh
```

If verification succeeds and the laptop service is still stopped, start the
cloud service:

```bash
sudo systemctl start alcaraz-attack-pipeline.service
sudo systemctl --no-pager --full status alcaraz-attack-pipeline.service
sudo journalctl -u alcaraz-attack-pipeline.service -n 100 --no-pager
```

Reboot once and confirm the unit returns to `active (running)`. Keep the laptop
copy stopped. To roll back, stop and disable the cloud unit before reinstalling
the laptop LaunchAgent from the same restored state.
