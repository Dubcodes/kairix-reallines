import {connectState} from './common.js?v=world-media1';
import {renderScene} from './render.js?v=world-media1';
import {PresentationSmoother} from './presentation_smoothing.js?v=world-media1';
import {poseIdentity,recordRenderedFrame} from './browser_metrics.js?v=world-media1';
import {updatePreviewMedia} from './preview_media.js?v=world-media1';
import {applyDevelopmentPresentation} from './development_presentation.js?v=world-media1';
const stage=document.getElementById('previewStage'),canvas=document.getElementById('compositeCanvas'),badge=document.getElementById('previewBadge');let state;const smoother=new PresentationSmoother();
connectState(incoming=>{state=incoming;updatePreviewMedia(stage,state.engineering,true);},'preview');
function frame(now){const start=performance.now();if(state){const presented=applyDevelopmentPresentation(state),result=renderScene(canvas,smoother.apply(presented,now),{transparent:true,allowProvisional:true}),development=presented.development_presentation?.active===true;badge.textContent=development?`DEVELOPMENT · ${presented.development_presentation.reasons.join(' + ')}`:result.projection.mode==='calibrated'?'CALIBRATED':result.projection.mode==='provisional'?'PROVISIONAL · WORLD CALIBRATION REQUIRED':'TRACKING INVALID';badge.className=`view-badge ${development?'provisional':result.projection.mode==='calibrated'?'calibrated':result.projection.mode==='provisional'?'provisional':'blocked'}`;}recordRenderedFrame('preview',{now,renderDurationMs:performance.now()-start,poseKey:poseIdentity(state),poseValid:state?.render_camera?.valid===true,canvasWidth:canvas.width,canvasHeight:canvas.height,dpr:devicePixelRatio||1});requestAnimationFrame(frame);}requestAnimationFrame(frame);
