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
/opt/memora/python-services/release.env     PERSONALIZATION_WORKER_TAG / LIGHTRAG_TAG, written by the helper
/opt/memora/secrets/python-services.env     secrets, copied from the Arcane project (root:root 0600)
```

Tags in `release.env` override the ones in `python-services.env`. The project name stays `memora-python-services`,
so the running containers and the volume `memora-python-services_lightrag-data` are kept.

## One-time setup (administrator, on the Mini PC)

1. **Runner for this repository.** Personal-account runners belong to one repository, so the
   backend runner cannot take these jobs. Same layout as the other runners on the Mini PC
   (`/opt/actions-runner/{memora-backend,memora-web,memora-portal}`, users `runner-memora-*`,
   runner 2.338.2). Unlike web/portal, this user is **not** in group `docker` (backend model):
   ```bash
   sudo useradd --system --home-dir /opt/actions-runner/memora-python --shell /bin/bash runner-memora-python
   sudo install -d -m 0755 -o runner-memora-python -g runner-memora-python /opt/actions-runner/memora-python
   cd /opt/actions-runner/memora-python
   sudo -u runner-memora-python curl -fsSLo runner.tar.gz \
     https://github.com/actions/runner/releases/download/v2.338.2/actions-runner-linux-x64-2.338.2.tar.gz
   echo "baebf204307bac6193480852732f0aba2ae97b6c5597c244f4d5558390147c40  runner.tar.gz" | sha256sum -c -
   sudo -u runner-memora-python tar xzf runner.tar.gz && sudo rm runner.tar.gz
   # token: gh api -X POST repos/MaiNhanKiet/memora-python-services/actions/runners/registration-token --jq .token
   sudo -u runner-memora-python ./config.sh --unattended \
     --url https://github.com/MaiNhanKiet/memora-python-services \
     --token <TOKEN> --name memora-python-runner --work _work
   sudo ./svc.sh install runner-memora-python && sudo ./svc.sh start
   ```
2. **Helper and Compose file:**
   ```bash
   git clone https://github.com/MaiNhanKiet/memora-python-services.git /tmp/mps
   sudo bash /tmp/mps/deploy/host/install-python-deploy-helper.sh
   ```
3. **Secrets:** like `web.env` / `portal.env`, copy the `.env` of the Arcane project to
   `/opt/memora/secrets/python-services.env` (root:root, 0600), never into the runner folder (its
   `.env` is the runner's own file and the runner user can read it). `/opt/memora/secrets/ghcr.env`
   already exists for the backend and is reused.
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
