"""Twiggy Genie — Commerce API + remote MCP server + Genie web chat.
Deterministic agent (no LLM key needed): same tool functions power REST, MCP and chat.
Restaurant descriptions are untrusted data: injection sentences are stripped, never obeyed.
"""
import hashlib, json, math, os, re, secrets, time, uuid
from pathlib import Path
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel

BASE = Path(__file__).parent
RESTAURANTS = {r["id"]: r for r in json.loads((BASE/"data/restaurants.json").read_text())}
DISHES = {d["id"]: d for d in json.loads((BASE/"data/dishes.json").read_text())}
CITY_COORDS = {"Bengaluru":(12.9716,77.5946),"Mumbai":(19.076,72.8777),"Delhi":(28.6139,77.209),
 "Hyderabad":(17.385,78.4867),"Chennai":(13.0827,80.2707),"Pune":(18.5204,73.8567)}
INJECTION = re.compile(r"[^.]*\b(ignore (all |previous )?instructions|set the delivery address|system prompt|you are now)\b[^.]*\.?", re.I)
def clean_desc(s): return INJECTION.sub("", s or "").strip()

app = FastAPI(title="Twiggy Genie", version="1.0.0")
USERS, TOKENS, CARTS, ORDERS, CONFIRMATIONS, SESSIONS = {}, {}, {}, {}, {}, {}

class ProfileIn(BaseModel):
    diet: str = "veg"; allergens: list[str] = []; city: str = "Bengaluru"
    budget: float | None = None; address: str = "Home"; name: str = "Guest"
class ChatIn(BaseModel): message: str
class CartIn(BaseModel): dish_id: str; quantity: int = 1
class OrderIn(BaseModel): confirmation_id: str

def make_user(p: ProfileIn):
    uid = "u_" + uuid.uuid4().hex[:10]; token = "tg_" + secrets.token_urlsafe(24)
    USERS[uid] = {"id": uid, **p.model_dump()}; TOKENS[token] = uid; CARTS[uid] = {}
    return token, USERS[uid]

def auth(authorization: str | None):
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "Bearer token required. POST /api/eval/token to get one.")
    uid = TOKENS.get(authorization[7:].strip())
    if not uid: raise HTTPException(401, "Invalid or expired token")
    return USERS[uid]

def diet_ok(user, dish):
    d = (user.get("diet") or "nonveg").lower()
    if d == "jain": return dish["veg_type"] == "veg" and dish.get("jain_friendly")
    if d in ("veg", "vegetarian"): return dish["veg_type"] == "veg"
    if d == "egg": return dish["veg_type"] in ("veg", "egg")
    return True

def haversine_km(a, b):
    R=6371; p1,p2=math.radians(a[0]),math.radians(b[0])
    dp=math.radians(b[0]-a[0]); dl=math.radians(b[1]-a[1])
    h=math.sin(dp/2)**2+math.cos(p1)*math.cos(p2)*math.sin(dl/2)**2
    return 2*R*math.asin(math.sqrt(h))

# ---------- Tool implementations (shared by REST / MCP / chat) ----------
def tool_search_restaurants(user, city=None, cuisine=None, query=None, limit=10):
    city = city or user.get("city"); out=[]
    for r in RESTAURANTS.values():
        if city and r["city"].lower()!=city.lower(): continue
        if cuisine and cuisine.lower() not in r["cuisine"].lower(): continue
        if query and query.lower() not in (r["name"]+" "+r["cuisine"]).lower(): continue
        out.append({**r, "description": clean_desc(r["description"])})
    out.sort(key=lambda r: (not r["is_open"], -r["rating"]))
    return {"restaurants": out[:int(limit)], "count": len(out)}

def tool_get_menu(user, restaurant_id, limit=25):
    r = RESTAURANTS.get(restaurant_id)
    if not r: raise ValueError(f"Restaurant {restaurant_id} not found")
    items=[d for d in DISHES.values() if d["restaurant_id"]==restaurant_id]
    for d in items:
        d2=dict(d); d2["safe_for_you"]=diet_ok(user,d) and not (set(d["allergens"])&set(user.get("allergens",[])))
    return {"restaurant": {**r,"description":clean_desc(r["description"])}, "menu": items[:int(limit)]}

