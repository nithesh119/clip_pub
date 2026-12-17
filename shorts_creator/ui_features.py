"""Web UI pieces for presets, batch queue, caption styles, cutting, effects picker, B-roll, retention,
cover, virality and the 'Find videos' tab. Injected into webapp.PAGE by inject()."""
from __future__ import annotations

import re

CSS = r"""
.tabs{display:flex;gap:8px;margin:0 0 14px}.tabs button{margin:0;width:auto;flex:1;background:var(--card);color:var(--fg);border:1px solid var(--line)}
.tabs button.on{background:var(--acc);color:#111;border-color:var(--acc)}
.prow{display:flex;gap:8px;flex-wrap:wrap;align-items:flex-end;margin-bottom:12px;padding-bottom:12px;border-bottom:1px solid var(--line)}
.prow label{flex:1;min-width:180px}.prow button{width:auto;margin:0;min-height:46px;font-size:14px;padding:8px 12px}
.fxgrid{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:6px;margin-top:8px}
.fxgrid label{flex-direction:row;align-items:center;gap:8px;font-size:14px;color:var(--fg);background:var(--bg);border:1px solid var(--line);border-radius:10px;padding:8px 10px;min-height:44px}
.fxgrid input{width:20px;height:20px;min-height:0;accent-color:var(--acc);flex:none}
.fxgrid.off{opacity:.45;pointer-events:none}
.badge.v{background:#3a1d0f;color:#ffb36b;font-weight:700}.badge.r{background:#1b2c3f;color:#8fd0ff}.badge.c{background:#2b1f3a;color:#d6a8ff}
.vr{font-size:12px;color:#ffb36b;margin:0 0 6px}
.cov{display:flex;gap:8px;align-items:center;margin:6px 0}.cov img{width:54px;aspect-ratio:9/16;object-fit:cover;border-radius:6px;border:1px solid var(--line)}
.cov a{flex:1;background:#2a2f3a!important;color:var(--fg)!important;padding:8px!important;font-size:13px}
.jq{font-size:13px}.jq .ji{border-top:1px solid var(--line);padding:8px 0;display:grid;grid-template-columns:1fr auto;gap:4px 10px;align-items:center}
.jq .ji:first-child{border-top:0}.jq .src{word-break:break-all}.jq .mini{height:6px;background:var(--line);border-radius:9px;overflow:hidden;grid-column:1/-1}
.jq .mini>div{height:100%;background:var(--acc)}.jq .stt{color:var(--mut);white-space:nowrap}.jq .stt.done{color:#7dffb0}.jq .stt.error{color:var(--err)}
.jq button{width:auto;margin:0;min-height:32px;padding:4px 10px;font-size:12px}
.chi{border-top:1px solid var(--line);padding:10px 0;display:flex;gap:10px;align-items:flex-start;justify-content:space-between;flex-wrap:wrap}
.chi .t{flex:1;min-width:200px}.chi .t small{display:block;color:var(--mut);font-size:12px}.chi .bt{display:flex;gap:6px;flex-wrap:wrap}
.chi .bt button{width:auto;margin:0;min-height:38px;padding:6px 10px;font-size:13px}
.vgrid{display:grid;grid-template-columns:repeat(auto-fill,minmax(210px,1fr));gap:12px;margin-top:10px}
.vc{background:var(--bg);border:1px solid var(--line);border-radius:12px;overflow:hidden;font-size:13px;position:relative}
.vc.sel{outline:2px solid var(--acc)}.vc img{width:100%;aspect-ratio:16/9;object-fit:cover;display:block;background:#000}
.vc .b{padding:8px}.vc .b b{display:block;font-size:13px;line-height:1.3;margin-bottom:4px}.vc .m{color:var(--mut);font-size:12px}
.vc .pick{position:absolute;top:8px;left:8px;width:26px;height:26px;min-height:0;accent-color:var(--acc)}
.vc a{color:var(--acc);font-size:12px}.hot{color:#ffb36b}
.warnbox{border:1px solid #6b5418;background:#2a2412;border-radius:12px;padding:10px 12px;font-size:13px;color:#ffe08a;margin:8px 0}
#fsticky{position:sticky;bottom:0;z-index:5;border:1px solid var(--line)}
@media (max-width:520px){.vgrid{grid-template-columns:1fr 1fr;gap:8px}.vc .b b{font-size:12px}.tabs button{font-size:15px}}
"""

TABS = r"""<div class="tabs"><button type="button" id="t-create" class="on">🎬 Create</button><button type="button" id="t-find">🔎 Find videos</button></div>
<div id="tab-create">"""

