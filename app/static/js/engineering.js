import {api,connectState,logFrontend} from './common.js?v=world-media1';
import {
  ENGINEERING_AXES,
  acceptZoomFovDraft,
  buildEncoderSourceConfig,
  buildSourceUpdate,
  createZoomFovDrafts,
  setZoomFovDraft,
  sourceChoicesFor,
  supportsPrototypePolicy,
  validateEngineeringState,
  zoomFovDraftValue,
} from './engineering_contract.js?v=world-media1';
import {runOperationFeedback} from './operation_feedback.js?v=world-media1';
import {buildDemoPreflight} from './demo_preflight.js?v=world-media1';
import {effectiveProvisionalGraphics} from './development_presentation.js?v=world-media1';

window.__kairixEngineeringInitialized=true;
const byId=id=>document.getElementById(id);
const axes=ENGINEERING_AXES;
const dialog=byId('engineeringDialog');
let state=null,applying=false,axesKey='',connectionMode='connecting';
const zoomFovDrafts=createZoomFovDrafts();
const setUiStatus=(label,detail='')=>window.__kairixEngineeringBoot?.(label,detail);
let groundOffsetPending=null;
let picoProcessingDirty=false;
let remoteBrowserMetrics=[];
let stabilityStatus=null;
let runtimeProfile=null;
let hdmiState=null,hdmiControlsDirty=false;
let networkState=null;
let nativeState=null;
let runtimeRefreshPending=false,hdmiRefreshPending=false,nativeRefreshPending=false;

