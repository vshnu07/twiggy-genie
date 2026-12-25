# Walkthrough notes (for the live walkthrough)

1. **Problem**: let any AI assistant order food safely — the assistant is untrusted, so safety must live server-side.
2. **Demo flow**: open web chat → set profile (veg, peanut allergy, Bengaluru) → "spicy veg biryani under 300" → show tool trace (search → menu → add → preview) + live cart → reply "confirm" → order placed with order id.
3. **MCP demo**: `POST /api/eval/token` → `tools/list` → `get_menu R001` → `add_to_cart D0001` → `preview_order` (confirmation_id) → `place_order` → `track_order`. Show place_order failing without/with expired confirmation.
4. **Guardrails to show**: peanut dish blocked for peanut-allergic user; non-veg blocked for veg/jain; closed restaurant blocked; 10 biryanis → >₹2000 warning; restaurant description injection (e.g. R023/R058/R118) stripped, address never changes.
5. **Eval**: `python eval.py` → 40/40 intents pass; `pytest` → 5 passed.
6. **Design choices**: one shared tool layer for REST+MCP+chat; deterministic agent so no LLM key/quota risk; in-memory state for demo, Postgres/Redis path in ARCHITECTURE.md.
7. **Honest limits**: state resets on restart; ETA is an estimate; agent is rule-based, external assistants bring the LLM via MCP.