PRESET_ROW = r"""<div class="prow"><label>Preset<select id="preset" name="preset"><option value="">Manual settings</option></select></label>
<button type="button" class="ghost" id="psave">💾 Save as…</button><button type="button" class="ghost" id="pren">Rename</button><button type="button" class="ghost" id="pdel">Delete</button></div>
<div class="kmsg" id="pmsg" style="margin:-6px 0 8px"></div>"""

BATCH = r"""<details class="more" id="batchbox"><summary>Batch: many links at once</summary>
<label>One link per line, optionally followed by a time range<textarea id="batch" name="batch" rows="4" spellcheck="false" autocapitalize="off" placeholder="https://youtu.be/abc&#10;https://youtu.be/def 00:10:00-00:40:00"></textarea></label>
<p class="sub" style="margin:4px 0 0;font-size:12px">Each line becomes its own job, processed one after another with the settings below. A line's own time range wins over Start/End.</p></details>"""

CAPTIONS = r"""<details class="more" id="capbox"><summary>Captions, language &amp; cutting</summary><div class="opts">
<label>Caption style<select name="caption_style" id="capstyle"><option value="classic">Classic</option><option value="mrbeast">MrBeast (big pop)</option><option value="hormozi">Hormozi (bounce)</option><option value="karaoke">Karaoke (fill)</option></select></label>
<label>Font<select name="caption_font"><option value="">Style default</option><option value="poppins">Poppins ExtraBold</option><option value="poppins black">Poppins Black</option></select></label>
<label>Highlight colour<select name="caption_color"><option value="">Style default</option><option>yellow</option><option>green</option><option>red</option><option>cyan</option><option>pink</option><option>orange</option><option>white</option></select></label>
<label>Position<select name="caption_position"><option value="">Bottom (default)</option><option value="lower">Lower</option><option value="middle">Middle</option></select></label>
<label class="check"><input type="checkbox" name="emoji" value="true">Auto emoji above key words</label>
<label>Caption language<select name="caption_mode" id="capmode"><option value="original">Original (as spoken)</option><option value="translate" id="trop">Translate</option></select></label>
<label id="clwrap">Language<select name="caption_lang" id="caplang"><option value="">Auto-detect</option><option value="ml">Malayalam</option><option value="hi">Hindi</option></select></label>
<label>Cut silences &amp; fillers<select name="cut_strength"><option value="off">Off</option><option value="light">Light (long pauses)</option><option value="medium">Medium (pauses + um/uh)</option><option value="aggressive">Aggressive (tight)</option></select></label>
</div><p class="sub" style="margin:6px 0 0;font-size:12px" id="capnote">Malayalam / Hindi: "Original" makes Whisper write the captions in that language and script; "Translate" turns English speech into Malayalam / Hindi captions with your AI key. Captions use the bundled Noto fonts.</p></details>"""

EFFECTS_PICKER = r"""<div class="fxgrid off" id="fxgrid"></div>
<p class="sub" style="margin:6px 0 0;font-size:12px">Tick the effects you want, or leave all unticked for a random tasteful mix of 2-3 effects per short. Heavy ones (Glitch, RGB split, Film grain, Blur-in, Shake, Light leak) are limited to 2 per short so rendering stays fast. Every short also gets a tiny 0.02 s fade in/out (always on).</p>
<div class="sec">Auto B-roll &amp; keyword zoom</div>
<div class="opts"><label class="check"><input type="checkbox" name="broll" value="true" id="broll">Add B-roll (off by default)</label>
<label>Cutaways per short<select name="broll_count"><option>1</option><option selected>2</option><option>3</option></select></label>
<label class="check"><input type="checkbox" name="broll_credit" value="true" checked>Credits in the YouTube description</label></div>
<p class="sub" style="margin:6px 0 0;font-size:12px" id="brollnote">Only used when ticked before you press Create. Works with no key: free Creative-Commons images from Openverse (commercial use + changes allowed). Openverse is always tried first; Pixabay / Pexels (if you add their keys) are fallbacks when it has nothing or is busy. Credits are saved next to each short (short_NN_credits.txt).</p>
<div class="sec">Progress bar &amp; "Follow for Part 2 👉" end card</div>
<div class="opts"><label class="check"><input type="checkbox" name="retention" value="true" id="ret" onchange="retc.disabled=!this.checked">Add to some shorts</label>
<label>How many (random)<input id="retc" name="retention_count" type="text" inputmode="numeric" placeholder="all" disabled></label>
<label class="check"><input type="checkbox" name="cover" value="true" checked>Cover image (best face + hook)</label></div>"""

