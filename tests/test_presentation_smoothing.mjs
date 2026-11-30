import assert from 'node:assert/strict';
import {PresentationSmoother} from '../app/static/js/presentation_smoothing.js';

const base=(seq=1,pan=0,mode='medium',ref='ref',stamp=seq*.02)=>({engineering:{graphics_smoothing:mode},pose_sequence:seq,render_camera:{x:0,y:0,z:2,pan,tilt:0,roll:0,fov:56,valid:true,render_timestamp:stamp},tracking:{axes:{pan:{reference_id:ref},tilt:{reference_id:'t'},zoom:{reference_id:'z'}}},profiles:{active_id:'a'},world_calibrations:{active_id:'w'}});

{
  const smoother=new PresentationSmoother();
  assert.equal(smoother.apply(base(),0).render_camera.pan,0);
  assert.equal(smoother.apply(base(2,10),20).render_camera.pan,0,'Medium begins from the last verified presentation');
  assert.equal(smoother.apply(base(2,10),30).render_camera.pan,5);
  assert.equal(smoother.apply(base(2,10),40).render_camera.pan,10,'Medium settles within one 20 ms source interval');
  assert.equal(smoother.apply(base(3,90),60).render_camera.pan,90,'Large jumps are not smeared');
  assert.equal(smoother.apply(base(4,100,'off'),80).render_camera.pan,100);
  assert.equal(smoother.apply(base(5,110),100).render_camera.pan,110,'Enable resets first sample');
  assert.equal(smoother.apply(base(6,120,'medium','new-ref'),120).render_camera.pan,120,'Reference change resets');
  const invalid=base(7,130);invalid.render_camera.valid=false;assert.equal(smoother.apply(invalid,140),invalid,'Invalid must never be smoothed');
}

for(const [mode,duration] of [['light',10],['medium',20],['strong',40]]){
  const smoother=new PresentationSmoother(),first=base(1,0,mode),second=base(2,10,mode);
  assert.equal(smoother.apply(first,0),first,`${mode} first sample is authoritative`);
  smoother.apply(second,20);
  assert.ok(Math.abs(smoother.apply(second,20+duration/2).render_camera.pan-5)<1e-9);
  assert.equal(smoother.apply(second,20+duration).render_camera.pan,10,`${mode} has bounded settling time`);
  assert.equal(second.render_camera.pan,10,`${mode} must not mutate authoritative tracking state`);
}

{
  const smoother=new PresentationSmoother();smoother.apply(base(1,359),0);smoother.apply(base(2,1),20);
  assert.equal(smoother.apply(base(2,1),30).render_camera.pan,360,'Pan uses the shortest wrapped path');
  assert.equal(smoother.apply(base(2,1),40).render_camera.pan,1,'Settled angles equal the verified target exactly');
}

{
  const smoother=new PresentationSmoother();smoother.apply(base(1,0),0);smoother.apply(base(2,1),20);
  assert.equal(smoother.apply(base(3,1),40).render_camera.pan,1);
  assert.equal(smoother.apply(base(3,1),60).render_camera.pan,1,'Presentation cannot keep moving after its bounded interval');
}

{
  const smoother=new PresentationSmoother();smoother.apply(base(1,0),0);
  const delayed=base(2,8,'medium','ref',.120);smoother.apply(delayed,100);
  assert.equal(smoother.apply(delayed,120).render_camera.pan,4);
  assert.equal(smoother.apply(delayed,140).render_camera.pan,8,'A delayed update is bounded to 40 ms and never extrapolated');
}

{
  const off=new PresentationSmoother(),raw=base(2,.125,'off');
  assert.equal(off.apply(raw,20),raw,'Off preserves the exact Tilt/position baseline');
  const smoother=new PresentationSmoother(),stationary=base(1,4,'medium');
  for(const now of [0,10,20,40,100])assert.equal(smoother.apply(stationary,now).render_camera.pan,4,'Stationary input remains stationary');
}

{
  const smoother=new PresentationSmoother();smoother.apply(base(1,0,'strong'),0);
  smoother.apply(base(2,1,'strong'),20);
  assert.equal(smoother.apply(base(2,1,'strong'),40).render_camera.pan,.5,'A one-count impulse is bounded without changing the count');
  smoother.apply(base(3,0,'strong'),40);
  assert.equal(smoother.apply(base(3,0,'strong'),80).render_camera.pan,0,'Reversible impulse settles and cannot drift');
  smoother.apply(base(4,-2,'strong'),80);
  assert.ok(smoother.apply(base(4,-2,'strong'),100).render_camera.pan<0,'Fast reversal changes direction without extrapolation');
}

const maxStep=values=>Math.max(...values.slice(1).map((value,index)=>Math.abs(value-values[index])));
const baselineDelayed=[0,8,8],mediumDelayed=(()=>{const smoother=new PresentationSmoother();smoother.apply(base(1,0),0);const delayed=base(2,8,'medium','ref',.120);return[0,smoother.apply(delayed,100).render_camera.pan,smoother.apply(delayed,120).render_camera.pan,smoother.apply(delayed,140).render_camera.pan];})();
const comparison={
  delayed_update_max_step:{off:maxStep(baselineDelayed),medium:maxStep(mediumDelayed)},
  delayed_update_settle_ms:{off:0,medium:40},
  normal_source_interval_ms:20,
  bounded_settle_ms:{light:10,medium:20,strong:40},
  extrapolation:false,
};
assert.deepEqual(comparison.delayed_update_max_step,{off:8,medium:4});
console.log(`presentation smoothing checks passed ${JSON.stringify(comparison)}`);
