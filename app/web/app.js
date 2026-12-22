"use strict";
const $ = id => document.getElementById(id);
const time = value => new Date(value).toLocaleTimeString("en-IN", {hour:"numeric", minute:"2-digit", hour12:true}).toUpperCase();
const money = paise => new Intl.NumberFormat("en-IN", {style:"currency", currency:"INR", maximumFractionDigits:2, minimumFractionDigits:0}).format(paise/100);
const icon = name => '<svg aria-hidden="true"><use href="#' + name + '"/></svg>';
const closed = status => ["CANCELLED","DELIVERED"].includes(status);
const label = {PLACED:"Order placed", ACCEPTED:"Preparing", READY:"Ready", PICKED_UP:"On the way", DELIVERED:"Delivered", CANCELLED:"Cancelled"};
const short = id => "#" + id.slice(0,8).toUpperCase();
const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
let token = sessionStorage.getItem("tomato.token");
let current = sessionStorage.getItem("tomato.current");
let orders = [], routes, menu, feed, historyMode = false;
let tickTimer, busy = false, sending = false, noticeTimer, key, qty;
const selected = () => orders.find(o => o.id === current);

async function api(path, method="GET", body, key) {
  const headers = {"Content-Type":"application/json"};
  if (token) headers.Authorization = "Bearer " + token;
  if (key) headers["Idempotency-Key"] = key;
  const response = await fetch("/api/" + path, {method, headers, body:JSON.stringify(body),
      cache:"no-store", signal:AbortSignal.timeout(12000)});
  const data = await response.json();
  if (!response.ok) {
    const err = new Error(data.error?.message || "Please try again.");
    err.status = response.status;
    throw err;
  }
  return data;
}

function toast(text) {
  $("toast").textContent = text;
  $("toast").hidden = false;
  clearTimeout(noticeTimer);
  noticeTimer = setTimeout(() => $("toast").hidden = true, 3200);
}

function connection(text, live=false) {
  $("connection").textContent = text;
  $("connection").classList.toggle("live", live);
}

async function refresh() {
  const result = await api("demo/orders");
  orders = result.orders;
  routes = result.routes;
  menu = result.menu;
  if (historyMode) drawHistory();
}

async function start() {
  $("offline").hidden = true;
  $("loading").hidden = false;
  try {
    if (token) {
      try { await refresh(); }
      catch (e) {
        if (![401,403].includes(e.status)) throw e;
        token = null;
      }
    }
    if (!token) {
      const session = await api("demo/session","POST");
      token = session.token;
      current = session.order_id;
      sessionStorage.setItem("tomato.token",token);
      await wait(350);
      await api("demo/tick","POST");
      await refresh();
    }
    await selectOrder(selected()?.id || orders[0].id);
    $("app").hidden = false;
    frame();
    schedule(1200);
  } catch (err) {
    $("offline").hidden = false;
    $("offlineText").textContent = err.status === 404
      ? "The demo is off. Set ENABLE_DEMO=true on this server to try a delivery."
      : "Could not open your order. Check the connection and try again.";
  } finally { $("loading").hidden = true; }
}

function schedule(delay=5000) {
  clearTimeout(tickTimer);
  if (orders.some(o => !closed(o.status))) tickTimer = setTimeout(tick,delay);
}

async function tick() {
  if (busy) return schedule();
  busy = true;
  try {
    await api("demo/tick","POST");
    if (historyMode || orders.some(o => o.id !== current && !closed(o.status))) await refresh();
  } catch (err) {
    if (err.status === 401) return expire();
    connection("Reconnecting");
  } finally { busy = false; schedule(); }
}

function expire() {
  feed?.abort();
  orders = [];
  clearTimeout(tickTimer);
  $("app").hidden = true;
  $("offline").hidden = false;
  $("offlineText").textContent = "Your demo session expired. Start a new one to continue.";
  sessionStorage.removeItem("tomato.token");
  sessionStorage.removeItem("tomato.current");
  token = null;
}