if(dialog&&byId('dialogCancel'))byId('dialogCancel').onclick=()=>dialog.close('cancel');
function showDialog({title,message='',value=null,accept='OK'}){if(!dialog)return Promise.resolve({accepted:false});byId('dialogTitle').textContent=title;byId('dialogMessage').textContent=message;byId('dialogInput').hidden=value===null;byId('dialogInput').value=value??'';byId('dialogAccept').textContent=accept;return new Promise(resolve=>{dialog.addEventListener('close',()=>resolve(dialog.returnValue==='accept'?{accepted:true,value:byId('dialogInput').value.trim()}:{accepted:false}),{once:true});dialog.showModal();if(value!==null){byId('dialogInput').focus();byId('dialogInput').select();}});}
function format(value,digits=2){return Number.isFinite(+value)?(+value).toFixed(digits):'—';}
function cleanNumber(value,digits=9){if(!Number.isFinite(Number(value)))return value;const factor=10**digits;return Math.round(Number(value)*factor)/factor;}
function cleanStepLabel(step){const n=Number(step);return `${n>0?'+':''}${String(n)}`;}
function parseDecimal(value){const number=Number(String(value).trim().replace(',','.'));return Number.isFinite(number)?number:null;}
function formatSignedCount(value){if(!Number.isFinite(+value))return'—';const count=Math.trunc(+value);return`${count>=0?'+':''}${count} counts`;}
function escapeHtml(value){return String(value).replace(/[&<>"']/g,char=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]));}
function setError(message=''){byId('profileError').textContent=message;}
async function safe(action){try{setError();return await action();}catch(error){setError(String(error));logFrontend('engineering','tracking_ui_error',{error:String(error)});return null;}}

function renderProfiles(){const select=byId('profileSelect'),active=state.profiles.active_id;select.disabled=false;byId('profileName').disabled=false;for(const id of ['newProfile','duplicateProfile','renameProfile'])byId(id).disabled=false;if(select!==document.activeElement){select.replaceChildren(...state.profiles.items.map(meta=>{const option=document.createElement('option');option.value=meta.id;option.textContent=meta.name;option.selected=meta.id===active;return option;}));}if(byId('profileName')!==document.activeElement)byId('profileName').value=state.profiles.active.name;byId('deleteProfile').disabled=state.profiles.items.length<=1;}
function sourceHelp(source){return({pico_uart:'RP2040 Pico PIO counts Pan/Tilt/Zoom; sends cumulative snapshots at 500 Hz over 1 Mbit/s UART. Re-reference after Pico resets.',linux_rotary:'Uses the Raspberry Pi kernel encoder driver at full ×4 resolution.',quadrature_gpio:'Reads every encoder edge directly in RealLines. Useful for testing and diagnostics.',simulator:'Software movement for setup and testing; no tracking hardware is used.',disabled:'This axis is off.'})[source]||'';}
function axisMarkup(axis,config){
  const isAngle=axis==='pan'||axis==='tilt';
  const gpioEncoder=config.source==='quadrature_gpio';
  const rotaryEncoder=config.source==='linux_rotary';
  const picoEncoder=config.source==='pico_uart';
  const encoder=gpioEncoder||rotaryEncoder||picoEncoder;
  const zoomPosition=axis==='zoom'&&(gpioEncoder||picoEncoder);
  const sc=config.source_config||{};
  const prototypeMode=supportsPrototypePolicy(axis,config.source)&&sc.integrity_policy==='prototype';
  const mapping=config.mapping;
  const zoomFov=state?.zoom_fov||{};
  const wideFov=zoomFovDraftValue(zoomFovDrafts,'wide',zoomFov.wide?.fov??zoomFov.saved_wide_fov??state?.profiles?.active?.camera?.fov??60);
  const tightFov=zoomFovDraftValue(zoomFovDrafts,'tight',zoomFov.tight?.fov??zoomFov.saved_tight_fov??10);
  const degreesPerCount=360/(Number(mapping.ppr)*Number(mapping.quadrature_multiplier)*Number(mapping.encoder_revs_per_camera_rev));
  const sourceOptions=sourceChoicesFor(axis).map(choice=>`<option value="${choice.value}"${config.source===choice.value?' selected':''}${choice.enabled?'':' disabled'}>${choice.label}</option>`).join('');
  const gpioDraft=`<details class="technical-details"${gpioEncoder?'':' hidden'}><summary>Advanced GPIO settings</summary><div class="gpio-draft">
    <label>${zoomPosition?'GPIO device':'gpiochip device'}<input data-source-config="chip" placeholder="/dev/gpiochip0" value="${escapeHtml(sc.chip||'')}"></label>
    <label>${zoomPosition?'A':'Line A offset'}<input data-source-config="line_a" type="number" min="0" step="1" value="${sc.line_a??''}"></label>
    <label>${zoomPosition?'B':'Line B offset'}<input data-source-config="line_b" type="number" min="0" step="1" value="${sc.line_b??''}"></label>
    <label>Bias<select data-source-config="bias">${[['as_is','As-is'],['pull_up','Pull-up'],['pull_down','Pull-down']].map(([value,label])=>`<option value="${value}"${(sc.bias||'as_is')===value?' selected':''}>${label}</option>`).join('')}</select></label>
    <div class="row"><button data-apply-gpio type="button">Apply GPIO settings</button><strong data-gpio-save-state class="status-ok">SAVED</strong></div>
    <label class="tool-check"><input data-integrity-policy type="checkbox"${prototypeMode?' checked':''}> Prototype wiring mode — keep tracking through encoder warnings</label>
    <p class="small">Keep tracking through encoder signal warnings. Development only. Changing this mode restarts the worker and requires a fresh position reference.</p>
    ${prototypeMode?'<strong class="status-warn">PROTOTYPE TOLERANCE ON</strong><p class="form-error">Development only. Position may become inaccurate. Disable this before final calibration or production use.</p>':''}
  </div></details>`;
  const referenceControls=zoomPosition
    ? `<div class="reference-guidance" data-runtime="reference-guidance"></div><div class="row"><button data-reference="zero" type="button">Set current position as 0</button><button data-reference="clear" type="button">Clear position reference</button></div>`
    : `<div class="reference-guidance" data-runtime="reference-guidance"></div><div class="row"><button data-reference="set" type="button">Set current angle…</button><button data-reference="zero" type="button" title="This tells RealLines that the camera is currently at 0° on this axis.">Set this position as 0°</button><button data-reference="clear" type="button">Clear position reference</button></div>`;
  const encoderDiagnostics=`<div class="form-error encoder-alert" data-runtime="encoder-alert"></div><details class="technical-details"><summary>Advanced encoder diagnostics</summary><div class="small" data-runtime="encoder-diagnostics"></div></details>`;
  const angularConfig=isAngle?`${encoder?referenceControls:''}<details class="technical-details"><summary>Advanced encoder configuration</summary><div class="axis-config">
    <label>Direction<select data-mapping="direction"><option value="1"${mapping.direction===1?' selected':''}>Normal</option><option value="-1"${mapping.direction===-1?' selected':''}>Reversed</option></select></label>
    <label>Angle offset / live trim (°)<input data-mapping="offset" type="number" step="0.01" value="${cleanNumber(mapping.offset,6)}"></label>
    <div class="row compact-actions">${[-1,-.1,-.01,.01,.1,1].map(step=>`<button data-mapping-step="offset" data-step="${step}" type="button">${cleanStepLabel(step)}°</button>`).join('')}</div>
    <div class="encoder-config"${encoder?'':' hidden'}>
      <label>Encoder pulses per revolution (PPR)<input data-mapping="ppr" type="number" min="1" step="1" value="${mapping.ppr}"></label>
      <div class="small">For the RealLines 600 PPR encoders, enter 600.</div>
      <label>Encoder resolution<select data-mapping="quadrature_multiplier"${rotaryEncoder||picoEncoder?' disabled':''}>${[1,2,4].map(value=>`<option value="${value}"${mapping.quadrature_multiplier===value?' selected':''}>×${value}${value===4?' — Full resolution':''}</option>`).join('')}</select></label>
      <label>Gear ratio — encoder turns per full camera turn<input data-mapping="encoder_revs_per_camera_rev" type="number" min="0.0001" step="0.01" value="${cleanNumber(mapping.encoder_revs_per_camera_rev,9)}"></label>
      <div class="row compact-actions">${[-.1,-.01,-.001,.001,.01,.1].map(step=>`<button data-mapping-step="encoder_revs_per_camera_rev" data-step="${step}" type="button">${cleanStepLabel(step)}</button>`).join('')}</div>
      <div class="small">Example: 10 means the encoder turns 10 times while the camera turns 360°.</div>
      <div class="small">Tracking resolution: <strong>${format(degreesPerCount,6)}° per encoder count</strong></div>
      ${gpioDraft}
      <div class="small"${rotaryEncoder?'':' hidden'}>Expected wiring: A GPIO${sc.pin_a??'—'} · B GPIO${sc.pin_b??'—'}. Requires the Raspberry Pi encoder device-tree overlay and exclusive ownership of these pins. Reboot after enabling it.</div>

    </div>
  </div></details>${encoder?encoderDiagnostics:''}`:'';
  const zoomConfig=zoomPosition?`<div class="axis-config zoom-position-config">
    ${referenceControls}
    <section class="zoom-fov-development"><h4>Live FOV endpoints</h4>
      <div class="kv"><div>Current relative count</div><div data-runtime="zoom-fov-count">—</div><div>Current live FOV</div><div data-runtime="zoom-live-fov">—</div><div>FOV source</div><div data-runtime="zoom-fov-source">Manual / Profile</div><div>Wide captured</div><div data-runtime="zoom-wide-point">—</div><div>Tight captured</div><div data-runtime="zoom-tight-point">—</div><div>Curve correction</div><div data-runtime="zoom-curve">0.000</div></div>
      <label>Wide FOV — temporary test value (°)<input data-zoom-fov-input="wide" type="text" inputmode="decimal" autocomplete="off" value="${wideFov}"></label>
      <div class="row compact-actions">${[-1,-.1,.1,1].map(step=>`<button data-zoom-fov-step="wide" data-step="${step}" type="button"${zoomFov.wide?'':' disabled'}>${step>0?'+':''}${step.toFixed(1)}</button>`).join('')}</div>
      <div class="row"><button data-zoom-fov-save="wide" type="button">Save Wide FOV</button><button data-zoom-fov-capture="wide" type="button">Capture position as WIDE</button></div>
      <label>Tight FOV — temporary test value, not measured lens truth (°)<input data-zoom-fov-input="tight" type="text" inputmode="decimal" autocomplete="off" value="${tightFov}"></label>
      <div class="row compact-actions">${[-1,-.1,.1,1].map(step=>`<button data-zoom-fov-step="tight" data-step="${step}" type="button"${zoomFov.tight?'':' disabled'}>${step>0?'+':''}${step.toFixed(1)}</button>`).join('')}</div>
      <div class="row"><button data-zoom-fov-save="tight" type="button">Save Tight FOV</button><button data-zoom-fov-capture="tight" type="button">Capture position as TIGHT</button></div>
      <p class="small">Saved FOV values persist per setup profile. Encoder counts remain session-only: reference Zoom and capture both physical endpoints again after restarting.</p>
      <strong data-runtime="zoom-fov-status" class="status-warn">NOT CALIBRATED</strong>
    </section>
    <details class="technical-details"><summary>Advanced Zoom encoder configuration</summary><div class="axis-config">
    <label>Direction<select data-mapping="direction"><option value="1"${mapping.direction===1?' selected':''}>Normal</option><option value="-1"${mapping.direction===-1?' selected':''}>Reversed</option></select></label>
    <label>Encoder pulses per revolution (PPR)<input type="number" value="${mapping.ppr}" disabled></label>
    <div class="property-stat"><span>Encoder resolution</span><strong>×4 — Full resolution</strong></div>
    ${gpioDraft}
    </div></details>${encoderDiagnostics}
  </div>`:'';
  return `<article class="axis-card" data-axis="${axis}">
    <div class="axis-heading"><h3>${axis.toUpperCase()}</h3><span class="axis-health" data-runtime="health"></span></div>
    <label>Tracking source<select data-config="source">${sourceOptions}</select></label>
    <div class="small">${sourceHelp(config.source)}</div>
    <div class="axis-readout"><span>${zoomPosition?'Encoder count':'Encoder count'} <strong data-runtime="raw">—</strong></span><span>${zoomPosition?'Relative lens position':axis==='zoom'?'Simulator value':'Camera angle'} <strong data-runtime="value">—</strong></span><span>Last update <strong data-runtime="age">—</strong></span></div>
    ${angularConfig}${zoomConfig}
    <div class="form-error" data-runtime="error"></div>
  </article>`;
}

function setAxisError(card,message=''){
  card.querySelector('[data-runtime="error"]').textContent=message;
}

async function applyGpioDraft(axis,card){
  const saveState=card.querySelector('[data-gpio-save-state]');
  const draft=Object.fromEntries([...card.querySelectorAll('[data-source-config]')].map(input=>[input.dataset.sourceConfig,input.value]));
  try {
    const values=buildEncoderSourceConfig(draft);
    setAxisError(card);
    saveState.textContent='APPLYING';
    saveState.className='status-warn';
    const result=await api(`/api/profiles/${state.profiles.active_id}/axes/${axis}`,{
      method:'PATCH',
      body:JSON.stringify({values}),
    });
    state.profiles.active.axes[axis]=result;
    axesKey='';
    renderAxes();
  } catch(error) {
    const message=String(error);
    setAxisError(card,message);
    saveState.textContent='UNSAVED';
    saveState.className='status-bad';
    logFrontend('engineering','gpio_config_error',{axis,error:message});
  }
}

function bindAxisCards(){
  byId('trackingAxes').querySelectorAll('.axis-card').forEach(card=>{
    const axis=card.dataset.axis;
    card.querySelector('[data-config="source"]').addEventListener('change',event=>{
      updateAxis(axis,buildSourceUpdate(event.target.value));
    });

    card.querySelectorAll('[data-mapping]').forEach(input=>{
      const commit=()=>{
        const value=Number(input.value);
        if(Number.isFinite(value))updateAxis(axis,{mapping:{[input.dataset.mapping]:value}});
      };
      input.addEventListener('change',commit);
      input.addEventListener('keydown',event=>{
        if(event.key==='Enter'){
          event.preventDefault();
          input.blur();
        }
      });
    });
    card.querySelectorAll('[data-mapping-step]').forEach(button=>button.onclick=async()=>{
      const key=button.dataset.mappingStep,current=Number(state.profiles.active.axes[axis].mapping[key]);
      await updateAxis(axis,{mapping:{[key]:cleanNumber(current+Number(button.dataset.step),9)}});
    });

    const saveState=card.querySelector('[data-gpio-save-state]');
    card.querySelectorAll('[data-source-config]').forEach(input=>input.addEventListener('input',()=>{
      saveState.textContent='UNSAVED';
      saveState.className='status-warn';
      setAxisError(card);
    }));
    card.querySelector('[data-apply-gpio]')?.addEventListener('click',()=>applyGpioDraft(axis,card));
    card.querySelector('[data-integrity-policy]')?.addEventListener('change',async event=>{
      const enabled=event.target.checked;
      const answer=await showDialog({title:`${enabled?'Enable':'Disable'} prototype wiring mode?`,message:'This restarts the Direct GPIO worker and requires a fresh position reference.',accept:enabled?'Enable prototype mode':'Use strict mode'});
      if(!answer.accepted){event.target.checked=!enabled;return;}
      updateAxis(axis,{source_config:{integrity_policy:enabled?'prototype':'strict'}});
    });

    card.querySelectorAll('[data-reference]').forEach(button=>{
      button.onclick=async()=>{
        const action=button.dataset.reference;
        if(action==='clear'){
          return safe(()=>api(`/api/tracking/${axis}/reference`,{method:'DELETE'}));
        }
        let angle=0;
        if(action==='set'){
          const axisName=axis[0].toUpperCase()+axis.slice(1);
          const answer=await showDialog({title:`Set current ${axisName} angle`,message:`Enter the real camera ${axisName} angle at its current physical position.`,value:'0',accept:'Set camera position'});
          if(!answer.accepted)return;
          angle=Number(answer.value);
          if(!Number.isFinite(angle))return setError('Reference angle must be numeric');
        }
        return safe(()=>api(`/api/tracking/${axis}/reference`,{
          method:'POST',
          body:JSON.stringify({angle}),
        }));
      };
    });
    card.querySelectorAll('[data-zoom-fov-input]').forEach(input=>{
      input.addEventListener('input',()=>setZoomFovDraft(zoomFovDrafts,input.dataset.zoomFovInput,input.value));
      input.addEventListener('keydown',event=>{if(event.key==='Enter'){event.preventDefault();card.querySelector(`[data-zoom-fov-save="${input.dataset.zoomFovInput}"]`)?.click();input.blur();}});
    });
    card.querySelectorAll('[data-zoom-fov-save]').forEach(button=>button.onclick=async()=>{
      const point=button.dataset.zoomFovSave;
      const input=card.querySelector(`[data-zoom-fov-input="${point}"]`),fov=parseDecimal(input.value);
      if(fov===null||fov<5||fov>160){setAxisError(card,'Enter a valid horizontal FOV between 5° and 160°');return;}
      const result=await safe(()=>api(`/api/tracking/zoom/lens-fov/${point}`,{method:'PATCH',body:JSON.stringify({fov})}));
      if(result){state.zoom_fov=result;acceptZoomFovDraft(zoomFovDrafts,point,fov);axesKey='';renderAxes();setAxisError(card,'SAVED FOV — physical position was not changed');}
    });
    card.querySelectorAll('[data-zoom-fov-capture]').forEach(button=>button.onclick=async()=>{
      const point=button.dataset.zoomFovCapture;
      const input=card.querySelector(`[data-zoom-fov-input="${point}"]`),fov=parseDecimal(input.value);
      if(fov===null||fov<=0||fov>=180){setAxisError(card,'Zoom FOV must be a number between 0 and 180°');return;}
      const result=await safe(()=>api(`/api/tracking/zoom/fov-points/${point}`,{method:'POST',body:JSON.stringify({fov})}));
      if(result){state.zoom_fov=result;acceptZoomFovDraft(zoomFovDrafts,point,result[point].fov);axesKey='';renderAxes();}
    });
    card.querySelectorAll('[data-zoom-fov-step]').forEach(button=>button.onclick=async()=>{
      const point=button.dataset.zoomFovStep,input=card.querySelector(`[data-zoom-fov-input="${point}"]`),current=parseDecimal(input.value);
      if(current===null){setAxisError(card,'Enter a valid Zoom FOV before nudging');return;}
      const fov=cleanNumber(current+Number(button.dataset.step),4);
      const result=await safe(()=>api(`/api/tracking/zoom/fov-points/${point}`,{method:'PATCH',body:JSON.stringify({fov})}));
      if(result){state.zoom_fov=result;acceptZoomFovDraft(zoomFovDrafts,point,result[point].fov);axesKey='';renderAxes();}
    });
  });
}

async function updateAxis(axis,values){
  const card=byId('trackingAxes').querySelector(`[data-axis="${axis}"]`);
  const result=await safe(()=>api(`/api/profiles/${state.profiles.active_id}/axes/${axis}`,{
    method:'PATCH',
    body:JSON.stringify({values}),
  }));
  if(result){
    state.profiles.active.axes[axis]=result;
    axesKey='';
    renderAxes();
  }else if(card){
    setAxisError(card,byId('profileError').textContent);
  }
}
function renderEncoderDiagnostics(axis,card,runtime){
  const diagnostics=card.querySelector('[data-runtime="encoder-diagnostics"]');
  if(!diagnostics)return;
  const d=runtime.diagnostics||{},rotary=runtime.source==='linux_rotary',positionAxis=axis==='zoom';
  const edgeAge=d.last_event_age_ms??d.last_edge_age_ms,lastEdge=edgeAge===null||edgeAge===undefined?'—':`${format(edgeAge,1)} ms`;
  const referenceId=runtime.reference_id?escapeHtml(String(runtime.reference_id).slice(0,12)):'—';
  const sourceDetails=runtime.source==='pico_uart'
    ? `<div>Controller</div><div>Pico PIO UART</div><div>Session</div><div>${d.pico_session??'—'}</div><div>Packet sequence</div><div>${d.packet_seq??'—'}</div><div>Packet age</div><div>${format(d.packet_age_ms??0,1)} ms</div><div>Skipped UART packets (counts preserved)</div><div>${d.packet_gaps??0}</div><div>CRC errors</div><div>${d.crc_errors??0}</div>`
    : rotary
    ? `<div>Kernel driver</div><div>${escapeHtml(d.kernel_driver||'rotary-encoder')}</div><div>Resolution mode</div><div>×4 quarter-period</div><div>REL axis</div><div>${escapeHtml(d.rel_axis||'—')}</div><div>Device identity</div><div>${escapeHtml(d.device_identity||'—')}</div><div>Resolved device</div><div>${escapeHtml(d.resolved_event_device||'—')}</div><div>SYN_DROPPED</div><div>${d.evdev_dropped_events??0}</div>`
    : `<div>A state</div><div>${d.a_state??'—'}</div><div>B state</div><div>${d.b_state??'—'}</div><div>Requested GPIO event buffer</div><div>${d.kernel_event_buffer_size??'—'} (actual kernel capacity may be lower/capped)</div><div>Read batch size</div><div>${d.read_batch_size??'—'}</div><div>Confirmed global gaps</div><div>${d.confirmed_global_gaps??d.global_sequence_gaps??0}</div><div>Global-only gaps</div><div>${d.global_only_sequence_gaps??0}</div><div>Global out-of-order</div><div>${d.global_out_of_order_events??0}</div><div>Line sequence gaps</div><div>${d.line_sequence_gaps??0}</div><div>Line out-of-order</div><div>${d.line_out_of_order_events??0}</div><div>Illegal transitions</div><div>${d.illegal_transitions??0}</div>`;
  const positionDetails=positionAxis
    ? `<div>Relative lens position</div><div>${formatSignedCount(runtime.relative_count)}</div><div>Position reference</div><div>${runtime.referenced?'REFERENCED':'REFERENCE REQUIRED'}</div>`
    : `<div>Relative angle</div><div>${runtime.relative_angle===null||runtime.relative_angle===undefined?'—':`${format(runtime.relative_angle,3)}°`}</div><div>Mapped angle</div><div>${runtime.value===null?'—':`${format(runtime.value,3)}°`}</div><div>Reference</div><div>${runtime.referenced?'REFERENCED':'REFERENCE REQUIRED'}</div><div>Reference angle</div><div>${runtime.referenced?`${format(runtime.reference_angle,3)}°`:'—'}</div>`;
  const angularRate=positionAxis?'':`<div>Degrees/sec</div><div>${format(d.degrees_per_second??0,2)}°</div>`;
  diagnostics.className='kv encoder-diagnostics';
  diagnostics.innerHTML=`${sourceDetails}<div>Raw count</div><div>${runtime.raw_count??'—'}</div><div>Reference count</div><div>${runtime.reference_count??'—'}</div>${positionDetails}<div>Reference ID</div><div title="${escapeHtml(runtime.reference_id||'')}">${referenceId}</div><div>Direction value</div><div>${state.profiles.active.axes[axis].mapping.direction>0?'+1':'-1'}</div><div>Events/sec</div><div>${format(d.event_rate_hz??0,1)}</div><div>Peak events/sec</div><div>${format(d.peak_event_rate_hz??0,1)}</div><div>Total movement events</div><div>${d.events??0}</div><div>Counts/sec</div><div>${format(d.counts_per_second??0,1)}</div>${angularRate}<div>Integrity policy</div><div>${(runtime.integrity_policy||'strict').toUpperCase()}</div><div>Integrity warning events</div><div>${d.integrity_fault_events??d.integrity_loss_events??0}</div><div>Warnings tolerated since reference</div><div>${d.warnings_tolerated_since_reference??0}</div><div>Integrity</div><div>${runtime.integrity||d.integrity_status||'—'}</div><div>Calibration confidence</div><div>${runtime.calibration_confidence||'—'}</div><div>Last event age</div><div>${lastEdge}</div><div>Driver restarts</div><div>${d.restarts??0}</div><div>Driver status</div><div>${escapeHtml(runtime.status||'—')}</div><div>Last driver error</div><div>${escapeHtml(d.last_error||'—')}</div>`;
  const alert=card.querySelector('[data-runtime="encoder-alert"]');
  if(!alert)return;
  const globalOnly=Number(d.global_only_sequence_gaps||0)>0&&Number(d.line_sequence_gaps||0)===0;
  if(globalOnly)card.title=`Global-only event discontinuities detected (${d.global_only_sequence_gaps}). No per-line gaps were recorded: investigate wiring and kernel event order before assuming every discontinuity lost a quadrature count.`;
  const prototype=runtime.source==='quadrature_gpio'&&runtime.integrity_policy==='prototype';
  alert.textContent=runtime.health==='ERROR'
    ? `Encoder hardware error: ${runtime.status||'check the connection and driver.'}`
    : positionAxis&&d.integrity_lost&&!runtime.referenced
      ? 'Encoder data was lost. Set the lens position again.'
      : prototype&&runtime.integrity==='SUSPECT'
        ? 'Prototype wiring mode is enabled. Encoder warnings were detected. Position is still being tracked, but may not be accurate.'
        : positionAxis&&runtime.referenced&&runtime.integrity==='SUSPECT'
          ? 'Encoder warnings detected. Lens position is still being tracked, but may be inaccurate. Verify the lens position when practical.'
        : runtime.integrity==='SUSPECT'
          ? `${axis.toUpperCase()}: ${runtime.integrity_reason||'Possible encoder count loss'}. Tracking is still operating, but the absolute angle may be wrong. Verify and set the camera position again to restore confidence.`
          : prototype?'PROTOTYPE TOLERANCE ON — tracking continues through encoder warnings; verify position before final calibration.':'';
  if(globalOnly)alert.textContent+=` Kernel global-only discontinuities (${d.global_only_sequence_gaps}) were recorded without per-line sequence gaps; these are not proof of the same number of lost encoder counts.`;
}
function renderAxes(){
  const configKey=state.profiles.active_id+JSON.stringify(state.profiles.active.axes);
  if(configKey!==axesKey){axesKey=configKey;byId('trackingAxes').innerHTML=axes.map(axis=>axisMarkup(axis,state.profiles.active.axes[axis])).join('');bindAxisCards();}
  for(const axis of axes){
    const card=byId('trackingAxes').querySelector(`[data-axis="${axis}"]`),runtime=state.tracking.axes[axis];if(!card)continue;
    const health=card.querySelector('[data-runtime="health"]'),healthLabels={VALID:'READY',SUSPECT:'TRACKING — VERIFY POSITION',REFERENCE_REQUIRED:axis==='zoom'?'SET LENS POSITION':'SET CAMERA POSITION',DISABLED:'OFF',ERROR:'HARDWARE ERROR',STALE:'HARDWARE ERROR',NOT_CONFIGURED:'SETUP NEEDED'};health.textContent=healthLabels[runtime.health]||runtime.health.replaceAll('_',' ');health.className=`axis-health health-${runtime.health.toLowerCase().replaceAll('_','-')}`;
    card.querySelector('[data-runtime="raw"]').textContent=axis==='zoom'&&runtime.unit==='counts'?(runtime.raw_count??'—'):format(runtime.raw,3);
    card.querySelector('[data-runtime="value"]').textContent=axis==='zoom'&&runtime.unit==='counts'?formatSignedCount(runtime.relative_count):runtime.value===null?'—':`${format(runtime.value,3)} ${runtime.unit==='deg'?'°':''}`;
    card.querySelector('[data-runtime="age"]').textContent=runtime.age_seconds===null?'—':`${format(runtime.age_seconds*1000,0)} ms`;
    for(const button of card.querySelectorAll('[data-reference]'))button.disabled=button.dataset.reference==='clear'?!runtime.referenced:!runtime.driver_alive;
    const guidance=card.querySelector('[data-runtime="reference-guidance"]');
    if(guidance){
      guidance.className=`reference-guidance ${runtime.referenced?'reference-ready':'reference-required'}`;
      guidance.innerHTML=axis==='zoom'
        ? runtime.referenced?'<strong>POSITION SET</strong><span>Relative lens counts are available.</span>':'<strong>SET LENS POSITION</strong><span>Set the current lens position as zero before using relative counts.</span>'
        : runtime.referenced?'<strong>POSITION SET</strong><span>RealLines knows this camera angle.</span>':'<strong>SET CAMERA POSITION</strong><span>RealLines knows the encoder is moving but does not yet know the camera’s current angle.</span>';
    }
    renderEncoderDiagnostics(axis,card,runtime);
    if(axis==='zoom'&&['quadrature_gpio','pico_uart'].includes(runtime.source)){
      const zoomFov=state.zoom_fov||{};
      card.querySelector('[data-runtime="zoom-fov-count"]').textContent=formatSignedCount(runtime.relative_count);
      card.querySelector('[data-runtime="zoom-live-fov"]').textContent=`${format(state.camera.fov,2)}°`;
      card.querySelector('[data-runtime="zoom-fov-source"]').textContent=zoomFov.fov_source||'Manual / Profile';
      for(const point of ['wide','tight']){const saved=zoomFov[point],readout=card.querySelector(`[data-runtime="zoom-${point}-point"]`);readout.textContent=saved?`${formatSignedCount(saved.relative_count)} · ${format(saved.fov,2)}°`:'Not captured';}
      const status=card.querySelector('[data-runtime="zoom-fov-status"]');status.textContent=zoomFov.status||'NOT CALIBRATED';status.className=zoomFov.active?'status-ok':'status-warn';
      const curve=card.querySelector('[data-runtime="zoom-curve"]');if(curve)curve.textContent=format(zoomFov.curvature??0,4);
      for(const point of ['wide','tight']){
        const input=card.querySelector(`[data-zoom-fov-input="${point}"]`),server=zoomFov[point]?.fov??(point==='wide'?zoomFov.saved_wide_fov??state.profiles.active.camera.fov:zoomFov.saved_tight_fov??10),draft=zoomFovDrafts[point];
        if(!draft?.dirty&&input!==document.activeElement)input.value=zoomFovDraftValue(zoomFovDrafts,point,server);
      }
    }
    card.title=runtime.status||'';
  }
}
function renderPicoController(syncControls=true){
  const node=byId('picoControllerState');if(!node)return;
  const p=state.pico_controller||{},axes=p.enabled_axes||[];
  const rows={
    'Source':axes.length?axes.join(', ').toUpperCase():'Inactive (Direct GPIO and simulator still available)',
    'UART':p.device||'/dev/serial0',
    'Link':p.connected?'RECEIVING':p.port_open?'OPEN — WAITING':'NOT RECEIVING',
    'Last packet':p.last_packet_ms==null?'—':`${format(p.last_packet_ms,1)} ms`,
    'Count session':p.session_id??'—',
    'Packet sequence':p.sequence??'—',
    'Packets received':p.received_packets??0,
    'Firmware nominal transmission rate':p.firmware_nominal_rate_hz==null?'—':`${p.firmware_nominal_rate_hz} Hz (matched source definition)`,
    'Observed incoming packet rate':p.packet_rate_hz==null?'—':`${format(p.packet_rate_hz,1)} Hz`,
    'Observed incoming throughput':p.incoming_bytes_per_second==null?'—':`${p.incoming_bytes_per_second} byte/s`,
    'Pi processing mode':p.processing_mode==='every'?'Process Every Received Sample — EXPERIMENTAL':'Latest Snapshot — stable',
    'Pi target / measured processed rate':`${p.processing_target_hz??'—'} / ${p.processed_sample_rate_hz??'—'} Hz`,
    'Input-count filter':`${p.glitch_filter?.profile||'off'} · ${p.glitch_filter?.window_samples??1} samples`,
    'Raw Pan / Tilt / Zoom':`${p.counts?.pan??'—'} / ${p.counts?.tilt??'—'} / ${p.counts?.zoom??'—'}`,
    'Filtered Pan / Tilt / Zoom':`${p.filtered_counts?.pan??'—'} / ${p.filtered_counts?.tilt??'—'} / ${p.filtered_counts?.zoom??'—'}`,
    'Suppressed samples Pan / Tilt / Zoom':`${p.glitch_filter?.suppressed_impulses?.pan??0} / ${p.glitch_filter?.suppressed_impulses?.tilt??0} / ${p.glitch_filter?.suppressed_impulses?.zoom??0}`,
    'Nominal filter delay':`${format(p.glitch_filter?.nominal_delay_ms??0,3)} ms (${p.glitch_filter?.nominal_delay_samples??0} samples)`,
    'Samples consumed / discarded':`${p.samples_consumed??0} / ${p.samples_discarded??0}`,
    'Buffer occupancy / capacity':`${p.buffer_occupancy??0} / ${p.buffer_capacity??'—'}`,
    'Buffer overflows':p.buffer_overflows??0,
    'Stale processing snapshots rejected':p.stale_samples_rejected??0,
    'Oldest queued processing snapshot':`${format(p.queue_oldest_age_ms??0,2)} ms`,
    'Processing queue resets':p.buffer_clears??0,
    'Processing latency p95':p.processing_latency_ms_p95==null?'—':`${format(p.processing_latency_ms_p95,2)} ms`,
    'Processing sampling jitter p95':p.processing_jitter_ms_p95==null?'—':`${format(p.processing_jitter_ms_p95,2)} ms`,
    'Link silence invalidations':p.link_timeouts??0,
    'Missed UART packets (counts unaffected)':p.packet_gaps??0,
    'CRC errors':p.crc_errors??0,
    'Protocol version/type errors':p.protocol_errors??0,
    'Resynchronised bytes':p.resync_bytes??0,
    'Out-of-order':p.out_of_order_packets??0,
    'Controller restarts':p.restarts??0,
    'Button presses (1, 2, 3)':(p.button_presses||[0,0,0]).join(', '),
    'Firmware metadata flags':p.firmware_flags==null?'—':`0x${Number(p.firmware_flags).toString(16).padStart(4,'0')}`,
    'Firmware version':p.firmware_version||'—',
    'Boot watchdog flag':p.watchdog_reset==null?'—':p.watchdog_reset?'YES (boot metadata)':'NO',
    'Focus channel':p.focus_reserved?'Reserved / inactive':'—',
    'Physical encoder-fault detection':'Not supported by Pico firmware V1',
    'Firmware protocol':p.firmware_protocol??'—',
    'Controller uptime':p.uptime_ms==null?'—':`${format(p.uptime_ms/1000,1)} s`,
    'Error':p.last_error||'—',
  };
  node.replaceChildren(...Object.entries(rows).flatMap(([label,value])=>{
    const a=document.createElement('div'),b=document.createElement('div');
    a.textContent=label;b.textContent=String(value);return [a,b];
  }));
  const settings=p.processing_settings||{mode:'latest',latest_rate_hz:200,every_rate_hz:500,buffer_capacity:256};
  for(const id of ['picoProcessingMode','picoLatestRate','picoEveryRate','picoBufferCapacity','picoGlitchFilter','savePicoProcessing','resetPicoProcessing'])byId(id).disabled=false;
  if(syncControls&&!picoProcessingDirty){
    if(byId('picoProcessingMode')!==document.activeElement)byId('picoProcessingMode').value=settings.mode;
    if(byId('picoLatestRate')!==document.activeElement)byId('picoLatestRate').value=settings.latest_rate_hz;
    if(byId('picoEveryRate')!==document.activeElement)byId('picoEveryRate').value=settings.every_rate_hz;
    if(byId('picoBufferCapacity')!==document.activeElement)byId('picoBufferCapacity').value=settings.buffer_capacity;
    if(byId('picoGlitchFilter')!==document.activeElement)byId('picoGlitchFilter').value=settings.glitch_filter||'off';
  }
}
function renderSync(){const sync=state.sync,live=state.camera,render=state.render_camera,transport=state.transport||{},rows={'Acquisition target':`${state.pico_controller?.processing_target_hz??200} Hz`,'Measured history rate':sync.sample_rate_hz===null?'—':`${format(sync.sample_rate_hz,1)} Hz`,'Pose transport target':'50 Hz','WebSocket clients':transport.clients??state.clients,'Queued client messages':transport.queued_messages??0,'Coalesced obsolete poses':transport.coalesced_poses??0,'Critical queue overflows':transport.critical_overflows??0,'Configured delay':`${sync.graphics_delay_ms} ms`,'History depth':`${sync.history_duration_seconds} s`,'Stored samples':sync.sample_count,'Oldest sample age':sync.oldest_age_ms===null?'—':`${format(sync.oldest_age_ms,1)} ms`,'Newest sample age':sync.newest_age_ms===null?'—':`${format(sync.newest_age_ms,1)} ms`,'Requested render age':`${sync.requested_render_age_ms} ms`,'Interpolation':sync.interpolation,'Live Pan / Tilt':`${format(live.pan,3)}° / ${format(live.tilt,3)}°`,'Render Pan / Tilt':`${format(render.pan,3)}° / ${format(render.tilt,3)}°`,'Effective difference':sync.effective_difference_ms===null?'—':`${format(sync.effective_difference_ms,1)} ms`};byId('syncDiagnostics').replaceChildren(...Object.entries(rows).flatMap(([key,value])=>{const label=document.createElement('div'),content=document.createElement('div');label.textContent=key;content.textContent=value;return[label,content];}));}
function browserMetricRows(name,value){return[[`${name} current pose / frame rate`,`${format(value.incoming_pose_hz_5s,1)} / ${format(value.animation_frame_hz_5s,1)} Hz (5 s)`],[`${name} server/browser pose gap (5 s) p95 / max`,`${format(value.server_pose_gap_p95_ms_5s,2)} / ${format(value.server_pose_gap_max_ms_5s,2)} ms server · ${format(value.browser_pose_gap_max_ms_5s,2)} ms browser`],[`${name} server gaps >40 / >60 / >100 ms`,`${value.server_pose_gaps_over_40ms_5s??0} / ${value.server_pose_gaps_over_60ms_5s??0} / ${value.server_pose_gaps_over_100ms_5s??0} (5 s)`],[`${name} acquisition → publish p95 / max`,`${format(value.acquisition_to_publish_p95_ms_5s,2)} / ${format(value.acquisition_to_publish_max_ms_5s,2)} ms`],[`${name} browser delivery → frame p95 / max`,`${format(value.delivery_to_frame_p95_ms_5s,2)} / ${format(value.delivery_to_frame_max_ms_5s,2)} ms`],[`${name} acquisition → frame lower bound`,`${format(value.acquisition_to_frame_lower_bound_p95_ms_5s,2)} / ${format(value.acquisition_to_frame_lower_bound_max_ms_5s,2)} ms p95 / max · excludes network transit`],[`${name} 30 s pose / frame rate`,`${format(value.incoming_pose_hz_30s,1)} / ${format(value.animation_frame_hz_30s,1)} Hz`],[`${name} frame interval p50 / p95 / p99 / max`,`${format(value.frame_interval_p50_ms_5s,2)} / ${format(value.frame_interval_p95_ms_5s,2)} / ${format(value.frame_interval_p99_ms_5s,2)} / ${format(value.frame_interval_max_ms_5s,2)} ms`],[`${name} missed 50 Hz deadlines`,`${value.missed_frame_deadlines_5s??0} (5 s) / ${value.missed_frame_deadlines_30s??0} (30 s)`],[`${name} scene render p95 / p99 / max`,`${format(value.render_p95_ms_5s,2)} / ${format(value.render_p99_ms_5s,2)} / ${format(value.render_max_ms_5s,2)} ms`],[`${name} RAF callback wait p95 / max`,`${format(value.raf_callback_wait_p95_ms_5s,2)} / ${format(value.raf_callback_wait_max_ms_5s,2)} ms`],[`${name} held / missing / transport-stale frames`,`${value.held_poses??0} / ${value.missing_poses??0} / ${value.stale_poses??0}`],[`${name} invalid / duplicate pose messages`,`${value.invalid_tracking_frames??0} / ${value.duplicate_pose_messages??0}`],[`${name} browser / transport`,`${value.visibility_state||'—'} / ${value.transport_mode||'—'}`],[`${name} server output queue`,`${value.output_queue_queued??0} queued · ${value.output_queue_coalesced??0} coalesced · ${value.output_queue_overflows??0} overflows`],[`${name} canvas / DPR`,`${value.canvas_width}×${value.canvas_height} / ${format(value.device_pixel_ratio,2)}`]];}
function renderBrowserMetrics(){const root=byId('browserOutputMetrics');if(!root)return;const rows=[];for(const report of remoteBrowserMetrics){const name=`${report.page.toUpperCase()} · ${report.label||report.client_id.slice(0,8)} · ${format(report.age_ms,0)} ms old`;rows.push(...browserMetricRows(name,report.metrics||{}));}if(!rows.length){for(const page of ['gfx','preview','control']){let value=null;try{value=JSON.parse(localStorage.getItem(`kairix.browser_metrics.${page}`)||'null');}catch(_error){}if(value)rows.push(...browserMetricRows(`${page.toUpperCase()} · this browser`,value));}}if(!rows.length)rows.push(['Status','Open Preview or GFX to collect browser measurements. Add ?metrics_name=OBS to label a graphics client.']);root.replaceChildren(...rows.flatMap(([label,value])=>{const a=document.createElement('div'),b=document.createElement('div');a.textContent=label;b.textContent=value;return[a,b];}));}
async function refreshBrowserMetrics(){try{const result=await api('/api/browser-metrics');remoteBrowserMetrics=Array.isArray(result.clients)?result.clients:[];}catch(_error){remoteBrowserMetrics=[];}renderBrowserMetrics();}
function renderStability(){if(!stabilityStatus)return;const s=stabilityStatus.summary||{},raw=s.raw_movement_events||{},count=s.raw_count_excursion||{},mapped=s.mapped_angle_excursion_deg||{},camera=s.camera_angle_excursion_deg||{},render=s.render_angle_excursion_deg||{},rows={'Status':stabilityStatus.active?`Recording ${stabilityStatus.mode} · ${format(stabilityStatus.remaining_seconds,1)} s remaining`:`Stopped · ${stabilityStatus.stop_reason}`,'Recent history (RAM)':`${format(stabilityStatus.recent?.coverage_seconds,1)} / ${format(stabilityStatus.recent?.window_seconds,0)} s · ${stabilityStatus.recent?.event_count??0} events`,'Automatic trigger':stabilityStatus.automatic?(stabilityStatus.trigger_reason||'Triggered'):'No','RAM events':`${stabilityStatus.event_count} / ${stabilityStatus.capacity}`,'Capacity overwrites':stabilityStatus.dropped_by_capacity,'Stage samples':`Pico ${s.events_by_stage?.pico_packet??0} · acquisition ${s.events_by_stage?.acquisition??0} · publication ${s.events_by_stage?.publication??0} · scheduling ${s.events_by_stage?.scheduling_gap??0}`,'Pan movement events / count excursion':`${raw.pan??0} / ${count.pan??'—'}`,'Tilt movement events / count excursion':`${raw.tilt??0} / ${count.tilt??'—'}`,'Zoom movement events / count excursion':`${raw.zoom??0} / ${count.zoom??'—'}`,'Pan mapped / camera / render excursion':`${mapped.pan??'—'}° / ${camera.pan??'—'}° / ${render.pan??'—'}°`,'Tilt mapped / camera / render excursion':`${mapped.tilt??'—'}° / ${camera.tilt??'—'}° / ${render.tilt??'—'}°`};byId('stabilitySummary').replaceChildren(...Object.entries(rows).flatMap(([label,value])=>{const a=document.createElement('div'),b=document.createElement('div');a.textContent=label;b.textContent=value;return[a,b];}));byId('startStability').disabled=stabilityStatus.active;byId('stopStability').disabled=!stabilityStatus.active;byId('stabilityMode').disabled=stabilityStatus.active;byId('stabilityDuration').disabled=stabilityStatus.active;byId('stabilityFeedback').textContent=stabilityStatus.active?'Recording':'Ready';byId('stabilityFeedback').className=stabilityStatus.active?'status-warn':'status-ok';}
async function refreshStability(){try{stabilityStatus=await api('/api/tracking-stability');byId('stabilityError').textContent='';renderStability();}catch(error){byId('stabilityError').textContent=`Tracking stability status unavailable: ${error}`;}}
function renderRuntimeProfile(){if(!runtimeProfile)return;const rows=[];for(const [name,value] of Object.entries(runtimeProfile.timings_ms||{}))rows.push([name.replaceAll('_',' '),`${format(value.wall?.mean,3)} ms mean · ${format(value.wall?.p95,3)} p95 · ${format(value.wall?.p99,3)} p99 · ${format(value.wall?.max,3)} max · ${format(value.process_cpu?.mean,3)} ms CPU`]);for(const [name,value] of Object.entries(runtimeProfile.gauges||{}))rows.push([name.replaceAll('_',' '),`${format(value.mean,3)} mean · ${format(value.p95,3)} p95 · ${format(value.p99,3)} p99 · ${format(value.max,3)} max`]);for(const [name,value] of Object.entries(runtimeProfile.loops||{}))rows.push([`${name} loop`,`${format(value.actual_hz,2)} / ${format(value.target_hz,2)} Hz · ${value.missed_deadlines_since_start??0} missed deadlines`]);rows.push(['Process CPU since start',`${format(runtimeProfile.process_cpu_percent_since_start,1)}%`]);const gc=runtimeProfile.garbage_collection||{};rows.push(['Garbage collection',`${gc.collections_since_monitor_start??0} collections · ${gc.uncollectable_since_monitor_start??0} uncollectable`]);const pico=runtimeProfile.pico||{};rows.push(['Pico queue / processing latency',`${format(pico.queue_oldest_age_ms,3)} ms / ${format(pico.processing_latency_ms_p95,3)} ms p95`]);const power=runtimeProfile.power||{};rows.push(['Pi power flags',power.available?`${power.raw} · undervoltage now ${power.under_voltage_now?'YES':'no'} · since boot ${power.under_voltage_since_boot?'YES':'no'} · throttled now ${power.throttled_now?'YES':'no'} · since boot ${power.throttled_since_boot?'YES':'no'}`:(power.error||'Unavailable')]);byId('runtimeProfile').replaceChildren(...rows.flatMap(([label,value])=>{const a=document.createElement('div'),b=document.createElement('div');a.textContent=label;b.textContent=value;return[a,b];}));}
async function refreshRuntimeProfile(){if(runtimeRefreshPending)return;runtimeRefreshPending=true;try{runtimeProfile=await api('/api/performance');renderRuntimeProfile();}catch(_error){runtimeProfile=null;}finally{runtimeRefreshPending=false;}}
function renderHdmi(){if(!hdmiState)return;const connector=byId('hdmiConnector'),mode=byId('hdmiMode'),selected=hdmiState.connectors?.find(item=>item.name===(hdmiControlsDirty?connector.value:hdmiState.config.connector));if(!hdmiControlsDirty){connector.replaceChildren(...(hdmiState.connectors||[]).map(item=>new Option(`${item.name} — ${item.connected?'connected':'disconnected'}`,item.name,item.name===hdmiState.config.connector,item.name===hdmiState.config.connector)));const modes=selected?.modes||[];mode.replaceChildren(...modes.map(value=>new Option(value,value,value===hdmiState.config.mode,value===hdmiState.config.mode)));}connector.disabled=false;mode.disabled=false;byId('saveHdmi').disabled=false;byId('resetHdmi').disabled=false;document.querySelectorAll('[data-hdmi-action]').forEach(button=>button.disabled=!hdmiState.helper_available);const rows={'Installed':hdmiState.installed?'Yes':'No','Output state':(hdmiState.operational_state||'unknown').replaceAll('_',' '),'Enabled at boot':hdmiState.enabled?'Yes':'No','Process':hdmiState.active?`Running · ${hdmiState.state}`:`Stopped · ${hdmiState.state}`,'Launcher detail':hdmiState.runtime_status?.detail||'—','Action required':(hdmiState.issues||[]).join(' · ')||'None','Selected connector':hdmiState.config.connector,'Display connected':hdmiState.selected_connected?'Yes':'No','Requested mode':hdmiState.config.mode,'Mode DRM-verified':hdmiState.selected_mode_verified?'Yes':'No','Actual operating mode':hdmiState.actual_mode||'Not confirmed','Graphics browser connected':hdmiState.application_connected?'Yes':'No','Current rendered FPS':hdmiState.displayed_fps==null?'—':`${format(hdmiState.displayed_fps,2)} Hz`,'Frame interval p95':hdmiState.frame_interval_p95_ms==null?'—':`${format(hdmiState.frame_interval_p95_ms,2)} ms`,'Missed 50 Hz deadlines (5 s)':hdmiState.missed_frame_deadlines_5s??'—','Privileged helper':hdmiState.helper_available?'Available':'Not installed'};byId('hdmiStatus').replaceChildren(...Object.entries(rows).flatMap(([label,value])=>{const a=document.createElement('div'),b=document.createElement('div');a.textContent=label;b.textContent=value;return[a,b];}));const healthy=hdmiState.operational_state==='rendering';byId('hdmiFeedback').textContent=healthy?'Rendering':hdmiState.operational_state||'Ready';byId('hdmiFeedback').className=healthy?'status-ok':hdmiState.active?'status-warn':'';}
async function refreshHdmi(){if(hdmiRefreshPending)return;hdmiRefreshPending=true;try{hdmiState=await api('/api/hdmi-output');byId('hdmiError').textContent='';renderHdmi();renderDemoPreflight();byId('refreshHdmi').disabled=false;}catch(error){byId('hdmiError').textContent=`HDMI status unavailable: ${error}`;}finally{hdmiRefreshPending=false;}}
async function hdmiOperation(path,options={method:'POST'}){const controls=[byId('refreshHdmi'),byId('saveHdmi'),byId('resetHdmi'),...document.querySelectorAll('[data-hdmi-action]')],outcome=await runOperationFeedback({controls,statusNode:byId('hdmiFeedback'),errorNode:byId('hdmiError'),operation:()=>api(path,options)});if(outcome.ok){hdmiState=outcome.result;hdmiControlsDirty=false;renderHdmi();byId('refreshHdmi').disabled=false;}return outcome;}
function renderNative(){if(!nativeState)return;document.querySelectorAll('[data-native-action]').forEach(button=>button.disabled=!nativeState.helper_available);const timing=nativeState.diagnostics||{},rows={'Installed':nativeState.installed?'Yes':'No','Process':nativeState.active?`Running · ${nativeState.state}`:`Stopped · ${nativeState.state}`,'Enabled at boot':nativeState.enabled?'Yes':'No','Last result':nativeState.result||'—','Browser HDMI active':nativeState.browser_hdmi_active?'Yes':'No','Exclusive DRM ownership':nativeState.exclusive?'Yes':'NO — STOP BOTH','Measured display mode':timing.display_mode||'Not measured','Frames in report':timing.frames??'—','Frame interval p95':timing.frame_interval_ms?.p95==null?'—':`${format(timing.frame_interval_ms.p95,2)} ms`,'Frame interval p99':timing.frame_interval_ms?.p99==null?'—':`${format(timing.frame_interval_ms.p99,2)} ms`,'Pose age p95':timing.pose_age_after_present_call_ms?.p95==null?'—':`${format(timing.pose_age_after_present_call_ms.p95,2)} ms`,'Missed deadlines':timing.missed_deadlines??'—','Repeated pose frames':timing.repeated_pose_frames??'—','Timing limitation':timing.presentation_measurement_limit||'No native report yet'};byId('nativeStatus').replaceChildren(...Object.entries(rows).flatMap(([label,value])=>{const a=document.createElement('div'),b=document.createElement('div');a.textContent=label;b.textContent=value;return[a,b];}));byId('nativeFeedback').textContent=nativeState.active?'Running':'Stopped';byId('nativeFeedback').className=nativeState.active?'status-warn':'';}
async function refreshNative(){if(nativeRefreshPending)return;nativeRefreshPending=true;try{nativeState=await api('/api/native-output');byId('nativeError').textContent='';renderNative();}catch(error){byId('nativeError').textContent=`Native output status unavailable: ${error}`;}finally{nativeRefreshPending=false;}}
async function nativeOperation(action){const controls=[...document.querySelectorAll('[data-native-action]')],outcome=await runOperationFeedback({controls,statusNode:byId('nativeFeedback'),errorNode:byId('nativeError'),operation:()=>api(`/api/native-output/${action}`,{method:'POST'})});if(outcome.ok){nativeState=outcome.result;renderNative();}return outcome;}
async function setStabilityRecording(start){byId('stabilityError').textContent='';try{stabilityStatus=await api(start?'/api/tracking-stability/start':'/api/tracking-stability/stop',{method:'POST',body:start?JSON.stringify({duration_seconds:Number(byId('stabilityDuration').value),mode:byId('stabilityMode').value}):undefined});renderStability();}catch(error){byId('stabilityError').textContent=String(error);}}
function renderSetupStatus(){
  const required=['pan','tilt'],hardwareSources=['linux_rotary','quadrature_gpio','pico_uart'];
  const hardware=required.every(axis=>hardwareSources.includes(state.profiles.active.axes[axis].source));
  const drivers=hardware&&required.every(axis=>state.tracking.axes[axis].driver_alive);
  const referenced=drivers&&required.every(axis=>state.tracking.axes[axis].referenced);
  const rotaryMissing=required.some(axis=>state.profiles.active.axes[axis].source==='linux_rotary'&&!state.tracking.axes[axis].driver_alive);
  let message;
  if(!hardware)message='Choose a Pan and Tilt encoder source.';
  else if(!drivers)message=rotaryMissing?'Encoder driver not detected — enable the Raspberry Pi encoder overlay and reboot.':'Encoder hardware is not ready — check its connection and settings.';
  else if(!referenced)message='Both encoders are connected. Set the current Pan and Tilt position.';
  else if(!state.tracking.valid)message='Camera tracking needs setup. Check the Pan and Tilt status below.';
  else if(!state.camera.world_valid)message='Camera movement is working. Finish camera/world calibration.';
  else message='Camera tracking is ready.';
  const experimental=state.world_calibrations?.active?.solution?.experimental_review_only===true;
  if(experimental)message+=' EXPERIMENTAL REVIEW-ONLY WORLD ACTIVE — not production-ready.';
  const suspicious=['pan','tilt','zoom'].filter(axis=>state.tracking.axes[axis]?.integrity==='SUSPECT');
  if(suspicious.length)message+=` VERIFY ENCODER COUNTS: ${suspicious.map(axis=>axis.toUpperCase()).join(', ')} flagged SUSPECT.`;
  byId('setupSummary').textContent=message;
  const stages={
    setupHardware:drivers?(suspicious.length?{label:'VERIFY',status:'warn'}:{label:'Ready',status:'ok'}):{label:'Next step',status:'warn'},
    setupReference:referenced?(suspicious.length?{label:'VERIFY COUNTS',status:'warn'}:{label:'Ready',status:'ok'}):{label:'Next step',status:'warn'},
    setupCalibration:state.camera.world_valid?(experimental?{label:'EXPERIMENTAL',status:'warn'}:suspicious.length?{label:'VERIFY ENCODERS',status:'warn'}:{label:'Ready',status:'ok'}):{label:'Next step',status:'warn'},
    setupGraphics:{label:'Available',status:'ok'},
    setupOutput:state.camera.world_valid||effectiveProvisionalGraphics(state)?(experimental||!state.camera.world_valid?{label:'DEVELOPMENT ONLY',status:'warn'}:{label:'Ready',status:'ok'}):{label:'Waiting',status:'warn'},
  };
  for(const [id,stage] of Object.entries(stages)){const element=byId(id);element.textContent=stage.label;element.className=`status-${stage.status}`;}
}

function preflightClass(status){return status==='READY'?'status-ok':status==='NEEDS SETUP'?'status-bad':'status-warn';}
function renderDemoPreflight(){
  const root=byId('demoPreflight');if(!root)return;
  const checks=buildDemoPreflight(state,networkState,hdmiState);
  root.replaceChildren(...checks.map(check=>{const row=document.createElement('div'),label=document.createElement('span'),value=document.createElement('strong'),detail=document.createElement('small');label.textContent=check.name;value.textContent=check.status;value.className=preflightClass(check.status);detail.textContent=check.detail;row.append(label,value,detail);return row;}));
}
function renderNetworkStatus(){
  const summary=byId('networkSummary'),root=byId('networkStatus');if(!summary||!root||!networkState)return;
  const rows=[];
  for(const item of networkState.interfaces||[])rows.push([`${item.name} · ${item.type}`,`${item.link} · ${item.connection||'no connection'} · ${(item.addresses||[]).join(', ')||'no IPv4 address'}`]);
  rows.push(['Setup hotspot',networkState.hotspot?.active?`${networkState.hotspot.ssid} · ${networkState.hotspot.address} · active on ${networkState.hotspot.interface}`:'Not active']);
  for(const url of networkState.engineering_urls||[])rows.push(['Engineering',url]);
  if(networkState.conflicts?.length)rows.push(['SUBNET CONFLICT',networkState.conflicts.join(' · ')]);
  if(!rows.length)rows.push(['Status',networkState.detail||'Network status unavailable']);
  root.replaceChildren(...rows.flatMap(([label,value])=>{const a=document.createElement('div'),b=document.createElement('div');a.textContent=label;b.textContent=value;return[a,b];}));
  const healthy=networkState.available&&networkState.hotspot?.active&&!networkState.conflicts?.length;
  summary.textContent=healthy?'Field hotspot ready':networkState.conflicts?.length?'NETWORK CONFLICT — fix before venue connection':networkState.available?'Field hotspot needs setup':'Network status unavailable';
  summary.className=healthy?'status-ok':networkState.conflicts?.length?'status-bad':'status-warn';
  renderDemoPreflight();
}
async function refreshNetwork(){try{networkState=await api('/api/network-status');renderNetworkStatus();}catch(error){networkState={available:false,interfaces:[],hotspot:{active:false},conflicts:[],engineering_urls:[],detail:String(error)};renderNetworkStatus();}}

const developmentPoseIds={x:'developmentPoseX',y:'developmentPoseY',z:'developmentPoseZ',pan:'developmentPosePan',tilt:'developmentPoseTilt',roll:'developmentPoseRoll',fov:'developmentPoseFov'};
function developmentOverrideDraft(){return{enabled:byId('developmentOverridesEnabled').checked,allow_provisional_gfx:byId('allowProvisionalGfx').checked,use_fixed_pose:byId('developmentFixedPose').checked,manual_fov_enabled:byId('developmentManualFov').checked,fixed_pose:Object.fromEntries(Object.entries(developmentPoseIds).map(([key,id])=>[key,Number(byId(id).value)]))};}
async function saveDevelopmentOverrides(){byId('developmentOverridesError').textContent='';const result=await safe(()=>api('/api/development-overrides',{method:'PATCH',body:JSON.stringify({values:developmentOverrideDraft()})}));if(!result)byId('developmentOverridesError').textContent='Overrides were not applied. Check every fixed-pose value.';}
async function returnToNormal(){byId('developmentOverridesError').textContent='';await safe(()=>api('/api/development-overrides/reset',{method:'POST'}));}
function renderDevelopmentOverrides(){
  const development=state.engineering.development_overrides||{},enabled=development.enabled===true,pose=development.fixed_pose||{},active=[];
  if(enabled&&state.engineering.allow_provisional_gfx)active.push('PROVISIONAL GRAPHICS');
  if(enabled&&development.use_fixed_pose)active.push('FIXED POSE FALLBACK');
  if(enabled&&development.manual_fov_enabled)active.push('MANUAL FOV');
  const master=byId('developmentOverridesEnabled');master.disabled=false;if(master!==document.activeElement)master.checked=enabled;
  const controls=['allowProvisionalGfx','developmentFixedPose','developmentManualFov','saveDevelopmentOverrides',...Object.values(developmentPoseIds)];
  for(const id of controls)byId(id).disabled=!enabled;
  if(byId('allowProvisionalGfx')!==document.activeElement)byId('allowProvisionalGfx').checked=state.engineering.allow_provisional_gfx===true;
  if(byId('developmentFixedPose')!==document.activeElement)byId('developmentFixedPose').checked=development.use_fixed_pose===true;
  if(byId('developmentManualFov')!==document.activeElement)byId('developmentManualFov').checked=development.manual_fov_enabled===true;
  for(const [key,id] of Object.entries(developmentPoseIds))if(byId(id)!==document.activeElement&&Number.isFinite(Number(pose[key])))byId(id).value=pose[key];
  byId('returnToNormal').disabled=!enabled&&!state.engineering.allow_provisional_gfx&&!development.use_fixed_pose&&!development.manual_fov_enabled;
  const status=byId('developmentOverridesStatus');status.textContent=enabled?(active.length?`ACTIVE · ${active.join(' · ')}`:'Enabled · no presentation bypass selected'):'Normal restrictions active';status.className=enabled?'status-warn':'status-ok';
}

const simulatorIds=['pan','tilt','fov','height'];
function showSlider(id,value){byId(id+'Out').textContent=format(value,id==='height'?2:1)+(id==='height'?' m':id==='fov'?'°':' raw');}
function sourceLabel(source){return({pico_uart:'Pico UART',quadrature_gpio:'Direct GPIO Encoder',linux_rotary:'Raspberry Pi Encoder',simulator:'Simulator',disabled:'Off',imu:'IMU',external:'External Tracker'})[source]||source;}
for(const id of simulatorIds){const input=byId(id),eventName=id==='pan'||id==='tilt'?'input':'change';input.addEventListener('input',()=>showSlider(id,input.value));input.addEventListener(eventName,()=>{showSlider(id,input.value);if(!applying)safe(()=>api('/api/camera',{method:'POST',body:JSON.stringify({[id]:+input.value})}));});showSlider(id,input.value);}

byId('profileSelect').onchange=event=>safe(()=>api(`/api/profiles/${event.target.value}/select`,{method:'POST'}));
byId('newProfile').onclick=async()=>{const answer=await showDialog({title:'Create setup profile',value:'New Setup Profile',accept:'Create'});if(answer.accepted&&answer.value)await safe(()=>api('/api/profiles',{method:'POST',body:JSON.stringify({name:answer.value})}));};
byId('renameProfile').onclick=async()=>{const answer=await showDialog({title:'Rename setup profile',value:byId('profileName').value,accept:'Rename'});if(answer.accepted&&answer.value)await safe(()=>api(`/api/profiles/${state.profiles.active_id}`,{method:'PATCH',body:JSON.stringify({name:answer.value})}));};
byId('duplicateProfile').onclick=async()=>{const answer=await showDialog({title:'Duplicate setup profile',value:`${state.profiles.active.name} Copy`,accept:'Duplicate'});if(answer.accepted&&answer.value)await safe(()=>api(`/api/profiles/${state.profiles.active_id}/duplicate`,{method:'POST',body:JSON.stringify({name:answer.value})}));};
byId('deleteProfile').onclick=async()=>{const answer=await showDialog({title:`Delete “${state.profiles.active.name}”?`,message:'At least one setup profile is always retained.',accept:'Delete'});if(answer.accepted)await safe(()=>api(`/api/profiles/${state.profiles.active_id}`,{method:'DELETE'}));};
byId('debugOn').onclick=()=>safe(()=>api('/api/debug/true',{method:'POST'}));byId('debugOff').onclick=()=>safe(()=>api('/api/debug/false',{method:'POST'}));
byId('startStability').onclick=()=>setStabilityRecording(true);byId('stopStability').onclick=()=>setStabilityRecording(false);
function updateStabilityExportLinks(){
  const scope=byId('stabilityExportScope').value;
  byId('stabilityJsonl').href=`/api/tracking-stability/export?scope=${scope}&format=jsonl`;
  byId('stabilityCsv').href=`/api/tracking-stability/export?scope=${scope}&format=csv`;
}
byId('stabilityExportScope').onchange=updateStabilityExportLinks;
updateStabilityExportLinks();
byId('hdmiConnector').onchange=()=>{hdmiControlsDirty=true;const selected=hdmiState?.connectors?.find(item=>item.name===byId('hdmiConnector').value);byId('hdmiMode').replaceChildren(...(selected?.modes||[]).map(value=>new Option(value,value)));};byId('hdmiMode').onchange=()=>{hdmiControlsDirty=true;};byId('saveHdmi').onclick=()=>hdmiOperation('/api/hdmi-output',{method:'PATCH',body:JSON.stringify({values:{connector:byId('hdmiConnector').value,mode:byId('hdmiMode').value}})});byId('resetHdmi').onclick=()=>hdmiOperation('/api/hdmi-output/reset');document.querySelectorAll('[data-hdmi-action]').forEach(button=>button.onclick=()=>hdmiOperation(`/api/hdmi-output/${button.dataset.hdmiAction}`));
byId('refreshHdmi').onclick=()=>hdmiOperation('/api/hdmi-output/refresh');
for(const [id,load] of [['hdmiDetails',refreshHdmi],['nativeDetails',refreshNative]]){const details=byId(id);details.addEventListener('toggle',()=>{if(details.open)load();});}
document.querySelectorAll('[data-native-action]').forEach(button=>button.onclick=()=>nativeOperation(button.dataset.nativeAction));

async function savePicoProcessing(values){
  const buttons=[byId('savePicoProcessing'),byId('resetPicoProcessing')],feedback=byId('picoProcessingFeedback');
  const outcome=await runOperationFeedback({controls:buttons,statusNode:feedback,errorNode:byId('picoProcessingError'),operation:()=>api('/api/pico/processing',{method:'PATCH',body:JSON.stringify({values})})});
  if(outcome.ok){
    picoProcessingDirty=false;
    const saved=outcome.result;
    byId('picoProcessingMode').value=saved.mode;
    byId('picoLatestRate').value=saved.latest_rate_hz;
    byId('picoEveryRate').value=saved.every_rate_hz;
    byId('picoBufferCapacity').value=saved.buffer_capacity;
    byId('picoGlitchFilter').value=saved.glitch_filter||'off';
  }
  return outcome;
}
for(const id of ['picoProcessingMode','picoLatestRate','picoEveryRate','picoBufferCapacity','picoGlitchFilter'])byId(id).addEventListener('input',()=>{picoProcessingDirty=true;});
byId('savePicoProcessing').onclick=()=>savePicoProcessing({mode:byId('picoProcessingMode').value,latest_rate_hz:Number(byId('picoLatestRate').value),every_rate_hz:Number(byId('picoEveryRate').value),buffer_capacity:Number(byId('picoBufferCapacity').value),glitch_filter:byId('picoGlitchFilter').value});
byId('resetPicoProcessing').onclick=()=>savePicoProcessing({mode:'latest',latest_rate_hz:200,every_rate_hz:500,buffer_capacity:256,glitch_filter:'off'});

async function refreshPowerStatus(){try{const status=await api('/api/system-power/status'),secure=status.request_secure===true,ready=secure&&status.configured&&status.helper_available&&!status.operation_pending;let message;if(status.last_operation?.status==='failed')message=`System action failed: ${status.last_operation.detail}`;else if(status.credential_status==='unreadable')message='Administrator credential is configured but unreadable by the RealLines service.';else if(status.credential_status==='malformed')message='Administrator credential configuration is malformed.';else if(!status.configured)message='Secure administration is not configured on this Pi.';else if(!status.helper_available)message='Privileged power helper is not installed or executable.';else if(!secure)message='HTTPS REQUIRED — power controls are disabled on this HTTP page.';else if(status.operation_pending)message=`System action ${status.last_operation?.status||'accepted'} — waiting for disconnect; completion is not yet confirmed.`;else message='Secure administration ready.';byId('powerSecurityStatus').textContent=message;byId('powerSecurityStatus').className=ready?'status-ok':'status-warn';byId('powerAdminSecret').disabled=!ready;document.querySelectorAll('[data-power-action]').forEach(button=>button.disabled=!ready);}catch(error){byId('powerSecurityStatus').textContent=`System-power status unavailable: ${error}`;}}
async function requestPowerAction(action){const labels={restart_app:'restart the RealLines application',reboot:'reboot the Raspberry Pi',poweroff:'safely shut down the Raspberry Pi'},feedback=byId('powerActionFeedback'),errorNode=byId('powerActionError'),buttons=[...document.querySelectorAll('[data-power-action]')];if(location.protocol!=='https:'){errorNode.textContent='Direct HTTPS is required. No credential was sent.';return;}if(!confirm(`Confirm: ${labels[action]}?\n\nGraphics output will stop and session-only camera position references will be lost.`))return;const secret=byId('powerAdminSecret').value;if(!secret){errorNode.textContent='Enter the dedicated RealLines administrator secret.';return;}buttons.forEach(button=>button.disabled=true);feedback.textContent='Processing';feedback.className='status-warn';errorNode.textContent='';try{const authorization=await api('/api/system-power/authorize',{method:'POST',body:JSON.stringify({action,secret})});byId('powerAdminSecret').value='';await api('/api/system-power/execute',{method:'POST',body:JSON.stringify({action,token:authorization.token})});feedback.textContent='Accepted — completion not yet confirmed';feedback.className='status-ok';byId('powerSecurityStatus').textContent='System action accepted. Waiting for helper result or disconnect…';setTimeout(refreshPowerStatus,1000);}catch(error){byId('powerAdminSecret').value='';feedback.textContent='Failed';feedback.className='status-bad';errorNode.textContent=String(error);await refreshPowerStatus();}}
document.querySelectorAll('[data-power-action]').forEach(button=>button.onclick=()=>requestPowerAction(button.dataset.powerAction));
byId('developmentOverridesEnabled').onchange=saveDevelopmentOverrides;
byId('saveDevelopmentOverrides').onclick=saveDevelopmentOverrides;
byId('returnToNormal').onclick=returnToNormal;
byId('graphicsSmoothing').onchange=async event=>{
  const mode=event.target.value;
  byId('graphicsSmoothingStatus').textContent='Applying…';
  const result=await safe(()=>api('/api/engineering',{method:'PATCH',body:JSON.stringify({values:{graphics_smoothing:mode}})}));
  if(!result)event.target.value=state.engineering.graphics_smoothing||'off';
  byId('graphicsSmoothingStatus').textContent=result?`Active: ${mode}`:'Save failed';
};
byId('savePreviewMedia').onclick=async()=>{byId('previewMediaError').textContent='';const result=await safe(()=>api('/api/engineering',{method:'PATCH',body:JSON.stringify({values:{preview_source:byId('previewSource').value,preview_url:byId('previewUrl').value}})}));if(!result)byId('previewMediaError').textContent='Preview settings were not saved.';};
byId('saveImu').onclick=async()=>{byId('imuError').textContent='';const source=byId('imuSource').value,result=await safe(()=>api('/api/imu',{method:'PATCH',body:JSON.stringify({values:{source,enabled:source!=='disabled'}})}));if(!result)byId('imuError').textContent='IMU setting was not saved. Encoder-only operation is unaffected.';};
async function setGroundOffset(value){const millimetres=Math.max(-500,Math.min(500,Math.round(Number(value)*10)/10));groundOffsetPending=millimetres;byId('groundOffset').value=millimetres;const result=await safe(()=>api('/api/world-calibration',{method:'PATCH',body:JSON.stringify({values:{ground_offset_mm:millimetres}})}));groundOffsetPending=null;return result;}
byId('groundOffset').onchange=event=>setGroundOffset(event.target.value);byId('groundOffset').onkeydown=event=>{if(event.key==='Enter'){event.preventDefault();event.target.blur();}};document.querySelectorAll('[data-ground-step]').forEach(button=>button.onclick=()=>setGroundOffset((groundOffsetPending??state.world_calibrations.active.ground_offset_mm??0)+Number(button.dataset.groundStep)));byId('resetGroundOffset').onclick=()=>setGroundOffset(0);

function renderState(incoming,event){
  try {
    state=validateEngineeringState(incoming);
    applying=true;
    for(const [id,runtime] of [['pan',state.tracking.axes.pan],['tilt',state.tracking.axes.tilt]]){
      const simulator=runtime.source==='simulator';
      byId(id).disabled=!simulator;
      if(simulator&&runtime.raw!==null&&byId(id)!==document.activeElement){byId(id).value=runtime.raw;showSlider(id,runtime.raw);}
      if(!simulator)byId(id+'Out').textContent=`Simulator inactive — ${sourceLabel(runtime.source)} source active`;
    }
    for(const [id,value] of [['fov',state.profiles.active.camera.fov],['height',state.profiles.active.camera.height]])if(value!==null&&byId(id)!==document.activeElement){byId(id).value=value;showSlider(id,value);}
    byId('fov').disabled=false;byId('height').disabled=false;
    renderDevelopmentOverrides();
    byId('graphicsSmoothing').disabled=false;
    if(byId('graphicsSmoothing')!==document.activeElement)byId('graphicsSmoothing').value=state.engineering.graphics_smoothing||'off';
    byId('graphicsSmoothingStatus').textContent=(state.engineering.graphics_smoothing||'off')==='off'?'Off (unfiltered)':`Experimental ${state.engineering.graphics_smoothing} smoothing`;
    const gfxStatus=byId('gfxProjectionStatus');
    const development=state.engineering.development_overrides||{},fixedFallback=development.enabled&&development.use_fixed_pose&&!state.render_camera.valid,provisional=effectiveProvisionalGraphics(state);
    gfxStatus.textContent=fixedFallback?'DEVELOPMENT FIXED POSE — tracking remains invalid':state.camera.world_valid?'Graphics output ready':state.tracking.valid&&provisional?'Development provisional output enabled':state.tracking.valid?'Finish camera/world calibration to enable accurate graphics output':'Graphics output waiting for camera tracking';
    gfxStatus.className=state.camera.world_valid&&!development.manual_fov_enabled?'status-ok':fixedFallback||state.tracking.valid&&provisional?'status-warn':'status-bad';
    for(const id of ['previewSource','previewUrl','savePreviewMedia'])byId(id).disabled=false;
    if(byId('previewSource')!==document.activeElement)byId('previewSource').value=state.engineering.preview_source||'none';
    if(byId('previewUrl')!==document.activeElement)byId('previewUrl').value=state.engineering.preview_url||'';
    byId('imuSource').disabled=false;byId('saveImu').disabled=false;if(byId('imuSource')!==document.activeElement)byId('imuSource').value=state.imu.source||'disabled';byId('imuStatus').textContent=state.imu.status;byId('imuStatus').className=state.imu.health==='READY'?'status-ok':state.imu.health==='DISABLED'?'':'status-warn';
    const groundOffset=Number(state.world_calibrations.active.ground_offset_mm||0);byId('groundOffset').disabled=false;document.querySelectorAll('[data-ground-step]').forEach(button=>button.disabled=false);byId('resetGroundOffset').disabled=false;if(byId('groundOffset')!==document.activeElement&&groundOffsetPending===null)byId('groundOffset').value=groundOffset;byId('groundOffsetStatus').textContent=groundOffset===0?'No correction':`${groundOffset>0?'+':''}${format(groundOffset,1)} mm correction active`;byId('groundOffsetStatus').className=groundOffset===0?'status-ok':'status-warn';
    applying=false;
    byId('trackingStatus').textContent=state.tracking.valid?(state.camera.world_valid?'Camera tracking ready':'Venue calibration required'):'Camera tracking needs setup';
    byId('trackingStatus').className=state.tracking.valid?(state.camera.world_valid?'status-ok':'status-warn'):'status-bad';
    if(event?.type!=='pose')renderProfiles();
    renderAxes();renderSync();renderSetupStatus();renderDemoPreflight();renderPicoController(event?.type!=='pose');
    const world=state.world_calibrations.active,solution=world.solution;
    byId('live').innerHTML=`<div>Profile</div><div>${escapeHtml(state.profiles.active.name)}</div><div>World calibration</div><div>${escapeHtml(world.name)} · ${state.camera.world_valid?'VALID':'NOT VALID'}</div><div>RMS</div><div>${solution?`${format(solution.rms_angular_error,4)}°`:'—'}</div><div>Camera XYZ</div><div>${format(state.camera.x,2)}, ${format(state.camera.y,2)}, ${format(state.camera.z,2)} m</div><div>Pan</div><div>${format(state.camera.pan,3)}°</div><div>Tilt</div><div>${format(state.camera.tilt,3)}°</div><div>FOV</div><div>${format(state.camera.fov,2)}°</div><div>Clients</div><div>${state.clients}</div>`;
    byId('debugState').textContent=`Debug: ${state.engineering.debug_enabled?'enabled':'disabled'}`;
    if(connectionMode==='websocket')setUiStatus('Connected');
    if(connectionMode==='polling')setUiStatus('POLLING FALLBACK','WebSocket unavailable; HTTP polling is active while retrying.');
    if(connectionMode==='connecting')setUiStatus('State received · connecting');
  } catch(error) {
    applying=false;
    setUiStatus('UI ERROR',String(error));
    logFrontend('engineering','state_handler_error',{error:String(error)});
    throw error;
  }
}

function connectionStatus(status,detail){
  if(status==='connecting'&&!state)setUiStatus(window.__kairixEngineeringLoadingLabel);
  if(status==='websocket-open'){connectionMode='websocket';setUiStatus(state?'Connected':'Connected — waiting for state');}
  if(status==='websocket-error'){connectionMode='retrying';setUiStatus('WEBSOCKET ERROR / RETRYING',detail);}
  if(status==='polling'){connectionMode='polling';setUiStatus('POLLING FALLBACK',detail||'WebSocket unavailable; HTTP polling is active while retrying.');}
  if(status==='state-error'&&!state)setUiStatus('STATE ERROR',detail);
  if(status==='state-received'&&state){
    if(connectionMode==='websocket')setUiStatus('Connected');
    if(connectionMode==='polling')setUiStatus('POLLING FALLBACK','WebSocket unavailable; HTTP polling is active while retrying.');
  }
}

connectState(renderState,'engineering',connectionStatus);
const backgroundPollMs={stability:2500,diagnostics:5000,network:10000,system:10000};
refreshBrowserMetrics();setInterval(refreshBrowserMetrics,backgroundPollMs.diagnostics);
refreshStability();setInterval(refreshStability,backgroundPollMs.stability);
refreshRuntimeProfile();setInterval(refreshRuntimeProfile,backgroundPollMs.diagnostics);
async function refreshSystem(){try{const system=await api('/api/system');byId('system').innerHTML=Object.entries(system).map(([key,value])=>`<div>${escapeHtml(key)}</div><div>${escapeHtml(value)}</div>`).join('');}catch(error){byId('system').textContent=`System information unavailable: ${error}`;logFrontend('engineering','system_fetch_error',{error:String(error)});}}refreshSystem();setInterval(refreshSystem,backgroundPollMs.system);
refreshNetwork();setInterval(refreshNetwork,backgroundPollMs.network);
refreshPowerStatus();setInterval(refreshPowerStatus,10000);
