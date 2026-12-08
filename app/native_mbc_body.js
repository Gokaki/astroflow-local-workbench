// Handwritten orchestration only; all SCI resampling is native WarpImage.
function afNeed(ok,msg){if(!ok)throw new Error(msg);}
function afCheck(){processEvents();if(console.abortRequested)throw new Error("Cancelled");}
function afSave(path,obj){afNeed(!File.exists(path),"Refuse existing record "+path);File.writeTextFile(path,JSON.stringify(obj,null,2)+"\n");}
function afClose(w){if(w&&!w.isNull)w.forceClose();}
function afMatrix(m){var a=[];for(var y=0;y<3;++y){var r=[];for(var x=0;x<3;++x){var v=m.at(y,x);afNeed(isFinite(v),"Nonfinite geometry matrix");r.push(v);}a.push(r);}return a;}
function afStats(w,binary){
 var im=w.mainView.image,n=im.width*im.height;afNeed(im.numberOfChannels===1,"Mono image required");
 var s={scope:"all native-view samples, F32 row bands",sample_count:n,finite_count:0,nonfinite_count:0,
   zero_count:0,negative_count:0,over_one_count:0,minimum:null,maximum:null,binary:binary===true};
 for(var y=0;y<im.height;y+=64){afCheck();var y1=Math.min(y+64,im.height),a=new Float32Array(im.width*(y1-y));
  im.getSamples(a,new Rect(0,y,im.width,y1));
  for(var i=0;i<a.length;++i){var v=Number(a[i]);if(!isFinite(v)){++s.nonfinite_count;continue;}
   ++s.finite_count;if(v===0)++s.zero_count;if(v<0)++s.negative_count;if(v>1)++s.over_one_count;
   if(s.minimum===null||v<s.minimum)s.minimum=v;if(s.maximum===null||v>s.maximum)s.maximum=v;
   if(binary)afNeed(v===0||v===1,"Nearest-neighbor domain output is not exact 0/1");
  }
 }
 afNeed(s.nonfinite_count===0&&s.finite_count===n,"Nonfinite samples; never repaired");return s;
}
function afOpen(item){
 var windows=ImageWindow.open(item.path,"","no-normalize",true),w=null;
 try{afNeed(windows.length>=1,"No source image opened");w=windows[0];
  // First Image is the canonical supplied integration; close auxiliary rejection maps.
  for(var i=1;i<windows.length;++i)afClose(windows[i]);
  var im=w.mainView.image;afNeed(im.isReal&&im.bitsPerSample===32&&im.numberOfChannels===1,"Original monoF32 integration required");
  afNeed(im.width===item.width&&im.height===item.height,"Canonical source geometry changed");
  w.mainView.id="AF_MBC_"+item.key;
  if(!w.hasAstrometricSolution)w.regenerateAstrometricSolution();
  afNeed(w.hasAstrometricSolution,"Original full astrometric solution unavailable");return w;
 }catch(e){for(var j=0;j<windows.length;++j)afClose(windows[j]);throw e;}
}
function afFits(w,path){
 afNeed(!File.exists(path),"Refuse existing FITS "+path);
 var f=new FileFormatInstance(new FileFormat(".fit",false,true));
 afNeed(f.create(path,""),"FITS create failed");
 try{var d=new ImageDescription;d.bitsPerSample=32;d.ieeefpSampleFormat=true;
  afNeed(f.setOptions(d),"F32 FITS options failed");f.keywords=w.keywords;
  afNeed(f.writeImage(w.mainView.image),"FITS write failed");
 }finally{f.close();}
}
function afDomain(source,metadata,key){
 var im=source.mainView.image,w=new ImageWindow(im.width,im.height,1,32,true,false,"AF_DOMAIN_"+key);
 var stage="begin pixel transaction",firstError=null,cleanupError=null,view=w.mainView;
 try{
  view.beginProcess(UndoFlag_NoSwapFile);
  try{
   stage="zero domain pixels";view.image.fill(0);
   var width=im.width-8;
   for(var y=4;y<im.height-4;y+=64){
    // Keep the pixel transaction synchronous. Event processing is between stages.
    if(console.abortRequested)throw new Error("Cancelled");
    stage="write domain rows "+y;
    var y1=Math.min(y+64,im.height-4),a=new Float32Array(width*(y1-y));
    for(var i=0;i<a.length;++i)a[i]=1;
    view.image.setSamples(a,new Rect(4,y,im.width-4,y1));
   }
  }catch(e){firstError=e;}
  try{view.endProcess();}catch(e){cleanupError=e;}
  if(firstError!==null){
   if(cleanupError!==null)console.warningln("Domain endProcess secondary error: "+String(cleanupError));
   throw firstError;
  }
  stage="end pixel transaction";if(cleanupError!==null)throw cleanupError;
  stage="copy domain keywords";w.keywords=source.keywords;
  stage="save domain astrometric keywords";metadata.SaveKeywords(w,false);
  stage="save domain astrometric properties";metadata.SaveProperties(w);
  stage="regenerate domain astrometry";w.regenerateAstrometricSolution();
  afNeed(w.hasAstrometricSolution,"Mask did not inherit full source astrometry");
  afCheck();return w;
 }catch(e){
  var originalError="Domain "+key+" at "+stage+": "+String(e);
  try{afClose(w);}catch(closeError){console.warningln("Domain close secondary error: "+String(closeError));}
  throw new Error(originalError);
 }
}

