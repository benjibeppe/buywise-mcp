// Run with node --test extension/test-amazon.cjs. No browser, credentials or network.
const test = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
const code = fs.readFileSync(__dirname + "/amazon.js", "utf8");
const expected = {asin:"B012345678", title:"Mouse", price:1099, seller:"Negozio", qty:1};
const text = textContent => ({textContent});
function setup() {
  const origin = "https://www.amazon.it";
  const location = new URL(origin + "/dp/" + expected.asin);
  const fields = {
    ASIN:expected.asin, "items[0.base][asin]":expected.asin,
    offerListingID:"X", "items[0.base][offerListingId]":"X",
    "items[0.base][customerVisiblePrice][amount]":"10.99",
    "items[0.base][customerVisiblePrice][currencyCode]":"EUR",
    "items[0.base][quantity]":"1", merchantID:"STORE"
  };
  const merchant = {dataset:{csaCAsin:expected.asin}, querySelectorAll: s =>
    s.startsWith("a#") ? [{href:origin+"/gp/help?seller=STORE"}] : [text("Negozio")]};
  const form = {method:"post", querySelector:()=>null, querySelectorAll(s) {
    if (s.startsWith("input")) return [{value:fields[s.split('"')[1]]}];
    if (s.startsWith("#corePrice")) return [text("10,99€")];
    if (s.startsWith("#merchant")) return [merchant];
    if (s.startsWith("select")) return [select];
    return [];
  }};
  const select = {form, matches:()=>false, value:"1", options:[{value:"1"},{value:"2"}],
    dispatchEvent() {fields["items[0.base][quantity]"]=this.value;}};
  const button = {form, type:"submit", name:"submit.add-to-cart", matches:()=>false, closest:()=>null,
    getClientRects:()=>[{}], getAttribute:()=>"/cart/add-to-cart", formAction:origin+"/cart/add-to-cart",
    clicks:0, click(){this.clicks++;}};
  const nodes = {"h1#title #productTitle":[text("Mouse")], "#buybox form#addToCart":[form],
    "#add-to-cart-button":[button], "#nav-link-accountList-nav-line-1":[text("Ciao, Utente")]};
  const document = {readyState:"complete", querySelectorAll:s=>nodes[s]||[], querySelector:s=>nodes[s]?.[0]};
  const context = {location, document, URL, Event};
  vm.runInNewContext(code,context);
  return {...context, nodes, fields, button, select};
}

test("Anteprima senza modifiche, aggiunta solo per la quantità confermata",()=>{
  const {productAction,button,select}=setup();
  const offer={...expected,qty:2};
  assert.deepEqual({...productAction(offer,false)},offer);
  assert.equal(select.value,"1");
  assert.equal(button.clicks,0);
  assert.deepEqual({...productAction(offer,true)},offer);
  assert.equal(button.clicks,1);
  assert.equal(select.value,"2");
});

test("Dati incompleti, varianti, prezzo e venditore divergenti bloccano il click",()=>{
  const {productAction,button,fields}=setup();
  for (const k in expected) assert.ok(productAction({...expected,[k]:undefined},true).error);
  for (const diff of [{title:"Altro"},{asin:"B000000000"},{price:1100},{qty:3},{seller:"Altro"}])
    assert.ok(productAction({...expected,...diff},true).error);
  fields["items[0.base][asin]"]="B111111111";
  assert.ok(productAction(expected,true).error);
  assert.equal(button.clicks,0);
});

test("Controllo ripetuto se il cambio quantità modifica il venditore",()=>{
  const {productAction,button,fields,select}=setup();
  select.dispatchEvent=()=>{fields.merchantID="OTHER";fields["items[0.base][quantity]"]="2";};
  assert.ok(productAction({...expected,qty:2},true).error);
  assert.equal(button.clicks,0);
});

test("Accesso richiesto o CTA differente bloccano l'azione",()=>{
  const {productAction,button,nodes}=setup();
  nodes["#nav-link-accountList-nav-line-1"]=[text("Ciao, accedi")];
  assert.ok(productAction(expected,true).error);
  nodes["#nav-link-accountList-nav-line-1"]=[text("Ciao, Utente")];
  button.getAttribute=()=>"/checkout";
  assert.ok(productAction(expected,true).error);
  assert.equal(button.clicks,0);
});

test("La quantità del carrello deve essere leggibile e coerente col totale",()=>{
  const {location,readCart,nodes}=setup();
  location.pathname="/gp/cart/view.html";
  const row={dataset:{asin:expected.asin,quantity:"2"},
    querySelector:s=>s.includes("title")?text("Mouse"):null,
    querySelectorAll:s=>s.includes("price")?[text("10,99 €")]:[]};
  nodes["#sc-active-cart"]=[{querySelectorAll:()=>[row]}];
  nodes["#nav-cart-count"]=[text("2")];
  const [item]=readCart().items;
  assert.equal(item.qty,2);
  assert.equal(item.price,1099);
  row.dataset.quantity="1";
  assert.ok(readCart().error);
  delete row.dataset.quantity;
  assert.ok(readCart().error);
});
