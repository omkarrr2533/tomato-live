"use strict";
const $ = id => document.getElementById(id);
const rider = location.pathname === "/rider";
const sessionKey = rider ? "tomato.rider" : "tomato.customer";
let session = JSON.parse(sessionStorage.getItem(sessionKey) || "null");
const invited = location.hash.slice(1);
if (invited) history.replaceState(null, "", location.pathname);
const done = () => ["DELIVERED","CANCELLED"].includes(state?.status);
const message = text => $("message").textContent = text;
const text = (id, value) => $(id).textContent = value;
const hide = (id, flag=true) => $(id).hidden = flag;
const save = data => {
  session = data;
  sessionStorage.setItem(sessionKey, JSON.stringify(data));
};
const coords = p => [p.lat, p.lng];
const format = p => coords(p).map(v => v.toFixed(5)).join(", ");
const money = value => (value/100).toLocaleString("en-IN", {style:"currency", currency:"INR"});
const geo = {enableHighAccuracy:true, timeout:12000, maximumAge:2500};
const geoMessage = err => err.code === 1 ? "Location is blocked. Allow location in your site settings or choose the point on the map." :
  "No current GPS fix. Check location services and try again outdoors.";
const point = pos => ({lat:pos.coords.latitude, lng:pos.coords.longitude});
let state, currentOffer, routeLayer, lastRoute, lastTry=0, requesting=false;
let sharing=false, gpsRun=0, pingTimer, sending, lastFix=0, watch, localDot;
let updating=false, feed, choice="pickup", tripTimer, offerTimer, invite=invited;
let map, pins={}, markers={};
const icon = id => '<svg aria-hidden="true"><use href="#'+id+'"/></svg>';
const inviteURL = () => location.origin + "/rider#" + session.invite;

async function api(path, method="GET", payload, headers={}) {
  if (session?.token) headers.Authorization = "Bearer " + session.token;
  if (payload) headers["Content-Type"]="application/json";
  const res = await fetch("/api/"+path,{method,headers,body:JSON.stringify(payload),
    cache:"no-store",signal:AbortSignal.timeout(18000)});
  const data = await res.json();
  if (!res.ok) {
    const error = new Error(data.error?.message || "Please try again.");
    error.status=res.status;
    throw error;
  }
  return data;
}

function bind(id, job) {
  $(id).onclick=async () => {
    const button=$(id);
    if (button.disabled) return;
    button.disabled=true;
    message("");
    try {await job();}
    catch(e) {if(e.name!=="AbortError") message(e.message || "Check your network and retry.");}
    finally {button.disabled=false;}
  };
}

function makeMap() {
  if (!window.L) {hide("tiles",false); return;}
  map=L.map("map",{zoomControl:false}).setView([18.527,73.864],13);
  L.control.zoom({position:"topright"}).addTo(map);
  map.attributionControl.setPrefix(false);
  let errors=0;
  L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png",{
    maxZoom:19,
    attribution:'© <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> · <a href="https://project-osrm.org">OSRM</a> / <a href="https://routing.openstreetmap.de/about.html">FOSSGIS</a> · <a href="https://www.openstreetmap.org/fixthemap">Fix map</a>'
  }).on("tileerror",()=>{if(++errors>3) hide("tiles",false);})
    .on("tileload",()=>{errors=0;hide("tiles");}).addTo(map);
  map.on("click",({latlng})=>{
    if (!$("setup").hidden) setPoint({lat:latlng.lat,lng:latlng.lng});
  });
}

function mark(key, pos) {
  if (!map) return;
  if (!pos) {markers[key]?.remove();delete markers[key];return;}
  if (markers[key]) {markers[key].setLatLng(coords(pos));return;}
  const [name,type]=({pickup:["Pickup","store"],delivery:["Drop-off","pin"],driver:["Rider","bike"]})[key];
  const opts={icon:L.divIcon({className:"pinWrap",html:'<div class="mark '+type+'">'+icon(type)+'</div>',
              iconSize:type==="bike"?[44,44]:[38,38],iconAnchor:type==="bike"?[22,22]:[19,42]}),
              title:name,zIndexOffset:type==="bike"?500:0};
  markers[key]=L.marker(coords(pos),opts).addTo(map).bindTooltip(name,{direction:"top",offset:[0,-32]});
}