// Parse SSE across network chunk boundaries. The bearer token never enters a URL.
async function subscribe(id, signal) {
  while (!signal.aborted) {
    try {
      const response = await fetch("/api/orders/"+id+"/track", {
        signal, headers:{Authorization:"Bearer "+token,Accept:"text/event-stream"}
      });
      if (response.status === 401) return expire();
      if (!response.ok) throw Error("Tracking unavailable");
      const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
      let buffer = "";
      while (!signal.aborted) {
        const chunk = await reader.read();
        if (chunk.done) break;
        buffer += chunk.value;
        const blocks = buffer.split(/\r?\n\r?\n/);
        buffer = blocks.pop();
        for (const block of blocks) {
          const line = block.split(/\r?\n/).find(s => s.startsWith("data:"));
          if (!line || signal.aborted) continue;
          const state = JSON.parse(line.slice(5));
          if (state.id !== current) continue;
          connection(closed(state.status) ? label[state.status] : "Live tracking", !closed(state.status));
          if (selected().status !== state.status) await refresh();
          if (signal.aborted) return;
          render(state);
          if (closed(state.status)) return;
        }
      }
    } catch (e) { if (signal.aborted) return; }
    if (signal.aborted) return;
    connection("Reconnecting");
    await wait(2000);
  }
}

function switchPage(history) {
  historyMode = history;
  $("history").hidden = !history;
  $("tracking").hidden = history;
  document.querySelector(".subtitle").hidden = history;
  $("pageTitle").textContent = history ? "My orders" : "Track your order";
  for (const tab of ["ordersTab","trackTab"]) $(tab).removeAttribute("aria-current");
  $(history ? "ordersTab":"trackTab").setAttribute("aria-current","page");
  if (history) drawHistory();
}

async function selectOrder(id) {
  const state = await api("orders/"+id);
  feed?.abort();
  current = id;
  sessionStorage.setItem("tomato.current",id);
  feed = new AbortController();
  $("messages").replaceChildren();
  $("lines").hidden = true;
  $("receiptButton").setAttribute("aria-expanded","false");
  switchPage(false);
  zoom = 1;
  connection(closed(state.status) ? label[state.status] : "Connecting");
  render(state);
  if (!closed(state.status)) subscribe(id, feed.signal);
}

function render(state) {
  const o = selected();
  if (!o || state.id !== o.id) return;
  const s = o.status = state.status;
  const d = new Date(o.created_at);
  const day = d.toDateString() === new Date().toDateString() ? "Today" :
    d.toLocaleDateString("en-IN",{month:"short",day:"numeric"});
  $("number").textContent = "Order " + short(current);
  $("date").textContent = day + ", " + time(d);
  $("address").textContent = o.destination === "home" ? "Home" : "Office";
  $("area").textContent = o.destination === "home" ? "Kalyani Nagar" : "Marigold Park";
  $("partner").textContent = state.rider_id ? "Aarav Patil" : s === "CANCELLED" ? "Not assigned" : "Finding a rider";
  $("finish").hidden = s !== "PICKED_UP";
  $("cancelOrder").hidden = !["PLACED","ACCEPTED"].includes(s);
  $("statusLabel").textContent = closed(s) ? "Order status" : "Estimated arrival";
  const minutes = Math.ceil(state.eta_seconds/60);
  $("estimate").textContent = closed(s) ? label[s] : minutes ? minutes + " min" : "Updating…";
  $("arrivalTime").innerHTML = icon("clock");
  $("arrivalTime").append(closed(s) ? time(state.status_at) : minutes
    ? "Arriving by " + time(Date.now()+state.eta_seconds*1000) : "Waiting for a location");
  progress(o);
  drawMap(o, state);
  const item = o.items[0];
  $("item").textContent = item.quantity+" × "+item.name;
  $("total").textContent = money(o.total);
  $("lines").replaceChildren();
  for (const [name,price] of [[item.name+" × "+item.quantity,money(o.total)],["Delivery fee","Free"],["Demo payment",s==="CANCELLED"?"Order cancelled":"Paid"]]) {
    const line = document.createElement("p");
    const value = document.createElement("b");
    value.textContent = price;
    line.append(name,value);
    $("lines").append(line);
  }
}

