const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const source = fs.readFileSync(__dirname+'/cart.js','utf8');
const item={asin:"B012345678",title:"Mouse",price:1000,qty:1,seller:"Negozio"};
function setup(){
  const nodes={};
  const node=()=>({append(){},replaceChildren(){}});
  const document={createElement:node,getElementById:id=>nodes[id]??=node()};
  const ctx=vm.createContext({document,Intl,productAction(){},readCart(){},calls:[],cart:[],item});
  vm.runInContext(source+`
    getCart=async()=>cart.slice();
    inspect=async(url,func,[row,add])=>{if(add){calls.push(row);cart.push(row)}};
    plan={pending:[item],expires:Date.now()+10000,cart:[]};
  `,ctx);
  return ctx;
}
test('Aggiunta singola con rilettura e blocco duplicati',async()=>{
  const ctx=setup();
  await ctx.applyPlan();
  assert.equal(ctx.calls.length,1);
  assert.equal(ctx.compare(ctx.cart,item),true);
  assert.throws(()=>ctx.compare(ctx.cart,{...item,qty:2}));
  assert.throws(()=>ctx.compare(ctx.cart,{...item,seller:"Diverso"}));
});
test('Nessuna aggiunta dopo modifica esterna o scadenza',async()=>{
  const ctx=setup();
  ctx.cart.push(item);
  await assert.rejects(ctx.applyPlan(),/cambiato/);
  assert.equal(ctx.calls.length,0);
  const expired=setup();
  vm.runInContext("plan.expires=0",expired);
  await assert.rejects(expired.applyPlan(),/scaduto/);
  assert.equal(expired.calls.length,0);
});
test('Una rilettura incoerente interrompe il lotto senza ritentare',async()=>{
  const ctx=setup();
  vm.runInContext('inspect=async()=>{calls.push(item)}',ctx);
  await assert.rejects(ctx.applyPlan(),/non verificata/);
  assert.equal(ctx.calls.length,1);
});