function fit() {
  if (!map) return;
  const points=Object.values(markers).map(m=>m.getLatLng());
  if(routeLayer) points.push(...routeLayer.getLatLngs());
  if(points.length) map.fitBounds(L.latLngBounds(points),{padding:[54,66],maxZoom:16,animate:false});
}
function select(key) {
  choice=key;
  for(const id of ["pickup","delivery"]) $(id).setAttribute("aria-pressed",String(choice===id));
  const name=key==="pickup"?"pickup":"drop-off";
  text("hint","Tap the map to set "+name);
  $("locate").title="Use my location for "+name;
}
function setPoint(pos) {
  const key=choice;
  pins[key]=pos;
  mark(key,pos);
  text(key==="pickup"?"from":"to",format(pos));
  if(pins.pickup&&pins.delivery){
    $("create").disabled=false;
    text("hint","Check your two stops");
    fit();
  } else {
    map?.setView(coords(pos),15);
    select(key==="pickup"?"delivery":"pickup");
  }
  message("");
}
$("pickup").onclick=()=>select("pickup");
$("delivery").onclick=()=>select("delivery");
$("fitRoute").onclick=fit;
$("manual").onclick=()=>{
  text("coordTitle",choice==="pickup"?"Pickup coordinates":"Drop-off coordinates");
  for(const k of ["lat","lng"]) $(k).value=pins[choice]?.[k]??"";
  $("coords").showModal();
};
$("coords").onclose=()=>{
  if($("coords").returnValue==="save") setPoint({lat:Number($("lat").value),lng:Number($("lng").value)});
};
function showMe(pos) {
  if (!map) return;
  const xy=coords(point(pos));
  if (!localDot) localDot=L.circleMarker(xy,{radius:8,color:"#fff",weight:3,
      fillColor:"#226af2",fillOpacity:1}).addTo(map).bindTooltip("Your device");
  else localDot.setLatLng(xy);
}
function stopLocal(){
  if(watch!==undefined)navigator.geolocation.clearWatch(watch);
  watch=undefined;
  localDot?.remove();localDot=null;
  hide("stopLocal");
}
$("stopLocal").onclick=stopLocal;
bind("locate", async()=>{
  if(!navigator.geolocation) throw Error("Use HTTPS and a browser with location support.");
  const selected=choice;
  text("located","Finding your position…");
  try {
    const pos=await new Promise((yes,no)=>navigator.geolocation.getCurrentPosition(yes,no,geo));
    if($("setup").hidden)return;
    select(selected);
    setPoint(point(pos));
    text("located","GPS accuracy ±"+Math.round(pos.coords.accuracy)+" m. Adjust the pin if needed.");
    showMe(pos);
    hide("stopLocal",false);
    if(watch===undefined) watch=navigator.geolocation.watchPosition(showMe,
        ()=>{localDot?.remove();localDot=null;},geo);
  }catch(e){text("located",geoMessage(e));}
});
$("guide").onclick=()=>$("info").showModal();
$("closeInfo").onclick=()=>$("info").close();

bind("create",async()=>{
  if(!$("amount").reportValidity()||!$("amount").value) throw Error("Enter a valid package value.");
  if(!session){
    const identity=await api("live/session","POST");
    save({...identity,key:crypto.randomUUID(),invite:crypto.randomUUID()});
  }
  const result=await api("live/orders","POST",{...pins,item:$("item").value,
    amount:Math.round(Number($("amount").value)*100),invite:session.invite},{"Idempotency-Key":session.key});
  save({...session,order:result.order_id});
  await start();
});

