# OpenCode IP Rotator — Local Setup (native, no Docker)

Working install on this machine. Docker is not installed here, so the repo runs
natively with a project venv and the host's `warp-cli`.

Repo: `~/orca/opencode-ip-rotator`
Python: project venv at `.venv` (Python 3.14)

## 1. Prerequisites

```bash
sudo pacman -S cloudflare-warp        # provides warp-cli + warp-svc (already installed)
```

Python deps are isolated in `.venv`:

```bash
cd ~/orca/opencode-ip-rotator
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/pip install pytest httpx    # test client needs httpx
```

## 2. Configure WARP as a local SOCKS5 egress

`services/proxy_pool.py` auto-detects `127.0.0.1:40000`, so WARP must listen there
in proxy mode. This does **not** need sudo on this host:

```bash
warp-cli --accept-tos registration new     # only when registration is missing
warp-cli --accept-tos proxy port 40000
warp-cli --accept-tos mode proxy
warp-cli --accept-tos connect
warp-cli --accept-tos status               # expect: Connected / Network: healthy
curl -s -x socks5h://127.0.0.1:40000 https://api.ipify.org?format=json
```

The last command must return a Cloudflare (`104.28.x.x`) address. If it returns the
ISP address, the tunnel is not up and every rotation will look like a no-op.

## 3. Run the stack

```bash
cd ~/orca/opencode-ip-rotator
.venv/bin/python run_stack.py start    # proxy :8000 + rotator :8001
.venv/bin/python run_stack.py status
.venv/bin/python run_stack.py stop
```

Logs land in `data/server.log` and `data/rotator.log`; metrics in `data/metrics.db`.

| Endpoint | URL |
| --- | --- |
| OpenAI-compatible | `http://127.0.0.1:8000/v1/chat/completions` |
| Anthropic-compatible | `http://127.0.0.1:8000/v1/messages` |
| Models | `http://127.0.0.1:8000/v1/models` |
| Dashboard | `http://127.0.0.1:8000/dashboard` |
| Metrics JSON | `http://127.0.0.1:8000/metrics` |
| Manual rotation | `POST http://127.0.0.1:8001/rotate` |

## 4. Point OpenCode at the proxy

`~/.config/opencode/opencode.jsonc`:

```jsonc
{
  "provider": {
    "local-rotator": {
      "npm": "@ai-sdk/openai-compatible",
      "name": "Local IP Rotator",
      "options": { "baseURL": "http://127.0.0.1:8000/v1", "apiKey": "public" },
      "models": { "big-pickle": { "name": "Big Pickle" } }
    }
  }
}
```

## 5. Smoke test

```bash
curl -s http://127.0.0.1:8000/health
curl -s http://127.0.0.1:8000/v1/models | head -c 200
curl -s -X POST http://127.0.0.1:8000/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"model":"big-pickle","messages":[{"role":"user","content":"hi"}],"stream":false}'
```

Verify rotation actually moves the exit IP:

```bash
curl -s -x socks5h://127.0.0.1:40000 https://api.ipify.org?format=json
curl -s -X POST http://127.0.0.1:8001/rotate
curl -s -x socks5h://127.0.0.1:40000 https://api.ipify.org?format=json   # different IP
```

## 6. Upstream bug fixes applied locally

These were broken in the upstream checkout and are patched in this working copy:

| File | Problem | Fix |
| --- | --- | --- |
| `rotator.py` | `log` used before `logging.basicConfig` ran | logging setup moved to `core/logging_setup.py`, called at import |
| `rotator.py` | dead `if False: ... else: _proxy_pool = []` wiped the proxy pool | block removed |
| `rotator.py` | `INSERT INTO ip_history (... reason)` — column never existed | inserts `city`, matching `core/db.py` schema |
| `rotator.py` | `has_active_flow_leases()` returned `True` when the table was missing, so rotation never ran | table is created on demand; empty table means no lease |
| `rotator.py` | IP was measured on the direct interface, so WARP egress changes were invisible | new `get_effective_public_ip()` measures through the WARP SOCKS proxy |
| `rotator.py` | `warp-cli connect` returns before the tunnel is up; the direct IP got recorded as a successful rotation | `wait_for_warp_connected()` plus a guard that rejects the bare ISP IP |
| `rotator.py` | failed `registration new` left the host with no tunnel at all | `ensure_warp_registration()` restores the registration |
| `rotator.py` | `_cleanup_warp()` deleted the registration and disconnected on every stop | shutdown no longer touches the tunnel |
| `routes/system.py` | `/metrics` and `/dashboard/stats` reported the direct IP | now report the effective WARP egress IP |

`pytest tests/` passes (54 tests) after these changes.

## 7. Known limitation: free-tier quota counts down on a shared window

When the upstream returns `429 FreeUsageLimitError`, rotating the exit IP does not
help. Verified on this machine:

| Request | Result |
| --- | --- |
| No `Authorization` header at all | `429 FreeUsageLimitError` |
| `Authorization: Bearer public` (the proxy default) | `429 FreeUsageLimitError` |
| `Authorization: Bearer sk-test-abc123` (bogus token) | `401 Invalid credential` |
| Fresh OpenCode session headers + fresh WARP IP | `429 FreeUsageLimitError` |

A bogus token is rejected with `401`, but *omitting* the token is accepted as the
free path and then hits `429`. So "no login" is the normal free mode, not a way
around the limit — the free quota is simply exhausted.

`retry-after` decreases in lockstep across different exit IPs (~30 170 → 30 117),
so it is one shared countdown, not a per-IP budget. All nine free models fail
identically. Expect the window to reset after roughly 8.4 hours.

IP rotation still matters for genuine per-IP rate limiting, but it cannot refill an
exhausted free quota. `/v1/models` and `/health` keep working because they are not
metered.

Note: WARP's registration endpoint is rate limited too. Rotating several times in a
row can leave `warp-cli` with `Registration Missing due to: Does not exist in API`.
Recover with:

```bash
warp-cli --accept-tos registration delete
warp-cli --accept-tos registration new
warp-cli --accept-tos mode proxy
warp-cli --accept-tos proxy port 40000
warp-cli --accept-tos connect
```