function runMBC(c){
 var result={schema_version:1,kind:"native_mosaic_by_coordinates",ok:false,inputs:c.items,outputs:[],
   source_manifest:c.source_manifest,qualifications:["Native registration only; photometric/background merge has not run.",
    "Source content SHA and on-disk full integrity are caller audits; native view statistics are not content hashes.",
    "Binary masks describe available master-array interiors with four-source-pixel erosion, not all raw exposures.",
    "Native interpolation range/border behavior requires actual result review; no normalization/clipping repair is applied by this wrapper."]};
 var out=c.output_dir,logging=false,source=null,science=null,domain=null,mask=null;
 var started=new Date;
 try{
  afNeed(ImageWindow.windows.length===0,"Fresh owned host required; existing user windows untouched");
  afNeed(!File.directoryExists(out),"Fresh owned output folder required");File.createDirectory(out,true);
  console.beginLog(out+"/console.log");logging=true;console.abortEnabled=true;
  var engine=new MosaicByCoordinatesEngine;engine.files=[];engine.metadataCache={};
  // Do NOT call Init/LoadSettings/SaveSettings or GUI Execute. No global preference writes.
  for(var i=0;i<c.items.length;++i){afCheck();var item=c.items[i];source=afOpen(item);
   try{var md=new ImageMetadata;md.ExtractMetadata(source);
    afNeed(md.projection&&md.ref_I_G_linear,"PCL/ImageMetadata extraction failed");
    engine.files.push(item.path);engine.metadataCache[item.path]=md;
   }finally{afClose(source);source=null;}
  }
  engine.CalculateAutoParameters();
  afNeed(isFinite(engine.width)&&isFinite(engine.height)&&engine.width>0&&engine.height>0&&
    engine.width*engine.height<=c.max_output_pixels,"Common grid exceeds reviewed pixel budget");
  afNeed(isFinite(engine.centerRA)&&isFinite(engine.centerDec)&&isFinite(engine.resolution)&&engine.resolution>0&&isFinite(engine.rotation),"Nonfinite common geometry");
  var reference=engine.CreateMetadata(engine.width,engine.height);
  // Installed1.3.3 CreateMetadata uses centerRa, while the engine field is centerRA.
  // Fix only descriptive reference.ra; projection center and both matrices are unchanged.
  result.metadata_fixes=[];
  if(typeof reference.ra!=="number"||!isFinite(reference.ra)){
   result.metadata_fixes.push({field:"reference.ra",upstream_field:"centerRa",engine_field:"centerRA",
     before_type:typeof reference.ra,after_value:engine.centerRA,coordinate_matrices_changed:false,
     reason:"Installed MBC1.3.3 descriptive RA field spelling; SaveKeywords.UpdateBasicKeywords consumes ra"});
   reference.ra=engine.centerRA;
  }
  afNeed(reference.projection.projCode==="TAN","Current canonical FITS transport supports TAN only; native originals retained");
  var fitsPoints=[[1,1],[engine.width,1],[1,engine.height],[engine.width,engine.height],
    [engine.width/2+0.5,engine.height/2+0.5]],referenceSamples=[];
  for(var si=0;si<fitsPoints.length;++si){var fx=fitsPoints[si][0],fy=fitsPoints[si][1];
   // Exact vendor FITS->native ref_F_I convention, including the Y reflection.
   var nx=fx-0.5,ny=engine.height+0.5-fy;
   var rd=reference.Convert_I_RD(new Point(nx,ny),true);
   afNeed(rd&&isFinite(rd.x)&&isFinite(rd.y),"Invalid common-grid reference coordinate");
   referenceSamples.push({fits_x:fx,fits_y:fy,native_x:nx,native_y:ny,ra_deg:rd.x,dec_deg:rd.y});
  }
  result.geometry={width:engine.width,height:engine.height,center_ra_deg:engine.centerRA,center_dec_deg:engine.centerDec,
    projection_identifier:reference.projection.identifier,projection_code:reference.projection.projCode,
    projection_ra0_deg:Math.deg(reference.projection.ra0),projection_dec0_deg:Math.deg(reference.projection.dec0),
    reference_samples:referenceSamples,reference_sample_convention:"FITS one-based (fx,fy); native=(fx-0.5,height+0.5-fy); sky degrees",
    resolution_deg_per_pixel:engine.resolution,rotation_deg:engine.rotation,projection:engine.projection,
    ref_I_G:afMatrix(reference.ref_I_G),ref_G_I:afMatrix(reference.ref_G_I),input_order:c.items.map(function(x){return x.key;}),
    definition:"ONE MBC auto geometry from ALL eight original astrometric solutions, no image downsampling"};
  afSave(out+"/geometry.json",result.geometry);
  for(var k=0;k<c.items.length;++k){afCheck();var input=c.items[k],entry={key:input.key,source:input.path,
      source_sha256_declared_by_caller:input.source_sha256,ok:false};var itemStart=new Date;
   try{source=afOpen(input);entry.source_before=afStats(source,false);
    science=(new WarpImage(Interpolation_Lanczos3,0.3,"_ra")).reprojectedImage(reference,source);
    afNeed(science&&!science.isNull,"Native SCI astrometricReprojection failed");
    entry.output_stats=afStats(science,false);
    entry.xisf=out+"/"+input.key+"_ra.xisf";entry.fits=out+"/"+input.key+"_ra.fit";
    afNeed(!File.exists(entry.xisf),"Refuse existing XISF");
    afNeed(science.saveAs(entry.xisf,false,false,false,false),"Native XISF save failed");afFits(science,entry.fits);
    afClose(science);science=null;
    domain=afDomain(source,engine.metadataCache[input.path],input.key);
    mask=(new WarpImage(Interpolation_NearestNeighbor,0.3,"_domain_ra")).reprojectedImage(reference,domain);
    afNeed(mask&&!mask.isNull,"Native domain astrometricReprojection failed");
    entry.mask_stats=afStats(mask,true);entry.mask_fits=out+"/"+input.key+"_domain_F32.fit";afFits(mask,entry.mask_fits);
    entry.mask_definition={source_array:[input.width,input.height],erosion_pixels:4,science_kernel:"Lanczos3",nominal_radius:3,
      interpolation:"NearestNeighbor",scope:"available integrated-master array; not all-raw support or native full-kernel certificate"};
    entry.source_after=afStats(source,false);
    afNeed(JSON.stringify(entry.source_before)===JSON.stringify(entry.source_after),"Source view statistics changed during native projection");
    entry.source_stats_unchanged=true;entry.ok=true;
   }catch(e){entry.error=String(e);throw e;}
   finally{entry.wall_seconds=((new Date)-itemStart)/1000;result.outputs.push(entry);
    afClose(mask);afClose(domain);afClose(science);afClose(source);mask=domain=science=source=null;
    afSave(out+"/"+input.key+"-receipt.json",entry);}
  }
  result.ok=true;
 }catch(e){result.error=String(e);console.criticalln(String(e));}
 finally{afClose(mask);afClose(domain);afClose(science);afClose(source);
  result.wall_seconds=((new Date)-started)/1000;
  if(File.directoryExists(out))afSave(out+"/native-receipt.json",result);
  if(logging)console.endLog();}
}
