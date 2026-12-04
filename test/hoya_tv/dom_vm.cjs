'use strict';
// Lightweight DOM execution harness. It verifies data and handlers, not browser layout.
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const assert = require('assert');
const base = path.resolve(__dirname, '../../services/hoya-tv');
const decode = s => String(s).replace(/&(amp|lt|gt|quot|#39|#x27);/g, (_,x)=>({amp:'&',lt:'<',gt:'>',quot:'"','#39':"'",'#x27':"'"}[x]));
const voids = new Set('area base br col embed hr img input link meta param source track wbr'.split(' '));
function selectorParts(s) { return s.trim().split(/\s+(?![^\[]*\])/); }
function matchSimple(el, selector) {
  if(!(el instanceof Element)) return false;
  let s=selector, checked=false;
  if(s.includes(':checked')) { checked=true;s=s.replace(':checked',''); }
  if(checked&&!el.checked) return false;
  const attrMatches=[...s.matchAll(/\[([\w-]+)(?:=(["']?)(.*?)\2)?\]/g)];
  for(const [,key,,val] of attrMatches) {
    if(key==='open' && el.open===false) return false;
    if(!el.hasAttribute(key) && !(key==='open'&&el.open)) return false;
    if(val!==undefined&&el.getAttribute(key)!==val) return false;
  }
  s=s.replace(/\[[^\]]*\]/g,'');
  const id=s.match(/#([\w-]+)/); if(id&&el.id!==id[1]) return false;
  for(const [,cl] of s.matchAll(/\.([\w-]+)/g)) if(!el.classList.contains(cl)) return false;
  const tag=s.match(/^[\w-]+/);if(tag&&el.tagName!==tag[0].toUpperCase()) return false;
  return true;
}
function matches(el,selector) {
  const p=selectorParts(selector);if(!matchSimple(el,p.pop())) return false;
  let parent=el.parentElement;
  while(p.length) {const wanted=p.pop();while(parent&&!matchSimple(parent,wanted)) parent=parent.parentElement;if(!parent)return false;parent=parent.parentElement;}
  return true;
}
class Element {
  constructor(tag,attrs={}) { this.tagName=tag.toUpperCase();this.attrs={...attrs};this.childNodes=[];this.parentElement=null;this.listeners={};this.style={};this._value=undefined;this.scrollTop=0;
    this.classList={contains:x=>this.classes().includes(x),add:(...xs)=>this.setClasses([...this.classes(),...xs]),remove:(...xs)=>this.setClasses(this.classes().filter(x=>!xs.includes(x))),toggle:(x,force)=>{const now=force===undefined?!this.classes().includes(x):!!force;now?this.classList.add(x):this.classList.remove(x);return now;}};
    this.dataset=new Proxy({}, {get:(_,x)=>this.getAttribute('data-'+String(x).replace(/[A-Z]/g,c=>'-'+c.toLowerCase())),set:(_,x,v)=>{this.setAttribute('data-'+String(x).replace(/[A-Z]/g,c=>'-'+c.toLowerCase()),v);return true;}});
  }
  get id(){return this.attrs.id||'';} set id(v){this.attrs.id=String(v);}
  get className(){return this.attrs.class||'';}set className(v){this.attrs.class=String(v);}
  classes(){return (this.attrs.class||'').split(/\s+/).filter(Boolean);}setClasses(xs){this.attrs.class=[...new Set(xs)].join(' ');}
  get children(){return this.childNodes.filter(x=>x instanceof Element);}
  appendChild(el){this.childNodes.push(el);if(el instanceof Element)el.parentElement=this;return el;}
  remove(){if(this.parentElement)this.parentElement.childNodes=this.parentElement.childNodes.filter(x=>x!==this);this.parentElement=null;}
  setAttribute(k,v){this.attrs[k]=String(v);}getAttribute(k){return Object.prototype.hasOwnProperty.call(this.attrs,k)?this.attrs[k]:null;}hasAttribute(k){return Object.prototype.hasOwnProperty.call(this.attrs,k);}removeAttribute(k){delete this.attrs[k];}
  get innerHTML(){return this.childNodes.map(x=>x instanceof Element?x.outerHTML:x).join('');}set innerHTML(v){this.childNodes=[];parse(String(v),this);}
  get outerHTML(){return '<'+this.tagName.toLowerCase()+Object.entries(this.attrs).map(([k,v])=>' '+k+'="'+String(v).replace(/"/g,'&quot;')+'"').join('')+'>'+this.innerHTML+(voids.has(this.tagName.toLowerCase())?'':'</'+this.tagName.toLowerCase()+'>');}
  get textContent(){return decode(this.childNodes.map(x=>x instanceof Element?x.textContent:x).join(''));}set textContent(v){this.childNodes=[String(v)];}
  get value(){if(this._value!==undefined)return this._value;if(this.tagName==='SELECT'){const o=this.querySelector('option[selected]')||this.querySelector('option');return o?o.getAttribute('value')||o.textContent:'';}return this.attrs.value||'';}set value(v){this._value=String(v);}
  get type(){return this.attrs.type||'';}get checked(){return this._checked===undefined?this.hasAttribute('checked'):this._checked;}set checked(v){this._checked=!!v;}
  get hidden(){return this.hasAttribute('hidden');}set hidden(v){v?this.attrs.hidden='':delete this.attrs.hidden;}
  get disabled(){return this.hasAttribute('disabled');}set disabled(v){v?this.attrs.disabled='':delete this.attrs.disabled;}
  get open(){return this.hasAttribute('open');}set open(v){v?this.attrs.open='':delete this.attrs.open;}
  querySelectorAll(sel){const all=[];function visit(p){for(const c of p.children){if(sel.split(',').some(s=>matches(c,s.trim())))all.push(c);visit(c);}}visit(this);return all;}
  querySelector(sel){return this.querySelectorAll(sel)[0]||null;}
  closest(sel){let p=this;while(p){if(matches(p,sel))return p;p=p.parentElement;}return null;}
  addEventListener(type,cb){(this.listeners[type]||(this.listeners[type]=[])).push(cb);}
  dispatch(type,extra={}){const event={type,target:this,preventDefault(){this.defaultPrevented=true;},stopPropagation(){this.stopped=true;},...extra};let el=this;while(el){event.currentTarget=el;for(const cb of el.listeners[type]||[])cb.call(el,event);if(event.stopped)break;el=el.parentElement;}return event;}
  click(){if(!this.disabled)this.dispatch('click');}
  focus(){document.activeElement=this;}
  scrollIntoView(){}
}
function parse(html,parent){const stack=[parent];const tokens=html.match(/<!--[\s\S]*?-->|<![^>]*>|<\/?[^>]+>|[^<]+/g)||[];for(const tok of tokens){if(tok.startsWith('<!'))continue;if(tok.startsWith('</')){const name=tok.slice(2,-1).trim().toUpperCase();while(stack.length>1){const el=stack.pop();if(el.tagName===name)break;}continue;}if(tok.startsWith('<')){const m=tok.match(/^<([\w-]+)/);if(!m)continue;const tag=m[1],attrs={};const str=tok.slice(m[0].length).replace(/\/?\s*>$/,'');for(const a of str.matchAll(/([^\s=]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+)))?/g))attrs[a[1]]=decode(a[2]??a[3]??a[4]??'');const el=new Element(tag,attrs);stack.at(-1).appendChild(el);if(!voids.has(tag.toLowerCase())&&!tok.endsWith('/>'))stack.push(el);}else stack.at(-1).appendChild(tok);}}
const document=new Element('document');
parse(fs.readFileSync(path.join(base,'frontend/layout.html'),'utf8'),document);
document.getElementById=id=>document.querySelector('#'+id);
document.createElement=tag=>new Element(tag);
document.body=document.querySelector('body');document.documentElement=document.querySelector('html');document.activeElement=null;
document.fullscreenElement=null;document.body.requestFullscreen=()=>{document.fullscreenElement=document.body;return Promise.resolve();};document.exitFullscreen=()=>{document.fullscreenElement=null;return Promise.resolve();};
const data=JSON.parse(fs.readFileSync(process.env.HOYA_V7_SAMPLE,'utf8'));
document.getElementById('hoya-data').textContent=JSON.stringify(data);
const saved={};const localStorage={getItem:k=>saved[k]??null,setItem:(k,v)=>{saved[k]=String(v);},removeItem:k=>delete saved[k]};
const window={document,localStorage,addEventListener(type,cb){(this.listeners[type]||(this.listeners[type]=[])).push(cb);},listeners:{},print(){},matchMedia(){return {matches:false,addEventListener(){}};},scrollTo(){}};window.window=window;window.parent=window;window.scrollX=0;window.scrollY=0;
const context=vm.createContext({window,document,localStorage,console,Set,Map,Array,Object,Number,String,Date,Intl,JSON,Math,RegExp,Boolean,decodeURIComponent,encodeURIComponent,Blob,URL:{createObjectURL:()=> 'blob:test',revokeObjectURL(){}},setTimeout:fn=>fn(),setInterval(){},clearTimeout(){}});
let code=fs.readFileSync(path.join(base,'frontend/painel.js'),'utf8');
const tail=code.lastIndexOf('})();');assert(tail>0);
code=code.slice(0,tail)+"window.__hoyaEval = function(expression){return eval(expression);};"+code.slice(tail);
vm.runInContext(code,context,{timeout:15000});
function evaluate(expr){return window.__hoyaEval(expr);}
module.exports={base,document,window,data,evaluate,assert,fs,path};
if(require.main===module){console.log(JSON.stringify({status:'initialized',tab:evaluate('state.tab'),agents:data.agents.length,queues:data.queues.length,sessions:data.sessions.length,renderedCharacters:document.getElementById('view-monitor').innerHTML.length}));}
