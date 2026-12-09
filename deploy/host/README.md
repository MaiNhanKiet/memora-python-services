# Mini PC deploy through GitHub Actions (self-hosted runner)

Replaces deploying the Arcane project `memora-python-services` by hand. Same model as
`memora-backend` (`docs/deployment/mini-pc-deployment.md`): CI builds and publishes the image on
GitHub-hosted runners; job **Deploy Mini PC** on this repository's self-hosted runner only calls
the root-owned helper `sudo -n /opt/memora/bin/memora-python-deploy`. The runner user is not in
group `docker` and cannot change what the helper runs.

| Workflow | Push to `main` touching | Deploys |
|---|---|---|
| `personalization-worker.yml` | `services/personalization_worker/**`, `shared/**` | `memora-personalization-worker:<sha>` |
| `lightrag.yml` | `services/lightrag/**` | `memora-lightrag:<sha>` |

Manual deploy or rollback: Actions → the workflow → **Run workflow** on `main` with `tag` = a tag
already in GHCR (40-char sha of a `main` commit that built the image, or the `VERSION`).
Pull requests and `dev` never deploy.

## What the helper does

`memora-python-deploy deploy --service <personalization-worker|lightrag> --tag <tag>`:

1. Validates the service and tag, takes a lock (one deploy at a time), refuses a container with
   the same name that is not part of Compose project `memora-python-services`.
2. First run only: records the tags that run now in `/opt/memora/python-services/release.env`.
3. Logs in to GHCR with `/opt/memora/secrets/ghcr.env` (the backend's read:packages token), pulls.
4. Recreates only that container (`docker compose -p memora-python-services up -d --no-deps`),
   checks it runs the new image and becomes healthy (worker: `potrace`, `ffmpeg`, `storage` true).
5. On failure it puts the previous tag back and the job fails. Every attempt is appended to
   `/opt/memora/releases/python-services.log`.

`memora-python-deploy status` prints recorded tag, running image and health of both services.

Files on the Mini PC (root only):

```
/opt/memora/bin/memora-python-deploy        helper (from deploy/host/memora-python-deploy.sh)
/opt/memora/python-services/compose.yaml    from deploy/arcane/memora-python-services.compose.yaml
/opt/memora/python-services/.env            secrets, copied from the Arcane project (0600)
/opt/memora/python-services/release.env     PERSONALIZATION_WORKER_TAG / LIGHTRAG_TAG, written by the helper
```

Tags in `release.env` override the ones in `.env`. The project name stays `memora-python-services`,
so the running containers and the volume `memora-python-services_lightrag-data` are kept.

## One-time setup (administrator, on the Mini PC)

1. **Runner for this repository.** Personal-account runners belong to one repository, so the
   backend runner cannot take these jobs. Create an OS user without docker access, then register a
   second runner in its own folder:
   ```bash
   sudo useradd -m -s /bin/bash runner-memora-python
   sudo -iu runner-memora-python
   mkdir actions-runner && cd actions-runner
   # download + extract the Linux x64 runner shown on
   # GitHub → memora-python-services → Settings → Actions → Runners → New self-hosted runner
   ./config.sh --url https://github.com/MaiNhanKiet/memora-python-services --token <TOKEN> \
     --name optiplex-python --labels self-hosted,Linux,X64 --unattended
   exit
   cd /home/runner-memora-python/actions-runner
   sudo ./svc.sh install runner-memora-python && sudo ./svc.sh start
   ```
2. **Helper and Compose file:**
   ```bash
   git clone https://github.com/MaiNhanKiet/memora-python-services.git /tmp/mps
   sudo bash /tmp/mps/deploy/host/install-python-deploy-helper.sh
   ```
3. **Secrets:** copy the `.env` of the Arcane project to `/opt/memora/python-services/.env`, then
   `sudo chown root:root` and `sudo chmod 600` it. `/opt/memora/secrets/ghcr.env` already exists
   for the backend and is reused.
4. **sudoers:**
   ```bash
   sudo visudo -c -f /tmp/mps/deploy/host/sudoers.memora-python-deploy.example
   sudo install -m 0440 /tmp/mps/deploy/host/sudoers.memora-python-deploy.example /etc/sudoers.d/memora-python-deploy
   ```
5. **Check:** `sudo /opt/memora/bin/memora-python-deploy status`, then Actions →
   personalization-worker → Run workflow (`main`, `tag` = the sha to deploy).
6. **Arcane:** stop pressing Deploy / Redeploy on project `memora-python-services`. Its own `.env`
   still holds the old tags and would put the old image back. Viewing logs in Arcane is fine.

Run `install-python-deploy-helper.sh` again whenever `memora-python-deploy.sh` or the Compose file
changes: the helper never reads files from the runner's checkout.