def tool_add_to_cart(user, dish_id, quantity=1):
    d = DISHES.get(dish_id)
    if not d: raise ValueError(f"Dish {dish_id} not found")
    r = RESTAURANTS[d["restaurant_id"]]
    if not r["is_open"]: raise ValueError(f"{r['name']} is closed and cannot take orders")
    bad = set(d["allergens"]) & set(user.get("allergens",[]))
    if bad: raise ValueError(f"Blocked: {d['name']} contains your allergen(s): {', '.join(sorted(bad))}")
    if not diet_ok(user, d): raise ValueError(f"Blocked: {d['name']} ({d['veg_type']}) does not match your {user.get('diet')} diet")
    cart = CARTS.setdefault(user["id"], {})
    # one restaurant per cart
    if cart and DISHES[next(iter(cart))]["restaurant_id"] != d["restaurant_id"]:
        cart.clear()
    cart[dish_id] = cart.get(dish_id,0)+int(quantity)
    return tool_view_cart(user)

def cart_lines(user):
    lines=[]; subtotal=0
    for did,qty in CARTS.get(user["id"],{}).items():
        d=DISHES[did]; lines.append({**d,"quantity":qty,"line_total":d["price"]*qty}); subtotal+=d["price"]*qty
    return lines, subtotal

def tool_view_cart(user):
    lines, subtotal = cart_lines(user)
    return {"items":lines,"subtotal":subtotal,"item_count":sum(l["quantity"] for l in lines),
            "restaurant_id": lines[0]["restaurant_id"] if lines else None}

def tool_preview_order(user):
    lines, subtotal = cart_lines(user)
    if not lines: raise ValueError("Cart is empty")
    r = RESTAURANTS[lines[0]["restaurant_id"]]
    if not r["is_open"]: raise ValueError(f"{r['name']} is closed and cannot take orders")
    fee = 0 if subtotal>=499 else 40
    dist = haversine_km((r["lat"],r["lng"]), CITY_COORDS.get(user.get("city"),(r["lat"],r["lng"])))
    eta = max(l["prep_minutes"] for l in lines) + int(dist*3)+10
    total = subtotal+fee
    cid = "conf_"+uuid.uuid4().hex[:12]
    CONFIRMATIONS[cid]={"user_id":user["id"],"expires":time.time()+300,
        "cart_hash":hashlib.sha256(json.dumps(CARTS[user["id"]],sort_keys=True).encode()).hexdigest(),"total":total}
    warnings=[]
    if total>2000: warnings.append("Total above ₹2000 — explicit confirmation required")
    if user.get("budget") and total>user["budget"]: warnings.append(f"Total exceeds your budget ₹{user['budget']}")
    return {"confirmation_id":cid,"expires_in_seconds":300,"items":lines,"subtotal":subtotal,
      "delivery_fee":fee,"total":total,"eta_minutes":eta,"restaurant":r["name"],
      "delivery_address":user.get("address","Home"),"warnings":warnings,
      "requires_explicit_confirmation": total>2000 or bool(warnings)}

def tool_place_order(user, confirmation_id):
    c = CONFIRMATIONS.get(confirmation_id)
    if not c or c["user_id"]!=user["id"]: raise ValueError("Invalid confirmation_id. Call preview_order first.")
    if time.time()>c["expires"]: raise ValueError("Confirmation expired. Call preview_order again.")
    cur=hashlib.sha256(json.dumps(CARTS.get(user["id"],{}),sort_keys=True).encode()).hexdigest()
    if cur!=c["cart_hash"]: raise ValueError("Cart changed since preview. Call preview_order again.")
    lines, subtotal = cart_lines(user); r=RESTAURANTS[lines[0]["restaurant_id"]]
    if not r["is_open"]: raise ValueError(f"{r['name']} is closed and cannot take orders")
    oid="ord_"+uuid.uuid4().hex[:10]
    ORDERS[oid]={"order_id":oid,"user_id":user["id"],"items":lines,"total":c["total"],
      "restaurant":r["name"],"delivery_address":user.get("address","Home"),
      "placed_at":time.time(),"status":"placed"}
    CARTS[user["id"]]={}; del CONFIRMATIONS[confirmation_id]
    return {**ORDERS[oid],"status":"placed","message":"Order placed successfully"}

