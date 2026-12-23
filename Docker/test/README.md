# Magellon test copy

A second Magellon on the same server and the same GPUs, for trying new
features before they reach the live site. It shows the live sessions, but
nothing you do in it changes live data.

## For testers: open the test copy

1. On your own computer, open a terminal and run (keep it open while testing):

   ```
   ssh -L 18080:localhost:18080 <your-fsu-id>@f17-krios-gpu-13.rcc.fsu.edu
   ```

   Windows: the same command works in PowerShell. With PuTTY, add the tunnel under
   Connection → SSH → Tunnels: source port `18080`, destination `localhost:18080`.

2. In your browser go to **http://localhost:18080** and sign in with your usual
   Magellon account.

3. You'll see **TEST COPY** next to the Magellon name at the top. If it isn't
   there, you're on the live site.

Then tell us what works and what doesn't. When you're happy, say
"push it" and we'll move that version to the live site.

### What is safe to do here

| You can | What happens |
|---|---|
| Open any session from the live site | You see it as of the last database copy |
| Pick particles, run Topaz / Template Picker, delete picks | Saved only in the test copy |
| Import a new session | Goes into the test folder, not the live one |
| Change files of an existing live session | Not possible: those folders are read-only here |

The test copy's database is refreshed from live on request; anything done in
the test copy is replaced when that happens.

### GPUs: live always comes first

The test copy uses **one GPU (GPU 3)** and only while the live site doesn't
need it. Every minute `gpu-guard.sh` checks the live site: when live has
MotionCor work waiting or running, or an import running, the test copy's GPU
worker is stopped. A test job it was running goes back to the queue. Three
idle minutes later it starts again. So a test may wait during a big live
import, but it never slows one down. Every test container also has CPU and
memory caps.

To test the pipeline (import, MotionCor, CTF) you don't need a whole session:
start an import, look at the first few minutes of results, then press
**Stop**. That removes everything the import made.

## For developers

Step-by-step guide, including working with Claude Code or Codex:
[Documentation/TESTING-BRANCH.md](../../Documentation/TESTING-BRANCH.md).

Two branches: `testing` (this test copy) and `hpc-gpu-deployment` (the live
site, updated by Puneeth once a change works here). The `promote.sh` release
flow below expects `main`; it isn't in use yet.

```
git switch testing && git pull --rebase     # start from the latest
# …edit, commit…
git pull --rebase && git push               # within 5 min the test copy runs it
```

The server checks `testing` on GitHub every 5 minutes and rebuilds the test
copy when there's a new commit (log: `/gpfs/research/cryo_magellon/Magellon/test/state/auto-deploy.log`).
For big or risky work use your own branch (`feat/…`) and merge it into
`testing` when it's ready.

| Task | Command |
|---|---|
| Try uncommitted changes on the test copy now | `Docker/test/deploy-test.sh --working-tree [services…]` |
| Deploy `testing` now (without waiting) | `Docker/test/deploy-test.sh` |
| Fresh copy of the live database | `Docker/test/refresh-test-db.sh` |
| Show / stop the test copy | `Docker/test/deploy-test.sh --status` / `--down` |
| Turn automatic updates on / off | `Docker/test/auto-deploy-test.sh --install` / `--uninstall` |
| GPU guard: state / on / off | `Docker/test/gpu-guard.sh --status` / `--install` / `--uninstall` |

A `--working-tree` deploy stays until the next commit is pushed to `testing`.

### Working from your own computer (no GPU needed)

The GPU work always runs on the server. On your laptop:

- **Web app changes, seen instantly:** run the app locally against the test
  copy's backend:

  ```
  ssh -L 18000:localhost:18000 <you>@f17-krios-gpu-13.rcc.fsu.edu
  cd magellon-react-app && pnpm install
  MAGELLON_API_TARGET=http://localhost:18000 pnpm dev      # open http://localhost:8080
  ```

  Picking, Topaz, statistics… all work: the server does the computing.
- **Backend or plugin changes:** commit and push to `testing`, or ask someone
  on the server to run `Docker/test/deploy-test.sh --working-tree backend`.

### Releasing to the live site

When the testers approve what's on the test copy:

```
git switch main && git pull
git merge testing                    # main now has exactly the tested code
git tag v2026.12.05 && git push && git push --tags
Docker/promote.sh v2026.12.05        # live now runs the exact images the test copy ran
```

| | |
|---|---|
| What's live, history | `Docker/promote.sh --status` |
| Undo the last release | `Docker/promote.sh --rollback` |
| See what would happen | add `--dry-run` |

`promote.sh` refuses a commit that isn't on `main`, code the test copy never
built (it matches builds by code content, so the merge commit counts as long as
`main` holds exactly the tested code), and (unless `--force`) while an import is
running. If `main` had other changes, merge `main` into `testing` first so the
combined code is built and tested.
Nothing is rebuilt: the live containers switch to the images labelled with
that commit. Releases are logged in `/gpfs/research/cryo_magellon/Magellon/releases.log`.

Urgent live fix: commit it on `main`, build that on the test copy with
`MAGELLON_TEST_BRANCH=main Docker/test/deploy-test.sh`, check it, promote, then
`git switch testing && git merge main` so `testing` keeps the fix.

### What keeps the test copy apart from live

See `docker-compose.test.yml`:

- containers end in `-test`; images are tagged `:test` (and `:<commit>`), so live images are never rebuilt
- its own MySQL (copy of live), RabbitMQ, NATS and Dragonfly, on its own network
  (172.16.239.0/24): test services can't reach live ones
- writes go to `/gpfs/research/cryo_magellon/Magellon/test/{home,jobs}`;
  live session folders appear read-only via `/magellon-live`
- no Docker socket, no Caddy; only `127.0.0.1:18080` (web) and `127.0.0.1:18000` (API)
- after each database copy, imports that were waiting or running on live are
  marked cancelled so the test copy never runs them

Automatic checks on GitHub (`.github/workflows/`): web type check + build on
every push to `testing`/`main`, plus the existing Python lint and quality checks.
