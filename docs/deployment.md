# Holm VPS deployment

Holm deployment is deliberately gated and isolated from all other projects.

## Isolation

- Application directory: `$HOME/Holm`
- Docker Compose project: `holm`
- Container: `holm-market-analyst`
- No host ports are published.
- No Atlas containers, directories, networks or volumes are referenced.
- The archive excludes `.env`; the server's secrets file is never overwritten by deployment.
- The container runs non-root, read-only filesystem, dropped Linux capabilities and a temporary filesystem for runtime cache.

## One-time server configuration

For a new server installation, after the first deployment workflow transfers the source, connect to the VPS and run:

```bash
bash ~/Holm/scripts/setup-vps-env.sh
```

The script prompts for the Telegram bot token and allowed chat IDs without echoing the token. Twelve Data and Finnhub keys are optional. It writes `~/Holm/.env` with mode 0600. Do not place Binance trading keys in this file.

## One-command Termux setup

For a new repository/server setup, run the helper from Termux:

```bash
curl -fsSL https://raw.githubusercontent.com/mafinom88-glitch/Holm/main/scripts/configure-github-deploy-termux.sh | bash
```

It verifies that GitHub CLI is authenticated as the Holm repository owner, uses an already trusted VPS host key, prompts for the VPS host/user, creates the server-side `.env`, installs a dedicated SSH deploy key, checks non-interactive Docker access, stores the Holm-only GitHub secrets, enables the deployment gate and starts the first deployment. It never prints the private key or provider tokens. If no trusted host key is already stored in Termux, it stops and asks you to verify/connect to the VPS first. Do not rerun this bootstrap on an already configured server unless intentionally reconfiguring deployment access.

## GitHub Actions gate

The repository `mafinom88-glitch/Holm` uses these secrets:

- `HOLM_VPS_HOST`: VPS host or IP
- `HOLM_VPS_USER`: SSH account (for example, a non-root deploy user)
- `HOLM_VPS_SSH_KEY`: dedicated private SSH key authorized for that user
- `HOLM_VPS_KNOWN_HOSTS`: verified host-key line(s), not an unchecked fingerprint guess

Repository variable `HOLM_DEPLOY_ENABLED=true` enables deployment. It must be enabled only after SSH access and `~/Holm/.env` are ready. **For the current Holm deployment, this gate is already enabled and the VPS deployment has been verified.**

The deployment workflow runs only after the `Holm CI` workflow succeeds on `main`, and only while the gate variable is exactly `true`. It can also be started manually from GitHub Actions after setup.

## Server operations

```bash
cd ~/Holm
docker compose -p holm ps
docker compose -p holm logs --tail=100
docker compose -p holm restart
docker compose -p holm stop
docker compose -p holm start
```

To remove only Holm's container/network:

```bash
cd ~/Holm
docker compose -p holm down
```

Do not use broad Docker cleanup commands. The Compose project name scopes Holm operations.

## Rollback

Before replacing the image, deployment tags the previous image as `holm-market-analyst:rollback`. If the new container does not become healthy, the workflow restores that image and recreates only the Holm service.

## Data-provider caveats

Twelve Data supplies aggregated market candles; it is not the user's MT5 broker quote feed. Finnhub news is optional and is filtered to the last 60 minutes. Without provider keys, those features remain inactive and Holm reports that data is unavailable.