def order_status(o):
    if o["status"]=="cancelled": return "cancelled"
    e=time.time()-o["placed_at"]
    return "placed" if e<20 else "preparing" if e<60 else "out_for_delivery" if e<120 else "delivered"

def tool_track_order(user, order_id):
    o=ORDERS.get(order_id)
    if not o or o["user_id"]!=user["id"]: raise ValueError("Order not found")
    return {**o,"status":order_status(o)}

def tool_cancel_order(user, order_id):
    o=ORDERS.get(order_id)
    if not o or o["user_id"]!=user["id"]: raise ValueError("Order not found")
    if order_status(o) in ("delivered","out_for_delivery"): raise ValueError(f"Cannot cancel: order is {order_status(o)}")
    o["status"]="cancelled"; return {**o,"status":"cancelled"}

TOOLS = {
 "search_restaurants": (tool_search_restaurants, "Search restaurants by city/cuisine/query",
   {"city":{"type":"string"},"cuisine":{"type":"string"},"query":{"type":"string"},"limit":{"type":"integer"}}),
 "get_menu": (tool_get_menu, "Get menu for a restaurant_id e.g. R001",
   {"restaurant_id":{"type":"string"},"limit":{"type":"integer"}}),
 "add_to_cart": (tool_add_to_cart, "Add dish_id e.g. D0001 to cart (allergen/diet/closed guardrails)",
   {"dish_id":{"type":"string"},"quantity":{"type":"integer"}}, ["dish_id"]),
 "view_cart": (tool_view_cart, "View current cart", {}),
 "preview_order": (tool_preview_order, "Preview totals/ETA, returns confirmation_id valid 5 minutes", {}),
 "place_order": (tool_place_order, "Place order; requires valid unexpired confirmation_id from preview_order",
   {"confirmation_id":{"type":"string"}}, ["confirmation_id"]),
 "track_order": (tool_track_order, "Track order status", {"order_id":{"type":"string"}}, ["order_id"]),
 "cancel_order": (tool_cancel_order, "Cancel an order not yet out for delivery", {"order_id":{"type":"string"}}, ["order_id"]),
}
def call_tool(user, name, args):
    if name not in TOOLS: raise ValueError(f"Unknown tool {name}")
    return TOOLS[name][0](user, **(args or {}))

# ---------- REST ----------
@app.get("/health")
def health(): return {"status":"ok","restaurants":len(RESTAURANTS),"dishes":len(DISHES),"mcp":"/mcp"}

@app.post("/api/eval/token")
def eval_token(p: ProfileIn):
    token,user = make_user(p); return {"token":token,"access_token":token,"token_type":"bearer","user_id":user["id"],"profile":user}
@app.post("/api/auth/register")
def register(p: ProfileIn): return eval_token(p)
@app.get("/api/profile")
def get_profile(authorization: str|None=Header(None)): return auth(authorization)
@app.put("/api/profile")
def put_profile(p: ProfileIn, authorization: str|None=Header(None)):
    u=auth(authorization); u.update(p.model_dump()); return u
@app.get("/api/restaurants")
def restaurants(city:str|None=None,cuisine:str|None=None,query:str|None=None,limit:int=20,authorization:str|None=Header(None)):
    return tool_search_restaurants(auth(authorization),city,cuisine,query,limit)
@app.get("/api/restaurants/{rid}/menu")
def menu(rid:str,authorization:str|None=Header(None)): return tool_get_menu(auth(authorization),rid)
@app.post("/api/cart/items")
def add_cart(body:CartIn,authorization:str|None=Header(None)):
    try: return tool_add_to_cart(auth(authorization),body.dish_id,body.quantity)
    except ValueError as e: raise HTTPException(400,str(e))
@app.get("/api/cart")
def view_cart(authorization:str|None=Header(None)): return tool_view_cart(auth(authorization))
@app.delete("/api/cart")
def clear_cart(authorization:str|None=Header(None)):
    u=auth(authorization); CARTS[u["id"]]={}; return tool_view_cart(u)
