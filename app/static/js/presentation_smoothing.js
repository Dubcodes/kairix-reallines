// Optional presentation-only interpolation between verified poses. It never
// writes back to tracking, encoder counts, shared memory or calibration.
export const SMOOTHING_MODES=Object.freeze({off:0,light:.5,medium:1,strong:2});
const KEYS=['x','y','z','pan','tilt','roll','fov'];
const finite=n=>typeof n==='number'&&Number.isFinite(n);
const angleDelta=(to,from)=>((to-from+540)%360)-180;
const clamp=(value,low,high)=>Math.max(low,Math.min(high,value));

export class PresentationSmoother {
  constructor(){this.reset();}
  reset(){this.mode='off';this.identity=null;this.sequence=null;this.sourceTimestamp=null;this.from=null;this.target=null;this.startedAt=0;this.durationMs=0;}
  cameraAt(now){
    if(!this.target||!this.from)return this.target;
    const progress=this.durationMs<=0?1:clamp((now-this.startedAt)/this.durationMs,0,1);
    if(progress>=1)return {...this.target};
    const next={...this.target};
    for(const key of KEYS){const delta=(key==='pan'||key==='roll')?angleDelta(this.target[key],this.from[key]):this.target[key]-this.from[key];next[key]=this.from[key]+delta*progress;}
    return next;
  }
  start(state,camera,mode,identity,now){
    this.mode=mode;this.identity=identity;this.sequence=state.pose_sequence;this.sourceTimestamp=finite(camera.render_timestamp)?camera.render_timestamp:null;this.from={...camera};this.target={...camera};this.startedAt=now;this.durationMs=0;
    return state;
  }
  apply(state,now=performance.now()){
    const mode=state?.engineering?.graphics_smoothing||'off',camera=state?.render_camera;
    if(!(mode in SMOOTHING_MODES)||mode==='off'||camera?.valid!==true){this.reset();return state;}
    const axes=state.tracking?.axes||{},identity=JSON.stringify([
      state.profiles?.active_id,state.world_calibrations?.active_id,
      axes.pan?.reference_id,axes.tilt?.reference_id,axes.zoom?.reference_id,
      state.zoom_fov?.reference_id,state.calibration_overlay?.revision,
    ]);
    if(this.mode!==mode||this.identity!==identity||!this.target||!KEYS.every(key=>finite(camera[key])&&finite(this.target[key])))return this.start(state,camera,mode,identity,now);
    if(state.pose_sequence!==this.sequence){
      const current=this.cameraAt(now),sourceTimestamp=finite(camera.render_timestamp)?camera.render_timestamp:null;
      if(KEYS.some(key=>Math.abs((key==='pan'||key==='roll')?angleDelta(camera[key],current[key]):camera[key]-current[key])>45))return this.start(state,camera,mode,identity,now);
      const sourceIntervalMs=sourceTimestamp!==null&&this.sourceTimestamp!==null&&sourceTimestamp>this.sourceTimestamp?(sourceTimestamp-this.sourceTimestamp)*1000:20;
      this.sequence=state.pose_sequence;this.sourceTimestamp=sourceTimestamp;this.from=current;this.target={...camera};this.startedAt=now;
      // One source interval for Medium; Light halves it and Strong doubles it.
      // The hard 40 ms ceiling prevents a backlog and bounds settling latency.
      this.durationMs=clamp(sourceIntervalMs*SMOOTHING_MODES[mode],0,40);
    }
    return {...state,render_camera:this.cameraAt(now)};
  }
}
