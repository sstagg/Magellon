# Instructions for coding agents

Magellon is a cryo-EM data pipeline and web app. It runs live at
https://magellon.rcc.fsu.edu, on the server f17-krios-gpu-13.rcc.fsu.edu.

The people asking you for changes are usually scientists, not developers. Keep
your answers short and plain. Their workflow is in
`Documentation/TESTING-BRANCH.md`.

## Branches

- Work on `testing`, or on a `feat/...` branch that will be merged into
  `testing`. A push to `testing` rebuilds the test copy (http://localhost:18080)
  within about 10 minutes (up to 45 after a full rebuild).
- Never commit to, merge into or push `hpc-gpu-deployment` (the live site) or
  `main`. Moving tested code to live is a person's decision.
- Before starting a change, run `git switch testing && git pull --rebase`.
- Commit only when asked. Push only when asked. When pushing, run
  `git pull --rebase` first.
- After pushing `testing`, tell the user which commit was pushed, and that the
  test copy shows it at http://localhost:18080 (through
  `ssh -L 18080:localhost:18080 <fsu-id>@f17-krios-gpu-13.rcc.fsu.edu`).
- On the server, the rebuild log is
  `/gpfs/research/cryo_magellon/Magellon/test/state/auto-deploy.log`. It shows
  `deployed <commit>` or `DEPLOY FAILED`.

## Never touch the live site

The server runs two Magellons side by side. Live containers have no suffix,
for example `magellon-core-container` and `magellon-mysql_container`. Test
containers end in `-test`.

- Don't run `docker compose` in `Docker/`: that controls live.
- Don't run `Docker/promote.sh`.
- Don't restart, stop, exec into or remove any container whose name doesn't
  end in `-test`.
- Don't run tests inside live containers. One importer test starts a real import.
- Don't write to the live database (`magellon01` in `magellon-mysql_container`).
- Don't write to `/gpfs/research/cryo_magellon/Magellon/home`, where the live
  session data is.

On the test copy you may use:

- `Docker/test/deploy-test.sh --working-tree <services>`: deploys local changes
  without committing them.
- `Docker/test/deploy-test.sh --status`.
- Containers whose names end in `-test`.

## Rules for changes

- **Database schema:** don't add tables, columns or migrations without asking.
  Use the existing schema. The test database is a copy of live, and live has to
  run the same code.
- **Secrets:** never commit them (`Docker/.env`, tokens, passwords). Never
  print `Docker/.env`.
- **Keep the change small:** match the style of the code around it.
- **Plain words in the user interface:** write for microscopists, not
  developers.

## Layout

| Path | What | Test copy service |
|---|---|---|
| `magellon-react-app/` | React + Vite + TypeScript + MUI web app | `web` |
| `CoreService/` | FastAPI backend, Leginon/EPU importers, export, batch picking | `backend`, `import_worker` |
| `plugins/magellon_*_plugin/` | MotionCor, CTF, FFT, Topaz, template picker, stack maker… | one service per plugin |
| `magellon-sdk/` | shared code for the backend and the plugins | |
| `Docker/` | compose files; `Docker/test/` is the test copy | |

## Checks before you say a change is done

- **Web:** `cd magellon-react-app && pnpm install && pnpm type-check`.
- **Backend:** `cd CoreService && python -m pytest -q tests/<the relevant tests>`,
  run on your own computer or in a container with `--network none`, never in a
  live container.
- **On the test copy:** after the deploy, open http://localhost:18080 and use
  the feature the way a user would. Say what you checked, and what you couldn't
  check.
