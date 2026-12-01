import assert from 'node:assert/strict';
import test from 'node:test';
import fs from 'node:fs';

import {
  ENGINEERING_AXES,
  ENGINEERING_STATE_FIELDS,
  acceptZoomFovDraft,
  buildEncoderSourceConfig,
  buildSourceUpdate,
  createZoomFovDrafts,
  setZoomFovDraft,
  sourceChoicesFor,
  supportsPrototypePolicy,
  validateEncoderDraft,
  validateEngineeringState,
  zoomFovDraftValue,
} from '../app/static/js/engineering_contract.js';

import {groundOffsetMetres, planeWorldCorners, pointInProjectedQuad, projectItemGeometry, projectPoint, projectionMode} from '../app/static/js/render.js';
import {calculateMovementCalibration} from '../app/static/js/calibration_contract.js';
import {withoutObservation,replaceObservation,nudgeDotPointPx,pinnedObservation,shouldApplyOverlayRevision,calibrationViewportPresentation} from '../app/static/js/dot_lock.js';
import {mergeOrderedFullState,mergeOrderedPose} from '../app/static/js/pose_order.js';
import {buildDemoPreflight} from '../app/static/js/demo_preflight.js';
import {applyDevelopmentPresentation,effectiveProvisionalGraphics} from '../app/static/js/development_presentation.js';
import {storeLocalSummary} from '../app/static/js/browser_metrics.js';

test('browser metrics replace legacy per-load keys with one bounded page key',()=>{
  const values=new Map([
    ['kairix.browser_metrics.gfx.old-client','old'],
    ['kairix.browser_metrics.preview.other-client','keep'],
  ]);
  globalThis.localStorage={
    get length(){return values.size;},
    key(index){return [...values.keys()][index]??null;},
    setItem(key,value){values.set(key,value);},
    removeItem(key){values.delete(key);},
  };
  storeLocalSummary('gfx',{incoming_pose_hz_5s:50});
  assert.equal(values.has('kairix.browser_metrics.gfx.old-client'),false);
  assert.equal(values.has('kairix.browser_metrics.preview.other-client'),true);
  assert.deepEqual(JSON.parse(values.get('kairix.browser_metrics.gfx')),{incoming_pose_hz_5s:50});
  delete globalThis.localStorage;
});

test('older full state cannot roll back a newer pose',()=>{
  const current={pose_sequence:12,camera:{pan:12},tracking:{axes:{pan:{raw:12}}},scene:{background:'old'}};
  const merged=mergeOrderedFullState(current,{pose_sequence:10,camera:{pan:10},tracking:{axes:{pan:{raw:10}}},scene:{background:'new'}});
  assert.equal(merged.pose_sequence,12);
  assert.equal(merged.camera.pan,12);
  assert.equal(merged.scene.background,'new');
  assert.equal(mergeOrderedPose(merged,{pose_sequence:11,camera:{pan:11},tracking:{axes:{}}}).applied,false);
  const latest=mergeOrderedPose(merged,{pose_sequence:13,camera:{pan:13},tracking:{axes:{}}});
  assert.equal(latest.applied,true);
  assert.equal(latest.state.camera.pan,13);
});

test('native projection fixture remains identical to browser mathematics',()=>{
  const rows=fs.readFileSync(new URL('./fixtures/native_projection.csv',import.meta.url),'utf8').trim().split(/\r?\n/).slice(1);
  for(const row of rows){const [name,...numbers]=row.split(','),v=numbers.map(Number),[px,py,pz,cx,cy,cz,pan,tilt,roll,fov,width,height,expectedX,expectedY]=v;const point=projectPoint({x:px,y:py,z:pz},{x:cx,y:cy,z:cz,pan,tilt,roll,fov},width,height);assert.ok(point,name);assert.ok(Math.abs(point.x-expectedX)<1e-6,name);assert.ok(Math.abs(point.y-expectedY)<1e-6,name);}
});

test('stale calibration overlay revisions cannot replace newer operator intent',()=>{
  assert.equal(shouldApplyOverlayRevision({revision:8},{revision:7}),false);
  assert.equal(shouldApplyOverlayRevision({revision:8},{revision:8}),true);
  assert.equal(shouldApplyOverlayRevision({revision:8},{revision:9}),true);
});

