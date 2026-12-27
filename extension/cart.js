"use strict";
const el = id => document.getElementById(id);
const money = n => (n/100).toLocaleString("it-IT", {style:"currency",currency:"EUR"});
const cartUrl = "https://www.amazon.it/gp/cart/view.html";
const productUrl = asin => "https://www.amazon.it/dp/" + asin;
const pause = ms => new Promise(resolve => setTimeout(resolve,ms));
let plan;
function compare(cart, item) {
  const found = cart.filter(row => row.asin === item.asin);
  if (!found.length) return false;
  const row = found[0];
  if (found.length !== 1 || row.qty !== item.qty || row.price !== item.price ||
      !row.seller || row.seller !== item.seller) {
    throw Error(item.asin + " già presente con dati diversi o incompleti. Controlla il carrello.");
  }
  return true;
}
function snapshot(items) {
  return JSON.stringify(items.map(i => [i.asin,i.price,i.qty,i.seller]).sort());
}
async function inspect(url, func, args=[]) {
  const tab = await chrome.tabs.create({url,active:false});
  try {
    for(let i=0;i<80;i++){
      await pause(250);
      const current = await chrome.tabs.get(tab.id);
      if (current.status !== "complete") continue;
      if (!current.url?.startsWith("https://www.amazon.it/")) break;
      const [injection] = await chrome.scripting.executeScript({target:{tabId:tab.id},func,args});
      const result = injection?.result;
      if (!result || result.error) throw Error(result?.error || "Risposta Amazon non leggibile.");
      if (args[1]) await pause(3500);
      return result;
    }
    throw Error("Pagina non disponibile. Controlla l'accesso ad Amazon.it.");
  } finally {
    const current = await chrome.tabs.get(tab.id).catch(()=>null);
    if (current && !current.active && current.url?.startsWith("https://www.amazon.it/"))
      await chrome.tabs.remove(tab.id).catch(()=>{});
  }
}
async function getCart() {
  const {items} = await inspect(cartUrl,readCart);
  if (!Array.isArray(items)) throw Error("Carrello non leggibile.");
  return items;
}
function show(item, present) {
  const line = document.createElement("article");
  const link = document.createElement("a");
  link.textContent = item.title;
  link.href = productUrl(item.asin);
  link.target = "_blank";
  link.rel = "noreferrer";
  line.append(link,document.createElement("br"),
    item.asin + " · " + item.seller + " · " + item.qty + " × " + money(item.price),
    document.createElement("br"),present ? "Già presente" : "Da aggiungere");
  el("rows").append(line);
}
async function review(){
  plan = null;
  el("rows").replaceChildren();
  const code = el("code").value.trim();
  if (!/^[\w-]{22}$/.test(code)) throw Error("Controlla il codice.");
  const response = await fetch("http://127.0.0.1:18431/buywise-cart",{
    method:"POST",headers:{"X-BuyWise-Code":code},credentials:"omit",redirect:"error",cache:"no-store"
  });
  if (!response.ok) throw Error("Codice non valido o scaduto. Richiedi un nuovo preventivo.");
  const {items,remaining} = await response.json();
  const expires = Date.now()+remaining*1000;
  if (!Array.isArray(items) || !items.length || items.length>5 || !Number.isFinite(expires) ||
      new Set(items.map(i=>i.asin)).size!==items.length ||
      items.some(i=> !/^[A-Z0-9]{10}$/.test(i.asin) || !Number.isSafeInteger(i.qty) ||
        i.qty<1 || i.qty>10 || !Number.isSafeInteger(i.price) || i.price<=0 || !i.title || !i.seller))
    throw Error("Preventivo non valido.");
  el("status").textContent = "Controllo il carrello…";
  const cart = await getCart();
  const pending = [];
  for (const item of items) {
    const present = compare(cart,item);
    if (!present) {
      el("status").textContent = "Controllo " + item.asin + "…";
      await inspect(productUrl(item.asin), productAction,[item,false]);
      pending.push(item);
    }
    show(item,present);
  }
  if (!pending.length) { el("status").textContent="Tutto già presente."; return; }
  plan = {pending,expires,cart};
  el("status").textContent="Verifica gli articoli. Nessun ordine verrà effettuato.";
  el("add").textContent="Aggiungi · "+money(pending.reduce((sum,i)=>sum+i.qty*i.price,0))+" esclusa spedizione";
  el("add").hidden=false;
}
async function applyPlan(){
  const {pending,expires,cart} = plan;
  plan = null;
  let previous = cart;
  for (const item of pending){
    el("status").textContent = "Ricontrollo " + item.asin + "…";
    if(snapshot(previous)!==snapshot(await getCart())) throw Error("Carrello cambiato.");
    if(Date.now()>=expires) throw Error("Preventivo scaduto.");
    await inspect(productUrl(item.asin),productAction,[item,true]);
    const next = await getCart();
    if(snapshot(previous)!==snapshot(next.filter(i=>i.asin!==item.asin)) || !compare(next,item))
      throw Error("Modifica non verificata.");
    previous=next;
  }
  el("rows").replaceChildren();
  pending.forEach(i=>show(i,true));
  el("status").textContent="Articoli aggiunti e carrello riletto. Controlla il totale su Amazon.";
}
async function run(action){
  el("check").disabled=el("review").disabled=el("code").disabled=true;
  el("add").hidden=true;
  try { await action(); }
  catch(e) {
    plan=null;
    el("status").textContent=e.message+(action===asyncAddition?" Potrebbero esserci aggiunte parziali. Controlla Amazon prima di riprovare.":"");
  } finally { el("check").disabled=el("review").disabled=el("code").disabled=false; }
}
el("code").oninput=()=>{plan=null;el("add").hidden=true;el("rows").replaceChildren();};
el("review").onclick=()=>run(review);
el("add").onclick=()=>{if(plan)run(asyncAddition);};

async function asyncAddition(){
  await navigator.locks.request("buywise-cart", {ifAvailable:true}, async lock=>{
    if(!lock) throw Error("Aggiunta in corso in un’altra scheda.");
    await applyPlan();
  });
}

el("check").onclick=()=>run(async ()=>{
  plan=null;
  el("rows").replaceChildren();
  el("status").textContent="Leggo il carrello senza modificarlo…";
  const cart=await getCart();
  const total=cart.reduce((sum,i)=>sum+i.qty,0);
  el("status").textContent="Lettura riuscita. Articoli nel carrello: "+total+". Nessuna modifica.";
});
