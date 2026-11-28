// Experimental presentation-only smoothing. Never writes back to StateStore,
// tracking reference values, native shared memory or calibration measurements.
// Only applies to valid poses; it cannot conceal tracking invalidation.
export const SMOOTHING_MODES=Object.freeze({off:1,light:.65,medium:.35,strong:.18});
const KEYS=['x','y','z','pan','tilt','roll','fov'];
const finite=n=>typeof n==='number'&&Number.isFinite(n);
const angleDelta=(to,from)=>((to-from+540)%360)-180;

export class PresentationSmoother {
  constructor(){this.reset();}
  reset(){this.last=null;this.mode='off';this.identity=null;this.sequence=null;}
  apply(state){
    const mode=state?.engineering?.graphics_smoothing||'off';
    const camera=state?.render_camera;
    if(!(mode in SMOOTHING_MODES)||mode==='off'||camera?.valid!==true){
      this.reset();return state;
    }
    const axes=state.tracking?.axes||{};
    const identity=JSON.stringify([
      state.profiles?.active_id, state.world_calibrations?.active_id,
      axes.pan?.reference_id,axes.tilt?.reference_id,axes.zoom?.reference_id,
      state.zoom_fov?.reference_id, state.calibration_overlay?.revision,
    ]);
    const sequence=state.pose_sequence;
    if(this.mode!==mode||this.identity!==identity||!this.last||!KEYS.every(k=>finite(camera[k])&&finite(this.last[k]))){
      this.mode=mode;this.identity=identity;this.sequence=sequence;this.last={...camera};
      return state;
    }
    // Re-rendering the same 50-Hz sample must not make the smoother advance.
    if(sequence!==this.sequence){
      this.sequence=sequence;
      const a=SMOOTHING_MODES[mode];
      const next={...camera};
      for(const k of KEYS){
        const previous=this.last[k];
        const delta=(k==='pan'||k==='roll')?angleDelta(camera[k],previous):camera[k]-previous;
        // Fail open on operator jumps: a new physical reference uses a new ID;
        // a rapid pose discontinuity should never be smeared across the scene.
        if(Math.abs(delta)>45){this.last={...camera};return state;}
        next[k]=previous+a*delta;
      }
      this.last=next;
    }
    return {...state,render_camera:{...this.last}};
  }
}