test('markers-only calibration view changes presentation without changing overlay preferences',()=>{
  const overlay={ground_grid_calibration:true,show_labels:true,show_vectors:true};
  assert.deepEqual(calibrationViewportPresentation(true,overlay,true,'rectangle'),{
    showGrid:false,showConnections:false,showLabels:false,showVectors:false,showErrorText:false,
  });
  assert.deepEqual(calibrationViewportPresentation(false,overlay,true,'rectangle'),{
    showGrid:true,showConnections:true,showLabels:true,showVectors:true,showErrorText:true,
  });
  assert.deepEqual(overlay,{ground_grid_calibration:true,show_labels:true,show_vectors:true});
});

test('saved observation identity stays explicitly pinned across count thresholds',()=>{
  const observations=[
    {id:'O1',axes:{pan:{raw_count:100}},points:{M1:{x:.1,y:.2}}},
    {id:'O2',axes:{pan:{raw_count:103}},points:{M1:{x:.8,y:.7}}},
  ];
  assert.equal(pinnedObservation(observations,'O1').id,'O1');
  assert.deepEqual(pinnedObservation(observations,'O1').points,{M1:{x:.1,y:.2}});
  assert.equal(pinnedObservation(observations,null),null);
});

test('editing a saved observation preserves its identity, camera pose and other views', () => {
  const original=[
    {id:'O1',axes:{pan:{raw_count:100}},references:{pan:'ref1'},points:{M1:{x:.2,y:.3}}},
    {id:'O2',axes:{pan:{raw_count:250}},references:{pan:'ref1'},points:{M2:{x:.4,y:.5}}},
  ];
  const revised=replaceObservation(original,{id:'O1',points:{M1:{x:.21,y:.32}}});
  assert.equal(revised.length,2);
  assert.equal(revised[0].id,'O1');
  assert.deepEqual(revised[0].axes,original[0].axes);
  assert.deepEqual(revised[0].references,original[0].references);
  assert.equal(revised[0].points.M1.x,.21);
  assert.deepEqual(revised[1],original[1]);
  assert.equal(original[0].points.M1.x,.2);
});

test('deleting one saved observation preserves the other observations and original history', () => {
  const observations=[{id:'A',points:{M1:{x:.1,y:.2}}},{id:'B',points:{M1:{x:.3,y:.4}}},{id:'C',points:{M1:{x:.5,y:.6}}}];
  const updated=withoutObservation(observations,'B');
  assert.deepEqual(updated,[observations[0],observations[2]]);
  assert.equal(observations.length,3);
  assert.deepEqual(withoutObservation(observations,'missing'),observations);
});

test('Pico UART source is available for Pan Tilt Zoom at fixed x4', () => {
  for (const axis of ['pan', 'tilt', 'zoom']) {
    assert.equal(sourceChoicesFor(axis).find(item=>item.value==='pico_uart').enabled, true);
  }
  assert.equal(sourceChoicesFor('focus').find(item=>item.value==='pico_uart').enabled, false);
  assert.deepEqual(buildSourceUpdate('pico_uart'), {source:'pico_uart',mapping:{quadrature_multiplier:4}});
});

test('prototype tolerance is exposed only for Direct GPIO Pan Tilt and Zoom', () => {
  for (const axis of ['pan','tilt','zoom']) assert.equal(supportsPrototypePolicy(axis,'quadrature_gpio'), true);
  assert.equal(supportsPrototypePolicy('focus','quadrature_gpio'), false);
  for (const source of ['simulator','disabled','linux_rotary','imu','external']) {
    assert.equal(supportsPrototypePolicy('pan',source), false);
  }
});

test('Engineering source choices expose only implemented paths as usable', () => {
  for (const axis of ENGINEERING_AXES) {
    const choices = Object.fromEntries(sourceChoicesFor(axis).map(choice => [choice.value, choice]));
    assert.equal(choices.simulator.enabled, true);
    assert.equal(choices.disabled.enabled, true);
    assert.equal(choices.imu.enabled, false);
    assert.equal(choices.external.enabled, false);
    assert.match(choices.imu.label, /Future/);
    assert.match(choices.external.label, /Future/);
    assert.match(choices.linux_rotary.label, /Raspberry Pi Encoder — Recommended/);
    assert.match(choices.quadrature_gpio.label, /Direct GPIO Encoder — Advanced/);
    assert.equal(choices.quadrature_gpio.enabled, axis === 'pan' || axis === 'tilt' || axis === 'zoom');
    assert.equal(choices.linux_rotary.enabled, axis === 'pan' || axis === 'tilt');
  }
});

test('Linux rotary source selection applies source and fixed x4 atomically', () => {
  assert.deepEqual(buildSourceUpdate('linux_rotary'), {
    source:'linux_rotary',
    mapping:{quadrature_multiplier:4},
  });
  assert.deepEqual(buildSourceUpdate('quadrature_gpio'), {source:'quadrature_gpio'});
});

