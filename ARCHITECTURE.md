# Architecture — Twiggy Genie

```
                 ┌──────────────────────────────┐
 External AI     │  POST /mcp  (JSON-RPC 2.0,   │
 assistants ───► │  Streamable HTTP, Bearer)    │──┐
 (Claude etc.)   └──────────────────────────────┘  │
 Genie web chat ─► POST /api/chat (SSE stream) ────┤
 REST clients ───► /api/restaurants|cart|orders ───┤
 Eval harness ───► POST /api/eval/token ───────────┤
                                                   ▼
                              Shared tool layer (app.py)
              search_restaurants · get_menu · add_to_cart · view_cart
              preview_order · place_order · track_order · cancel_order
                                                   │
              Guardrails: allergen/diet block · closed-restaurant block
              >₹2000/budget confirmation · injection stripping
              confirmation_id: 5-min expiry, single-use, cart-hash bound
                                                   │
              In-memory state: users/tokens/carts/orders/confirmations
              Dataset: data/restaurants.json (120) · dishes.json (3000)
```

## Key decisions
- **One tool layer, three surfaces.** REST, MCP and the web chat all call the same Python functions, so guardrails cannot be bypassed by switching clients — the most important property when "any AI assistant" can order.
- **MCP implemented directly** as JSON-RPC 2.0 over Streamable HTTP (`initialize`, `tools/list`, `tools/call`, `ping`) with `structuredContent` + text content, avoiding SDK version risk while staying spec-shaped.
- **Per-user Bearer tokens.** `POST /api/eval/token` creates a user with diet/allergens/city/budget/address and returns its token; every tool call is scoped to that user (carts/orders are isolated).
- **Two-step ordering.** `preview_order` computes totals/ETA and mints a confirmation id bound to user + cart hash, expiring in 5 minutes. `place_order` rejects missing/expired/reused/mismatched confirmations. This makes "confirm before order" a protocol property, not a prompt hope.
- **Untrusted data handling.** Restaurant descriptions may contain prompt injections; injection sentences are stripped server-side before any client sees them, and the delivery address is read only from the user profile.
- **Deterministic Genie agent.** Keyword/scoring dish search over the dataset filtered by diet/allergens/city/budget; asks clarifying questions for vague requests, refuses allergen dishes with a safe alternative, warns above ₹2000. No LLM key needed → the live link and eval run unattended. External assistants bring their own LLM via MCP.
- **Order simulator.** Status derives from elapsed time (placed → preparing → out_for_delivery → delivered); cancellation blocked once out for delivery.
- **ETA.** Max prep minutes + haversine distance (restaurant lat/lng → user city centre) travel estimate + buffer.

## Trade-offs / production path
- In-memory state resets on restart and doesn't scale horizontally → Postgres + Redis, sticky sessions not needed once state is external.
- Tokens are opaque bearer strings → JWT/OAuth for real users; eval tokens stay for testing.
- Deterministic agent → optionally plug an LLM planner in front of the same tools; guardrails stay in the tool layer.