async function copyInvite(){
  try {
    await navigator.clipboard.writeText(inviteURL());
    text("copyLink","Link copied");
    setTimeout(()=>text("copyLink","Copy private link"),2500);
  } catch {
    $("linkValue").value=inviteURL();
    hide("linkValue",false);
    $("linkValue").select();
  }
}
bind("copyLink",copyInvite);
bind("shareLink",()=>navigator.share?navigator.share({title:"Join my delivery",url:inviteURL()}):copyInvite());
bind("redeem",async()=>{
  const who=await api("live/join","POST",{invite});
  save({...who,used:invite});
  invite="";
  await start();
});

// The browser provides every position. Never advance coordinates from elapsed time.
function ping(run) {
  if(!sharing || run!==gpsRun || done()) return;
  navigator.geolocation.getCurrentPosition(async pos=>{
    if(!sharing || run!==gpsRun || done()) return;
    if(Date.now()-pos.timestamp>15000) {
      text("gpsState","Waiting for a more recent GPS position.");
    } else {
      try {
        const here=point(pos);
        sending=api("riders/"+session.id+"/location","POST",here);
        await sending;
        if(!sharing || run!==gpsRun) return;
        lastFix=Date.now();
        mark("driver",here);
        const far=map && map.distance(coords(here),coords(state.pickup))>state.radius_m;
        text("gpsState","Sharing GPS · ±"+Math.round(pos.coords.accuracy)+" m. "+
          (far&&!state.rider_id?"Move within "+state.radius_m/1000+" km of pickup to receive the offer.":"Keep this page in the foreground."));
        if(!state.rider_id) await poll();
      } catch {text("gpsState","Could not send position. Retrying…");}
    }
    if(run===gpsRun)pingTimer=setTimeout(()=>ping(run),5000);
  },err=>{
    if(run!==gpsRun)return;
    if(err.code===1) {
      stopGPS();
      text("gpsState","GPS permission denied. Enable location for this site and try again.");
    } else {
      text("gpsState","GPS unavailable. Waiting for a fresh position…");
      pingTimer=setTimeout(()=>ping(run),5000);
    }
  },geo);
}

async function stopGPS(notify=true){
  sharing=false;gpsRun++;lastFix=0;
  clearTimeout(pingTimer);
  mark("driver",null);
  text("gpsToggle","Start sharing GPS");
  text("gpsState","Location sharing stopped.");
  hide("action");
  if(notify){
    try{await sending;}catch{}
    try{await api("live/location","DELETE");}
    catch{message("Device tracking stopped. Your last fix expires in 60 seconds.");}
  }
}
bind("gpsToggle",async()=>{
  if(sharing)return stopGPS();
  if(!navigator.geolocation)throw Error("Your browser cannot provide location.");
  sharing=true;
  text("gpsToggle","Stop sharing GPS");
  text("gpsState","Waiting for GPS permission and a fresh fix…");
  ping(++gpsRun);
});
window.addEventListener("pagehide",()=>{
  if(sharing){
    stopGPS(false);
    fetch("/api/live/location",{method:"DELETE",headers:{Authorization:"Bearer "+session.token},keepalive:true}).catch(()=>{});
  }
});

function updateAction(){
  if(!rider||!state||done())return;
  const online=sharing&&Date.now()-lastFix<60000;
  const seconds=Math.ceil((Date.parse(currentOffer?.expires_at)-Date.now())/1000);
  if(!online || (!state.rider_id && !(seconds>0))){hide("action");return;}
  hide("action",false);
  text("action",!state.rider_id?"Accept offer · "+seconds+"s":state.status==="READY"?"Confirm pickup":"Confirm delivery");
}