test('Engineering state contract accepts the required page payload', () => {
  const state = Object.fromEntries(ENGINEERING_STATE_FIELDS.map(field => [field, {}]));
  state.profiles = {active:{axes:{}}};
  state.tracking = {axes:{}};
  for (const axis of ENGINEERING_AXES) {
    state.profiles.active.axes[axis] = {source:'simulator'};
    state.tracking.axes[axis] = {source:'simulator'};
  }
  assert.equal(validateEngineeringState(state), state);
  const broken = {...state};
  delete broken.sync;
  assert.throws(() => validateEngineeringState(broken), /missing sync/);
});

test('field demo preflight distinguishes ready setup and demo-only states',()=>{
  const state={
    pico_controller:{connected:true,last_packet_ms:4,dedicated_tracking:true},
    profiles:{active:{axes:{pan:{source:'pico_uart'},tilt:{source:'pico_uart'},zoom:{source:'pico_uart'}}}},
    tracking:{handoff:{status:'OK',age_ms:2},axes:{pan:{driver_alive:true,referenced:true},tilt:{driver_alive:true,referenced:true},zoom:{driver_alive:true,referenced:true}}},
    camera:{fov:54,world_valid:true},zoom_fov:{active:true,wide:{},tight:{}},
    world_calibrations:{active:{status:'CALIBRATION VALID',solution:{rms_angular_error:.2}}},
    engineering:{allow_provisional_gfx:false},
  };
  const network={available:true,engineering_urls:['http://10.77.0.1:8080/engineering'],conflicts:[]};
  assert.ok(buildDemoPreflight(state,network,{operational_state:'rendering'}).every(item=>item.status==='READY'));
  state.tracking.axes.zoom.referenced=false;
  assert.equal(buildDemoPreflight(state,network,null).find(item=>item.name.includes('references')).status,'NEEDS SETUP');
  state.profiles.active.axes.zoom.source='disabled';
  assert.equal(buildDemoPreflight(state,network,null).find(item=>item.name.includes('references')).status,'UNVERIFIED / DEMO ONLY');
  network.conflicts=['eth0 overlaps hotspot'];
  assert.equal(buildDemoPreflight(state,network,null).find(item=>item.name.includes('Graphics')).status,'UNVERIFIED / DEMO ONLY');
});

test('development presentation overrides never falsify authoritative tracking',()=>{
  const base={
    engineering:{allow_provisional_gfx:true,development_overrides:{enabled:false,use_fixed_pose:true,manual_fov_enabled:true,fixed_pose:{x:1,y:9,z:2,pan:12,tilt:-4,roll:0,fov:42}}},
    tracking:{valid:false,axes:{}},camera:{valid:false,fov:60},render_camera:{valid:false,fov:60},scene:{items:[]},
  };
  assert.equal(applyDevelopmentPresentation(base),base);
  assert.equal(effectiveProvisionalGraphics(base),false,'stored preference is inert until the master switch is enabled');
  const enabled={...base,engineering:{...base.engineering,development_overrides:{...base.engineering.development_overrides,enabled:true}}};
  const presented=applyDevelopmentPresentation(enabled);
  assert.notEqual(presented,enabled);
  assert.equal(presented.render_camera.valid,true);
  assert.equal(presented.render_camera.world_valid,false);
  assert.equal(presented.render_camera.fov,42);
  assert.equal(presented.tracking.valid,false);
  assert.equal(enabled.render_camera.valid,false,'authoritative state is not mutated');
  assert.equal(effectiveProvisionalGraphics(enabled),true);
});

test('manual FOV is presentation-only and normal mode restores the live camera',()=>{
  const state={engineering:{allow_provisional_gfx:false,development_overrides:{enabled:true,use_fixed_pose:false,manual_fov_enabled:true,fixed_pose:{fov:35}}},tracking:{valid:true},render_camera:{valid:true,world_valid:true,fov:60}};
  const presented=applyDevelopmentPresentation(state);
  assert.equal(presented.render_camera.fov,35);
  assert.equal(state.render_camera.fov,60);
  const normal={...state,engineering:{...state.engineering,development_overrides:{...state.engineering.development_overrides,enabled:false}}};
  assert.equal(applyDevelopmentPresentation(normal),normal);
});

