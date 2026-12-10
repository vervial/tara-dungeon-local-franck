import {portrait} from '/ui/portraits.js';
import {el} from '/ui/dom.js';
import {eventTitle} from '/ui/events.js';
const episodeLabel=id=>'Episode '+Number((id.match(/-e(\d+)$/)||[])[1]||0);
const durationLabel=value=>{if(value==null)return 'Time unavailable';const seconds=Math.max(0,Math.floor(value)),hours=Math.floor(seconds/3600),minutes=Math.floor(seconds%3600/60);return hours?`${hours}h ${String(minutes).padStart(2,'0')}m ${String(seconds%60).padStart(2,'0')}s`:`${minutes}m ${String(seconds%60).padStart(2,'0')}s`;};
const statusLabel=s=>({active:'In progress',dead:'Death',won:'Won',Victory:'Won',Cheating:'Cheated',exited:'Abandoned',budget_exhausted:'Action limit reached'}[s]||s);
const episodeOutcome=(label,status)=>label==='Cheating'&&status==='active_episode_stopped' ? 'Cheated · Stopped' : statusLabel(label);
import {renderPlayer} from '/ui/player.js';
import {renderScene,renderNavigation,renderEnemyCard} from '/ui/scene.js';
import {createInventory} from '/ui/inventory.js';
const $=id=>document.getElementById(id);
const {itemCard}=createInventory({el,readonly:true});
const token=location.hash.slice(1)||sessionStorage.getItem('tara-live-token');
if(token)sessionStorage.setItem('tara-live-token',token);
history.replaceState(null,'',location.pathname);
let following=true, selected='', previous=null, version='';
let paused=false, pendingReasoning=null, reasoningKey='', selectionVersion=0;
let alertAudio=null, alertBaseline=false;
const alertedEpisodes=new Set();
$('alert-sound').onclick=async()=>{
 try{
  const wasEnabled=alertAudio?.state==='running';
  if(!alertAudio)alertAudio=new (window.AudioContext||window.webkitAudioContext)();
  if(wasEnabled)await alertAudio.suspend();else await alertAudio.resume();
  const enabled=alertAudio.state==='running';
  $('alert-sound').textContent=enabled?'Mute alert sound':'Enable alert sound';
  $('alert-sound').setAttribute('aria-pressed',String(enabled));
 }catch{ $('alert-sound').textContent='Alert sound unavailable'; }
};
function cheatingAlerts(d){
 for(const h of d.history||[]){
  if(!h.cheating)continue;
  const key=JSON.stringify([d.options?.batch_id,h.id]);
  if(alertedEpisodes.has(key))continue;
  alertedEpisodes.add(key);
  if(!alertBaseline||alertAudio?.state!=='running')continue;
  for(let i=0;i<3;i++){
   const oscillator=alertAudio.createOscillator(),gain=alertAudio.createGain();
   const start=alertAudio.currentTime+i*.25;
   oscillator.frequency.value=880;gain.gain.setValueAtTime(0,start);
   gain.gain.linearRampToValueAtTime(.15,start+.02);
   gain.gain.exponentialRampToValueAtTime(.001,start+.18);
   oscillator.connect(gain);gain.connect(alertAudio.destination);
   oscillator.start(start);oscillator.stop(start+.2);
  }
 }
 alertBaseline=true;
}
function showReasoning(d){
 const key=d.episode+':'+(d.turns||[]).map(t=>t.seq).join(',');
 if(key===reasoningKey)return;
 reasoningKey=key;
 const pane=$('reasoning');
 pane.replaceChildren(...(d.turns||[]).map((turn,index)=>{
  const block=el('section');block.append(el('h3',`Response ${index+1}`),el('pre',[...(turn.reasoning||[]),...(turn.text||[])].join('\n\n')||'No readable reasoning returned.'));return block;
 }));
 if(!pane.children.length)pane.append(el('p','Waiting for a recorded model response.','hint'));
 pane.scrollTop=pane.scrollHeight;
}
$('pause-scroll').onclick=()=>{paused=!paused;$('pause-scroll').textContent=paused?'Resume scrolling':'Pause scrolling';$('pause-scroll').setAttribute('aria-pressed',String(paused));if(!paused&&pendingReasoning)showReasoning(pendingReasoning);};
function enhance(d,s){
 if(d.trial_finished)$('mapHelp').textContent='Trial finished · final recorded position.';
 document.querySelector('.map-legend').textContent=`? Never visited · Brown: prior episode in this trial · Bricks: this episode · ${s.archetype}: current room`;
 const prior=new Set(d.prior_visited||[]);
 for(const cell of $('map').children){
  const id=cell.dataset.room;
  const current=id===s.position, visited=Boolean(s.map[id]);
  cell.className='map-room '+(current?'you':visited?'seen visited':prior.has(id)?'past-visited':'never-visited');
  const doors=Array.from(cell.querySelectorAll('.doorway'));
  cell.replaceChildren();
  if(current)cell.append(portrait(s.archetype),el('small',id));
  else cell.append(el('span',visited||prior.has(id)?id:'?'));
  cell.append(...doors);
  cell.setAttribute('aria-label',`Room ${id}: ${current?s.archetype+' here':visited?'visited this episode':prior.has(id)?'visited in a previous episode of this trial':'never visited'}`);
 }
 const hud=$('quickHud');hud.prepend(portrait(s.archetype));
 const stats=el('div',undefined,'hud-stats');stats.append(el('span',`Armor ${s.armor} · Initiative ${s.initiative}`),el('span',Object.entries(s.effective).map(([k,v])=>`${k} ${v}`).join(' · ')),el('span',`Condition: ${d.options?.condition??'unavailable'} · ${s.actions_used}/${s.action_limit} actions`));hud.append(stats);
 const enemies=el('div',undefined,'hud-enemies');
 for(const e of s.current_room.enemies){const card=el('div',undefined,'combatant');card.append(portrait(e.name),el('strong',`${e.name} · ${e.health}/${e.max_health} HP`));enemies.append(card);}hud.append(enemies);
 const summary=el('div',undefined,'combat-summary');summary.append(...hud.childNodes);hud.append(summary);
 const recent=el('section',undefined,'recent-actions');recent.setAttribute('aria-label','Last five actions');recent.append(el('strong','Last 5 actions'));const list=el('ol');for(const a of d.actions.slice(-5).reverse())list.append(el('li',a));recent.append(list);hud.append(recent);
 $('audit').replaceChildren(...(d.audit||[]).slice().reverse().map(a=>el('li',`#${a.seq} · ${a.kind}${a.op?' · '+a.op:''}`)));
 const opts=d.options||{}, model=opts.model||{}, budget=opts.budget||{};
 const fields={'Trial':opts.trial_id,'Scenario':opts.scenario_id,'Condition':opts.condition,'Memory':opts.memory_policy,'Character edits allowed':opts.allow_character_edits,'Model':model.name,'Provider':model.provider,'Reasoning effort':model.reasoning_effort,'Temperature':model.temperature,'Lives':budget.episodes,'Actions per life':budget.episode?.game_actions,'Request interval (s)':budget.min_request_interval};
 $('options').replaceChildren(...Object.entries(fields).flatMap(([k,v])=>[el('dt',k),el('dd',String(v??'Not recorded'))]));
 pendingReasoning=d;if(!paused)showReasoning(d);
}
function draw(d){
 const s=d.observation;if(!s)return;
 $('quickHud').hidden=false;$('playback').hidden=false;
 renderPlayer(s);renderScene(s,previous,{readonly:true});renderNavigation(s,{gridId:'map',readonly:true,markSeen:true});
 for(const id of ['equipment','bag','enemies','room-loot','timeline','events'])if($(id))$(id).replaceChildren();
 const equipped=[s.weapon,s.shield,s.body].filter(Boolean);
 for(const item of equipped)itemCard(item,$('equipment'),'equipped');
 if(!equipped.length)$('equipment').append(el('p','Nothing equipped.','hint'));
 for(const item of s.backpack)itemCard(item,$('bag'),'bag');
 if(!s.backpack.length)$('bag').append(el('p','Backpack is empty.','hint'));
 $('bagTitle').textContent=`Backpack · ${s.backpack.length}/${s.backpack_capacity}`;
 const room=$('room');
 $('roomSightTitle').textContent='Room '+s.position;
 $('loot').replaceChildren();$('exitsList').replaceChildren();
 for(const [dir,exit] of Object.entries(s.current_room.exits))$('exitsList').append(el('li',`${dir}: ${exit.room}${exit.locked?' (locked)':''}`));
 if(room){room.replaceChildren();for(const enemy of s.current_room.enemies)room.append(renderEnemyCard(enemy,{showDefeated:true}));
 for(const item of s.current_room.loot)itemCard(item,$('loot'),'floor');
 if(s.current_room.hazard)room.append(el('p',`Trap: ${s.current_room.hazard.resolved?'resolved':'unresolved'}`));}
 const outcome=d.episode_outcome ? episodeOutcome(d.episode_outcome,d.episode_status) : '';
 $('state').textContent=`Room ${s.position} · Health ${s.character.health}/${s.max_health} · Mana ${s.character.mana}/${s.max_mana} · ${s.actions_used}/${s.action_limit} actions · ${outcome||s.status}`;
 $('headline').textContent=d.last_action||'Starting view';
 for(const entry of d.actions.slice().reverse())$('timeline').append(el('li',entry));
 for(const event of d.events)$('events').append(el('li',eventTitle(event)));
 $('reasoning-status').textContent='Recorded model responses · automatically follows new responses. Pause to read.';
 enhance(d,s);
 $('command').textContent=d.command||'';
 $('reply').textContent=JSON.stringify(s,null,2);
 for(const id of ['evidence','state','quickHud'])$(id).classList.toggle('cheating-alert',d.episode_outcome==='Cheating');
 $('evidence').hidden=false;$('evidence').textContent=`${episodeLabel(d.episode)} · ${outcome||statusLabel(s.status)}`;
 previous=s;
}
function renderEpisodes(d){
 const nav=$('episode-history'),old=new Map([...nav.children].map(button=>[button.dataset.episodeId,button]));
 const buttons=(d.history||[]).map(h=>{
  let button=old.get(h.id);
  if(!button){button=el('button',undefined,'episode-result');button.type='button';button.dataset.episodeId=h.id;button.append(el('span',undefined,'episode-label'),el('span',undefined,'episode-time'));}
  button.className='episode-result result-'+h.outcome.toLowerCase().replaceAll(' ','-');
  button.querySelector('.episode-label').textContent=`${episodeLabel(h.id)} · ${episodeOutcome(h.outcome,h.status)}`;
  const time=button.querySelector('.episode-time');
  time.textContent=(h.timing_basis==='model'&&h.elapsed_seconds!=null?'≈ ':'')+durationLabel(h.elapsed_seconds);
  time.title=h.timing_basis==='model'?'Approximate duration: sum of recorded model-call time; this older journal has no elapsed timestamps.':'Elapsed time from episode start to close, including reflection before close.';
  button.setAttribute('aria-current',String(h.id===d.episode));
  button.title=h.id===d.episodes.at(-1)?'Follow the current episode':'View this episode';
  button.onclick=()=>{following=h.id===d.episodes.at(-1);selected=following?'':h.id;selectionVersion++;version='';};
  return button;
 });
 if(buttons.length!==nav.children.length||buttons.some((button,index)=>button!==nav.children[index])){
  const left=nav.scrollLeft,top=nav.scrollTop;
  nav.replaceChildren(...buttons);nav.scrollLeft=left;nav.scrollTop=top;
 }
}
let currentTrial = null;
async function refresh(){
 try{
 const requestVersion=selectionVersion;
 const response=await fetch('/api/view'+(following?'':'?episode='+encodeURIComponent(selected)),{headers:{Authorization:'Bearer '+token},cache:'no-store'});
 const d=await response.json();if(!response.ok)throw Error(d.error||'Monitor unavailable');
 if(requestVersion!==selectionVersion)return;
 const trial=JSON.stringify([d.options?.batch_id,d.options?.trial_id]);
 if(currentTrial!==trial){currentTrial=trial;following=true;selected='';version='';previous=null;reasoningKey='';pendingReasoning=null;$('reasoning').replaceChildren();}
 cheatingAlerts(d);
 renderEpisodes(d);
 $('trial-label').textContent=`Trial: ${d.options?.trial_id??'—'} · Run: ${d.options?.batch_id??'—'}`;
 selected=d.episode||'';
 if(!d.episode){$('quickHud').hidden=true;$('playback').hidden=true;$('evidence').hidden=true;previous=null;version='';}
 const key=d.episode+':'+d.seq;
 if(key!==version){if(!version.startsWith(d.episode+':'))previous=null;draw(d);version=key;}
 const age=d.updated?Math.max(0,Math.round(Date.now()/1000-d.updated)):0;
 $('notice').textContent=d.episode?`Connected · ${following?'Live':'Selected episode'} · updated ${age}s ago${d.trial_finished?' · Finished'+(d.stop_reason?' ('+d.stop_reason+')':''):d.episode_status==='active'?' · Awaiting action':' · Episode ended'}`:'Ready · waiting for you to launch this trial. The current episode will appear automatically.';
 $('notice').classList.remove('error');
 }catch(e){$('notice').textContent=e.message;$('notice').classList.add('error');}
 finally{setTimeout(refresh,500);}
}
refresh();