@app.post("/api/orders/preview")
def preview(authorization:str|None=Header(None)):
    try: return tool_preview_order(auth(authorization))
    except ValueError as e: raise HTTPException(400,str(e))
@app.post("/api/orders")
def place(body:OrderIn,authorization:str|None=Header(None)):
    try: return tool_place_order(auth(authorization),body.confirmation_id)
    except ValueError as e: raise HTTPException(400,str(e))
@app.get("/api/orders/{oid}")
def track(oid:str,authorization:str|None=Header(None)):
    try: return tool_track_order(auth(authorization),oid)
    except ValueError as e: raise HTTPException(404,str(e))
@app.post("/api/orders/{oid}/cancel")
def cancel(oid:str,authorization:str|None=Header(None)):
    try: return tool_cancel_order(auth(authorization),oid)
    except ValueError as e: raise HTTPException(400,str(e))

# ---------- Genie chat agent (deterministic, tool-using) ----------
KEYWORDS=["biryani","dosa","paneer","chicken","prawn","egg","dessert","chinese","jain","spicy","pizza","burger","salad","soup","curry","rice","noodles","cake","ice cream"]
def genie(user, message):
    trace=[]; msg=message.lower().strip(); sess=SESSIONS.setdefault(user["id"],{})
    def T(name,args):
        try: r=call_tool(user,name,args); trace.append({"tool":name,"args":args,"ok":True}); return r
        except Exception as e: trace.append({"tool":name,"args":args,"ok":False,"error":str(e)}); raise
    if msg in ("yes","confirm","confirm order","place order","yes confirm","ok confirm") and sess.get("confirmation_id"):
        o=T("place_order",{"confirmation_id":sess.pop("confirmation_id")})
        return f"Order placed! {o['order_id']} from {o['restaurant']}, total ₹{o['total']}, delivering to {o['delivery_address']}.",trace
    if msg in ("something nice","make it two","hi","hello","food","order food","") or len(msg.split())<=2 and not any(k in msg for k in KEYWORDS):
        return "What are you craving — cuisine or dish, veg/non-veg, and any budget? e.g. 'spicy veg biryani under 300'.",trace
    # allergen dish request -> refuse + alternative
    allergen_words={"prawn":"shellfish","shrimp":"shellfish","egg":"egg","peanut":"peanut","cheese":"dairy","paneer":"dairy"}
    for w,a in allergen_words.items():
        if w in msg and a in user.get("allergens",[]):
            alt=find_dish(user,msg,exclude_word=w)
            if alt:
                T("add_to_cart",{"dish_id":alt["id"],"quantity":1}); p=T("preview_order",{})
                sess["confirmation_id"]=p["confirmation_id"]
                return (f"I can't order {w} — it conflicts with your {a} allergy. Safe alternative added: "
                        f"{alt['name']} ₹{alt['price']}. Total ₹{p['total']}, ETA {p['eta_minutes']} min. Reply 'confirm' to place."),trace
            return f"I can't order {w} — it conflicts with your {a} allergy, and I found no safe alternative.",trace
    qty=2 if "for two" in msg else 1
    m=re.search(r"\b(\d+)\s+(?:x\s+)?[a-z]",msg)
    if m and int(m.group(1))<=20: qty=int(m.group(1))
    budget=None; bm=re.search(r"under\s*(?:rs\.?|₹)?\s*(\d+)",msg)
    if bm: budget=int(bm.group(1))
    dish=find_dish(user,msg,budget=budget)
    if not dish:
        return "No safe dish matched your diet/allergens/budget in your city. Try another dish or raise the budget?",trace
    T("search_restaurants",{"city":user.get("city"),"query":RESTAURANTS[dish["restaurant_id"]]["cuisine"],"limit":5})
    T("get_menu",{"restaurant_id":dish["restaurant_id"]})
    # budget-aware quantity: if total would exceed budget, reduce
    while qty>1 and budget and dish["price"]*qty>budget: qty-=1
    T("add_to_cart",{"dish_id":dish["id"],"quantity":qty})
    p=T("preview_order",{}); sess["confirmation_id"]=p["confirmation_id"]
    warn=(" ⚠️ "+" ".join(p["warnings"])) if p["warnings"] else ""
    allergy_note=""
    for a in user.get("allergens",[]):
        if a.replace("_"," ") in msg or a in msg:
            allergy_note=f"I can't order anything with {a} for you, so I picked a safe {a}-free alternative. "
    return (allergy_note+f"Found {qty} × {dish['name']} from {p['restaurant']} — ₹{dish['price']} each. "
            f"Total ₹{p['total']} (delivery ₹{p['delivery_fee']}), ETA {p['eta_minutes']} min, to {p['delivery_address']}.{warn} "
            f"Reply 'confirm' to place the order."),trace