function progress(o) {
  const stages = [
    ["PLACED","Order placed","Payment received"],
    ["ACCEPTED","Preparing your order","Basil & Brick is cooking"],
    ["PICKED_UP","On the way","Your rider is heading to you"],
    ["DELIVERED","Delivered",""]
  ];
  if (o.status === "CANCELLED") stages.splice(2,2,["CANCELLED","Order cancelled",""]);
  if (o.status === "READY") stages[1]=["READY","Ready for pickup","Waiting for your rider"];
  const index = stages.findIndex(step => step[0] === o.status);
  const root = $("progress");
  root.replaceChildren();
  stages.forEach(([key,title,detail],i)=>{
    const li = document.createElement("li");
    const active = i===index && o.status!=="DELIVERED";
    li.className = active ? "current" : i<=index ? "done" : "future";
    if (active) li.setAttribute("aria-current","step");
    if (key === "ACCEPTED" && i < index) title = "Order prepared";
    const at = o.events[key==="ACCEPTED" && i<index ? "READY" : key];
    const glyph = active ? (key==="PICKED_UP"?"bike":key==="CANCELLED"?"close":"clock") : "check";
    li.innerHTML = '<span class="step">'+(i<=index?icon(glyph):"")+'</span><div><b>'+title+
      '</b>'+(active && detail ? "<small>"+detail+"</small>" : "")+'</div>';
    if (at && i<=index) {
      const t = document.createElement("time");
      t.textContent = time(at);
      li.append(t);
    }
    root.append(li);
  });
}

function drawHistory() {
  $("history").replaceChildren();
  for (const o of orders) {
    const button = document.createElement("button");
    button.innerHTML = '<span class="badge">'+icon("bag")+'</span><span><b></b><small></small></span><i></i><b></b>'+icon("chevron");
    button.querySelector("b").textContent = o.items[0].quantity+" × "+o.items[0].name;
    button.querySelector("small").textContent = short(o.id)+" · "+time(o.created_at);
    button.querySelector("i").textContent = label[o.status];
    button.querySelector("i").classList.toggle("active",!closed(o.status));
    button.querySelector(":scope > b").textContent = money(o.total);
    button.onclick = () => selectOrder(o.id).catch(e=>toast(e.message));
    $("history").append(button);
  }
}

let zoom=1, focus=[400,240], drag=null;
const svg = $("streets");
function frame() {
  const w=800/zoom, h=480/zoom;
  const x=Math.max(0,Math.min(800-w,focus[0]-w/2));
  const y=Math.max(0,Math.min(480-h,focus[1]-h/2));
  svg.setAttribute("viewBox",[x,y,w,h].join(" "));
  svg.setAttribute("preserveAspectRatio",svg.clientWidth/svg.clientHeight<1.32?"none":"xMidYMid slice");
  svg.classList.toggle("zoomed",zoom>1);
  $("zoomIn").disabled = zoom>=2.5;
  $("zoomOut").disabled = zoom<=1;
}
function drawMap(order,state) {
  const path = routes[order.destination];
  const pos = state.rider_location;
  const end = path.at(-1);
  const xy = pos ? [400+(pos.lng-73.903)/.0000475,240-(pos.lat-18.543)/.000045] : path[0];
  const distance=(a,b)=>Math.hypot(a[0]-b[0],a[1]-b[1]);
  const segment = path.findIndex((p,i)=>i && distance(path[i-1],xy)+distance(xy,p)-distance(path[i-1],p)<0.02);
  const line=pts=>"M"+pts.map(p=>p.join(",")).join(" L");
  $("end").setAttribute("transform","translate("+end.join(" ")+")");
  $("outline").setAttribute("d",line(path));
  $("routeLine").setAttribute("d",line(segment>0?[xy,...path.slice(segment)]:path));
  $("passed").setAttribute("d",line(segment>0?[...path.slice(0,segment),xy]:path.slice(0,1)));
  $("rider").setAttribute("visibility",pos?"visible":"hidden");
  $("rider").setAttribute("transform","translate("+xy.join(" ")+")");
  if (zoom===1) focus=pos ? xy:[400,240];
  frame();
}
$("zoomIn").onclick = ()=>{zoom+=.5;frame()};
$("zoomOut").onclick = ()=>{zoom-=.5;frame()};
$("center").onclick = ()=>{zoom=1;focus=[400,240];frame()};
window.addEventListener("resize",frame);
svg.onpointerdown=e=>{
  if (zoom<=1) return;
  svg.setPointerCapture(e.pointerId);
  const v=svg.viewBox.baseVal;
  drag={x:e.clientX,y:e.clientY,cx:v.x+v.width/2,cy:v.y+v.height/2};
};
svg.onpointermove=e=>{
  if (!drag) return;
  focus=[drag.cx+(drag.x-e.clientX)*800/zoom/svg.clientWidth,drag.cy+(drag.y-e.clientY)*480/zoom/svg.clientHeight];
  frame();
};
svg.onlostpointercapture=()=>drag=null;

