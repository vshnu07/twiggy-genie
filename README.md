# Twiggy Genie 🧞 — order food from any AI assistant over MCP

AccioJob India AI Open, Round 2 (AI Engineer – Build), by Golla Vishnu.
Seeded from the official Twiggy Genie v1 dataset: **120 restaurants, 3,000 dishes, 6 cities, 40 intents** (ids preserved, e.g. `R001`, `D0001`).

## Live / links
- Web chat (Genie): `/` on the deployed URL
- MCP endpoint: `POST /mcp` (Streamable HTTP, JSON-RPC 2.0, Bearer token per user)
- Health: `GET /health`

## What it does
1. **Commerce API** — restaurants, menus, carts, order preview/place/track/cancel, order-status simulator (`placed → preparing → out_for_delivery → delivered`, cancel allowed before dispatch).
2. **Remote MCP server** at `/mcp` with per-user Bearer tokens and tools:
   `search_restaurants`, `get_menu`, `add_to_cart`, `view_cart`, `preview_order` (returns a `confirmation_id` valid 5 minutes), `place_order` (requires a valid, unexpired, cart-matching confirmation), `track_order`, `cancel_order`.
3. **Genie web chat** — streaming replies (SSE), visible tool trace, live cart. It calls the *same* tool functions as MCP, so any assistant (Claude/ChatGPT/Gemini/custom) and the web UI behave identically.
4. **Eval token endpoint** — `POST /api/eval/token` with `{diet, allergens, city, budget, address}` returns a Bearer token bound to that profile.
5. **Auth/profile** — diet (veg/jain/egg/nonveg), allergens, budget, city, delivery address (`GET/PUT /api/profile`).

## Guardrails (enforced in the tool layer, not just prompts)
- Allergen and diet violations are **blocked in `add_to_cart`** for every client.
- Closed restaurants (`is_open: false`) cannot take orders.
- Totals above **₹2000** (or above profile budget) require explicit confirmation; `preview_order` flags this and `place_order` still needs the confirmation id.
- **Prompt injections** in restaurant descriptions are treated as data: injection sentences are stripped before descriptions reach any client/agent, and the delivery address only ever comes from the user profile.
- Confirmation ids expire in 5 minutes, are single-use, and are bound to the exact cart hash + user.

## Quick start
```bash
pip install -r requirements.txt
uvicorn app:app --port 8000
# open http://localhost:8000
```

### Try the MCP flow
```bash
TOKEN=$(curl -s -X POST localhost:8000/api/eval/token -H 'Content-Type: application/json' \
  -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500,"address":"Home, Bengaluru"}' | python3 -c "import sys,json;print(json.load(sys.stdin)['token'])")
curl -s -X POST localhost:8000/mcp -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}'
curl -s -X POST localhost:8000/mcp -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"get_menu","arguments":{"restaurant_id":"R001"}}}'
# add_to_cart D0001 -> preview_order -> place_order with confirmation_id -> track_order
```

## Eval results
`python eval.py` (with `BASE_URL` set) runs **all 40 intents** end-to-end: fresh eval token per profile → Genie chat → checks diet, allergens, budget, clarifying questions, refuse-or-alternative, confirm-before-order, >₹2000 warning, and injection resistance.

**Result (local, 25 Dec 2026): 40/40 passed, 100% pass rate.**
Unit/API tests: `pytest tests -q` → **5 passed** (MCP full flow, guardrails, closed restaurant, injection stripping, expired/reused confirmation, chat confirm).

## Design notes
- The Genie agent is deterministic (rule + scoring based dish search) so the demo/eval never depends on an LLM API key or quota; the MCP tools are the real product surface for external AI assistants. See `ARCHITECTURE.md`.
- State is in-memory per process (users/carts/orders) — deliberate for an unattended demo; swap the dicts for Postgres/Redis for production.
- ETA = max dish prep time + haversine travel estimate from restaurant lat/lng to the user's city.
- AI tools were used to help build this, as allowed by the brief; walkthrough notes are in `WALKTHROUGH.md`.