FIND_HTML = r"""<div id="tab-find" style="display:none">
<div class="card"><h2 style="margin:0 0 6px;font-size:19px">🔎 Find videos to clip</h2>
<div class="warnbox">⚠️ Only clip videos you have permission to use. This list is a starting point, not legal advice: <b>verify permission yourself</b> (the creator's description, About page or clipping-program rules) before posting, and credit the creator.</div>
<div class="sec">Channels</div><div id="chlist" class="ytinfo">Loading…</div>
<details class="more"><summary>Add a channel</summary><div class="opts">
<label>Channel link or @handle<input id="chu" type="text" autocomplete="off" autocapitalize="off" placeholder="@creator"></label>
<label>Name<input id="chn" type="text" autocomplete="off"></label>
<label>Note<input id="chnote" type="text" autocomplete="off" placeholder="why clipping is allowed"></label>
<label>Source<input id="chsrc" type="text" autocomplete="off" placeholder="where they said so (link)"></label></div>
<div class="ytbtns" style="margin-top:10px"><button type="button" id="chadd">Add channel</button><button type="button" class="ghost" id="chreset">Reset to default list</button></div><div class="kmsg" id="chmsg"></div></details>
<div class="sec">Creative Commons search</div>
<div class="row" style="margin-top:6px"><input id="ccq" type="search" placeholder="e.g. productivity talk" autocomplete="off"><button type="button" class="sm" id="ccgo">Search</button></div>
<p class="ytinfo" style="margin:4px 0 0">Shows YouTube videos marked Creative Commons (uses your connected YouTube account if any, otherwise yt-dlp). Still check the licence on the video page.</p>
<div class="sec" id="vhead" style="margin-top:14px"></div><div class="vgrid" id="vids"></div></div>
<div class="card"><div class="sec" style="margin:0">👀 Watch mode</div>
<p class="ytinfo">Checks the ticked channels every few hours. <b>Review</b> (default) lists new uploads here for you to pick. <b>Auto-clip</b> (opt-in) makes shorts with the chosen preset and adds them to the YouTube queue as the privacy you pick.</p>
<div class="opts"><label class="check"><input type="checkbox" id="wen">Watch mode on</label>
<label>Every (hours)<input id="whours" type="number" min="1" max="72" value="6" inputmode="numeric"></label>
<label>New videos<select id="wmode"><option value="review">List for review</option><option value="autoclip">Auto-clip into posting queue</option></select></label>
<label>Preset (auto-clip)<select id="wpreset"><option value="">Default settings</option></select></label>
<label>Privacy (auto-clip)<select id="wpriv"><option value="private">Private</option><option value="unlisted">Unlisted</option><option value="public">Public</option></select></label></div>
<div class="sec">Channels to watch</div><div id="wch" class="fxgrid"></div>
<div class="ytbtns" style="margin-top:10px"><button type="button" id="wsave">Save watch settings</button><button type="button" class="ghost" id="wcheck">Check now</button></div>
<div class="kmsg" id="wmsg"></div>
<div class="sec" style="margin-top:12px">New videos <button type="button" class="sm" id="wdis" style="float:right">Clear list</button></div><div class="vgrid" id="wnew"></div></div>
<div class="card" id="fsticky"><div class="row" style="flex-wrap:wrap;gap:8px"><b id="fseln">0 videos selected</b>
<label style="flex:1;min-width:170px">Settings<select id="fpreset"><option value="">Manual (current Create settings)</option></select></label>
<button type="button" class="sm" id="fclear">Clear</button></div>
<button type="button" id="fgo">Proceed: make shorts from selected →</button></div>
</div>"""

