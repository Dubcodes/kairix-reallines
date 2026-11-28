import {effectiveProvisionalGraphics} from './development_presentation.js?v=world-media1';

const result=(name,status,detail)=>({name,status,detail});
const isHardware=source=>['pico_uart','quadrature_gpio','linux_rotary'].includes(source);

export function buildDemoPreflight(state,network,hdmi){
  if(!state)return[];
  const pico=state.pico_controller||{},axes=state.tracking?.axes||{},configs=state.profiles?.active?.axes||{};
  const picoSelected=['pan','tilt','zoom'].some(axis=>configs[axis]?.source==='pico_uart');
  const picoReady=picoSelected&&pico.connected===true&&Number(pico.last_packet_ms??Infinity)<=100;
  const checks=[picoSelected
    ?result('Pico UART',picoReady?'READY':'NEEDS SETUP',picoReady?`Fresh packets · ${pico.last_packet_ms} ms old`:(pico.last_error||pico.link_health||'No fresh Pico packet'))
    :result('Pico UART','UNVERIFIED / DEMO ONLY','Pico UART is not selected in this profile')];

  const physical=['pan','tilt','zoom'].filter(axis=>isHardware(configs[axis]?.source));
  const missing=physical.filter(axis=>!axes[axis]?.driver_alive||!axes[axis]?.referenced);
  checks.push(physical.length===3
    ?result('Pan / Tilt / Zoom references',missing.length?'NEEDS SETUP':'READY',missing.length?`Reference required: ${missing.join(', ')}`:'All three physical axes are live and referenced')
    :result('Pan / Tilt / Zoom references','UNVERIFIED / DEMO ONLY',`Physical axes selected: ${physical.join(', ')||'none'}`));

  const dedicated=pico.dedicated_tracking===true;
  checks.push(dedicated
    ?result('Dedicated owner + web',pico.connected?'READY':'NEEDS SETUP',pico.connected?'Dedicated owner is supplying this web process':(pico.last_error||'Owner is not supplying fresh tracking'))
    :result('Dedicated owner + web','UNVERIFIED / DEMO ONLY','Web is running without confirmed dedicated-owner mode'));

  const handoff=state.tracking?.handoff||{};
  checks.push(dedicated
    ?result('Shared-memory handoff',handoff.status==='OK'?'READY':'NEEDS SETUP',handoff.status==='OK'?`Fresh · ${handoff.age_ms??'—'} ms`:`${handoff.status||'UNKNOWN'}${handoff.reason?` · ${handoff.reason}`:''}`)
    :result('Shared-memory handoff','UNVERIFIED / DEMO ONLY','Not applicable outside dedicated tracking mode'));

  const zoom=state.zoom_fov||{},fov=Number(state.camera?.fov);
  const zoomPhysical=isHardware(configs.zoom?.source);
  checks.push(zoomPhysical
    ?result('Camera FOV + Zoom endpoints',zoom.active&&zoom.wide&&zoom.tight?'READY':'NEEDS SETUP',zoom.active?`Live FOV ${Number.isFinite(fov)?fov.toFixed(2):'—'}°`:'Capture Wide and Tight Zoom/FOV endpoints')
    :result('Camera FOV + Zoom endpoints',Number.isFinite(fov)?'UNVERIFIED / DEMO ONLY':'NEEDS SETUP',Number.isFinite(fov)?`Fixed profile FOV ${fov.toFixed(2)}°; physical Zoom mapping is not active`:'Camera FOV is unavailable'));

  const world=state.world_calibrations?.active||{},solution=world.solution||{},rms=Number(solution.rms_angular_error);
  checks.push(state.camera?.world_valid
    ?result('Venue calibration',solution.experimental_review_only===true?'UNVERIFIED / DEMO ONLY':'READY',`${world.status||'Valid'}${Number.isFinite(rms)?` · RMS ${rms.toFixed(3)}°`:''}`)
    :result('Venue calibration','NEEDS SETUP',world.status||'Capture views and solve the venue calibration'));

  const networkReady=network?.available&&network.engineering_urls?.length&&!network.conflicts?.length;
  const calibrated=state.camera?.world_valid===true,override=effectiveProvisionalGraphics(state);
  const graphicsStatus=networkReady&&calibrated?'READY':networkReady&&override?'UNVERIFIED / DEMO ONLY':networkReady?'NEEDS SETUP':'UNVERIFIED / DEMO ONLY';
  const detail=network?.conflicts?.length?network.conflicts.join(' · '):
    networkReady?`${network.engineering_urls.length} reachable address(es)${override&&!calibrated?' · development presentation override active':''}${hdmi?.operational_state==='rendering'?' · HDMI rendering':''}`:
    'Network reachability has not been verified';
  checks.push(result('Graphics output accessibility',graphicsStatus,detail));
  return checks;
}