bind("action",async()=>{
  if(!state.rider_id){
    await api("riders/"+session.id+"/offers/"+currentOffer.offer_id+"/accept","POST");
    currentOffer=null;
  } else {
    await api("orders/"+state.id+"/status","POST",{status:state.status==="READY"?"PICKED_UP":"DELIVERED"});
  }
  await poll();
});
bind("cancel",async()=>{
  if(confirm("Cancel this delivery and end tracking?")){
    await api("live/cancel","POST");
    await poll();
  }
});
for(const id of ["support","delay"])bind(id,async()=>{
  const data=await api("support/ask","POST",{order_id:state.id,question:$(id).textContent});
  text("answer",data.answer);
});
$("again").onclick=()=>{
  sessionStorage.removeItem(sessionKey);
  location.assign("/");
};

function estimate(seconds,metres,basis){
  hide("estimate",false);
  text("eta",Math.max(1,Math.ceil(seconds/60))+" min");
  text("distance",metres===null?"":metres<1000?Math.round(metres)+" m":(metres/1000).toFixed(1)+" km");
  text("basis",basis);
}
function clearRoute(){
  routeLayer?.remove();routeLayer=null;lastRoute=null;lastTry=0;
  hide("estimate");
}
async function roads(){
  if(done() || !state.delivery || (state.rider_id&&!state.rider_location)){
    clearRoute();return;
  }
  const stage=state.status+":"+String(state.rider_id);
  if(requesting || (lastRoute===stage && Date.now()-lastTry<15000) || Date.now()-lastTry<3000)return;
  requesting=true;lastTry=Date.now();
  const first=lastRoute!==stage;
  lastRoute=stage;
  try{
    const road=await api("live/route");
    if(done()||lastRoute!==stage||state.status+":"+String(state.rider_id)!==stage)return;
    routeLayer?.remove();
    if(map){
      routeLayer=L.polyline(road.geometry.map(([x,y])=>[y,x]),
        {color:"#243a65",weight:5,opacity:.95,lineJoin:"round"}).addTo(map);
      if(first)fit();
    }
    const detail=!state.rider_id?"Drive from pickup · excludes rider wait":
      road.via_pickup?"Est. arrival via pickup":"Est. arrival";
    const arrival=new Date(Date.now()+road.eta_seconds*1000).toLocaleTimeString("en-IN",{hour:"numeric",minute:"2-digit"});
    estimate(road.eta_seconds,road.distance_m,detail+(state.rider_id?" by "+arrival:"")+" · OSRM, no traffic data");
  }catch{
    if(lastRoute!==stage||done())return;
    routeLayer?.remove();routeLayer=null;
    if(state.eta_seconds)estimate(state.eta_seconds,null,"Approximate ETA · road directions unavailable");
  }finally{requesting=false;}
}

function render(next){
  const before=state;
  state=next;
  const assigned=!!state.rider_id;
  const arrived=state.status==="DELIVERED";
  const collected=state.status==="PICKED_UP";
  const fresh=assigned&&!!state.rider_location;
  const changed=!before||before.status!==state.status||before.rider_id!==state.rider_id;
  if(changed){clearRoute();text("answer","");}
  mark("pickup",state.pickup);
  mark("delivery",state.delivery);
  if(!rider||assigned)mark("driver",fresh?state.rider_location:null);
  if(changed)fit();
  text("orderNo","#"+state.id.slice(0,8).toUpperCase());
  text("role",rider?"Rider":"Customer");
  text("parcel",state.item);
  text("price",money(state.total)+" · Mock payment");
  const headline=done()?(arrived?"Delivered":"Cancelled"):assigned?
    (collected?"On the way":rider?"Go to pickup":"Rider assigned"):
    rider?"Ready for pickup":state.joined?"Waiting for rider":"Invite your rider";
  text("phase",headline);
  let detail=state.joined?"Your rider has joined. Waiting for GPS and offer acceptance.":"Your pickup is ready. Connect a rider to begin tracking.";
  if(assigned)detail=fresh?(collected?"Traveling to the delivery point.":"The rider is heading to pickup."):"Rider location unavailable. Waiting for a fresh GPS fix.";
  if(rider)detail=assigned?(collected?"Confirm delivery after handoff.":"Confirm when you have collected the package."):
    "Share your location near the pickup to receive an offer. The customer sees your GPS after acceptance. OSRM processes route coordinates.";
  if(done())detail=arrived?"The rider confirmed delivery. Live location sharing has ended.":"This trip has ended. Location sharing is off.";
  text("description",detail);
  text("hint",done()?headline:fresh?"Live GPS":assigned?"GPS offline":rider?"Pickup point":"Pickup to drop-off");
  $("hint").classList.toggle("online",fresh&&!done());
  hide("invitation",rider||state.joined||done());
  hide("cancel",rider||collected||done());
  hide("riderControls",!rider||done());
  hide("helpBox",rider||done());
  hide("again",!done());
  if(state.joined)hide("linkValue");
  if(rider){
    const goal=collected?state.delivery:state.pickup;
    $("navigate").href="https://www.google.com/maps/dir/?api=1&travelmode=driving&destination="+coords(goal).join(",");
    updateAction();
  }
  if(done()){
    if(sharing)stopGPS(false);
    stopLocal();
    clearInterval(tripTimer);clearInterval(offerTimer);feed?.abort();
  }
  roads();
}