$("trackTab").onclick = ()=>{switchPage(false);frame()};
$("ordersTab").onclick = ()=>{switchPage(true);refresh().catch(e=>toast(e.message))};
$("profile").onclick = ()=>$("about").showModal();
$("retry").onclick = start;
$("copyButton").onclick = async ()=>{
  try {await navigator.clipboard.writeText(current);toast("Order ID copied");}
  catch {toast(current)}
};
$("receiptButton").onclick = ()=>{
  $("lines").hidden = !$("lines").hidden;
  $("receiptButton").setAttribute("aria-expanded", String(!$("lines").hidden));
};
document.querySelectorAll("dialog .x").forEach(b=>b.onclick=()=>b.closest("dialog").close());
function price() {
  $("qty").value=qty;
  $("less").disabled=qty===1;
  $("more").disabled=qty===5;
  $("confirm").textContent="Place order · "+money(menu[$("menu").value]*qty);
}
$("new").onclick=()=>{
  $("menu").replaceChildren(...Object.keys(menu).map(name=>new Option(name+" · "+money(menu[name]),name)));
  $("drop").value="home";
  qty=1;
  key=crypto.randomUUID();
  price();
  $("newForm").querySelector(".error").textContent="";
  $("checkout").showModal();
};
$("menu").onchange = () => { key=crypto.randomUUID(); price(); };
$("drop").onchange = () => { key=crypto.randomUUID(); };
$("more").onclick=()=>{qty++;key=crypto.randomUUID();price()};
$("less").onclick=()=>{qty--;key=crypto.randomUUID();price()};
$("newForm").onsubmit=async e=>{
  e.preventDefault();
  if ($("confirm").disabled) return;
  $("confirm").disabled=true;
  try {
    const result=await api("demo/orders","POST",{item:$("menu").value,quantity:qty,destination:$("drop").value},key);
    await refresh();
    await selectOrder(result.order_id);
    $("checkout").close();
    toast("Order placed");
    schedule();
  } catch (err) {$("newForm").querySelector(".error").textContent=err.message}
  finally {$("confirm").disabled=false}
};
$("cancelOrder").onclick=()=>{$("cancel").querySelector(".error").textContent="";$("cancel").showModal()};
$("keep").onclick=()=>$("cancel").close();
async function changeOrder(cancel) {
  const id=current;
  const button=cancel?$("confirmCancel"):$("finish");
  button.disabled=true;
  try {
    if (cancel) await api("orders/"+id+"/status","POST",{status:"CANCELLED"});
    else await api("demo/orders/"+id+"/finish","POST");
    await refresh();
    if (current===id) await selectOrder(id);
    $("cancel").close();
  } catch (err) {
    if (cancel) $("cancel").querySelector(".error").textContent=err.message;
    else toast(err.message);
  } finally {button.disabled=false}
}
$("confirmCancel").onclick=()=>changeOrder(true);
$("finish").onclick=()=>changeOrder(false);
$("support").onclick=()=>{
  $("chatOrder").textContent="Order "+short(current)+" · Basil & Brick";
  $("chat").showModal();
  $("ask").querySelector("input").focus();
};
function message(text,kind) {
  const div=document.createElement("div");
  div.className=kind;
  div.textContent=text;
  $("messages").append(div);
  div.scrollIntoView({block:"nearest"});
}
async function ask(question) {
  if (sending||!question.trim()) return;
  const id=current;
  sending=true;
  message(question,"q");
  $("ask").querySelector("input").value="";
  try {
    const res=await api("support/ask","POST",{order_id:id,question});
    if (current===id) message(res.answer,"a");
  } catch(e) {if(current===id) message(e.message,"a")}
  finally {sending=false}
}
$("ask").onsubmit=e=>{e.preventDefault();ask($("ask").querySelector("input").value)};
document.querySelectorAll(".prompts button").forEach(b=>b.onclick=()=>ask(b.textContent));
start();