test('Zoom FOV drafts survive live updates until successful capture', () => {
  const drafts=createZoomFovDrafts();
  assert.equal(zoomFovDraftValue(drafts,'wide',64.6),'64.6');
  setZoomFovDraft(drafts,'wide','52.17');
  assert.equal(drafts.wide.dirty,true);
  assert.equal(zoomFovDraftValue(drafts,'wide',64.6),'52.17');
  setZoomFovDraft(drafts,'tight','12.77');
  assert.equal(zoomFovDraftValue(drafts,'tight',10),'12.77');
  acceptZoomFovDraft(drafts,'wide',52.17);
  assert.deepEqual(drafts.wide,{value:'52.17',dirty:false});
  assert.equal(zoomFovDraftValue(drafts,'wide',52.17),'52.17');
});

test('GPIO draft is validated and built as one coherent source_config update', () => {
  const valid = {chip:'/dev/gpiochip0', line_a:'17', line_b:'27', bias:'as_is'};
  assert.deepEqual(validateEncoderDraft(valid), {
    chip:'/dev/gpiochip0', line_a:17, line_b:27, bias:'as_is',
  });
  assert.deepEqual(buildEncoderSourceConfig(valid), {
    source_config:{chip:'/dev/gpiochip0', line_a:17, line_b:27, bias:'as_is'},
  });

  const invalid = [
    [{...valid, chip:' '}, /gpiochip device is required/],
    [{...valid, line_a:''}, /Line A is required/],
    [{...valid, line_b:''}, /Line B is required/],
    [{...valid, line_b:'17'}, /different lines/],
    [{...valid, line_a:'-1'}, /integer zero or greater/],
    [{...valid, line_a:'1.5'}, /integer zero or greater/],
    [{...valid, line_a:'GPIO17'}, /integer zero or greater/],
    [{...valid, bias:'automatic'}, /GPIO bias/],
  ];
  for (const [draft, message] of invalid) {
    assert.throws(() => buildEncoderSourceConfig(draft), message);
  }
});

test('projection policy separates invalid, provisional, and calibrated cameras', () => {
  const invalid = {valid:false, world_valid:false};
  assert.deepEqual(projectionMode(invalid, true), {allowed:false, mode:'tracking-invalid'});

  const provisional = {valid:true, world_valid:false, x:0, y:0, z:1.7, pan:0, tilt:0, roll:0, fov:60};
  assert.deepEqual(projectionMode(provisional, false), {allowed:false, mode:'world-invalid'});
  assert.deepEqual(projectionMode(provisional, true), {allowed:true, mode:'provisional'});
  assert.equal(provisional.world_valid, false, 'presentation policy must not mutate world validity');

  const calibrated = {...provisional, world_valid:true};
  assert.deepEqual(projectionMode(calibrated, false), {allowed:true, mode:'calibrated'});
});

test('a default new Line projects provisionally and exposes selection geometry', () => {
  const camera = {valid:true, world_valid:false, x:0, y:0, z:1.7, pan:0, tilt:-8, roll:0, fov:60};
  const line = {type:'line', x1:-2, y1:10, z1:0, x2:2, y2:10, z2:0};
  assert.equal(projectItemGeometry(line, camera, 1280, 720, false), null, 'strict GFX blocks world-invalid projection');
  const geometry = projectItemGeometry(line, camera, 1280, 720, true);
  assert.ok(geometry, 'Control/provisional GFX can project a forward line');
  assert.equal(geometry.type, 'line');
  assert.ok(geometry.a.x < 640 && geometry.b.x > 640);
  assert.equal(projectItemGeometry(line, {...camera, valid:false}, 1280, 720, true), null, 'override never bypasses invalid tracking');
});

test('floor and vertical world-plane presets produce deterministic world corners', () => {
  const floor={type:'image',x:2,y:8,z:.2,width_m:4,height_m:2,yaw_deg:0,pitch_deg:-90,roll_deg:0};
  const floorCorners=planeWorldCorners(floor);
  assert.ok(floorCorners.every(point=>Math.abs(point.z-.2)<1e-9), 'floor corners keep constant Z');
  const vertical=planeWorldCorners({...floor,pitch_deg:0});
  assert.ok(vertical.every(point=>Math.abs(point.y-8)<1e-9), 'vertical plane has constant Y at zero yaw');
  assert.deepEqual(planeWorldCorners(floor), floorCorners, 'plane transform is deterministic');
});