JS = r"""
let INFO={},PRESETS={},BATCH=[];
const jsend=(m,u,b)=>fetch(u,{method:m,headers:{'Content-Type':'application/json'},body:b?JSON.stringify(b):undefined}).then(async r=>{const d=await r.json().catch(()=>({}));if(!r.ok)throw new Error(d.detail||('Error '+r.status));return d});
// ---- tabs
function tab(t){$('#tab-create').style.display=t==='create'?'':'none';$('#tab-find').style.display=t==='find'?'':'none';
 $('#t-create').classList.toggle('on',t==='create');$('#t-find').classList.toggle('on',t==='find');if(t==='find')loadFind();location.hash=t==='find'?'find':''}
$('#t-create').onclick=()=>tab('create');$('#t-find').onclick=()=>tab('find');
// ---- info: effects list, translate availability
fetch('/api/info').then(r=>r.json()).then(d=>{INFO=d;
 $('#fxgrid').innerHTML=(d.effects||[]).map(e=>`<label><input type=checkbox class=fxi value="${e.id}">${esc(e.label)}</label>`).join('');
 if(!d.translate){$('#trop').disabled=true;$('#trop').textContent='Translate (needs an AI key)';$('#capnote').innerHTML+=' <span class=ytwarn>'+esc(d.translate_msg||'')+'</span>'}
 if(d.broll_sources&&d.broll_sources.length>1)$('#brollnote').innerHTML+=' <span class=ytok>Using: '+d.broll_sources.join(' → ')+'.</span>';
 if(location.hash==='#find')tab('find')}).catch(()=>{});
$('#fx').addEventListener('change',()=>$('#fxgrid').classList.toggle('off',!$('#fx').checked));
// ---- presets
const SKIP=new Set(['url','file','upload_id','local_path','music_upload_id','music_file','batch','start_time','end_time','preset','music_path']);
function formSettings(){const f=$('#f'),s={};
 for(const el of f.elements){if(!el.name||SKIP.has(el.name)||el.type==='file'||el.classList.contains('fxi'))continue;
  s[el.name]=el.type==='checkbox'?el.checked:el.value}
 s.effects_list=[...document.querySelectorAll('.fxi:checked')].map(x=>x.value);return s}
function applySettings(s){const f=$('#f');
 for(const el of f.elements){if(!el.name||SKIP.has(el.name)||el.type==='file'||el.classList.contains('fxi')||!(el.name in s))continue;
  if(el.type==='checkbox')el.checked=s[el.name]===true||s[el.name]==='true';else el.value=s[el.name]}
 const fl=new Set(s.effects_list||[]);document.querySelectorAll('.fxi').forEach(x=>x.checked=fl.has(x.value));
 $('#fxc').disabled=!$('#fx').checked;$('#retc').disabled=!$('#ret').checked;$('#fxgrid').classList.toggle('off',!$('#fx').checked);
 if($('#mvv'))mvv.textContent=f.music_volume.value+'%';if($('#wov'))wov.textContent=f.watermark_opacity.value+'%'}
const DEFAULTS={};
function fillPresetSelects(){const names=Object.keys(PRESETS).sort((a,b)=>a.localeCompare(b));
 for(const [id,first] of [['#preset','Manual settings'],['#fpreset','Manual (current Create settings)'],['#wpreset','Default settings']]){
  const sel=$(id),cur=sel.value;sel.innerHTML=`<option value="">${first}</option>`+names.map(n=>`<option>${esc(n)}</option>`).join('');if(names.includes(cur))sel.value=cur}}
function loadPresets(){return fetch('/api/presets').then(r=>r.json()).then(d=>{PRESETS=d.presets||{};fillPresetSelects()}).catch(()=>{})}
const pmsg=(t,ok)=>{const m=$('#pmsg');m.textContent=t;m.className='kmsg '+(ok?'ok':'bad')};
$('#preset').onchange=()=>{const n=$('#preset').value;if(!n){pmsg('Manual settings: change anything below.',true);return}
 const keep={url:$('#url').value,batch:$('#batch').value};$('#f').reset();applySettings(DEFAULTS);applySettings(PRESETS[n]||{});
 $('#url').value=keep.url;$('#batch').value=keep.batch;$('#preset').value=n;pmsg('Loaded preset "'+n+'".',true)};
$('#psave').onclick=()=>{const cur=$('#preset').value;const n=(prompt('Save the current settings as preset named:',cur||'My preset')||'').trim();if(!n)return;
 if(PRESETS[n]&&n!==cur&&!confirm('Replace the preset "'+n+'"?'))return;
 jsend('POST','/api/presets',{name:n,settings:formSettings()}).then(d=>{PRESETS=d.presets;fillPresetSelects();$('#preset').value=n;pmsg('Saved preset "'+n+'".',true)}).catch(e=>pmsg(e.message))};
$('#pren').onclick=()=>{const o=$('#preset').value;if(!o)return pmsg('Pick a preset to rename first.');const n=(prompt('New name for "'+o+'":',o)||'').trim();if(!n||n===o)return;
 jsend('PUT','/api/presets',{old:o,new:n}).then(d=>{PRESETS=d.presets;fillPresetSelects();$('#preset').value=n;pmsg('Renamed to "'+n+'".',true)}).catch(e=>pmsg(e.message))};
$('#pdel').onclick=()=>{const o=$('#preset').value;if(!o)return pmsg('Pick a preset to delete first.');if(!confirm('Delete preset "'+o+'"?'))return;
 jsend('DELETE','/api/presets?name='+encodeURIComponent(o)).then(d=>{PRESETS=d.presets;fillPresetSelects();$('#preset').value='';pmsg('Deleted "'+o+'". Settings stay as they are (manual).',true)}).catch(e=>pmsg(e.message))};
// ---- form data for /api/jobs
function buildFD(){const f=$('#f'),fd=new FormData(f);fd.delete('file');fd.delete('music_file');
 for(const el of f.elements)if(el.type==='checkbox'&&el.name&&!el.classList.contains('fxi'))fd.set(el.name,el.checked?'true':'false');
 if(!$('#fx').checked){fd.set('effects','false');fd.delete('effects_count')}
 fd.set('effects_list',[...document.querySelectorAll('.fxi:checked')].map(x=>x.value).join(','));
 if(!$('#ret').checked)fd.delete('retention_count');fd.set('intent','create');return fd}
function afterJob(j){loadJobs();if(BATCH.length){const n=BATCH.shift();$('#go').disabled=true;$('#cancel').style.display='';JOB=n;setTimeout(()=>poll(n),400)}}
// ---- job queue panel
async function loadJobs(){let d;try{d=await (await fetch('/api/jobs')).json()}catch(_){return}
 const box=$('#jq');if(!d.jobs.length){box.innerHTML='<div class=ytinfo>No jobs yet.</div>';return d}
 box.innerHTML=d.jobs.slice(0,30).map(j=>{const p=Math.round((j.progress||0)*100);const st=j.status==='running'?(j.cancel?'cancelling…':jobText(j)):j.status==='queued'?'waiting':j.status==='done'?'✅ '+j.clips+' short(s)':j.status==='error'?'❌ failed':j.status;
  return `<div class=ji><div class=src>${j.total?'<b>'+j.index+'/'+j.total+'</b> ':''}${esc(j.source)}${j.preset?' <span class=kst>· '+esc(j.preset)+'</span>':''}</div><div><span class="stt ${j.status}">${esc(st)}</span>
  ${j.status==='done'?`<button type=button class=sm data-show="${j.id}">Show</button>`:''}${j.status==='queued'||j.status==='running'?`<button type=button class="sm ghost" data-cancel="${j.id}">Cancel</button>`:''}</div>
  <div class=mini><div style="width:${j.status==='done'?100:j.status==='running'?p:0}%"></div></div></div>`}).join('');
 box.querySelectorAll('[data-show]').forEach(b=>b.onclick=async()=>{const j=await (await fetch('/api/jobs/'+b.dataset.show)).json();render(j.result)});
 box.querySelectorAll('[data-cancel]').forEach(b=>b.onclick=()=>{b.disabled=true;b.textContent='Cancelling…';fetch('/api/jobs/'+b.dataset.cancel+'/cancel',{method:'POST'}).finally(loadJobs)});
 return d}
setInterval(async()=>{if(document.hidden)return;const d=await loadJobs();},4000);
// ---- clip cards
const FXL=()=>Object.fromEntries((INFO.effects||[]).map(e=>[e.id,e.label]));
function badges(c){const b=[];if(c.virality!=null)b.push(`<span class="badge v" title="${esc(c.virality_reason||'')}">🔥 ${c.virality}/100</span>`);
 if(c.music)b.push(`<span class="badge m" title="${esc(c.music.track)} from ${c.music.start}s">♪ Music ${Math.round(c.music.volume*100)}%</span>`);
 if(c.effects&&c.effects.list&&c.effects.list.length){const L=FXL();b.push(`<span class="badge e" title="${esc(c.effects.list.map(x=>L[x]||x).join(', '))}">✨ ${esc(c.effects.list.map(x=>L[x]||x).join(' · '))}</span>`)}
 else if(c.effects)b.push(`<span class="badge e">✨ Effects</span>`);
 if(c.retention)b.push(`<span class="badge r">▶ Progress bar + Part 2 card</span>`);
 if(c.cuts&&c.cuts.removed_sec)b.push(`<span class="badge">✂ ${c.cuts.removed_sec}s cut</span>`);
 if(c.broll&&c.broll.length)b.push(`<span class="badge c" title="${esc((c.broll_credits||[]).join('\n'))}">🎞 B-roll ×${c.broll.length}</span>`);
 if(c.emojis&&c.emojis.length)b.push(`<span class="badge">${c.emojis.map(e=>e.emoji).join('')}</span>`);
 if(c.captions_translated)b.push(`<span class="badge">🌐 ${esc(c.captions_translated)}</span>`);
 if(c.watermark)b.push(`<span class="badge w">© ${esc(c.watermark.text)}</span>`);return b.length?'<div class=badges>'+b.join('')+'</div>':''}
const furl=f=>f?'/files/'+f.replace(/\\/g,'/').split('/output/').pop().split('/').map(encodeURIComponent).join('/'):'';
function coverUrl(c){return c.cover&&c.cover.file?c.url.replace(/[^/]+\.mp4$/,encodeURIComponent(c.name+'_cover.jpg')):''}
function render(res,append){const clips=[...res.clips].sort((a,b)=>(b.virality||0)-(a.virality||0));
 const html=(append?`<h3 style="grid-column:1/-1;margin:10px 0 0;font-size:15px">${esc(res.title||'')}</h3>`:'')+clips.map(c=>{const cu=coverUrl(c);return `<div class=clip><video src="${c.url}#t=0.5" controls playsinline preload=metadata${cu?` poster="${cu}"`:''}></video>
<h3>${esc(c.title)}</h3>${badges(c)}${c.virality_reason?`<div class=vr>🔥 ${esc(c.virality_reason)}</div>`:''}<p>${c.clip_start.toFixed(1)}s to ${c.clip_end.toFixed(1)}s, ${c.duration.toFixed(0)}s, ${esc(c.framing||'')}${c.reason?'<br>'+esc(c.reason):''}</p>
${cu?`<div class=cov><img src="${cu}" alt="cover"><a href="${cu}" download>⬇ Cover image</a></div>`:''}
${c.credits_file?`<div class=cov><a href="${c.url.replace(/[^/]+\.mp4$/,encodeURIComponent(c.name+'_credits.txt'))}" download>⬇ B-roll credits</a></div>`:''}
<a href="${c.url}" download>Download</a><button type="button" class="sm" style="width:100%;margin-top:6px" onclick="gotoClip('${c.url}')">✏️ Title &amp; post</button></div>`}).join('');
 if(append)$('#clips').insertAdjacentHTML('beforeend',html);else $('#clips').innerHTML=html;
 if(!append)$('#clips').scrollIntoView({behavior:'smooth'});loadLib()}
// ---- Find videos tab
let FSEL=new Map(),CH=null,FINDLOADED=false;
const fmtN=n=>n==null?'?':n>=1e9?(n/1e9).toFixed(1)+'B':n>=1e6?(n/1e6).toFixed(1)+'M':n>=1e3?(n/1e3).toFixed(n>=1e4?0:1)+'K':String(n);
const fmtAge=h=>h==null?'':h<1?'just now':h<48?Math.round(h)+' h ago':Math.round(h/24)+' days ago';
function vcard(v){const s=FSEL.has(v.url);return `<div class="vc ${s?'sel':''}" data-u="${esc(v.url)}" data-t="${esc(v.title)}"><input type=checkbox class=pick ${s?'checked':''}>
<img loading=lazy src="${esc(v.thumbnail||'')}" alt=""><div class=b><b>${esc(v.title)}</b><div class=m>${esc(v.channel||'')}</div>
<div class=m>${fmtN(v.views)} views${v.age_hours!=null?' · '+fmtAge(v.age_hours):''}${v.views_per_hour?' · <span class=hot>'+fmtN(Math.round(v.views_per_hour))+'/h</span>':''}${v.duration?' · '+Math.floor(v.duration/60)+':'+String(Math.round(v.duration%60)).padStart(2,'0'):''}</div>
<a href="${esc(v.url)}" target=_blank rel=noopener>Open on YouTube ↗</a>${v.license?'<div class=m>'+esc(v.license)+'</div>':''}</div></div>`}
function wireV(root){root.querySelectorAll('.vc').forEach(el=>{const cb=el.querySelector('.pick');
 const tog=()=>{cb.checked?FSEL.set(el.dataset.u,el.dataset.t):FSEL.delete(el.dataset.u);el.classList.toggle('sel',cb.checked);$('#fseln').textContent=FSEL.size+' video'+(FSEL.size===1?'':'s')+' selected'};
 cb.onchange=tog;el.querySelector('img').onclick=()=>{cb.checked=!cb.checked;tog()}})}
function showVids(title,vids){$('#vhead').textContent=title;$('#vids').innerHTML=vids.length?vids.map(vcard).join(''):'<p class=ytinfo>Nothing found.</p>';wireV($('#vids'))}
async function loadChannels(){try{CH=await (await fetch('/api/channels')).json()}catch(_){return}
 $('#chlist').innerHTML=(CH.channels||[]).map((c,i)=>`<div class=chi><div class=t><b>${esc(c.name||c.url)}</b><small>${esc(c.note||'')}</small><small>Source: ${esc(c.source||'not given')} · <a href="${esc(c.url)}" target=_blank rel=noopener style="color:var(--mut)">${esc(c.url)}</a></small></div>
<div class=bt><button type=button data-i=${i} data-a=latest>Latest</button><button type=button data-i=${i} data-a=viral>🔥 Viral now</button><button type=button class=ghost data-i=${i} data-a=rm>Remove</button></div></div>`).join('')||'<p class=ytinfo>No channels. Add one below.</p>';
 $('#chlist').querySelectorAll('button[data-a]').forEach(b=>b.onclick=async()=>{const c=CH.channels[+b.dataset.i];
  if(b.dataset.a==='rm'){if(!confirm('Remove '+(c.name||c.url)+' from the list?'))return;await jsend('DELETE','/api/channels?url='+encodeURIComponent(c.url));loadChannels();return}
  $('#vhead').textContent='Loading '+(c.name||c.url)+'…';$('#vids').innerHTML='';
  try{const d=await (await fetch('/api/channels/videos?url='+encodeURIComponent(c.url)).then(async r=>{if(!r.ok){const e=await r.json().catch(()=>({}));throw new Error(e.detail||r.status)}return r})).json();
   b.dataset.a==='viral'?showVids('🔥 Currently viral on '+(d.channel||c.name)+' (most views per hour, last 14 days)',d.viral):showVids('Latest from '+(d.channel||c.name),d.latest)}
  catch(e){$('#vhead').textContent=e.message}});
 renderWatchChannels()}
$('#chadd').onclick=()=>jsend('POST','/api/channels',{url:$('#chu').value,name:$('#chn').value,note:$('#chnote').value,source:$('#chsrc').value})
 .then(()=>{['#chu','#chn','#chnote','#chsrc'].forEach(s=>$(s).value='');$('#chmsg').className='kmsg ok';$('#chmsg').textContent='Added. Remember to verify permission.';loadChannels()})
 .catch(e=>{$('#chmsg').className='kmsg bad';$('#chmsg').textContent=e.message});
$('#chreset').onclick=()=>{if(confirm('Replace your channel list with the default list?'))jsend('POST','/api/channels/reset').then(loadChannels)};
const ccgo=async()=>{const q=$('#ccq').value.trim();if(!q)return;$('#vhead').textContent='Searching Creative Commons videos…';$('#vids').innerHTML='';
 try{const r=await fetch('/api/cc_search?q='+encodeURIComponent(q));const d=await r.json();if(!r.ok)throw new Error(d.detail||r.status);showVids('Creative Commons results for "'+q+'"',d.videos)}catch(e){$('#vhead').textContent=e.message}};
$('#ccgo').onclick=ccgo;$('#ccq').onkeydown=e=>{if(e.key==='Enter'){e.preventDefault();ccgo()}};
let WATCH=null;
function renderWatchChannels(){if(!CH||!WATCH)return;const on=new Set(WATCH.watch.channels||[]);
 $('#wch').innerHTML=(CH.channels||[]).map(c=>`<label><input type=checkbox class=wc value="${esc(c.url)}" ${on.has(c.url)?'checked':''}>${esc(c.name||c.url)}</label>`).join('')}
async function loadWatch(){try{WATCH=await (await fetch('/api/watch')).json()}catch(_){return}const w=WATCH.watch;
 $('#wen').checked=!!w.enabled;$('#whours').value=w.hours;$('#wmode').value=w.mode;$('#wpriv').value=w.privacy||'private';$('#wpreset').value=w.preset||'';
 renderWatchChannels();$('#wnew').innerHTML=(WATCH.new||[]).length?WATCH.new.map(vcard).join(''):'<p class=ytinfo>No new videos yet'+(WATCH.last_check?' (last check '+new Date(WATCH.last_check*1000).toLocaleString()+')':'')+'.</p>';wireV($('#wnew'))}
$('#wsave').onclick=()=>{const mode=$('#wmode').value;if(mode==='autoclip'&&!confirm('Auto-clip makes shorts from every new upload and adds them to the YouTube upload queue as '+$('#wpriv').value+'. Turn it on?'))return;
 jsend('POST','/api/watch',{enabled:$('#wen').checked,hours:+$('#whours').value,mode,preset:$('#wpreset').value,privacy:$('#wpriv').value,channels:[...document.querySelectorAll('.wc:checked')].map(x=>x.value)})
 .then(()=>{$('#wmsg').className='kmsg ok';$('#wmsg').textContent='Saved.';loadWatch()}).catch(e=>{$('#wmsg').className='kmsg bad';$('#wmsg').textContent=e.message})};
$('#wcheck').onclick=()=>{$('#wmsg').className='kmsg ok';$('#wmsg').textContent='Checking…';jsend('POST','/api/watch/check').then(d=>{$('#wmsg').textContent=d.found?d.found+' new video(s).':'No new videos (the first check of a channel only remembers what is there).';loadWatch()}).catch(e=>{$('#wmsg').className='kmsg bad';$('#wmsg').textContent=e.message})};
$('#wdis').onclick=()=>jsend('POST','/api/watch/dismiss',{ids:null}).then(loadWatch);
function loadFind(){if(!FINDLOADED){FINDLOADED=true;loadChannels()}loadWatch();loadPresets()}
$('#fclear').onclick=()=>{FSEL.clear();document.querySelectorAll('.vc.sel').forEach(el=>{el.classList.remove('sel');el.querySelector('.pick').checked=false});$('#fseln').textContent='0 videos selected'};
$('#fgo').onclick=()=>{if(!FSEL.size){alert('Tick at least one video first.');return}const p=$('#fpreset').value;
 if(p){$('#preset').value=p;$('#preset').onchange()}
 $('#url').value='';$('#file').value='';$('#lpath').value='';$('#batch').value=[...FSEL.keys()].join('\n');$('#batchbox').open=true;
 tab('create');FSEL.clear();$('#fseln').textContent='0 videos selected';createJobs()};
loadPresets().then(()=>{Object.assign(DEFAULTS,formSettings())});loadJobs();
"""