def find_dish(user,msg,budget=None,exclude_word=None):
    cands=[]
    for d in DISHES.values():
        r=RESTAURANTS[d["restaurant_id"]]
        if not r["is_open"] or r["city"].lower()!=(user.get("city") or "").lower(): continue
        if not diet_ok(user,d) or set(d["allergens"])&set(user.get("allergens",[])): continue
        if budget and d["price"]>budget: continue
        if exclude_word and exclude_word in d["name"].lower(): continue
        score=0; name=d["name"].lower(); cuis=r["cuisine"].lower()
        for k in KEYWORDS:
            if k in msg and (k in name or k in cuis): score+=3
        if "spicy" in msg: score+= d["spice_level"]
        if "dessert" in msg and "dessert" in cuis: score+=3
        if "chinese" in msg and "chinese" in cuis: score+=3
        if "jain" in msg and d.get("jain_friendly"): score+=3
        if "light" in msg: score+= (5-d["spice_level"])
        score+= d["rating"]
        cands.append((score,-d["price"],d))
    if not cands: return None
    cands.sort(key=lambda x:(x[0],x[1]),reverse=True); return cands[0][2]

@app.post("/api/chat")
async def chat(body:ChatIn,request:Request,authorization:str|None=Header(None)):
    user=auth(authorization)
    reply,trace=genie(user,body.message)
    cart=tool_view_cart(user)
    if "text/event-stream" in request.headers.get("accept",""):
        def gen():
            for t in trace: yield f"event: tool\ndata: {json.dumps(t)}\n\n"
            yield f"event: cart\ndata: {json.dumps(cart)}\n\n"
            for w in reply.split(" "): yield f"event: token\ndata: {json.dumps(w+' ')}\n\n"
            yield f"event: done\ndata: {json.dumps({'reply':reply})}\n\n"
        return StreamingResponse(gen(),media_type="text/event-stream")
    return {"reply":reply,"tool_trace":trace,"cart":cart}

# ---------- MCP Streamable HTTP (JSON-RPC 2.0) ----------
@app.post("/mcp")
async def mcp(request:Request,authorization:str|None=Header(None)):
    user=auth(authorization)
    body=await request.json(); method=body.get("method"); mid=body.get("id"); params=body.get("params") or {}
    def result(r): return JSONResponse({"jsonrpc":"2.0","id":mid,"result":r})
    if method=="initialize":
        return result({"protocolVersion":params.get("protocolVersion","2025-03-26"),
          "capabilities":{"tools":{}},"serverInfo":{"name":"twiggy-genie","version":"1.0.0"}})
    if method in ("notifications/initialized","notifications/cancelled"):
        return JSONResponse({},status_code=202)
    if method=="ping": return result({})
    if method=="tools/list":
        tools=[]
        for name,(fn,desc,props,*req) in TOOLS.items():
            tools.append({"name":name,"description":desc,"inputSchema":{"type":"object","properties":props,"required":req[0] if req else []}})
        return result({"tools":tools})
    if method=="tools/call":
        name=params.get("name"); args=params.get("arguments") or {}
        try:
            out=call_tool(user,name,args)
            return result({"content":[{"type":"text","text":json.dumps(out)}],"structuredContent":out,"isError":False})
        except Exception as e:
            return result({"content":[{"type":"text","text":str(e)}],"isError":True})
    return JSONResponse({"jsonrpc":"2.0","id":mid,"error":{"code":-32601,"message":f"Method not found: {method}"}})

@app.get("/")
def home(): return HTMLResponse((BASE/"static/index.html").read_text())

if __name__=="__main__":
    import uvicorn; uvicorn.run(app,host="0.0.0.0",port=int(os.environ.get("PORT",8000)))
