# Project guidance

This repository prioritizes truthful market-data behavior over optimistic fallbacks.

- Never replace a failed or unconfigured real provider with mock data without making the mode change explicit to the user.
- Keep credentials in environment variables or `backend/.env`; never commit values, runtime databases, logs, screenshots, or captured provider responses.
- Preserve UTC storage, explicit source attribution, and the existing REST/WebSocket contracts unless a change is documented and tested.
- Do not invent timestamps, prices, event causes, or missing financial fields.
- Keep provider-specific failures isolated so that one unavailable external service does not make the whole local application unusable.
- Update `README.md` when setup, configuration, ports, providers, or user-visible behavior changes.

Before handing off a change, run the relevant checks:

```powershell
Push-Location backend
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m pip check
Pop-Location

npm.cmd run lint --prefix frontend
frontend\node_modules\.bin\tsc.cmd --noEmit -p frontend\tsconfig.json
npm.cmd run build --prefix frontend
node scripts\workspace-state.test.mjs
```