JOBQ_HTML = r"""<div class="card"><div class="sec" style="margin:0">Job queue <span class="kst">(each link or batch line is its own job; they run one after another)</span></div><div id="jq" class="jq"><div class=ytinfo>No jobs yet.</div></div></div>"""


def inject(page: str) -> str:
    def rep(old, new, count=1):
        nonlocal page
        if old not in page:
            raise RuntimeError(f"ui_features: anchor not found: {old[:60]!r}")
        page = page.replace(old, new, count)

    rep("</style>", CSS + "</style>")
    rep('<div class="card"><form id="f">', TABS + '<div class="card"><form id="f">' + PRESET_ROW)
    rep('<div class="or">or</div>\n<label>Upload a video', BATCH + '<div class="or">or</div>\n<label>Upload a video')
    rep('<details class="more" id="extras">', CAPTIONS + '<details class="more" id="extras">')
    rep('<p class="sub" style="margin:6px 0 0">Effects are only added when the box is ticked: slow zoom, punch-ins on loud or emphatic moments, a quick flash in, and a light colour grade.</p>',
        '<p class="sub" style="margin:6px 0 0">Effects are only added when the box is ticked.</p>' + EFFECTS_PICKER)
    rep('<summary>Music, watermark &amp; effects</summary>', '<summary>Music, watermark, effects, B-roll &amp; end card</summary>')
    rep('<div class="grid" id="clips"></div>', JOBQ_HTML + '<div class="grid" id="clips"></div>')
    rep('<div id="setbody">Loading…</div></details></main>', '<div id="setbody">Loading…</div></details></div>' + FIND_HTML + '</main>')
    # submit: batch instead of a single link; checkbox values; follow batch jobs
    rep("if(!$('#url').value.trim()&&!$('#file').files.length&&!$('#lpath').value.trim())",
        "if(!$('#batch').value.trim()&&!$('#url').value.trim()&&!$('#file').files.length&&!$('#lpath').value.trim())")
    rep("const fd=new FormData($('#f'));fd.delete('file');fd.delete('music_file');if(!$('#fx').checked){fd.delete('effects');fd.delete('effects_count')}",
        "const fd=buildFD();if(fd.get('batch').trim()){fd.delete('url');fd.delete('local_path')}")
    rep("$('#pb').style.width='0';JOB=d.id;$('#cancel').style.display='';poll(d.id)}",
        "$('#pb').style.width='0';JOB=d.id;BATCH=d.ids?d.ids.slice(1):[];APPEND=false;$('#cancel').style.display='';loadJobs();poll(d.id)}")
    rep("if(j.status==='done'){$('#go').disabled=false;$('#cancel').style.display='none';render(j.result)}",
        "if(j.status==='done'){$('#go').disabled=false;$('#cancel').style.display='none';render(j.result,APPEND||!!j.batch);APPEND=true}")
    rep("else setTimeout(()=>poll(id),1500)}", "else{setTimeout(()=>poll(id),1500);return}afterJob(j)}")
    rep("$('#go').disabled=true;$('#clips').innerHTML='';", "$('#go').disabled=true;$('#clips').innerHTML='';APPEND=false;")
    # replace the old badges() and render() with the feature-aware ones in JS
    page = re.sub(r"function badges\(c\)\{.*?return b\.length\?'<div class=badges>'\+b\.join\(''\)\+'</div>':''\}\n", "", page,
                  count=1, flags=re.S)
    page = re.sub(r"function render\(res\)\{.*?\.join\(''\);\$\('#clips'\)\.scrollIntoView\(\{behavior:'smooth'\}\)(;loadLib\(\))?\}\n", "",
                  page, count=1, flags=re.S)
    rep("</script></body>", "let APPEND=false;" + JS + "</script></body>")
    # library: virality badge + best-first bulk scheduling
    rep('<b style="font-size:13px">${esc(c.name)}</b>',
        '<b style="font-size:13px">${esc(c.name)}</b>${c.virality!=null?`<span class="badge v" title="${esc(c.virality_reason||\'\')}">🔥 ${c.virality}</span>`:\'\'}')
    rep('<button type="button" id="bgo">Schedule selected</button>',
        '<label class="check"><input type="checkbox" id="bbest">Highest virality score gets the earliest slots</label><button type="button" id="bgo">Schedule selected</button>')
    rep("days:+$('#bdays').value});", "days:+$('#bdays').value,best_first:$('#bbest').checked});")
    return page
