import assert from 'node:assert/strict';
import {PresentationSmoother} from '../app/static/js/presentation_smoothing.js';
const base=(seq=1,pan=0,mode='medium',ref='ref')=>({engineering:{graphics_smoothing:mode},pose_sequence:seq,render_camera:{x:0,y:0,z:2,pan,tilt:0,roll:0,fov:56,valid:true},tracking:{axes:{pan:{reference_id:ref},tilt:{reference_id:'t'},zoom:{reference_id:'z'}}},profiles:{active_id:'a'},world_calibrations:{active_id:'w'}});
const s=new PresentationSmoother();
assert.equal(s.apply(base()).render_camera.pan,0);
assert.equal(s.apply(base(2,10)).render_camera.pan,3.5);
assert.equal(s.apply(base(2,10)).render_camera.pan,3.5,'No double smoothing on duplicate sequence');
assert.equal(s.apply(base(3,90)).render_camera.pan,90,'Large jumps are not smeared');
assert.equal(s.apply(base(4,100,'off')).render_camera.pan,100);
assert.equal(s.apply(base(5,110)).render_camera.pan,110,'Enable resets first sample');
assert.equal(s.apply(base(6,120,'medium','new-ref')).render_camera.pan,120,'Reference change resets');
const invalid=base(7,130);invalid.render_camera.valid=false;assert.equal(s.apply(invalid),invalid,'Invalid must never be smoothed');
for(const [mode,expected] of [['light',6.5],['medium',3.5],['strong',1.8]]){
  const smoother=new PresentationSmoother(),first=base(1,0,mode),second=base(2,10,mode);
  assert.equal(smoother.apply(first),first,`${mode} first sample is authoritative`);
  const presented=smoother.apply(second);
  assert.ok(Math.abs(presented.render_camera.pan-expected)<1e-12);
  assert.equal(second.render_camera.pan,10,`${mode} must not mutate authoritative tracking state`);
}
const profileReset=new PresentationSmoother();
profileReset.apply(base(1,0));
const changedProfile=base(2,10);changedProfile.profiles.active_id='b';
assert.equal(profileReset.apply(changedProfile).render_camera.pan,10,'Model identity change resets smoothing');
console.log('presentation smoothing checks passed');
