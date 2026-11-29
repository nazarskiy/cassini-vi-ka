(() => {
  'use strict';
  const $ = (s, root = document) => root.querySelector(s);
  const list = $('#alertList'), detail = $('#detail'), empty = $('.detail-empty'), panel = $('#rulesPanel');
  const state = {filter:'new', alerts:new Map(), selected:null, cursor:null, rules:[], stream:null, timer:null, urls:new Set(), slack:false};
  const escText = (value) => value == null ? '' : String(value);
  const api = async (path, options = {}) => {
    const response = await fetch(path, {...options, headers:{...(options.body ? {'Content-Type':'application/json'} : {}), ...(options.headers || {})}});
    if (!response.ok) { let msg = `Request failed (${response.status})`, code = null; try { const body = await response.json(); code = typeof body.detail?.code === 'string' ? body.detail.code : null; msg = body.detail?.message || body.detail || body.message || msg; } catch {} const err = new Error(String(msg).slice(0,180)); err.status = response.status; err.code = code; throw err; }
    if (response.status === 204) return null;
    return response.headers.get('content-type')?.includes('application/json') ? response.json() : response;
  };
  const time = value => { if (!value) return 'Time unavailable'; const d = new Date(value); return Number.isNaN(+d) ? 'Time unavailable' : `${d.toLocaleString()} · UTC ${d.toISOString().slice(11,16)}`; };
  const eventOf = a => a?.event || {};
  const subject = e => e.subject || {};
  const keyId = a => String(a?.id || '');
  function putAlert(a, fromStream = false) {
    const id = keyId(a); if (!id) return;
    const previous = state.alerts.get(id);
    state.alerts.set(id, fromStream && previous?.status === 'ack' ? {...a, status:'ack', acked_at:previous.acked_at} : {...previous, ...a});
  }
  const groupOf = id => (window.BoardHelpers?.groupAlertsByEvent([...state.alerts.values()]) || []).find(g=>g.alerts.some(x=>x.id===id)) || null;
  function row(g) {
    const a=g.primary, e=eventOf(a), s=subject(e), type=escText(e.type || 'Alert').replaceAll('_',' '), who=s.registration || s.name || s.airfield || s.port || s.callsign || s.icao24 || s.mmsi || s.operator || '';
    const summary=e.summary || 'Event details are available';
    const el=document.createElement('button'); el.className=`alert-row${g.status==='new'?' is-new':''}${g.alerts.some(x=>x.id===state.selected)?' selected':''}`; el.type='button'; el.dataset.id=a.id;
    const top=document.createElement('div'); top.className='row-top'; const t=document.createElement('span'); t.className='row-type'; t.textContent=type; const tm=document.createElement('span'); tm.className='row-time'; tm.textContent=time(e.time?.detected_at || e.time?.start); top.append(t,tm);
    const sm=document.createElement('p'); sm.className='row-summary'; sm.textContent=`${who ? `${who} · ` : ''}${summary}`;
    const bottom=document.createElement('div'); bottom.className='row-bottom'; const score=document.createElement('span'); score.className='metric'; score.textContent='Score '; const sv=document.createElement('strong'); sv.textContent=Number.isFinite(e.score)?e.score.toFixed(2):'—'; score.append(sv); const conf=document.createElement('span'); conf.className='metric conf'; conf.textContent='Confidence '; const cv=document.createElement('strong'); cv.textContent=Number.isFinite(e.confidence)?e.confidence.toFixed(2):'—'; conf.append(cv); const status=document.createElement('span'); status.className=g.status==='new'?'state-new':'state-ack'; status.textContent=g.status==='new'?'NEW':'ACK'; bottom.append(score,conf,status); const rules=document.createElement('p'); rules.className='row-rules'; rules.textContent=g.rule_names.length>1?`Matched: ${g.rule_names.join(', ')}`:`Rule: ${g.rule_names[0]||'Rule removed'}`; el.append(top,sm,rules,bottom); el.addEventListener('click',()=>selectAlert(a.id)); return el;
  }
  function renderList() {
    list.replaceChildren(); const BH=window.BoardHelpers;
    const filtered=[...state.alerts.values()].filter(a=>!state.site||BH?.alertMatchesSite(a,state.site)); renderSiteChip();
    const groups=BH.groupAlertsByEvent(filtered).filter(g=>state.filter==='all'||g.status==='new');
    if (!groups.length) { const p=document.createElement('p'); p.className='subtle'; p.textContent=state.filter==='new'?'No new alerts.':'No alerts yet.'; list.append(p); }
    groups.forEach(g=>list.append(row(g)));
    // Badge: new groups over all cached alerts (not site-filtered); '+' when older pages are still unloaded.
    const newGroups=BH.groupAlertsByEvent([...state.alerts.values()]).filter(g=>g.status==='new').length;
    $('#newBadge').textContent=`${newGroups}${state.cursor?'+':''} new`; $('#loadMore').hidden=!state.cursor;
  }
  function renderSiteChip(){const chip=$('#siteChip');if(!chip)return;chip.replaceChildren();chip.hidden=!state.site;if(!state.site)return;const b=document.createElement('button');b.type='button';b.className='site-chip';b.textContent=`Site: ${state.site} ×`;b.setAttribute('aria-label',`Remove site filter ${state.site}`);b.addEventListener('click',()=>setSiteFilter(null));chip.append(b);}
  function setSiteFilter(id){state.site=id||null;if(state.site){state.filter='all';document.querySelectorAll('[data-filter]').forEach(x=>x.classList.toggle('active',x.dataset.filter==='all'));state.cursor=null;renderList();reconcile();}else renderList();}
  window.AlertsFeed={setSiteFilter};
  async function reconcile() {
    try { const page=await api(`/api/alerts?limit=50${state.filter==='new'?'&status=new':''}`); state.cursor=page.next_cursor; state.newTotal=page.new_total; for(const a of page.items||[])putAlert(a); renderList(); }
    catch(e){ $('#feedNotice').textContent=`Feed unavailable: ${e.message}`; }
  }
  async function loadOlder() { if(!state.cursor)return; try{ const p=await api(`/api/alerts?limit=50${state.filter==='new'?'&status=new':''}&cursor=${encodeURIComponent(state.cursor)}`); state.cursor=p.next_cursor;state.newTotal=p.new_total;(p.items||[]).forEach(a=>putAlert(a));renderList(); }catch(e){toast(`Could not load older alerts: ${e.message}`);} }
  function clearUrls(){ for(const u of state.urls)URL.revokeObjectURL(u);state.urls.clear(); }
  async function selectAlert(id) {
    state.selected=id; renderList(); clearUrls(); detail.replaceChildren(); detail.hidden=false;empty.hidden=true;
    if(innerWidth<=760){$('#feedPane').classList.add('mobile-hidden');$('#detailPane').classList.add('mobile-open');}
    try { const a=await api(`/api/alerts/${encodeURIComponent(id)}`);putAlert(a);renderList();renderDetail(state.alerts.get(id)); }
    catch(e){const p=document.createElement('p');p.className='notice';p.textContent=`Alert details unavailable: ${e.message}`;detail.append(p);}
  }
  function renderDetail(a) {
    detail.replaceChildren();const back=document.createElement('button');back.className='button quiet back-feed';back.textContent='← Back to feed';back.addEventListener('click',()=>{$('#feedPane').classList.remove('mobile-hidden');$('#detailPane').classList.remove('mobile-open');});detail.append(back); const e=eventOf(a),s=subject(e); const head=document.createElement('div');head.className='detail-head';const h=document.createElement('div');const title=document.createElement('h2');title.textContent=(e.type||'Alert').replaceAll('_',' ');const tm=document.createElement('div');tm.className='detail-time';const grp=groupOf(a.id);tm.textContent=`${time(e.time?.detected_at || e.time?.start)} · ${(grp?.rule_names.length?grp.rule_names:[a.rule_name||'Rule removed']).join(' · ')}`;h.append(title,tm);const actions=document.createElement('div');actions.className='detail-actions';if(a.status==='new'){const ack=document.createElement('button');ack.className='button primary';ack.textContent='Acknowledge';ack.addEventListener('click',async()=>{ack.disabled=true;
      // Resolve the group at click time (SSE or backfill may have changed it). Siblings on unloaded pages are not covered: reconcile() may show them again.
      const grp=groupOf(a.id),ids=grp?.new_ids.length?grp.new_ids:[a.id];
      const res=await Promise.allSettled(ids.map(id=>api(`/api/alerts/${encodeURIComponent(id)}/ack`,{method:'POST'})));
      res.forEach(r=>{if(r.status==='fulfilled')putAlert(r.value);});const failed=res.filter(r=>r.status==='rejected').length;
      if(failed){ack.disabled=false;toast(`Could not acknowledge ${failed} of ${ids.length} alerts`);}
      await reconcile();await loadStatus();renderList();const cur=state.alerts.get(a.id);if(cur)renderDetail(cur);});actions.append(ack);}else{const tag=document.createElement('span');tag.className='state-ack';tag.textContent='Acknowledged';actions.append(tag);}head.append(h,actions);detail.append(head);
    const meta=document.createElement('div');meta.className='event-meta';const add=(txt,cls='pill')=>{const x=document.createElement('span');x.className=cls;x.textContent=txt;meta.append(x);};if(s.airfield)add(`Airfield ${s.airfield}`);if(s.registration)add(`Registration ${s.registration}`);if(s.callsign)add(`Callsign ${s.callsign}`);if(s.icao24)add(`ICAO24 ${s.icao24}`);if(s.operator)add(`Operator ${s.operator}`);if(s.name)add(`Vessel ${s.name}`);if(s.mmsi)add(`MMSI ${s.mmsi}`);if(s.imo)add(`IMO ${s.imo}`);if(s.flag)add(`Flag ${String(s.flag).length===2?String(s.flag).toUpperCase():s.flag}`,'pill flag-pill');if(s.port)add(`Port ${s.port}`);add(`Score ${Number.isFinite(e.score)?e.score.toFixed(2):'—'}`,'pill score-pill');add(`Confidence ${Number.isFinite(e.confidence)?e.confidence.toFixed(2):'—'}`,'pill confidence-pill');detail.append(meta);
    const summary=document.createElement('p');summary.className='summary';summary.textContent=e.summary||'No event summary provided.';detail.append(summary);
    const sec=document.createElement('section');sec.className='detail-section';const eh=document.createElement('h3');eh.textContent='Evidence';sec.append(eh);const evid=Array.isArray(e.evidence)?e.evidence:[];if(!evid.length){const p=document.createElement('p');p.className='subtle';p.textContent='No evidence attached to this alert.';sec.append(p);}else for(const item of evid){const card=document.createElement('div');card.className='evidence-item';const info=document.createElement('div');const nm=document.createElement('div');nm.className='evidence-name';nm.textContent=item.kind||'Evidence';const src=document.createElement('div');src.className='evidence-source';src.textContent=item.source||'Source not specified';info.append(nm,src);const btn=document.createElement('button');btn.className='button';btn.textContent='View';btn.addEventListener('click',()=>viewEvidence(a,item,card));card.append(info,btn);sec.append(card);}detail.append(sec);
    renderResponders(a);
    renderHazards(a);
    renderWeather(a);
  }
  const contextCache = new Map();
  function contextFor(a) {
    if (!contextCache.has(a.id)) {
      const p = api(`/api/alerts/${encodeURIComponent(a.id)}/context`);
      contextCache.set(a.id, p);
      p.catch(err => { if (!(err.status === 404 && err.code === 'context_not_found') && contextCache.get(a.id) === p) contextCache.delete(a.id); });
    }
    return contextCache.get(a.id);
  }
  function renderResponders(a) {
    const BH = window.BoardHelpers; if (!BH) return;
    const sec = document.createElement('section'); sec.className = 'detail-section responders'; const h = document.createElement('h3'); h.textContent = 'Nearby responders'; sec.append(h);
    const body = document.createElement('div'); sec.append(body); detail.append(sec);
    const load = () => {
      body.replaceChildren(textNode('Loading nearby responders…', 'subtle'));
      contextFor(a).then(ctx => {
        if (state.selected !== a.id || !sec.isConnected) return;
        paintResponders(body, ctx, BH);
      }, err => {
        if (state.selected !== a.id || !sec.isConnected) return;
        if (err.status === 404 && err.code === 'context_not_found') { body.replaceChildren(textNode('No facility data near this event', 'subtle')); return; }
        body.replaceChildren(textNode(`Nearby responders unavailable (${err.message})`, 'subtle'));
        if (err.code !== 'alert_not_found') { const r = document.createElement('button'); r.type = 'button'; r.className = 'button quiet'; r.textContent = 'Retry'; r.addEventListener('click', load); body.append(r); }
      });
    };
    load();
  }
  function renderHazards(a) {
    const BH = window.BoardHelpers; if (!BH) return;
    const sec = document.createElement('section'); sec.className = 'detail-section hazards'; const h = document.createElement('h3'); h.textContent = 'Nearby hazards'; sec.append(h);
    const body = document.createElement('div'); sec.append(body); body.append(textNode('Loading nearby hazards…', 'subtle')); detail.append(sec);
    contextFor(a).then(ctx => {
      if (state.selected !== a.id || !sec.isConnected) return;
      if (!Array.isArray(ctx?.hazards)) { sec.remove(); return; }
      paintHazards(body, ctx.hazards, BH);
    }, () => {
      if (state.selected !== a.id || !sec.isConnected) return;
      sec.remove();
    });
  }
  function renderWeather(a) {
    const BH = window.BoardHelpers; if (!BH) return;
    const sec = document.createElement('section'); sec.className = 'detail-section weather'; const h = document.createElement('h3'); h.textContent = 'Weather at event time'; sec.append(h);
    const body = document.createElement('div'); sec.append(body); body.append(textNode('Loading weather…', 'subtle')); detail.append(sec);
    contextFor(a).then(ctx => {
      if (state.selected !== a.id || !sec.isConnected) return;
      const w = ctx?.weather;
      if (w === null) { body.replaceChildren(textNode('No weather record near this event', 'subtle')); return; }
      const m = BH.weatherEventModel(w, Date.parse(eventOf(a)?.time?.start));
      if (!m) { sec.remove(); return; }
      paintWeather(body, m, BH);
    }, () => {
      if (state.selected !== a.id || !sec.isConnected) return;
      sec.remove();
    });
  }
  function paintWeather(body, m, BH) {
    body.replaceChildren();
    const l1 = document.createElement('div'); l1.className = 'responder-name'; const hl = document.createElement('strong'); hl.textContent = m.headline; l1.append(hl); body.append(l1);
    if (m.detail) body.append(textNode(m.detail, 'responder-line'));
    const row = document.createElement('div'); row.className = 'wx-assess';
    const pill = document.createElement('span'); pill.className = `pill wx-pill wx-${m.assessment}`;
    pill.textContent = `${BH.WEATHER_GLYPHS[m.assessment]} ${m.assessment}${m.reasons.length ? `: ${m.reasons.join(', ')}` : ''}`; row.append(pill); body.append(row);
    body.append(textNode(m.verdict.charAt(0).toUpperCase() + m.verdict.slice(1), 'responder-line'));
    if (m.caveat) body.append(textNode(m.caveat, 'subtle'));
    if (m.attribution) body.append(textNode(`${m.attribution}. Not an aviation weather briefing.`, 'subtle responders-source'));
  }
  function paintHazards(body, hazards, BH) {
    body.replaceChildren();
    if (!hazards.length) { body.append(textNode('No hazards within 50 km', 'subtle')); return; }
    const sorted = BH.sortHazards(hazards), shown = sorted.slice(0, 5);
    shown.forEach(hz => {
      const item = document.createElement('div'); item.className = 'responder hazard';
      const l1 = document.createElement('div'); l1.className = 'responder-name';
      const nm = document.createElement('strong'); nm.textContent = (typeof hz.name === 'string' && hz.name.trim()) || 'unnamed'; l1.append(nm);
      const pill = t => { if (!t) return; const x = document.createElement('span'); x.className = 'pill'; x.textContent = t; l1.append(' ', x); };
      pill(BH.hazardKindMeta(hz.kind).label); pill(BH.humanize(hz.status)); pill(BH.humanize(hz.severity));
      item.append(l1);
      const dist = BH.formatHazardDistance(hz.distance_km), area = BH.formatArea(hz.area_ha), age = BH.ageLabel(hz.observed_at);
      const parts = [dist === '-' ? '' : dist, area === '-' ? '' : area, age ? `observed ${age}` : ''].filter(Boolean);
      if (parts.length) item.append(textNode(parts.join(' · '), 'responder-line'));
      body.append(item);
    });
    if (sorted.length > shown.length) body.append(textNode(`+${sorted.length - shown.length} more`, 'subtle'));
    const names = [...new Set(shown.map(hz => hz?.source?.name).filter(n => typeof n === 'string' && n.trim()))];
    body.append(textNode(`${names.length ? `Source: ${names.join(' · ')}. ` : ''}Satellite-derived and delayed; not an official warning.`, 'subtle responders-source'));
  }
  function paintResponders(body, ctx, BH) {
    body.replaceChildren();
    if (BH.respondersEmpty(ctx)) { body.append(textNode('No facility data near this event', 'subtle')); return; }
    if (Number.isFinite(ctx.radius_km)) body.append(textNode(`Within ${ctx.radius_km} km of the event point`, 'subtle'));
    for (const kind of BH.FACILITY_KINDS) {
      const meta = BH.facilityKindMeta(kind), raw = Array.isArray(ctx.responders?.[kind]) ? ctx.responders[kind] : [];
      const items = (kind === 'hospital' ? BH.sortResponders(raw) : [...raw].sort((x, y) => (Number.isFinite(x?.distance_km) ? x.distance_km : Infinity) - (Number.isFinite(y?.distance_km) ? y.distance_km : Infinity))).slice(0, 3);
      const group = document.createElement('div'); group.className = 'responder-group';
      const gh = document.createElement('h4'); gh.textContent = `${meta.plural} (${items.length})`; group.append(gh);
      if (!items.length) group.append(textNode('None found within this radius', 'subtle'));
      items.forEach(f => group.append(responderItem(f, BH)));
      body.append(group);
    }
    body.append(textNode('Source: OpenStreetMap contributors (ODbL). Not an official registry; no live availability.', 'subtle responders-source'));
  }
  function responderItem(f, BH) {
    const m = BH.facilityPopupModel(f), item = document.createElement('div'); item.className = 'responder';
    const l1 = document.createElement('div'); l1.className = 'responder-name'; const nm = document.createElement('strong'); nm.textContent = m.title; l1.append(nm);
    const pill = (t, c = 'pill') => { const x = document.createElement('span'); x.className = c; x.textContent = t; l1.append(' ', x); };
    if (m.subtype) pill(m.subtype);
    if (f.kind === 'hospital' && f.emergency === true) pill('Emergency', 'pill emergency');
    if (f.kind === 'hospital' && f.helipad === true) pill('Helipad');
    item.append(l1);
    if (m.description) item.append(textNode(m.description, 'subtle'));
    if (f.kind === 'hospital' && m.speciality.text) {
      const l2 = document.createElement('div'); l2.className = 'responder-spec'; l2.append(m.speciality.text);
      if (m.speciality.inferred) { const i = document.createElement('span'); i.className = 'inferred'; i.textContent = ' inferred from name'; i.title = 'Specialities guessed from the facility name; OSM does not tag them'; l2.append(i); }
      item.append(l2);
    }
    const l3 = document.createElement('div'); l3.className = 'responder-line'; const parts = [BH.formatDistance(f?.distance_km)];
    l3.append(parts[0]);
    const sep = () => l3.append(' · ');
    if (m.phone) { sep(); if (m.phone.href) { const a = document.createElement('a'); a.href = m.phone.href; a.textContent = m.phone.text; l3.append(a); } else l3.append(m.phone.text); }
    if (m.website) { sep(); const a = document.createElement('a'); a.href = m.website.href; a.target = '_blank'; a.rel = 'noopener noreferrer'; a.textContent = m.website.text; l3.append(a); }
    if (m.email) { sep(); l3.append(m.email); }
    if (m.address) { sep(); l3.append(m.address); }
    item.append(l3);
    if (window.Board?.showFacility && Array.isArray(f?.point)) { const b = document.createElement('button'); b.type = 'button'; b.className = 'link-button'; b.textContent = 'Show on map'; b.addEventListener('click', () => window.Board.showFacility(f.point)); item.append(b); }
    return item;
  }
  async function viewEvidence(a,item,card){ const content=document.createElement('div');content.className='evidence-content';content.textContent='Loading evidence…';const old=card.querySelector('.evidence-content');old?.remove();card.append(content);try{const r=await api(`/api/alerts/${encodeURIComponent(a.id)}/evidence/${encodeURIComponent(item.id)}`);let obj=r,img=null;if(r instanceof Response){const blob=await r.blob();if((r.headers.get('content-type')||'').startsWith('image/png')){const u=URL.createObjectURL(blob);state.urls.add(u);img=document.createElement('img');img.src=u;img.alt=`${item.kind||'Evidence'} image`;img.style.maxWidth='100%';}else obj=JSON.parse(await blob.text());}content.replaceChildren();if(img)content.append(img);else renderEvidenceObject(item,obj,content);}catch(err){content.textContent=`Evidence unavailable or invalid (${err.message}).`;}}
  function renderEvidenceObject(item,obj,host){if(item.kind==='coverage'){renderCoverage(obj,host);return;}if(item.kind==='track'){renderTrack(obj,host);return;}if(item.kind==='watchlist_hit'&&renderWatchlistHit(obj,host))return;const pre=document.createElement('pre');pre.className='coverage-raw';pre.textContent=JSON.stringify(obj,null,2);host.append(pre);}
  function renderTrack(data,host){const title=document.createElement('div');title.className='track-title';title.textContent='Track positions (schematic; no basemap)';host.append(title);if(!data||data.type!=='FeatureCollection'||!Array.isArray(data.features)){host.append(textNode('Track unavailable: unsupported GeoJSON.','subtle'));return;}
    const lines=[],pts=[];const valid=p=>Array.isArray(p)&&p.length>=2&&Number.isFinite(p[0])&&Number.isFinite(p[1])&&p[0]>=-180&&p[0]<=180&&p[1]>=-90&&p[1]<=90;
    for(const f of data.features){const g=f?.geometry,props=f?.properties||{},label=String(props.name||props.callsign||props.registration||props.mmsi||props.icao24||'Track');if(g?.type==='Point'&&valid(g.coordinates))pts.push({coords:[g.coordinates],label});if(g?.type==='LineString'&&Array.isArray(g.coordinates)){const c=g.coordinates.filter(valid);if(c.length)lines.push({coords:c,label});}}
    if(!lines.length&&!pts.length){host.append(textNode('No valid WGS84 track coordinates in this evidence.','subtle'));return;}
    const layout=document.createElement('div');layout.className='track-layout';const left=document.createElement('div'),canvas=document.createElement('canvas');canvas.className='track-canvas';canvas.width=720;canvas.height=420;canvas.setAttribute('role','img');canvas.setAttribute('aria-label','Schematic plot of validated track coordinates');left.append(canvas);const select=document.createElement('select');select.className='track-select';select.setAttribute('aria-label','Select track');const all=document.createElement('option');all.value='all';all.textContent='All tracks';select.append(all);const names=[...new Set([...lines,...pts].map(x=>x.label))];names.forEach(n=>{const o=document.createElement('option');o.value=n;o.textContent=n;select.append(o);});left.insertBefore(select,canvas);const text=document.createElement('ul');text.className='track-list';[...lines,...pts].forEach(x=>{const li=document.createElement('li');li.textContent=`${x.label}: ${x.coords.length} position${x.coords.length===1?'':'s'} · ${x.coords[0][1].toFixed(4)}, ${x.coords[0][0].toFixed(4)}`;text.append(li);});layout.append(left,text);host.append(layout);const ctx=canvas.getContext('2d');const draw=()=>{ctx.clearRect(0,0,canvas.width,canvas.height);const active=[...lines,...pts].filter(x=>select.value==='all'||x.label===select.value);const coords=active.flatMap(x=>x.coords);let xs=coords.map(c=>c[0]),ys=coords.map(c=>c[1]),dx=Math.max(...xs)-Math.min(...xs)||.01,dy=Math.max(...ys)-Math.min(...ys)||.01;const X=x=>30+(x-Math.min(...xs))/dx*660,Y=y=>390-(y-Math.min(...ys))/dy*360;ctx.strokeStyle='#dce3e8';ctx.lineWidth=1;for(let i=0;i<5;i++){ctx.beginPath();ctx.moveTo(25,20+i*90);ctx.lineTo(695,20+i*90);ctx.stroke();}active.forEach((f,i)=>{ctx.strokeStyle=['#bd7918','#397c91','#647f55','#845d83'][i%4];ctx.fillStyle=ctx.strokeStyle;ctx.lineWidth=3;ctx.beginPath();f.coords.forEach((c,j)=>j?ctx.lineTo(X(c[0]),Y(c[1])):ctx.moveTo(X(c[0]),Y(c[1])));ctx.stroke();f.coords.forEach(c=>{ctx.beginPath();ctx.arc(X(c[0]),Y(c[1]),4,0,Math.PI*2);ctx.fill();});});};select.addEventListener('change',draw);draw();}
  function renderWatchlistHit(obj,host){
    const d=window.BoardHelpers?.describeWatchlistHit(obj);if(!d)return false;
    const box=document.createElement('div');box.className='watchlist-hit';
    const head=document.createElement('div');head.className='coverage-title';head.textContent=d.title;if(d.synthetic){const b=document.createElement('span');b.className='syn-badge';b.textContent='SYNTHETIC DEMO';head.append(' ',b);}box.append(head);
    if(d.facts.length){const dl=document.createElement('dl');dl.className='hit-facts';d.facts.forEach(([k,v])=>{const dt=document.createElement('dt');dt.textContent=k;const dd=document.createElement('dd');dd.textContent=v;dl.append(dt,dd);});box.append(dl);}
    d.matches.forEach(m=>{const card=document.createElement('div');card.className='hit-card';const nm=document.createElement('strong');nm.textContent=m.name+(m.flag?` · ${m.flag}`:'');card.append(nm);
      if(m.riskLabel){const r=document.createElement('span');r.className='risk-label';r.textContent=m.riskLabel;card.append(' ',r);}
      m.tags.forEach(t=>{const x=document.createElement('span');x.className='risk-tag';x.textContent=t;card.append(' ',x);});
      if(m.datasets.length){const p=document.createElement('div');p.className='subtle';p.textContent=m.datasets.join(', ');card.append(p);}
      if(m.sourceUrl){const a=document.createElement('a');a.href=m.sourceUrl;a.target='_blank';a.rel='noopener noreferrer';a.textContent='Source';card.append(a);}
      if(m.imoConflict){const w=document.createElement('div');w.className='hit-warning';w.textContent='IMO differs from AIS static data';card.append(w);}
      box.append(card);});
    if(d.moreMatches>0)box.append(textNode(`+${d.moreMatches} more`,'subtle'));
    if(d.provenance)box.append(textNode(d.provenance,'subtle'));
    const det=document.createElement('details');const sum=document.createElement('summary');sum.textContent='Raw JSON';const pre=document.createElement('pre');pre.className='coverage-raw';pre.textContent=JSON.stringify(obj,null,2);det.append(sum,pre);box.append(det);
    host.append(box);return true;
  }
  function renderCoverage(d,host){const panel=document.createElement('div');panel.className='coverage';const h=document.createElement('div');h.className='coverage-title';h.textContent='Coverage and baseline evidence';panel.append(h);if(!d||d.schema!=='airport_disruption_coverage@1'){const n=document.createElement('p');n.className='coverage-caveat';n.textContent='Coverage evidence; not a flight track.';const pre=document.createElement('pre');pre.className='coverage-raw';pre.textContent=JSON.stringify(d,null,2);panel.append(n,pre);host.append(panel);return;}const hours=Array.isArray(d.hours)?d.hours:[];const sub=document.createElement('p');sub.className='coverage-sub';sub.textContent=`${d.airfield||'Airfield'} · ${d.window?.start||'Window unavailable'} · ${hours.length} sampled hours · ${d.weeks??'—'} baseline weeks`;panel.append(sub);if(hours.length){for(const x of hours){const row=document.createElement('div');row.className='hour-row';const label=textNode(x.hour??'Hour','');const bg=document.createElement('div');bg.className='bar-bg';const bar=document.createElement('div');bar.className=`bar${x.complete===false?' partial':''}`;const n=Number(x.covered_frac??0);bar.style.width=`${Math.max(0,Math.min(1,n))*100}%`;bg.append(bar);const frac=textNode(`${Math.round(n*100)}%`,'');const st=textNode(x.complete===false?'Partial':'Complete','');row.append(label,bg,frac,st);panel.append(row);}}else panel.append(textNode('Hourly coverage values unavailable.','subtle'));const samples=hours.reduce((sum,x)=>sum+(Number(x.n_samples)||0),0);const limits=Array.isArray(d.limits)?d.limits.join(' · '):String(d.limits||'');const caveat=textNode(`${hours.filter(x=>x.complete).length}/${hours.length} hours complete · ${samples} samples · baseline: ${(d.baseline_sources||[]).join(', ')||'unspecified'}${limits?` · Limits: ${limits}`:''}`,'coverage-caveat');panel.append(caveat);host.append(panel);}
  function textNode(value,cls){const x=document.createElement('p');if(cls)x.className=cls;x.textContent=String(value);return x;}
  async function loadStatus(){try{const s=await api('/api/status');state.slack=s.slack_configured;const c=$('#connection');c.className=`connection ${s.layer_connected?'connected':'failed'}`;c.lastChild.textContent=s.layer_connected?' Connected':' Disconnected';let msg=s.last_error?`Layer: ${String(s.last_error).slice(0,100)}`:'';if(s.last_webhook_at||s.last_backfill_at)msg+=`${msg?' · ':''}Webhook ${time(s.last_webhook_at)} · Backfill ${time(s.last_backfill_at)}`;$('#feedNotice').textContent=msg;}catch(e){$('#connection').className='connection failed';$('#connection').lastChild.textContent=' Status unavailable';}}
  function toast(msg){const t=$('#toast');t.textContent=msg;t.classList.add('show');setTimeout(()=>t.classList.remove('show'),3600);}
  async function openRules(){panel.hidden=false;document.body.classList.add('rules-open');try{state.rules=await api('/api/rules');renderRules();}catch(e){$('#ruleList').textContent=`Rules unavailable: ${e.message}`;}}
  function renderRules(){const host=$('#ruleList');host.replaceChildren();if(!state.rules.length){host.append(textNode('No alert rules yet.','subtle'));return;}state.rules.forEach(r=>{const card=document.createElement('div');card.className='rule-card';const h=document.createElement('h3');h.textContent=`${r.name}${r.enabled?'':' · disabled'}`;const p=document.createElement('p');p.textContent=`${r.target?`${r.target.kind}: ${r.target.value}`:'Any target'} · ${r.event_types?.join(', ')||'Any event'} · score ≥ ${r.min_score} · confidence ≥ ${r.min_confidence} · ${(r.channels||['feed']).join(', ')}`;const acts=document.createElement('div');acts.className='rule-actions';const edit=document.createElement('button');edit.className='button';edit.textContent='Edit';edit.addEventListener('click',()=>fillRule(r));const del=document.createElement('button');del.className='button';del.textContent='Delete';del.addEventListener('click',async()=>{if(!confirm(`Delete rule “${r.name}”? Existing alerts will remain.`))return;try{await api(`/api/rules/${encodeURIComponent(r.id)}`,{method:'DELETE'});state.rules=state.rules.filter(x=>x.id!==r.id);renderRules();}catch(e){toast(`Could not delete rule: ${e.message}`);}});acts.append(edit,del);card.append(h,p,acts);host.append(card);});}
  function fillRule(r){const f=$('#ruleForm');f.hidden=false;$('#ruleError').textContent='';f.elements.id.value=r?.id||'';f.elements.name.value=r?.name||'';f.elements.targetKind.value=r?.target?.kind||'';f.elements.targetValue.value=r?.target?.value||'';f.elements.eventTypes.value=(r?.event_types||[]).join(', ');f.elements.minScore.value=r?.min_score??0;f.elements.minConfidence.value=r?.min_confidence??0;f.elements.slack.checked=(r?.channels||[]).includes('slack');f.elements.enabled.checked=r?.enabled??true;$('#slackLabel').textContent=state.slack?'Slack (configured)':'Slack (not configured)';f.elements.name.focus();}
  $('#ruleForm').addEventListener('submit',async ev=>{ev.preventDefault();const f=ev.currentTarget,id=f.elements.id.value;const body={name:f.elements.name.value,target:f.elements.targetKind.value?{kind:f.elements.targetKind.value,value:f.elements.targetValue.value}:null,event_types:f.elements.eventTypes.value.split(',').map(x=>x.trim()).filter(Boolean),min_score:Number(f.elements.minScore.value),min_confidence:Number(f.elements.minConfidence.value),channels:['feed',...(f.elements.slack.checked?['slack']:[])],enabled:f.elements.enabled.checked};try{const r=await api(id?`/api/rules/${encodeURIComponent(id)}`:'/api/rules',{method:id?'PUT':'POST',body:JSON.stringify(body)});if(id)state.rules=state.rules.map(x=>x.id===id?r:x);else state.rules.push(r);renderRules();f.hidden=true;}catch(e){$('#ruleError').textContent=e.message;}});
  $('#rulesToggle').addEventListener('click',()=>panel.hidden?openRules():(panel.hidden=true,document.body.classList.remove('rules-open')));$('#closeRules').addEventListener('click',()=>{panel.hidden=true;document.body.classList.remove('rules-open');});$('#addRule').addEventListener('click',()=>fillRule());$('#cancelRule').addEventListener('click',()=>{$('#ruleForm').hidden=true;});$('#loadMore').addEventListener('click',loadOlder);document.querySelectorAll('[data-filter]').forEach(b=>b.addEventListener('click',()=>{state.filter=b.dataset.filter;document.querySelectorAll('[data-filter]').forEach(x=>x.classList.toggle('active',x===b));state.cursor=null;reconcile();}));
  $('#sync').addEventListener('click',async()=>{const b=$('#sync');b.disabled=true;b.querySelector('span').textContent='Syncing…';try{const r=await api('/api/sync',{method:'POST'});toast(`Sync complete · ${r.fetched} fetched · ${r.processed} processed · ${r.new_alerts} new`);await reconcile();await loadStatus();}catch(e){toast(`Sync failed: ${e.message}`);}finally{b.disabled=false;b.querySelector('span').textContent='Sync now';}});
  function stream(){const es=new EventSource('/api/stream');state.stream=es;es.addEventListener('open',()=>{ $('#connection').classList.add('connected');reconcile();loadStatus();});es.addEventListener('alert',ev=>{try{const a=JSON.parse(ev.data);if(!a||typeof a.id!=='string')return;putAlert(a,true);renderList();if(state.selected===a.id)selectAlert(a.id);}catch{ $('#feedNotice').textContent='A live update could not be read; reconciling feed.';reconcile();}});es.addEventListener('error',()=>{ $('#connection').classList.remove('connected');$('#connection').classList.add('failed');$('#connection').lastChild.textContent=' Reconnecting';reconcile();});}
  async function init(){await Promise.all([loadStatus(),reconcile()]);stream();state.timer=setInterval(()=>{if(!document.hidden)reconcile();},30000);document.addEventListener('visibilitychange',()=>{if(!document.hidden)reconcile();});}
  init();
})();