test('world planes perspective-scale while billboards remain screen-facing', () => {
  const camera={valid:true,world_valid:true,x:0,y:0,z:1.7,pan:12,tilt:-3,roll:0,fov:60};
  const billboard={type:'image',x:2,y:12,z:1.7,width_m:2,height_m:1,orientation_mode:'billboard'};
  const bg=projectItemGeometry(billboard,camera,1280,720,false);
  assert.equal(bg.quad[0].y,bg.quad[1].y);
  assert.equal(bg.quad[1].x,bg.quad[2].x);
  const near={...billboard,orientation_mode:'world',yaw_deg:20,pitch_deg:0,roll_deg:0};
  const far={...near,y:24};
  const ng=projectItemGeometry(near,camera,1280,720,false),fg=projectItemGeometry(far,camera,1280,720,false);
  const width=g=>Math.hypot(g.quad[1].x-g.quad[0].x,g.quad[1].y-g.quad[0].y);
  assert.ok(width(ng)>width(fg));
  assert.equal(pointInProjectedQuad(ng.p,ng),true);
  assert.equal(pointInProjectedQuad({x:-100,y:-100},ng),false);
});

test('camera pan changes floor-text projection without mutating its world transform', () => {
  const item={type:'text',text:'FINISH',x:0,y:15,z:0,world_height_m:1,orientation_mode:'world',yaw_deg:0,pitch_deg:-90,roll_deg:0};
  const before=structuredClone(item),camera={valid:true,world_valid:true,x:0,y:0,z:2,pan:0,tilt:-10,roll:0,fov:60};
  const first=projectItemGeometry(item,camera,1280,720,false,3.2),second=projectItemGeometry(item,{...camera,pan:10},1280,720,false,3.2);
  assert.ok(first&&second);
  assert.notDeepEqual(first.quad,second.quad);
  assert.deepEqual(item,before);
});

test('Ground Nudge offsets only ground-attached projection without mutating layout geometry', () => {
  const camera={valid:true,world_valid:true,x:0,y:0,z:1.7,pan:0,tilt:0,roll:0,fov:60};
  const ground={type:'marker',x:0,y:10,z:0,ground_attached:true};
  const elevated={type:'marker',x:0,y:10,z:2,ground_attached:false};
  const groundBefore=structuredClone(ground),elevatedBefore=structuredClone(elevated);
  const base=projectItemGeometry(ground,camera,1280,720,false,1,0);
  const nudged=projectItemGeometry(ground,camera,1280,720,false,1,.05);
  const elevatedBase=projectItemGeometry(elevated,camera,1280,720,false,1,0);
  const elevatedNudged=projectItemGeometry(elevated,camera,1280,720,false,1,.05);
  assert.ok(nudged.p.y<base.p.y);
  assert.deepEqual(elevatedNudged,elevatedBase);
  assert.deepEqual(ground,groundBefore);
  assert.deepEqual(elevated,elevatedBefore);
  assert.equal(groundOffsetMetres({world_calibrations:{active:{ground_offset_mm:50}}}),.05);
});

test('known-angle movement calibration computes gearing and direction', () => {
  const exact=calculateMovementCalibration({start_count:0,end_count:600,actual_angle:90,ppr:600,multiplier:4});
  assert.equal(exact.encoder_revs_per_camera_rev,1);
  const forward=calculateMovementCalibration({start_count:100,end_count:1300,actual_angle:90,ppr:600,multiplier:4});
  assert.equal(forward.encoder_turns,.5);
  assert.equal(forward.camera_fraction,.25);
  assert.equal(forward.encoder_revs_per_camera_rev,2);
  assert.equal(forward.direction,1);
  assert.equal(calculateMovementCalibration({start_count:1300,end_count:100,actual_angle:90,ppr:600,multiplier:4}).direction,-1);
  assert.throws(()=>calculateMovementCalibration({start_count:1,end_count:1,actual_angle:90,ppr:600,multiplier:4}),/Move/);
  assert.throws(()=>calculateMovementCalibration({start_count:1,end_count:2,actual_angle:0,ppr:600,multiplier:4}),/non-zero/);
  assert.throws(()=>calculateMovementCalibration({start_count:null,end_count:2,actual_angle:90,ppr:600,multiplier:4}),/required/);
});


test('Dot marker keyboard nudge is resolution-independent and bounded',()=>{
  const start={x:.5,y:.5};
  assert.deepEqual(nudgeDotPointPx(start,'ArrowRight'),{x:.5+1/1920,y:.5});
  assert.deepEqual(nudgeDotPointPx(start,'ArrowDown',{shiftKey:true}),{x:.5,y:.5+10/1080});
  assert.deepEqual(nudgeDotPointPx(start,'ArrowLeft',{ctrlKey:true}),{x:.5-.25/1920,y:.5});
  assert.equal(nudgeDotPointPx(start,'Enter'),null);
});
