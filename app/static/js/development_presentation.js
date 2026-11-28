const finite=value=>Number.isFinite(Number(value));

export function activeDevelopmentOverrides(state){
  const settings=state?.engineering?.development_overrides;
  return settings?.enabled===true?settings:null;
}

export function effectiveProvisionalGraphics(state){
  const settings=activeDevelopmentOverrides(state);
  return Boolean(settings&&(state?.engineering?.allow_provisional_gfx===true||settings.use_fixed_pose===true));
}

export function applyDevelopmentPresentation(state){
  const settings=activeDevelopmentOverrides(state);
  if(!settings)return state;
  const fixed=settings.fixed_pose||{};
  let camera=state?.render_camera||state?.camera;
  const reasons=[];
  if(settings.use_fixed_pose===true&&camera?.valid!==true){
    if(['x','y','z','pan','tilt','roll','fov'].every(key=>finite(fixed[key]))){
      camera={...fixed,valid:true,world_valid:false,source:'development_fixed_pose'};
      reasons.push('FIXED POSE');
    }
  }
  if(settings.manual_fov_enabled===true&&camera&&finite(fixed.fov)&&Number(fixed.fov)>0&&Number(fixed.fov)<180){
    camera={...camera,fov:Number(fixed.fov),fov_source:'Development manual FOV'};
    reasons.push('MANUAL FOV');
  }
  if(!reasons.length)return state;
  return {...state,render_camera:camera,development_presentation:{active:true,reasons}};
}
