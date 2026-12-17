"""Postiz 'Post via', Creative Commons video-source settings, and Preview candidates.

Injected into the local web UI (webapp.PAGE) and registered as API routes. Existing
YouTube posting, presets, and Find-videos behaviour stay as they are.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Callable

from fastapi import Body, HTTPException, Request

AUTO_HTML = r"""
<div id="tab-auto" style="display:none">
<div class="card">
<h2 style="margin:0 0 6px;font-size:19px">⚙️ Autopilot</h2>
<p class="ytinfo">Picks a video, makes shorts with your preset, and schedules them. The default source is a viral YouTube video licensed Creative Commons (verified on the video itself). Your curated channel list is an optional second mode. Saved in config/autopilot.json — the daily GitHub Action reads the same file.</p>
<div class="sec">Video source</div>
<div class="opts">
<label>Source<select id="asrc"><option value="cc">Creative Commons search (default)</option><option value="channels">My channel list</option></select></label>
<label>Topics / keywords<input id="atopics" type="text" autocomplete="off" placeholder="e.g. motivation, science talk"></label>
<label>Language (relevance)<input id="alang" type="text" maxlength="8" placeholder="en" autocomplete="off"></label>
<label>Region<input id="aregion" type="text" maxlength="8" placeholder="IN" autocomplete="off"></label>
<label>Min views<input id="aminv" type="number" min="0" step="1000" value="50000" inputmode="numeric"></label>
<label>Published in the last (days)<input id="awin" type="number" min="1" max="365" value="30" inputmode="numeric"></label>
<label>Min length (min)<input id="aminm" type="number" min="1" value="3" inputmode="numeric"></label>
<label>Max length (min)<input id="amaxm" type="number" min="1" value="90" inputmode="numeric"></label>
<label>Blocklisted channel ids<textarea id="ablk" rows="2" placeholder="UCxxxxxxxx (one per line)"></textarea></label>
<label>Pick<select id="apick"><option value="viral">Most viral unused</option><option value="latest">Newest unused</option></select></label>
<label>Preset<select id="apreset"><option value="">Default settings</option></select></label>
<label>Shorts per day (clips per run)<input id="aspd" type="number" min="1" max="50" value="3" inputmode="numeric"></label>
<label>Posting window start (IST)<input id="awstart" type="time" value="08:00"></label>
<label>Posting window end (IST)<input id="awend" type="time" value="22:00"></label>
<label>Times of day<input id="atimes" type="text" value="08:00, 15:00, 22:00"></label>
<label class="check"><input type="checkbox" id="atmanual">I edited the times myself (don't auto-spread)</label>
<label>Daily YouTube upload limit (quota)<input id="auplim" type="number" min="1" max="200" value="6" inputmode="numeric"></label>
<label>Posting method<select id="avia"><option value="youtube">Direct YouTube (default)</option><option value="postiz" class="postiz-only" hidden>Postiz (optional)</option></select></label>
<label class="check"><input type="checkbox" id="askipm" checked>Skip Music category and movie/episode/song-like titles</label>
</div>
<div class="ytbtns" style="margin-top:12px">
<button type="button" id="asave">Save autopilot settings</button>
<button type="button" class="ghost" id="apreview">Preview candidates</button>
<button type="button" class="ghost" id="arun">Run now (this PC)</button>
</div>
<div class="ytbtns" style="margin-top:12px;align-items:center">
<b>Automation &amp; uploads: <span id="upstate">…</span></b>
<button type="button" id="uptoggle">Turn OFF</button>
</div>
<p class="ytinfo">The free YouTube Data API quota allows about 6 uploads per day. Shorts above the daily upload limit are made and queued, then uploaded on following days. Raise the limit once Google approves a quota increase: <a href="https://support.google.com/youtube/contact/yt_api_form" target="_blank" rel="noopener">YouTube API quota request form</a>. When uploads are OFF, the scheduled daily Action exits early and queued carry-over uploads pause.</p>
<div class="ytinfo" id="abacklog"></div>
</div>
<div class="kmsg" id="amsg"></div>
<p class="sub" style="margin:8px 0 0;font-size:12px">Preview lists the top Creative Commons picks with views and the verified licence, and does not render or post. Run now uses this computer; the Netlify dashboard / daily Action does the same work on GitHub so your PC is not required.</p>
<div class="sec" style="margin-top:14px">Candidates</div>
<div id="acands" class="ytinfo">Press Preview candidates to list the current top Creative Commons videos (quota-aware, cached).</div>
<div class="sec" style="margin-top:14px">Posted history</div>
<div id="ahist" class="ytinfo">Loading…</div>
</div>
</div>
"""

AUTO_JS = r"""

let UP_ON=true;
function _hmL(s){const p=String(s||'').split(':');return (+p[0])*60+(+(p[1]||0))}
function _fmtL(x){x=((x%1440)+1440)%1440;return String(Math.floor(x/60)).padStart(2,'0')+':'+String(x%60).padStart(2,'0')}
function spreadL(n,a,b){n=Math.max(1,Math.min(50,n|0));const A=_hmL(a||'08:00'),B=_hmL(b||'22:00');if(B<=A)throw new Error('window');if(n===1)return [_fmtL(Math.round((A+B)/2))];const st=(B-A)/(n-1),o=[];for(let i=0;i<n;i++){const t=_fmtL(Math.round(A+i*st));if(!o.includes(t))o.push(t)}return o}
function planNote(respread){
  const n=Math.max(1,Math.min(50,+$('#aspd').value||3)),lim=Math.max(1,Math.min(200,+$('#auplim').value||6));
  const tm=$('#atmanual');
  if(respread&&tm&&!tm.checked){try{$('#atimes').value=spreadL(n,$('#awstart').value,$('#awend').value).join(', ')}catch(e){}}
  const today=Math.min(n,lim),roll=Math.max(0,n-lim);
  const b=$('#abacklog');if(b)b.textContent=roll?`${n}/day set, ${today} upload today, ${roll} roll to tomorrow — backlog will grow by about ${roll} short(s) a day.`:`${n}/day set, all ${today} can upload today (limit ${lim}).`;
}
function renderUp(){const s=$('#upstate');if(s){s.textContent=UP_ON?'ON':'OFF';s.style.color=UP_ON?'#2ecc71':'#e74c3c'}const b=$('#uptoggle');if(b)b.textContent=UP_ON?'Turn OFF':'Turn ON'}
setTimeout(()=>{
  ['#aspd','#awstart','#awend','#auplim'].forEach(id=>{const el=$(id);if(el)el.addEventListener('input',()=>planNote(id!=='#auplim'))});
  const t=$('#atimes');if(t)t.addEventListener('input',()=>{if(document.activeElement===t){const m=$('#atmanual');if(m)m.checked=true}});
  const m=$('#atmanual');if(m)m.addEventListener('change',()=>{if(!m.checked)planNote(true)});
  const b=$('#uptoggle');if(b)b.onclick=async()=>{const want=!UP_ON;if(!confirm(want?'Turn automation & uploads ON?':'Turn automation & uploads OFF? The scheduled daily Action will exit early and queued uploads pause.'))return;
    try{const d=await jsend('POST','/api/autopilot/config',{uploads_enabled:want});UP_ON=(d.config||{}).uploads_enabled===true;renderUp()}catch(e){alert(e.message)}};
},0);
(function(){
function atab(t){
  const ids=['create','find','auto'];
  ids.forEach(id=>{const el=$('#tab-'+id);if(el)el.style.display=t===id?'':'none';
    const b=$('#t-'+id);if(b)b.classList.toggle('on',t===id)});
  if(t==='find'&&typeof loadFind==='function')loadFind();
  if(t==='auto'){loadAuto();loadPresets&&loadPresets()}
  location.hash=t==='create'?'':t;
}
const _tab=window.tab;
window.tab=atab;
$('#t-create')&&($('#t-create').onclick=()=>atab('create'));
$('#t-find')&&($('#t-find').onclick=()=>atab('find'));
$('#t-auto')&&($('#t-auto').onclick=()=>atab('auto'));
if(location.hash==='#auto')atab('auto');
else if(location.hash==='#find')atab('find');

function fillAPresets(){
  const s=$('#apreset');if(!s||typeof PRESETS==='undefined')return;
  const cur=s.value;
  s.innerHTML='<option value="">Default settings</option>'+(PRESETS||[]).map(p=>`<option>${esc(p.name||p)}</option>`).join('');
  if(cur)s.value=cur;
}
const _fp=window.fillPresetSelects;
if(_fp)window.fillPresetSelects=function(){_fp();fillAPresets()};

async function loadAuto(){
  try{
    const d=await (await fetch('/api/autopilot/config')).json();
    const c=d.config||{};
    const set=(id,v)=>{const el=$(id);if(!el||v==null)return;if(el.type==='checkbox')el.checked=!!v;else el.value=v};
    set('#asrc',c.source||'cc');set('#atopics',c.topics||'');set('#alang',c.language||'');
    set('#aregion',c.region||'');set('#aminv',c.min_views??50000);set('#awin',c.window_days??30);
    set('#aminm',c.min_minutes??3);set('#amaxm',c.max_minutes??90);set('#apick',c.pick||'viral');
    set('#apreset',c.preset||'');set('#aspd',c.shorts_per_day??c.clips??3);set('#awstart',c.post_window_start||'08:00');set('#awend',c.post_window_end||'22:00');set('#auplim',c.daily_uploads??6);{const tm=$('#atmanual');if(tm)tm.checked=!!c.times_manual}UP_ON=c.uploads_enabled===true;renderUp();planNote(false);
    set('#atimes',Array.isArray(c.times)?c.times.join(', '):(c.times||'09:00, 13:00, 18:00'));
    set('#ablk',(c.blocklist||[]).join('\n'));set('#askipm',c.skip_music!==false);
    set('#avia',c.via||'youtube');
    fillAPresets();
  }catch(e){const m=$('#amsg');if(m){m.className='kmsg bad';m.textContent=e.message}}
  try{
    const h=await (await fetch('/api/autopilot/history')).json();
    const box=$('#ahist');
    if(!h.items||!h.items.length){box.innerHTML='No posts recorded yet (state/posted.json).';return}
    box.innerHTML=h.items.slice().reverse().slice(0,30).map(it=>`<div class=chi><div class=t><b>${esc(it.title||it.video_id||'video')}</b><small>${esc(it.when||'')} · ${esc(it.source||'')} · ${(it.clips||[]).length} clip(s)</small></div></div>`).join('');
  }catch(_){const box=$('#ahist');if(box)box.textContent='No history yet.'}
}
function autoBody(){
  return {
    source:$('#asrc').value,topics:$('#atopics').value,language:$('#alang').value,region:$('#aregion').value,
    min_views:+$('#aminv').value,window_days:+$('#awin').value,min_minutes:+$('#aminm').value,max_minutes:+$('#amaxm').value,
    pick:$('#apick').value,preset:$('#apreset').value,shorts_per_day:Math.max(1,Math.min(50,+$('#aspd').value||3)),clips:Math.max(1,Math.min(50,+$('#aspd').value||3)),times:$('#atimes').value,times_manual:$('#atmanual').checked,post_window_start:$('#awstart').value||'08:00',post_window_end:$('#awend').value||'22:00',daily_uploads:Math.max(1,Math.min(200,+$('#auplim').value||6)),
    blocklist:$('#ablk').value,skip_music:$('#askipm').checked,skip_title_filters:$('#askipm').checked,
    via:($('#avia')&&$('#avia').value)||'youtube'
  };
}
$('#asave')&&($('#asave').onclick=()=>{
  const m=$('#amsg');m.className='kmsg ok';m.textContent='Saving…';
  jsend('POST','/api/autopilot/config',autoBody()).then(()=>{m.textContent='Saved.'}).catch(e=>{m.className='kmsg bad';m.textContent=e.message});
});
function renderCands(d){
  const box=$('#acands');const vids=d.videos||d.candidates||[];
  if(!vids.length){box.innerHTML='No unused Creative Commons videos matched the filters. Try a wider date window, lower min views, or different topics.';return}
  const q=d.quota?` <span class=kst>· API units used: ${d.quota.used||d.quota}</span>`:'';
  box.innerHTML=`<p class=ytinfo style="margin:0 0 8px">${vids.length} candidate(s)${q}. Licence is verified on each video (not just the search result).</p>`+
    `<div class=vgrid>${vids.map(v=>`<div class=vc><img src="${esc(v.thumbnail||'')}" alt=""><div class=b><b>${esc(v.title||'')}</b>
      <div class=m>${esc(v.channel||'')} · ${(v.views||0).toLocaleString()} views · ${esc(v.license||'creativeCommon')} · ${esc(v.duration||v.length||'')}</div>
      <a href="${esc(v.url||('https://www.youtube.com/watch?v='+v.id))}" target=_blank rel=noopener>Open on YouTube</a>
    </div></div>`).join('')}</div>`;
}
$('#apreview')&&($('#apreview').onclick=()=>{
  const m=$('#amsg');m.className='kmsg ok';m.textContent='Searching (uses a few YouTube API units, cached)…';
  const b=autoBody();
  const q=new URLSearchParams({topics:b.topics,language:b.language,region:b.region,min_views:b.min_views,
    window_days:b.window_days,min_minutes:b.min_minutes,max_minutes:b.max_minutes,blocklist:b.blocklist});
  fetch('/api/cc_candidates?'+q).then(async r=>{const d=await r.json().catch(()=>({}));if(!r.ok)throw new Error(d.detail||r.status);return d})
    .then(d=>{m.textContent='Candidates updated.';renderCands(d)}).catch(e=>{m.className='kmsg bad';m.textContent=e.message});
});
$('#arun')&&($('#arun').onclick=()=>{
  if(!confirm('Run autopilot on this computer now? This downloads, renders and may post.'))return;
  const m=$('#amsg');m.className='kmsg ok';m.textContent='Starting…';
  jsend('POST','/api/autopilot/run',autoBody()).then(d=>{m.textContent=d.message||'Started. Watch the job queue on the Create tab.'}).catch(e=>{m.className='kmsg bad';m.textContent=e.message});
});
})();

// ---- Post via (Direct YouTube or Postiz) on each short and in bulk
async function loadPostiz(){
  try{
    const s=await (await fetch('/api/postiz/status')).json();
    window.POSTIZ=s;
    const ch=s.configured?(await (await fetch('/api/postiz/channels')).json()).channels||[]:[];
    window.POSTIZ_CH=ch;
    document.querySelectorAll('.pvia,.pchs').forEach(fillVia);
  }catch(_){window.POSTIZ={configured:false};window.POSTIZ_CH=[]}
  const on=!!(window.POSTIZ&&window.POSTIZ.configured);
  document.querySelectorAll('.postiz-only,.pvia,#bvia').forEach(el=>{
    if(el.id==='bvia'||el.classList.contains('pvia')){
      const lab=el.closest('label');
      (lab||el).style.display=on?'':'none';
      if(!on)el.value='youtube';
    } else if(el.classList.contains('postiz-only')) el.hidden=!on;
  });
  if(!on){const b=$('#bchs'); if(b){const lab=b.closest('label'); (lab||b).style.display='none';}}
}
function fillVia(el){
  if(el.classList.contains('pvia')){
    const cur=el.value||'youtube';
    el.innerHTML='<option value="youtube">Direct YouTube</option><option value="postiz"'+(window.POSTIZ&&window.POSTIZ.configured?'':' disabled')+'>Postiz</option>';
    el.value=cur;
  }
  if(el.classList.contains('pchs')){
    const ch=window.POSTIZ_CH||[];
    el.innerHTML=ch.length?ch.map(c=>`<option value="${esc(c.id)}">${esc(c.name||c.identifier)} (${esc(c.label||c.identifier)})</option>`).join(''):'<option value="">Connect Postiz in Settings first</option>';
  }
}
function viaOf(el){const s=el.querySelector('.pvia');return s?s.value:'youtube'}
function chOf(el){return [...(el.querySelector('.pchs')||{selectedOptions:[]}).selectedOptions].map(o=>o.value).filter(Boolean)}

const _wire=window.wire;
if(_wire)window.wire=function(el){
  _wire(el);
  const pvia=el.querySelector('.pvia'),pchs=el.querySelector('.pchs');
  const sync=()=>{if(pchs)pchs.style.display=pvia&&pvia.value==='postiz'?'':'none'};
  if(pvia){pvia.onchange=sync;fillVia(pvia)}
  if(pchs){fillVia(pchs);pchs.multiple=true;sync()}
  const go=el.querySelector('.bpost'),sch=el.querySelector('.bsched');
  const send=async(when)=>{
    const P=el.dataset.path;
    try{await saveMeta(el);
      if(viaOf(el)==='postiz'){
        const ch=chOf(el);if(!ch.length)throw new Error('Pick at least one Postiz channel.');
        const d=await jpost('/api/postiz/post',{path:P,channels:ch,privacy:el.querySelector('.priv').value,publish_at:when||null});
        say(el,when?'Scheduled via Postiz.':'Posted via Postiz ('+(d.posts||[]).map(p=>p.postId).join(', ')+').');
      }else{
        const d=await jpost('/api/youtube/post',{path:P,privacy:el.querySelector('.priv').value,publish_at:when});
        say(el,(when?'Added to the queue, publishes '+esc(d.item.publish_local):'Added to the queue for posting now')+(d.connected?'.':'. Connect YouTube on the PC to start uploading.'));
        ytQueue();
      }
    }catch(e){say(el,esc(e.message),1)}
  };
  if(go)go.onclick=()=>send(null);
  if(sch)sch.onclick=()=>send(el.querySelector('.when').value);
};
const _bgo=$('#bgo')&&$('#bgo').onclick;
if($('#bgo'))$('#bgo').onclick=async()=>{
  const via=$('#bvia')?$('#bvia').value:'youtube';
  if(via!=='postiz'){if(_bgo)return _bgo();return}
  const m=$('#bmsg');if(!SEL.size){m.className='kmsg bad';m.textContent='Tick the shorts to schedule first (or Select all).';return}
  const ch=[...($('#bchs')||{selectedOptions:[]}).selectedOptions].map(o=>o.value).filter(Boolean);
  if(!ch.length){m.className='kmsg bad';m.textContent='Pick at least one Postiz channel.';return}
  try{
    const d=await jpost('/api/postiz/schedule-bulk',{paths:[...SEL],channels:ch,per_day:+$('#bpd').value,times:$('#btimes').value,start_date:$('#bstart').value,days:+$('#bdays').value,privacy:($('#bpriv')&&$('#bpriv').value)||'public'});
    m.className='kmsg ok';m.textContent=d.message||('Scheduled '+d.posted+' short(s) via Postiz.');SEL.clear();$('#seln').textContent=0;loadLib();
  }catch(e){m.className='kmsg bad';m.textContent=e.message}
};
loadPostiz();
// Hide Postiz key rows in Settings unless a Postiz key is already saved.
(function(){
  const _setForm = window.setForm;
  if (typeof _setForm !== 'function') return;
  window.setForm = function(keys){
    const on = !!(keys && keys.POSTIZ_API_KEY && keys.POSTIZ_API_KEY.set);
    const shown = {};
    Object.entries(keys || {}).forEach(([k,v]) => {
      if (!on && (k === 'POSTIZ_API_KEY' || k === 'POSTIZ_API_URL')) return;
      shown[k] = v;
    });
    return _setForm(shown);
  };
})();
"""


def inject(page: str) -> str:
    """Add the Autopilot tab, Post via controls, and Preview candidates to the local UI."""

    def rep(old: str, new: str, n: int = 1) -> None:
        nonlocal page
        if old not in page:
            raise RuntimeError(f"ui_automate: anchor not found: {old[:80]!r}")
        page = page.replace(old, new, n)

    rep(
        '<button type="button" id="t-find">🔎 Find videos</button></div>',
        '<button type="button" id="t-find">🔎 Find videos</button>'
        '<button type="button" id="t-auto">⚙️ Autopilot</button></div>',
    )
    # Autopilot panel sits after the Find tab markup (id="tab-find" … </div> of the tab)
    if 'id="tab-auto"' not in page:
        # FIND_HTML ends with the sticky bar's closing plus the tab-find wrapper
        anchor = '</div>\n</div>"""'  # not in PAGE
        # PAGE has the rendered FIND html; close of tab-find is the last </div> after fgo button
        if 'id="tab-find"' in page and 'id="fgo"' in page:
            # insert after the tab-find wrapper. The wrapper closes right after #fsticky.
            idx = page.find('id="tab-find"')
            # find the matching close: the FIND_HTML ends with `</div>` of #fsticky then `</div>` of tab-find
            marker = 'id="fgo">Proceed: make shorts from selected →</button></div>\n</div>'
            if marker not in page:
                marker = 'id="fgo">Proceed: make shorts from selected →</button></div></div>'
            if marker not in page:
                raise RuntimeError("ui_automate: could not find end of Find tab")
            page = page.replace(marker, marker + AUTO_HTML, 1)
        else:
            raise RuntimeError("ui_automate: Find tab missing")
    rep(
        '<div class=acts><select class=priv><option value=public>Public</option>'
        '<option value=unlisted>Unlisted</option><option value=private>Private</option></select>'
        '<button type=button class=bpost>Post now</button></div>\n'
        '<div class=acts><input type=datetime-local class=when value="${tomorrowAt(18)}">'
        '<button type=button class=bsched>Schedule</button></div>',
        '<div class=acts><select class=priv><option value=public>Public</option>'
        '<option value=unlisted>Unlisted</option><option value=private>Private</option></select>'
        '<select class=pvia title="Post via"><option value="youtube">Direct YouTube</option>'
        '<option value="postiz">Postiz</option></select>'
        '<button type=button class=bpost>Post now</button></div>\n'
        '<div class=acts><select class=pchs style="display:none;min-width:160px" title="Postiz channels"></select>'
        '<input type=datetime-local class=when value="${tomorrowAt(18)}">'
        '<button type=button class=bsched>Schedule</button></div>',
    )
    rep(
        '<button type="button" id="bgo">Schedule selected</button>',
        '<label>Post via<select id="bvia"><option value="youtube">Direct YouTube</option>'
        '<option value="postiz">Postiz</option></select></label>'
        '<label>Postiz channels<select id="bchs" multiple></select></label>'
        '<button type="button" id="bgo">Schedule selected</button>',
    )
    # Keep original tab() for first paint, then our script upgrades it
    if "function atab(" not in page:
        page = page.replace("</script></body>", AUTO_JS + "</script></body>", 1)
    return page


def _config_path() -> Path:
    return Path("config") / "autopilot.json"


def load_config() -> dict:
    p = _config_path()
    if not p.is_file():
        ex = Path("config") / "autopilot.json.example"
        if ex.is_file():
            return json.loads(ex.read_text(encoding="utf-8"))
        return {"source": "cc", "min_views": 50000, "window_days": 30, "min_minutes": 3, "max_minutes": 90}
    return json.loads(p.read_text(encoding="utf-8"))


def save_config(body: dict) -> dict:
    from shorts_creator import autopilot as ap
    cur = load_config()
    # reuse merge field names
    fields = (
        "preset", "via", "clips", "times", "tz", "privacy", "per_day", "source", "pick",
        "topics", "language", "region", "min_views", "window_days", "min_minutes",
        "max_minutes", "blocklist", "skip_music", "skip_title_filters", "postiz_channels",
        "source_channels", "shorts_per_day", "daily_uploads", "uploads_enabled",
        "post_window_start", "post_window_end", "times_manual",
    )
    out = dict(cur)
    for k in fields:
        if k not in body:
            continue
        v = body[k]
        if k in ("min_views", "window_days", "clips", "per_day", "shorts_per_day", "daily_uploads"):
            out[k] = int(v or 0)
        elif k in ("min_minutes", "max_minutes"):
            out[k] = float(v or 0)
        elif k in ("skip_music", "skip_title_filters", "uploads_enabled", "times_manual"):
            out[k] = bool(v) if not isinstance(v, str) else v.lower() in ("1", "true", "yes", "on")
        elif k in ("blocklist", "postiz_channels", "source_channels"):
            if isinstance(v, str):
                out[k] = [x.strip() for x in v.replace(",", "\n").splitlines() if x.strip()]
            else:
                out[k] = list(v or [])
        elif k == "times" and isinstance(v, str):
            out[k] = [x.strip() for x in v.split(",") if x.strip()]
        else:
            out[k] = v
    from shorts_creator.daily_plan import normalize_config
    if "shorts_per_day" not in body and "clips" in body:
        out.pop("shorts_per_day", None)
        out["shorts_per_day"] = out.get("clips")
    if "times" in body and "times_manual" not in body:
        # Older UIs only send times: keep them as the user's own times.
        out["times_manual"] = True
    out = normalize_config(out)
    path = _config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
    return out


def register(app, *, same_origin: Callable, clip_path: Callable, rel: Callable, is_local: Callable | None = None):
    """Attach Postiz + CC + autopilot routes to the FastAPI app."""
    from shorts_creator import autopilot as ap
    from shorts_creator import ccsearch
    from shorts_creator import postiz as pz
    from shorts_creator import youtube as ytmod

    @app.get("/api/postiz/status")
    def postiz_status():
        try:
            return pz.status()
        except Exception as e:  # noqa: BLE001
            return {"configured": pz.configured(), "ok": False, "message": str(e).splitlines()[0][:240]}

    @app.get("/api/postiz/channels")
    def postiz_channels():
        if not pz.configured():
            return {"configured": False, "channels": [],
                    "message": "Add POSTIZ_API_KEY in Settings (localhost only) to list Postiz channels."}
        try:
            return {"configured": True, "channels": pz.list_integrations()}
        except pz.PostizError as e:
            raise HTTPException(502, str(e)) from e

    @app.post("/api/postiz/post")
    def postiz_post(request: Request, body: dict = Body(...)):
        same_origin(request)
        if not pz.configured():
            raise HTTPException(400, "Add POSTIZ_API_KEY in Settings first.")
        mp4 = clip_path(str(body.get("path") or ""))
        channels = body.get("channels") or body.get("channel")
        when = (body.get("publish_at") or "").strip() or None
        try:
            result = pz.post_short(mp4, channels, when=when, privacy=str(body.get("privacy") or "public"))
        except (pz.PostizError, ValueError) as e:
            raise HTTPException(400, str(e)) from e
        return result

    @app.post("/api/postiz/schedule-bulk")
    def postiz_schedule_bulk(request: Request, body: dict = Body(...)):
        same_origin(request)
        if not pz.configured():
            raise HTTPException(400, "Add POSTIZ_API_KEY in Settings first.")
        paths = body.get("paths") or []
        files = []
        for p in paths:
            files.append(clip_path(str(p)))
        if not files:
            raise HTTPException(400, "Tick the shorts to schedule first.")
        try:
            slots = ytmod.assign_slots(
                len(files),
                int(body.get("per_day") or 3),
                body.get("times") or "09:00,13:00,18:00",
                body.get("start_date") or ytmod.now_utc().date().isoformat(),
                int(body.get("days") or 14),
            )
            posted = pz.post_folder(files, body.get("channels"), slots=slots,
                                    privacy=str(body.get("privacy") or "public"))
        except (pz.PostizError, ValueError) as e:
            raise HTTPException(400, str(e)) from e
        return {"posted": len(posted), "items": posted,
                "message": f"Scheduled {len(posted)} short(s) via Postiz."}

    @app.get("/api/cc_candidates")
    def cc_candidates(topics: str = "", language: str = "", region: str = "",
                      min_views: int = 0, window_days: int = 0, min_minutes: float = 0,
                      max_minutes: float = 0, blocklist: str = "", limit: int = 12):
        used = ap.used_ids()
        bl = [x.strip() for x in blocklist.replace(",", "\n").splitlines() if x.strip()]
        try:
            res = ccsearch.candidates(
                used=used, topics=topics, language=language, region=region,
                window_days=window_days or None,
                min_views=min_views or None,
                min_minutes=min_minutes or None,
                max_minutes=max_minutes or None,
                blocklist=bl or None,
            )
        except ccsearch.CCSearchError as e:
            raise HTTPException(400, str(e)) from e
        vids = (res.get("videos") or [])[: max(1, min(int(limit or 12), 25))]
        return {**res, "videos": vids}

    @app.get("/api/autopilot/config")
    def get_auto_config():
        return {"config": load_config()}

    @app.post("/api/autopilot/config")
    def set_auto_config(request: Request, body: dict = Body(...)):
        same_origin(request)
        return {"config": save_config(body)}

    @app.get("/api/autopilot/history")
    def auto_history():
        try:
            st = ap.load_state()
        except Exception:  # noqa: BLE001
            st = {}
        items = st.get("videos") if isinstance(st, dict) and "videos" in st else (
            st if isinstance(st, list) else st.get("posts") or []
        )
        return {"items": items or []}

    @app.post("/api/autopilot/run")
    def auto_run(request: Request, body: dict = Body(...)):
        """Start a local autopilot run (this PC). The dashboard/Action path does not use this."""
        same_origin(request)
        cfg = save_config(body)
        import threading
        import argparse

        ns = argparse.Namespace(**{**cfg, "via": cfg.get("via") or "youtube", "dry_run": False,
                                   "out": "output/autopilot", "log": None})
        # fill any missing argparse fields with merge_config defaults
        def work():
            try:
                # Build argv so main()/run() get a real namespace
                argv = ["--via", str(cfg.get("via") or "youtube"),
                        "--source", str(cfg.get("source") or "cc"),
                        "--pick", str(cfg.get("pick") or "viral"),
                        "--clips", str(cfg.get("clips") or 3),
                        "--tz", str(cfg.get("tz") or "Asia/Kolkata")]
                if cfg.get("preset"):
                    argv += ["--preset", str(cfg["preset"])]
                if cfg.get("topics"):
                    argv += ["--topics", str(cfg["topics"])]
                if cfg.get("times"):
                    t = cfg["times"]
                    argv += ["--times", t if isinstance(t, str) else ",".join(t)]
                ap.main(argv)
            except Exception as e:  # noqa: BLE001
                print(f"[autopilot] run failed: {type(e).__name__}: {e}", flush=True)

        threading.Thread(target=work, daemon=True, name="autopilot").start()
        return {"ok": True, "message": "Autopilot started on this computer. Watch the console / output folder."}

    return app
