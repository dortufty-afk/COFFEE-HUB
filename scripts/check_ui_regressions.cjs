const fs=require('fs'),vm=require('vm'),assert=require('assert');
const html=fs.readFileSync('apps/web/index.html','utf8');
const restore=html.slice(html.indexOf('function restoreCart()'),html.indexOf('let currentRole='));
const parse=html.slice(html.indexOf('function parseMoney('),html.indexOf("$('close').onclick"));
const context={localStorage:{cart:'{broken'}};vm.createContext(context);vm.runInContext(restore+parse,context);
assert.strictEqual(JSON.stringify(context.restoreCart()),'{}');
context.localStorage.cart='{"1":2,"2":-1,"3":1.5,"evil":4}';assert.strictEqual(JSON.stringify(context.restoreCart()),'{"1":2}');
assert.strictEqual(context.parseMoney('19,99'),1999);assert.strictEqual(context.parseMoney('0.01'),1);assert.strictEqual(context.parseMoney('1000000'),100000000);
for(const input of ['','-1','NaN','1.001','1e3'])assert.throws(()=>context.parseMoney(input));
console.log('Frontend calculation and damaged-cart regression checks passed');

// A failed warehouse request must never expose every application section.
const enterSource=html.slice(html.indexOf('async function enter(){'),html.indexOf('\nasync function loadStaff'));
(async()=>{
 for(const role of ['barista','admin','owner','sysadmin']){
  const ids=['auth','exit','navigation','workspace','stock','recipesPanel','operations','management','summaryPanel','staff','servicePanel','importsPanel','returnForm','backupButton'];
  const elements=Object.fromEntries(ids.map(id=>[id,{hidden:true}]));let shown='';const errors=[];
  const c={currentRole:'',$:id=>elements[id],api:async()=>({role}),document:{body:{classList:{remove(){}}}},showPage:name=>{shown=name;elements[{pos:'workspace',reports:'summaryPanel',staff:'staff'}[name]].hidden=false},refresh:async()=>{},drawMenuList(){},loadStock:async()=>{throw Error('warehouse unavailable')},loadRecipes:async()=>{},loadDrafts:async()=>{},loadStaff:async()=>{},loadMenuGroups:async()=>{},error:e=>errors.push(e.message)};
  vm.createContext(c);vm.runInContext(enterSource,c);await c.enter();
  assert.strictEqual(shown,role==='owner'?'reports':role==='sysadmin'?'staff':'pos');
  assert.strictEqual(elements.stock.hidden,true);assert.strictEqual(elements.recipesPanel.hidden,true);assert.strictEqual(elements.operations.hidden,true);
  assert.strictEqual(elements.navigation.hidden,false);assert.strictEqual(errors.length,1);
 }
 console.log('Navigation survives warehouse loading failure for all four roles');
})().catch(e=>{console.error(e);process.exitCode=1});