async function poll(){
  if(updating||done())return;
  updating=true;
  try{
    const data=await api("live/state");
    if(rider&&!data.rider_id && data.status==="READY" && sharing){
      const pending=await api("riders/"+session.id+"/offers");
      currentOffer=pending.offers.find(o=>o.order_id===data.id);
    }
    if(!done())render(data);
  }catch(e){
    if([401,404,410].includes(e.status)){
      clearInterval(tripTimer);clearInterval(offerTimer);feed?.abort();
      if(sharing)stopGPS(false);
      message("Delivery session expired. Start a new delivery.");
      hide("again",false);hide("riderControls");hide("invitation");
    }else text("hint","Reconnecting…");
  }finally{updating=false;}
}

// The authorization header stays out of URLs. Recover via a fresh snapshot on reconnect.
async function track(){
  feed=new AbortController();
  while(!done()&&!feed.signal.aborted){
    try{
      const res=await fetch("/api/orders/"+state.id+"/track",{
        signal:feed.signal,headers:{Authorization:"Bearer "+session.token}});
      if(!res.ok)throw Error();
      const reader=res.body.pipeThrough(new TextDecoderStream()).getReader();
      let buffer="";
      while(!done()){
        const part=await reader.read();
        if(part.done)break;
        buffer+=part.value;
        const events=buffer.split("\n\n");
        buffer=events.pop();
        for(const event of events){
          const line=event.split("\n").find(l=>l.startsWith("data:"));
          if(line&&!done())render({...state,...JSON.parse(line.slice(5))});
        }
      }
    }catch{if(!done())text("hint","Reconnecting…");}
    if(!done())await new Promise(resolve=>setTimeout(resolve,3000));
  }
}
async function start(){
  hide("retry");message("");
  for(const id of ["join","setup","journey"])hide(id);
  $("map").classList.remove("picking");
  if(rider && (!session || (invite&&invite!==session.used))){
    hide("join",false);text("hint","Rider invitation");
    if(!invite){hide("redeem");text("joinMsg","Ask the customer for a private rider link.");}
    return;
  }
  if(!rider&&!session?.order){
    hide("setup",false);$("map").classList.add("picking");select("pickup");return;
  }
  try{
    const data=await api("live/state");
    hide("journey",false);render(data);
    if(done())return;
    if(!rider)track();
    else offerTimer=setInterval(updateAction,1000);
    tripTimer=setInterval(()=>{if(rider||!state.joined)poll();else roads();},rider?2500:5000);
  }catch(e){
    message(e.message);
    if([401,404,410].includes(e.status)){
      sessionStorage.removeItem(sessionKey);session=null;
    }
    hide("retry",false);
  }
}
$("retry").onclick=start;
makeMap();
start();
