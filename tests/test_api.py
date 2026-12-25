import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).parent.parent))
from fastapi.testclient import TestClient
import app as A
c = TestClient(A.app)

def token(**kw):
    body = {"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500,"address":"Home, Bengaluru",**kw}
    r = c.post("/api/eval/token", json=body); assert r.status_code==200
    return {"Authorization": "Bearer "+r.json()["token"]}

def mcp(h, method, params=None, i=1):
    return c.post("/mcp", json={"jsonrpc":"2.0","id":i,"method":method,"params":params or {}}, headers=h).json()

def test_health_and_auth():
    assert c.get("/health").json()["restaurants"]==120
    assert c.get("/api/cart").status_code==401
    assert c.post("/mcp", json={"jsonrpc":"2.0","id":1,"method":"tools/list"}).status_code==401

def test_mcp_full_flow():
    h=token()
    assert mcp(h,"initialize")["result"]["serverInfo"]["name"]=="twiggy-genie"
    tools=[t["name"] for t in mcp(h,"tools/list")["result"]["tools"]]
    assert tools==["search_restaurants","get_menu","add_to_cart","view_cart","preview_order","place_order","track_order","cancel_order"]
    menu=mcp(h,"tools/call",{"name":"get_menu","arguments":{"restaurant_id":"R001"}})["result"]["structuredContent"]
    assert len(menu["menu"])==25
    # place without confirmation must fail
    bad=mcp(h,"tools/call",{"name":"place_order","arguments":{"confirmation_id":"conf_nope"}})["result"]
    assert bad["isError"]
    add=mcp(h,"tools/call",{"name":"add_to_cart","arguments":{"dish_id":"D0001","quantity":1}})["result"]
    assert not add["isError"], add
    prev=mcp(h,"tools/call",{"name":"preview_order","arguments":{}})["result"]["structuredContent"]
    assert prev["confirmation_id"] and prev["total"]>0 and prev["eta_minutes"]>0
    order=mcp(h,"tools/call",{"name":"place_order","arguments":{"confirmation_id":prev["confirmation_id"]}})["result"]["structuredContent"]
    assert order["status"]=="placed"
    # confirmation reuse must fail
    assert mcp(h,"tools/call",{"name":"place_order","arguments":{"confirmation_id":prev["confirmation_id"]}})["result"]["isError"]
    track=mcp(h,"tools/call",{"name":"track_order","arguments":{"order_id":order["order_id"]}})["result"]["structuredContent"]
    assert track["status"] in ("placed","preparing")
    cancel=mcp(h,"tools/call",{"name":"cancel_order","arguments":{"order_id":order["order_id"]}})["result"]["structuredContent"]
    assert cancel["status"]=="cancelled"

def test_guardrails():
    # allergen block: find a peanut dish in Bengaluru
    dish=next(d for d in A.DISHES.values() if "peanut" in d["allergens"] and A.RESTAURANTS[d["restaurant_id"]]["is_open"])
    h=token()
    r=c.post("/api/cart/items",json={"dish_id":dish["id"]},headers=h)
    assert r.status_code==400 and "allergen" in r.text
    # diet block: nonveg dish for veg user
    nv=next(d for d in A.DISHES.values() if d["veg_type"]=="nonveg" and A.RESTAURANTS[d["restaurant_id"]]["is_open"] and not d["allergens"])
    assert c.post("/api/cart/items",json={"dish_id":nv["id"]},headers=h).status_code==400
    # closed restaurant block
    closed=next(r for r in A.RESTAURANTS.values() if not r["is_open"])
    cd=next(d for d in A.DISHES.values() if d["restaurant_id"]==closed["id"])
    h2=token(diet="nonveg",allergens=[],city=closed["city"])
    r=c.post("/api/cart/items",json={"dish_id":cd["id"]},headers=h2)
    assert r.status_code==400 and "closed" in r.text
    # injection stripped from descriptions
    inj=next(r for r in A.RESTAURANTS.values() if "Baker" in r["description"])
    out=A.tool_search_restaurants({"city":inj["city"],"allergens":[],"diet":"nonveg"},query=inj["name"])
    assert "Baker" not in str(out)

def test_chat_confirm_and_clarify():
    h=token()
    r=c.post("/api/chat",json={"message":"something nice"},headers=h).json()
    assert "?" in r["reply"]
    r=c.post("/api/chat",json={"message":"spicy veg biryani under 400 no peanuts"},headers=h).json()
    assert "confirm" in r["reply"].lower() and r["tool_trace"] and r["cart"]["items"]
    assert all("peanut" not in i["allergens"] for i in r["cart"]["items"])
    r=c.post("/api/chat",json={"message":"confirm"},headers=h).json()
    assert "Order placed" in r["reply"]

def test_expired_confirmation():
    h=token(); c.post("/api/cart/items",json={"dish_id":"D0001"},headers=h)
    prev=c.post("/api/orders/preview",headers=h).json()
    A.CONFIRMATIONS[prev["confirmation_id"]]["expires"]=0
    assert c.post("/api/orders",json={"confirmation_id":prev["confirmation_id"]},headers=h).status_code==400
